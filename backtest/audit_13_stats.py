#!/usr/bin/env python3
"""audit_13_stats.py — 원 연구의 불확실성 계산을 내 코드로 다시 한다(저장된 일별 곡선에서).

  1. 달 블록 원형 부트스트랩(12개월, 5,000회)을 다시 구현해 구간·표준오차·최소 검출 차이가 재현되는지.
  2. 블록 길이(6·12·24개월)에 따라 구간이 얼마나 달라지는지.
  3. 독립 덩어리가 몇 개뿐일 때의 대안: 달력 연도별 수익의 t 구간(자유도 = 연도 수 − 1), 겹치지 않는 12개월 토막의 t 구간.
  4. 연 로그수익의 분모(252일) 대 실제 달력 길이.
출력: exports/audit_stats.json
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
EXP = ROOT / "exports"
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

T975 = {1: 12.706, 2: 4.303, 3: 3.182, 4: 2.776, 5: 2.571, 6: 2.447, 7: 2.365, 8: 2.306, 9: 2.262, 10: 2.228}


def mdd(r: np.ndarray) -> float:
    c = np.concatenate([[0.0], np.cumsum(r)])
    return float(1 - np.exp(-(np.maximum.accumulate(c) - c).max()))


def month_blocks(dates: pd.DatetimeIndex, sig_days: list[pd.Timestamp]) -> list[np.ndarray]:
    pos = [int(dates.get_loc(d)) for d in sig_days]
    edges = pos + [len(dates) - 1]
    return [np.arange(edges[i], edges[i + 1]) for i in range(len(pos)) if edges[i + 1] > edges[i]]


def boot(ra: np.ndarray, rb: np.ndarray | None, blocks: list[np.ndarray], block: int, B: int = 5000, seed: int = 99) -> dict:
    rng = np.random.default_rng(seed)
    M = len(blocks)
    nb = int(np.ceil(M / block))
    d = ra if rb is None else ra - rb
    ann, dm = np.empty(B), np.empty(B)
    for b in range(B):
        st = rng.integers(0, M, size=nb)
        ms = ((st[:, None] + np.arange(block)[None, :]) % M).reshape(-1)[:M]
        ix = np.concatenate([blocks[m] for m in ms])
        ann[b] = d[ix].sum() / (len(ix) / 252.0)
        dm[b] = mdd(ra[ix]) - (mdd(rb[ix]) if rb is not None else 0.0)
    return {"point": float(d.sum() / (len(d) / 252.0)), "lo": float(np.quantile(ann, .025)), "hi": float(np.quantile(ann, .975)), "se": float(ann.std(ddof=1)),
            "mde": float(2.8 * ann.std(ddof=1)), "mdd_lo": float(np.quantile(dm, .025)), "mdd_hi": float(np.quantile(dm, .975))}


def t_interval(x: np.ndarray) -> dict:
    n = len(x)
    m, s = float(x.mean()), float(x.std(ddof=1))
    t = T975.get(n - 1, 2.0)
    return {"n": n, "mean": m, "sd": s, "lo": m - t * s / np.sqrt(n), "hi": m + t * s / np.sqrt(n)}


out: dict = {}
con = pd.read_csv(EXP / "tmsim_contrasts.csv")
lev = pd.read_csv(EXP / "tmsim_levels.csv")
aud = pd.read_csv(EXP / "tmsim_audit_dates.csv")
for mk in ("KR", "US"):
    eq = pd.read_csv(EXP / f"tmsim_equity_{mk}.csv")
    dates = pd.DatetimeIndex(pd.to_datetime(eq["date"]))
    sig = [pd.Timestamp(x) for x in aud.loc[aud["market"] == mk, "signal_day"]]
    blocks = month_blocks(dates, sig)
    r = {c: np.diff(np.log(eq[c].to_numpy(dtype=float))) for c in eq.columns if c not in ("date", "B0_invested", "regime_above", "RAND_p05", "RAND_p50", "RAND_p95")}
    years = (dates[-1] - dates[0]).days / 365.25
    rec: dict = {"months": len(blocks), "trading_days": len(dates) - 1, "years_calendar": years, "trading_days_per_year": (len(dates) - 1) / years,
                 "annualization_overstatement_252": 252.0 / ((len(dates) - 1) / years)}
    # 1·2. 부트스트랩 재현과 블록 길이
    cases = {"B0 level": ("B0", None), "REG_OFF − B0": ("REG_OFF", "B0"), "MAX10 − B0": ("MAX10", "B0"), "HEAT_OFF − B0": ("HEAT_OFF", "B0"),
             "NOSTOP − B0": ("NOSTOP", "B0"), "B0 − INDEX": ("B0", "INDEX")}
    rec["bootstrap"] = {}
    for name, (a, b) in cases.items():
        per = {}
        for blk in (6, 12, 24):
            per[f"block{blk}"] = boot(r[a], r[b] if b else None, blocks, blk)
        th = None
        if b:
            row = con[(con["market"] == mk) & (con["contrast"] == name)]
            if len(row):
                th = {k: float(row[k].iloc[0]) for k in ("d_ret", "d_ret_lo", "d_ret_hi", "d_ret_se", "mde", "d_mdd_lo", "d_mdd_hi")}
        else:
            row = lev[(lev["market"] == mk) & (lev["variant"] == "B0")]
            th = {k: float(row[k].iloc[0]) for k in ("ann_log", "ann_log_lo", "ann_log_hi")}
        per["study"] = th
        rec["bootstrap"][name] = per
        print(f"[{mk}] {name:14s} 내 12개월 블록: {per['block12']['point']:+.4f} [{per['block12']['lo']:+.4f}, {per['block12']['hi']:+.4f}] se {per['block12']['se']:.4f} | "
              f"6개월 [{per['block6']['lo']:+.4f}, {per['block6']['hi']:+.4f}] · 24개월 [{per['block24']['lo']:+.4f}, {per['block24']['hi']:+.4f}] | 연구 {th}")
    # 3. 연도별·12개월 토막 t 구간
    yr = pd.Series(r["B0"], index=dates[1:]).groupby(lambda x: x.year).sum()
    rec["B0_calendar_year_log_returns"] = {int(k): float(v) for k, v in yr.items()}
    rec["B0_year_t_interval_all_years"] = t_interval(yr.to_numpy())
    full = yr.iloc[1:] if mk == "KR" else yr.iloc[1:]       # 첫 해는 반년
    rec["B0_year_t_interval_full_years"] = t_interval(full.to_numpy())
    seg = [float(np.concatenate(blocks[i:i + 12]).size and r["B0"][np.concatenate(blocks[i:i + 12])].sum()) for i in range(0, len(blocks) - 11, 12)]
    rec["B0_12month_chunks_log"] = seg
    rec["B0_12month_chunks_t_interval"] = t_interval(np.array(seg))
    for name, (a, b) in (("REG_OFF − B0", ("REG_OFF", "B0")), ("MAX10 − B0", ("MAX10", "B0")), ("B0 − INDEX", ("B0", "INDEX"))):
        d = r[a] - r[b]
        seg = np.array([d[np.concatenate(blocks[i:i + 12])].sum() for i in range(0, len(blocks) - 11, 12)])
        rec[f"{name} 12month_chunks_t_interval"] = {**t_interval(seg), "chunks": [float(x) for x in seg]}
    print(f"[{mk}] B0 연도별 로그수익 {rec['B0_calendar_year_log_returns']} → t 구간(온전한 해) {rec['B0_year_t_interval_full_years']}")
    print(f"[{mk}] B0 12개월 토막 {rec['B0_12month_chunks_log']} → t 구간 {rec['B0_12month_chunks_t_interval']}")
    print(f"[{mk}] MAX10 − B0 토막 t 구간 {rec['MAX10 − B0 12month_chunks_t_interval']} · B0 − INDEX {rec['B0 − INDEX 12month_chunks_t_interval']}")
    print(f"[{mk}] 연 환산 분모: 거래일 {len(dates) - 1} / {years:.2f}년 = {rec['trading_days_per_year']:.1f}일 → 252로 나누면 {rec['annualization_overstatement_252']:.3f}배")
    out[mk] = rec
(EXP / "audit_stats.json").write_text(json.dumps(out, ensure_ascii=False, indent=1, default=float), encoding="utf-8")
