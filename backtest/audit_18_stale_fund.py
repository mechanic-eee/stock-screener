#!/usr/bin/env python3
"""audit_18_stale_fund.py — 월말 패널의 재무가 얼마나 낡았는가(신호일 − 재무 기준 연도). 미국 EDGAR 경로에는 낡음 상한이 없다.
출력: exports/audit_stale_fund.json
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
EXP = ROOT / "exports"
TM = EXP / "exit_ohlc_cache" / "tmsim_shipped"
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass
out = {}
for mk in ("KR", "US"):
    p = pd.read_parquet(TM / f"panel_{mk}.parquet")
    p["date"] = pd.to_datetime(p["date"])
    f4 = p[[f"_score_{k}" for k in ("fundamental", "altman_z", "piotroski", "gross_profit")]].notna().all(axis=1)
    q = p[f4 & p["fund_period"].notna()].copy()
    lag = q["date"].dt.year - pd.to_datetime(q["fund_period"]).dt.year
    out[mk] = {"fund4_rows": int(len(q)), "lag_years_counts": {int(k): int(v) for k, v in lag.value_counts().sort_index().items()},
               "share_lag_ge_3y": float((lag >= 3).mean()), "share_lag_ge_2y": float((lag >= 2).mean()),
               "tickers_lag_ge_3y": int(q.loc[lag >= 3, "ticker"].nunique())}
    print(f"[{mk}] " + json.dumps(out[mk], ensure_ascii=False))
(EXP / "audit_stale_fund.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
