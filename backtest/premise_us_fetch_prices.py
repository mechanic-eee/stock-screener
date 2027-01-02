#!/usr/bin/env python3
"""premise_us_fetch_prices.py — 전제 검증(미국)의 옛 시세: 시세 파일의 시작(2016-06-01)에 걸려 이력이 잘린 보통주의 **그 앞 일봉**.

왜 필요한가: 매매법의 전제는 "5년 고가 대비 50% 이상 하락"인데 저장소의 미국 시세는 2016-06-01에 시작한다. 그래서 2017 ~ 2021년 신호일의
"5년 고가"는 실제로는 1 ~ 5년 고가였다(앞선 검증들이 적은 한계). 덜 빠진 종목을 가려내려면 실제 5년 창이 있어야 하므로
2012-05-01 ~ 2016-06-30 의 일봉을 공개 시세(Yahoo, yfinance — 키·로그인·개인정보 없음)에서 받는다. 종가만 쓴다(5년 고가 계산).

  python backtest/premise_us_fetch_prices.py --data <큰 자료 폴더> [--batch 40] [--pause 2.0] [--limit-batches N]

  · 대상: 보통주 가운데 유동성 하한을 한 번이라도 넘고(premise_us_fetch_plan.py 의 eligibility.parquet), 첫 봉이 파일의 시작에 걸린 종목.
  · 한 번에 --batch 종목씩, 묶음 사이에 --pause 초를 쉰다. 이어받기: <data>/us_ohlc/deep/ 의 묶음 파일과 _fetch_log.json 을 보고 남은 것만 받는다.
  · 묶음 전체가 빈 답이면 거절로 보고 90초 쉬었다가 한 번만 다시 묻는다. 또 비면 **멈춘다**(종료 코드 2). 같은 명령으로 나중에 이어받는다.
  · 운영 DB·운영 폴더를 건드리지 않는다.

출력: <data>/us_ohlc/deep/batch_<번호>.parquet (ticker, date, open, high, low, close, adj_close, volume) · _fetch_log.json(개수)
"""
from __future__ import annotations

import argparse
import json
import logging
import time
from pathlib import Path

import pandas as pd

import premise_us_lib as PL

START, END = "2012-05-01", "2016-07-01"
COLS = ["ticker", "date", "open", "high", "low", "close", "adj_close", "volume"]


def fetch_batch(tickers: list[str]) -> pd.DataFrame:
    import yfinance as yf

    raw = yf.download(tickers=tickers, start=START, end=END, interval="1d", auto_adjust=False, actions=False, group_by="ticker",
                      threads=True, progress=False, timeout=30)
    frames = []
    if raw is None or raw.empty:
        return pd.DataFrame(columns=COLS)
    multi = isinstance(raw.columns, pd.MultiIndex)
    for t in tickers:
        try:
            g = raw[t] if multi else raw
        except KeyError:
            continue
        if "Close" not in g.columns:
            continue
        g = g.dropna(subset=["Close"])
        if g.empty:
            continue
        adj = g["Adj Close"] if "Adj Close" in g.columns else g["Close"]
        frames.append(pd.DataFrame({"ticker": t, "date": pd.to_datetime(g.index).tz_localize(None) if getattr(g.index, "tz", None) else pd.to_datetime(g.index),
                                    "open": g["Open"].astype(float).values, "high": g["High"].astype(float).values,
                                    "low": g["Low"].astype(float).values, "close": g["Close"].astype(float).values,
                                    "adj_close": adj.astype(float).values, "volume": g["Volume"].astype(float).values}))
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=COLS)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=None)
    ap.add_argument("--batch", type=int, default=40)
    ap.add_argument("--pause", type=float, default=2.0)
    ap.add_argument("--limit-batches", type=int, default=0)
    args = ap.parse_args()
    logging.getLogger("yfinance").setLevel(logging.CRITICAL)
    data = PL.data_dir(args.data)
    out = data / "us_ohlc" / "deep"
    out.mkdir(parents=True, exist_ok=True)
    uni = PL.load_universe(data)
    el = pd.read_parquet(data / "us_universe" / "eligibility.parquet", columns=["ticker"])
    want = sorted(set(uni.loc[(uni["security_type"] == "common") & uni["truncated"], "ticker"]) & set(el["ticker"]))
    logp = out / "_fetch_log.json"
    log = json.loads(logp.read_text(encoding="utf-8")) if logp.exists() else {"batches": 0, "ok": 0, "empty": [], "runs": []}
    done = set(log["empty"])
    for fp in sorted(out.glob("batch_*.parquet")):
        done |= set(pd.read_parquet(fp, columns=["ticker"])["ticker"].unique())
    todo = [t for t in want if t not in done]
    print(f"대상 {len(want)} · 이미 받은 것 {len(want) - len(todo)} · 남은 것 {len(todo)}", flush=True)
    nb0 = len(list(out.glob("batch_*.parquet")))
    run = {"started": pd.Timestamp.now().isoformat(timespec="seconds"), "batches": 0, "ok": 0, "empty": 0, "refused": 0}
    t0, rc = time.time(), 0
    for bi in range(0, len(todo), args.batch):
        if args.limit_batches and run["batches"] >= args.limit_batches:
            break
        tk = todo[bi:bi + args.batch]
        df = pd.DataFrame(columns=COLS)
        for attempt in range(2):
            try:
                df = fetch_batch(tk)
            except Exception as e:  # noqa: BLE001 — 유형만 적는다
                print(f"  묶음 {bi // args.batch}: {type(e).__name__}", flush=True)
                df = pd.DataFrame(columns=COLS)
            if len(df):
                break
            if attempt == 0:
                run["refused"] += 1
                print("  묶음 전체가 빈 답 — 90초 쉬고 한 번 다시 묻는다", flush=True)
                time.sleep(90.0)
        run["batches"] += 1
        if not len(df):
            print("  다시 물어도 빈 답 — 멈춘다(받은 것은 저장돼 있다)", flush=True)
            rc = 2
            break
        got = set(df["ticker"].unique())
        miss = [t for t in tk if t not in got]
        df.to_parquet(out / f"batch_{nb0 + run['batches'] - 1:04d}.parquet", index=False)
        log["empty"] = sorted(set(log["empty"]) | set(miss))
        run["ok"] += len(got)
        run["empty"] += len(miss)
        logp.write_text(json.dumps({**log, "last_run": run}, ensure_ascii=False), encoding="utf-8")
        if run["batches"] % 5 == 0:
            print(f"  묶음 {run['batches']} · 받은 종목 {run['ok']} · 빈 답 {run['empty']} · {time.time() - t0:.0f}s", flush=True)
        time.sleep(args.pause)
    run["seconds"] = round(time.time() - t0, 1)
    log["batches"] += run["batches"]
    log["ok"] += run["ok"]
    log["runs"].append(run)
    logp.write_text(json.dumps(log, ensure_ascii=False), encoding="utf-8")
    print(f"이번 실행: {run} · 누적 묶음 {log['batches']} · 빈 답 종목 {len(log['empty'])}", flush=True)
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
