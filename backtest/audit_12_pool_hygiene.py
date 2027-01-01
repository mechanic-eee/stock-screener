#!/usr/bin/env python3
"""audit_12_pool_hygiene.py — 후보 풀의 자료 위생: 상폐 종목이 후보에 들어오는가, 상폐·거래정지가 어떻게 평가되는가,
거래량 0인 봉에서 체결되는가, 보유 중 시세 공백. 읽기만 한다.

출력: exports/audit_pool_hygiene.json, exports/audit_delist_paths.csv
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import audit_replay as A  # noqa: E402

EXP = A.EXP
TM = EXP / "exit_ohlc_cache" / "tmsim_shipped"
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass
pd.set_option("display.width", 250)
pd.set_option("display.max_rows", 300)
pd.set_option("display.max_columns", 40)

out: dict = {}
paths_all = []
for mk in ("KR", "US"):
    W = A.World(mk, TM)
    p = W.panel.copy()
    f4 = p[[f"_score_{k}" for k in A.FUND4]].notna().all(axis=1)
    rec: dict = {}
    # ---- 1. 상폐·끊긴 종목이 재무 게이트에서 얼마나 빠지는가
    grp = p.assign(fund4=f4, any_fund=p["fund_available"].astype(bool))
    for col in ("delisted_file", "ended"):
        g = grp.groupby(col).agg(rows=("ticker", "size"), tickers=("ticker", "nunique"), fund_available=("any_fund", "mean"), fund4=("fund4", "mean"))
        rec[f"fund_coverage_by_{col}"] = {str(k): {kk: (float(vv) if kk in ("fund_available", "fund4") else int(vv)) for kk, vv in v.items()} for k, v in g.to_dict(orient="index").items()}
    if mk == "KR":
        cmap = json.loads((A.ROOT / "data" / "dart_corp_map.json").read_text(encoding="utf-8"))
        tk = p.drop_duplicates("ticker")
        rec["corp_code_in_map"] = {"delisted_file": float(tk.loc[tk["delisted_file"], "ticker"].isin(cmap.keys()).mean()),
                                   "ended_not_delisted_file": float(tk.loc[tk["ended"] & ~tk["delisted_file"], "ticker"].isin(cmap.keys()).mean()) if (tk["ended"] & ~tk["delisted_file"]).any() else None,
                                   "listed": float(tk.loc[~tk["delisted_file"] & ~tk["ended"], "ticker"].isin(cmap.keys()).mean()),
                                   "n_delisted_file_tickers": int(tk["delisted_file"].sum()), "n_ended_tickers": int(tk["ended"].sum())}
    # ---- 2. 풀 후보 하나하나의 경로(재투자 없이): 사유와 수익
    cs = A.COST[mk]
    rows = []
    flag = p.set_index(["ticker", "date"])[["delisted_file", "ended"]]
    vol = pd.read_parquet(TM / f"ohlc_{mk}.parquet", columns=["ticker", "date", "volume", "kind"])
    vol["date"] = pd.to_datetime(vol["date"])
    vol = vol[vol["kind"] != "halt"]
    vol_by = {t: g["volume"].to_numpy(dtype=float) for t, g in vol.sort_values(["ticker", "date"]).groupby("ticker", sort=False)}
    for k, (T, cp, pool) in enumerate(zip(W.months, W.cp, W.pool)):
        hz = cp + A.HOLD_DAYS
        for c in pool:
            st = W.stocks[c.ticker]
            last = int(st.pos_of_day[min(hz, W.nd - 1)])
            entry = float(st.o[c.ei])
            stop = entry - A.STOP_MULT * c.atr
            cl = st.c[c.ei:last + 1]
            hit = np.flatnonzero(cl <= stop) if stop > 0 else np.array([], dtype=int)
            trig = int(hit[0]) if len(hit) else -1
            gone = (last == len(st.dates) - 1) and (st.dates[-1] < W.end_guard)
            if 0 <= trig < len(cl) - 1:
                kind, xb, px = "stop", c.ei + trig + 1, float(st.o[c.ei + trig + 1])
            else:
                xb, px = last, float(st.c[last])
                kind = "delist" if gone else ("time" if hz <= W.nd - 1 else "open")
            d = st.dates[c.ei:xb + 1]
            gaps = np.diff(d).astype("timedelta64[D]").astype(int) if len(d) > 1 else np.array([0])
            fl = flag.loc[(c.ticker, T)]
            v = vol_by[c.ticker]
            rows.append({"market": mk, "signal": T, "ticker": c.ticker, "rank": c.rank, "top15": c.rank <= A.TOP_N, "kind": kind, "ret": px / entry - 1.0,
                         "bars_held": xb - c.ei, "max_gap_days": int(gaps.max()) if len(gaps) else 0,
                         "delisted_file": bool(fl["delisted_file"]), "ended": bool(fl["ended"]),
                         "entry_vol0": bool(v[c.ei] == 0), "exit_vol0": bool(v[xb] == 0),
                         "gap_down_at_stop": (px / stop - 1.0) if kind == "stop" else np.nan})
    df = pd.DataFrame(rows)
    paths_all.append(df)
    rec["pool_paths"] = int(len(df))
    rec["pool_unique_tickers"] = int(df["ticker"].nunique())
    rec["pool_share_delisted_file"] = float(df["delisted_file"].mean())
    rec["pool_share_ended"] = float(df["ended"].mean())
    for name, g in (("pool", df), ("top15", df[df["top15"]])):
        kinds = g["kind"].value_counts().to_dict()
        closed = g[g["kind"] != "open"]
        rec[name] = {"n": int(len(g)), "kinds": {k2: int(v2) for k2, v2 in kinds.items()}, "stop_share_of_closed": float((closed["kind"] == "stop").mean()),
                     "mean_ret": float(g["ret"].mean()), "median_ret": float(g["ret"].median()),
                     "entry_on_zero_volume_bar": int(g["entry_vol0"].sum()), "exit_on_zero_volume_bar": int(g["exit_vol0"].sum()),
                     "paths_with_gap_over_10_days": int((g["max_gap_days"] > 10).sum()), "paths_with_gap_over_30_days": int((g["max_gap_days"] > 30).sum()),
                     "stop_fill_vs_stop_level_mean": float(g["gap_down_at_stop"].mean()), "stop_fill_worse_than_5pct_below_stop": float((g["gap_down_at_stop"] < -0.05).mean())}
    dl = df[df["kind"] == "delist"]
    rec["delist_exits"] = {"n": int(len(dl)), "unique_tickers": int(dl["ticker"].nunique()), "mean_ret": float(dl["ret"].mean()) if len(dl) else None,
                           "median_ret": float(dl["ret"].median()) if len(dl) else None, "share_ret_below_-50pct": float((dl["ret"] < -0.5).mean()) if len(dl) else None,
                           "share_ret_positive": float((dl["ret"] > 0).mean()) if len(dl) else None}
    gp = df[df["max_gap_days"] > 30]
    rec["long_gap_paths"] = {"n": int(len(gp)), "kinds": gp["kind"].value_counts().to_dict(), "mean_ret": float(gp["ret"].mean()) if len(gp) else None}
    # 상폐 파일 종목이 풀에 들어온 경우의 성과
    dd = df[df["delisted_file"] | df["ended"]]
    rec["paths_of_names_that_later_vanished"] = {"n": int(len(dd)), "kinds": dd["kind"].value_counts().to_dict(), "mean_ret": float(dd["ret"].mean()) if len(dd) else None,
                                                 "median_ret": float(dd["ret"].median()) if len(dd) else None}
    out[mk] = rec
    print(f"===== {mk}\n" + json.dumps(rec, ensure_ascii=False, indent=1, default=float))
    if len(dl):
        print(dl.sort_values("ret").head(25).to_string())
allp = pd.concat(paths_all, ignore_index=True)
allp[(allp["kind"] == "delist") | (allp["max_gap_days"] > 30)].round(5).to_csv(EXP / "audit_delist_paths.csv", index=False)
(EXP / "audit_pool_hygiene.json").write_text(json.dumps(out, ensure_ascii=False, indent=1, default=float), encoding="utf-8")
