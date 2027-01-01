#!/usr/bin/env python3
"""attr_lib.py — 수익 분해(2027-01-01)의 공용 층. 계획서: exports/attr_plan_2027-01-01.md (보정 1 포함)

tmsim_core.Market 을 **상속**해 스위치를 단다(tmsim_*.py 는 고치지 않는다).

  AMarket             한 시장의 시세를 한 번 읽고, **줄**(진입일 × 순위 정의 × 컷 순서)을 바꿔 가며 후보 목록을 다시 만든다.
                        day   "me"(월말) | 8 | 15 | 22     — 진입일을 옮긴 패널은 독립 검증이 만든 것
                        rank  "ohlc"(운영 ATR 점수로 다시 합성한 L — 주 줄) | "study"(패널의 종가 ATR 점수 — 계좌 연구)
                        order "study"(재무가 빈 종목을 먼저 빼고 15위) | "ops"(전체에서 15위를 자른 뒤 빈 종목을 떨어뜨린다)
                      (me, study, study) 줄의 후보 목록은 tmsim_core.Market 의 것과 같아야 한다(attr_verify.py).
  AMarket.run_x       계좌 시뮬레이터 — Market.run 과 같은 산술에 스위치를 더한 것
                      (비용 끔, 트랜치 끔, 손절 배수·기준, 쉬는 현금의 이자, 재진입 금지).
                      스위치가 운영값이면 Market.run 과 **완전히 같은** 곡선이 나와야 한다(attr_verify.py 가 확인한다).
  AMarket.sleeves     묶음 계좌(W1~W4) — 매달 산 묶음들에 돈을 똑같이 나눠 전액 투자.
  position_stats      포지션 하나의 경로 통계(전향수익·손절·손절 뒤·역행폭·손절 폭 격자·잡음 기준선). 계좌와 무관.
  boot_*              코호트(달) 블록 부트스트랩, 계좌 대비의 달 블록 부트스트랩(행렬 연산).

지수: 레짐 판정은 가격지수(운영과 같다), 지수 보유·지수 대비·"현금을 지수에"는 bench_tr(미국 = S&P 500 총수익지수, 한국 = KOSPI).
연 환산: 252일이 아니라 실제 달력 햇수(spy = 그 줄의 연 거래일 수. 한국 약 244.5).
"""
from __future__ import annotations

import math
import sys
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))

import exit_data as D  # noqa: E402
import tmsim_core as C  # noqa: E402
from screener import scoring  # noqa: E402

EXP = C.EXP
TM = C.TM
ATTR = D.CACHE / "attr"
MID = ATTR / "mid"
HZ = (60, 120, 250)
POST = (20, 60, 120, 250)
KGRID = (2.5, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 10.0)
WIN_LEVEL = 0.30
BOOT_B, BOOT_BLOCK, BOOT_SEED = C.BOOT_B, C.BOOT_BLOCK, C.BOOT_SEED
PERIODS = {
    "KR": [("앞(2022-07~2024-12)", "2022-06-30", "2024-12-31"), ("뒤(2025-01~)", "2024-12-31", "2027-01-01")],
    "US": [("2017-07~2020-12", "2017-06-30", "2020-12-31"), ("2021-01~2024-12", "2020-12-31", "2024-12-31"),
           ("2025-01~", "2024-12-31", "2027-01-01")],
}
BIG = 10 ** 9
# 줄의 묶음(계획서 보정 1-B). 첫 줄이 주 줄이다.
LINES = {
    "KR": [("me", "ohlc"), ("me", "study"), (8, "ohlc"), (8, "study"), (15, "ohlc"), (15, "study"), (22, "ohlc"), (22, "study")],
    "US": [("me", "ohlc"), ("me", "study"), (15, "ohlc"), (15, "study")],
}
SMALL_POOL_X = 3          # 풀이 뽑는 개수의 이 배수보다 작으면 "작은 풀"


def line_key(day, rank: str, order: str = "study") -> str:
    return f"{'me' if day == 'me' else f'd{int(day):02d}'}_{rank}" + ("" if order == "study" else f"_{order}")


def line_name(day, rank: str, order: str = "study") -> str:
    return (f"{'월말' if day == 'me' else f'{int(day)}일'} · {'운영 ATR 순위' if rank == 'ohlc' else '연구의 순위'}"
            + ("" if order == "study" else " · 운영 컷 순서"))


@dataclass(frozen=True)
class XCfg:
    name: str
    regime: str = "on"              # on | off | half
    heat: float | None = 6.0        # 히트 한도(%). None = 없음
    max_pos: int = 6
    risk: float = 0.01
    max_w: float = 0.15
    stop_k: float | None = 2.5      # 손절 배수. None = 손절을 집행하지 않는다(수량·히트는 2.5×ATR 가상 손절가로)
    quarterly: bool = False
    tranches: bool = True           # False = 계획 수량을 진입 시가에 한 번에
    costs: bool = True
    cash: str = "zero"              # zero | rate3(연 3%) | index(지수의 그날 수익)
    reentry_block: int = 0          # 손절 체결 뒤 이 거래일 수 안에는 같은 종목을 다시 사지 않는다(0 = 제한 없음)
    anchor: str = "entry"           # 손절가의 기준: entry = 진입 시가 − k×ATR(사전 등록) | signal = 신호일 종가 − k×ATR(운영 초안)


B0 = XCfg("B0")


class Pos:
    __slots__ = ("p", "sh", "sh1", "sh2", "b2", "dead", "k", "c", "E", "plan")

    def __init__(self, p, k, c, E, plan):
        self.p, self.sh, self.sh1, self.sh2, self.b2, self.dead, self.k = p, 0.0, 0.0, 0.0, -1, False, k
        self.c, self.E, self.plan = c, E, plan


