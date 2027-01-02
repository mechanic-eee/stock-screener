#!/usr/bin/env python3
"""premise_fetch_prices.py — 전제 검증(한국 1부)의 시세: 모집단 전 종목의 수정 일봉(시가·고가·저가·종가·거래량).

원천은 운영과 같은 공개 일봉 페이지 하나다(screener.data.prices._kr_daily — 키·로그인·개인정보 없음).
  · 종목당 요청 1번, 한 번에 최대 3,000봉(약 12년). 요청 사이 0.25초 쉰다.
  · 이어받기: <data>/kr_ohlc/<종목코드>.parquet 가 있으면 건너뛴다(봉이 없다는 답도 빈 파일로 남겨 다시 묻지 않는다).
  · 거절(HTTP 4xx)이 오면 **그 자리에서 멈춘다**(종료 코드 2). 다른 길로 다시 시도하지 않는다. 나중에 같은 명령으로 이어받는다.
  · 요청 수와 결과는 <data>/kr_ohlc/_fetch_log.json 에 누적해서 적는다.

  python backtest/premise_fetch_prices.py --data <큰 자료 폴더> [--limit N] [--types common]

premise_universe.py 를 먼저 돌려야 한다. 이 스크립트는 운영 DB·운영 폴더를 건드리지 않는다.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

PAUSE = 0.25
FIRST = pd.Timestamp("2000-01-01")      # 페이지가 주는 최대(3,000봉)를 받는다
COLS = ["date", "open", "high", "low", "close", "volume"]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True)
    ap.add_argument("--types", nargs="+", default=["common"])
    ap.add_argument("--limit", type=int, default=0, help="이번 실행에서 보낼 요청 수 상한(0 = 없음)")
    args = ap.parse_args()
    from screener.data import prices as P

    data = Path(args.data)
    uni = pd.read_parquet(data / "universe" / "universe.parquet")
    uni = uni[uni["share_type"].isin(args.types)]
    out = data / "kr_ohlc"
    out.mkdir(parents=True, exist_ok=True)
    logp = out / "_fetch_log.json"
    log = json.loads(logp.read_text(encoding="utf-8")) if logp.exists() else {"requests": 0, "ok": 0, "empty": 0, "error": 0,
                                                                            "refused": 0, "runs": []}
    todo = [t for t in uni["ticker"] if not (out / f"{t}.parquet").exists()]
    print(f"모집단 {len(uni)} · 이미 받은 것 {len(uni) - len(todo)} · 남은 것 {len(todo)}", flush=True)
    run = {"started": pd.Timestamp.now().isoformat(timespec="seconds"), "requests": 0, "ok": 0, "empty": 0, "error": 0, "refused": 0}
    t0 = time.time()
    rc = 0
    for i, code in enumerate(todo, 1):
        if args.limit and run["requests"] >= args.limit:
            break
        raw, err = None, None
        for attempt in range(2):
            run["requests"] += 1
            try:
                raw = P._kr_daily(code, FIRST)
                err = None
                break
            except P.Refused:
                err = "refused"
                break
            except Exception as e:  # noqa: BLE001 — 유형만 적는다
                err = type(e).__name__
                time.sleep(3.0)
        if err == "refused":
            run["refused"] += 1
            print(f"  {code}: 페이지가 요청을 거절했다 — 멈춘다(받은 것은 저장돼 있다)", flush=True)
            rc = 2
            break
        if err is not None:
            run["error"] += 1
            print(f"  {code}: {err} — 건너뛴다(다음 실행에서 다시 묻는다)", flush=True)
            time.sleep(PAUSE)
            continue
        if raw is None or raw.empty:
            pd.DataFrame(columns=COLS).to_parquet(out / f"{code}.parquet", index=False)
            run["empty"] += 1
        else:
            df = pd.DataFrame({"date": pd.to_datetime(raw.index), "open": raw["Open"].astype(float).values,
                               "high": raw["High"].astype(float).values, "low": raw["Low"].astype(float).values,
                               "close": raw["Close"].astype(float).values, "volume": raw["Volume"].astype(float).values})
            df.to_parquet(out / f"{code}.parquet", index=False)
            run["ok"] += 1
        if i % 200 == 0:
            print(f"  {i}/{len(todo)} · 요청 {run['requests']} · 받음 {run['ok']} · 빈 답 {run['empty']} · 오류 {run['error']} · {time.time() - t0:.0f}s",
                  flush=True)
        time.sleep(PAUSE)
    run["seconds"] = round(time.time() - t0, 1)
    for k in ("requests", "ok", "empty", "error", "refused"):
        log[k] += run[k]
    log["runs"].append(run)
    logp.write_text(json.dumps(log, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"이번 실행: {run} · 누적 요청 {log['requests']}", flush=True)
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
