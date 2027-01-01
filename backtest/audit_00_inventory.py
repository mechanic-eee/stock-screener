#!/usr/bin/env python3
"""audit_00_inventory.py — 독립 검증(2027-01-01): 넘겨받은 중간 산출물(월말 패널·OHLC)의 모양을 먼저 본다. 읽기만 한다."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
EXP = ROOT / "exports"
TM = EXP / "exit_ohlc_cache" / "tmsim"
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass
pd.set_option("display.width", 250)
pd.set_option("display.max_columns", 60)

for mk in ("KR", "US"):
    p = pd.read_parquet(TM / f"panel_{mk}.parquet")
    o = pd.read_parquet(TM / f"ohlc_{mk}.parquet")
    meta = json.loads((TM / f"meta_{mk}.json").read_text(encoding="utf-8"))
    print(f"===== {mk} panel {p.shape}  ohlc {o.shape}")
    print(list(p.columns))
    print(p.dtypes.to_string())
    print("dates", p["date"].min(), p["date"].max(), p["date"].nunique())
    print("dup (ticker,date):", int(p.duplicated(["ticker", "date"]).sum()))
    print("stale_days dist:", p["stale_days"].value_counts().sort_index().to_dict())
    print("ended share:", float(p["ended"].mean()), "delisted_file share:", float(p["delisted_file"].mean()))
    print(p.head(3).T.to_string())
    print("ohlc cols", list(o.columns), "kinds", o["kind"].value_counts().to_dict())
    print("ohlc dup (ticker,date):", int(o.duplicated(["ticker", "date"]).sum()))
    print("ohlc date range", o["date"].min(), o["date"].max(), "tickers", o["ticker"].nunique())
    m = pd.DataFrame.from_dict(meta, orient="index")
    print("meta source", m["source"].value_counts().to_dict())
    if "delisted_file" in m:
        print("meta delisted_file", m["delisted_file"].value_counts(dropna=False).to_dict())
    bad = o[(o["high"] < o["low"]) | (o["high"] < o["close"] - 1e-9) | (o["low"] > o["close"] + 1e-9) | (o["open"] <= 0)]
    print("ohlc rows with high<low / close outside range / open<=0:", len(bad))
    print("zero-volume rows:", int((o["volume"] == 0).sum()), "nan volume:", int(o["volume"].isna().sum()))
    b = pd.read_parquet(EXP / "wopt_bench.parquet")
    b = b[b["market"] == mk].sort_values("date")
    print("bench", b["date"].min(), b["date"].max(), len(b), list(b.columns))
