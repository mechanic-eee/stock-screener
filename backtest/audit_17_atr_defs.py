#!/usr/bin/env python3
"""audit_17_atr_defs.py — 순위에 쓴 ATR(종가만)과 운영 ATR(OHLC)이 얼마나 다른가: 비율, 순위상관, 100점 포화, 상위 15의 교체.
출력: exports/audit_atr_defs.json
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass
import audit_replay as A  # noqa: E402

EXP = A.EXP
out: dict = {}
for mk in ("KR", "US"):
    W = A.World(mk, EXP / "exit_ohlc_cache" / "tmsim_shipped")
    p = W.panel.copy()
    pct = np.full(len(p), np.nan)
    for i, (t, T) in enumerate(zip(p["ticker"].to_numpy(), p["date"].to_numpy())):
        s = W.stocks.get(t)
        if s is None:
            continue
        si = int(np.searchsorted(s.dates, T, side="right")) - 1
        if si >= 14:
            pct[i] = s.atr[si] / s.c[si] * 100.0
    p["ohlc_pct"] = pct
    p["ohlc_score"] = [A.atr_risk_curve(x) if np.isfinite(x) else np.nan for x in pct]
    f4 = p[[f"_score_{k}" for k in A.FUND4]].notna().all(axis=1)
    q = p[f4 & p["ohlc_pct"].notna() & p["_val_atr_risk"].notna()].copy()
    rho = []
    for _, g in q.groupby("date"):
        a, b = g["_val_atr_risk"].rank(), g["ohlc_pct"].rank()
        rho.append(float(np.corrcoef(a, b)[0, 1]))
    # 상위 15·상위 6의 교체
    W.recandidate(atr_score="panel")
    top_a = [[c.ticker for c in t] for t in W.top]
    W.recandidate(atr_score="ohlc")
    top_b = [[c.ticker for c in t] for t in W.top]
    rec = {"rows": int(len(q)), "ratio_ohlc_over_closeonly_median": float((q["ohlc_pct"] / q["_val_atr_risk"]).median()),
           "rank_corr_mean_by_date": float(np.mean(rho)), "rank_corr_min_by_date": float(np.min(rho)),
           "closeonly_score_100_share": float((q["_score_atr_risk"] >= 99.999).mean()), "ohlc_score_100_share": float((q["ohlc_score"] >= 99.999).mean()),
           "closeonly_score_median": float(q["_score_atr_risk"].median()), "ohlc_score_median": float(q["ohlc_score"].median()),
           "top15_common_mean": float(np.mean([len(set(a) & set(b)) for a, b in zip(top_a, top_b)])),
           "top6_common_mean": float(np.mean([len(set(a[:6]) & set(b[:6])) for a, b in zip(top_a, top_b)])),
           "top1_same_share": float(np.mean([a[:1] == b[:1] for a, b in zip(top_a, top_b)])),
           "months": len(top_a)}
    # 상위 15 안에서 종가 ATR 점수가 100점인 비율(순위가 ATR로 갈리지 않는 정도)
    W.recandidate(atr_score="panel")
    qq = q.merge(pd.DataFrame([{"date": W.months[k], "ticker": c.ticker, "rank": c.rank} for k, t in enumerate(W.top) for c in t]), on=["date", "ticker"])
    rec["top15_closeonly_score_100_share"] = float((qq["_score_atr_risk"] >= 99.999).mean())
    rec["top15_ohlc_score_100_share"] = float((qq["ohlc_score"] >= 99.999).mean())
    rec["top15_ohlc_pct_median"] = float(qq["ohlc_pct"].median())
    out[mk] = rec
    print(f"[{mk}] " + json.dumps(rec, ensure_ascii=False))
(EXP / "audit_atr_defs.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
