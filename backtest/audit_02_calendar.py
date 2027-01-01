#!/usr/bin/env python3
"""audit_02_calendar.py — 시장 달력(벤치마크 거래일)과 종목 봉 날짜가 맞는가. 지수에 빠진 날·종목에만 있는 날을 센다. 읽기만 한다."""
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

for mk, start in (("KR", "2022-06-30"), ("US", "2017-06-30")):
    b = pd.read_parquet(EXP / "wopt_bench.parquet")
    b = b[b["market"] == mk].sort_values("date")
    cal = pd.DatetimeIndex(pd.to_datetime(b["date"]))
    print(f"===== {mk} bench rows {len(b)} dup dates {int(cal.duplicated().sum())} nonpositive {int((b['close'] <= 0).sum())} nan {int(b['close'].isna().sum())}")
    o = pd.read_parquet(TM / f"ohlc_{mk}.parquet", columns=["ticker", "date", "kind", "close"])
    o["date"] = pd.to_datetime(o["date"])
    o = o[o["kind"] != "halt"]
    cnt = o.groupby("date")["ticker"].size()
    cnt = cnt[cnt.index >= start]
    only_stock = cnt[~cnt.index.isin(cal)]
    print(f"  stock dates since {start}: {len(cnt)} · not in bench calendar: {len(only_stock)}")
    if len(only_stock):
        print(only_stock.to_string())
    calp = cal[cal >= start]
    missing = [d for d in calp if d not in cnt.index]
    print(f"  bench dates with no stock bar: {len(missing)} {missing[:10]}")
    thin = cnt[(cnt < 0.5 * cnt.median()) & cnt.index.isin(cal)]
    print(f"  calendar days with < half the median number of stock bars: {len(thin)}")
    if len(thin):
        print(thin.to_string())
    # 지수의 하루 수익률 이상치와 날짜 간격
    r = b["close"].pct_change()
    gaps = pd.Series(cal[1:] - cal[:-1], index=cal[1:])
    gp = gaps[(gaps > pd.Timedelta(days=5)) & (gaps.index >= start)]
    print(f"  bench gaps > 5 days since {start}: {len(gp)}")
    if len(gp):
        print(gp.to_string())
    rr = pd.Series(r.values, index=cal)
    print("  bench |ret| > 7%:", rr[(rr.abs() > 0.07) & (rr.index >= start)].round(4).to_dict())
    # 월말 신호일: T 이하의 마지막 달력일
    for T in pd.date_range(start, "2026-11-30", freq="ME")[:3]:
        cp = cal.searchsorted(T, side="right") - 1
        print("  month-end", T.date(), "-> signal day", cal[cp].date())
