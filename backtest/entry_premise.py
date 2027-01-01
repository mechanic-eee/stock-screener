#!/usr/bin/env python3
"""entry_premise.py — 전제 점검: 폭락주는 묶음으로 나머지 종목보다 나은가(가격만). 사전 등록 §6. 네트워크 없음.

  python backtest/entry_premise.py --db <운영 screener.db(읽기 전용)>      # 약 3분

자료: 로컬 시세 전체(prices_*.parquet + 상폐 한국 + 12-22 연장분을 tmsim_panel.load_series 로 이은 것).
      종목 유형(보통주 여부)은 DB의 tickers 표에서 읽는다(읽기 전용, immutable).
월말마다: 252봉 이상 이력 · 신호 봉이 7일 넘게 낡지 않음 · 운영 유동성 하한(20일 중앙 거래대금, 최저가) 통과 종목을
  5년(있는 만큼) 종가 고점 대비 하락률로 폭락(≥ 50%) / 중간(30 ~ 50%) / 나머지(< 30%) 로 나눈다.
목표: 종가 기준 이후 60·120·250 시장 거래일 수익 − 같은 창의 지수 수익(미국은 총수익지수). 끊긴 종목은 마지막 종가까지 보유.

출력: exports/entry_premise_dates_{KR,US}.csv · entry_premise_summary.csv · entry_premise_years.csv · entry_premise_meta.json
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import time
from pathlib import Path

import numpy as np
import pandas as pd

import entry_lib as E

H = (60, 120, 250)
GROUPS = ("crash", "mid", "rest")
MIN_HISTORY, STALE_DAYS, LOOKBACK = 252, 7, 5 * 252


def common_tickers(db: str, mk: str) -> set[str]:
    con = sqlite3.connect(f"file:{Path(db).as_posix()}?mode=ro&immutable=1", uri=True)
    try:
        t = pd.read_sql_query("select ticker, security_type from tickers where market = ?", con, params=(mk,))
    finally:
        con.close()
    return set(t.loc[t["security_type"] == "common", "ticker"])


def build(mk: str, db: str) -> tuple[pd.DataFrame, dict]:
    import tmsim_panel as TP
    from screener.engine import LIQUIDITY_FLOORS

    floor_turn, floor_price = LIQUIDITY_FLOORS[mk]
    series, meta, cal = TP.load_series(mk)
    calv = cal.values
    b = pd.read_parquet(E.EXP / "wopt_bench.parquet")
    b = b[b["market"] == mk].sort_values("date")
    bench = b["close"].to_numpy(float)
    assert len(bench) == len(calv)
    bench = E.index_tr(mk, calv, bench)               # 미국은 총수익지수(수정 A3): 주가에 배당이 들어 있다
    common = common_tickers(db, mk)
    ended = dict(zip(meta["ticker"], meta["ended"]))
    deli = dict(zip(meta["ticker"], meta["delisted_file"]))
    start = "2022-06-30" if mk == "KR" else "2017-06-30"
    rdates = TP.month_ends(start, "2026-11-30")
    rd = np.array(rdates, dtype="datetime64[ns]")
    cps = [int(np.searchsorted(calv, d, side="right")) - 1 for d in rd]
    used = {"common": 0, "delisted_file": 0, "skipped_type": 0}
    recs = []
    for ticker, s in series.items():
        is_deli = bool(deli.get(ticker, False))
        if not (ticker in common or is_deli):
            used["skipped_type"] += 1
            continue
        used["delisted_file" if is_deli else "common"] += 1
        dates = s["date"].to_numpy()
        c = s["close"].to_numpy(float)
        v = s["volume"].to_numpy(float)
        n = len(c)
        if n < MIN_HISTORY:
            continue
        tv = c * v
        lr = np.diff(np.log(np.where(c > 0, c, np.nan)))
        poss = dates.searchsorted(rd, side="right") - 1
        end = bool(ended.get(ticker, False))
        for T, pos, cp in zip(rdates, poss, cps):
            pos = int(pos)
            if pos < MIN_HISTORY or (T - pd.Timestamp(dates[pos])).days > STALE_DAYS:
                continue
            px = c[pos]
            if not (px >= floor_price):
                continue
            t20 = tv[pos - 19: pos + 1]
            t20 = t20[np.isfinite(t20)]
            turn = float(np.median(t20)) if len(t20) else np.nan
            if not (turn >= floor_turn):
                continue
            peak = np.nanmax(c[max(0, pos - LOOKBACK + 1): pos + 1])
            dd = (1.0 - px / peak) * 100.0
            rec = {"ticker": ticker, "date": T, "dd": dd, "turn": turn,
                   "vol250": float(np.nanstd(lr[pos - 250: pos], ddof=1)) if pos >= 250 else np.nan,
                   "ended": end, "delisted_file": is_deli}
            for h in H:
                if cp + h > len(calv) - 1:
                    rec[f"xs_{h}"] = np.nan
                    continue
                j = int(np.searchsorted(dates, calv[cp + h], side="right")) - 1
                fwd = c[j] / px - 1.0                   # 끊긴 종목은 j 가 마지막 봉 = 마지막 종가까지 보유
                rec[f"xs_{h}"] = fwd - (bench[cp + h] / bench[cp] - 1.0)
                rec[f"fwd_{h}"] = fwd
            recs.append(rec)
    df = pd.DataFrame(recs)
    df["group"] = np.where(df["dd"] >= 50, "crash", np.where(df["dd"] >= 30, "mid", "rest"))
    used["rows"] = int(len(df))
    used["tickers"] = int(df["ticker"].nunique())
    return df, used


def matched_diff(g: pd.DataFrame, col: str, a: str, b: str) -> float:
    """날짜 하나: 거래대금 3분위 × 변동성 3분위 칸 안의 (a − b) 평균 차이를 a 종목 수로 가중 평균."""
    x = g.dropna(subset=[col, "turn", "vol250"])
    if len(x) < 60:
        return np.nan
    tq = pd.qcut(x["turn"].rank(method="first"), 3, labels=False)
    vq = pd.qcut(x["vol250"].rank(method="first"), 3, labels=False)
    num = den = 0.0
    for (_, _), cell in x.groupby([tq, vq]):
        ya, yb = cell.loc[cell["group"] == a, col], cell.loc[cell["group"] == b, col]
        if len(ya) >= 3 and len(yb) >= 3:
            num += len(ya) * (ya.mean() - yb.mean())
            den += len(ya)
    return num / den if den > 0 else np.nan


def per_date(df: pd.DataFrame) -> pd.DataFrame:
    rows = []
    for T, g in df.groupby("date", sort=True):
        rec = {"date": T, "n": int(len(g))}
        for grp in GROUPS:
            x = g[g["group"] == grp]
            rec[f"n_{grp}"] = int(len(x))
            for h in H:
                rec[f"{grp}_xs_{h}"] = float(x[f"xs_{h}"].mean()) if x[f"xs_{h}"].notna().sum() >= 5 else np.nan
                rec[f"{grp}_xsmed_{h}"] = float(x[f"xs_{h}"].median()) if x[f"xs_{h}"].notna().sum() >= 5 else np.nan
        rec["crash_share"] = rec["n_crash"] / rec["n"] if rec["n"] else np.nan
        top = g[g["turn"].rank(pct=True) > 2.0 / 3.0]            # 거래대금 상위 3분의 1(한국의 시총 하한에 덜 걸리는 쪽)
        for h in H:
            rec[f"d_cr_{h}"] = rec[f"crash_xs_{h}"] - rec[f"rest_xs_{h}"]
            rec[f"d_cm_{h}"] = rec[f"crash_xs_{h}"] - rec[f"mid_xs_{h}"]
            rec[f"dmed_cr_{h}"] = rec[f"crash_xsmed_{h}"] - rec[f"rest_xsmed_{h}"]
            rec[f"m_cr_{h}"] = matched_diff(g, f"xs_{h}", "crash", "rest")
            rec[f"m_cm_{h}"] = matched_diff(g, f"xs_{h}", "crash", "mid")
            a, bb = top.loc[top["group"] == "crash", f"xs_{h}"], top.loc[top["group"] == "rest", f"xs_{h}"]
            rec[f"liq_cr_{h}"] = float(a.mean() - bb.mean()) if a.notna().sum() >= 5 and bb.notna().sum() >= 5 else np.nan
        rows.append(rec)
    out = pd.DataFrame(rows)
    out["sample"] = E.sample_of(out["date"])
    return out


LAG = {60: 2, 120: 5, 250: 11}


def summarize(pdx: pd.DataFrame, mk: str) -> tuple[list[dict], list[dict]]:
    rows, yrs = [], []
    for smp, g in (("disc", pdx[pdx["sample"] == "disc"]), ("hold", pdx[pdx["sample"] == "hold"]), ("all", pdx)):
        for h in H:
            rec = {"market": mk, "sample": smp, "h": h, "n_dates": int(g[f"crash_xs_{h}"].notna().sum()),
                   "n_crash": float(g["n_crash"].mean()), "n_mid": float(g["n_mid"].mean()), "n_rest": float(g["n_rest"].mean())}
            for grp in GROUPS:
                rec[f"{grp}_xs"] = float(g[f"{grp}_xs_{h}"].mean())
                rec[f"{grp}_xsmed"] = float(g[f"{grp}_xsmed_{h}"].mean())
            for key in ("d_cr", "d_cm", "dmed_cr", "m_cr", "m_cm", "liq_cr"):
                s = E.summarize(g[f"{key}_{h}"].to_numpy(float), LAG[h])
                rec.update({key: s["mean"], f"{key}_t": s["t_nw"], f"{key}_lo": s["lo"], f"{key}_hi": s["hi"], f"{key}_pos": s["share_pos"]})
            rows.append(rec)
    y = pdx.assign(year=pd.to_datetime(pdx["date"]).dt.year)
    for yr, g in y.groupby("year"):
        for h in H:
            if g[f"crash_xs_{h}"].notna().any():
                yrs.append({"market": mk, "year": int(yr), "h": h, "n_dates": int(g[f"crash_xs_{h}"].notna().sum()),
                            "crash_xs": float(g[f"crash_xs_{h}"].mean()), "mid_xs": float(g[f"mid_xs_{h}"].mean()),
                            "rest_xs": float(g[f"rest_xs_{h}"].mean()), "d_cr": float(g[f"d_cr_{h}"].mean()),
                            "m_cr": float(g[f"m_cr_{h}"].mean()), "crash_share": float(g["crash_share"].mean())})
    return rows, yrs


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", required=True, help="운영 screener.db (읽기 전용으로 tickers 표만 읽는다)")
    ap.add_argument("--markets", nargs="+", default=list(E.MKS))
    args = ap.parse_args()
    srows, yrows, meta = [], [], {}
    for mk in args.markets:
        t0 = time.time()
        df, used = build(mk, args.db)
        pdx = per_date(df)
        pdx.round(5).to_csv(E.EXP / f"entry_premise_dates_{mk}.csv", index=False)
        a, b = summarize(pdx, mk)
        srows += a
        yrows += b
        meta[mk] = {**used, "dates": int(pdx["date"].nunique()), "ended_rows_share": float(df["ended"].mean()),
                    "delisted_file_rows_share": float(df["delisted_file"].mean()),
                    "group_share": df["group"].value_counts(normalize=True).round(4).to_dict()}
        df[["ticker", "date", "dd", "group", "turn", "vol250"]].to_parquet(E.OUT / f"premise_{mk}.parquet", index=False)
        print(f"[{mk}] {meta[mk]} · {time.time() - t0:.0f}s", flush=True)
    s = pd.DataFrame(srows)
    s.round(5).to_csv(E.EXP / "entry_premise_summary.csv", index=False)
    pd.DataFrame(yrows).round(5).to_csv(E.EXP / "entry_premise_years.csv", index=False)
    (E.EXP / "entry_premise_meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    pd.set_option("display.width", 250)
    pd.set_option("display.max_columns", 60)
    print(s[["market", "sample", "h", "n_dates", "n_crash", "n_mid", "n_rest", "crash_xs", "mid_xs", "rest_xs", "d_cr", "d_cr_t",
             "d_cr_lo", "d_cr_hi", "m_cr", "m_cr_lo", "m_cr_hi", "d_cm", "d_cm_lo", "d_cm_hi", "dmed_cr", "liq_cr"]].round(3).to_string(index=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
