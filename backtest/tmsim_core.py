#!/usr/bin/env python3
"""tmsim_core.py — 매매법을 **계좌 하나**로 돌리는 시뮬레이터(2027-01-01). I/O는 캐시 읽기뿐, 네트워크 없음.

사전 등록: exports/trading_method_prereg_2027-01-01.md (규칙의 출처와 해석은 거기 §1).

  진입 날짜(월말 T)  →  후보(펀더 4신호가 있는 종목의 L 순위 15위 안 + ATR ≤ 8% + 부도 이중확인 + 살 수 있음)
  →  순위 순으로 빈 자리 채우기(보유 수 < 상한, 히트 ≤ 한도, 레짐)  →  다음 거래 봉 시가에 1차(절반), 15봉 뒤 시가에 2차
  →  손절 = 진입가 − 2.5×ATR, 종가 판정·다음 봉 시가 매도  →  250 시장 거래일째 종가에 시간 청산  →  날마다 평가.

포지션 하나의 경로(언제 얼마에 나가는가)는 계좌와 무관하므로 먼저 계산해 둔다. 종가 손절은 배열 연산으로 찾고,
그것이 backtest/exit_sim.simulate(= screener.trading.rules.evaluate 를 봉마다 부른 것)와 같은 체결을 내는지는
`verify_paths` 가 대조한다.
"""
from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path as FsPath

import numpy as np
import pandas as pd

ROOT = FsPath(__file__).resolve().parent.parent
EXP = ROOT / "exports"
TM = EXP / "exit_ohlc_cache" / "tmsim"
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(FsPath(__file__).resolve().parent))

import exit_data as D  # noqa: E402
import exit_sim as X  # noqa: E402
import wopt_lib as WL  # noqa: E402
from screener.trading import rules as R  # noqa: E402

COSTS = {"KR": (0.0015, 0.0030), "US": (0.0015, 0.0015)}     # (매수, 매도) — recommend.py COST_NOTE
RANK_CUT, ATR_GATE, STOP_K, HOLD, T2_BARS = 15, 8.0, 2.5, 250, 15
ENTRY_WAIT, STALE_DAYS, MIN_BARS = 5, 7, 60
ALT_FLOOR, PIO_FLOOR = 1.1, 2.0
BOOT_B, BOOT_BLOCK, BOOT_SEED = 5000, 12, 20270101


@dataclass(frozen=True)
class Cfg:
    name: str
    regime: str = "on"            # on | off | half
    heat: float | None = 6.0      # 히트 한도(%). None = 없음
    max_pos: int = 6
    risk: float = 0.01
    max_w: float = 0.15
    stop: bool = True
    quarterly: bool = False


VARIANTS = [Cfg("B0"), Cfg("REG_OFF", regime="off"), Cfg("REG_HALF", regime="half"), Cfg("HEAT_OFF", heat=None),
            Cfg("MAX10", max_pos=10), Cfg("MAX10_R06", max_pos=10, risk=0.006), Cfg("QTR", quarterly=True),
            Cfg("NOSTOP", stop=False)]


@dataclass(frozen=True)
class Cand:
    ticker: str
    rank: int
    L: float
    si: int
    ei: int
    atr: float
    atr_pct: float


class PathRec:
    __slots__ = ("ticker", "entry", "atr", "stop", "e0", "x", "exit_px", "kind", "trig", "t2", "t2_px", "cl", "ei",
                 "last", "trig_rel")


class Pos:
    __slots__ = ("p", "sh", "sh1", "sh2", "b2", "dead", "k")

    def __init__(self, p: PathRec, k: int):
        self.p, self.sh, self.sh1, self.sh2, self.b2, self.dead, self.k = p, 0.0, 0.0, 0.0, -1, False, k


