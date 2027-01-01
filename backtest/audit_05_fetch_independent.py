#!/usr/bin/env python3
"""audit_05_fetch_independent.py — 독립 대조용 공개 시세를 소량 받는다(키·개인정보 없음).

  KR: 공개 일봉 페이지(fchart.stock.naver.com/sise.nhn, count ≤ 3000) — 지수(KOSPI)와 B0 거래 종목
  US: yfinance — ^GSPC, ^SP500TR, B0 거래 종목(수정 전 OHLC + 수정종가 + 분할·배당)
받은 것은 exports/exit_ohlc_cache/audit_raw/ 에 둔다(git 제외). 이미 받은 것은 다시 받지 않는다.

  python backtest/audit_05_fetch_independent.py --what index
  python backtest/audit_05_fetch_independent.py --what kr --tickers 011200 950130 ...
  python backtest/audit_05_fetch_independent.py --what us --tickers AAA BBB ...
  python backtest/audit_05_fetch_independent.py --what b0      # tmsim_trades_{KR,US}.csv 의 종목 전부
"""
from __future__ import annotations

import argparse
import re
import sys
import time
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
EXP = ROOT / "exports"
RAW = EXP / "exit_ohlc_cache" / "audit_raw"
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

URL = "https://fchart.stock.naver.com/sise.nhn"
ITEM = re.compile(r'<item data="([^"]*)"')
UA = {"User-Agent": "Mozilla/5.0 (compatible; price-check/1.0)"}


def kr_page(symbol: str, count: int = 3000) -> pd.DataFrame | None:
    import requests

    r = requests.get(URL, params={"symbol": symbol, "timeframe": "day", "count": min(count, 3000), "requestType": 0},
                     headers=UA, timeout=20)
    if r.status_code != 200:
        print(f"  {symbol}: HTTP {r.status_code}", flush=True)
        return None
    rows = [m.split("|") for m in ITEM.findall(r.text)]
    rows = [x for x in rows if len(x) == 6]
    if not rows:
        return None
    df = pd.DataFrame(rows, columns=["date", "open", "high", "low", "close", "volume"])
    df["date"] = pd.to_datetime(df["date"], format="%Y%m%d")
    for c in ("open", "high", "low", "close", "volume"):
        df[c] = pd.to_numeric(df[c], errors="coerce")
    return df.sort_values("date").reset_index(drop=True)


def us_yahoo(ticker: str, start: str = "2016-01-01") -> pd.DataFrame | None:
    import yfinance as yf

    h = yf.Ticker(ticker).history(start=start, auto_adjust=False, raise_errors=False)
    if h is None or h.empty:
        return None
    h = h.reset_index()
    h["Date"] = pd.to_datetime(h["Date"]).dt.tz_localize(None).dt.normalize()
    out = pd.DataFrame({"date": h["Date"], "open": h["Open"], "high": h["High"], "low": h["Low"], "close": h["Close"],
                        "adj_close": h["Adj Close"] if "Adj Close" in h else h["Close"], "volume": h["Volume"],
                        "dividends": h["Dividends"] if "Dividends" in h else 0.0,
                        "splits": h["Stock Splits"] if "Stock Splits" in h else 0.0})
    return out


def get(kind: str, name: str, fn, *a) -> bool:
    RAW.mkdir(parents=True, exist_ok=True)
    fp = RAW / f"{kind}_{name.replace('^', 'IDX_')}.parquet"
    if fp.exists():
        return True
    df = None
    for attempt in range(2):
        try:
            df = fn(*a)
            break
        except Exception as e:  # noqa: BLE001
            print(f"  {name}: {type(e).__name__} {str(e)[:100]} (시도 {attempt + 1})", flush=True)
            time.sleep(3.0)
    if df is None or df.empty:
        print(f"  {name}: 자료 없음", flush=True)
        pd.DataFrame().to_parquet(fp)
        return False
    df.to_parquet(fp, index=False)
    print(f"  {name}: {len(df)}행 {df['date'].min().date()} ~ {df['date'].max().date()}", flush=True)
    return True


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--what", choices=["index", "kr", "us", "b0"], required=True)
    ap.add_argument("--tickers", nargs="*", default=[])
    ap.add_argument("--limit", type=int, default=400)
    args = ap.parse_args()
    if args.what == "index":
        get("kr", "KOSPI", kr_page, "KOSPI", 3000)
        get("us", "^GSPC", us_yahoo, "^GSPC", "2015-01-01")
        time.sleep(1.0)
        get("us", "^SP500TR", us_yahoo, "^SP500TR", "2015-01-01")
        time.sleep(1.0)
        get("us", "^KS11", us_yahoo, "^KS11", "2015-01-01")
        return 0
    kr, us = [], []
    if args.what == "b0":
        kr = sorted(pd.read_csv(EXP / "tmsim_trades_KR.csv", dtype={"ticker": str})["ticker"].unique())
        us = sorted(pd.read_csv(EXP / "tmsim_trades_US.csv", dtype={"ticker": str})["ticker"].unique())
    elif args.what == "kr":
        kr = args.tickers
    else:
        us = args.tickers
    kr, us = kr[: args.limit], us[: args.limit]
    print(f"KR {len(kr)}종목 · US {len(us)}종목", flush=True)
    for t in kr:
        if not (RAW / f"kr_{t}.parquet").exists():
            get("kr", t, kr_page, t, 3000)
            time.sleep(0.4)
    for t in us:
        if not (RAW / f"us_{t}.parquet").exists():
            get("us", t, us_yahoo, t)
            time.sleep(0.6)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