class AMarket(C.Market):
    """tmsim_core.Market + 줄 바꾸기 + 폭락주 전체 목록 + 스위치 달린 계좌."""

    def __init__(self, mk: str, day="me", rank: str = "ohlc", order: str = "study", load_ext: bool = True):
        super().__init__(mk)            # 시세·달력·지수·레짐. 끝에 self._build(월말 패널)을 부른다 → 아래에서 받아 두기만 한다
        if load_ext:
            fp = ATTR / f"ohlc_ext_{mk}.parquet"
            if not fp.exists():
                raise SystemExit(f"보조 OHLC 없음: {fp} — 먼저 backtest/attr_ohlc.py 를 돌린다")
            df = pd.read_parquet(fp)
            df["date"] = pd.to_datetime(df["date"])
            for t, g in df.sort_values(["ticker", "date"]).groupby("ticker", sort=False):
                if t not in self.series:
                    self.series[t] = D.Series(t, g)
            del df
        self.bench_tr, self.index_name = self._load_tr()
        self._pcache: dict = {}
        self._bm: dict = {}
        self.day = None
        self.set_line(day, rank, order)

    def _build(self, p: pd.DataFrame) -> None:      # tmsim_core.Market.__init__ 이 부른다
        self._raw_me = p

    def _load_tr(self) -> tuple[np.ndarray, str]:
        """지수 보유·지수 대비에 쓰는 지수. 미국 = S&P 500 총수익지수(^SP500TR), 한국 = KOSPI(주가도 배당이 빠진 값이다)."""
        if self.mk != "US":
            return self.bench.copy(), "KOSPI(배당 제외)"
        fp = ATTR / "us_IDX_SP500TR.parquet"
        if not fp.exists():
            raise SystemExit(f"총수익지수 없음: {fp} — 독립 검증의 audit_05_fetch_independent.py --what index 로 받은 파일을 둔다")
        t = pd.read_parquet(fp)
        s = pd.Series(t["close"].to_numpy(dtype=float), index=pd.to_datetime(t["date"])).reindex(pd.DatetimeIndex(self.cal))
        first = int(np.argmax(s.notna().to_numpy()))
        if s.iloc[first:].isna().any():
            raise SystemExit("총수익지수에 빈 날이 있다")
        return s.to_numpy(dtype=float), "S&P 500 총수익지수"

    # ------------------------------------------------------------------ 패널(진입일별)과 두 가지 L
    def _panel(self, day) -> pd.DataFrame:
        if day in self._pcache:
            return self._pcache[day]
        if day == "me":
            p = self._raw_me.copy()
        else:
            fp = MID / f"panel_{self.mk}_d{int(day):02d}.parquet"
            if not fp.exists():
                raise SystemExit(f"진입일을 옮긴 패널 없음: {fp} (독립 검증의 audit_15_midmonth.py 가 만든다)")
            p = pd.read_parquet(fp)
        p["date"] = pd.to_datetime(p["date"])
        p = p.reset_index(drop=True)
        pct = np.full(len(p), np.nan)
        dts = p["date"].to_numpy(dtype="datetime64[ns]")
        for t, idx in p.groupby("ticker", sort=False).indices.items():
            s = self.series.get(t)
            if s is None:
                continue
            si = np.searchsorted(s.dates, dts[idx], side="right") - 1
            ok = si >= 14
            if ok.any():
                pct[idx[ok]] = s.atr14[si[ok]] / s.close[si[ok]] * 100.0
        p["atr_pct_ohlc"] = pct                                   # 운영 ATR%(OHLC true range, Wilder 14) — 신호 봉까지의 자료
        p["_score_atr_risk_ohlc"] = [scoring.atr_risk_score(float(x)) if np.isfinite(x) else np.nan for x in pct]
        w = D.l_weights()
        S = p[[f"_score_{k}" for k in D.L_KEYS]].to_numpy(dtype=float)
        p["L_study"] = C.WL.composite(S, w)
        S2 = S.copy()
        S2[:, D.L_KEYS.index("atr_risk")] = p["_score_atr_risk_ohlc"].to_numpy(dtype=float)
        p["L_ohlc"] = C.WL.composite(S2, w)
        p["fund4"] = p[[f"_score_{k}" for k in D.FUND4]].notna().all(axis=1).to_numpy()
        self._pcache[day] = p
        return p

    def set_line(self, day="me", rank: str = "ohlc", order: str = "study") -> "AMarket":
        """후보 목록을 이 줄의 것으로 다시 만든다. (me, study, study) 는 tmsim_core.Market._build 와 같은 목록을 낸다."""
        if self.day != day:
            self._paths.clear()          # 경로 캐시의 k(달 번호)는 진입일이 같을 때만 같은 뜻이다
            self._bm.clear()
        self.day, self.rank, self.order = day, rank, order
        p = self._panel(day).copy()
        p["L"] = p["L_ohlc"] if rank == "ohlc" else p["L_study"]
        base = p[p["L"].notna()] if order == "ops" else p[p["fund4"] & p["L"].notna()]
        q = base.sort_values(["date", "L", "ticker"], ascending=[True, False, True]).copy()
        q["rank"] = q.groupby("date").cumcount() + 1
        q["alt"], q["pio"] = q["_val_altman_z"].astype(float), q["_val_piotroski"].astype(float)
        p["rank"] = np.nan
        p.loc[q.index, "rank"] = q["rank"]
        self.panel = p
        n_cohort = p.groupby("date").size()
        self.dates, self.cp, self.top, self.pool, audit = [], [], [], [], []
        for T, g in q.groupby("date", sort=True):
            cp = int(np.searchsorted(self.cal, np.datetime64(T), side="right")) - 1
            a = {"market": self.mk, "date": T, "n_cohort": int(n_cohort[T]), "n_fund4": int(g["fund4"].sum()), "top_missing_fund": 0,
                 "top_no_series": 0, "top_stale": 0, "top_atr_gate": 0, "top_distress": 0, "top_no_entry": 0}
            top, pool = [], []
            for r in g.itertuples():
                is_top = r.rank <= C.RANK_CUT
                if not r.fund4:                       # order="ops" 에서만 나온다: 15위 안의 자리를 차지하고 떨어진다
                    if is_top:
                        a["top_missing_fund"] += 1
                    continue
                s = self.series.get(r.ticker)
                si = -1 if s is None else int(np.searchsorted(s.dates, np.datetime64(T), side="right")) - 1
                why = None
                if si < C.MIN_BARS:
                    why = "top_no_series"
                elif (T - pd.Timestamp(s.dates[si])).days > C.STALE_DAYS:
                    why = "top_stale"
                else:
                    atr = float(s.atr14[si])
                    atr_pct = atr / s.close[si] * 100.0
                    ei = si + 1
                    if not (atr_pct <= C.ATR_GATE):
                        why = "top_atr_gate"
                    elif r.alt < C.ALT_FLOOR and r.pio <= C.PIO_FLOOR:
                        why = "top_distress"
                    elif ei >= len(s.dates) or cp + C.ENTRY_WAIT >= self.nd or s.dates[ei] > self.cal[cp + C.ENTRY_WAIT]:
                        why = "top_no_entry"
                if why:
                    if is_top:
                        a[why] += 1
                    continue
                c = C.Cand(r.ticker, int(r.rank), float(r.L), si, ei, atr, atr_pct)
                pool.append(c)
                if is_top:
                    top.append(c)
            a.update(n_top=len(top), n_pool=len(pool), regime_above=bool(self.regime[cp]),
                     index_vs_200d_pct=round(float(self.reg_dist[cp]), 2), signal_day=pd.Timestamp(self.cal[cp]))
            self.dates.append(pd.Timestamp(T))
            self.cp.append(cp)
            self.top.append(top)
            self.pool.append(pool)
            audit.append(a)
        self.audit = pd.DataFrame(audit)
        self.kof = {d: k for k, d in enumerate(self.dates)}
        self.d0 = self.cp[0]
        self.ddates = self.cal[self.d0:]
        self.years = float((self.ddates[-1] - self.ddates[0]) / np.timedelta64(1, "D")) / 365.25
        self.spy = (len(self.ddates) - 1) / self.years          # 이 줄의 연 거래일 수(한국 약 244.5)
        self._build_all()
        return self

    # ------------------------------------------------------------------ 폭락주 전체(ALL)·재무 4신호(FUND4) 목록
    def _build_all(self) -> None:
        self.all = [[] for _ in self.dates]
        self.fund4 = [[] for _ in self.dates]
        self.all_audit = []
        pool_by = [{c.ticker: c for c in pl} for pl in self.pool]
        for T, g in self.panel.groupby("date", sort=True):
            k = self.kof.get(pd.Timestamp(T))
            if k is None:
                continue
            cp = self.cp[k]
            a = {"market": self.mk, "date": T, "n_panel": len(g), "no_series": 0, "stale": 0, "no_entry": 0}
            for r in g.itertuples():
                c = pool_by[k].get(r.ticker)
                if c is None:
                    s = self.series.get(r.ticker)
                    si = -1 if s is None else int(np.searchsorted(s.dates, np.datetime64(T), side="right")) - 1
                    if si < C.MIN_BARS:
                        a["no_series"] += 1
                        continue
                    if (T - pd.Timestamp(s.dates[si])).days > C.STALE_DAYS:
                        a["stale"] += 1
                        continue
                    ei = si + 1
                    if ei >= len(s.dates) or cp + C.ENTRY_WAIT >= self.nd or s.dates[ei] > self.cal[cp + C.ENTRY_WAIT]:
                        a["no_entry"] += 1
                        continue
                    atr = float(s.atr14[si])
                    rank = int(r.rank) if r.rank == r.rank else 0
                    c = C.Cand(r.ticker, rank, float(r.L) if r.L == r.L else float("nan"), si, ei, atr,
                               atr / s.close[si] * 100.0)
                self.all[k].append(c)
                if r.fund4 and r.L == r.L:
                    self.fund4[k].append(c)
            a.update(n_all=len(self.all[k]), n_fund4=len(self.fund4[k]), n_pool=len(self.pool[k]), n_top=len(self.top[k]))
            self.all_audit.append(a)

    def small_pool_months(self) -> list[int]:
        """풀이 뽑는 개수의 SMALL_POOL_X 배보다 작은 달(무작위로 뽑아도 순위 상위와 거의 같은 집합이 된다)."""
        return [k for k in range(len(self.top)) if len(self.top[k]) and len(self.pool[k]) < SMALL_POOL_X * len(self.top[k])]

    def month_mask(self, months: list[int]) -> np.ndarray:
        """일별 로그수익(길이 n−1) 가운데 주어진 달들의 블록(신호일 다음 날 ~ 다음 신호일)에 드는 날."""
        n = self.nd - self.d0 - 1
        m = np.zeros(n, dtype=bool)
        edges = [c - self.d0 for c in self.cp] + [n]
        for k in months:
            m[edges[k]:edges[k + 1]] = True
        return m

    # ------------------------------------------------------------------ 포지션 경로(손절 배수·기준 일반화)
    def path_k(self, c: C.Cand, k: int, stop_k: float | None, anchor: str = "entry"):
        """기준이 진입 시가이고 배수가 2.5 / None 이면 Market.path 를 그대로 부른다(같은 객체). 그 밖에는 같은 계산에 손절가만 바꾼다."""
        if anchor == "entry":
            if stop_k is None:
                return self.path(c, k, False)
            if stop_k == C.STOP_K:
                return self.path(c, k, True)
        key = (c.ticker, k, None if stop_k is None else float(stop_k), anchor)
        p = self._paths.get(key)
        if p is not None:
            return p
        s, cal, cp = self.series[c.ticker], self.cal, self.cp[k]
        hz = cp + C.HOLD
        last = int(np.searchsorted(s.dates, cal[min(hz, self.nd - 1)], side="right")) - 1
        ei = c.ei
        closes = s.close[ei:last + 1]
        n = len(closes)
        p = C.PathRec()
        p.ticker, p.entry, p.atr, p.ei, p.last = c.ticker, float(s.open[ei]), c.atr, ei, last
        ref = p.entry if anchor == "entry" else float(s.close[c.si])
        p.stop = ref - (stop_k if stop_k is not None else C.STOP_K) * c.atr
        trig = -1
        if stop_k is not None and p.stop > 0:
            hit = np.flatnonzero(closes <= p.stop)
            if len(hit):
                trig = int(hit[0])
        p.trig_rel = trig
        p.e0 = int(np.searchsorted(cal, s.dates[ei]))
        if 0 <= trig < n - 1:
            xb = ei + trig + 1
            p.kind, p.exit_px, p.x = "stop", float(s.open[xb]), int(np.searchsorted(cal, s.dates[xb]))
        else:
            p.exit_px = float(s.close[last])
            if s.dates[-1] < self.end_guard and last == len(s.dates) - 1:
                p.kind, p.x = "delist", int(np.searchsorted(cal, s.dates[last]))
            elif hz <= self.nd - 1:
                p.kind, p.x = "time", hz
            else:
                p.kind, p.x = "open", self.nd - 1
        p.trig = int(np.searchsorted(cal, s.dates[ei + trig])) if trig >= 0 else -1
        p.t2, p.t2_px = -1, 0.0
        if n > C.T2_BARS + 1 and (trig < 0 or trig >= C.T2_BARS):
            tb = ei + C.T2_BARS
            t2 = int(np.searchsorted(cal, s.dates[tb]))
            if t2 < p.x:
                p.t2, p.t2_px = t2, float(s.open[tb])
        p.cl = s.close[np.searchsorted(s.dates, cal[p.e0:p.x + 1], side="right") - 1]
        self._paths[key] = p
        return p

    # ------------------------------------------------------------------ 계좌(스위치)
    def cash_yield(self, mode: str) -> np.ndarray | None:
        if mode == "zero":
            return None
        y = np.zeros(self.nd)
        if mode == "rate3":
            y[1:] = 0.03 / self.spy
        elif mode == "index":
            with np.errstate(invalid="ignore"):
                y[1:] = self.bench_tr[1:] / self.bench_tr[:-1] - 1.0
            y[~np.isfinite(y)] = 0.0
        else:
            raise ValueError(mode)
        return y

    def run_x(self, cfg: XCfg, picks, detail: bool = False) -> dict:
        """Market.run 과 같은 순서·같은 산술. 달라지는 곳은 스위치가 운영값이 아닐 때뿐이다."""
        cal_n, cp = self.nd, self.cp
        cb, cs = C.COSTS[self.mk] if cfg.costs else (0.0, 0.0)
        size_k = cfg.stop_k if cfg.stop_k is not None else C.STOP_K
        yld = self.cash_yield(cfg.cash)
        sig = {cp[k]: k for k in range(len(cp)) if not cfg.quarterly or self.dates[k].month in (3, 6, 9, 12)}
        d0 = cp[0]
        cash, cost_paid, cash_income = 1.0, 0.0, 0.0
        cash_arr = np.empty(cal_n - d0)
        inv = np.zeros(cal_n - d0)
        buy_val = np.zeros(cal_n - d0)
        buys: dict[int, list] = {}
        sells: dict[int, list] = {}
        closes_: dict[int, list] = {}
        active: list[Pos] = []
        done: list[Pos] = []
        trace: list[dict] = []
        stopped: dict[str, list] = {}          # ticker → [(발동일, 체결일)] — 실제로 산 포지션만
        seen: set[str] = set()                 # 이 계좌가 한 번이라도 산 종목
        n_rebuy = n_re60 = 0
        min_cash = 1.0
        for d in range(d0, cal_n):
            ev = sells.pop(d, None)
            if ev:
                for q in ev:
                    if not q.dead:
                        gross = q.sh * q.p.exit_px
                        cash += gross * (1 - cs)
                        cost_paid += gross * cs
                        active.remove(q)
            ev = buys.pop(d, None)
            if ev:
                for q, sh, px, tr in ev:
                    if q.dead:
                        continue
                    cost = sh * px * (1 + cb)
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
                    buy_val[d - d0] += sh * px
                    q.sh += sh
                    p = q.p
                    end = p.x + 1 if p.kind == "open" else p.x
                    if tr == 1:
                        q.sh1 = sh
                        done.append(q)
                        if p.ticker in seen:
                            n_rebuy += 1
                        if any(x <= d and d - x <= 60 for _, x in stopped.get(p.ticker, ())):
                            n_re60 += 1
                        seen.add(p.ticker)
                        if p.kind == "stop":
                            stopped.setdefault(p.ticker, []).append((p.trig, p.x))
                    else:
                        q.sh2, q.b2 = sh, d
                    if end > d:
                        inv[d - d0:end - d0] += sh * p.cl[d - p.e0:end - p.e0]
            if yld is not None and d > d0:
                inc = cash * yld[d]                    # 시가의 매매가 끝난 뒤 남은 현금이 그날 수익을 번다
                cash += inc
                cash_income += inc
            ev = closes_.pop(d, None)
            if ev:
                for q in ev:
                    if not q.dead:
                        gross = q.sh * q.p.exit_px
                        cash += gross * (1 - cs)
                        cost_paid += gross * cs
                        active.remove(q)
            cash_arr[d - d0] = cash
            if cash < min_cash:
                min_cash = cash
            k = sig.get(d)
            if k is None:
                continue
            above = bool(self.regime[d])
            if cfg.regime == "on" and not above and not detail:
                continue
            mult = 0.5 if (cfg.regime == "half" and not above) else 1.0
            E = cash
            n_hold, risk_sum = 0, 0.0
            for q in active:
                p = q.p
                c_d = p.cl[d - p.e0] if d >= p.e0 else p.entry
                E += q.sh * c_d
                if p.trig != -1 and p.trig <= d:
                    continue
                n_hold += 1
                risk_sum += max(0.0, c_d - p.stop) * q.sh
            held = {q.p.ticker for q in active}
            if detail:
                tr = {"date": str(self.dates[k].date()), "above": above, "n_hold": n_hold, "heat": risk_sum / E * 100.0,
                      "invested": 1.0 - cash / E, "bought": 0, "why": "filled", "blocked_reentry": 0}
                trace.append(tr)
                if cfg.regime == "on" and not above:
                    tr["why"] = "regime"
                    continue
            cands = picks(k)
            for ci, c in enumerate(cands):
                if n_hold >= cfg.max_pos:
                    if detail:
                        tr["why"] = "full"
                    break
                if cfg.heat is not None and risk_sum / E * 100.0 > cfg.heat + 1e-9:
                    if detail:
                        tr["why"] = "heat"
                    break
                if c.ticker in held:
                    continue
                p = self.path_k(c, k, cfg.stop_k, cfg.anchor)
                if cfg.reentry_block and any(tg <= d and 0 <= p.e0 - x <= cfg.reentry_block
                                             for tg, x in stopped.get(c.ticker, ())):
                    if detail:
                        tr["blocked_reentry"] += 1
                    continue
                if cfg.anchor == "entry":
                    plan = min(E * cfg.risk / (size_k * c.atr), E * cfg.max_w / p.entry) * mult
                    add_risk = plan * size_k * c.atr
                else:                                   # 신호일 종가 기준: 위험 거리 = 진입가 − 손절가
                    dist = p.entry - p.stop
                    if dist <= 0:
                        continue
                    plan = min(E * cfg.risk / dist, E * cfg.max_w / p.entry) * mult
                    add_risk = plan * dist
                if detail:
                    tr["bought"] += 1
                q = Pos(p, k, c, E, plan)
                if cfg.tranches:
                    buys.setdefault(p.e0, []).append((q, plan / 2, p.entry, 1))
                    if p.t2 != -1:
                        buys.setdefault(p.t2, []).append((q, plan / 2, p.t2_px, 2))
                else:
                    buys.setdefault(p.e0, []).append((q, plan, p.entry, 1))
                if p.kind == "stop":
                    sells.setdefault(p.x, []).append(q)
                elif p.kind != "open":
                    closes_.setdefault(p.x, []).append(q)
                active.append(q)
                held.add(c.ticker)
                n_hold += 1
                risk_sum += add_risk
            else:
                if detail and n_hold < cfg.max_pos:
                    tr["why"] = "cands_exhausted"
        eq = cash_arr + inv
        out = {"equity": eq, "min_cash": min_cash, "invested_mean": float((inv / eq).mean()), "n_pos": len(done),
               "n_stop": sum(1 for q in done if q.p.kind == "stop"), "n_closed": sum(1 for q in done if q.p.kind != "open"),
               "n_rebuy": n_rebuy, "n_re60": n_re60}
        if detail:
            pnl = sum(q.sh1 * (q.p.exit_px - q.p.entry) + q.sh2 * (q.p.exit_px - q.p.t2_px) for q in done)
            kinds = pd.Series([q.p.kind for q in done]).value_counts().to_dict() if done else {}
            out.update(invested=inv / eq, inv_val=inv, cash_arr=cash_arr, buy_val=buy_val, cost_paid=cost_paid,
                       cash_income=cash_income, n_pos=len(done), kinds=kinds, trace=trace,
                       n_t2=sum(1 for q in done if q.sh2 > 0),
                       identity_gap=float(eq[-1] - (1.0 + pnl - cost_paid + cash_income)),
                       trades=[self._trade(q, cb, cs) for q in done])
        return out

    def _trade(self, q: Pos, cb: float, cs: float) -> dict:
        p = q.p
        w1 = q.sh1 * p.entry
        w2 = q.sh2 * p.t2_px if q.sh2 > 0 else 0.0
        gross = q.sh1 * (p.exit_px - p.entry) + (q.sh2 * (p.exit_px - p.t2_px) if q.sh2 > 0 else 0.0)
        fee = (w1 + w2) * cb + (0.0 if p.kind == "open" else q.sh * p.exit_px * cs)
        return {"k": q.k, "signal": str(self.dates[q.k].date()), "ticker": p.ticker, "rank": q.c.rank, "L": q.c.L,
                "atr_pct": q.c.atr_pct, "e0": p.e0, "x": p.x, "trig": p.trig, "trig_rel": p.trig_rel,
                "entry_date": str(pd.Timestamp(self.cal[p.e0]).date()), "exit_date": str(pd.Timestamp(self.cal[p.x]).date()),
                "kind": p.kind, "entry": p.entry, "exit": p.exit_px, "t2": bool(q.sh2 > 0), "weight1": w1, "weight2": w2,
                "ret": gross / (w1 + w2) if (w1 + w2) > 0 else float("nan"), "pnl": gross, "fee": fee,
                "E_signal": q.E, "plan_val": q.plan * p.entry, "r_mult": gross / (q.E * 0.01) if q.E > 0 else float("nan")}

    def ranked_n(self, n: int):
        return lambda k: self.top[k][:n]

    def random_sticky(self, seed: int):
        """재진입을 맞춘 무작위(계획서 보정 1-D): 달 k에 뽑는 개수는 순위 상위와 같고, 그 가운데 "순위 상위 15가 지난달과
        겹친 수"만큼을 지난달에 뽑았던 종목(이번 달 풀에 남아 있는 것)에서 다시 뽑는다. 나머지는 풀에서 새로 뽑는다."""
        picks: list[list[C.Cand]] = []
        for k in range(len(self.top)):
            n, pl = len(self.top[k]), self.pool[k]
            if not n or not pl:
                picks.append([])
                continue
            rng = np.random.default_rng([seed, k, 1])
            keep = len({c.ticker for c in self.top[k]} & {c.ticker for c in self.top[k - 1]}) if k > 0 else 0
            prev = {c.ticker for c in picks[k - 1]} if k > 0 else set()
            elig = [i for i, c in enumerate(pl) if c.ticker in prev]
            kn = min(keep, len(elig), n)
            kept = [int(elig[j]) for j in rng.permutation(len(elig))[:kn]] if kn else []
            ks = set(kept)
            rest = [int(i) for i in rng.permutation(len(pl)) if int(i) not in ks][:n - kn]
            idx = kept + rest
            picks.append([pl[idx[j]] for j in rng.permutation(len(idx))])
        return lambda k: picks[k]

    # ------------------------------------------------------------------ 달 블록 부트스트랩(행렬)
    def boot_mat(self, B: int = BOOT_B) -> tuple[np.ndarray, np.ndarray]:
        """Market.boot_days 와 같은 재표본(12개월 원형 블록)을 행렬로. 빈 칸은 수익 0인 자리(n)를 가리킨다."""
        key = ("all", B)
        if key not in self._bm:
            self._bm[key] = _to_mat(self.boot_days(B), self.nd - self.d0 - 1)
        return self._bm[key]

    def sub_boot_mat(self, lo: str, hi: str, B: int = 2000, block: int = BOOT_BLOCK, seed: int = BOOT_SEED):
        """구간 (lo, hi] 안의 달만 12개월 원형 블록으로 다시 뽑는다."""
        key = (lo, hi, B)
        if key in self._bm:
            return self._bm[key]
        d0 = self.d0
        n = self.nd - d0 - 1
        dates = self.ddates
        edges = [c - d0 for c in self.cp] + [n]
        blocks = [np.arange(edges[m], edges[m + 1], dtype=np.int32) for m in range(len(self.cp))]
        blocks = [b for b in blocks if len(b) and np.datetime64(lo) < dates[1:][b[0]] <= np.datetime64(hi)]
        Mn = len(blocks)
        if Mn == 0:
            self._bm[key] = None
            return None
        block = max(1, min(block, Mn))
        rng = np.random.default_rng(seed)
        nb = int(np.ceil(Mn / block))
        starts = rng.integers(0, Mn, size=(B, nb))
        days = []
        for b in range(B):
            ms = ((starts[b][:, None] + np.arange(block)[None, :]) % Mn).reshape(-1)[:Mn]
            days.append(np.concatenate([blocks[m] for m in ms]))
        self._bm[key] = _to_mat(days, n)
        return self._bm[key]

    # ------------------------------------------------------------------ 묶음 계좌 (W1~W4)
    def sleeves(self, lists: list[list[C.Cand]], stop_k: float | None = None, weight: str = "ew") -> dict:
        """매달 k의 묶음 = 그 달 목록을 같은 금액(또는 위험 사이징 비율)으로 진입 시가에 사서 cp+250 종가에 판 것.
        묶음이 태어나거나 끝날 때마다 살아 있는 묶음들에 돈을 똑같이 다시 나눈다. 비용 0.
        반환: equity(일별, 처음 1), invested(일별 투자 비중), n_pos, sleeve_n."""
        d0, nd = self.cp[0], self.nd
        N = nd - d0
        vals: dict[int, tuple[int, int, np.ndarray, np.ndarray]] = {}
        n_pos = 0
        for k, cands in enumerate(lists):
            if not cands:
                continue
            start, end = self.cp[k], min(self.cp[k] + C.HOLD, nd - 1)
            Lk = end - start + 1
            if Lk < 2:
                continue
            if weight == "ew":
                w = np.full(len(cands), 1.0 / len(cands))
            else:                                   # 위험 사이징 비율: min(1% ÷ (2.5×ATR%), 15%) 에 비례
                raw = np.array([min(0.01 / (C.STOP_K * c.atr_pct / 100.0), 0.15) for c in cands])
                w = raw / raw.sum()
            val, csh = np.zeros(Lk), np.zeros(Lk)
            for c, wi in zip(cands, w):
                p = self.path_k(c, k, stop_k)
                a, x = p.e0 - start, p.x - start
                v = np.empty(Lk)
                v[:a] = 1.0
                if p.kind == "open":
                    v[a:] = p.cl[:Lk - a] / p.entry
                    csh[:a] += wi
                else:
                    v[a:x] = p.cl[:x - a] / p.entry
                    v[x:] = p.exit_px / p.entry
                    csh[:a] += wi
                    csh[x:] += wi * (p.exit_px / p.entry)
                val += wi * v
                n_pos += 1
            vals[k] = (start, end, val, csh)
        eq = np.ones(N)
        invd = np.zeros(N)
        r_inv = np.zeros(N)                          # 투자된 돈 1원당 그날 수익(참고: 판 돈을 남은 보유분에 비례해 다시 넣은 셈)
        pnl_arr, base_arr = np.zeros(N), np.zeros(N)  # 그날 손익과 그날 일한 돈(둘 다 전날 자산 대비) — 산술 평균용
        D_: dict[int, float] = {}
        starts = {v[0]: k for k, v in vals.items()}
        ends: dict[int, list[int]] = {}
        for k, v in vals.items():
            ends.setdefault(v[1], []).append(k)
        free = 1.0                                   # 묶음에 들어 있지 않은 돈(첫 묶음이 생기기 전뿐)
        prev_tot = 1.0
        for d in range(d0, nd):
            base = 0.0                               # 오늘 일한 돈 = 묶음별 max(어제 종가의 투자분, 오늘 종가의 투자분) — 어제 자산 기준
            for k in list(D_):
                start, end, val, csh = vals[k]
                i = d - start
                f_prev = 1.0 - csh[i - 1] / val[i - 1]
                f_now = (val[i] - csh[i]) / val[i - 1]
                base += D_[k] * max(f_prev, f_now)
                D_[k] *= val[i] / val[i - 1]
            tot = free + sum(D_.values())
            eq[d - d0] = tot
            pnl_arr[d - d0], base_arr[d - d0] = (tot - prev_tot) / prev_tot, base / prev_tot
            if base > 1e-12:
                r_inv[d - d0] = (tot - prev_tot) / base
            cash_amt = free + sum(D_[k] * vals[k][3][d - vals[k][0]] / vals[k][2][d - vals[k][0]] for k in D_)
            invd[d - d0] = 1.0 - cash_amt / tot
            born, dying = starts.get(d), ends.get(d, [])
            if born is not None or dying:
                alive = [k for k in D_ if k not in dying]
                if born is not None and vals[born][1] > d:
                    alive.append(born)
                if alive:
                    D_ = {k: tot / len(alive) for k in alive}
                    free = 0.0
                else:
                    D_, free = {}, tot
            prev_tot = tot
        return {"equity": eq, "invested": invd, "n_pos": n_pos, "n_sleeves": len(vals),
                "equity_invested_only": np.cumprod(1.0 + r_inv), "pnl": pnl_arr, "base": base_arr}


