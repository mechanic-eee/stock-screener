#!/usr/bin/env python3
"""premise_us_mcap.py — 전제 검증(미국) 규모 통제의 보조: **시점 고정 시가총액**(사전 등록 §5, 판정에는 쓰지 않는다).

  python backtest/premise_us_mcap.py --data <큰 자료 폴더> --fetch-splits            # (네트워크) 분할·분사 이력만 받는다
  python backtest/premise_us_mcap.py --data <큰 자료 폴더> --db <운영 DB(읽기 전용)>  # 패널 행마다 시가총액을 만든다(네트워크 없음)

시가총액 = 신호 봉의 종가(배당은 안 뺀 값) × 신호일 이전에 공시된 가장 최근 표지의 발행주식수(dei EntityCommonStockSharesOutstanding, `filed ≤ 신호일`).
  · 운영 DB의 종가는 **분할이 반영된 값**(받은 날 기준)이고 표지의 주식수는 그때의 값이라, 주식수의 기준일 뒤에 있었던 분할 비율을 곱해 단위를 맞춘다:
    시가총액 = DB 종가 × 주식수 × Π(주식수 기준일 뒤의 분할 비율).
  · 분할 이력은 운영 DB에 없어서(splits 표에 2건) 공개 시세(Yahoo, yfinance — 키·개인정보 없음)에서 **월봉과 함께 오는 분할 표시**만 받는다
    (월 단위라 분할일은 그 달의 1일로 적힌다. 주식수 기준일과 같은 달의 분할은 반영하지 않는다). 종목 50개씩, 묶음 사이 2초, 이어받기.
    원천이 더는 주지 않는 종목(2026년 하반기에 사라진 종목)은 분할이 없었던 것으로 본다(표시한다).
  · 분사(spin-off)도 원천에서는 분할 비율처럼 적힌다. 주식수 기준일과 신호일 사이에 분사가 있으면 그 비율만큼 어긋난다(드물다).
  · 2026-06-26 뒤의 신호일은 연장분의 종가(2026-12-21 기준)를 쓴다.

출력: <data>/us_ohlc/splits/batch_*.parquet (ticker, month, ratio) · <data>/us_panel/mcap_<줄>.parquet (ticker, date, mcap, shares, shares_end, split_factor)
      exports/premise_us_mcap_summary.json
"""
from __future__ import annotations

import argparse
import json
import logging
import sqlite3
import time
from pathlib import Path

import numpy as np
import pandas as pd

import premise_us_lib as PL

FILE_END = pd.Timestamp("2026-06-26")


