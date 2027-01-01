#!/usr/bin/env python3
"""audit_01_passflags.py — 운영 랭킹(engine.apply_filters)은 필터가 passed=False 를 내면 그 종목을 순위표에서 뺀다.
월말 패널에는 _pass_* 열이 있는데 시뮬레이터가 쓰는가? 상위 15·B0 거래에 passed=False 종목이 몇 개인지 센다. 읽기만 한다."""
from __future__ import annotations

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
pd.set_option("display.width", 250)
pd.set_option("display.max_columns", 60)
pd.set_option("display.max_rows", 200)

L_KEYS = ["drawdown", "atr_risk", "fundamental", "altman_z", "piotroski", "gross_profit"]
W = np.array([0.10, 0.20, 0.25, 0.18, 0.20, 0.10])
FUND4 = ["fundamental", "altman_z", "piotroski", "gross_profit"]


def composite(S, w):
    A = ~np.isnan(S)
    num = np.where(A, S, 0.0) @ w
    den = A.astype(float) @ w
    with np.errstate(invalid="ignore", divide="ignore"):
        return np.where(den > 1e-12, num / den, np.nan)


for mk in ("KR", "US"):
    p = pd.read_parquet(TM / f"panel_{mk}.parquet")
    p["date"] = pd.to_datetime(p["date"])
    p["L"] = composite(p[[f"_score_{k}" for k in L_KEYS]].to_numpy(dtype=float), W)
    p["fund4"] = p[[f"_score_{k}" for k in FUND4]].notna().all(axis=1)
    pass_cols = [c for c in p.columns if c.startswith("_pass_")]
    print(f"===== {mk}: rows {len(p)}")
    for c in pass_cols:
        print(f"  {c}: False {int((~p[c]).sum())} ({(~p[c]).mean():.2%})")
    print("  capital_impairment True:", int(p["capital_impairment"].sum()))
    q = p[p["fund4"] & p["L"].notna()].sort_values(["date", "L", "ticker"], ascending=[True, False, True]).copy()
    q["rank"] = q.groupby("date").cumcount() + 1
    top = q[q["rank"] <= 15]
    print(f"  fund4 rows {len(q)}, of which _pass_fundamental False: {int((~q['_pass_fundamental']).sum())} ({(~q['_pass_fundamental']).mean():.2%})")
    print(f"  top15 rows {len(top)}, _pass_fundamental False: {int((~top['_pass_fundamental']).sum())}"
          f" on {top.loc[~top['_pass_fundamental'], 'date'].nunique()} dates")
    bad = top[~top["_pass_fundamental"]]
    if len(bad):
        print(bad[["date", "ticker", "rank", "L", "capital_impairment", "raw_revenue_yoy", "raw_debt_to_equity",
                   "_score_fundamental", "raw_altman_z", "raw_f_score"]].to_string())
    tr = pd.read_csv(EXP / f"tmsim_trades_{mk}.csv", dtype={"ticker": str})
    tr["signal"] = pd.to_datetime(tr["signal"])
    m = tr.merge(q[["date", "ticker", "rank", "L", "_pass_fundamental", "capital_impairment", "raw_revenue_yoy",
                    "raw_debt_to_equity", "fund_period", "delisted_file", "ended"]],
                 left_on=["signal", "ticker"], right_on=["date", "ticker"], how="left")
    print(f"  B0 trades {len(tr)}: matched to panel {int(m['rank'].notna().sum())}, _pass_fundamental False {int((m['_pass_fundamental'] == False).sum())}")  # noqa: E712
    print(m.loc[m["_pass_fundamental"] == False, ["signal", "ticker", "rank", "kind", "ret", "capital_impairment",  # noqa: E712
                                                  "raw_revenue_yoy", "raw_debt_to_equity"]].to_string())
    print("  B0 trades by delisted_file/ended:", m["delisted_file"].sum(), m["ended"].sum())
    print("  fund_period lag (signal year - period year) dist:",
          (m["signal"].dt.year - pd.to_datetime(m["fund_period"]).dt.year).value_counts().sort_index().to_dict())
