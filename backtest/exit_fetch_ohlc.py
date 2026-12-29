#!/usr/bin/env python3
"""exit_fetch_ohlc.py — 출구 규칙 백테스트용 수정 OHLC 캐시를 만든다(진입 후보 종목만).

읽는 곳(전부 읽기 전용): 운영 DB 사본의 prices 표(시가·고가·저가·종가), 12-22 시세 연장분 parquet.
  DB는 `mode=ro&immutable=1` 로 연다. 이 DB는 WAL 방식이라 `mode=ro` 만으로 열면 SQLite가 같은 폴더에
  screener.db-shm / screener.db-wal 을 만든다(내용은 안 바뀌지만 운영 폴더에 파일이 생긴다). immutable=1 은 그 파일도
  만들지 않는다. 대신 다른 프로세스가 DB를 쓰는 중에는 돌리지 않는다(쓰는 중인 내용을 못 볼 수 있다).
받는 것(네트워크): DB에 없는 KR 종목(상폐 종목)의 OHLC — FinanceDataReader, 종목당 1요청.
쓰는 곳: exports/exit_ohlc_cache/ohlc_{KR,US}.parquet, meta_{KR,US}.json (git 제외). 그 밖에는 쓰지 않는다.

  python backtest/exit_fetch_ohlc.py --market KR --db <screener.db> --ext-dir <wopt_px_ext_*.parquet 가 있는 폴더>
  python backtest/exit_fetch_ohlc.py --market US --db ... --ext-dir ...
  (--no-fetch: 네트워크 없이 있는 것만. 받은 FDR 원본은 캐시 폴더에 남겨 다시 받지 않는다)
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


def _db_rows(con, ticker: str) -> pd.DataFrame | None:
    df = pd.read_sql_query("SELECT date, open, high, low, close FROM prices WHERE ticker=? ORDER BY date", con,
                           params=(ticker,))
    return df if len(df) else None


def _fdr_rows(code: str, store: Path, fetch: bool) -> pd.DataFrame | None:
    fp = store / f"{code}.parquet"
    if fp.exists():
        df = pd.read_parquet(fp)
        return df if len(df) else None
    if not fetch:
        return None
    import FinanceDataReader as fdr

    df = None
    for attempt in range(3):
        try:
            df = fdr.DataReader(code, "2017-01-01")
            break
        except Exception as e:  # noqa: BLE001
            print(f"  {code}: FDR {type(e).__name__} (시도 {attempt + 1})", flush=True)
            time.sleep(2.0 * (attempt + 1))
    time.sleep(0.15)
    if df is None or df.empty or "Close" not in df.columns:
        if df is not None:
            pd.DataFrame(columns=["date", "open", "high", "low", "close", "volume"]).to_parquet(fp, index=False)
        return None
    out = pd.DataFrame({"date": pd.to_datetime(df.index), "open": df["Open"].astype(float).values,
                        "high": df["High"].astype(float).values, "low": df["Low"].astype(float).values,
                        "close": df["Close"].astype(float).values, "volume": df["Volume"].astype(float).values})
    out.to_parquet(fp, index=False)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--market", choices=["KR", "US"], required=True)
    ap.add_argument("--db", default=str(D.ROOT / "data" / "screener.db"))
    ap.add_argument("--ext-dir", default=str(D.EXP))
    ap.add_argument("--no-fetch", action="store_true")
    args = ap.parse_args()
    mk = args.market
    D.CACHE.mkdir(parents=True, exist_ok=True)
    fdr_store = D.CACHE / "fdr_raw"
    fdr_store.mkdir(exist_ok=True)

    cand = D.candidates(mk)
    need = sorted(cand.loc[cand["rank"] <= D.RANK_DEPTH, "ticker"].unique())
    print(f"[{mk}] 후보 {len(cand)}행 · 순위 {D.RANK_DEPTH}위 안 종목 {len(need)}", flush=True)

    if mk == "KR":
        old = pd.read_parquet(D.EXP / "prices_kr.parquet")
        deli = pd.read_parquet(D.EXP / "prices_kr_delisted.parquet")
        ext_px = "close"
    else:
        old = pd.read_parquet(D.EXP / "prices_us.parquet")
        deli = pd.DataFrame(columns=["ticker", "date", "adj_close", "volume"])
        ext_px = "adj_close"
    old_all, deli_all = old, deli
    old = old[old["ticker"].isin(need)]
    deli = deli[deli["ticker"].isin(need)]
    old_by = {t: g for t, g in old.groupby("ticker", sort=False)}
    deli_by = {t: g for t, g in deli.groupby("ticker", sort=False)}
    ext_path = Path(args.ext_dir) / f"wopt_px_ext_{mk.lower()}.parquet"
    ext_by, ext_all = {}, None
    if ext_path.exists():
        ext_all = pd.read_parquet(ext_path)
        ext = ext_all[ext_all["ticker"].isin(need)]
        ext_by = {t: g for t, g in ext.groupby("ticker", sort=False)}
    else:
        print(f"  ⚠️ 연장분 없음: {ext_path}", flush=True)

    con = sqlite3.connect(f"file:{Path(args.db).as_posix()}?mode=ro&immutable=1", uri=True) if Path(args.db).exists() else None
    if con is None:
        print(f"  ⚠️ DB 없음: {args.db}", flush=True)
    frames, meta = [], {}

    def build(tickers: list[str]) -> None:
        t0 = time.time()
        for i, t in enumerate(tickers, 1):
            delisted = t not in old_by
            base = old_by.get(t) if not delisted else deli_by.get(t)
            if base is None:
                meta[t] = {"source": "none"}
                continue
            raw = _db_rows(con, t) if con is not None else None
            src = "db"
            if raw is None and mk == "KR":
                raw = _fdr_rows(t, fdr_store, not args.no_fetch)
                src = "fdr"
            if raw is None:
                src = "closeonly"
            df = D.assemble(base[["date", "adj_close", "volume"]], raw, ext_by.get(t), ext_px)
            df.insert(0, "ticker", t)
            frames.append(df)
            kinds = df["kind"].value_counts().to_dict()
            meta[t] = {"source": src, "delisted_file": bool(delisted), "ext": t in ext_by,
                       "first": str(df["date"].iloc[0].date()), "last": str(df["date"].iloc[-1].date()),
                       "bars": int(len(df)), **{f"n_{k}": int(v) for k, v in kinds.items()}}
            if i % 100 == 0 or i == len(tickers):
                print(f"  {i}/{len(tickers)}  {time.time() - t0:.0f}s", flush=True)

    build(need)
    # 순위 80위 안에서 30종목을 못 채운 날짜(예: 2020-03-31, ATR 게이트에 대부분 걸림)는 그 날짜 후보 전체로 넓힌다
    series = {t: D.Series(t, g) for t, g in pd.concat(frames, ignore_index=True).groupby("ticker", sort=False)}
    _, audit = D.select_entries(mk, cand, series, D.calendar(mk))
    short = audit[(audit["taken"] < D.N_MAX) & (audit["no_series"] > 0)]["date"].tolist()
    if short:
        more = sorted(set(cand.loc[cand["date"].isin(short), "ticker"]) - set(meta))
        print(f"  순위 {D.RANK_DEPTH}위 안에서 못 채운 날짜 {[str(pd.Timestamp(d).date()) for d in short]} → {len(more)}종목 추가", flush=True)
        old_by.update({t: g for t, g in old_all[old_all["ticker"].isin(more)].groupby("ticker", sort=False)})
        deli_by.update({t: g for t, g in deli_all[deli_all["ticker"].isin(more)].groupby("ticker", sort=False)})
        if ext_all is not None:
            ext_by.update({t: g for t, g in ext_all[ext_all["ticker"].isin(more)].groupby("ticker", sort=False)})
        build(more)
    if con is not None:
        con.close()
    allp = pd.concat(frames, ignore_index=True)
    allp.to_parquet(D.CACHE / f"ohlc_{mk}.parquet", index=False)
    (D.CACHE / f"meta_{mk}.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    m = pd.DataFrame.from_dict(meta, orient="index")
    print(f"[{mk}] 종목 {len(m)} · 원천 {m['source'].value_counts().to_dict()} · 봉 {len(allp):,} · "
          f"종류 {allp['kind'].value_counts().to_dict()} · 끝 날짜 {allp['date'].max().date()}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