class Market:
    def __init__(self, mk: str, ohlc: FsPath | None = None, panel: FsPath | None = None):
        self.mk = mk
        df = pd.read_parquet(ohlc or TM / f"ohlc_{mk}.parquet")
        df["date"] = pd.to_datetime(df["date"])
        self.series = {t: D.Series(t, g) for t, g in df.sort_values(["ticker", "date"]).groupby("ticker", sort=False)}
        b = pd.read_parquet(EXP / "wopt_bench.parquet")
        b = b[b["market"] == mk].sort_values("date")
        self.cal = pd.to_datetime(b["date"]).to_numpy(dtype="datetime64[ns]")
        self.bench = b["close"].to_numpy(dtype=float)
        s = pd.Series(self.bench)
        ma = s.rolling(200).mean()
        self.regime = (s >= ma).to_numpy()            # recommend._regime: 종가 ≥ 최근 200거래일 평균
        self.reg_dist = (s / ma - 1.0).to_numpy() * 100.0
        self.nd = len(self.cal)
        self.end_guard = self.cal[-1] - np.timedelta64(5, "D")
        self._paths: dict = {}
        self._build(pd.read_parquet(panel or TM / f"panel_{mk}.parquet"))

    # ------------------------------------------------------------------ 후보
    def _build(self, p: pd.DataFrame) -> None:
        p = p.copy()
        p["date"] = pd.to_datetime(p["date"])
        S = p[[f"_score_{k}" for k in D.L_KEYS]].to_numpy(dtype=float)
        p["L"] = WL.composite(S, D.l_weights())
        p["fund4"] = p[[f"_score_{k}" for k in D.FUND4]].notna().all(axis=1).to_numpy()
        n_cohort = p.groupby("date").size()
        q = p[p["fund4"] & p["L"].notna()].sort_values(["date", "L", "ticker"], ascending=[True, False, True])
        q["rank"] = q.groupby("date").cumcount() + 1
        q["alt"], q["pio"] = q["_val_altman_z"].astype(float), q["_val_piotroski"].astype(float)   # itertuples 는 _로 시작하는 열 이름을 바꾼다
        self.dates, self.cp, self.top, self.pool, audit = [], [], [], [], []
        for T, g in q.groupby("date", sort=True):
            cp = int(np.searchsorted(self.cal, np.datetime64(T), side="right")) - 1
            a = {"market": self.mk, "date": T, "n_cohort": int(n_cohort[T]), "n_fund4": len(g), "top_no_series": 0,
                 "top_stale": 0, "top_atr_gate": 0, "top_distress": 0, "top_no_entry": 0}
            top, pool = [], []
            for r in g.itertuples():
                is_top = r.rank <= RANK_CUT
                s = self.series.get(r.ticker)
                si = -1 if s is None else int(np.searchsorted(s.dates, np.datetime64(T), side="right")) - 1
                why = None
                if si < MIN_BARS:
                    why = "top_no_series"
                elif (T - pd.Timestamp(s.dates[si])).days > STALE_DAYS:
                    why = "top_stale"
                else:
                    atr = float(s.atr14[si])
                    atr_pct = atr / s.close[si] * 100.0
                    ei = si + 1
                    if not (atr_pct <= ATR_GATE):
                        why = "top_atr_gate"
                    elif r.alt < ALT_FLOOR and r.pio <= PIO_FLOOR:
                        why = "top_distress"
                    elif ei >= len(s.dates) or cp + ENTRY_WAIT >= self.nd or s.dates[ei] > self.cal[cp + ENTRY_WAIT]:
                        why = "top_no_entry"
                if why:
                    if is_top:
                        a[why] += 1
                    continue
                c = Cand(r.ticker, int(r.rank), float(r.L), si, ei, atr, atr_pct)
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

    # ------------------------------------------------------------------ 포지션 경로
    def path(self, c: Cand, k: int, stop: bool) -> PathRec:
        key = (c.ticker, k, stop)
        p = self._paths.get(key)
        if p is not None:
            return p
        s, cal, cp = self.series[c.ticker], self.cal, self.cp[k]
        hz = cp + HOLD
        last = int(np.searchsorted(s.dates, cal[min(hz, self.nd - 1)], side="right")) - 1
        ei = c.ei
        closes = s.close[ei:last + 1]
        n = len(closes)
        p = PathRec()
        p.ticker, p.entry, p.atr, p.ei, p.last = c.ticker, float(s.open[ei]), c.atr, ei, last
        p.stop = p.entry - STOP_K * c.atr
        trig = -1
        if stop and p.stop > 0:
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
        if n > T2_BARS + 1 and (trig < 0 or trig >= T2_BARS):
            tb = ei + T2_BARS
            t2 = int(np.searchsorted(cal, s.dates[tb]))
            if t2 < p.x:
                p.t2, p.t2_px = t2, float(s.open[tb])
        p.cl = s.close[np.searchsorted(s.dates, cal[p.e0:p.x + 1], side="right") - 1]
        self._paths[key] = p
        return p

    def verify_paths(self, stop: bool = True) -> dict:
        """순위 상위 후보 전부: 배열 연산 경로 == exit_sim.simulate(rules.evaluate) 의 체결."""
        spec = X.ExitSpec(name="S25" if stop else "H0", stop_k=STOP_K if stop else None)
        n = bad = 0
        for k, top in enumerate(self.top):
            for c in top:
                p = self.path(c, k, stop)
                s = self.series[c.ticker]
                sl = slice(p.ei, p.last + 1)
                bars = [R.Bar(pd.Timestamp(d).date(), float(o), float(h), float(l), float(cl)) for d, o, h, l, cl in
                        zip(s.dates[sl], s.open[sl], s.high[sl], s.low[sl], s.close[sl])]
                res = X.simulate(bars, c.atr, spec, market=self.mk, ticker=c.ticker)
                sf = res.stop_fill()
                n += 1
                if sf is not None:
                    ok = p.kind == "stop" and sf.i == p.trig_rel + 1 and abs(sf.price - p.exit_px) < 1e-9 and sf.trigger_i == p.trig_rel
                else:
                    ok = p.kind != "stop" and abs(res.fills[-1].price - p.exit_px) < 1e-9 and \
                        (res.trigger_i is None) == (p.trig_rel < 0)
                bad += 0 if ok else 1
        return {"compared": n, "mismatch": bad}

    # ------------------------------------------------------------------ 계좌
    def run(self, cfg: Cfg, picks, detail: bool = False) -> dict:
        cal_n, cp = self.nd, self.cp
        cb, cs = COSTS[self.mk]
        sig = {cp[k]: k for k in range(len(cp)) if not cfg.quarterly or self.dates[k].month in (3, 6, 9, 12)}
        d0 = cp[0]
        cash, cost_paid = 1.0, 0.0
        cash_arr = np.empty(cal_n - d0)
        inv = np.zeros(cal_n - d0)
        buys: dict[int, list] = {}
        sells: dict[int, list] = {}
        closes_: dict[int, list] = {}
        active: list[Pos] = []
        done: list[Pos] = []
        trace: list[dict] = []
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
                    q.sh += sh
                    p = q.p
                    end = p.x + 1 if p.kind == "open" else p.x
                    if tr == 1:
                        q.sh1 = sh
                        done.append(q)
                    else:
                        q.sh2, q.b2 = sh, d
                    if end > d:
                        inv[d - d0:end - d0] += sh * p.cl[d - p.e0:end - p.e0]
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
                    continue                                   # 오늘 종가까지 손절 발동 → 내일 시가에 나간다
                n_hold += 1
                risk_sum += max(0.0, c_d - p.stop) * q.sh
            held = {q.p.ticker for q in active}
            if detail:
                tr = {"date": str(self.dates[k].date()), "above": above, "n_hold": n_hold, "heat": risk_sum / E * 100.0,
                      "invested": 1.0 - cash / E, "bought": 0, "why": "filled"}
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
                if detail:
                    tr["bought"] += 1
                p = self.path(c, k, cfg.stop)
                plan = min(E * cfg.risk / (STOP_K * c.atr), E * cfg.max_w / p.entry) * mult
                q = Pos(p, k)
                buys.setdefault(p.e0, []).append((q, plan / 2, p.entry, 1))
                if p.t2 != -1:
                    buys.setdefault(p.t2, []).append((q, plan / 2, p.t2_px, 2))
                if p.kind == "stop":
                    sells.setdefault(p.x, []).append(q)
                elif p.kind != "open":
                    closes_.setdefault(p.x, []).append(q)
                active.append(q)
                held.add(c.ticker)
                n_hold += 1
                risk_sum += plan * STOP_K * c.atr
            else:
                if detail and n_hold < cfg.max_pos:
                    tr["why"] = "cands_exhausted"
        eq = cash_arr + inv
        out = {"equity": eq, "min_cash": min_cash}
        if detail:
            pnl = sum(q.sh1 * (q.p.exit_px - q.p.entry) + q.sh2 * (q.p.exit_px - q.p.t2_px) for q in done)
            kinds = pd.Series([q.p.kind for q in done]).value_counts().to_dict() if done else {}
            closed = [q for q in done if q.p.kind != "open"]
            out.update(invested=inv / eq, cost_paid=cost_paid, n_pos=len(done), kinds=kinds, trace=trace,
                       n_t2=sum(1 for q in done if q.sh2 > 0),
                       hold_days=float(np.mean([self.cal[q.p.x] - self.cal[q.p.e0] for q in closed]) / np.timedelta64(1, "D")) if closed else float("nan"),
                       hold_sessions=float(np.mean([q.p.x - q.p.e0 for q in closed])) if closed else float("nan"),
                       identity_gap=float(eq[-1] - (1.0 + pnl - cost_paid)),
                       trades=[{"signal": str(self.dates[q.k].date()), "ticker": q.p.ticker, "entry_date": str(pd.Timestamp(self.cal[q.p.e0]).date()),
                                "exit_date": str(pd.Timestamp(self.cal[q.p.x]).date()), "kind": q.p.kind, "entry": q.p.entry,
                                "exit": q.p.exit_px, "t2": bool(q.sh2 > 0),
                                "weight1": q.sh1 * q.p.entry, "weight2": q.sh2 * (q.p.t2_px if q.sh2 > 0 else 0.0),
                                "ret": (q.sh1 * (q.p.exit_px / q.p.entry - 1) * q.p.entry + (q.sh2 * (q.p.exit_px - q.p.t2_px) if q.sh2 > 0 else 0.0))
                                / (q.sh1 * q.p.entry + (q.sh2 * q.p.t2_px if q.sh2 > 0 else 0.0))} for q in done])
        return out

    def ranked(self):
        return lambda k: self.top[k]

    def random(self, seed: int):
        top, pool = self.top, self.pool

        def f(k: int):
            n = len(top[k])
            if not n:
                return []
            pl = pool[k]
            idx = np.random.default_rng([seed, k]).permutation(len(pl))[:n]
            return [pl[i] for i in idx]
        return f

    # ------------------------------------------------------------------ 부트스트랩(달 블록)
    def boot_days(self, B: int = BOOT_B, block: int = BOOT_BLOCK, seed: int = BOOT_SEED) -> list[np.ndarray]:
        """일별 로그수익 배열(길이 nd−d0−1)의 위치를, 12개월 원형 블록으로 다시 뽑은 것 B벌."""
        d0 = self.cp[0]
        edges = [c - d0 for c in self.cp] + [self.nd - 1 - d0]
        blocks = [np.arange(edges[m], edges[m + 1], dtype=np.int32) for m in range(len(self.cp))]
        blocks = [b for b in blocks if len(b)]
        M = len(blocks)
        rng = np.random.default_rng(seed)
        nb = int(np.ceil(M / block))
        starts = rng.integers(0, M, size=(B, nb))
        out = []
        for b in range(B):
            ms = ((starts[b][:, None] + np.arange(block)[None, :]) % M).reshape(-1)[:M]
            out.append(np.concatenate([blocks[m] for m in ms]))
        return out