# ---------------------------------------------------------------------- 포지션 하나의 통계
def position_stats(s, ei: int, atr: float, cp: int, cal: np.ndarray, bench: np.ndarray, end_guard,
                   grid=KGRID, full: bool = True) -> dict:
    """신호일 cp(시장 달력 위치), 진입 봉 ei(종목 봉 위치), ATR 로 정해지는 포지션의 경로 통계.
    규칙은 tmsim_core.Market.path 와 같다(attr_verify.py 가 대조한다). 미래 봉은 결과 계산에만 쓴다."""
    nd = len(cal)
    entry = float(s.open[ei])
    out = {"entry": entry, "atr": atr, "atr_pct_entry": atr / entry * 100.0}
    e0 = int(np.searchsorted(cal, s.dates[ei]))
    out["e0"] = e0
    # ---- 손절 없는 전향수익
    for h in HZ:
        if cp + h <= nd - 1:
            j = int(np.searchsorted(s.dates, cal[cp + h], side="right")) - 1
            out[f"fwd_{h}"] = float(s.close[max(j, ei)] / entry - 1.0) if j >= ei else 0.0
            out[f"idx_{h}"] = float(bench[cp + h] / bench[cp] - 1.0)
        else:
            out[f"fwd_{h}"], out[f"idx_{h}"] = np.nan, np.nan
    hz = cp + C.HOLD
    complete = hz <= nd - 1
    last = int(np.searchsorted(s.dates, cal[min(hz, nd - 1)], side="right")) - 1
    closes = s.close[ei:last + 1]
    n = len(closes)
    ended = bool(s.dates[-1] < end_guard and last == len(s.dates) - 1)
    out.update(complete=complete, ended=ended, n_bars=n)
    hold_ret = float(closes[-1] / entry - 1.0)
    out["hold_ret"] = hold_ret
    # ---- 손절 격자
    rel = (entry - closes) / atr                      # 종가 기준 역행폭(ATR 단위, 양수 = 진입가 아래)
    for kk in grid:
        stop = entry - kk * atr
        trig = -1
        if stop > 0:
            hit = np.flatnonzero(closes <= stop)
            if len(hit):
                trig = int(hit[0])
        tag = f"{kk:g}"
        if 0 <= trig < n - 1:
            px = float(s.open[ei + trig + 1])
            out[f"stop_{tag}"], out[f"ret_{tag}"], out[f"trig_{tag}"] = True, px / entry - 1.0, trig
        else:
            out[f"stop_{tag}"], out[f"ret_{tag}"], out[f"trig_{tag}"] = False, hold_ret, (trig if trig >= 0 else -1)
    if not full:
        return out
    # ---- 승자와 역행폭
    win_i = np.flatnonzero(closes >= entry * (1.0 + WIN_LEVEL))
    out["winner"] = bool(len(win_i))
    out["max_close_ret"] = float(closes.max() / entry - 1.0)
    out["mae_all_atr"] = float(max(0.0, rel.max()))
    if len(win_i):
        j = int(win_i[0])
        out["win_first"] = j
        out["mae_win_close_atr"] = float(max(0.0, rel[:j + 1].max()))
        lows = s.low[ei:ei + j + 1]
        out["mae_win_low_atr"] = float(max(0.0, ((entry - lows) / atr).max()))
    else:
        out["win_first"], out["mae_win_close_atr"], out["mae_win_low_atr"] = -1, np.nan, np.nan
    # ---- 기준선: 추세가 0인 무작위 행보(그 종목이 창 안에서 실제로 보인 일간 변동성)라면 손절·+30%에 닿을 확률
    if n >= 6:
        lr = np.diff(np.log(np.concatenate([[entry], closes])))
        sg = float(lr.std(ddof=1)) * np.sqrt(len(lr))
        stop25 = entry - 2.5 * atr
        ph = lambda z: 2.0 * (1.0 - 0.5 * (1.0 + math.erf(z / math.sqrt(2.0))))      # noqa: E731
        out["rw_stop"] = float(ph(np.log(entry / stop25) / sg)) if (sg > 0 and stop25 > 0) else np.nan
        out["rw_win"] = float(ph(np.log(1.0 + WIN_LEVEL) / sg)) if sg > 0 else np.nan
        out["sigma_daily"] = float(lr.std(ddof=1))
    else:
        out["rw_stop"], out["rw_win"], out["sigma_daily"] = np.nan, np.nan, np.nan
    # ---- 진입 뒤 20봉의 실제 변동폭 ÷ 진입 때의 ATR (1보다 크면 진입 뒤에 변동성이 커졌다 — 결과 변수, 설명용)
    m = min(20, n)
    if m >= 5:
        hi_, lo_, pc = s.high[ei:ei + m], s.low[ei:ei + m], s.close[ei - 1:ei + m - 1]
        tr = np.maximum(hi_ - lo_, np.maximum(np.abs(hi_ - pc), np.abs(lo_ - pc)))
        out["tr_fwd20_over_atr"] = float(tr.mean() / atr)
    else:
        out["tr_fwd20_over_atr"] = np.nan
    # ---- 2.5×ATR 손절 뒤
    if out["stop_2.5"]:
        trig = out["trig_2.5"]
        xb = ei + trig + 1
        px = float(s.open[xb])
        x = int(np.searchsorted(cal, s.dates[xb]))
        tday = int(np.searchsorted(cal, s.dates[ei + trig]))
        out.update(x=x, trig_day=tday, exit_px=px, loss_r=(px - entry) / (2.5 * atr))
        for h in POST:
            if x + h <= nd - 1:
                j = int(np.searchsorted(s.dates, cal[x + h], side="right")) - 1
                out[f"post_{h}"] = float(s.close[max(j, xb)] / px - 1.0)
                out[f"post_idx_{h}"] = float(bench[x + h] / bench[tday] - 1.0)
            else:
                out[f"post_{h}"], out[f"post_idx_{h}"] = np.nan, np.nan
        R = 2.5 * atr
        # ① 원래 시간 청산일까지
        hi, cl = s.high[xb:last + 1], s.close[xb:last + 1]
        for nm, lv in (("e", entry), ("1r", entry + R), ("2r", entry + 2 * R)):
            out[f"back_{nm}_hi"] = bool(len(hi) and hi.max() >= lv)
            out[f"back_{nm}_cl"] = bool(len(cl) and cl.max() >= lv)
        # 기준선: 추세가 0인 무작위 행보라면(손절 뒤 그 종목의 실제 일간 변동성, 남은 봉 수) 원래 청산일까지
        # 그 수준의 종가를 한 번이라도 볼 확률 = 2 × (1 − Φ(ln(수준 ÷ 체결가) ÷ (σ√n)))  — 반사 원리
        seg = s.close[xb:last + 1]
        if len(seg) >= 6:
            lr = np.diff(np.log(np.concatenate([[px], seg])))
            sg = float(lr.std(ddof=1)) * np.sqrt(len(lr))
            for nm, lv in (("e", entry), ("1r", entry + R), ("2r", entry + 2 * R)):
                if lv <= px:
                    out[f"rw_{nm}"] = 1.0
                elif sg > 0:
                    z = np.log(lv / px) / sg
                    out[f"rw_{nm}"] = float(2.0 * (1.0 - 0.5 * (1.0 + math.erf(z / math.sqrt(2.0)))))
                else:
                    out[f"rw_{nm}"] = 0.0
        else:
            for nm in ("e", "1r", "2r"):
                out[f"rw_{nm}"] = np.nan
        # ② 체결 뒤 250거래일 안(창이 끝난 것만)
        if x + 250 <= nd - 1:
            j2 = int(np.searchsorted(s.dates, cal[x + 250], side="right")) - 1
            hi2 = s.high[xb:j2 + 1]
            for nm, lv in (("e", entry), ("1r", entry + R), ("2r", entry + 2 * R)):
                out[f"back250_{nm}_hi"] = bool(len(hi2) and hi2.max() >= lv)
        else:
            for nm in ("e", "1r", "2r"):
                out[f"back250_{nm}_hi"] = np.nan
    return out