def fetch_splits(data: Path, batch: int = 50, pause: float = 2.0) -> int:
    import yfinance as yf

    logging.getLogger("yfinance").setLevel(logging.CRITICAL)
    out = data / "us_ohlc" / "splits"
    out.mkdir(parents=True, exist_ok=True)
    el = pd.read_parquet(data / "us_universe" / "eligibility.parquet", columns=["ticker"])
    want = sorted(el["ticker"])
    logp = out / "_fetch_log.json"
    log = json.loads(logp.read_text(encoding="utf-8")) if logp.exists() else {"asked": [], "no_data": []}
    todo = [t for t in want if t not in set(log["asked"])]
    print(f"대상 {len(want)} · 남은 것 {len(todo)}", flush=True)
    nb0 = len(list(out.glob("batch_*.parquet")))
    t0 = time.time()
    for bi in range(0, len(todo), batch):
        tk = todo[bi:bi + batch]
        raw = None
        for attempt in range(2):
            try:
                raw = yf.download(tickers=tk, start="2016-05-01", end="2026-12-22", interval="1mo", auto_adjust=False, actions=True, group_by="ticker",
                                  threads=True, progress=False, timeout=30)
            except Exception as e:  # noqa: BLE001
                print(f"  묶음 {bi // batch}: {type(e).__name__}", flush=True)
                raw = None
            if raw is not None and not raw.empty:
                break
            if attempt == 0:
                print("  묶음 전체가 빈 답 — 90초 쉬고 한 번 다시 묻는다", flush=True)
                time.sleep(90.0)
        if raw is None or raw.empty:
            print("  다시 물어도 빈 답 — 멈춘다", flush=True)
            logp.write_text(json.dumps(log), encoding="utf-8")
            return 2
        rows, nodata = [], []
        for t in tk:
            try:
                g = raw[t] if isinstance(raw.columns, pd.MultiIndex) else raw
            except KeyError:
                nodata.append(t)
                continue
            if "Close" not in g.columns or g["Close"].notna().sum() == 0:
                nodata.append(t)
                continue
            if "Stock Splits" in g.columns:
                s = g["Stock Splits"].fillna(0.0)
                for d, v in s[s != 0].items():
                    rows.append((t, pd.Timestamp(d).tz_localize(None) if pd.Timestamp(d).tzinfo else pd.Timestamp(d), float(v)))
        pd.DataFrame(rows, columns=["ticker", "month", "ratio"]).to_parquet(out / f"batch_{nb0 + bi // batch:04d}.parquet", index=False)
        log["asked"] += tk
        log["no_data"] += nodata
        logp.write_text(json.dumps(log), encoding="utf-8")
        if (bi // batch) % 10 == 0:
            print(f"  묶음 {bi // batch + 1} · 물은 종목 {len(log['asked'])} · 자료 없음 {len(log['no_data'])} · {time.time() - t0:.0f}s", flush=True)
        time.sleep(pause)
    print(f"끝: 물은 종목 {len(log['asked'])} · 자료 없음 {len(log['no_data'])}", flush=True)
    return 0


def build(data: Path, db: str) -> int:
    sp_dir = data / "us_ohlc" / "splits"
    files = sorted(sp_dir.glob("batch_*.parquet"))
    sp = pd.concat([pd.read_parquet(p) for p in files], ignore_index=True) if files else pd.DataFrame(columns=["ticker", "month", "ratio"])
    log = json.loads((sp_dir / "_fetch_log.json").read_text(encoding="utf-8")) if (sp_dir / "_fetch_log.json").exists() else {"asked": [], "no_data": []}
    sp = sp[(sp["ratio"] > 0)]
    sp_by = {t: (g["month"].to_numpy(dtype="datetime64[ns]"), g["ratio"].to_numpy(dtype=float)) for t, g in sp.sort_values("month").groupby("ticker")}
    sh = pd.read_parquet(data / "us_panel" / "dei_shares.parquet")
    sh = sh[sh["val"] > 0].copy()
    sh["filed_dt"], sh["end_dt"] = pd.to_datetime(sh["filed"]), pd.to_datetime(sh["end"])
    sh = sh.sort_values(["cik", "filed_dt", "end_dt"])
    sh_by = {c: (g["filed_dt"].to_numpy(dtype="datetime64[ns]"), g["end_dt"].to_numpy(dtype="datetime64[ns]"), g["val"].to_numpy(dtype=float))
             for c, g in sh.groupby("cik", sort=False)}
    ext = pd.read_parquet(PL.EXP / "wopt_px_ext_us.parquet", columns=["ticker", "date", "close"])
    ext["date"] = pd.to_datetime(ext["date"])
    ext_by = {t: (g["date"].to_numpy(dtype="datetime64[ns]"), g["close"].to_numpy(dtype=float)) for t, g in ext.sort_values("date").groupby("ticker")}
    del ext
    con = sqlite3.connect(f"file:{Path(db).as_posix()}?mode=ro&immutable=1", uri=True)
    feats = {ln: pd.read_parquet(data / "us_panel" / f"feat_{ln}.parquet", columns=["ticker", "date", "bar_date", "cik", "gate", "gate_f", "dd"]) for ln in PL.LINES}
    res = {ln: {k: np.full(len(f), np.nan) for k in ("mcap", "shares", "split_factor", "raw_close")} for ln, f in feats.items()}
    ends = {ln: np.full(len(f), np.datetime64("NaT"), dtype="datetime64[ns]") for ln, f in feats.items()}
    idx = {ln: f.groupby("ticker", sort=False).indices for ln, f in feats.items()}
    tickers = sorted(set().union(*[set(i.keys()) for i in idx.values()]))
    end_m = np.datetime64(FILE_END.to_period("M").to_timestamp())
    t0 = time.time()
    for ti, t in enumerate(tickers, 1):
        px = pd.read_sql_query("SELECT date, close FROM prices WHERE ticker=? ORDER BY date", con, params=(t,))
        pd_, pc = pd.to_datetime(px["date"]).to_numpy(dtype="datetime64[ns]"), px["close"].to_numpy(dtype=float)
        ed, ec = ext_by.get(t, (np.array([], dtype="datetime64[ns]"), np.array([])))
        sm, sr = sp_by.get(t, (np.array([], dtype="datetime64[ns]"), np.array([])))
        for ln in PL.LINES:
            ix = idx[ln].get(t)
            if ix is None:
                continue
            f = feats[ln]
            cik = f["cik"].iloc[ix[0]]
            s = sh_by.get(cik) if isinstance(cik, str) else None
            bd = f["bar_date"].to_numpy(dtype="datetime64[ns]")[ix]
            T = f["date"].to_numpy(dtype="datetime64[ns]")[ix]
            for j, i in enumerate(ix):
                late = bd[j] > np.datetime64(FILE_END)
                if late:
                    p_ = np.searchsorted(ed, bd[j])
                    close = ec[p_] if p_ < len(ed) and ed[p_] == bd[j] else np.nan
                else:
                    p_ = np.searchsorted(pd_, bd[j])
                    close = pc[p_] if p_ < len(pd_) and pd_[p_] == bd[j] else np.nan
                res[ln]["raw_close"][i] = close
                if s is None:
                    continue
                q = int(np.searchsorted(s[0], T[j], side="right")) - 1
                if q < 0:
                    continue
                d_s, shares = s[1][q], s[2][q]
                m_s = d_s.astype("datetime64[M]").astype("datetime64[ns]")
                lim = np.datetime64("2027-01-01") if late else end_m
                fac = float(np.prod(sr[(sm > m_s) & (sm <= lim)])) if len(sm) else 1.0
                res[ln]["shares"][i], res[ln]["split_factor"][i] = shares, fac
                ends[ln][i] = d_s
                res[ln]["mcap"][i] = close * shares * fac
        if ti % 1000 == 0:
            print(f"  {ti}/{len(tickers)} · {time.time() - t0:.0f}s", flush=True)
    con.close()
    summ = {"split_events": int(len(sp)), "tickers_with_split_events": int(sp["ticker"].nunique()), "tickers_asked": int(len(set(log["asked"]))),
            "tickers_source_gave_nothing": int(len(set(log["no_data"]))), "lines": {}}
    for ln, f in feats.items():
        o = f[["ticker", "date"]].copy()
        for k, v in res[ln].items():
            o[k] = v
        o["shares_end"] = ends[ln]
        o["shares_age_days"] = (f["date"].to_numpy(dtype="datetime64[ns]") - ends[ln]) / np.timedelta64(1, "D")
        o.loc[o["shares_age_days"] > 400, "mcap"] = np.nan                   # 주식수가 13개월 넘게 묵었으면 쓰지 않는다
        o.to_parquet(data / "us_panel" / f"mcap_{ln}.parquet", index=False)
        g1, g2 = f["gate"].to_numpy(), f["gate_f"].to_numpy()
        ok = o["mcap"].notna().to_numpy()
        dd = f["dd"].to_numpy()
        summ["lines"][ln] = {"rows": int(len(o)), "mcap_share_all": float(ok.mean()), "mcap_share_G1": float(ok[g1].mean()), "mcap_share_G2": float(ok[g2].mean()),
                             "mcap_share_G2_by_universe": {u: float(ok[g2 & PL.universe_mask(dd, u)].mean()) for u in ("U50", "U30", "NC")},
                             "median_mcap_musd_G2_by_universe": {u: float(np.nanmedian(o["mcap"].to_numpy()[g2 & PL.universe_mask(dd, u)]) / 1e6) for u in ("U50", "U30", "NC")},
                             "rows_with_split_factor_not_1": int((np.abs(o["split_factor"].fillna(1.0) - 1.0) > 1e-9).sum())}
    (PL.EXP / "premise_us_mcap_summary.json").write_text(json.dumps(summ, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(summ, ensure_ascii=False, indent=1), flush=True)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=None)
    ap.add_argument("--db", default=None)
    ap.add_argument("--fetch-splits", action="store_true")
    args = ap.parse_args()
    data = PL.data_dir(args.data)
    if args.fetch_splits:
        return fetch_splits(data)
    if not args.db:
        raise SystemExit("--db 가 필요하다")
    return build(data, args.db)


if __name__ == "__main__":
    raise SystemExit(main())
