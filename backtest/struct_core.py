#!/usr/bin/env python3
"""struct_core.py — 매매 구조 검증(2027-01-01)의 계좌 시뮬레이터. I/O는 캐시 읽기뿐, 네트워크 없음.

사전 등록: exports/struct_prereg_2027-01-01.md

`tmsim_core.Market`(2027-01-01 계좌 시뮬레이션)을 **고치지 않고 상속**해서 넓힌 것이다. 넓힌 곳은 세 가지다.

  1. 포지션 경로(`gpath`) — 손절가가 보유 중에 바뀌는 규칙(본전 올리기·트레일링), 부분 매도(+2R 절반), 넓은 손절,
     시간 손절, 순위 청산, 보유 기간 120/250/500을 한 함수로 만든다. 경로는 계좌와 무관하므로 미리 계산해 둔다.
     배열 연산으로 찾은 발동이 봉마다 `screener.trading.rules.evaluate`·`trailed_stop`을 부른 느린 재생(`ref_triggers`)과
     같은지는 `verify_gpaths`가 대조한다.
  2. 계좌 재생(`run`) — 히트의 정의(코드식 / 설계 문서식), 재진입 금지, 수량 규칙, 놀고 있는 현금의 운용(0% / 연 3% / 지수).
  3. 무작위 뽑기 두 가지 — 매달 새로 뽑는 것(기존과 같은 난수)과, 종목마다 고정된 난수 점수로 뽑는 "지속형"
     (같은 종목이 다음 달에도 뽑힌다 → 재진입 규칙을 잴 수 있다).

운영 설정(`Design("B0")`)으로 돌리면 `tmsim_core.Market.run(Cfg("B0"))`과 같은 자산 곡선·거래가 나와야 한다
(`backtest/struct_verify.py`가 확인한다).
"""
from __future__ import annotations

import sys
from dataclasses import dataclass, field
from pathlib import Path as FsPath

import numpy as np
import pandas as pd

sys.path.insert(0, str(FsPath(__file__).resolve().parent))

import tmsim_core as C  # noqa: E402
from tmsim_core import COSTS, STOP_K, T2_BARS, Cand  # noqa: E402,F401
import exit_data as D  # noqa: E402
import wopt_lib as WL  # noqa: E402
from screener.trading import rules as R  # noqa: E402

EXP = C.EXP
TM = C.TM
IN = TM.parent / "struct_in"      # 독립 검증이 만든 입력의 사본: 옮긴 진입일의 후보 패널, S&P 500 총수익지수 (git 제외)
# 줄(line) = 진입일 × 순위의 ATR 정의. 사전 등록 수정 1 §1.2
LINES = {"KR": ["me_ohlc", "me_study", "d08_ohlc", "d08_study", "d15_ohlc", "d15_study", "d22_ohlc", "d22_study"],
         "US": ["me_ohlc", "me_study", "d15_ohlc", "d15_study"]}
PRIMARY = "me_ohlc"               # 주 줄: 월말 진입 × 운영 ATR 순위
BOOT_LINES = ("me_ohlc", "me_study")
DAY_LABEL = {"me": "월말", "d08": "8일", "d15": "15일", "d22": "22일"}
ATR_LABEL = {"ohlc": "운영 ATR 순위", "study": "연구 순위"}


def line_label(line: str) -> str:
    day, atr = line.split("_")
    return f"{DAY_LABEL[day]} · {ATR_LABEL[atr]}"
SLEEVE_COST = 0.0015            # 지수 ETF를 사고팔 때의 편도 비용(두 시장 같게. 한국 ETF는 거래세가 없다)
CASH_RATE = 0.03                # CASH_R3: 현금 연 3%
SPLIT = {"KR": np.datetime64("2024-12-31"), "US": np.datetime64("2021-12-31")}   # 앞 구간의 마지막 날
STICKY_SALT = 999_983


# --------------------------------------------------------------------------- 규칙 묶음
@dataclass(frozen=True)
class XSpec:
    """포지션 하나의 출구 규칙. R(처음 위험) = 2.5 × 진입 시 ATR 로 고정한다(운영 손절 초안과 같다)."""

    stop_k: float | None = 2.5      # 처음 손절가 = 진입가 − stop_k × ATR. None 이고 stop_pct 도 None 이면 손절 없음
    stop_pct: float | None = None   # 처음 손절가 = 진입가 × (1 − stop_pct)
    be_r: float | None = None       # 종가 ≥ 진입가 + be_r × R 인 봉 다음부터 손절가 = 진입가(본전)
    tp_r: float | None = None       # 진입가 + tp_r × R 에 지정가 매도(장중 도달). 절반을 판다
    tp_be: bool = True              # 익절이 체결되면 손절가 = 진입가
    tp_frac: float = 0.5
    trail_r: float | None = None    # 고가 ≥ 진입가 + trail_r × R 인 봉부터 트레일링(종가 − trail_mult × ATR14, 올리기만)
    trail_mult: float = 3.0
    tstop: int | None = None        # 시간 손절: 진입 봉을 0으로 셀 때 N번째 봉의 종가 ≤ 진입가 이면 다음 봉 시가에 매도
    hold: int = 250                 # 시간 청산: 신호일 뒤 hold 번째 시장 거래일 종가
    rank_exit: bool = False         # 월말 순위가 하위 절반이면 다음 봉 시가에 매도