# ---------------------------------------------------------------------- 지표
def logret(eq: np.ndarray) -> np.ndarray:
    return np.diff(np.log(eq))


def mdd_from_logret(r: np.ndarray) -> float:
    c = np.concatenate([[0.0], np.cumsum(r)])
    return float(1.0 - np.exp(-(np.maximum.accumulate(c) - c).max()))


def level_metrics(eq: np.ndarray, dates: np.ndarray) -> dict:
    r = logret(eq)
    years = float((dates[-1] - dates[0]) / np.timedelta64(1, "D")) / 365.25
    return {"total": float(eq[-1] / eq[0] - 1.0), "cagr": float((eq[-1] / eq[0]) ** (1.0 / years) - 1.0),
            "ann_log": float(r.sum() / (len(r) / 252.0)), "vol": float(r.std(ddof=1) * np.sqrt(252.0)),
            "mdd": mdd_from_logret(r), "years": years}


def boot_contrast(ra: np.ndarray, rb: np.ndarray, days: list[np.ndarray]) -> dict:
    """a − b: 연 로그수익 차이와 최대 낙폭 차이, 95% 구간, 표준오차, 잡아낼 수 있는 최소 차이."""
    d = ra - rb
    dr = np.empty(len(days))
    dm = np.empty(len(days))
    for i, ix in enumerate(days):
        dr[i] = d[ix].sum() / (len(ix) / 252.0)
        dm[i] = mdd_from_logret(ra[ix]) - mdd_from_logret(rb[ix])
    lo, hi = np.quantile(dr, [0.025, 0.975])
    mlo, mhi = np.quantile(dm, [0.025, 0.975])
    se = float(dr.std(ddof=1))
    return {"d_ret": float(d.sum() / (len(d) / 252.0)), "d_ret_lo": float(lo), "d_ret_hi": float(hi), "d_ret_se": se,
            "mde": 2.8 * se, "p_pos": float((dr > 0).mean()),
            "d_mdd": mdd_from_logret(ra) - mdd_from_logret(rb), "d_mdd_lo": float(mlo), "d_mdd_hi": float(mhi)}


def boot_level(r: np.ndarray, days: list[np.ndarray]) -> dict:
    a = np.array([r[ix].sum() / (len(ix) / 252.0) for ix in days])
    m = np.array([mdd_from_logret(r[ix]) for ix in days])
    return {"ann_log_lo": float(np.quantile(a, 0.025)), "ann_log_hi": float(np.quantile(a, 0.975)),
            "mdd_lo": float(np.quantile(m, 0.025)), "mdd_hi": float(np.quantile(m, 0.975))}
