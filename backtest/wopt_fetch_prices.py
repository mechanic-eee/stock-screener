#!/usr/bin/env python3
"""wopt_fetch_prices.py — 순수 OOS 패널용 '시세 연장분' 수집 (네트워크 사용, 쓰기는 exports/wopt_* 만).

왜 필요한가
  exports/prices_*.parquet 과 data/screener.db 의 전 종목 시세는 KR 2026-05-22 / US 2026-06-26 에서
  끝난다(DB에 2026-12 까지 있는 것은 보유·워치리스트 수십 종목뿐). 2026 하반기(KOSPI 급락 구간)를
  표본외 검증에 넣으려면 그 뒤의 시세가 있어야 한다.

무엇을 받는가 (유니버스 고정 = 기존 parquet 에 이미 있는 티커만. 신규상장은 MIN_HISTORY 때문에 어차피 불가)
  KR  FinanceDataReader(네이버 수정주가), 2026-05-11~ , 종목당 1요청, 요청 간 0.12s
  US  yfinance 배치(100종목), 2026-05-11~ , 배치 간 2s, 응답률 급락 시 중단(서킷브레이커)
      — 보통주 5,122종목만(기존 parquet 에서 2026-06-26 까지 있는 티커 = 6월 검증 패널의 99.9%)
  벤치마크  KS11(FDR) / ^GSPC(yfinance, auto_adjust=True) 2015-01-01~
      — composite_decile_backtest.prime_benchmark 와 같은 소스

연장분은 기존 수정주가 시계열에 '겹치는 마지막 날짜의 비율'로 체인링크한다(wopt_oos_panel.py).
수정계수가 그 사이 바뀌었어도(배당·액면분할) 수익률은 보존된다.

DB·기존 parquet·운영 캐시는 건드리지 않는다. 알림 없음. 재실행하면 이미 받은 티커는 건너뛴다.

  python backtest/wopt_fetch_prices.py --market KR
  python backtest/wopt_fetch_prices.py --market US
  python backtest/wopt_fetch_prices.py --market BENCH
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from datetime import date
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
EXP = ROOT / "exports"
START = "2026-05-11"          # 기존 시계열 끝(KR 05-22 / US 06-26)과 겹치도록
BENCH_START = "2015-01-01"

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass


def _existing(path: Path) -> pd.DataFrame:
    if path.exists():
        return pd.read_parquet(path)
    return pd.DataFrame()


def fetch_kr(limit: int | None = None) -> int:
    import FinanceDataReader as fdr

    base = pd.read_parquet(EXP / "prices_kr.parquet", columns=["ticker"])
    tickers = sorted(base["ticker"].unique())
    if limit:
        tickers = tickers[:limit]
    out_path = EXP / "wopt_px_ext_kr.parquet"
    meta_path = EXP / "wopt_px_ext_kr_meta.json"
    have = _existing(out_path)
    meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else {"empty": [], "error": []}
    done = set(have["ticker"].unique()) if len(have) else set()
    done |= set(meta.get("empty", []))
    todo = [t for t in tickers if t not in done]
    print(f"[KR] {len(tickers)} tickers, already {len(done)}, to fetch {len(todo)}", flush=True)
    frames = [have] if len(have) else []
    t0 = time.time()
    for i, code in enumerate(todo, 1):
        df = None
        for attempt in range(3):
            try:
                df = fdr.DataReader(code, START)
                break
            except Exception as e:  # noqa: BLE001
                if attempt == 2:
                    meta.setdefault("error", []).append(code)
                    print(f"  {code}: error {type(e).__name__}", flush=True)
                else:
                    time.sleep(1.5 * (attempt + 1))
        if df is None or df.empty or "Close" not in df.columns:
            if df is not None:
                meta.setdefault("empty", []).append(code)
        else:
            df = df[["Open", "High", "Low", "Close", "Volume"]].copy()
            df.columns = ["open", "high", "low", "close", "volume"]
            df.insert(0, "date", pd.to_datetime(df.index))
            df.insert(0, "ticker", code)
            frames.append(df.reset_index(drop=True))
        if i % 100 == 0 or i == len(todo):
            allp = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
            if len(allp):
                allp.to_parquet(out_path, index=False)
            meta_path.write_text(json.dumps(meta), encoding="utf-8")
            print(f"  {i}/{len(todo)}  rows={len(allp):,}  empty={len(meta.get('empty', []))} "
                  f"err={len(meta.get('error', []))}  {time.time() - t0:.0f}s", flush=True)
        time.sleep(0.12)

    # 2026-05 이후 상폐 목록(있으면) — 연장분이 끊긴 종목의 사유 확인용. 실패해도 무시.
    try:
        de = fdr.StockListing("KRX-DELISTING")
        de["DelistingDate"] = pd.to_datetime(de["DelistingDate"], errors="coerce")
        rec = de[de["DelistingDate"] >= "2026-05-01"].copy()
        keep = [c for c in ("Symbol", "Name", "Market", "SecuGroup", "DelistingDate", "Reason") if c in rec.columns]
        rec = rec[keep].astype({c: str for c in keep if c != "DelistingDate"})
        rec.to_parquet(EXP / "wopt_kr_delisting_recent.parquet", index=False)
        print(f"[KR] KRX-DELISTING since 2026-05-01: {len(rec)} rows", flush=True)
    except Exception as e:  # noqa: BLE001
        print(f"[KR] KRX-DELISTING fetch failed ({type(e).__name__}) — 끊긴 종목은 '마지막 체결가 보유'로 처리", flush=True)
    return 0


def fetch_us(limit: int | None = None, batch: int = 100) -> int:
    import yfinance as yf

    logging.getLogger("yfinance").setLevel(logging.CRITICAL)
    base = pd.read_parquet(EXP / "prices_us.parquet", columns=["ticker", "date"])
    last = base.groupby("ticker")["date"].max()
    tickers = sorted(last[last == last.max()].index)   # 보통주 5,122 (2026-06-26 까지 있는 티커)
    if limit:
        tickers = tickers[:limit]
    out_path = EXP / "wopt_px_ext_us.parquet"
    meta_path = EXP / "wopt_px_ext_us_meta.json"
    have = _existing(out_path)
    meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else {"empty": []}
    done = (set(have["ticker"].unique()) if len(have) else set()) | set(meta.get("empty", []))
    todo = [t for t in tickers if t not in done]
    print(f"[US] {len(tickers)} tickers, already {len(done)}, to fetch {len(todo)}", flush=True)
    frames = [have] if len(have) else []
    today = pd.Timestamp(date.today())
    t0 = time.time()
    strikes = 0
    for bi in range(0, len(todo), batch):
        chunk = todo[bi: bi + batch]
        got: dict[str, pd.DataFrame] = {}
        for attempt in range(2):
            try:
                raw = yf.download(chunk, start=START, auto_adjust=False, group_by="ticker",
                                  threads=True, progress=False)
            except Exception as e:  # noqa: BLE001
                print(f"  batch {bi}: download error {type(e).__name__}", flush=True)
                raw = None
            got = {}
            if raw is not None and len(raw):
                for t in chunk:
                    try:
                        sub = raw[t] if isinstance(raw.columns, pd.MultiIndex) else raw
                    except KeyError:
                        continue
                    sub = sub.dropna(subset=["Close"])
                    if sub.empty:
                        continue
                    d = pd.DataFrame({
                        "ticker": t,
                        "date": pd.to_datetime(sub.index).tz_localize(None),
                        "open": sub["Open"].astype(float).values,
                        "high": sub["High"].astype(float).values,
                        "low": sub["Low"].astype(float).values,
                        "close": sub["Close"].astype(float).values,
                        "adj_close": sub["Adj Close"].astype(float).values,
                        "volume": sub["Volume"].astype(float).values,
                    })
                    d = d[d["date"] < today]      # 장중 부분봉 방지: 오늘 날짜 행은 버린다
                    if len(d):
                        got[t] = d
            rate = len(got) / max(1, len(chunk))
            if rate >= 0.30 or attempt == 1:
                break
            print(f"  batch {bi}: 응답률 {rate:.0%} — 90s 대기 후 1회 재시도", flush=True)
            time.sleep(90)
        rate = len(got) / max(1, len(chunk))
        if rate < 0.30:
            strikes += 1
            print(f"  batch {bi}: 응답률 {rate:.0%} (strike {strikes})", flush=True)
            if strikes >= 2:
                print("[US] 서킷브레이커: 연속 저응답 — 중단(받은 데까지 저장). 나중에 재실행하면 이어받는다.", flush=True)
                break
        else:
            strikes = 0
            frames.extend(got.values())
            meta.setdefault("empty", []).extend([t for t in chunk if t not in got])
        allp = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
        if len(allp):
            allp.to_parquet(out_path, index=False)
        meta_path.write_text(json.dumps(meta), encoding="utf-8")
        print(f"  {min(bi + batch, len(todo))}/{len(todo)}  got={len(got)}/{len(chunk)}  rows={len(allp):,}  "
              f"empty={len(meta.get('empty', []))}  {time.time() - t0:.0f}s", flush=True)
        time.sleep(2.0)
    return 0


def fetch_bench() -> int:
    rows = []
    try:
        import FinanceDataReader as fdr
        k = fdr.DataReader("KS11", BENCH_START)["Close"].dropna()
        rows.append(pd.DataFrame({"market": "KR", "date": pd.to_datetime(k.index), "close": k.astype(float).values}))
        print(f"[BENCH] KS11 {len(k)} rows -> {k.index.max().date()}", flush=True)
    except Exception as e:  # noqa: BLE001
        print(f"[BENCH] KS11 failed: {type(e).__name__}", flush=True)
    try:
        import yfinance as yf
        df = yf.download("^GSPC", start=BENCH_START, progress=False, auto_adjust=True)
        s = df["Close"]
        if isinstance(s, pd.DataFrame):
            s = s.iloc[:, 0]
        s = s.dropna()
        s = s[pd.to_datetime(s.index) < pd.Timestamp(date.today())]
        rows.append(pd.DataFrame({"market": "US", "date": pd.to_datetime(s.index).tz_localize(None),
                                  "close": s.astype(float).values}))
        print(f"[BENCH] ^GSPC {len(s)} rows -> {s.index.max().date()}", flush=True)
    except Exception as e:  # noqa: BLE001
        print(f"[BENCH] ^GSPC failed: {type(e).__name__}", flush=True)
    if rows:
        pd.concat(rows, ignore_index=True).to_parquet(EXP / "wopt_bench.parquet", index=False)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--market", choices=["KR", "US", "BENCH"], required=True)
    ap.add_argument("--limit", type=int, default=None)
    args = ap.parse_args()
    if args.market == "KR":
        return fetch_kr(args.limit)
    if args.market == "US":
        return fetch_us(args.limit)
    return fetch_bench()


if __name__ == "__main__":
    raise SystemExit(main())
