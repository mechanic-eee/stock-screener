#!/usr/bin/env python3
"""premise_03_counts.py — 사전 등록 전에 보는 **개수**(수익과 무관): 모집단별 종목 수, 이력, 졸업 종목의 수. 네트워크 없음.

  python backtest/premise_03_counts.py --data <큰 자료 폴더>
출력: exports/premise_counts.json
"""
from __future__ import annotations

import argparse
import json

import numpy as np
import pandas as pd

import premise_lib as PL


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=None)
    args = ap.parse_args()
    data = PL.data_dir(args.data)
    out = {}
    for line in PL.LINES:
        f = PL.load_feat(data, line, with_fund=True)
        nk = f["k"].max() + 1
        dd, gate = f["dd"].to_numpy(), f["gate"].to_numpy()
        rec = {"rows": int(len(f)), "dates": int(nk), "tickers": int(f["ticker"].nunique()), "rows_per_date": round(len(f) / nk, 1),
               "eng_ok_share": float(f["eng_ok"].mean()), "atr_gate_pass_share_of_eng": float((f["atr_pct"] <= 8)[f["eng_ok"]].mean()),
               "delisted_rows_share": float((f["status"] == "delisted").mean()),
               "not_in_old_files_rows_share": float((~f["in_old_live"] & ~f["in_old_delisted"]).mean())}
        for u in PL.UNIVERSES:
            m = PL.universe_mask(dd, u)
            n_all = f[m].groupby("k").size().reindex(range(nk), fill_value=0)
            n_g = f[m & gate].groupby("k").size().reindex(range(nk), fill_value=0)
            rec[u] = {"panel_mean": round(float(n_all.mean()), 1), "gated_mean": round(float(n_g.mean()), 1), "gated_min": int(n_g.min()),
                      "gated_small_dates": int((n_g < PL.SMALL_POOL).sum()),
                      "not_in_old_share": round(float((~f.loc[m, "in_old_live"] & ~f.loc[m, "in_old_delisted"]).mean()), 3),
                      "delisted_share": round(float((f.loc[m, "status"] == "delisted").mean()), 4),
                      "atr_pct_median_gated": round(float(f.loc[m & gate, "atr_pct"].median()), 2),
                      "turnover_median_gated_bn": round(float(f.loc[m & gate, "turnover20"].median() / 1e9), 2)}
        # 이력: 신호 연도별 5년 창이 다 찬(1,200봉 이상) 행의 비율
        y = f["date"].dt.year
        rec["hist5_full_share_by_year"] = {int(k): round(float(v), 3) for k, v in (f["hist5_bars"] >= 1200).groupby(y).mean().items()}
        rec["hist5_bars_median_by_year"] = {int(k): float(v) for k, v in f["hist5_bars"].groupby(y).median().items()}
        # 하락률 정의 둘의 교차표(기존 파일에 있던 종목만): 실제 5년 / 기존(2021-04 이후)
        o = f[f["dd_old"].notna()]
        a, b = o["dd"] >= 50, o["dd_old"] >= 50
        rec["dd_vs_dd_old_by_year"] = {int(yy): {"both": int((a & b)[g.index].sum()), "true5y_only": int((a & ~b)[g.index].sum()),
                                                 "old_only": int((~a & b)[g.index].sum()), "neither": int((~a & ~b)[g.index].sum())}
                                       for yy, g in o.groupby(o["date"].dt.year)}
        rec["U50_rows_without_dd_old"] = int(((f["dd"] >= 50) & f["dd_old"].isna()).sum())
        # Q2-lite 집합의 크기
        base = gate & f["q_last"].notna().to_numpy()
        st = f["stale"].to_numpy(dtype=float)
        q2 = {}
        for nm, lo, hi in (("G30", 30.0, 50.0), ("G0", -np.inf, 30.0), ("C50", 50.0, np.inf)):
            um = (dd >= lo) & (dd < hi)
            for tag, m in (("ever_candidate", base & um), ("stale_le1", base & um & (st <= 1)),
                           ("stale_le1_fund4", base & um & (st <= 1) & f["c_fund4"].to_numpy()),
                           ("pool(stale_le1_fund4_no_distress)", base & um & (st <= 1) & f["c_fund4"].to_numpy() & ~f["c_distress"].to_numpy()),
                           ("pool_fresh", base & um & (st == 0) & f["c_fund4"].to_numpy() & ~f["c_distress"].to_numpy())):
                n = f[m].groupby("k").size().reindex(range(nk), fill_value=0)
                q2[f"{nm}:{tag}"] = {"mean": round(float(n.mean()), 1), "min": int(n.min()), "small_dates": int((n < PL.SMALL_POOL).sum()),
                                     "tickers": int(f.loc[m, "ticker"].nunique())}
        rec["q2"] = q2
        # 참고: 기존 방식(Y로 붙인 재무)으로 재무 4신호가 있는 비율 — 모집단별
        rec["f_fund4_share_gated"] = {u: round(float(f.loc[gate & PL.universe_mask(dd, u), "f_fund4"].mean()), 3) for u in PL.UNIVERSES}
        out[line] = rec
    (PL.EXP / "premise_counts.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    me = out["me"]
    print(json.dumps({k: v for k, v in me.items()}, ensure_ascii=False, indent=1))
    for line in ("d08", "d15", "d22"):
        print(line, {u: out[line][u]["gated_mean"] for u in PL.UNIVERSES}, {k: v["mean"] for k, v in out[line]["q2"].items() if "pool" in k})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
