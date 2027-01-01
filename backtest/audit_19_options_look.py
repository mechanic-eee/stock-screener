#!/usr/bin/env python3
"""audit_19_options_look.py — 점수 질문 검증의 입력 패널(options_panel_*)의 모양: 표본·clean 표시가 문서가 말한 날짜를 고르는가. 읽기만 한다."""
from __future__ import annotations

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
pd.set_option("display.width", 250)
pd.set_option("display.max_rows", 200)
pd.set_option("display.max_columns", 80)

for mk in ("KR", "US"):
    p = pd.read_parquet(EXP / f"options_panel_{mk}.parquet")
    p["date"] = pd.to_datetime(p["date"])
    print(f"===== {mk} {p.shape}")
    print([c for c in p.columns])
    g = p.groupby(["sample", "clean", "date"]).agg(n=("ticker", "size"), f60=("fwd_60", lambda s: int(s.notna().sum())),
                                                   f120=("fwd_120", lambda s: int(s.notna().sum())), f250=("fwd_250", lambda s: int(s.notna().sum())),
                                                   fund=("_score_fundamental", lambda s: round(float(s.notna().mean()), 2)),
                                                   ey=("_opt_earnings_yield", lambda s: round(float(s.notna().mean()), 2)),
                                                   psr=("_opt_psr", lambda s: round(float(s.notna().mean()), 2)),
                                                   cfy=("_opt_cfo_yield", lambda s: round(float(s.notna().mean()), 2)),
                                                   r250=("fwd_250", "mean"))
    print(g.round(1).to_string())
    print("dup (sample,ticker,date):", int(p.duplicated(["sample", "ticker", "date"]).sum()), " dup (ticker,date):", int(p.duplicated(["ticker", "date"]).sum()))
    for k in ("earnings_yield", "psr", "cfo_yield"):
        r = p[f"_raw_{k}"]
        print(f"  _raw_{k}: n {int(r.notna().sum())} q01 {r.quantile(.01):.4f} q25 {r.quantile(.25):.4f} med {r.median():.4f} q75 {r.quantile(.75):.4f} q99 {r.quantile(.99):.4f} "
              f"neg {float((r < 0).mean()):.2%} | score==0 {float((p[f'_opt_{k}'] == 0).mean()):.2%} score==100 {float((p[f'_opt_{k}'] == 100).mean()):.2%}")
