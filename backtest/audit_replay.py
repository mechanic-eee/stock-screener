#!/usr/bin/env python3
"""audit_replay.py — 독립 검증(2027-01-01)의 **두 번째 구현**: 운영 매매 규칙을 계좌 하나로 재생한다.

`tmsim_core` / `exit_data` / `exit_sim` / `wopt_lib` 를 가져오지 않는다. 규칙은 운영 코드(scripts/recommend.py,
scripts/position_size.py, scripts/to_watchlist.py, src/screener/trading/rules.py·service.py, src/screener/indicators.py,
src/screener/filters/*.py)와 사전 등록 §1을 내가 읽고 옮긴 것이다. 구조도 다르다: 저쪽은 포지션 경로를 미리 계산해
배열에 더하지만, 여기는 **하루씩** 장 시작(매도·매수) → 장 마감(손절 판정·만기·평가) → 신호일 처리 순으로 돈다.

입력: 월말 후보 패널과 수정 OHLC(parquet), 지수 종가. 출력은 부르는 쪽이 정한다(이 파일은 함수만 갖는다).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
EXP = ROOT / "exports"

# src/screener/filters/{drawdown,atr_risk,fundamental,altman_z,piotroski,gross_profit}.py 의 weight= 값
WEIGHTS = {"drawdown": 0.10, "atr_risk": 0.20, "fundamental": 0.25, "altman_z": 0.18, "piotroski": 0.20, "gross_profit": 0.10}
FUND4 = ("fundamental", "altman_z", "piotroski", "gross_profit")      # src/screener/engine.py FUND4
COST = {"KR": (0.0015, 0.0030), "US": (0.0015, 0.0015)}                # recommend.py COST_NOTE (매수, 매도)
TOP_N = 15            # recommend.py --top
ATR_MAX = 8.0         # recommend.py --atr-max
ALT_FLOOR, PIO_FLOOR = 1.1, 2.0     # recommend.apply_gates
STOP_MULT = 2.5       # recommend.py --stop-atr-mult
HOLD_DAYS = 250       # 설계 §1 단계 7
T2_AFTER = 15         # 사전 등록 해석 5: 15번째 거래 봉
ENTRY_WAIT = 5        # 사전 등록 해석 2
STALE_DAYS = 7
MIN_BARS = 60


def atr_risk_curve(x: float) -> float:
    """src/screener/scoring.py atr_risk_score: (2,100) (4,70) (7,40) (12,10) (15,0) 선형 보간."""
    pts = [(2.0, 100.0), (4.0, 70.0), (7.0, 40.0), (12.0, 10.0), (15.0, 0.0)]
    if x <= pts[0][0]:
        return pts[0][1]
    if x >= pts[-1][0]:
        return pts[-1][1]
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        if x0 <= x <= x1:
            return y0 + (x - x0) / (x1 - x0) * (y1 - y0)
    return pts[-1][1]


def wilder_atr(h: np.ndarray, l: np.ndarray, c: np.ndarray, n: int = 14) -> np.ndarray:
    """indicators.atr: TR = max(고−저, |고−전일종가|, |저−전일종가|), 첫 봉은 고−저. Wilder 평활(α = 1/n, 첫 값 = 첫 TR)."""
    tr = np.empty(len(c))
    tr[0] = abs(h[0] - l[0])
    pc = c[:-1]
    tr[1:] = np.maximum(np.maximum(np.abs(h[1:] - l[1:]), np.abs(h[1:] - pc)), np.abs(l[1:] - pc))
    out = np.empty(len(c))
    a = tr[0]
    out[0] = a
    k = 1.0 / n
    for i in range(1, len(c)):
        a = a + k * (tr[i] - a)
        out[i] = a
    return out


class Stock:
    __slots__ = ("dates", "o", "h", "l", "c", "atr", "day", "pos_of_day", "has_bar")


@dataclass
class Cand:
    ticker: str
    rank: int
    score: float
    si: int
    ei: int
    atr: float
    atr_pct: float
    sig_close: float


@dataclass
class Rules:
    name: str = "B0"
    regime: str = "on"               # on | off | half
    heat_cap: float | None = 6.0     # %
    max_pos: int = 6
    risk: float = 0.01
    max_w: float = 0.15
    stop: bool = True
    quarterly: bool = False
    # 아래는 민감도(운영 규칙이 아니라 검증용)
    stop_anchor: str = "entry"       # entry = 진입가 − 2.5ATR (사전 등록) | signal = 신호일 종가 − 2.5ATR (to_watchlist 초안)
    no_reentry_months: int = 0       # 손절된 종목을 다시 사지 않는 달 수(0 = 제한 없음 = 사전 등록)
    delist_haircut: float = 0.0      # 상폐로 끝난 포지션의 마지막 종가에 곱하는 할인(0 = 마지막 종가 그대로)
    heat_basis: str = "price"        # price = (현재가 − 손절가) 운영 코드 | entry = (진입가 − 손절가) 설계 문서
    t2_strict: bool = False          # 2차 트랜치 봉이 창의 마지막 봉이면 사지 않는다(저쪽 구현의 가장자리 조건)


VARIANTS = [Rules("B0"), Rules("REG_OFF", regime="off"), Rules("REG_HALF", regime="half"), Rules("HEAT_OFF", heat_cap=None),
            Rules("MAX10", max_pos=10), Rules("MAX10_R06", max_pos=10, risk=0.006), Rules("QTR", quarterly=True),
            Rules("NOSTOP", stop=False)]


@dataclass
class Position:
    ticker: str
    k: int                    # 신호 달 번호
    st: Stock
    ei: int                   # 진입 봉
    entry: float
    stop: float
    atr: float
    plan: float               # 계획 수량(두 트랜치 합)
    hz: int                   # 시간 청산 달력일 번호
    sh: float = 0.0
    sh1: float = 0.0
    sh2: float = 0.0
    px2: float = 0.0
    trig_bar: int = -1        # 종가 ≤ 손절가가 처음 나온 봉(-1 = 없음)
    t1_done: bool = False
    t2_tried: bool = False
    exit_day: int = -1
    exit_px: float = float("nan")
    kind: str = "open"
    entry_day: int = -1


class World:
    """한 시장의 자료: 달력·지수·레짐, 종목별 봉과 ATR, 월말별 후보."""

    def __init__(self, mk: str, tmdir: Path, rank_mode: str = "study", atr_score: str = "panel", drop_failed: bool = False,
                 panel: pd.DataFrame | None = None):
        self.mk = mk
        b = pd.read_parquet(EXP / "wopt_bench.parquet")
        b = b[b["market"] == mk].sort_values("date")
        self.cal = pd.to_datetime(b["date"]).to_numpy(dtype="datetime64[ns]")
        self.index = b["close"].to_numpy(dtype=float)
        self.nd = len(self.cal)
        # recommend._regime: last >= s.tail(200).mean()
        ma = np.full(self.nd, np.nan)
        cs = np.concatenate([[0.0], np.cumsum(self.index)])
        ma[199:] = (cs[200:] - cs[:-200]) / 200.0
        self.ma200 = ma
        self.above = np.where(np.isnan(ma), False, self.index >= ma)
        o = pd.read_parquet(tmdir / f"ohlc_{mk}.parquet")
        o["date"] = pd.to_datetime(o["date"])
        o = o[o["kind"] != "halt"].sort_values(["ticker", "date"])
        self.stocks: dict[str, Stock] = {}
        for t, g in o.groupby("ticker", sort=False):
            s = Stock()
            s.dates = g["date"].to_numpy(dtype="datetime64[ns]")
            s.o, s.h, s.l, s.c = (g[x].to_numpy(dtype=float) for x in ("open", "high", "low", "close"))
            s.atr = wilder_atr(s.h, s.l, s.c, 14)
            s.day = np.searchsorted(self.cal, s.dates, side="left")                 # 그 봉이 놓이는 달력일 번호
            s.pos_of_day = np.searchsorted(s.dates, self.cal, side="right") - 1      # 달력일 d까지의 마지막 봉
            s.has_bar = np.zeros(self.nd, dtype=bool)
            ok = s.day < self.nd
            s.has_bar[s.day[ok]] = True
            self.stocks[t] = s
        self.end_guard = self.cal[-1] - np.timedelta64(5, "D")
        p = (panel if panel is not None else pd.read_parquet(tmdir / f"panel_{mk}.parquet")).copy()
        p["date"] = pd.to_datetime(p["date"])
        self.panel = p
        self._candidates(p.copy(), rank_mode, atr_score, drop_failed)

    def recandidate(self, rank_mode: str = "study", atr_score: str = "panel", drop_failed: bool = False,
                    panel: pd.DataFrame | None = None) -> "World":
        """같은 시세로 후보만 다시 만든다(순위 방식·ATR 점수 정의·패널을 바꿔 보는 민감도용)."""
        if panel is not None:
            panel = panel.copy()
            panel["date"] = pd.to_datetime(panel["date"])
            self.panel = panel
        self._candidates(self.panel.copy(), rank_mode, atr_score, drop_failed)
        return self

    # ---- 후보
    def _candidates(self, p: pd.DataFrame, rank_mode: str, atr_score: str, drop_failed: bool) -> None:
        keys = list(WEIGHTS)
        w = np.array([WEIGHTS[k] for k in keys])
        if atr_score == "ohlc":            # 순위의 ATR 점수를 운영 정의(OHLC true range)로 바꾼다
            pct = np.full(len(p), np.nan)
            for i, (t, T) in enumerate(zip(p["ticker"].to_numpy(), p["date"].to_numpy())):
                s = self.stocks.get(t)
                if s is None:
                    continue
                si = int(np.searchsorted(s.dates, T, side="right")) - 1
                if si < 14:
                    continue
                pct[i] = s.atr[si] / s.c[si] * 100.0
            # OHLC가 없는 종목(재무가 한 번도 없던 종목은 OHLC 캐시에 없다)은 종가 ATR% × (두 정의의 중앙 비율)로 어림한다.
            # 그런 종목은 어차피 후보가 못 되고, 운영 순서(ops)에서 상위 15 자리를 차지하는지에만 쓰인다.
            co = p["_val_atr_risk"].to_numpy(dtype=float)
            both = np.isfinite(pct) & np.isfinite(co) & (co > 0)
            self.atr_ratio_median = float(np.median(pct[both] / co[both])) if both.any() else float("nan")
            approx = np.where(np.isfinite(pct), pct, co * self.atr_ratio_median)
            p["_atr_pct_ohlc"] = pct
            p["_score_atr_risk_ohlc"] = [atr_risk_curve(x) if np.isfinite(x) else np.nan for x in approx]
        S = np.column_stack([p["_score_atr_risk_ohlc" if (k == "atr_risk" and atr_score == "ohlc") else f"_score_{k}"].to_numpy(dtype=float)
                             for k in keys])
        have = ~np.isnan(S)
        den = have.astype(float) @ w
        with np.errstate(invalid="ignore", divide="ignore"):
            p["L"] = np.where(den > 1e-12, (np.where(have, S, 0.0) @ w) / den, np.nan)
        p["fund4"] = p[[f"_score_{k}" for k in FUND4]].notna().all(axis=1)
        if drop_failed:                    # engine.apply_filters: passed=False 인 종목은 순위표에 없다
            p = p[p["_pass_fundamental"].fillna(True).astype(bool)]
        p = p[p["L"].notna()]
        p = p.sort_values(["date", "L", "ticker"], ascending=[True, False, True])
        if rank_mode == "study":           # 사전 등록 해석 2: 펀더 4신호가 있는 종목 안에서 순위
            p = p[p["fund4"]].copy()
            p["rank"] = p.groupby("date").cumcount() + 1
        elif rank_mode == "ops":           # 운영: 전체에서 순위 → 상위 15 → 그 안의 결측 탈락
            p = p.copy()
            p["rank"] = p.groupby("date").cumcount() + 1
        else:
            raise ValueError(rank_mode)
        self.months: list[pd.Timestamp] = []
        self.cp: list[int] = []
        self.top: list[list[Cand]] = []
        self.pool: list[list[Cand]] = []
        self.n_top_missing: list[int] = []
        alt = p["_val_altman_z"].to_numpy(dtype=float)
        pio = p["_val_piotroski"].to_numpy(dtype=float)
        p = p.assign(_alt=alt, _pio=pio)
        for T, g in p.groupby("date", sort=True):
            Tn = np.datetime64(T)
            cp = int(np.searchsorted(self.cal, Tn, side="right")) - 1
            top, pool, miss = [], [], 0
            for t, rk, L, f4, a, f in zip(g["ticker"], g["rank"], g["L"], g["fund4"], g["_alt"], g["_pio"]):
                if not f4:
                    if rk <= TOP_N:
                        miss += 1
                    continue
                s = self.stocks.get(t)
                if s is None:
                    continue
                si = int(np.searchsorted(s.dates, Tn, side="right")) - 1
                if si < MIN_BARS:
                    continue
                if (T - pd.Timestamp(s.dates[si])).days > STALE_DAYS:
                    continue
                atr = float(s.atr[si])
                atr_pct = atr / s.c[si] * 100.0
                if not (atr_pct <= ATR_MAX):
                    continue
                if a < ALT_FLOOR and f <= PIO_FLOOR:
                    continue
                ei = si + 1
                if ei >= len(s.dates) or cp + ENTRY_WAIT >= self.nd or s.dates[ei] > self.cal[cp + ENTRY_WAIT]:
                    continue
                c = Cand(t, int(rk), float(L), si, ei, atr, atr_pct, float(s.c[si]))
                pool.append(c)
                if rk <= TOP_N:
                    top.append(c)
            self.months.append(pd.Timestamp(T))
            self.cp.append(cp)
            self.top.append(top)
            self.pool.append(pool)
            self.n_top_missing.append(miss)

    def ranked(self):
        return lambda k: self.top[k]

    def random(self, seed: int):
        """사전 등록 §3: numpy.random.default_rng([시드, 진입 날짜 번호]) 의 순열, 상위 후보와 같은 개수."""
        def f(k: int):
            n = len(self.top[k])
            if n == 0:
                return []
            order = np.random.default_rng([seed, k]).permutation(len(self.pool[k]))[:n]
            return [self.pool[k][i] for i in order]
        return f

    # ---- 계좌
    def run(self, rules: Rules, picks, want_detail: bool = True) -> dict:
        cb, cs = COST[self.mk]
        cal, nd = self.cal, self.nd
        sig_of_day = {self.cp[k]: k for k in range(len(self.cp)) if (not rules.quarterly or self.months[k].month in (3, 6, 9, 12))}
        d0 = self.cp[0]
        cash = 1.0
        costs = 0.0
        book: list[Position] = []
        closed: list[Position] = []
        equity = np.empty(nd - d0)
        invested = np.empty(nd - d0)
        cash_path = np.empty(nd - d0)
        log = []
        stopped_at: dict[str, int] = {}          # ticker -> 손절된 신호 달 번호(재진입 제한 민감도용)
        min_cash = cash
        for d in range(d0, nd):
            # ---------------- 장 시작: 손절 매도 먼저, 그다음 매수
            for q in list(book):
                st = q.st
                if not st.has_bar[d] or q.trig_bar < 0 or not rules.stop:
                    continue
                bi = int(st.pos_of_day[d])
                if bi > q.trig_bar and q.sh > 0:
                    px = st.o[bi]
                    gross = q.sh * px
                    cash += gross * (1 - cs)
                    costs += gross * cs
                    q.exit_day, q.exit_px, q.kind = d, px, "stop"
                    book.remove(q)
                    closed.append(q)
                    stopped_at[q.ticker] = q.k
            for q in list(book):
                st = q.st
                if not st.has_bar[d]:
                    continue
                bi = int(st.pos_of_day[d])
                if bi == q.ei and not q.t1_done:
                    q.t1_done = True
                    want = q.plan / 2.0
                    px = st.o[bi]
                    sh = min(want, max(0.0, cash / (px * (1 + cb))))
                    if sh <= 1e-12:
                        book.remove(q)           # 현금이 없어 1차를 못 샀다 → 포지션 없음
                        continue
                    cash -= sh * px * (1 + cb)
                    costs += sh * px * cb
                    q.sh += sh
                    q.sh1 = sh
                    q.entry_day = d
                elif bi == q.ei + T2_AFTER and q.t1_done and not q.t2_tried:
                    q.t2_tried = True
                    # 사전 등록 해석 5: 전날 종가까지 손절이 발동하지 않았으면 산다. 만기일 당일에는 사지 않는다.
                    # (t2_strict = 저쪽 구현의 가장자리 조건: 이 봉이 창의 마지막 봉이면 사지 않는다 — 차이를 가를 때만 켠다)
                    if (q.trig_bar < 0 or not rules.stop) and d < q.hz and (not rules.t2_strict or bi < self._last_bar_in_window(q)):
                        want = q.plan / 2.0
                        px = st.o[bi]
                        sh = min(want, max(0.0, cash / (px * (1 + cb))))
                        if sh > 1e-12:
                            cash -= sh * px * (1 + cb)
                            costs += sh * px * cb
                            q.sh += sh
                            q.sh2, q.px2 = sh, px
            # ---------------- 장 마감: 손절 판정, 만기, 상폐
            for q in list(book):
                st = q.st
                bi = int(st.pos_of_day[d])
                if st.has_bar[d] and bi >= q.ei and q.trig_bar < 0 and q.stop > 0 and st.c[bi] <= q.stop:
                    q.trig_bar = bi              # rules.evaluate: 종가 ≤ 손절가 → 다음 봉에 매도
                gone = (bi == len(st.dates) - 1) and (st.dates[-1] < self.end_guard) and st.has_bar[d]
                if d == q.hz or gone:
                    if q.sh <= 0:
                        book.remove(q)
                        continue
                    px = st.c[bi]
                    kind = "time"
                    if gone and d != q.hz:
                        kind = "delist"
                        px = px * (1.0 - rules.delist_haircut)
                    elif gone:
                        kind = "delist"
                        px = px * (1.0 - rules.delist_haircut)
                    gross = q.sh * px
                    cash += gross * (1 - cs)
                    costs += gross * cs
                    q.exit_day, q.exit_px, q.kind = d, px, kind
                    book.remove(q)
                    closed.append(q)
            pos_val = 0.0
            for q in book:
                if q.sh > 0:
                    pos_val += q.sh * q.st.c[int(q.st.pos_of_day[d])]
            eq = cash + pos_val
            equity[d - d0] = eq
            invested[d - d0] = pos_val / eq
            cash_path[d - d0] = cash
            min_cash = min(min_cash, cash)
            # ---------------- 신호일
            k = sig_of_day.get(d)
            if k is None:
                continue
            above = bool(self.above[d])
            n_hold, risk = 0, 0.0
            for q in book:
                if rules.stop and q.trig_bar >= 0:
                    continue                     # 오늘 종가까지 손절 발동 → 내일 팔린다
                n_hold += 1
                ref = q.st.c[int(q.st.pos_of_day[d])] if rules.heat_basis == "price" else q.entry
                risk += max(0.0, ref - q.stop) * q.sh
            rec = {"date": str(self.months[k].date()), "above": above, "n_hold": n_hold, "heat": risk / eq * 100.0,
                   "invested": pos_val / eq, "bought": 0, "why": "filled"}
            log.append(rec)
            if rules.regime == "on" and not above:
                rec["why"] = "regime"
                continue
            mult = 0.5 if (rules.regime == "half" and not above) else 1.0
            held = {q.ticker for q in book}
            exhausted = True
            for c in picks(k):
                if n_hold >= rules.max_pos:
                    rec["why"] = "full"
                    exhausted = False
                    break
                if rules.heat_cap is not None and risk / eq * 100.0 > rules.heat_cap + 1e-9:
                    rec["why"] = "heat"
                    exhausted = False
                    break
                if c.ticker in held:
                    continue
                if rules.no_reentry_months and c.ticker in stopped_at and k - stopped_at[c.ticker] <= rules.no_reentry_months:
                    continue
                st = self.stocks[c.ticker]
                entry = float(st.o[c.ei])
                stop = (entry if rules.stop_anchor == "entry" else c.sig_close) - STOP_MULT * c.atr
                dist = entry - stop
                if dist <= 0:
                    continue
                plan = min(eq * rules.risk / dist, eq * rules.max_w / entry) * mult
                q = Position(c.ticker, k, st, c.ei, entry, stop, c.atr, plan, hz=d + HOLD_DAYS)
                book.append(q)
                held.add(c.ticker)
                n_hold += 1
                risk += plan * dist
                rec["bought"] += 1
            if exhausted and n_hold < rules.max_pos:
                rec["why"] = "cands_exhausted"
        out = {"equity": equity, "invested": invested, "cash": cash_path, "min_cash": min_cash, "costs": costs, "d0": d0}
        if want_detail:
            allpos = closed + [q for q in book if q.sh > 0]
            trades = []
            for q in sorted(allpos, key=lambda x: (x.k, x.entry_day)):
                last_px = q.exit_px if q.kind != "open" else q.st.c[int(q.st.pos_of_day[nd - 1])]
                cost1, cost2 = q.sh1 * q.entry, q.sh2 * q.px2
                pnl = q.sh1 * (last_px - q.entry) + q.sh2 * (last_px - q.px2)
                trades.append({"signal": str(self.months[q.k].date()), "ticker": q.ticker,
                               "entry_date": str(pd.Timestamp(cal[q.entry_day]).date()),
                               "exit_date": str(pd.Timestamp(cal[q.exit_day if q.kind != "open" else nd - 1]).date()),
                               "kind": q.kind, "entry": q.entry, "exit": last_px, "t2": bool(q.sh2 > 0),
                               "weight1": cost1, "weight2": cost2, "ret": pnl / (cost1 + cost2), "pnl": pnl,
                               "stop": q.stop, "atr": q.atr})
            out["trades"] = trades
            out["log"] = log
            out["pnl_sum"] = sum(t["pnl"] for t in trades)
        return out

    def _last_bar_in_window(self, q: Position) -> int:
        """만기일(또는 달력 끝)까지의 마지막 봉 번호."""
        return int(q.st.pos_of_day[min(q.hz, self.nd - 1)])


# ---------------------------------------------------------------- 지표
def metrics(eq: np.ndarray, dates: np.ndarray) -> dict:
    years = float((dates[-1] - dates[0]) / np.timedelta64(1, "D")) / 365.25
    peak = np.maximum.accumulate(eq)
    dd = 1.0 - eq / peak
    r = np.diff(np.log(eq))
    return {"total": float(eq[-1] / eq[0] - 1), "cagr": float((eq[-1] / eq[0]) ** (1 / years) - 1), "mdd": float(dd.max()),
            "vol": float(r.std(ddof=1) * np.sqrt(252.0)), "years": years, "ann_log": float(r.sum() / (len(r) / 252.0))}
