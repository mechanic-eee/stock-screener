#!/usr/bin/env python3
"""audit_16_text_claims.py — 보고서 본문에 글로 적힌 숫자를 저장된 표·곡선에서 다시 센다(옮겨 적다 틀린 곳 찾기).
재진입(같은 종목을 다시 산 것)이 순위 계좌와 무작위 계좌에서 얼마나 다른지도 센다.
출력: exports/audit_text_claims.json
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass
import audit_replay as A  # noqa: E402

EXP = A.EXP
out: dict = {}
aud = pd.read_csv(EXP / "tmsim_audit_dates.csv")
for mk in ("KR", "US"):
    tr = pd.read_csv(EXP / f"tmsim_trades_{mk}.csv", dtype={"ticker": str})
    eq = pd.read_csv(EXP / f"tmsim_equity_{mk}.csv")
    sg = pd.read_csv(EXP / f"tmsim_signals_{mk}.csv")
    closed = tr[tr["kind"] != "open"]
    stops = tr[tr["kind"] == "stop"]
    tr = tr.sort_values(["signal", "entry_date"]).reset_index(drop=True)
    re = tr[tr.duplicated("ticker", keep="first")]
    b0 = eq["B0"].to_numpy(dtype=float)
    peak_i, trough_i = int(np.argmax(b0)), int(np.argmin(b0[int(np.argmax(b0)):]) + np.argmax(b0))
    rec = {"positions": int(len(tr)), "closed": int(len(closed)), "stopped": int(len(stops)), "time": int((tr["kind"] == "time").sum()),
           "open": int((tr["kind"] == "open").sum()), "stop_share_of_closed": float(len(stops) / len(closed)),
           "mean_ret_all": float(tr["ret"].mean()), "median_ret_all": float(tr["ret"].median()), "mean_ret_stopped": float(stops["ret"].mean()),
           "top4_ret": [float(x) for x in tr["ret"].nlargest(5)], "reentries": int(len(re)), "reentries_stopped": int((re["kind"] == "stop").sum()),
           "equity_peak": [eq["date"].iloc[peak_i], float(b0[peak_i])], "equity_trough_after_peak": [eq["date"].iloc[trough_i], float(b0[trough_i])],
           "equity_end": float(b0[-1]), "days_with_position": float((eq["B0_invested"] > 1e-9).mean()), "invested_mean": float(eq["B0_invested"].mean()),
           "signal_days": int(len(sg)), "regime_blocked": int((sg["why"] == "regime").sum()), "heat_stopped": int((sg["why"] == "heat").sum()),
           "heat_stopped_bought_none": int(((sg["why"] == "heat") & (sg["bought"] == 0)).sum()), "days_bought": int((sg["bought"] > 0).sum()),
           "heat_mean_when_holding": float(sg.loc[sg["n_hold"] > 0, "heat"].mean()),
           "pool_mean": float(aud.loc[aud["market"] == mk, "n_pool"].mean()), "pool_min": int(aud.loc[aud["market"] == mk, "n_pool"].min()),
           "pool_by_year": {int(y): float(v) for y, v in aud[aud["market"] == mk].assign(y=pd.to_datetime(aud.loc[aud["market"] == mk, "date"]).dt.year).groupby("y")["n_pool"].mean().items()},
           "months_pool_le_30": int((aud.loc[aud["market"] == mk, "n_pool"] <= 30).sum())}
    if mk == "US":
        e = tr[pd.to_datetime(tr["entry_date"]).dt.year <= 2020].nlargest(6, "ret")[["signal", "ticker", "ret"]]
        rec["big_winners_2017_2020"] = e.round(3).values.tolist()
    # 무작위 계좌의 재진입
    W = A.World(mk, EXP / "exit_ohlc_cache" / "tmsim_shipped")
    rr, rs, npos = [], [], []
    for seed in range(300):
        t = pd.DataFrame(W.run(A.Rules("B0"), W.random(seed))["trades"])
        d = t[t.duplicated("ticker", keep="first")]
        rr.append(len(d))
        npos.append(len(t))
        rs.append(float((d["kind"] == "stop").mean()) if len(d) else np.nan)
    rec["random_reentries_mean"] = float(np.mean(rr))
    rec["random_positions_mean"] = float(np.mean(npos))
    rec["random_reentry_share"] = float(np.sum(rr) / np.sum(npos))
    rec["ranked_reentry_share"] = float(len(re) / len(tr))
    # 순위 상위 목록이 달마다 얼마나 그대로인가
    keep = [len({c.ticker for c in a} & {c.ticker for c in b}) / max(1, len(b)) for a, b in zip(W.top[:-1], W.top[1:])]
    rec["top15_month_to_month_overlap"] = float(np.mean(keep))
    out[mk] = rec
    print(f"===== {mk}\n" + json.dumps(rec, ensure_ascii=False, indent=1))
(EXP / "audit_text_claims.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
