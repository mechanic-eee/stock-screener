#!/usr/bin/env python3
"""audit_04_bench_look.py — 지수 시계열(wopt_bench.parquet)을 눈으로 본다: 큰 하루 변동, 월말 값, 200일선 대비. 읽기만 한다."""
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
pd.set_option("display.max_rows", 500)

b = pd.read_parquet(EXP / "wopt_bench.parquet")
for mk, start in (("KR", "2022-06-01"), ("US", "2017-06-01")):
    s = b[b["market"] == mk].sort_values("date")
    s = pd.Series(s["close"].to_numpy(dtype=float), index=pd.to_datetime(s["date"]))
    ma = s.rolling(200).mean()
    r = s.pct_change()
    print(f"===== {mk}")
    big = r[(r.abs() > 0.05) & (r.index >= start)]
    for d in big.index:
        i = s.index.get_loc(d)
        w = s.iloc[max(0, i - 2): i + 3]
        print(f"  {d.date()} {r[d]:+.2%}  window: " + "  ".join(f"{x.date()}={v:.2f}" for x, v in w.items()))
    me = s[s.index >= start].groupby([lambda x: x.year, lambda x: x.month]).tail(1)
    out = pd.DataFrame({"close": me, "ma200": ma.reindex(me.index), "dist%": (me / ma.reindex(me.index) - 1) * 100})
    print(out.round(2).to_string())
    peak = s[s.index >= start].cummax()
    dd = 1 - s[s.index >= start] / peak
    print("  max drawdown", round(float(dd.max()), 4), "at", dd.idxmax().date(), "peak", peak[dd.idxmax()], "on",
          s[s.index >= start][: dd.idxmax()].idxmax().date(), "trough", s[dd.idxmax()])