def entry_features(s, si: int) -> dict:
    """신호 봉 si 까지의 자료만 쓰는 진입 때의 가격 특징(탐색용)."""
    c = s.close
    px = float(c[si])
    out = {}
    for nm, n in (("mom_1m", 21), ("mom_3m", 63), ("mom_6m", 126), ("mom_12m", 252)):
        out[nm] = float(px / c[si - n] - 1.0) * 100.0 if si >= n else np.nan
    out["vs_ma50"] = float(px / c[si - 49:si + 1].mean() - 1.0) * 100.0 if si >= 49 else np.nan
    out["vs_ma200"] = float(px / c[si - 199:si + 1].mean() - 1.0) * 100.0 if si >= 199 else np.nan
    w0 = max(0, si - 1259)
    win = c[w0:si + 1]
    lo_i = int(np.argmin(win))
    out["bars_since_low"] = float(len(win) - 1 - lo_i)
    out["off_low_pct"] = float(px / win[lo_i] - 1.0) * 100.0
    out["hist_bars"] = float(len(win))
    hi_i = int(np.argmax(win))
    out["bars_since_high"] = float(len(win) - 1 - hi_i)
    r = np.diff(np.log(c[max(0, si - 60):si + 1]))
    out["rvol_60"] = float(r.std(ddof=1) * np.sqrt(252.0) * 100.0) if len(r) > 20 else np.nan
    return out


