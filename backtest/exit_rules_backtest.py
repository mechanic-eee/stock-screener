#!/usr/bin/env python3
"""exit_rules_backtest.py — 출구 규칙 실험 E1~E4.

정의·판정 기준은 전부 `exports/exit_rules_prereg_2026-12-29.md`(결과를 보기 전에 커밋)에 있다. 여기서는 그대로 돌린다.
캐시(exports/exit_ohlc_cache/ — backtest/exit_fetch_ohlc.py 가 만든다)만 읽는다. 네트워크 없음.

  python backtest/exit_rules_backtest.py             # 재생 + 집계 (약 1분)
  python backtest/exit_rules_backtest.py --reuse     # 저장해 둔 포지션 표로 집계만 다시
  python backtest/exit_rules_backtest.py --verify    # 재생 전체를 독립 구현(tests/test_exit_sim.py)과 체결 단위로 대조

쓰는 파일: exports/exit_rules_*.csv, exports/exit_rules_summary.json,
           exports/exit_ohlc_cache/positions.parquet(포지션 × 변형, git 제외),
           exports/exit_ohlc_cache/tables.md(보고서에 옮겨 실은 표 — docs/출구-규칙-백테스트-2026-12-29.md)
난수는 부트스트랩뿐이고 시드가 고정돼 있어 다시 돌리면 같은 파일이 나온다.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

import exit_data as D  # noqa: E402
import exit_sim as X  # noqa: E402
from screener.trading import rules as R  # noqa: E402
from screener.trading.bars import near_split_ratio, price_jump_is_action  # noqa: E402

EXP = D.EXP
HORIZONS = (60, 120, 250)
SEED, BOOT_B, BLOCK = 20261229, 5000, 4
MIN_DATES_CI = 2 * BLOCK      # 날짜가 블록 두 개에 못 미치면 블록 부트스트랩 구간은 뜻이 없다(3개면 폭이 0이 된다) → 내지 않는다
COST_SIDE = 0.0015
KR_SELL_TAX = 0.0015
S = X.ExitSpec

# 사전 등록 §3 — 주 변형
ARMS: dict[str, X.ExitSpec] = {
    "H0": S("H0", stop_k=None),
    "S25": S("S25", stop_k=2.5),
    "S40": S("S40", stop_k=4.0),
    "S70": S("S70", stop_k=7.0),
    "TP2H": S("TP2H", stop_k=2.5, tp_r=2.0, tp_frac=(1, 2)),
    "TP3T": S("TP3T", stop_k=2.5, tp_r=3.0, tp_frac=(1, 3)),
    "CH_START": S("CH_START", stop_k=2.5, trail_mult=3.0),
    "TP2H_CH_START": S("TP2H_CH_START", stop_k=2.5, tp_r=2.0, tp_frac=(1, 2), trail_mult=3.0),
    "TP2H_CH_AFTER": S("TP2H_CH_AFTER", stop_k=2.5, tp_r=2.0, tp_frac=(1, 2), trail_mult=3.0, trail_after_tp=True),
    "S25_NC": S("S25_NC", stop_k=2.5, stop_exec="close"),
    "S25_TOUCH": S("S25_TOUCH", stop_k=2.5, stop_basis="touch"),
}
# 사전 등록 §3 민감도 (나)(다)
SENS_ARMS: dict[str, X.ExitSpec] = {
    "CH_START_A14": ARMS["CH_START"], "TP2H_CH_START_A14": ARMS["TP2H_CH_START"],
    "TP2H_CH_AFTER_A14": ARMS["TP2H_CH_AFTER"],
    "S40_NC": S("S40_NC", stop_k=4.0, stop_exec="close"), "S40_TOUCH": S("S40_TOUCH", stop_k=4.0, stop_basis="touch"),
    "S70_NC": S("S70_NC", stop_k=7.0, stop_exec="close"), "S70_TOUCH": S("S70_TOUCH", stop_k=7.0, stop_basis="touch"),
}
ALL_ARMS = {**ARMS, **SENS_ARMS}
ARM_KO = {
    "H0": "손절 없음(지평까지 보유)", "S25": "2.5×ATR 종가 손절(현행 기본)", "S40": "4×ATR 종가 손절", "S70": "7×ATR 종가 손절",
    "TP2H": "+2R에 절반 익절(현행 운용)", "TP3T": "+3R에 3분의 1 익절",
    "CH_START": "트레일링 3×ATR(22) 처음부터, 익절 없음", "TP2H_CH_START": "절반 익절 + 트레일링 처음부터",
    "TP2H_CH_AFTER": "절반 익절 + 트레일링은 첫 익절 뒤부터",
    "S25_NC": "종가 판정, 다음 날 종가에 매도", "S25_TOUCH": "장중 도달 즉시 매도",
    "CH_START_A14": "트레일링 3×ATR(14) 처음부터, 익절 없음", "TP2H_CH_START_A14": "절반 익절 + 트레일링(ATR 14) 처음부터",
    "TP2H_CH_AFTER_A14": "절반 익절 + 트레일링(ATR 14) 첫 익절 뒤부터",
    "S40_NC": "4×ATR, 다음 날 종가", "S40_TOUCH": "4×ATR, 장중 도달", "S70_NC": "7×ATR, 다음 날 종가", "S70_TOUCH": "7×ATR, 장중 도달",
}
TABLE_C1 = {2.5: (63, 76, 85), 4.0: (44, 61, 76), 7.0: (15, 33, 54)}   # 12-22 문서 표 C-1(무작위 행보, %)


# --------------------------------------------------------------------------- #
# 1. 재생: 진입 × 변형 → 포지션 표
# --------------------------------------------------------------------------- #
def suspect_bar(market: str, s: D.Series, i: int) -> bool:
    """운영 감지기(bars._step_action 의 가격 점프 부분)와 같은 판정."""
    p, c, o = s.close[i - 1], s.close[i], s.open[i]
    return bool(price_jump_is_action(market, p, c, 40.0) or (near_split_ratio(o / p) and not 1 / 1.6 < c / p < 1.6))


def replay(market: str, check=None) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """check(bars, atr, spec, trail_atr, result) 를 주면 재생마다 부른다(--verify 의 독립 구현 대조)."""
    series, _meta = D.load_cache(market)
    cal = D.calendar(market)
    calv = cal.values
    bench = D.bench_close(market).reindex(cal).to_numpy(dtype=float)
    entries, audit = D.select_entries(market, D.candidates(market), series, cal)
    rows = []
    t0 = time.time()
    for n_e, e in enumerate(entries.itertuples(), 1):
        s = series[e.ticker]
        cp, ei = int(e.cp), int(e.ei)
        end_cal = min(cp + 250, len(calv) - 1)
        last = int(np.searchsorted(s.dates, calv[end_cal], side="right")) - 1
        dates = s.dates[ei:last + 1]
        bars = [R.Bar(pd.Timestamp(d).date(), float(o), float(h), float(l), float(c)) for d, o, h, l, c in
                zip(dates, s.open[ei:last + 1], s.high[ei:last + 1], s.low[ei:last + 1], s.close[ei:last + 1])]
        closes = s.close[ei:last + 1]
        cidx = np.searchsorted(calv, dates, side="right") - 1          # 봉마다 시장 달력 위치
        n_h = {h: (int(np.searchsorted(dates, calv[cp + h], side="right")) if cp + h < len(calv) else None) for h in HORIZONS}
        flagged = any(suspect_bar(market, s, i) for i in range(max(1, int(e.si) - 30), last + 1))
        base = {"market": market, "date": e.date, "sample": e.sample, "ticker": e.ticker, "sel": int(e.sel),
                "rank": int(e.rank), "atr": float(e.atr), "atr_pct": float(e.atr_pct), "entry": float(e.entry_open), "flagged": flagged,
                "ended": bool(pd.Timestamp(s.dates[-1]) < cal[-1] - pd.Timedelta(days=5) and last == len(s.dates) - 1),
                **{f"n_{h}": n_h[h] for h in HORIZONS},
                **{f"cc_{h}": (s.close[ei + n_h[h] - 1] / s.close[int(e.si)] - 1.0) if n_h[h] else np.nan for h in HORIZONS},
                **{f"fwd_{h}": getattr(e, f"fwd_{h}") / 100.0 for h in HORIZONS}}
        for arm, spec in ALL_ARMS.items():
            tr_atr = (s.atr14 if arm.endswith("_A14") else s.atr22)[ei:last + 1]
            res = X.simulate(bars, float(e.atr), spec, trail_atr=tr_atr, market=market, ticker=e.ticker)
            if check is not None:
                check(bars, float(e.atr), spec, tr_atr, res)
            rec = dict(base, arm=arm, both=res.both_in_one_bar)
            for h in HORIZONS:
                n = n_h[h]
                if not n:
                    rec[f"ret_{h}"] = rec[f"held_{h}"] = rec[f"rm_{h}"] = np.nan
                    rec[f"out_{h}"] = rec[f"tp_{h}"] = False
                    continue
                done = [f for f in res.fills if f.kind != "mark" and f.i < n]
                sold = sum(f.qty for f in done)
                rec[f"ret_{h}"] = res.ret_at(closes, n)
                # R배수 = 수익 ÷ 자기 손절 거리(진입가 대비). 손절이 없는 변형은 비워 둔다
                rec[f"rm_{h}"] = rec[f"ret_{h}"] * res.entry / (spec.stop_k * float(e.atr)) if spec.stop_k else np.nan
                rec[f"held_{h}"] = (sum(f.qty * (f.i + 1) for f in done) + (X.UNITS - sold) * n) / X.UNITS
                rec[f"out_{h}"] = sold == X.UNITS                       # 지평 전에 전량 청산
                rec[f"tp_{h}"] = any(f.kind == "tp" for f in done)
            ti = res.trigger_i
            rec["trig_sess"] = float(cidx[ti] - cp) if ti is not None else np.nan
            sf = res.stop_fill()
            if sf is not None:
                cf = int(cidx[sf.i])
                tclose = float(closes[sf.trigger_i])
                rec.update(stop_i=sf.i, stop_px=sf.price, stop_level=sf.level, stop_gap=sf.gap, stop_trailed=sf.trailed,
                           slip_r=(sf.level - sf.price) / res.r, overshoot_r=(sf.level - tclose) / res.r,
                           overnight_r=(tclose - sf.price) / res.r, loss_r=(sf.price - res.entry) / res.r,
                           slip_pct=(sf.level - sf.price) / res.entry * 100.0)
                j = ei + sf.i                                           # 종목 시계열에서의 체결 봉
                prev = s.close[j - 1]
                rec["locked"] = bool(market == "KR" and s.open[j] == s.high[j] == s.low[j] == s.close[j]
                                     and s.close[j] / prev - 1.0 <= -0.29)
                for h in (60, 120):
                    if cf + h < len(calv):
                        k = int(np.searchsorted(s.dates, calv[cf + h], side="right")) - 1
                        rec[f"post_{h}"] = s.close[k] / sf.price - 1.0
                        rec[f"bench_{h}"] = bench[cf + h] / bench[cf - 1] - 1.0
            rows.append(rec)
        if n_e % 300 == 0 or n_e == len(entries):
            print(f"  [{market}] {n_e}/{len(entries)} 진입 재생  {time.time() - t0:.0f}s", flush=True)
    pos = pd.DataFrame(rows)
    for c in ("stop_i", "stop_px", "stop_level", "slip_r", "overshoot_r", "overnight_r", "loss_r", "slip_pct",
              "post_60", "post_120", "bench_60", "bench_120"):
        if c not in pos:
            pos[c] = np.nan
    for c in ("stop_gap", "stop_trailed", "locked"):
        pos[c] = pos[c].eq(True) if c in pos else False              # 손절이 없던 줄(빈칸)은 False
    return pos, entries, audit


# --------------------------------------------------------------------------- #
# 2. 통계 (날짜가 표본 단위)
# --------------------------------------------------------------------------- #
def block_idx(n: int, block: int = BLOCK, B: int = BOOT_B, seed: int = SEED) -> np.ndarray:
    """원형 블록 부트스트랩의 날짜 위치 (B × n). 12-22 검증(wopt_lib.block_boot_ci)과 같은 뽑기."""
    block = max(1, min(block, n))
    rng = np.random.default_rng(seed)
    nb = int(math.ceil(n / block))
    starts = rng.integers(0, n, size=(B, nb))
    return ((starts[:, :, None] + np.arange(block)[None, None, :]) % n).reshape(B, nb * block)[:, :n]


def mean_ci(x: np.ndarray) -> dict:
    """날짜별 값 x(시간순)의 평균, 날짜 간 t, 블록 부트스트랩 95% 구간, 표준오차, 잡아낼 수 있는 최소 차이."""
    x = np.asarray(x, dtype=float)
    n = len(x)
    if n == 0:
        return {"n_dates": 0}
    m = float(x.mean())
    out = {"n_dates": n, "mean": m}
    if n >= 2:
        sd = float(x.std(ddof=1))
        se = sd / math.sqrt(n)
        out.update(se=se, t=(m / se if se > 0 else float("nan")), mde=2.8 * se, pos_dates=int((x > 0).sum()))
    if n >= MIN_DATES_CI:
        means = x[block_idx(n)].mean(axis=1)
        lo, hi = np.quantile(means, [0.025, 0.975])
        out.update(ci_lo=float(lo), ci_hi=float(hi))
    return out


class Sample:
    """한 (시장, 표본, N, 지평)의 포지션 묶음. mat(arm, col) = 날짜 × N 행렬(날짜 시간순, 뽑힌 순서)."""

    def __init__(self, pos: pd.DataFrame, audit: pd.DataFrame, market: str, sample: str, n: int, h: int,
                 drop_flagged: bool = False):
        a = audit[(audit["market"] == market) & (audit["sample"] == sample) & (audit["taken"] >= n)]
        p = pos[(pos["market"] == market) & (pos["sample"] == sample) & (pos["sel"] <= n) & pos["date"].isin(a["date"])
                & pos[f"n_{h}"].notna()]
        self.market, self.sample, self.n, self.h, self.drop_flagged = market, sample, n, h, drop_flagged
        self.dates = sorted(p["date"].unique())
        self.p = p.sort_values(["date", "sel"])
        self._by = {arm: g for arm, g in self.p.groupby("arm", sort=False)}

    @property
    def ok(self) -> bool:
        return len(self.dates) > 0

    def frame(self, arm: str) -> pd.DataFrame:
        return self._by[arm]

    def mat(self, arm: str, col: str | None = None) -> np.ndarray:
        col = col or f"ret_{self.h}"
        m = self._by[arm][col].to_numpy(dtype=float).reshape(len(self.dates), self.n)
        if self.drop_flagged:
            fl = self._by[arm]["flagged"].to_numpy(dtype=bool).reshape(len(self.dates), self.n)
            m = np.where(fl, np.nan, m)
        return m

    def levels(self, arm: str) -> dict:
        m = self.mat(arm)
        v = m[np.isfinite(m)]
        out = {"n_dates": len(self.dates), "n_pos": int(len(v)), "mean": float(np.nanmean(m, axis=1).mean()),
               "median": float(np.median(v)), "p5": float(np.quantile(v, 0.05)), "worst": float(v.min()),
               "best": float(v.max()), "sd": float(v.std(ddof=1)), "win": float((v > 0).mean()),
               "held": float(np.nanmean(self.mat(arm, f"held_{self.h}")))}
        f = self.frame(arm)
        rt = 2 * COST_SIDE + (KR_SELL_TAX if self.market == "KR" else 0.0)
        out["mean_net"] = out["mean"] - rt * (1 + out["mean"])          # 왕복 비용을 뺀 수준(근사)
        out["out_rate"] = float(f[f"out_{self.h}"].mean())
        out["tp_rate"] = float(f[f"tp_{self.h}"].mean())
        top = max(1, int(math.ceil(0.10 * len(v))))
        sv = np.sort(v)[::-1]
        out["top10_share"] = float(sv[:top].sum() / sv.sum()) if sv.sum() > 0 else None
        out["mean_ex_top10"] = float(sv[top:].mean()) if len(sv) > top else None
        return out

    def contrast(self, arm: str, ref: str, col: str | None = None) -> dict:
        a, b = self.mat(arm, col), self.mat(ref, col)
        d = np.nanmean(a, axis=1) - np.nanmean(b, axis=1)
        out = mean_ci(d)
        out.update(arm=arm, ref=ref)
        n = len(self.dates)
        out["p5_diff"] = float(np.nanquantile(a, 0.05) - np.nanquantile(b, 0.05))
        if n >= MIN_DATES_CI:                                           # 하위 5%의 차이 — 같은 날짜 묶음으로 두 변형을 함께
            idx = block_idx(n)
            q = np.nanquantile if (np.isnan(a).any() or np.isnan(b).any()) else np.quantile
            qa = q(a[idx].reshape(len(idx), -1), 0.05, axis=1)
            qb = q(b[idx].reshape(len(idx), -1), 0.05, axis=1)
            lo, hi = np.quantile(qa - qb, [0.025, 0.975])
            out.update(p5_ci_lo=float(lo), p5_ci_hi=float(hi))
        return out

    def trigger_rate(self, arm: str, within: int) -> dict:
        f = self.frame(arm)
        hit = (f["trig_sess"].to_numpy(dtype=float) <= within).reshape(len(self.dates), self.n)
        return mean_ci(hit.mean(axis=1))


def samples(pos, audit, n: int, drop_flagged: bool = False):
    for market in ("KR", "US"):
        for sample in ("IS", "OOS"):
            for h in HORIZONS:
                s = Sample(pos, audit, market, sample, n, h, drop_flagged)
                if s.ok:
                    yield s


# --------------------------------------------------------------------------- #
# 3. 실험별 집계
# --------------------------------------------------------------------------- #
EXPERIMENTS = {
    "E1": {"arms": ["H0", "S25", "S40", "S70"], "contrasts": [("H0", "S25"), ("S40", "S25"), ("S70", "S25"), ("S25", "H0"), ("S40", "H0"), ("S70", "H0")]},
    "E2": {"arms": ["S25", "TP2H", "TP3T"], "contrasts": [("TP2H", "S25"), ("TP3T", "S25")]},
    "E3": {"arms": ["S25", "CH_START", "TP2H", "TP2H_CH_START", "TP2H_CH_AFTER"],
           "contrasts": [("CH_START", "S25"), ("TP2H_CH_START", "TP2H"), ("TP2H_CH_AFTER", "TP2H"), ("TP2H_CH_START", "TP2H_CH_AFTER")]},
    "E4": {"arms": ["S25", "S25_NC", "S25_TOUCH"], "contrasts": [("S25_NC", "S25"), ("S25_TOUCH", "S25")]},
}
SENS = {
    "E3_A14": {"arms": ["S25", "CH_START_A14", "TP2H", "TP2H_CH_START_A14", "TP2H_CH_AFTER_A14"],
               "contrasts": [("CH_START_A14", "S25"), ("TP2H_CH_START_A14", "TP2H"), ("TP2H_CH_AFTER_A14", "TP2H"),
                             ("TP2H_CH_START_A14", "TP2H_CH_AFTER_A14")]},
    "E4_K": {"arms": ["S40", "S40_NC", "S40_TOUCH", "S70", "S70_NC", "S70_TOUCH"],
             "contrasts": [("S40_NC", "S40"), ("S40_TOUCH", "S40"), ("S70_NC", "S70"), ("S70_TOUCH", "S70")]},
}


def level_rows(pos, audit, exp: str, arms: list[str], n: int, drop_flagged=False) -> list[dict]:
    out = []
    for s in samples(pos, audit, n, drop_flagged):
        for arm in arms:
            out.append({"experiment": exp, "market": s.market, "sample": s.sample, "N": n, "horizon": s.h, "arm": arm,
                        **s.levels(arm)})
    return out


def contrast_rows(pos, audit, exp: str, pairs, n: int, drop_flagged=False) -> list[dict]:
    out = []
    for s in samples(pos, audit, n, drop_flagged):
        for arm, ref in pairs:
            out.append({"experiment": exp, "market": s.market, "sample": s.sample, "N": n, "horizon": s.h,
                        **s.contrast(arm, ref)})
    return out


def trigger_rows(pos, audit, n: int) -> list[dict]:
    out = []
    for s in samples(pos, audit, n):
        for arm in ("S25", "S40", "S70", "S25_TOUCH", "CH_START", "TP2H_CH_START", "TP2H_CH_AFTER"):
            r = s.trigger_rate(arm, s.h)
            k = ALL_ARMS[arm].stop_k
            out.append({"market": s.market, "sample": s.sample, "N": n, "within": s.h, "arm": arm,
                        "rate": r.get("mean"), "se": r.get("se"), "ci_lo": r.get("ci_lo"), "ci_hi": r.get("ci_hi"),
                        "n_dates": r["n_dates"],
                        "random_walk": TABLE_C1[k][HORIZONS.index(s.h)] / 100.0 if arm in ("S25", "S40", "S70") else None})
    return out


def post_rows(pos, audit, n: int) -> list[dict]:
    """E1 ② — 손절 체결 뒤 60 / 120거래일 수익. 재생 창 안에서 발동했고 뒤 창이 끝난 것."""
    out = []
    for market in ("KR", "US"):
        for sample in ("IS", "OOS"):
            a = audit[(audit["market"] == market) & (audit["sample"] == sample) & (audit["taken"] >= n)]
            p = pos[(pos["market"] == market) & (pos["sample"] == sample) & (pos["sel"] <= n) & pos["date"].isin(a["date"])]
            for arm in ("S25", "S40", "S70"):
                f = p[(p["arm"] == arm) & p["stop_i"].notna()]
                for h in (60, 120):
                    g = f[f[f"post_{h}"].notna()]
                    if not len(g):
                        continue
                    by = g.groupby("date").agg(post=(f"post_{h}", "mean"))
                    exd = (g[f"post_{h}"] - g[f"bench_{h}"]).groupby(g["date"]).mean()
                    cm, ce = mean_ci(by["post"].to_numpy()), mean_ci(exd.sort_index().to_numpy())
                    out.append({"market": market, "sample": sample, "N": n, "arm": arm, "after": h, "n_stopped": int(len(f)),
                                "n_with_window": int(len(g)), "n_dates": cm["n_dates"],
                                "mean": float(g[f"post_{h}"].mean()), "median": float(g[f"post_{h}"].median()),
                                "share_up": float((g[f"post_{h}"] > 0).mean()),
                                "bench_mean": float(g[f"bench_{h}"].mean()),
                                "excess_mean": float((g[f"post_{h}"] - g[f"bench_{h}"]).mean()),
                                "date_mean": cm.get("mean"), "date_t": cm.get("t"), "date_ci_lo": cm.get("ci_lo"), "date_ci_hi": cm.get("ci_hi"),
                                "excess_date_mean": ce.get("mean"), "excess_date_t": ce.get("t"),
                                "excess_ci_lo": ce.get("ci_lo"), "excess_ci_hi": ce.get("ci_hi")})
    return out


def rmult_rows(pos, audit, n: int) -> list[dict]:
    """E1 ④ — 수익 ÷ 자기 손절 거리(R배수). 위험 예산이 같으면 포지션 크기가 1/k 이므로 계좌에 주는 영향은 이 값에 비례한다."""
    out = []
    for s in samples(pos, audit, n):
        for arm in ("S25", "S40", "S70"):
            m = s.mat(arm, f"rm_{s.h}")
            v = m[np.isfinite(m)]
            c = s.contrast(arm, "S25", f"rm_{s.h}") if arm != "S25" else {}
            out.append({"market": s.market, "sample": s.sample, "N": n, "horizon": s.h, "arm": arm,
                        "size_vs_s25": 2.5 / ALL_ARMS[arm].stop_k, "n_dates": len(s.dates),
                        "mean_r": float(np.nanmean(m, axis=1).mean()), "median_r": float(np.median(v)),
                        "p5_r": float(np.quantile(v, 0.05)), "worst_r": float(v.min()),
                        "d_vs_s25": c.get("mean"), "ci_lo": c.get("ci_lo"), "ci_hi": c.get("ci_hi"), "t": c.get("t")})
    return out


def gap_rows(pos, audit, n: int) -> list[dict]:
    """E4 — 손절로 판 포지션의 갭 손실 분포(재생 창 전체). R = 2.5 × 진입 시 ATR."""
    out = []
    qs = [0.5, 0.75, 0.9, 0.95, 0.99, 1.0]
    for market in ("KR", "US"):
        for sample in ("IS", "OOS"):
            a = audit[(audit["market"] == market) & (audit["sample"] == sample) & (audit["taken"] >= n)]
            p = pos[(pos["market"] == market) & (pos["sample"] == sample) & (pos["sel"] <= n) & pos["date"].isin(a["date"])]
            for arm in ("S25", "S25_NC", "S25_TOUCH", "S40", "S40_NC", "S40_TOUCH", "S70", "S70_NC", "S70_TOUCH"):
                f = p[(p["arm"] == arm) & p["stop_i"].notna()]
                if not len(f):
                    continue
                k = ALL_ARMS[arm].stop_k
                rec = {"market": market, "sample": sample, "N": n, "arm": arm, "n_positions": int((p["arm"] == arm).sum()),
                       "n_stopped": int(len(f)), "gap_fills": int(f["stop_gap"].sum()), "locked_limit_down": int(f["locked"].sum()),
                       "loss_r_mean": float(f["loss_r"].mean()), "loss_r_median": float(f["loss_r"].median()),
                       "loss_own_mean": float((f["loss_r"] * 2.5 / k).mean()),
                       "worse_1_5": float((f["loss_r"] * 2.5 / k < -1.5).mean()), "worse_2": float((f["loss_r"] * 2.5 / k < -2.0).mean()),
                       "worst_loss_pct": float((f["stop_px"] / f["entry"] - 1.0).min() * 100.0)}
                for name, col in (("slip", "slip_r"), ("overshoot", "overshoot_r"), ("overnight", "overnight_r")):
                    v = f[col].to_numpy(dtype=float)
                    rec[f"{name}_mean"] = float(v.mean())
                    for q in qs:
                        rec[f"{name}_q{int(q * 100)}"] = float(np.quantile(v, q))
                out.append(rec)
    return out


def winner_rows(pos, audit, n: int, arms: list[str]) -> list[dict]:
    """E3 — H0 수익이 그 표본 상위 20%인 포지션(승자)에서 각 변형이 얼마를 남겼나."""
    out = []
    for s in samples(pos, audit, n):
        h0 = s.mat("H0")
        cut = np.quantile(h0, 0.80)
        win = h0 >= cut
        for arm in ["H0"] + arms:
            m = s.mat(arm)
            outm = s.frame(arm)[f"out_{s.h}"].to_numpy(dtype=bool).reshape(h0.shape)
            out.append({"market": s.market, "sample": s.sample, "N": n, "horizon": s.h, "arm": arm, "n_winners": int(win.sum()),
                        "cutoff": float(cut), "winner_mean": float(m[win].mean()), "winner_median": float(np.median(m[win])),
                        "winner_out_rate": float(outm[win].mean()), "kept_share": float(m[win].mean() / h0[win].mean())})
        for arm, ref in (("TP2H_CH_START", "TP2H_CH_AFTER"), ("CH_START", "S25"), ("TP2H_CH_START", "TP2H"), ("TP2H_CH_AFTER", "TP2H"),
                         ("TP2H", "S25"), ("S25", "H0")):
            if arm not in s._by or ref not in s._by:
                continue
            a, b = np.where(win, s.mat(arm), np.nan), np.where(win, s.mat(ref), np.nan)
            ok = win.any(axis=1)
            with np.errstate(invalid="ignore"):
                d = np.nanmean(a[ok], axis=1) - np.nanmean(b[ok], axis=1)
            c = mean_ci(d)
            out.append({"market": s.market, "sample": s.sample, "N": n, "horizon": s.h, "arm": f"{arm} − {ref}",
                        "n_winners": int(win.sum()), "winner_mean": c.get("mean"), "t": c.get("t"),
                        "ci_lo": c.get("ci_lo"), "ci_hi": c.get("ci_hi"), "n_dates": c["n_dates"]})
    return out


# --------------------------------------------------------------------------- #
# 4. 판정 (사전 등록 §6 그대로)
# --------------------------------------------------------------------------- #
def _pick(rows: list[dict], **kw) -> dict:
    for r in rows:
        if all(r.get(k) == v for k, v in kw.items()):
            return r
    return {}


def verdicts(con30: list[dict], con15: list[dict], win30: list[dict]) -> dict:
    def d(rows, arm, ref, market, sample, h):
        return _pick(rows, arm=arm, ref=ref, market=market, sample=sample, horizon=h)

    def main_pair(arm, ref):
        return {mk: d(con30, arm, ref, mk, "IS", 250) for mk in ("KR", "US")}

    def crit(arm, ref, sign: int = 1, min_abs: float = 0.0) -> dict:
        """(a) 두 표본내 부호·한쪽 구간 / (b) 크기 / (c) 표본외 120일 부호 / (d) N=15 부호."""
        m = main_pair(arm, ref)
        both_sign = all(sign * m[mk].get("mean", float("nan")) > 0 for mk in m)
        one_ci = any((m[mk].get("ci_lo", -1) > 0) if sign > 0 else (m[mk].get("ci_hi", 1) < 0) for mk in m)
        size = all(sign * m[mk].get("mean", float("nan")) >= min_abs for mk in m)
        oos = {mk: d(con30, arm, ref, mk, "OOS", 120).get("mean") for mk in ("KR", "US")}
        oos_ok = all(v is not None and sign * v >= 0 for v in oos.values())
        n15 = {mk: d(con15, arm, ref, mk, "IS", 250).get("mean") for mk in ("KR", "US")}
        n15_ok = all(v is not None and sign * v > 0 for v in n15.values())
        return {"arm": arm, "ref": ref, "sign": sign, "a_sign_both": both_sign, "a_ci_one": one_ci, "b_size": size,
                "c_oos_sign": oos_ok, "d_n15_sign": n15_ok, "pass": bool(both_sign and one_ci and size and oos_ok and n15_ok),
                "is_250": {mk: {k: m[mk].get(k) for k in ("mean", "ci_lo", "ci_hi", "t", "n_dates")} for mk in m},
                "oos_120": oos, "n15_is_250": n15}

    v = {}
    e1 = {k: crit(k, "S25", 1, 0.02) for k in ("S40", "S70")}
    passed = [k for k in ("S40", "S70") if e1[k]["pass"]]
    v["E1"] = {"criteria": e1, "h0_vs_s25": crit("H0", "S25", 1, 0.0),
               "decision": (f"기본 손절 거리를 {ARMS[passed[0]].stop_k:g}×ATR로 바꾸자고 제안" if passed else "2.5×ATR 유지")}
    e2_on = {k: crit(k, "S25", 1, 0.0) for k in ("TP2H", "TP3T")}
    e2_cut = crit("TP2H", "S25", -1, 0.0)
    v["E2"] = {"turn_on": e2_on, "tp2h_cuts_mean": e2_cut,
               "decision": ("익절 기본 켜짐 제안: " + ", ".join(k for k in e2_on if e2_on[k]["pass"])) if any(x["pass"] for x in e2_on.values())
               else ("현행 운용(+2R 절반)은 평균을 깎는다" if e2_cut["pass"] else "구분하지 못했다 — 익절 기본 꺼짐 유지")}
    e3_on = {"CH_START": crit("CH_START", "S25"), "TP2H_CH_START": crit("TP2H_CH_START", "TP2H"),
             "TP2H_CH_AFTER": crit("TP2H_CH_AFTER", "TP2H")}
    for k, c in e3_on.items():                                          # 하위 5%가 기준보다 나쁘지 않을 것
        p5 = {mk: d(con30, k, c["ref"], mk, "IS", 250).get("p5_diff") for mk in ("KR", "US")}
        c["p5_not_worse"] = all(x is not None and x >= 0 for x in p5.values())
        c["p5_diff"] = p5
        c["pass"] = bool(c["pass"] and c["p5_not_worse"])
    w = {mk: _pick(win30, arm="TP2H_CH_START − TP2H_CH_AFTER", market=mk, sample="IS", horizon=250) for mk in ("KR", "US")}
    w_oos = {mk: _pick(win30, arm="TP2H_CH_START − TP2H_CH_AFTER", market=mk, sample="OOS", horizon=120).get("winner_mean") for mk in ("KR", "US")}
    after_ok = (all((w[mk].get("winner_mean") or 0) < 0 for mk in w) and any((w[mk].get("ci_hi") or 1) < 0 for mk in w)
                and all(x is not None and x <= 0 for x in w_oos.values()))
    v["E3"] = {"turn_on": e3_on,
               "winners_start_minus_after": {"is_250": {mk: {k: w[mk].get(k) for k in ("winner_mean", "ci_lo", "ci_hi", "t", "n_dates")} for mk in w},
                                             "oos_120": w_oos, "supports_after_only": bool(after_ok)},
               "decision": ("트레일링 기본 켜짐 제안: " + ", ".join(k for k in e3_on if e3_on[k]["pass"])) if any(x["pass"] for x in e3_on.values())
               else ("트레일링 기본 꺼짐 유지 — 켠다면 첫 익절 뒤부터(처음부터 켜면 크게 오른 종목을 더 자른다)" if after_ok
                     else "구분하지 못했다 — 트레일링 기본 꺼짐 유지")}
    touch_better, close_better = crit("S25_TOUCH", "S25", 1, 0.01), crit("S25_TOUCH", "S25", -1, 0.01)
    nc = main_pair("S25_NC", "S25")
    nc_both = all(("ci_lo" in nc[mk]) and (nc[mk]["ci_lo"] > 0 or nc[mk]["ci_hi"] < 0) for mk in nc) and \
        len({np.sign(nc[mk]["mean"]) for mk in nc}) == 1
    v["E4"] = {"touch_better": touch_better, "close_better": close_better,
               "next_close_vs_open": {"is_250": {mk: {k: nc[mk].get(k) for k in ("mean", "ci_lo", "ci_hi", "t", "n_dates")} for mk in nc},
                                      "distinguished": bool(nc_both)},
               "decision": ("장중 도달로 바꾸자고 제안" if touch_better["pass"] else
                            "종가 기준이 낫다(유지)" if close_better["pass"] else "판정 기준: 구분하지 못했다 — 종가 기준 유지")
               + " / " + (("다음 날 " + ("종가" if nc["KR"]["mean"] > 0 else "시가") + " 집행이 낫다") if nc_both
                          else "집행 시점: 차이 없음 — 확실히 체결되는 시가")}
    # 화면에 쓸 한 줄(쉬운 말). 판정 가지마다 문장이 정해져 있다
    v["E1"]["headline"] = (f"손절 거리를 {ARMS[passed[0]].stop_k:g}×ATR로 넓히자는 기준을 넘었다." if passed else
                           "손절 거리는 2.5×ATR 그대로 둔다. 4×·7×ATR로 넓혀도 평균 수익이 두 시장에서 함께 좋아지지 않았다.")
    v["E2"]["headline"] = ("익절을 기본으로 켜자는 기준을 넘었다." if any(x["pass"] for x in e2_on.values()) else
                           "익절은 기본 꺼짐 그대로 둔다. 지금 쓰는 '+2R에 절반'은 평균 수익을 깎는 것으로 확인됐다." if e2_cut["pass"] else
                           "익절은 기본 꺼짐 그대로 둔다. 평균 수익은 소수의 크게 오른 종목이 만들고 익절은 그 종목을 일찍 판다 — 다만 평균에 주는 영향은 확정하지 못했다.")
    v["E3"]["headline"] = ("트레일링을 기본으로 켜자는 기준을 넘었다." if any(x["pass"] for x in e3_on.values()) else
                           "트레일링은 기본 꺼짐 그대로 둔다. 켠다면 첫 익절 뒤부터 — 처음부터 켜면 크게 오른 종목의 수익을 더 많이 놓친다." if after_ok else
                           "트레일링은 기본 꺼짐 그대로 둔다. 처음부터 켜는 것과 첫 익절 뒤에 켜는 것의 차이는 구분하지 못했다.")
    v["E4"]["headline"] = (("손절 판정을 장중 도달로 바꾸자는 기준을 넘었다." if touch_better["pass"] else
                            "손절 판정은 종가 기준이 낫다(기준 충족) — 그대로 둔다." if close_better["pass"] else
                            "손절 판정은 종가 기준 그대로 둔다. 장중 도달로 바꿔도 포지션 평균 수익은 구분되지 않았다.")
                           + (" 집행은 다음 날 " + ("종가" if nc["KR"]["mean"] > 0 else "시가") + "가 낫다." if nc_both
                              else " 다음 날 시가와 종가 집행의 차이도 기준에 못 미쳤다."))
    return v


# --------------------------------------------------------------------------- #
# 5. 출력
# --------------------------------------------------------------------------- #
def pct(x, d=1, sign=True):
    if x is None or (isinstance(x, float) and not np.isfinite(x)):
        return "—"
    return f"{x * 100:{'+' if sign else ''}.{d}f}%"


def pp(x, d=1):
    if x is None or (isinstance(x, float) and not np.isfinite(x)):
        return "—"
    return f"{x * 100:+.{d}f}%p"


def num(x, d=2, sign=True):
    if x is None or (isinstance(x, float) and not np.isfinite(x)):
        return "—"
    return f"{x:{'+' if sign else ''}.{d}f}"


SAMPLE_KO = {("KR", "IS"): "KR 표본내(클린)", ("US", "IS"): "US 표본내", ("KR", "OOS"): "KR 표본외", ("US", "OOS"): "US 표본외"}
MAIN_H = {"IS": 250, "OOS": 120}


def md_levels(lev: list[dict], con: list[dict], arms: list[str], refs: dict[str, str], horizons=None, extra=()) -> str:
    """수준 + 기준 대비 차이를 한 표로. refs[arm] = 견줄 기준 변형."""
    lines = []
    for (mk, smp), title in SAMPLE_KO.items():
        hs = horizons or [MAIN_H[smp]]
        for h in hs:
            rows = [r for r in lev if r["market"] == mk and r["sample"] == smp and r["horizon"] == h and r["arm"] in arms]
            if not rows:
                continue
            lines.append(f"\n**{title} — {h}거래일** (날짜 {rows[0]['n_dates']}개, 포지션 {rows[0]['n_pos']}개)\n")
            head = ["변형", "평균", "중앙", "하위 5%", "최악", "이긴 비율", "평균 보유일"] + [e[0] for e in extra] + ["기준 대비 평균 차이", "95% 구간", "t", "양(+)인 날짜"]
            lines.append("| " + " | ".join(head) + " |")
            lines.append("|" + "|".join(["---"] + ["---:"] * (len(head) - 1)) + "|")
            for arm in arms:
                r = _pick(rows, arm=arm)
                ref = refs.get(arm)
                c = _pick(con, arm=arm, ref=ref, market=mk, sample=smp, horizon=h) if ref else {}
                cells = [f"`{arm}` {ARM_KO[arm]}", pct(r["mean"]), pct(r["median"]), pct(r["p5"]), pct(r["worst"], 0),
                         pct(r["win"], 0, False), f"{r['held']:.0f}"] + [e[1](r) for e in extra]
                if c:
                    ci = f"{pp(c.get('ci_lo'))} ~ {pp(c.get('ci_hi'))}" if "ci_lo" in c else "—"
                    cells += [f"{pp(c['mean'])} (대 `{ref}`)", ci, num(c.get("t"), 1), f"{c.get('pos_dates', '—')}/{c['n_dates']}"]
                else:
                    cells += ["기준", "", "", ""]
                lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines)


def write_tables(res: dict, path: Path) -> None:
    L30, C30, L15, C15 = res["lev30"], res["con30"], res["lev15"], res["con15"]
    out = ["<!-- backtest/exit_rules_backtest.py 가 만든 표. 보고서에 그대로 옮긴다. -->"]
    out.append("\n## 범위\n")
    out.append(res["coverage_md"])
    out.append("\n## 주 대비 요약 (N = 30)\n")
    out.append(res["main_md"])
    out.append("\n## E1 수준 (주 지평)\n")
    out.append(md_levels(L30, C30, ["H0", "S25", "S40", "S70"], {"H0": "S25", "S40": "S25", "S70": "S25"}))
    out.append("\n## E1 수준 (모든 지평)\n")
    out.append(md_levels(L30, C30, ["H0", "S25", "S40", "S70"], {"H0": "S25", "S40": "S25", "S70": "S25"}, horizons=HORIZONS))
    out.append("\n## E1 발동률\n")
    out.append(res["trigger_md"])
    out.append("\n## E1 발동 뒤 수익\n")
    out.append(res["post_md"])
    out.append("\n## E1 R배수\n")
    out.append(res["rmult_md"])
    out.append("\n## E2\n")
    ex2 = (("익절 체결 비율", lambda r: pct(r["tp_rate"], 0, False)), ("상위 10%의 몫", lambda r: pct(r["top10_share"], 0, False)),
           ("상위 10% 뺀 평균", lambda r: pct(r["mean_ex_top10"])), ("표준편차", lambda r: pct(r["sd"], 0, False)))
    out.append(md_levels(L30, C30, ["H0", "S25", "TP2H", "TP3T"], {"TP2H": "S25", "TP3T": "S25"}, extra=ex2))
    out.append("\n## E3\n")
    out.append(md_levels(L30, C30, ["S25", "CH_START", "TP2H", "TP2H_CH_START", "TP2H_CH_AFTER"],
                         {"CH_START": "S25", "TP2H_CH_START": "TP2H", "TP2H_CH_AFTER": "TP2H"}))
    out.append("\n### E3 승자\n")
    out.append(res["winner_md"])
    out.append("\n### E3 민감도 ATR(14)\n")
    out.append(md_levels(L30, C30, ["S25", "CH_START_A14", "TP2H", "TP2H_CH_START_A14", "TP2H_CH_AFTER_A14"],
                         {"CH_START_A14": "S25", "TP2H_CH_START_A14": "TP2H", "TP2H_CH_AFTER_A14": "TP2H"}))
    out.append("\n## E4\n")
    out.append(md_levels(L30, C30, ["S25", "S25_NC", "S25_TOUCH"], {"S25_NC": "S25", "S25_TOUCH": "S25"}))
    out.append("\n### E4 갭 손실\n")
    out.append(res["gap_md"])
    out.append("\n### E4 민감도 k=4, 7\n")
    out.append(md_levels(L30, C30, ["S40", "S40_NC", "S40_TOUCH", "S70", "S70_NC", "S70_TOUCH"],
                         {"S40_NC": "S40", "S40_TOUCH": "S40", "S70_NC": "S70", "S70_TOUCH": "S70"}))
    out.append("\n## 민감도 N=15 (주 대비)\n")
    out.append(res["n15_md"])
    out.append("\n## 민감도 의심 봉 제외\n")
    out.append(res["flag_md"])
    out.append("\n## 검정력\n")
    out.append(res["power_md"])
    out.append("\n## 탐색 (사전 등록에 없음 — 판정에 쓰지 않는다)\n")
    out.append(res["explore_md"])
    path.write_text("\n".join(out) + "\n", encoding="utf-8")


MAIN_CONTRASTS = [("E1", "H0", "S25"), ("E1", "S40", "S25"), ("E1", "S70", "S25"), ("E2", "TP2H", "S25"), ("E2", "TP3T", "S25"),
                  ("E3", "CH_START", "S25"), ("E3", "TP2H_CH_START", "TP2H"), ("E3", "TP2H_CH_AFTER", "TP2H"),
                  ("E4", "S25_NC", "S25"), ("E4", "S25_TOUCH", "S25")]


def _table(head: list[str], rows: list[list[str]]) -> str:
    return "\n".join(["| " + " | ".join(head) + " |", "|" + "|".join(["---"] + ["---:"] * (len(head) - 1)) + "|"]
                     + ["| " + " | ".join(r) + " |" for r in rows])


def coverage(pos: pd.DataFrame, audit: pd.DataFrame, entries: pd.DataFrame) -> tuple[list[dict], str]:
    one = pos[pos["arm"] == "H0"]
    rows, md = [], []
    for (mk, smp), title in SAMPLE_KO.items():
        a = audit[(audit["market"] == mk) & (audit["sample"] == smp)]
        for n in (30, 15):
            use = a[a["taken"] >= n]
            p = one[(one["market"] == mk) & (one["sample"] == smp) & (one["sel"] <= n) & one["date"].isin(use["date"])]
            rec = {"market": mk, "sample": smp, "N": n, "dates_in_panel": int(len(a)), "dates_used": int(len(use)),
                   "dates_short": int((a["taken"] < n).sum()), "positions": int(len(p)), "tickers": int(p["ticker"].nunique()),
                   "first_date": str(pd.Timestamp(use["date"].min()).date()) if len(use) else None,
                   "last_date": str(pd.Timestamp(use["date"].max()).date()) if len(use) else None,
                   **{f"dates_h{h}": int(p.loc[p[f"n_{h}"].notna(), "date"].nunique()) for h in HORIZONS},
                   **{f"positions_h{h}": int(p[f"n_{h}"].notna().sum()) for h in HORIZONS},
                   "skipped_atr_gate": int(use["atr_gate"].sum()), "skipped_stale": int(use["stale"].sum()),
                   "skipped_no_entry_bar": int(use["no_entry"].sum()), "skipped_no_prices": int(use["no_series"].sum()),
                   "flagged_positions": int(p["flagged"].sum()), "ended_positions": int(p["ended"].sum()),
                   "close_only_positions": 0}
            rows.append(rec)
    head = ["표본", "N", "쓴 날짜 (기간)", "포지션", "종목", "지평이 끝난 날짜 60 / 120 / 250일", "ATR 게이트로 건너뜀", "낡은 신호·진입 봉 없음·시세 없음",
            "의심 봉이 낀 포지션", "시세가 끊긴 종목의 포지션"]
    body = []
    for r in rows:
        body.append([SAMPLE_KO[(r["market"], r["sample"])], str(r["N"]),
                     f"{r['dates_used']}개 ({r['first_date']} ~ {r['last_date']})" + (f", 못 채운 날짜 {r['dates_short']}개 제외" if r["dates_short"] else ""),
                     str(r["positions"]), str(r["tickers"]), f"{r['dates_h60']} / {r['dates_h120']} / {r['dates_h250']}",
                     str(r["skipped_atr_gate"]), f"{r['skipped_stale']} · {r['skipped_no_entry_bar']} · {r['skipped_no_prices']}",
                     str(r["flagged_positions"]), str(r["ended_positions"])])
    md.append(_table(head, body))
    # 자료 조립 확인: 신호 종가 → 지평 종가 수익이 패널의 전향수익률과 같은가
    chk = []
    for h in HORIZONS:
        d = (one[f"cc_{h}"] - one[f"fwd_{h}"]).abs().dropna()
        if len(d):
            chk.append(f"{h}일: {len(d)}건 중 {(d < 1e-4).mean() * 100:.1f}%가 0.01%p 안, 최대 차이 {d.max() * 100:.2f}%p")
    md.append("\n패널 전향수익률과의 대조(신호 종가 → 지평 종가, 진입 전 포지션 기준): " + " · ".join(chk))
    return rows, "\n".join(md)


def trigger_md(trig: list[dict]) -> str:
    out = []
    for (mk, smp), title in SAMPLE_KO.items():
        body = []
        for arm in ("S25", "S40", "S70"):
            cells = [f"`{arm}` {ALL_ARMS[arm].stop_k:g}×ATR"]
            for h in HORIZONS:
                r = _pick(trig, market=mk, sample=smp, N=30, within=h, arm=arm)
                cells.append(f"{pct(r.get('rate'), 0, False)} ({r.get('n_dates', 0)}날짜)" if r else "—")
            cells.append(" / ".join(f"{x}%" for x in TABLE_C1[ALL_ARMS[arm].stop_k]))
            body.append(cells)
        out.append(f"\n**{title}**\n\n" + _table(["손절 거리", "60일 안", "120일 안", "250일 안", "표 C-1(무작위 행보) 60 / 120 / 250"], body))
    return "\n".join(out)


def post_md(post: list[dict]) -> str:
    out = []
    for (mk, smp), title in SAMPLE_KO.items():
        body = []
        for arm in ("S25", "S40", "S70"):
            for h in (60, 120):
                r = _pick(post, market=mk, sample=smp, N=30, arm=arm, after=h)
                if not r:
                    continue
                ci = f"{pp(r['excess_ci_lo'])} ~ {pp(r['excess_ci_hi'])}" if r.get("excess_ci_lo") is not None else "—"
                body.append([f"`{arm}`", f"{h}일", f"{r['n_with_window']} / {r['n_stopped']}", pct(r["mean"]), pct(r["median"]),
                             pct(r["share_up"], 0, False), pct(r["bench_mean"]), pp(r["excess_date_mean"]), ci, num(r.get("excess_date_t"), 1)])
        if body:
            out.append(f"\n**{title}**\n\n" + _table(["변형", "판 뒤", "건수(창이 끝난 것 / 손절 전체)", "평균", "중앙", "오른 비율", "같은 기간 지수",
                                                      "지수 대비(날짜 평균)", "95% 구간", "t"], body))
    return "\n".join(out)


def rmult_md(rm: list[dict]) -> str:
    out = []
    for (mk, smp), title in SAMPLE_KO.items():
        h = MAIN_H[smp]
        body = []
        for arm in ("S25", "S40", "S70"):
            r = _pick(rm, market=mk, sample=smp, N=30, horizon=h, arm=arm)
            if not r:
                continue
            ci = f"{num(r['ci_lo'])} ~ {num(r['ci_hi'])}" if r.get("ci_lo") is not None else "—"
            body.append([f"`{arm}`", pct(r["size_vs_s25"], 1, False), num(r["mean_r"]) + "R", num(r["median_r"]) + "R", num(r["p5_r"]) + "R",
                         num(r["worst_r"]) + "R", (num(r["d_vs_s25"]) + "R") if r.get("d_vs_s25") is not None else "기준", ci if arm != "S25" else ""])
        if body:
            out.append(f"\n**{title} — {h}거래일**\n\n" + _table(["변형", "같은 위험일 때 포지션 크기", "평균", "중앙", "하위 5%", "최악", "`S25` 대비 차이", "95% 구간"], body))
    return "\n".join(out)


def winner_md(win: list[dict]) -> str:
    out = []
    for (mk, smp), title in SAMPLE_KO.items():
        h = MAIN_H[smp]
        body = []
        for arm in ("H0", "S25", "CH_START", "TP2H", "TP2H_CH_START", "TP2H_CH_AFTER"):
            r = _pick(win, market=mk, sample=smp, N=30, horizon=h, arm=arm)
            if r:
                body.append([f"`{arm}` {ARM_KO[arm]}", pct(r["winner_mean"]), pct(r["winner_median"]), pct(r["kept_share"], 0, False),
                             pct(r["winner_out_rate"], 0, False)])
        if not body:
            continue
        r0 = _pick(win, market=mk, sample=smp, N=30, horizon=h, arm="H0")
        txt = f"\n**{title} — {h}거래일** (승자 = 손절 없이 들고 있었을 때 수익이 {pct(r0['cutoff'])} 이상인 {r0['n_winners']}개)\n\n"
        txt += _table(["변형", "승자들의 평균 수익", "중앙", "무손절 수익 중 남긴 몫", "지평 전에 전량 청산된 비율"], body)
        extra = []
        for name in ("CH_START − S25", "TP2H_CH_START − TP2H", "TP2H_CH_AFTER − TP2H", "TP2H_CH_START − TP2H_CH_AFTER"):
            c = _pick(win, market=mk, sample=smp, N=30, horizon=h, arm=name)
            if c and c.get("winner_mean") is not None:
                ci = f" (95% 구간 {pp(c['ci_lo'])} ~ {pp(c['ci_hi'])}, t {num(c.get('t'), 1)})" if c.get("ci_lo") is not None else ""
                extra.append(f"`{name}` {pp(c['winner_mean'])}{ci}")
        out.append(txt + "\n\n승자에서의 차이(날짜 평균): " + " · ".join(extra))
    return "\n".join(out)


def gap_md(gap: list[dict]) -> str:
    out = []
    for (mk, smp), title in SAMPLE_KO.items():
        body = []
        for arm in ("S25", "S25_NC", "S25_TOUCH"):
            r = _pick(gap, market=mk, sample=smp, N=30, arm=arm)
            if not r:
                continue
            body.append([f"`{arm}` {ARM_KO[arm]}", f"{r['n_stopped']} / {r['n_positions']}", num(r["loss_r_mean"]) + "R", num(r["loss_r_median"]) + "R",
                         num(r["slip_q50"]) + "R", num(r["slip_q90"]) + "R", num(r["slip_q95"]) + "R", num(r["slip_q99"]) + "R", num(r["slip_q100"]) + "R",
                         pct(r["worse_1_5"], 0, False), pct(r["worse_2"], 0, False), f"{r['worst_loss_pct']:.0f}%"])
        if not body:
            continue
        txt = f"\n**{title}** (재생 창 전체에서 손절로 판 포지션)\n\n" + _table(
            ["집행", "손절 건수 / 포지션", "평균 실현 손익", "중앙", "손절가를 넘어간 폭: 중앙", "90%", "95%", "99%", "최대", "−1.5R보다 나쁨", "−2R보다 나쁨", "가장 큰 손실"], body)
        r = _pick(gap, market=mk, sample=smp, N=30, arm="S25")
        if r:
            txt += (f"\n\n`S25`의 넘어간 폭을 둘로 나누면: 판정 종가가 손절가 아래로 내려간 폭 평균 {num(r['overshoot_mean'])}R"
                    f"(95% {num(r['overshoot_q95'])}R), 밤사이 갭(판정 종가 − 다음 시가) 평균 {num(r['overnight_mean'])}R"
                    f"(95% {num(r['overnight_q95'])}R, 최대 {num(r['overnight_q100'])}R). 시가가 손절가 아래였던 체결 {r['gap_fills']}건"
                    + (f", 점하한가 체결 {r['locked_limit_down']}건." if mk == "KR" else "."))
        out.append(txt)
    return "\n".join(out)


def contrast_md(con: list[dict], pairs, with_power: bool = False) -> str:
    head = ["실험", "대비", "KR 표본내 250일", "US 표본내 250일", "KR 표본외 120일", "US 표본외 120일"]
    body = []
    for exp, arm, ref in pairs:
        cells = [exp, f"`{arm}` − `{ref}`"]
        for mk, smp in (("KR", "IS"), ("US", "IS"), ("KR", "OOS"), ("US", "OOS")):
            c = _pick(con, arm=arm, ref=ref, market=mk, sample=smp, horizon=MAIN_H[smp])
            if not c:
                cells.append("—")
            elif with_power:
                cells.append(f"표준오차 {pp(c.get('se'), 2)[1:]} → 최소 {pp(c.get('mde'), 1)[1:]} ({c['n_dates']}날짜)")
            else:
                ci = f" [{pp(c['ci_lo'])} ~ {pp(c['ci_hi'])}]" if "ci_lo" in c else ""
                cells.append(f"{pp(c['mean'])}{ci}")
        body.append(cells)
    return _table(head, body)


def takeaways(v: dict, lev: list[dict], con: list[dict], trig: list[dict], win: list[dict], gap: list[dict]) -> dict:
    """실험마다 한 줄(화면용). 숫자는 주 분석(N = 30, 표본내 250거래일)에서 가져온다."""
    def D_(arm, ref, mk):
        return _pick(con, arm=arm, ref=ref, market=mk, sample="IS", horizon=250).get("mean")

    def L_(arm, mk, key):
        return _pick(lev, arm=arm, market=mk, sample="IS", horizon=250).get(key)

    def rate(arm, mk):
        return _pick(trig, market=mk, sample="IS", N=30, within=250, arm=arm).get("rate")

    def kept(arm, mk):
        return _pick(win, market=mk, sample="IS", N=30, horizon=250, arm=arm).get("kept_share")

    def loss(arm, mk):
        return _pick(gap, market=mk, sample="IS", N=30, arm=arm).get("loss_r_mean")

    def two(arm, ref):
        return f"한국 {pp(D_(arm, ref, 'KR'))}, 미국 {pp(D_(arm, ref, 'US'))}"

    def unsettled(arm, ref):
        """두 표본내 모두에서 95% 구간이 0을 품는가."""
        c = [_pick(con, arm=arm, ref=ref, market=mk, sample="IS", horizon=250) for mk in ("KR", "US")]
        return all(x.get("ci_lo", -1) < 0 < x.get("ci_hi", 1) for x in c)

    detail = {
        "E1": (f"2.5×ATR 손절은 250거래일 안에 한국 {pct(rate('S25', 'KR'), 0, False)}, 미국 {pct(rate('S25', 'US'), 0, False)}가 발동한다. "
               f"손절이 없을 때보다 가장 나쁜 5%의 손실은 한국 {pct(L_('H0', 'KR', 'p5'), 0)} → {pct(L_('S25', 'KR', 'p5'), 0)}, "
               f"미국 {pct(L_('H0', 'US', 'p5'), 0)} → {pct(L_('S25', 'US', 'p5'), 0)}로 줄고, 평균 수익은 {two('S25', 'H0')} 달라졌다. "
               f"넓혔을 때 2.5×ATR 대비 평균 수익 차이 — 4×: {two('S40', 'S25')} / 7×: {two('S70', 'S25')}."),
        "E2": (f"손절만 둔 포지션에서 가장 많이 오른 10%를 빼면 나머지의 평균 수익은 한국 {pct(L_('S25', 'KR', 'mean_ex_top10'))}, "
               f"미국 {pct(L_('S25', 'US', 'mean_ex_top10'))}다. +2R에 절반을 팔면 평균 수익이 {two('TP2H', 'S25')}, "
               f"+3R에 3분의 1을 팔면 {two('TP3T', 'S25')} 달라졌다. 수익의 흔들림(표준편차)은 한국 {pct(L_('S25', 'KR', 'sd'), 0, False)} → "
               f"{pct(L_('TP2H', 'KR', 'sd'), 0, False)}, 미국 {pct(L_('S25', 'US', 'sd'), 0, False)} → {pct(L_('TP2H', 'US', 'sd'), 0, False)}로 준다."),
        "E3": (f"3×ATR(22) 트레일링을 처음부터 켜면 크게 오른 종목이 낸 수익 중 한국 {pct(kept('CH_START', 'KR'), 0, False)}, "
               f"미국 {pct(kept('CH_START', 'US'), 0, False)}만 남는다(손절만 둘 때 {pct(kept('S25', 'KR'), 0, False)}·{pct(kept('S25', 'US'), 0, False)}). "
               f"전체 평균 수익은 {two('CH_START', 'S25')} 달라졌다"
               + ("(두 시장 모두 95% 구간이 0을 품는다)." if unsettled("CH_START", "S25") else ".")),
        "E4": (f"장중 도달 매도는 손절 한 번의 평균 손실이 작다(한국 {num(loss('S25_TOUCH', 'KR'))}R 대 {num(loss('S25', 'KR'))}R, "
               f"미국 {num(loss('S25_TOUCH', 'US'))}R 대 {num(loss('S25', 'US'))}R). 포지션 평균 수익의 차이는 {two('S25_TOUCH', 'S25')}. "
               f"다음 날 종가에 파는 것과 시가에 파는 것의 차이는 {two('S25_NC', 'S25')}."),
    }
    return {e: {"takeaway": v[e]["headline"], "detail": detail[e]} for e in detail}


def exploratory(pos: pd.DataFrame, audit: pd.DataFrame, n: int = 30) -> tuple[list[dict], str]:
    """**탐색 — 사전 등록에 없는 들여다보기.** 판정에 쓰지 않는다. 결과가 몇 개 날짜·몇 개 종목에 기대는지 보려는 것이다."""
    rows, md = [], []
    for s in samples(pos, audit, n):
        if s.h != MAIN_H[s.sample]:
            continue
        h0, s25, tp = s.mat("H0"), s.mat("S25"), s.mat("TP2H")
        rec = {"market": s.market, "sample": s.sample, "N": n, "horizon": s.h, "n_dates": len(s.dates)}
        for arm, ref in ((a, r) for _, a, r in MAIN_CONTRASTS):
            d = s.mat(arm).mean(axis=1) - s.mat(ref).mean(axis=1)
            loo = [(d.sum() - x) / (len(d) - 1) for x in d] if len(d) > 1 else [float("nan")]
            rec[f"loo_min_{arm}_vs_{ref}"], rec[f"loo_max_{arm}_vs_{ref}"] = float(min(loo)), float(max(loo))
        cm, diff = h0.mean(axis=1), s25.mean(axis=1) - h0.mean(axis=1)
        up = cm > 0
        rec.update(cohorts_up=int(up.sum()), stop_effect_up=float(diff[up].mean()) if up.any() else None,
                   cohorts_down=int((~up).sum()), stop_effect_down=float(diff[~up].mean()) if (~up).any() else None,
                   corr_cohort_return_vs_stop_effect=float(np.corrcoef(cm, diff)[0, 1]) if len(cm) > 2 else None)
        f = s.frame("S25")
        stopped = f[f"out_{s.h}"].to_numpy(dtype=bool).reshape(h0.shape)
        extra = (h0 - s25)[stopped]
        sess = f.loc[f[f"out_{s.h}"], "trig_sess"].to_numpy(dtype=float)
        rec.update(stopped=int(stopped.sum()), stopped_share_higher_if_held=float((extra > 0).mean()),
                   stopped_extra_if_held_mean=float(extra.mean()), stopped_extra_if_held_median=float(np.median(extra)),
                   sessions_to_stop_q25=float(np.quantile(sess, 0.25)), sessions_to_stop_median=float(np.median(sess)),
                   sessions_to_stop_q75=float(np.quantile(sess, 0.75)),
                   never_stopped_mean=float(h0[~stopped].mean()), never_stopped_median=float(np.median(h0[~stopped])))
        k = max(1, int(math.ceil(0.01 * s25.size)))
        cut = np.sort(s25.ravel())[-k]
        keep = s25 < cut
        rec.update(top1pct_positions=int(k), tp2h_vs_s25_all=float((tp - s25).mean()), tp2h_vs_s25_ex_top1pct=float((tp - s25)[keep].mean()),
                   tp2h_better_positions=int((tp > s25 + 1e-12).sum()), tp2h_worse_positions=int((tp < s25 - 1e-12).sum()))
        rows.append(rec)
    head = ["표본", "손절 − 무손절: 오른 코호트 / 내린 코호트", "코호트 수익과 손절 효과의 상관", "손절된 포지션 중 들고 있었으면 더 높게 끝난 비율",
            "들고 있었을 때의 추가 수익: 평균 / 중앙", "손절까지 걸린 거래일: 25% / 중앙 / 75%", "`TP2H` − `S25`: 전체 / 가장 오른 1%를 빼고"]
    body = []
    for r in rows:
        body.append([SAMPLE_KO[(r["market"], r["sample"])] + f" {r['horizon']}일",
                     f"{pp(r['stop_effect_up'])} ({r['cohorts_up']}개) / {pp(r['stop_effect_down'])} ({r['cohorts_down']}개)",
                     num(r["corr_cohort_return_vs_stop_effect"]), f"{pct(r['stopped_share_higher_if_held'], 0, False)} ({r['stopped']}건)",
                     f"{pp(r['stopped_extra_if_held_mean'])} / {pp(r['stopped_extra_if_held_median'])}",
                     f"{r['sessions_to_stop_q25']:.0f} / {r['sessions_to_stop_median']:.0f} / {r['sessions_to_stop_q75']:.0f}",
                     f"{pp(r['tp2h_vs_s25_all'])} / {pp(r['tp2h_vs_s25_ex_top1pct'])} ({r['top1pct_positions']}개 제외)"])
    md.append(_table(head, body))
    head2 = ["대비"] + [SAMPLE_KO[(r["market"], r["sample"])] for r in rows if r["sample"] == "IS"]
    body2 = []
    for _, arm, ref in MAIN_CONTRASTS:
        body2.append([f"`{arm}` − `{ref}`"] + [f"{pp(r[f'loo_min_{arm}_vs_{ref}'])} ~ {pp(r[f'loo_max_{arm}_vs_{ref}'])}" for r in rows if r["sample"] == "IS"])
    md.append("\n날짜 하나를 뺐을 때 평균 차이가 움직이는 범위(표본내 250거래일):\n\n" + _table(head2, body2))
    return rows, "\n".join(md)


def by_date_rows(pos: pd.DataFrame, audit: pd.DataFrame, n: int = 30) -> list[dict]:
    """날짜(코호트)별 변형 평균 수익 — 유의성 판단의 표본 단위 그대로."""
    out = []
    for s in samples(pos, audit, n):
        for arm in ARMS:
            m = s.mat(arm).mean(axis=1)
            for d, x in zip(s.dates, m):
                out.append({"market": s.market, "sample": s.sample, "N": n, "horizon": s.h, "date": str(pd.Timestamp(d).date()),
                            "arm": arm, "mean_ret": float(x)})
    return out


def aggregate(pos: pd.DataFrame, audit: pd.DataFrame, entries: pd.DataFrame) -> dict:
    res: dict = {}
    all_arms = {e: x["arms"] for e, x in {**EXPERIMENTS, **SENS}.items()}
    all_pairs = {e: x["contrasts"] for e, x in {**EXPERIMENTS, **SENS}.items()}
    for n, tag in ((30, "30"), (15, "15")):
        lev, con = [], []
        for exp in all_arms:
            arms = all_arms[exp] if exp != "E2" else ["H0"] + all_arms[exp]
            lev += [r for r in level_rows(pos, audit, exp, arms, n)]
            con += contrast_rows(pos, audit, exp, all_pairs[exp], n)
        # 같은 변형이 여러 실험에 나온다 → 수준 표는 (표본, 변형)마다 한 줄만 남긴다(값이 같다)
        seen, uniq = set(), []
        for r in lev:
            key = (r["market"], r["sample"], r["N"], r["horizon"], r["arm"])
            if key not in seen:
                seen.add(key)
                uniq.append(r)
        res[f"lev{tag}"], res[f"con{tag}"] = uniq, con
    res["trig"] = trigger_rows(pos, audit, 30) + trigger_rows(pos, audit, 15)
    res["post"] = post_rows(pos, audit, 30)
    res["rmult"] = rmult_rows(pos, audit, 30)
    res["gap"] = gap_rows(pos, audit, 30)
    res["win"] = winner_rows(pos, audit, 30, ["S25", "CH_START", "TP2H", "TP2H_CH_START", "TP2H_CH_AFTER"])
    flag_pairs = [(a, r) for _, a, r in MAIN_CONTRASTS]
    res["con_flag"] = contrast_rows(pos, audit, "flag", flag_pairs, 30, drop_flagged=True)
    res["cov"], res["coverage_md"] = coverage(pos, audit, entries)
    res["verdicts"] = verdicts(res["con30"], res["con15"], res["win"])
    res["takeaways"] = takeaways(res["verdicts"], res["lev30"], res["con30"], res["trig"], res["win"], res["gap"])
    res["by_date"] = by_date_rows(pos, audit)
    res["explore"], res["explore_md"] = exploratory(pos, audit)
    res["trigger_md"], res["post_md"], res["rmult_md"] = trigger_md(res["trig"]), post_md(res["post"]), rmult_md(res["rmult"])
    res["winner_md"], res["gap_md"] = winner_md(res["win"]), gap_md(res["gap"])
    res["n15_md"] = contrast_md(res["con15"], MAIN_CONTRASTS)
    res["main_md"] = contrast_md(res["con30"], MAIN_CONTRASTS)
    res["flag_md"] = contrast_md(res["con_flag"], MAIN_CONTRASTS)
    res["power_md"] = contrast_md(res["con30"], MAIN_CONTRASTS, with_power=True)
    one = pos[(pos["arm"] == "TP2H")]
    res["both_in_one_bar"] = {mk: int(one.loc[one["market"] == mk, "both"].sum()) for mk in ("KR", "US")}
    return res


def _clean(o):
    """JSON으로 내보낼 수 있게: numpy 값은 파이썬 값으로, NaN은 null로, 소수는 6자리로."""
    if isinstance(o, dict):
        return {str(k): _clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_clean(v) for v in o]
    if isinstance(o, (np.bool_, bool)):
        return bool(o)
    if isinstance(o, (np.integer,)):
        return int(o)
    if isinstance(o, (np.floating, float)):
        return None if not np.isfinite(o) else round(float(o), 6)
    if isinstance(o, (pd.Timestamp,)):
        return str(o.date())
    return o


def _dump_json(o, depth: int = 5, level: int = 0) -> str:
    """위쪽 depth 단계까지만 줄을 나누고 그 아래는 한 줄로 쓴다(파일을 작게, 그래도 변형 단위로는 비교할 수 있게)."""
    if not isinstance(o, dict) or level >= depth or not o:
        return json.dumps(o, ensure_ascii=False, separators=(", ", ": "))
    pad = " " * (level + 1)
    body = ",\n".join(f"{pad}{json.dumps(str(k), ensure_ascii=False)}: {_dump_json(v, depth, level + 1)}" for k, v in o.items())
    return "{\n" + body + "\n" + " " * level + "}"


def summary_json(res: dict) -> dict:
    exps = {}
    keep = ("n_dates", "n_pos", "mean", "mean_net", "median", "p5", "worst", "best", "sd", "win", "held", "out_rate", "tp_rate",
            "top10_share", "mean_ex_top10")
    ckeep = ("ref", "mean", "se", "t", "ci_lo", "ci_hi", "mde", "pos_dates", "p5_diff", "p5_ci_lo", "p5_ci_hi")
    for exp, spec in {**EXPERIMENTS, **SENS}.items():
        refs = {}
        for arm, ref in spec["contrasts"]:
            refs.setdefault(arm, ref)
        variants = {}
        for arm in spec["arms"]:
            node: dict = {"label": ARM_KO[arm], "spec": {k: getattr(ALL_ARMS[arm], k) for k in ("stop_k", "stop_basis", "stop_exec", "tp_r", "tp_frac", "trail_mult", "trail_after_tp")}}
            if ALL_ARMS[arm].trail_mult:
                node["spec"]["trail_atr_window"] = 14 if arm.endswith("_A14") else 22
            for mk in ("KR", "US"):
                node[mk] = {}
                for smp in ("IS", "OOS"):
                    node[mk][smp] = {}
                    for h in HORIZONS:
                        r = _pick(res["lev30"], market=mk, sample=smp, horizon=h, arm=arm)
                        if not r:
                            continue
                        m = {k: r.get(k) for k in keep}
                        ref = refs.get(arm)
                        if ref:
                            c = _pick(res["con30"], arm=arm, ref=ref, market=mk, sample=smp, horizon=h)
                            m["vs_ref"] = {k: c.get(k) for k in ckeep}
                        t = _pick(res["trig"], market=mk, sample=smp, N=30, within=h, arm=arm)
                        if t:
                            m["trigger_rate"] = t.get("rate")
                            m["trigger_rate_random_walk"] = t.get("random_walk")
                        node[mk][smp][f"h{h}"] = m
            variants[arm] = node
        exps[exp] = {"variants": variants}
    for e in ("E1", "E2", "E3", "E4"):
        exps[e]["takeaway"] = res["takeaways"][e]["takeaway"]
        exps[e]["detail"] = res["takeaways"][e]["detail"]
        exps[e]["verdict"] = res["verdicts"][e]
    exps["E3_A14"]["note"] = "민감도: 트레일링에 ATR(14) — 운영 엔진이 쓰는 창. 판정에는 쓰지 않는다."
    exps["E4_K"]["note"] = "민감도: 집행 방식 비교를 4×ATR·7×ATR에서. 판정에는 쓰지 않는다."
    return {
        "generated_by": "backtest/exit_rules_backtest.py",
        "prereg": "exports/exit_rules_prereg_2026-12-29.md",
        "report": "docs/출구-규칙-백테스트-2026-12-29.md",
        "units": "수익·비율은 소수(0.05 = 5%). R = 2.5 × 진입 시 ATR(14). 지평 h60/h120/h250 = 시장 거래일.",
        "main": {"N": 30, "horizon": {"IS": 250, "OOS": 120}, "periods": {"IS": "표본내(KR은 2022-06 이후 클린)", "OOS": "순수 표본외(2025-03 이후)"}},
        "caveats": ["미국은 생존 종목만 — 손절의 효과는 과소, 보유 수익은 과대 쪽으로 치우친다", "분기말 진입만(KR 11+6날짜, US 25+6날짜)",
                    "판 돈은 지평 끝까지 현금 — 다시 굴리는 효과는 재지 않았다", "수정주가 기준, 호가 단위·세금·한국 하한가 체결 불가는 반영하지 않았다"],
        "coverage": res["cov"],
        "experiments": exps,
        "sensitivity": {"n15_main_contrasts": [r for r in res["con15"] if (r["arm"], r["ref"]) in {(a, b) for _, a, b in MAIN_CONTRASTS}
                                                and r["horizon"] == MAIN_H[r["sample"]]],
                        "excluding_suspect_bars": [r for r in res["con_flag"] if r["horizon"] == MAIN_H[r["sample"]]]},
        "post_stop_returns": res["post"], "gap_losses": res["gap"], "r_multiples": res["rmult"],
        "stop_and_tp_in_one_bar": res["both_in_one_bar"],
    }


def write_outputs(res: dict, pos: pd.DataFrame, audit: pd.DataFrame, entries: pd.DataFrame) -> None:
    def csv(name: str, rows: list[dict], drop=()) -> None:
        df = pd.DataFrame(rows).drop(columns=list(drop), errors="ignore")
        num_cols = df.select_dtypes(include=[float]).columns
        df[num_cols] = df[num_cols].round(6)
        df.to_csv(EXP / f"exit_rules_{name}.csv", index=False, encoding="utf-8", lineterminator="\n")

    csv("levels", res["lev30"] + res["lev15"])
    csv("contrasts", res["con30"] + res["con15"])
    csv("trigger", res["trig"])
    csv("post_stop", res["post"])
    csv("r_multiple", res["rmult"])
    csv("gap", res["gap"])
    csv("winners", res["win"])
    csv("coverage", res["cov"])
    csv("sens_suspect", res["con_flag"])
    csv("by_date", res["by_date"])
    csv("exploratory", res["explore"])
    a = audit.copy()
    a["date"] = pd.to_datetime(a["date"]).dt.date
    a.to_csv(EXP / "exit_rules_audit_dates.csv", index=False, encoding="utf-8", lineterminator="\n")
    (EXP / "exit_rules_summary.json").write_text(_dump_json(_clean(summary_json(res))) + "\n", encoding="utf-8")
    write_tables(res, D.CACHE / "tables.md")
    print("판정:", flush=True)
    for e in ("E1", "E2", "E3", "E4"):
        print(f"  {e}: {res['verdicts'][e]['decision']}", flush=True)
    print(f"  익절가와 손절가가 한 봉에 겹쳐 손절로 처리한 횟수(TP2H): {res['both_in_one_bar']}", flush=True)


def verify() -> int:
    """재생 전체를 tests/test_exit_sim.py 의 독립 구현(rules 모듈을 쓰지 않는 비교식)과 체결 하나하나 대조한다."""
    sys.path.insert(0, str(D.ROOT / "tests"))
    import test_exit_sim as T

    stat = {"runs": 0, "same": 0, "fills": 0}

    def check(bars, atr, spec, trail_atr, res):
        got = [(f.kind, f.i, f.price, f.qty) for f in res.fills]
        want = T._reference(bars, atr, spec, trail_atr)
        stat["runs"] += 1
        stat["fills"] += len(got)
        stat["same"] += got == want
        if got != want and stat["runs"] - stat["same"] <= 5:
            print(f"  다름: {spec.name} {bars[0].date} {got[:2]} vs {want[:2]}", flush=True)

    for mk in ("KR", "US"):
        replay(mk, check=check)
    print(f"독립 구현 대조: 재생 {stat['runs']:,}건(체결 {stat['fills']:,}건) 중 {stat['same']:,}건 일치", flush=True)
    return 0 if stat["runs"] == stat["same"] else 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--reuse", action="store_true", help="저장해 둔 포지션 표로 집계만 다시")
    ap.add_argument("--verify", action="store_true", help="재생 결과를 독립 구현과 대조만 한다(파일을 쓰지 않는다)")
    args = ap.parse_args()
    if args.verify:
        return verify()
    t0 = time.time()
    ppath, apath, epath = D.CACHE / "positions.parquet", D.CACHE / "audit.parquet", D.CACHE / "entries.parquet"
    if args.reuse and ppath.exists():
        pos, audit, entries = pd.read_parquet(ppath), pd.read_parquet(apath), pd.read_parquet(epath)
    else:
        parts = [replay(mk) for mk in ("KR", "US")]
        pos = pd.concat([p[0] for p in parts], ignore_index=True)
        entries = pd.concat([p[1] for p in parts], ignore_index=True)
        audit = pd.concat([p[2] for p in parts], ignore_index=True)
        pos.to_parquet(ppath, index=False)
        audit.to_parquet(apath, index=False)
        entries.to_parquet(epath, index=False)
    print(f"포지션 표 {len(pos):,}행 (진입 {len(entries):,} × 변형 {len(ALL_ARMS)})  {time.time() - t0:.0f}s", flush=True)
    res = aggregate(pos, audit, entries)
    write_outputs(res, pos, audit, entries)
    print(f"끝  {time.time() - t0:.0f}s", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
