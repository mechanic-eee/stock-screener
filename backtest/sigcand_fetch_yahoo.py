#!/usr/bin/env python3
"""sigcand — PIT 시가총액용 보조 데이터: Yahoo 차트 API에서 월말 종가(분할만 수정)·분할 이력 수집.

왜 필요한가: 패널 가격(adj_close)은 분할+배당 수정가라 과거 시점의 실제 주가가 아니다.
PIT 시가총액 = T 시점 **무수정 종가** × T 이전에 공시된 주식수 이므로
  raw_close(T) = (Yahoo 분할수정 종가 at T) × Π(T 이후 분할비율)
로 복원한다(역분할이 잦은 폭락주에서 이 보정이 없으면 시총이 10~100배 틀린다).

요청은 종목당 1회(월봉 + events=split), 개인정보·키 없음(일반 브라우저 UA).
출력: exports/sigcand_yahoo_{US,KR}.json  {ticker: {"sym":…, "m": [[YYYY-MM, close], …], "splits": [[YYYY-MM-DD, num, den], …]}}
재실행 시 이미 받은 종목은 건너뛴다.

Usage: python backtest/sigcand_fetch_yahoo.py --market US [--limit N] [--tickers AAPL,GE]
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import requests

ROOT = Path(__file__).resolve().parent.parent
EXPORTS = ROOT / "exports"
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/124.0 Safari/537.36"}
P1 = int(datetime(2015, 12, 1, tzinfo=timezone.utc).timestamp())

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass


def fetch_one(sym: str, session: requests.Session) -> dict | None:
    """월봉 + 분할 이벤트. 실패/없음 -> None."""
    p2 = int(time.time())
    url = (f"https://query2.finance.yahoo.com/v8/finance/chart/{sym}"
           f"?period1={P1}&period2={p2}&interval=1mo&events=split")
    for attempt in range(4):
        try:
            r = session.get(url, headers=UA, timeout=30)
        except Exception:
            time.sleep(1.5 * (attempt + 1))
            continue
        if r.status_code == 404:
            return None
        if r.status_code != 200:
            time.sleep(2.0 * (attempt + 1))
            continue
        try:
            res = r.json()["chart"]["result"]
        except Exception:
            return None
        if not res:
            return None
        res = res[0]
        ts = res.get("timestamp") or []
        try:
            closes = res["indicators"]["quote"][0]["close"]
        except Exception:
            closes = []
        gmt = int(res.get("meta", {}).get("gmtoffset", 0) or 0)
        m = []
        for t, c in zip(ts, closes):
            if c is None:
                continue
            # 월봉 타임스탬프 = 거래소 현지 1일 00:00. meta.gmtoffset은 '현재' 오프셋이라 서머타임 달에는
            # 1시간 어긋나 전월로 밀린다(AAPL 2020-07 봉이 2020-06으로 라벨되던 버그) → +6h 여유.
            d = datetime.fromtimestamp(t + gmt + 6 * 3600, tz=timezone.utc)
            m.append([d.strftime("%Y-%m"), float(c)])
        splits = []
        for ev in (res.get("events", {}) or {}).get("splits", {}).values():
            d = datetime.fromtimestamp(int(ev["date"]) + gmt, tz=timezone.utc).strftime("%Y-%m-%d")
            num, den = float(ev.get("numerator") or 0), float(ev.get("denominator") or 0)
            if num > 0 and den > 0:
                splits.append([d, num, den])
        splits.sort()
        return {"sym": sym, "m": m, "splits": splits}
    return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--market", choices=["US", "KR"], required=True)
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--tickers", default=None)
    ap.add_argument("--workers", type=int, default=4)
    args = ap.parse_args()

    out = EXPORTS / f"sigcand_yahoo_{args.market}.json"
    have: dict = json.loads(out.read_text(encoding="utf-8")) if out.exists() else {}
    if args.tickers:
        tickers = args.tickers.split(",")
    else:
        panel = pd.read_parquet(EXPORTS / f"validation_panel_{args.market}_v1.parquet", columns=["ticker"])
        tickers = sorted(panel["ticker"].unique())
    todo = [t for t in tickers if t not in have]
    if args.limit:
        todo = todo[: args.limit]
    print(f"[{args.market}] {len(tickers)} tickers, cached {len(have)}, fetching {len(todo)}", flush=True)
    session = requests.Session()

    def job(tk: str):
        syms = [tk] if args.market == "US" else [f"{tk}.KS", f"{tk}.KQ"]
        for s in syms:
            res = fetch_one(s, session)
            if res and res["m"]:
                return tk, res
        return tk, {"sym": None, "m": [], "splits": []}

    done = 0
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        for tk, res in ex.map(job, todo):
            have[tk] = res
            done += 1
            if done % 200 == 0:
                out.write_text(json.dumps(have), encoding="utf-8")
                print(f"  {done}/{len(todo)}  ({time.time() - t0:.0f}s)", flush=True)
    out.write_text(json.dumps(have), encoding="utf-8")
    ok = sum(1 for v in have.values() if v["m"])
    ns = sum(1 for v in have.values() if v["splits"])
    print(f"done: {len(have)} tickers, 데이터 있음 {ok}, 분할 이력 있음 {ns} -> {out}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
