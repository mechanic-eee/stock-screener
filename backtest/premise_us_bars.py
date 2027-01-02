#!/usr/bin/env python3
"""premise_us_bars.py — 전제 검증(미국): 유동성 하한을 넘은 적이 있는 모든 보통주의 수정 일봉(시가·고가·저가·종가·거래량). 네트워크 없음.

  python backtest/premise_us_bars.py --data <큰 자료 폴더> --db <운영 DB(읽기 전용)>           # 2016-06-01 ~ 2026-12-21 의 봉
  python backtest/premise_us_bars.py --data <큰 자료 폴더> --deep                               # 그 앞(2012-05 ~ 2016-05)의 종가를 잇는다

조립은 앞선 검증(tmsim_ohlc.py)과 **같은 함수**(exit_data.assemble)다.
  · 기준 = 기존 패널이 쓴 수정종가 시계열(exports/prices_us.parquet, 2016-06-01 ~ 2026-06-26)
    + 2026-12-21까지의 연장분(exports/wopt_px_ext_us.parquet)을 겹치는 마지막 날의 비율로 이은 것(wopt_oos_panel.load_linked 와 같다).
  · 각 봉의 시가·고가·저가는 OHLC 원천의 **봉 안 비율**만 가져온다: 2026-06-26까지는 운영 DB(`mode=ro&immutable=1`, 읽기만),
    그 뒤는 연장분. 기존 계좌 연구의 1,324종목(exports/exit_ohlc_cache/tmsim/ohlc_US.parquet)과 같은 값이 나와야 한다(검증에서 대조).
  · 거래량은 기존 패널과 같게 둔다(연장 구간은 거래대금이 보존되도록 환산한 값 — load_linked).
  · --deep: premise_us_fetch_prices.py 가 받은 옛 일봉의 수정종가를, 겹치는 구간(2016-06)의 비율로 기준 시계열에 맞춰 잇는다.
    겹치는 구간에서 비율이 0.5% 넘게 흔들리거나 겹치는 날이 5일 미만이면 잇지 않는다(그 종목의 5년 창은 잘린 채로 두고 표시한다).

출력: <data>/us_panel/bars.parquet (ticker, date, open, high, low, close, volume, kind) — 종목·날짜 순
      <data>/us_panel/deep_close.parquet (ticker, date, close) — 2016-06-01 앞의 이은 종가
      exports/premise_us_bars_summary.json · exports/premise_us_tickers.csv (종목별 범위·원천)
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import time
from pathlib import Path

import numpy as np
import pandas as pd

import premise_us_lib as PL


def build_main(data: Path, db: str) -> dict:
    import exit_data as D
    import wopt_oos_panel as W
    from exit_fetch_ohlc import _db_rows

    uni = PL.load_universe(data)
    el = pd.read_parquet(data / "us_universe" / "eligibility.parquet", columns=["ticker"])
    need = sorted(set(uni.loc[uni["security_type"] == "common", "ticker"]) & set(el["ticker"]))
    series, meta, cal = W.load_linked("US", use_ext=True)
    old = pd.read_parquet(PL.EXP / "prices_us.parquet")
    old = old[old["ticker"].isin(set(need))]
    old_by = {t: g for t, g in old.groupby("ticker", sort=False)}
    del old
    ext = pd.read_parquet(PL.EXP / "wopt_px_ext_us.parquet")
    ext_by = {t: g for t, g in ext[ext["ticker"].isin(set(need))].groupby("ticker", sort=False)}
    del ext
    con = sqlite3.connect(f"file:{Path(db).as_posix()}?mode=ro&immutable=1", uri=True)
    frames, rows, t0 = [], [], time.time()
    n_vol_fix = 0
    for i, t in enumerate(need, 1):
        base = old_by.get(t)
        raw = _db_rows(con, t)
        df = D.assemble(base[["date", "adj_close", "volume"]], raw, ext_by.get(t), "adj_close")
        s = series[t]
        sd, sc, sv = s["date"].to_numpy(dtype="datetime64[ns]"), s["close"].to_numpy(dtype=float), s["volume"].to_numpy(dtype=float)
        same = len(df) == len(s) and np.array_equal(df["date"].to_numpy(dtype="datetime64[ns]"), sd) and \
            np.allclose(df["close"].to_numpy(dtype=float), sc, rtol=0, atol=0, equal_nan=True)
        if same:
            n_vol_fix += int((np.abs(df["volume"].to_numpy(dtype=float) - sv) > 1e-9).sum())
            df["volume"] = sv                      # 기존 패널과 같은 거래량(연장 구간은 거래대금 보존 환산)
        kinds = df["kind"].value_counts().to_dict()
        rows.append({"ticker": t, "source": "db" if raw is not None else "closeonly", "first_bar": df["date"].iloc[0], "last_bar": df["date"].iloc[-1],
                     "n_bars": int(len(df)), "n_ohlc": int(kinds.get("ohlc", 0)), "n_halt": int(kinds.get("halt", 0)),
                     "n_closeonly": int(kinds.get("closeonly", 0)), "ext": t in ext_by, "same_as_panel_series": bool(same)})
        df.insert(0, "ticker", t)
        frames.append(df)
        if i % 500 == 0 or i == len(need):
            print(f"  {i}/{len(need)} · {time.time() - t0:.0f}s", flush=True)
    con.close()
    bars = pd.concat(frames, ignore_index=True)
    del frames
    bars["ticker"] = bars["ticker"].astype("category")
    bars["kind"] = bars["kind"].astype("category")
    out = data / "us_panel"
    out.mkdir(parents=True, exist_ok=True)
    bars.to_parquet(out / "bars.parquet", index=False)
    m = pd.DataFrame(rows)
    info = uni.set_index("ticker")
    m["name"] = m["ticker"].map(info["name"])
    m["truncated"] = m["ticker"].map(info["truncated"])
    m["vanished"] = m["ticker"].map(info["vanished"])
    m["listed_now"] = m["ticker"].map(info["listed_now"])
    m["cik"] = m["ticker"].map(info["cik"])
    mm = m.copy()
    for c in ("first_bar", "last_bar"):
        mm[c] = pd.to_datetime(mm[c]).dt.strftime("%Y-%m-%d")
    mm.to_csv(PL.EXP / "premise_us_tickers.csv", index=False, encoding="utf-8")
    cal_end = pd.Timestamp(cal.max())
    return {"tickers": int(len(m)), "by_source": m["source"].value_counts().to_dict(), "bars_rows": int(len(bars)),
            "bars_first": str(bars["date"].min().date()), "bars_last": str(bars["date"].max().date()),
            "kind": {str(k): int(v) for k, v in bars["kind"].value_counts().items()},
            "tickers_with_any_closeonly_bar": int((m["n_closeonly"] > 0).sum()), "tickers_all_closeonly": int((m["n_ohlc"] == 0).sum()),
            "closes_identical_to_panel_series": int(m["same_as_panel_series"].sum()), "extension_bars_volume_rescaled": n_vol_fix,
            "tickers_ending_before_calendar_end": int((pd.to_datetime(m["last_bar"]) < cal_end - pd.Timedelta(days=5)).sum()),
            "calendar_end": str(cal_end.date())}


def build_deep(data: Path) -> dict:
    deep_dir = data / "us_ohlc" / "deep"
    files = sorted(deep_dir.glob("batch_*.parquet"))
    if not files:
        raise SystemExit("옛 일봉이 없다 — 먼저 backtest/premise_us_fetch_prices.py 를 돌린다")
    deep = pd.concat([pd.read_parquet(p, columns=["ticker", "date", "adj_close"]) for p in files], ignore_index=True)
    deep["date"] = pd.to_datetime(deep["date"])
    deep = deep[np.isfinite(deep["adj_close"]) & (deep["adj_close"] > 0)].drop_duplicates(["ticker", "date"])
    bars = pd.read_parquet(data / "us_panel" / "bars.parquet", columns=["ticker", "date", "close"])
    bars = bars[bars["date"] <= pd.Timestamp("2016-06-30")]
    bars["ticker"] = bars["ticker"].astype(str)
    first = bars.groupby("ticker")["date"].min()
    m = bars.merge(deep, on=["ticker", "date"], how="inner")
    m["r"] = m["close"] / m["adj_close"]
    q = m.groupby("ticker")["r"].agg(["min", "max", "median", "size"])
    q["dev"] = q["max"] / q["min"] - 1.0
    good = q[(q["size"] >= 5) & (q["dev"] <= 0.005)]
    d = deep[deep["ticker"].isin(good.index)].copy()
    d["first"] = d["ticker"].map(first)
    d = d[d["date"] < d["first"]]
    d["close"] = d["adj_close"] * d["ticker"].map(good["median"])
    d = d[["ticker", "date", "close"]].sort_values(["ticker", "date"]).reset_index(drop=True)
    d.to_parquet(data / "us_panel" / "deep_close.parquet", index=False)
    log = json.loads((deep_dir / "_fetch_log.json").read_text(encoding="utf-8")) if (deep_dir / "_fetch_log.json").exists() else {}
    n_pre = d.groupby("ticker").size()
    return {"deep_requested": int(len(set(deep["ticker"])) + len(log.get("empty", []))), "deep_received": int(deep["ticker"].nunique()),
            "deep_empty": int(len(log.get("empty", []))), "deep_linked": int(len(good)),
            "deep_not_linked_ratio_unstable_or_no_overlap": int(deep["ticker"].nunique() - len(good)),
            "deep_with_bars_before_2016_06": int(len(n_pre)), "deep_rows": int(len(d)),
            "deep_first": str(d["date"].min().date()) if len(d) else None,
            "deep_bars_before_median": float(n_pre.median()) if len(n_pre) else 0.0,
            "deep_full_window_tickers(>=1000 bars before)": int((n_pre >= 1000).sum())}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=None)
    ap.add_argument("--db", default=None)
    ap.add_argument("--deep", action="store_true")
    args = ap.parse_args()
    data = PL.data_dir(args.data)
    sp = PL.EXP / "premise_us_bars_summary.json"
    summary = json.loads(sp.read_text(encoding="utf-8")) if sp.exists() else {}
    if args.deep:
        summary["deep"] = build_deep(data)
    else:
        if not args.db:
            raise SystemExit("--db 가 필요하다")
        summary["main"] = build_main(data, args.db)
    sp.write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=1), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