@dataclass(frozen=True)
class Design:
    name: str
    family: str = ""
    label: str = ""
    regime: str = "on"              # on | off | half(아래에서 반액) | rev(위에서 반액)
    heat: float | None = 6.0        # 히트 한도(%). None = 없음
    heat_def: str = "code"          # code: Σ(현재가−손절가)×수량 | doc: Σ(매수가−손절가)×수량 | init: 코드식인데 손절가는 처음 값
    max_pos: int = 6
    risk: float = 0.01
    max_w: float = 0.15
    x: XSpec = field(default_factory=XSpec)
    noreentry: int | None = None    # 손절로 판 뒤 이 거래일 수 안에는 같은 종목을 다시 사지 않는다
    cash: str = "zero"              # zero | r3 | index | index_ma
    quarterly: bool = False
    base: str = "B0"                # 차이를 잴 기준 설계


class GPath:
    __slots__ = ("ticker", "entry", "atr", "vstop", "e0", "ei", "last", "x", "exit_px", "kind", "phase", "trig", "t2",
                 "t2_px", "part_d", "part_px", "part_frac", "part_bar", "cl", "hs", "hs0", "jf", "n", "lv0", "changes",
                 "trail", "part_raw")


class GPos:
    __slots__ = ("p", "sh", "sh1", "sh2", "shp", "b2", "dead", "k", "paid", "got")

    def __init__(self, p: GPath, k: int):
        self.p, self.sh, self.sh1, self.sh2, self.shp, self.b2, self.dead, self.k = p, 0.0, 0.0, 0.0, 0.0, -1, False, k
        self.paid, self.got = 0.0, 0.0


def _first_le(a: np.ndarray, i0: int, v: float) -> int:
    h = np.flatnonzero(a[i0:] <= v)
    return i0 + int(h[0]) if len(h) else -1


def _first_ge(a: np.ndarray, i0: int, v: float) -> int:
    h = np.flatnonzero(a[i0:] >= v)
    return i0 + int(h[0]) if len(h) else -1


def _earliest(*xs: int) -> int:
    ys = [x for x in xs if x >= 0]
    return min(ys) if ys else -1


