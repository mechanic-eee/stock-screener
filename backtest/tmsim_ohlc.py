#!/usr/bin/env python3
"""tmsim_ohlc.py — 계좌 시뮬레이션용 수정 OHLC 캐시. 월말 패널(tmsim_panel.py)에서 펀더 4신호가 있는 모든 종목.

12-29 출구 규칙 백테스트(exit_fetch_ohlc.py)와 같은 조립이다(exit_data.assemble): 패널이 쓴 수정종가를 기준으로 삼고
시가·고가·저가는 OHLC 원천의 봉 안 비율만 가져온다. 12-29 캐시는 분기말 순위 80위 안 종목만 담고 있어서,
무작위 기준선(게이트를 통과한 후보 전체에서 뽑기)과 월말 진입에 필요한 종목을 더한 것이다.

읽는 곳(읽기 전용): 운영 DB(`mode=ro&immutable=1`), 12-22 시세 연장분, 12-29에 받아 둔 상폐 종목 원본(fdr_raw).
받는 것(네트워크, 키·개인정보 없음): DB에 없는 KR 상폐 종목의 일봉 — 운영과 같은 공개 일봉 페이지
  (screener.data.prices._kr_daily), 종목당 1요청. --no-fetch 면 받지 않는다(그 종목은 종가만 있는 봉이 된다).
쓰는 곳: exports/exit_ohlc_cache/tmsim/ohlc_{KR,US}.parquet, meta_{KR,US}.json, exports/exit_ohlc_cache/fdr_raw/ (git 제외).

  python backtest/tmsim_ohlc.py --market KR --db <운영 screener.db>
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

import exit_data as D  # noqa: E402
from exit_fetch_ohlc import _db_rows  # noqa: E402

OUT = D.CACHE / "tmsim"
FUND4 = D.FUND4


def _kr_raw(code: str, store: Path, fetch: bool) -> pd.DataFrame | None:
    fp = store / f"{code}.parquet"
    if fp.exists():
        df = pd.read_parquet(fp)
        return df if len(df) else None
    if not fetch:
        return None
    from screener.data import prices as P

    raw = None
    for attempt in range(2):
        try:
            raw = P._kr_daily(code, pd.Timestamp("2015-01-01"))
            break
        except Exception as e:  # noqa: BLE001
            print(f"  {code}: {type(e).__name__} (시도 {attempt + 1})", flush=True)
            time.sleep(3.0 * (attempt + 1))
    time.sleep(0.3)
    empty = pd.DataFrame(columns=["date", "open", "high", "low", "close", "volume"])
    if raw is None or raw.empty:
        empty.to_parquet(fp, index=False)
        return None
    out = pd.DataFrame({"date": pd.to_datetime(raw.index), "open": raw["Open"].astype(float).values,
                        "high": raw["High"].astype(float).values, "low": raw["Low"].astype(float).values,
                        "close": raw["Close"].astype(float).values, "volume": raw["Volume"].astype(float).values})
    out.to_parquet(fp, index=False)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--market", choices=["KR", "US"], required=True)
    ap.add_argument("--db", required=True)
    ap.add_argument("--no-fetch", action="store_true")
    args = ap.parse_args()
    mk = args.market
    OUT.mkdir(parents=True, exist_ok=True)
    store = D.CACHE / "fdr_raw"
    store.mkdir(exist_ok=True)

    panel = pd.read_parquet(OUT / f"panel_{mk}.parquet")
    f4 = panel[[f"_score_{k}" for k in FUND4]].notna().all(axis=1)
    need = sorted(panel.loc[f4, "ticker"].unique())
    print(f"[{mk}] 패널 {len(panel)}행 · 펀더 4신호가 있는 종목 {len(need)}", flush=True)

    if mk == "KR":
        old = pd.read_parquet(D.EXP / "prices_kr.parquet")
        deli = pd.read_parquet(D.EXP / "prices_kr_delisted.parquet")
        ext_px = "close"
    else:
        old = pd.read_parquet(D.EXP / "prices_us.parquet")
        deli = pd.DataFrame(columns=["ticker", "date", "adj_close", "volume"])
        ext_px = "adj_close"
    old_by = {t: g for t, g in old[old["ticker"].isin(need)].groupby("ticker", sort=False)}
    deli_by = {t: g for t, g in deli[deli["ticker"].isin(need)].groupby("ticker", sort=False)}
    ext = pd.read_parquet(D.EXP / f"wopt_px_ext_{mk.lower()}.parquet")
    ext_by = {t: g for t, g in ext[ext["ticker"].isin(need)].groupby("ticker", sort=False)}
    con = sqlite3.connect(f"file:{Path(args.db).as_posix()}?mode=ro&immutable=1", uri=True)

    frames, meta, t0 = [], {}, time.time()
    for i, t in enumerate(need, 1):
        delisted = t not in old_by
        base = old_by.get(t) if not delisted else deli_by.get(t)
        if base is None:
            meta[t] = {"source": "none"}
            continue
        raw, src = _db_rows(con, t), "db"
        if raw is None and mk == "KR":
            raw, src = _kr_raw(t, store, not args.no_fetch), "page"
        if raw is None:
            src = "closeonly"
        df = D.assemble(base[["date", "adj_close", "volume"]], raw, ext_by.get(t), ext_px)
        df.insert(0, "ticker", t)
        frames.append(df)
        kinds = df["kind"].value_counts().to_dict()
        meta[t] = {"source": src, "delisted_file": bool(delisted), "ext": t in ext_by,
                   "first": str(df["date"].iloc[0].date()), "last": str(df["date"].iloc[-1].date()),
                   "bars": int(len(df)), **{f"n_{k}": int(v) for k, v in kinds.items()}}
        if i % 300 == 0 or i == len(need):
            print(f"  {i}/{len(need)}  {time.time() - t0:.0f}s", flush=True)
    con.close()
    allp = pd.concat(frames, ignore_index=True)
    allp.to_parquet(OUT / f"ohlc_{mk}.parquet", index=False)
    (OUT / f"meta_{mk}.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    m = pd.DataFrame.from_dict(meta, orient="index")
    print(f"[{mk}] 종목 {len(m)} · 원천 {m['source'].value_counts().to_dict()} · 봉 {len(allp):,} · "
          f"종류 {allp['kind'].value_counts().to_dict()} · 끝 날짜 {allp['date'].max().date()}", flush=True)
    co = m[m["source"] == "closeonly"]
    if len(co):
        print(f"  종가만 있는 종목 {len(co)}: {', '.join(co.index[:40])}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