# ---------------------------------------------------------------------- 코호트(달) 블록 부트스트랩
def boot_index(n: int, B: int = BOOT_B, block: int = BOOT_BLOCK, seed: int = BOOT_SEED) -> np.ndarray:
    """0..n−1 을 원형 블록으로 다시 뽑은 위치 (B × n)."""
    if n <= 0:
        return np.zeros((B, 0), dtype=int)
    if n < 2 * block:                       # 코호트가 적으면(계좌가 산 달 등) 블록을 줄여 최소 세 덩어리를 만든다
        block = max(1, n // 3)
    rng = np.random.default_rng(seed)
    nb = int(np.ceil(n / block))
    starts = rng.integers(0, n, size=(B, nb))
    return ((starts[:, :, None] + np.arange(block)[None, None, :]) % n).reshape(B, -1)[:, :n]


def boot_mean(x, block: int = BOOT_BLOCK, B: int = BOOT_B) -> dict:
    """코호트 값 x(시간 순, NaN 은 뺀다)의 평균과 95% 범위."""
    x = np.asarray(x, dtype=float)
    x = x[np.isfinite(x)]
    n = len(x)
    if n == 0:
        return {"mean": np.nan, "lo": np.nan, "hi": np.nan, "n": 0}
    if n < 3:
        return {"mean": float(x.mean()), "lo": np.nan, "hi": np.nan, "n": n}
    ix = boot_index(n, B, block)
    m = x[ix].mean(axis=1)
    return {"mean": float(x.mean()), "lo": float(np.quantile(m, 0.025)), "hi": float(np.quantile(m, 0.975)), "n": n}


def boot_ratio(num, den, block: int = BOOT_BLOCK, B: int = BOOT_B) -> dict:
    """Σ분자 ÷ Σ분모(코호트별 합)의 값과 95% 범위 — 군집(코호트) 부트스트랩."""
    num, den = np.asarray(num, dtype=float), np.asarray(den, dtype=float)
    ok = den > 0
    num, den = num[ok], den[ok]
    n = len(den)
    if n == 0:
        return {"mean": np.nan, "lo": np.nan, "hi": np.nan, "n": 0}
    v = float(num.sum() / den.sum())
    if n < 3:
        return {"mean": v, "lo": np.nan, "hi": np.nan, "n": n}
    ix = boot_index(n, B, block)
    r = num[ix].sum(axis=1) / den[ix].sum(axis=1)
    return {"mean": v, "lo": float(np.quantile(r, 0.025)), "hi": float(np.quantile(r, 0.975)), "n": n}


def boot_diff_ratio(numa, dena, numb, denb, block: int = BOOT_BLOCK, B: int = BOOT_B) -> dict:
    """(ΣnumA ÷ ΣdenA) − (ΣnumB ÷ ΣdenB). 네 배열은 같은 코호트 순서(없으면 0). 군집 부트스트랩."""
    numa, dena, numb, denb = (np.asarray(x, dtype=float) for x in (numa, dena, numb, denb))
    if dena.sum() <= 0 or denb.sum() <= 0:
        return {"mean": np.nan, "lo": np.nan, "hi": np.nan, "n": 0}
    v = float(numa.sum() / dena.sum() - numb.sum() / denb.sum())
    n = len(dena)
    if n < 3:
        return {"mean": v, "lo": np.nan, "hi": np.nan, "n": n}
    ix = boot_index(n, B, block)
    with np.errstate(invalid="ignore", divide="ignore"):
        r = numa[ix].sum(axis=1) / dena[ix].sum(axis=1) - numb[ix].sum(axis=1) / denb[ix].sum(axis=1)
    r = r[np.isfinite(r)]
    return {"mean": v, "lo": float(np.quantile(r, 0.025)), "hi": float(np.quantile(r, 0.975)), "n": n}


def cluster_stat(df: pd.DataFrame, stat, by: str = "k", block: int = BOOT_BLOCK, B: int = 1000) -> dict:
    """임의의 통계(예: 분위수)를 코호트 군집 부트스트랩으로. stat(DataFrame) → float."""
    if df.empty:
        return {"mean": np.nan, "lo": np.nan, "hi": np.nan, "n": 0}
    groups = [g for _, g in df.groupby(by, sort=True)]
    v = float(stat(df))
    n = len(groups)
    if n < 3:
        return {"mean": v, "lo": np.nan, "hi": np.nan, "n": n}
    ix = boot_index(n, B, block)
    vals = np.array([stat(pd.concat([groups[i] for i in row], ignore_index=True)) for row in ix])
    vals = vals[np.isfinite(vals)]
    return {"mean": v, "lo": float(np.quantile(vals, 0.025)), "hi": float(np.quantile(vals, 0.975)), "n": n}


def cluster_mean(df: pd.DataFrame, col: str, by: str = "k", block: int = BOOT_BLOCK) -> dict:
    """포지션을 합친 평균(= Σ값 ÷ Σ건수)과 코호트 군집 부트스트랩 범위."""
    d = df[[by, col]].dropna()
    if d.empty:
        return {"mean": np.nan, "lo": np.nan, "hi": np.nan, "n": 0, "n_pos": 0}
    g = d.groupby(by)[col].agg(["sum", "count"]).sort_index()
    r = boot_ratio(g["sum"].to_numpy(dtype=float), g["count"].to_numpy(dtype=float), block)
    r["n_pos"] = int(g["count"].sum())
    return r


# ---------------------------------------------------------------------- 계좌 지표·대비
def sub_mask(dates: np.ndarray, lo: str, hi: str) -> np.ndarray:
    """일별 로그수익(길이 n−1) 가운데 (lo, hi] 에 드는 날."""
    return (dates[1:] > np.datetime64(lo)) & (dates[1:] <= np.datetime64(hi))


def ann(r: np.ndarray, spy: float) -> float:
    """연 로그수익 = 로그수익 합 ÷ 햇수(햇수 = 거래일 수 ÷ 그 줄의 연 거래일 수)."""
    return float(r.sum() / (len(r) / spy)) if len(r) else float("nan")


def mdd_of(r: np.ndarray) -> float:
    return C.mdd_from_logret(r) if len(r) else float("nan")


def level_metrics(eq: np.ndarray, dates: np.ndarray, spy: float) -> dict:
    r = C.logret(eq)
    years = float((dates[-1] - dates[0]) / np.timedelta64(1, "D")) / 365.25
    return {"total": float(eq[-1] / eq[0] - 1.0), "cagr": float((eq[-1] / eq[0]) ** (1.0 / years) - 1.0),
            "ann_log": float(r.sum() / years), "vol": float(r.std(ddof=1) * np.sqrt(spy)), "mdd": mdd_of(r), "years": years}


def _to_mat(days: list, n: int) -> tuple[np.ndarray, np.ndarray]:
    L = max(len(x) for x in days)
    mat = np.full((len(days), L), n, dtype=np.int32)          # n = 수익 0인 자리
    lens = np.empty(len(days))
    for i, ix in enumerate(days):
        mat[i, :len(ix)] = ix
        lens[i] = len(ix)
    return mat, lens


def _mdd_rows(R: np.ndarray) -> np.ndarray:
    c = np.concatenate([np.zeros((R.shape[0], 1)), np.cumsum(R, axis=1)], axis=1)
    return 1.0 - np.exp(-(np.maximum.accumulate(c, axis=1) - c).max(axis=1))


def boot_contrast(ra: np.ndarray, rb: np.ndarray, bm, spy: float, chunk: int = 400) -> dict:
    """a − b: 연 로그수익 차이와 최대 낙폭 차이의 값·95% 범위·표준오차. tmsim_core.boot_contrast 와 같은 재표본을
    행렬로 계산한 것이다(연 환산만 실제 거래일 수로 바뀌었다). bm = AMarket.boot_mat() 또는 sub_boot_mat()."""
    d = ra - rb
    out = {"d_ret": float(d.sum() / (len(d) / spy)) if len(d) else np.nan, "d_mdd": mdd_of(ra) - mdd_of(rb)}
    if bm is None:
        out.update(d_ret_lo=np.nan, d_ret_hi=np.nan, d_ret_se=np.nan, mde=np.nan, p_pos=np.nan, d_mdd_lo=np.nan, d_mdd_hi=np.nan)
        return out
    mat, lens = bm
    a0, b0 = np.append(ra, 0.0), np.append(rb, 0.0)
    B = len(lens)
    dr, dm = np.empty(B), np.empty(B)
    for i in range(0, B, chunk):
        ix = mat[i:i + chunk]
        A_, B_ = a0[ix], b0[ix]
        dr[i:i + chunk] = (A_.sum(axis=1) - B_.sum(axis=1)) / (lens[i:i + chunk] / spy)
        dm[i:i + chunk] = _mdd_rows(A_) - _mdd_rows(B_)
    lo, hi = np.quantile(dr, [0.025, 0.975])
    mlo, mhi = np.quantile(dm, [0.025, 0.975])
    se = float(dr.std(ddof=1))
    out.update(d_ret_lo=float(lo), d_ret_hi=float(hi), d_ret_se=se, mde=2.8 * se, p_pos=float((dr > 0).mean()),
               d_mdd_lo=float(mlo), d_mdd_hi=float(mhi))
    return out


def boot_ratio_days(num: np.ndarray, den: np.ndarray, bm, scale: float, chunk: int = 400) -> tuple[float, float]:
    """Σnum ÷ Σden × scale 의 95% 범위(달 블록). num·den 은 일별 배열."""
    mat, lens = bm
    n0, d0 = np.append(num, 0.0), np.append(den, 0.0)
    B = len(lens)
    v = np.empty(B)
    for i in range(0, B, chunk):
        ix = mat[i:i + chunk]
        with np.errstate(invalid="ignore", divide="ignore"):
            v[i:i + chunk] = n0[ix].sum(axis=1) / d0[ix].sum(axis=1) * scale
    v = v[np.isfinite(v)]
    return float(np.quantile(v, 0.025)), float(np.quantile(v, 0.975))


def sign_summary(vals: list[float]) -> dict:
    """줄 묶음의 부호 요약: 양(+)인 줄 수, 음(−)인 줄 수, 최소·최대. '방향' = 전부 같은 부호."""
    v = np.array([x for x in vals if x is not None and np.isfinite(x)], dtype=float)
    if not len(v):
        return {"n": 0, "n_pos": 0, "n_neg": 0, "min": np.nan, "max": np.nan, "mean": np.nan, "direction": ""}
    npos, nneg = int((v > 0).sum()), int((v < 0).sum())
    direction = "+" if npos == len(v) else ("−" if nneg == len(v) else "갈림")
    return {"n": int(len(v)), "n_pos": npos, "n_neg": nneg, "min": float(v.min()), "max": float(v.max()), "mean": float(v.mean()),
            "direction": direction}


def pct(x, d: int = 1, sign: bool = True) -> str:
    if x is None or not np.isfinite(x):
        return "—"
    return f"{x * 100:+.{d}f}%" if sign else f"{x * 100:.{d}f}%"


def pp(x, d: int = 1) -> str:
    if x is None or not np.isfinite(x):
        return "—"
    return f"{x * 100:+.{d}f}%p"


def rng_pp(lo, hi, d: int = 1) -> str:
    if lo is None or hi is None or not (np.isfinite(lo) and np.isfinite(hi)):
        return "—"
    return f"{lo * 100:+.{d}f} ~ {hi * 100:+.{d}f}"
