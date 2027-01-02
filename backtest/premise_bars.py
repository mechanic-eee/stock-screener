#!/usr/bin/env python3
"""premise_bars.py — 받은 일봉(종목별 파일)을 하나로 모으고 종목별 범위 표를 만든다. 네트워크 없음.

  python backtest/premise_bars.py --data <큰 자료 폴더>

규칙
  · 종가가 0 이하이거나 빈 봉은 버린다. 시가·고가·저가 가운데 하나라도 0 이하이면 '거래 없는 봉(halt)'으로 표시한다
    (기존 조립 함수 exit_data._with_ratios 와 같은 판정. 엔진은 halt 봉을 건너뛴다).
  · 고가 = max(고가, 시가, 종가), 저가 = min(저가, 시가, 종가) (운영 build_series·기존 조립과 같다).
  · 연구 달력(KOSPI 거래일, 2026-12-22까지)에 있는 날짜만, 2017-01-01 이후만 모은다. 받은 원본은 그대로 둔다.
  · 페이지가 봉을 주지 않는 상폐 종목은 기존 상폐 파일(종가·거래량만)로 채우고 'closeonly'로 표시한다.
    그런 종목은 고가·저가가 없어 운영 ATR을 낼 수 없으므로 계좌·손절 계산의 후보에서는 빠지고, 종가 기준 수익에는 들어간다.

출력: <data>/kr_panel/bars.parquet (ticker, date, open, high, low, close, volume, kind)
      exports/premise_tickers.csv (종목별: 첫 봉·마지막 봉·봉 수·상장/폐지일·유형·원천) · exports/premise_bars_summary.json
"""
from __future__ import annotations

import argparse
import json

import numpy as np
import pandas as pd

import premise_lib as PL

RAW_CAP = 3000


