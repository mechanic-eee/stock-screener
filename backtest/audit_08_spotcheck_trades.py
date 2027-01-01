#!/usr/bin/env python3
"""audit_08_spotcheck_trades.py — B0 거래 전부(한국 38 · 미국 88)를 **독립 원천의 시세로 한 건씩 다시 재생**한다.

독립 원천: KR = 공개 일봉 페이지를 오늘 다시 받은 것(수정주가), US = Yahoo(수정 전 OHLC × 수정종가 비율).
건마다: 신호 봉의 ATR(14, Wilder) → 손절가 = 진입 시가 − 2.5 × ATR → 종가 ≤ 손절가인 첫 봉 → 다음 봉 시가 매도.
시뮬레이션이 적은 진입일·진입가·청산일·청산가·사유·수익률과 견준다. 단위(분할·배당 수정)가 다르면 수익률로 견준다.
출력: exports/audit_spotcheck_trades.csv, exports/audit_spotcheck_summary.json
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
RAW = EXP / "exit_ohlc_cache" / "audit_raw"
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass
pd.set_option("display.width", 260)
pd.set_option("display.max_columns", 40)
pd.set_option("display.max_rows", 300)


def load(mk: str, t: str) -> pd.DataFrame | None:
    fp = RAW / f"{mk.lower()}_{t}.parquet"
    if not fp.exists():
        return None
    d = pd.read_parquet(fp)
    if d.empty:
        return None
    d["date"] = pd.to_datetime(d["date"])
    d = d.sort_values("date").reset_index(drop=True)
    if mk == "US":
        f = (d["adj_close"] / d["close"]).to_numpy(dtype=float)
        for c in ("open", "high", "low", "close"):
            d[c] = d[c].to_numpy(dtype=float) * f
    d = d[(d["open"] > 0) & (d["high"] > 0) & (d["low"] > 0) & (d["close"] > 0)].reset_index(drop=True)      # 거래 없는 날(시가 0) 제외
    return d


rows = []
for mk in ("KR", "US"):
    tr = pd.read_csv(EXP / f"audit_replay_trades_{mk}.csv", dtype={"ticker": str})       # 내 재생(= 저쪽과 같은 거래) + 손절가·ATR
    for r in tr.itertuples():
        d = load(mk, r.ticker)
        rec = {"market": mk, "signal": r.signal, "ticker": r.ticker, "kind_sim": r.kind, "entry_date": r.entry_date, "exit_date_sim": r.exit_date,
               "entry_sim": r.entry, "exit_sim": r.exit, "ret1_sim": r.exit / r.entry - 1.0, "stop_pct_sim": (r.entry - r.stop) / r.entry * 100.0}
        if d is None:
            rec["note"] = "no independent data"
            rows.append(rec)
            continue
        dates = d["date"].to_numpy(dtype="datetime64[ns]")
        T = np.datetime64(pd.Timestamp(r.signal))
        si = int(np.searchsorted(dates, T, side="right")) - 1
        ei = int(np.searchsorted(dates, np.datetime64(pd.Timestamp(r.entry_date)), side="left"))
        if si < 20 or ei >= len(d) or dates[ei] != np.datetime64(pd.Timestamp(r.entry_date)):
            rec["note"] = f"entry bar missing in independent data (si={si})"
            rows.append(rec)
            continue
        atr = A.wilder_atr(d["high"].to_numpy(dtype=float), d["low"].to_numpy(dtype=float), d["close"].to_numpy(dtype=float), 14)
        entry = float(d["open"].iloc[ei])
        stop = entry - 2.5 * float(atr[si])
        xi = int(np.searchsorted(dates, np.datetime64(pd.Timestamp(r.exit_date)), side="right")) - 1     # 시뮬레이션 청산일까지의 마지막 봉
        c = d["close"].to_numpy(dtype=float)
        hit = np.flatnonzero(c[ei:xi + 1] <= stop)
        if len(hit) and ei + hit[0] + 1 < len(d) and dates[ei + hit[0] + 1] <= np.datetime64(pd.Timestamp(r.exit_date)):
            xb = ei + int(hit[0]) + 1
            kind, exit_px, exit_date = "stop", float(d["open"].iloc[xb]), pd.Timestamp(dates[xb])
        else:
            kind, exit_px, exit_date = ("time" if r.kind != "open" else "open"), float(c[xi]), pd.Timestamp(dates[xi])
        rec.update(signal_bar_ind=str(pd.Timestamp(dates[si]).date()), next_bar_is_entry=bool(ei == si + 1), entry_ind=entry,
                   entry_ratio=r.entry / entry, stop_pct_ind=(entry - stop) / entry * 100.0, kind_ind=kind, exit_date_ind=str(exit_date.date()),
                   exit_ind=exit_px, ret1_ind=exit_px / entry - 1.0,
                   vol_entry_ind=float(d["volume"].iloc[ei]), note="")
        rows.append(rec)

df = pd.DataFrame(rows)
df["ret_diff"] = df["ret1_sim"] - df["ret1_ind"]
df["stop_pct_diff"] = df["stop_pct_sim"] - df["stop_pct_ind"]
df["same_kind"] = df["kind_sim"].replace({"delist": "time"}) == df["kind_ind"]
df["same_exit_date"] = df["exit_date_sim"] == df["exit_date_ind"]
df.round(6).to_csv(EXP / "audit_spotcheck_trades.csv", index=False)
summ = {}
for mk, g in df.groupby("market"):
    ok = g[g["note"] == ""]
    s = {"trades": int(len(g)), "checked": int(len(ok)), "not_checked": g.loc[g["note"] != "", ["ticker", "signal", "note"]].values.tolist(),
         "signal_bar_followed_by_entry_bar": int(ok["next_bar_is_entry"].sum()),
         "same_exit_kind": int(ok["same_kind"].sum()), "same_exit_date": int(ok["same_exit_date"].sum()),
         "ret_abs_diff_median": float(ok["ret_diff"].abs().median()), "ret_abs_diff_max": float(ok["ret_diff"].abs().max()),
         "ret_diff_gt_1pct": int((ok["ret_diff"].abs() > 0.01).sum()),
         "stop_pct_abs_diff_median": float(ok["stop_pct_diff"].abs().median()), "stop_pct_abs_diff_max": float(ok["stop_pct_diff"].abs().max()),
         "entry_price_ratio_not_1": int(((ok["entry_ratio"] - 1).abs() > 0.005).sum()),
         "entry_on_zero_volume_bar": int((ok["vol_entry_ind"] == 0).sum()),
         "mean_ret_sim": float(ok["ret1_sim"].mean()), "mean_ret_ind": float(ok["ret1_ind"].mean())}
    summ[mk] = s
    print(f"===== {mk}: " + json.dumps(s, ensure_ascii=False))
    bad = ok[(~ok["same_kind"]) | (~ok["same_exit_date"]) | (ok["ret_diff"].abs() > 0.01) | (ok["stop_pct_diff"].abs() > 0.5)]
    if len(bad):
        print(bad[["signal", "ticker", "kind_sim", "kind_ind", "exit_date_sim", "exit_date_ind", "entry_ratio", "ret1_sim", "ret1_ind",
                   "stop_pct_sim", "stop_pct_ind"]].round(4).to_string())
(EXP / "audit_spotcheck_summary.json").write_text(json.dumps(summ, ensure_ascii=False, indent=1), encoding="utf-8")