class SMarket(C.Market):
    def __init__(self, mk: str, line: str = "me_study", ohlc: FsPath | None = None):
        """line = "<진입일>_<순위의 ATR 정의>". "me_study" 가 앞 실험과 같은 줄(월말 진입, 종가만으로 계산한 ATR 점수)."""
        self.mk = mk
        self.split = SPLIT[mk]
        self.line = line
        self.day, self.atr_mode = line.split("_")
        super().__init__(mk, ohlc, self.panel_path(mk, self.day))       # 끝에서 self._build 를 부른다(아래에서 넓혔다)
        self.tick_sorted = sorted(self.series.keys())

    @staticmethod
    def panel_path(mk: str, day: str) -> FsPath:
        return TM / f"panel_{mk}.parquet" if day == "me" else IN / f"panel_{mk}_{day}.parquet"

    def set_line(self, line: str) -> "SMarket":
        """같은 시세로 후보만 다시 만든다(줄을 바꿀 때 시세를 다시 읽지 않기 위한 것)."""
        self.line = line
        self.day, self.atr_mode = line.split("_")
        self._build(pd.read_parquet(self.panel_path(self.mk, self.day)))
        return self

    def _build(self, p: pd.DataFrame) -> None:
        p = p.copy()
        p["date"] = pd.to_datetime(p["date"])
        self.atr_ratio_median = float("nan")
        if self.atr_mode == "ohlc":
            p = self._ohlc_atr_score(p)
        elif self.atr_mode != "study":
            raise ValueError(self.atr_mode)
        super()._build(p)
        self._gp, self._assets, self._paths = {}, {}, {}
        d0 = self.cp[0]
        self.years = float((self.cal[-1] - self.cal[d0]) / np.timedelta64(1, "D")) / 365.25
        self.spy = (self.nd - 1 - d0) / self.years                    # 그 줄의 실제 연 거래일 수(한국 약 244.5, 미국 약 251)
        # 총수익지수(미국). 레짐은 운영과 같이 가격지수(self.bench)로 판정한다
        self.bench_tr = self.bench
        if self.mk == "US":
            t = pd.read_parquet(IN / "us_IDX_SP500TR.parquet")
            tr = pd.Series(t["close"].to_numpy(dtype=float), index=pd.to_datetime(t["date"])).reindex(pd.DatetimeIndex(self.cal)).ffill()
            if tr.iloc[d0:].isna().any():
                raise SystemExit("S&P 500 총수익지수에 빈 날이 있다")
            self.bench_tr = tr.to_numpy()
        # 순위표(순위 청산용) — tmsim_core._build 와 같은 정렬, 같은(줄의) 점수
        S = p[[f"_score_{k}" for k in D.L_KEYS]].to_numpy(dtype=float)
        p["L"] = WL.composite(S, D.l_weights())
        p = p[p[[f"_score_{k}" for k in D.FUND4]].notna().all(axis=1) & p["L"].notna()]
        p = p.sort_values(["date", "L", "ticker"], ascending=[True, False, True])
        p["rank"] = p.groupby("date").cumcount() + 1
        by = {pd.Timestamp(T): g for T, g in p.groupby("date", sort=True)}
        self.rk = [dict(zip(by[T]["ticker"], by[T]["rank"].astype(int))) if T in by else {} for T in self.dates]
        self.nrk = [len(x) for x in self.rk]

    def _ohlc_atr_score(self, p: pd.DataFrame) -> pd.DataFrame:
        """순위의 atr_risk 점수를 운영 정의로: 신호 봉의 OHLC ATR%(게이트·손절이 쓰는 값)를 운영 점수 곡선에 넣는다."""
        from screener import scoring

        T = p["date"].to_numpy(dtype="datetime64[ns]")
        pct = np.full(len(p), np.nan)
        for tk, idx in p.groupby("ticker").indices.items():
            s = self.series.get(tk)
            if s is None:
                continue
            si = np.searchsorted(s.dates, T[idx], side="right") - 1
            ok = si >= 14
            v = np.full(len(idx), np.nan)
            v[ok] = s.atr14[si[ok]] / s.close[si[ok]] * 100.0
            pct[idx] = v
        co = p["_val_atr_risk"].to_numpy(dtype=float)
        both = np.isfinite(pct) & np.isfinite(co) & (co > 0)
        self.atr_ratio_median = float(np.median(pct[both] / co[both])) if both.any() else float("nan")
        # OHLC가 없는 종목(재무가 한 번도 없던 종목)은 종가 ATR% × 두 정의의 중앙 비율로 어림한다. 그런 종목은 후보가 못 된다
        approx = np.where(np.isfinite(pct), pct, co * self.atr_ratio_median)
        p["_atr_pct_ohlc"] = pct
        p["_score_atr_risk"] = [scoring.atr_risk_score(float(x)) if np.isfinite(x) else np.nan for x in approx]
        return p

    def small_pool_months(self) -> list[str]:
        """게이트를 통과한 후보가 뽑는 개수의 3배 미만인 신호 날짜(무작위 뽑기가 순위 상위와 거의 같은 집합이 되는 달)."""
        return [str(self.dates[k].date()) for k in range(len(self.top)) if len(self.top[k]) and len(self.pool[k]) < 3 * len(self.top[k])]

    # ------------------------------------------------------------------ 현금을 넣어 두는 자산
    def asset(self, kind: str) -> tuple[np.ndarray, np.ndarray]:
        """(가격 배열, 그날 종가에 이 자산이 '지수에 들어가 있는가' 배열). 달력 전체 길이."""
        a = self._assets.get(kind)
        if a is not None:
            return a
        d0 = self.cp[0]
        if kind == "r3":
            days = (self.cal - self.cal[d0]) / np.timedelta64(1, "D")
            a = ((1.0 + CASH_RATE) ** (days / 365.25), np.zeros(self.nd, dtype=bool))
        elif kind == "index":
            a = (self.bench_tr / self.bench_tr[d0], np.ones(self.nd, dtype=bool))
        elif kind == "index_ma":          # 지수가 200일 평균 이상인 날의 종가에만 지수를 들고 있다(아래면 현금 0%)
            on = self.regime.astype(bool).copy()
            r = np.ones(self.nd)
            r[1:] = self.bench_tr[1:] / self.bench_tr[:-1]
            g = np.ones(self.nd)
            g[1:] = np.where(on[:-1], r[1:], 1.0)
            flip = np.zeros(self.nd, dtype=bool)
            flip[1:] = on[1:] != on[:-1]
            g = g * np.where(flip, 1.0 - SLEEVE_COST, 1.0)      # 갈아탈 때마다 편도 비용
            g[: d0 + 1] = 1.0
            a = (np.cumprod(g), on)
        else:
            raise ValueError(kind)
        self._assets[kind] = a
        return a

    # ------------------------------------------------------------------ 뽑기
    def ranked_picks(self) -> list[list[Cand]]:
        return self.top

    def random_picks(self, seed: int) -> list[list[Cand]]:
        """tmsim_core.Market.random 과 같은 난수·같은 순서(달마다 새로 뽑는다)."""
        out = []
        for k in range(len(self.top)):
            n = len(self.top[k])
            if not n:
                out.append([])
                continue
            pl = self.pool[k]
            idx = np.random.default_rng([seed, k]).permutation(len(pl))[:n]
            out.append([pl[i] for i in idx])
        return out

    def sticky_picks(self, seed: int) -> list[list[Cand]]:
        """지속형 무작위: 종목마다 시드별로 고정된 난수 순위를 주고, 달마다 후보 풀에서 그 순위가 높은 순으로 뽑는다."""
        perm = np.random.default_rng([seed, STICKY_SALT]).permutation(len(self.tick_sorted))
        score = dict(zip(self.tick_sorted, perm.tolist()))
        out = []
        for k in range(len(self.top)):
            n = len(self.top[k])
            out.append(sorted(self.pool[k], key=lambda c: score[c.ticker])[:n] if n else [])
        return out

    # ------------------------------------------------------------------ 포지션 경로
    def _fixed_trigger(self, c: Cand, k: int, xs: XSpec, s, ei: int, n: int, hz: int, entry: float, cl_b: np.ndarray):
        """주가 경로와 무관하게 '그 봉의 종가에 판정해 다음 봉 시가에 파는' 발동(시간 손절·순위 청산) 가운데 가장 이른 것."""
        jx, xkind = -1, None
        if xs.tstop is not None and xs.tstop <= n - 1 and cl_b[xs.tstop] <= entry:
            jx, xkind = int(xs.tstop), "tstop"
        if xs.rank_exit:
            for k2 in range(k + 1, len(self.cp)):
                d2 = self.cp[k2]
                if d2 >= hz:
                    break
                r = self.rk[k2].get(c.ticker)
                if r is None or r * 2 <= self.nrk[k2]:
                    continue                                  # 상위 절반이거나 그 달 순위표에 없다(모집단을 벗어남) → 그대로 둔다
                i2 = int(np.searchsorted(s.dates, self.cal[d2], side="right")) - 1 - ei
                if i2 < 0:
                    continue
                if jx == -1 or i2 < jx:
                    jx, xkind = i2, "rank"
                break
        return jx, xkind

    @staticmethod
    def _triggers(s, ei: int, last: int, entry: float, atr: float, xs: XSpec, jx: int, xkind):
        """배열 연산. 반환 (jf, fkind, part, lv0, changes, trail)

        jf      마지막 매도를 부른 판정 봉(진입 봉 = 0). −1 = 없음(지평까지 보유)
        part    (봉, 가격) 익절 지정가가 체결된 봉 또는 None
        lv0     처음 손절가(None = 없음)
        changes [(봉, 새 손절가)] 그 봉의 판정이 끝난 뒤부터 쓰는 손절가
        trail   (시작 봉, 그 봉부터의 봉별 손절가 배열) 또는 None
        """
        Ru = STOP_K * atr
        cl_b = s.close[ei:last + 1]
        n = len(cl_b)
        if xs.stop_k is not None:
            lvl = entry - xs.stop_k * atr
        elif xs.stop_pct is not None:
            lvl = entry * (1.0 - xs.stop_pct)
        else:
            lvl = None
        if lvl is not None and not (lvl > 0):
            lvl = None
        lv0 = lvl
        a_tp, a_be, a_tr = xs.tp_r is not None, xs.be_r is not None, xs.trail_r is not None
        if a_tr and a_be:
            raise NotImplementedError("trail_r 과 be_r 을 함께 쓰는 규칙은 만들지 않았다")
        if a_tr and a_tp and xs.tp_r > xs.trail_r:
            raise NotImplementedError("익절이 트레일링 시작보다 뒤인 규칙은 만들지 않았다")
        hi_b = s.high[ei:last + 1] if (a_tp or a_tr) else None
        tp_px = entry + xs.tp_r * Ru if a_tp else None
        jf, fkind, part, changes, trail = -1, None, None, [], None
        i0 = 0
        while i0 <= n - 1:
            js = _first_le(cl_b, i0, lvl) if lvl is not None else -1
            m_tp = _first_ge(hi_b, i0, tp_px) if a_tp else -1
            m_be = _first_ge(cl_b, i0, entry + xs.be_r * Ru) if a_be else -1
            m_tr = _first_ge(hi_b, i0, entry + xs.trail_r * Ru) if a_tr else -1
            m = _earliest(m_tp, m_be, m_tr)
            jxx = jx if jx >= i0 else -1
            e = _earliest(js, m, jxx)
            if e == -1:
                break
            if js == e:                                   # 한 봉에서 겹치면 손절이 이긴다
                jf, fkind = js, "stop"
                break
            if jxx == e:
                if m_tp == e:                             # 지정가 익절은 장중에 체결되고, 그 종가의 판정으로 나머지를 판다
                    part = (e, max(tp_px, float(s.open[ei + e])))
                jf, fkind = jxx, xkind
                break
            new = lvl
            if m_tp == m:
                part = (m, max(tp_px, float(s.open[ei + m])))
                a_tp = False
                if xs.tp_be and (new is None or entry > new):
                    new = entry
            if m_be == m:
                a_be = False
                if new is None or entry > new:
                    new = entry
            if m_tr == m:                                 # 이 봉부터 트레일링 — 끝까지 한 번에 계산한다
                c_seg = cl_b[m:]
                a14 = s.atr14[ei + m:last + 1]
                cand = c_seg - xs.trail_mult * a14
                ok = np.isfinite(a14) & (a14 > 0) & (cand > 0) & (cand < c_seg)
                cand = np.where(ok, cand, -np.inf)
                lv = np.maximum.accumulate(np.maximum(cand, -np.inf if new is None else new))
                fire = np.flatnonzero(c_seg[1:] <= lv[:-1])
                jt = m + 1 + int(fire[0]) if len(fire) else -1
                if jx > m and (jt == -1 or jx < jt):
                    jf, fkind = jx, xkind
                elif jt != -1:
                    jf, fkind = jt, "stop"
                trail = (m, lv)
                break
            lvl = new
            changes.append((m, lvl))
            i0 = m + 1
        return jf, fkind, part, lv0, changes, trail

    @staticmethod
    def ref_triggers(s, ei: int, last: int, entry: float, atr: float, xs: XSpec, jx: int, xkind, market: str, ticker: str):
        """느린 대조용 재생: 봉마다 rules.evaluate / rules.trailed_stop 을 부른다. 반환은 _triggers 와 같은 뜻 + 봉별 손절가."""
        Ru = STOP_K * atr
        n = last - ei + 1
        if xs.stop_k is not None:
            lvl = entry - xs.stop_k * atr
        elif xs.stop_pct is not None:
            lvl = entry * (1.0 - xs.stop_pct)
        else:
            lvl = None
        if lvl is not None and not (lvl > 0):
            lvl = None
        a_tp, a_be, a_tr = xs.tp_r is not None, xs.be_r is not None, xs.trail_r is not None
        tp_px = entry + xs.tp_r * Ru if a_tp else None
        trailing = False
        jf, fkind, part, levels = -1, None, None, []
        for i in range(n):
            b = ei + i
            bar = R.Bar(pd.Timestamp(s.dates[b]).date(), float(s.open[b]), float(s.high[b]), float(s.low[b]), float(s.close[b]))
            rules = R.ExitRules(ticker=ticker, market=market, shares=600, stop=lvl, stop_basis=R.BASIS_CLOSE,
                                stop_mode=R.MODE_AUTO, take_profit=tp_px if a_tp else None, tp_basis=R.BASIS_TOUCH,
                                tp_mode=R.MODE_AUTO, tp_shares=300 if a_tp else None)
            tr = R.evaluate(rules, [bar])
            if tr is not None and tr.kind == R.KIND_STOP:
                jf, fkind = i, "stop"
                break
            if tr is not None:
                part = (i, max(tp_px, bar.open))
                a_tp = False
                if xs.tp_be and (lvl is None or entry > lvl):
                    lvl = entry
            if i == jx:
                jf, fkind = i, xkind
                break
            if a_be and bar.close >= entry + xs.be_r * Ru:
                a_be = False
                if lvl is None or entry > lvl:
                    lvl = entry
            if a_tr and bar.high >= entry + xs.trail_r * Ru:
                a_tr, trailing = False, True
            if trailing:
                new = R.trailed_stop(lvl, bar.close, float(s.atr14[b]), xs.trail_mult)
                if new is not None:
                    lvl = float(new)
            levels.append(lvl)
        return jf, fkind, part, levels

    def gpath(self, c: Cand, k: int, xs: XSpec) -> GPath:
        key = (c.ticker, k, xs)
        p = self._gp.get(key)
        if p is not None:
            return p
        s, cal, cp = self.series[c.ticker], self.cal, self.cp[k]
        hz = cp + xs.hold
        last = int(np.searchsorted(s.dates, cal[min(hz, self.nd - 1)], side="right")) - 1
        ei = c.ei
        cl_b = s.close[ei:last + 1]
        n = len(cl_b)
        p = GPath()
        p.ticker, p.entry, p.atr, p.ei, p.last, p.n = c.ticker, float(s.open[ei]), c.atr, ei, last, n
        p.vstop = p.entry - STOP_K * c.atr
        jx, xkind = self._fixed_trigger(c, k, xs, s, ei, n, hz, p.entry, cl_b)
        jf, fkind, part, lv0, changes, trail = self._triggers(s, ei, last, p.entry, c.atr, xs, jx, xkind)
        p.jf, p.lv0, p.changes, p.trail = jf, lv0, changes, trail
        p.e0 = int(np.searchsorted(cal, s.dates[ei]))
        if 0 <= jf < n - 1:
            xb = ei + jf + 1
            p.kind, p.exit_px, p.x, p.phase = fkind, float(s.open[xb]), int(np.searchsorted(cal, s.dates[xb])), "o"
        else:
            p.exit_px, p.phase = float(s.close[last]), "c"
            if s.dates[-1] < self.end_guard and last == len(s.dates) - 1:
                p.kind, p.x = "delist", int(np.searchsorted(cal, s.dates[last]))
            elif hz <= self.nd - 1:
                p.kind, p.x = "time", hz
            else:
                p.kind, p.x = "open", self.nd - 1
        p.trig = int(np.searchsorted(cal, s.dates[ei + jf])) if jf >= 0 else -1
        # 익절: 2차 트랜치 전에 체결됐으면 팔지 않고 2차를 취소한다(그 뒤의 상태는 어느 쪽이든 '계획 수량의 절반')
        m_part = part[0] if part is not None else -1
        p.part_bar, p.part_d, p.part_px, p.part_frac, p.part_raw = m_part, -1, 0.0, 0.0, part
        if m_part >= T2_BARS:
            p.part_d, p.part_px, p.part_frac = int(np.searchsorted(cal, s.dates[ei + m_part])), float(part[1]), xs.tp_frac
        p.t2, p.t2_px = -1, 0.0
        if n > T2_BARS + 1 and (jf < 0 or jf >= T2_BARS) and not (0 <= m_part < T2_BARS):
            tb = ei + T2_BARS
            t2 = int(np.searchsorted(cal, s.dates[tb]))
            if t2 < p.x:
                p.t2, p.t2_px = t2, float(s.open[tb])
        bi = np.searchsorted(s.dates, cal[p.e0:p.x + 1], side="right") - 1
        p.cl = s.close[bi]
        # 히트 계산에 쓰는 손절가: max(가상 손절가(진입가 − 2.5×ATR), 지금 걸려 있는 손절가)
        p.hs0 = p.vstop if lv0 is None else max(p.vstop, lv0)
        p.hs = None
        if changes or trail is not None:
            hb = np.full(n, -np.inf if lv0 is None else lv0)
            for m, lv in changes:
                hb[m:] = lv
            if trail is not None:
                hb[trail[0]:] = trail[1]
            p.hs = np.maximum(p.vstop, hb[np.clip(bi - ei, 0, n - 1)])
        self._gp[key] = p
        return p

    def bar_levels(self, p: GPath) -> np.ndarray:
        """봉별(그 봉의 판정이 끝난 뒤) 손절가. 없으면 −inf. 대조용."""
        hb = np.full(p.n, -np.inf if p.lv0 is None else p.lv0)
        for m, lv in p.changes:
            hb[m:] = lv
        if p.trail is not None:
            hb[p.trail[0]:] = p.trail[1]
        return hb

    def verify_gpaths(self, xs: XSpec, cands: list[tuple[int, Cand]] | None = None) -> dict:
        """배열 연산 경로 == 봉마다 rules 를 부른 재생. 기본은 순위 상위 후보 전부."""
        if cands is None:
            cands = [(k, c) for k, top in enumerate(self.top) for c in top]
        n = bad = 0
        first_bad = None
        for k, c in cands:
            p = self.gpath(c, k, xs)
            s = self.series[c.ticker]
            hz = self.cp[k] + xs.hold
            jx, xkind = self._fixed_trigger(c, k, xs, s, p.ei, p.n, hz, p.entry, s.close[p.ei:p.last + 1])
            jf, fkind, part, levels = self.ref_triggers(s, p.ei, p.last, p.entry, c.atr, xs, jx, xkind, self.mk, c.ticker)
            ok = jf == p.jf
            if jf >= 0 and jf < p.n - 1:
                ok = ok and fkind == p.kind
            ok = ok and ((part is None) == (p.part_bar < 0))
            if part is not None and p.part_bar >= 0:
                ok = ok and part[0] == p.part_bar
                if p.part_frac > 0:
                    ok = ok and abs(part[1] - p.part_px) < 1e-9
            hb = self.bar_levels(p)
            lv = np.array([-np.inf if x is None else x for x in levels], dtype=float)
            m = min(len(lv), len(hb))
            if m:
                a, b = lv[:m], hb[:m]
                fin = np.isfinite(a) & np.isfinite(b)
                ok = ok and bool(np.array_equal(np.isfinite(a), np.isfinite(b))) and bool(np.allclose(a[fin], b[fin], rtol=0, atol=1e-9))
            n += 1
            if not ok:
                bad += 1
                if first_bad is None:
                    first_bad = {"ticker": c.ticker, "k": k, "jf_ref": jf, "jf": p.jf, "kind_ref": fkind, "kind": p.kind}
        return {"compared": n, "mismatch": bad, "first_bad": first_bad}

    # ------------------------------------------------------------------ 계좌
    def run(self, ds: Design, picks: list[list[Cand]], detail: bool = False) -> dict:
        cal_n, cp = self.nd, self.cp
        cb, cs = COSTS[self.mk]
        sig = {cp[k]: k for k in range(len(cp)) if not ds.quarterly or self.dates[k].month in (3, 6, 9, 12)}
        d0 = cp[0]
        xs = ds.x
        sleeve = ds.cash != "zero"
        if sleeve:
            A, in_idx = self.asset(ds.cash)
            cidx = SLEEVE_COST if ds.cash in ("index", "index_ma") else 0.0
        U, cost_sleeve = 0.0, 0.0
        cash, cost_paid = 1.0, 0.0
        cash_arr = np.empty(cal_n - d0)
        inv = np.zeros(cal_n - d0)
        buys: dict[int, list] = {}
        sells: dict[int, list] = {}
        mids: dict[int, list] = {}
        closes_: dict[int, list] = {}
        active: list[GPos] = []
        done: list[GPos] = []
        trace: list[dict] = []
        last_stop: dict[str, int] = {}
        min_cash = 1.0
        heat_def, noreentry = ds.heat_def, ds.noreentry
        for d in range(d0, cal_n):
            ev = sells.pop(d, None)
            if ev:
                for q in ev:
                    if not q.dead:
                        gross = q.sh * q.p.exit_px
                        cash += gross * (1 - cs)
                        cost_paid += gross * cs
                        q.got += gross
                        active.remove(q)
                        if q.p.kind == "stop":
                            last_stop[q.p.ticker] = d
            ev = buys.pop(d, None)
            if ev:
                for q, sh, px, tr in ev:
                    if q.dead:
                        continue
                    cost = sh * px * (1 + cb)
                    if sleeve and cost > cash:                 # 모자라는 만큼 어제 종가 기준으로 현금 자산을 판다
                        c_out = cidx if in_idx[d - 1] else 0.0
                        avail = U * A[d - 1] * (1 - c_out)
                        take = min(cost - cash, avail)
                        if take > 0:
                            U -= take / (A[d - 1] * (1 - c_out))
                            if U < 0:
                                U = 0.0
                            cash += take
                            cost_sleeve += take * c_out / (1 - c_out)
                    if cost > cash:
                        sh = max(0.0, cash / (px * (1 + cb)))
                        cost = sh * px * (1 + cb)
                    if sh <= 1e-12:
                        if tr == 1:
                            q.dead = True
                            active.remove(q)
                        continue
                    cash -= cost
                    cost_paid += sh * px * cb
                    q.sh += sh
                    q.paid += sh * px
                    p = q.p
                    end = p.x + 1 if p.kind == "open" else p.x
                    if tr == 1:
                        q.sh1 = sh
                        done.append(q)
                    else:
                        q.sh2, q.b2 = sh, d
                    if end > d:
                        inv[d - d0:end - d0] += sh * p.cl[d - p.e0:end - p.e0]
            ev = mids.pop(d, None)
            if ev:
                for q in ev:
                    if q.dead or q.sh <= 0:
                        continue
                    p = q.p
                    sold = q.sh * p.part_frac
                    gross = sold * p.part_px
                    cash += gross * (1 - cs)
                    cost_paid += gross * cs
                    q.got += gross
                    q.sh -= sold
                    q.shp = sold
                    end = p.x + 1 if p.kind == "open" else p.x
                    if end > d:
                        inv[d - d0:end - d0] -= sold * p.cl[d - p.e0:end - p.e0]
            ev = closes_.pop(d, None)
            if ev:
                for q in ev:
                    if not q.dead:
                        gross = q.sh * q.p.exit_px
                        cash += gross * (1 - cs)
                        cost_paid += gross * cs
                        q.got += gross
                        active.remove(q)
            if sleeve:
                if cash > 0:                                   # 그날 남은 현금은 종가에 현금 자산으로 옮긴다
                    c_in = cidx if in_idx[d] else 0.0
                    U += cash * (1 - c_in) / A[d]
                    cost_sleeve += cash * c_in
                cash = 0.0
                cash_arr[d - d0] = U * A[d]
            else:
                cash_arr[d - d0] = cash
            if cash_arr[d - d0] < min_cash:
                min_cash = cash_arr[d - d0]
            k = sig.get(d)
            if k is None:
                continue
            above = bool(self.regime[d])
            if ds.regime == "on" and not above and not detail:
                continue
            if ds.regime == "half":
                mult = 1.0 if above else 0.5
            elif ds.regime == "rev":
                mult = 0.5 if above else 1.0
            else:
                mult = 1.0
            E = cash_arr[d - d0] if sleeve else cash
            n_hold, risk_sum = 0, 0.0
            for q in active:
                p = q.p
                c_d = p.cl[d - p.e0] if d >= p.e0 else p.entry
                E += q.sh * c_d
                if p.trig != -1 and p.trig <= d:
                    continue                                   # 오늘 종가까지 매도 판정이 났다 → 내일 시가에 나간다
                n_hold += 1
                if heat_def == "code":
                    h = p.hs0 if (p.hs is None or d < p.e0) else p.hs[d - p.e0]
                    risk_sum += max(0.0, c_d - h) * q.sh
                elif heat_def == "init":
                    risk_sum += max(0.0, c_d - p.vstop) * q.sh
                else:                                          # doc: 매수가 − 손절가
                    h = p.hs0 if (p.hs is None or d < p.e0) else p.hs[d - p.e0]
                    tot = q.sh1 + q.sh2
                    avg = (q.sh1 * p.entry + q.sh2 * p.t2_px) / tot if tot > 0 else p.entry
                    risk_sum += max(0.0, avg - h) * q.sh
            held = {q.p.ticker for q in active}
            if detail:
                tr = {"date": str(self.dates[k].date()), "above": above, "n_hold": n_hold, "heat": risk_sum / E * 100.0,
                      "invested": 1.0 - (cash_arr[d - d0] if sleeve else cash) / E, "bought": 0, "why": "filled"}
                trace.append(tr)
                if ds.regime == "on" and not above:
                    tr["why"] = "regime"
                    continue
            cands = picks[k]
            for c in cands:
                if n_hold >= ds.max_pos:
                    if detail:
                        tr["why"] = "full"
                    break
                if ds.heat is not None and risk_sum / E * 100.0 > ds.heat + 1e-9:
                    if detail:
                        tr["why"] = "heat"
                    break
                if c.ticker in held:
                    continue
                if noreentry is not None:
                    lx = last_stop.get(c.ticker)
                    if lx is not None and d < lx + noreentry:
                        if detail:
                            tr["reentry_blocked"] = tr.get("reentry_blocked", 0) + 1
                        continue
                if detail:
                    tr["bought"] += 1
                p = self.gpath(c, k, xs)
                plan = min(E * ds.risk / (STOP_K * c.atr), E * ds.max_w / p.entry) * mult
                q = GPos(p, k)
                buys.setdefault(p.e0, []).append((q, plan / 2, p.entry, 1))
                if p.t2 != -1:
                    buys.setdefault(p.t2, []).append((q, plan / 2, p.t2_px, 2))
                if p.part_d != -1:
                    mids.setdefault(p.part_d, []).append(q)
                if p.phase == "o":
                    sells.setdefault(p.x, []).append(q)
                elif p.kind != "open":
                    closes_.setdefault(p.x, []).append(q)
                active.append(q)
                held.add(c.ticker)
                n_hold += 1
                risk_sum += plan * STOP_K * c.atr
            else:
                if detail and n_hold < ds.max_pos:
                    tr["why"] = "cands_exhausted"
        eq = cash_arr + inv
        if sleeve:
            eq[0] = 1.0                                        # 첫날 현금 자산을 살 때 낸 비용이 수익에 잡히도록(그날 보유 주식은 없다)
        kinds: dict[str, int] = {}
        for q in done:
            kinds[q.p.kind] = kinds.get(q.p.kind, 0) + 1
        w = inv / eq
        out = {"equity": eq, "min_cash": min_cash, "n_pos": len(done), "kinds": kinds, "w": w,
               "n_rebuy": len(done) - len({q.p.ticker for q in done}),
               "w_idx": (cash_arr / eq) * in_idx[d0:] if sleeve else None,
               "invested_mean": float(w.mean()), "cost_paid": cost_paid, "cost_sleeve": cost_sleeve}
        if detail:
            pnl = sum(q.got + (q.sh * q.p.exit_px if q.p.kind == "open" else 0.0) - q.paid for q in done)
            closed = [q for q in done if q.p.kind != "open"]
            out.update(invested=w, trace=trace, n_t2=sum(1 for q in done if q.sh2 > 0),
                       n_part=sum(1 for q in done if q.shp > 0),
                       hold_days=float(np.mean([self.cal[q.p.x] - self.cal[q.p.e0] for q in closed]) / np.timedelta64(1, "D")) if closed else float("nan"),
                       hold_sessions=float(np.mean([q.p.x - q.p.e0 for q in closed])) if closed else float("nan"),
                       identity_gap=float(eq[-1] - (1.0 + pnl - cost_paid)) if not sleeve else float("nan"),
                       trades=[self._trade_row(q) for q in done])
        return out

    def _trade_row(self, q: GPos) -> dict:
        p = q.p
        w1 = q.sh1 * p.entry
        w2 = q.sh2 * p.t2_px if q.sh2 > 0 else 0.0
        left = q.sh1 + q.sh2 - q.shp
        pnl = q.shp * p.part_px + left * p.exit_px - w1 - w2
        return {"signal": str(self.dates[q.k].date()), "ticker": p.ticker, "entry_date": str(pd.Timestamp(self.cal[p.e0]).date()),
                "exit_date": str(pd.Timestamp(self.cal[p.x]).date()), "kind": p.kind, "entry": p.entry, "exit": p.exit_px,
                "t2": bool(q.sh2 > 0), "weight1": w1, "weight2": w2, "ret": pnl / (w1 + w2) if (w1 + w2) > 0 else float("nan"),
                "part": bool(q.shp > 0), "part_px": p.part_px if q.shp > 0 else float("nan"),
                "r_mult": pnl / ((q.sh1 + q.sh2) * STOP_K * p.atr) if (q.sh1 + q.sh2) > 0 else float("nan"),
                "sessions": int(p.x - p.e0)}


# ---------------------------------------------------------------------- 지표(배열 여러 줄을 한꺼번에)
def rows_mdd(r: np.ndarray) -> np.ndarray:
    """r: (계좌 수 × 날 수) 일별 로그수익 → 계좌별 최대 낙폭."""
    cum = np.concatenate([np.zeros((r.shape[0], 1)), np.cumsum(r, axis=1, dtype=np.float64)], axis=1)
    return 1.0 - np.exp(-(np.maximum.accumulate(cum, axis=1) - cum).max(axis=1))


def sub_masks(dates: np.ndarray, split) -> tuple[np.ndarray, np.ndarray]:
    """일별 수익(길이 = len(dates) − 1)의 앞 구간·뒤 구간 마스크. 날짜는 수익이 확정되는 날 기준."""
    m = dates[1:] <= split
    return m, ~m
