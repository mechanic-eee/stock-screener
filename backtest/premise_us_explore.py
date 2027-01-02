#!/usr/bin/env python3
"""premise_us_explore.py — 전제 검증(미국) **탐색**(사전 등록 §8). 확정 분석과 분리해 보고한다. 권고의 근거가 아니다. 네트워크 없음.

  python backtest/premise_us_explore.py --data <큰 자료 폴더> [--what rank bins]

  rank  재무 없이 가격만으로 만든 순위 4개 × 모집단 4개(U50·U30·NC·UALL) × 줄 4개 = 계좌 64개.
        ① 12-1 모멘텀(큰 순) ② 낮은 변동성(운영 ATR% 작은 순) ③ 52주 고가 근접(큰 순) ④ 6개월 수익(큰 순).
        가격 게이트(G1) 풀 안에서 상위 15를 운영 규칙으로 돌리고, 같은 풀의 무작위 계좌(premise_us_q1.py 가 저장한 1,000개) 속 자리를 잰다.
  bins  하락률을 더 잘게 나눈 8구간의 코호트 수익(250거래일)과 운영 출구의 평균 R — G1 풀, 네 줄을 합쳐 달 단위.

출력: exports/premise_us_explore_rankings.csv · premise_us_explore_ddbins.csv
"""
from __future__ import annotations

import argparse
import time

import numpy as np
import pandas as pd

import premise_us_lib as PL

RANKS = {"mom_12_1": ("mom_12_1", False), "low_vol": ("atr_pct", True), "hi52": ("hi52", False), "ret_6m": ("ret_6m", False)}
US = ["U50", "U30", "NC", "UALL"]
BINS = [(-np.inf, 10), (10, 20), (20, 30), (30, 40), (40, 50), (50, 65), (65, 80), (80, np.inf)]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=None)
    ap.add_argument("--what", nargs="+", default=["rank", "bins"])
    args = ap.parse_args()
    import attr_lib as AL
    import tmsim_core as C

    data = PL.data_dir(args.data)
    t0 = time.time()
    if "bins" in args.what:
        parts = []
        for line in PL.LINES:
            f = PL.load_feat(data, line, with_tgt=True)
            g = f[f["gate"]]
            for lo, hi in BINS:
                x = g[(g["dd"] >= lo) & (g["dd"] < hi)]
                a = x.groupby("date").agg(mean=("c2c_250", "mean"), med=("c2c_250", "median"), idx=("idx_250", "mean"), n=("c2c_250", "count"))
                y = x[x["complete"]].groupby("date").agg(R_stop=("R_stop", "mean"), R_hold=("R_hold", "mean"), stop=("stop", "mean"))
                a = a[a["n"] > 0].join(y, how="left")
                a["bin"] = f"{'<' if lo == -np.inf else ''}{'' if lo == -np.inf else int(lo)}{'–' if np.isfinite(lo) and np.isfinite(hi) else ''}{int(hi) if np.isfinite(hi) else '+'}"
                a["line"] = line
                a["mkey"] = PL.month_key(a.index)
                parts.append(a.reset_index())
        P = pd.concat(parts, ignore_index=True)
        rows = []
        for b, g in P.groupby("bin", sort=False):
            m = g.groupby("mkey")[["mean", "med", "idx", "n", "R_stop", "R_hold", "stop"]].mean().sort_index()
            pm = PL.period_of_dates(pd.to_datetime(m.index.astype(str), format="%Y%m") + pd.offsets.MonthEnd(0))
            for pn, mask in pm.items():
                x = m[mask]
                bm = AL.boot_mean((x["mean"] - x["idx"]).to_numpy(), B=2000)
                br = AL.boot_mean(x["R_stop"].to_numpy(), B=2000)
                rows.append({"bin": b, "period": pn, "months": int(len(x)), "avg_n": float(x["n"].mean()), "mean_250": float(x["mean"].mean()),
                             "median_250": float(x["med"].mean()), "mean_vs_index": bm["mean"], "mvi_lo": bm["lo"], "mvi_hi": bm["hi"],
                             "median_vs_index": float((x["med"] - x["idx"]).mean()), "R_stop": br["mean"], "R_stop_lo": br["lo"], "R_stop_hi": br["hi"],
                             "R_hold": float(x["R_hold"].mean()), "stop_rate": float(x["stop"].mean())})
        pd.DataFrame(rows).to_csv(PL.EXP / "premise_us_explore_ddbins.csv", index=False)
        s = pd.DataFrame(rows)
        print(s[s["period"].isin(["all", "ex2020"])].round(3).to_string(index=False), flush=True)
    if "rank" in args.what:
        allb, series = PL.load_series(data)
        del allb
        M = PL.make_market(series)
        rows = []
        for line in PL.LINES:
            f = PL.load_feat(data, line).reset_index(drop=True)
            M.set_line(line)
            M._paths = PL.BoundedDict(150_000)
            z = np.load(data / "us_panel" / f"q1b_G1_{line}.npz")
            dd, g = f["dd"].to_numpy(), f["gate"].to_numpy()
            for u in US:
                um = PL.universe_mask(dd, u) & g
                rnd = z[f"ann_{u}"]
                for nm, (col, asc) in RANKS.items():
                    sub = f[um & f[col].notna().to_numpy()]
                    lists = [[] for _ in M.dates]
                    for k, x in sub.groupby("k"):
                        x = x.sort_values([col, "ticker"], ascending=[asc, True]).head(PL.N_PICK)
                        lists[int(k)] = [C.Cand(r.ticker, i + 1, float(getattr(r, col)), int(r.si), int(r.ei), float(r.atr), float(r.atr_pct))
                                         for i, r in enumerate(x.itertuples())]
                    res = M.run_x(AL.B0, PL.list_picks(lists))
                    eq = res["equity"]
                    r = np.diff(np.log(eq))
                    mf, mb = M.front_back()
                    m20 = PL.sub_mask(M.ddates, PL.Y2020[1], PL.Y2020[2])
                    ann = float(r.sum() / M.years)
                    rows.append({"line": line, "universe": u, "ranking": nm, "ann_log": ann, "ann_front": AL.ann(r[mf], M.spy), "ann_back": AL.ann(r[mb], M.spy),
                                 "ann_2020": AL.ann(r[m20], M.spy), "ann_ex2020": AL.ann(r[~m20], M.spy), "mdd": AL.mdd_of(r), "n_pos": res["n_pos"],
                                 "stop_share": res["n_stop"] / max(1, res["n_closed"]), "invested": res["invested_mean"], "rnd_mean": float(rnd.mean()),
                                 "rnd_median": float(np.median(rnd)), "pctile": float((rnd < ann).mean()), "d_vs_rnd_mean": ann - float(rnd.mean())})
            print(f"  rank {line} · {time.time() - t0:.0f}s", flush=True)
        R = pd.DataFrame(rows)
        R.to_csv(PL.EXP / "premise_us_explore_rankings.csv", index=False)
        print(R.pivot_table(index=["universe", "ranking"], columns="line", values="pctile").round(2).to_string(), flush=True)
        print(R.pivot_table(index=["universe", "ranking"], columns="line", values="ann_log").mul(100).round(2).to_string(), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