def clean(raw: pd.DataFrame) -> pd.DataFrame:
    df = raw.copy()
    df["date"] = pd.to_datetime(df["date"])
    for c in ("open", "high", "low", "close", "volume"):
        df[c] = pd.to_numeric(df[c], errors="coerce")
    df = df[np.isfinite(df["close"]) & (df["close"] > 0)].drop_duplicates("date").sort_values("date")
    o, h, l, c = (df[k].to_numpy(dtype=float) for k in ("open", "high", "low", "close"))
    ok = np.isfinite(o) & np.isfinite(h) & np.isfinite(l) & (o > 0) & (h > 0) & (l > 0)
    with np.errstate(invalid="ignore"):
        df["high"] = np.where(ok, np.fmax(np.fmax(h, o), c), c)
        df["low"] = np.where(ok, np.fmin(np.fmin(l, o), c), c)
    df["open"] = np.where(ok, o, c)
    df["volume"] = df["volume"].fillna(0.0)
    df["kind"] = np.where(ok, "ohlc", "halt")
    return df


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=None)
    args = ap.parse_args()
    data = PL.data_dir(args.data)
    uni = PL.load_universe(data)
    uni = uni[uni["share_type"] == "common"].reset_index(drop=True)
    cal, _ = PL.calendar()
    cal_set = pd.DatetimeIndex(cal)
    cal_end = pd.Timestamp(cal[-1])
    old_deli = pd.read_parquet(PL.EXP / "prices_kr_delisted.parquet")
    old_deli["date"] = pd.to_datetime(old_deli["date"])
    deli_by = {t: g for t, g in old_deli.groupby("ticker", sort=False)}
    frames, meta = [], []
    off_cal = 0
    for r in uni.itertuples():
        t = r.ticker
        fp = data / "kr_ohlc" / f"{t}.parquet"
        rec = {"ticker": t, "name": r.name, "market": r.market, "status": r.status, "share_type": r.share_type,
               "listing_date": r.listing_date, "delisting_date": r.delisting_date, "in_old_live": bool(r.in_old_live),
               "in_old_delisted": bool(r.in_old_delisted), "source": "none", "first_bar": pd.NaT, "last_bar": pd.NaT, "n_raw": 0,
               "capped": False, "n_used": 0, "n_halt": 0}
        raw = pd.read_parquet(fp) if fp.exists() else None
        if raw is not None and len(raw):
            df = clean(raw)
            rec.update(source="page", first_bar=df["date"].iloc[0], last_bar=df["date"].iloc[-1], n_raw=int(len(raw)),
                       capped=bool(len(raw) >= RAW_CAP))
        elif t in deli_by:
            g = deli_by[t]
            g = g[np.isfinite(g["adj_close"]) & (g["adj_close"] > 0)].drop_duplicates("date").sort_values("date")
            c = g["adj_close"].to_numpy(dtype=float)
            df = pd.DataFrame({"date": g["date"].values, "open": c, "high": c, "low": c, "close": c,
                               "volume": g["volume"].fillna(0.0).to_numpy(dtype=float), "kind": "closeonly"})
            rec.update(source="old_file_closeonly", first_bar=df["date"].iloc[0], last_bar=df["date"].iloc[-1], n_raw=int(len(df)))
        else:
            rec["source"] = "none" if raw is not None else "not_fetched"
            meta.append(rec)
            continue
        use = df[(df["date"] >= PL.BARS_FROM) & (df["date"] <= cal_end)]
        on = use["date"].isin(cal_set)
        off_cal += int((~on).sum())
        use = use[on]
        rec.update(n_used=int(len(use)), n_halt=int((use["kind"] == "halt").sum()))
        if len(use):
            use = use[["date", "open", "high", "low", "close", "volume", "kind"]].copy()
            use.insert(0, "ticker", t)
            frames.append(use)
        meta.append(rec)
    bars = pd.concat(frames, ignore_index=True)
    bars["ticker"] = bars["ticker"].astype("category")
    bars["kind"] = bars["kind"].astype("category")
    out = data / "kr_panel"
    out.mkdir(parents=True, exist_ok=True)
    bars.to_parquet(out / "bars.parquet", index=False)
    m = pd.DataFrame(meta)
    cols = ["ticker", "name", "market", "status", "share_type", "listing_date", "delisting_date", "first_bar", "last_bar", "n_raw",
            "capped", "n_used", "n_halt", "source", "in_old_live", "in_old_delisted"]
    mm = m[cols].copy()
    for c in ("listing_date", "delisting_date", "first_bar", "last_bar"):
        mm[c] = pd.to_datetime(mm[c]).dt.strftime("%Y-%m-%d")
    mm.to_csv(PL.EXP / "premise_tickers.csv", index=False, encoding="utf-8")
    dl = m[m["status"] == "delisted"].copy()
    dl["y"] = pd.to_datetime(dl["delisting_date"]).dt.year
    gap = (pd.to_datetime(dl["delisting_date"]) - pd.to_datetime(dl["last_bar"])).dt.days      # 마지막 봉 ~ 폐지일(정리매매·정지 기간)
    fb = pd.to_datetime(m["first_bar"])
    summary = {
        "tickers": int(len(m)), "by_source": m["source"].value_counts().to_dict(),
        "listed_by_source": m[m["status"] == "listed"]["source"].value_counts().to_dict(),
        "delisted_by_source": dl["source"].value_counts().to_dict(),
        "delisted_by_year_source": {int(y): g["source"].value_counts().to_dict() for y, g in dl.groupby("y")},
        "delisted_gap_last_bar_to_delisting_days": {"median": float(gap.median()), "p90": float(gap.quantile(0.9)), "max": float(gap.max())},
        "bars_rows": int(len(bars)), "bars_first": str(bars["date"].min().date()), "bars_last": str(bars["date"].max().date()),
        "kind": {str(k): int(v) for k, v in bars["kind"].value_counts().items()}, "bars_off_calendar_dropped": off_cal,
        "raw_capped_at_3000": int(m["capped"].sum()),
        "raw_first_bar_year": {int(k): int(v) for k, v in fb.dt.year.value_counts().sort_index().items()},
        "raw_first_bar_min": str(fb.min().date()), "raw_last_bar_max": str(pd.to_datetime(m["last_bar"]).max().date()),
        "listed_last_bar_before_cal_end": int(((m["status"] == "listed") & (pd.to_datetime(m["last_bar"]) < cal_end)).sum()),
    }
    (PL.EXP / "premise_bars_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=1), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
