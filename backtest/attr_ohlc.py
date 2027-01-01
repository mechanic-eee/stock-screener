#!/usr/bin/env python3
"""attr_ohlc.py — 수익 분해(2027-01-01)용 보조 OHLC. 월말 패널에 있지만 tmsim OHLC 캐시에 없는 종목(재무 4신호가
한 번도 없던 종목)을 같은 방식(exit_data.assemble: 패널의 수정종가 + 운영 DB의 봉 안 비율)으로 조립한다.

"폭락주 전체(ALL)"의 전향수익과 묶음 계좌(W1)에 쓴다. 네트워크는 쓰지 않는다(소켓 연결을 막아 둔다).
읽는 곳(읽기 전용): 운영 DB(`mode=ro&immutable=1`), exports/prices_*.parquet, wopt_px_ext_*.parquet.
쓰는 곳: exports/exit_ohlc_cache/attr/ohlc_ext_{KR,US}.parquet, meta_ext_{KR,US}.json (git 제외).

  python backtest/attr_ohlc.py --market KR --db <운영 screener.db>
  python backtest/attr_ohlc.py --market US --db <운영 screener.db>
"""
from __future__ import annotations

import argparse
import json
import socket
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


def _no_network(*a, **k):
    raise RuntimeError("attr_ohlc: 네트워크 차단(로컬 자료만 읽는다)")


socket.socket.connect = _no_network          # type: ignore[assignment]
socket.create_connection = _no_network       # type: ignore[assignment]

import exit_data as D  # noqa: E402
from exit_fetch_ohlc import _db_rows  # noqa: E402

TM = D.CACHE / "tmsim"
OUT = D.CACHE / "attr"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--market", choices=["KR", "US"], required=True)
    ap.add_argument("--db", required=True)
    args = ap.parse_args()
    mk = args.market
    OUT.mkdir(parents=True, exist_ok=True)
    panels = [TM / f"panel_{mk}.parquet"] + sorted((OUT / "mid").glob(f"panel_{mk}_d*.parquet"))    # 월말 + 진입일을 옮긴 패널
    tick = set()
    for fp in panels:
        tick |= set(pd.read_parquet(fp, columns=["ticker"])["ticker"].unique())
    have = set(pd.read_parquet(TM / f"ohlc_{mk}.parquet", columns=["ticker"])["ticker"].unique())
    need = sorted(tick - have)
    print(f"[{mk}] 패널 {len(panels)}개의 종목 {len(tick)} · tmsim 캐시에 있는 것 {len(have)} · 더 만들 것 {len(need)}", flush=True)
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
        raw = _db_rows(con, t)
        src = "db" if raw is not None else "closeonly"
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
    allp.to_parquet(OUT / f"ohlc_ext_{mk}.parquet", index=False)
    (OUT / f"meta_ext_{mk}.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    m = pd.DataFrame.from_dict(meta, orient="index")
    print(f"[{mk}] 종목 {len(m)} · 원천 {m['source'].value_counts().to_dict()} · 봉 {len(allp):,} · "
          f"종류 {allp['kind'].value_counts().to_dict()} · 끝 날짜 {allp['date'].max().date()}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
