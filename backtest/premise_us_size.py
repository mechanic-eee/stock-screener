#!/usr/bin/env python3
"""premise_us_size.py — 전제 검증(미국) 규모 통제: 거래대금 3등분 안에서 Q1을 다시 낸다. 사전 등록 §5 "규모 통제". 네트워크 없음.

  python backtest/premise_us_size.py --data <큰 자료 폴더> [--gates G1 G2] [--lines me d08 d15 d22] [--seeds 1000]

신호일마다 그 게이트를 통과한 전 종목(UALL 풀)을 20봉 중앙 거래대금으로 3등분(T1 = 작은 쪽, T3 = 큰 쪽)하고, 그 안에서
  · 코호트: 신호일 종가 → 250 시장 거래일 뒤 종가의 평균·중앙값, 운영 출구의 평균 R — U50·U30·NC, 그리고 각 − U50.
  · 무작위 계좌 --seeds 개(운영 규칙 전체) — U50·U30·NC, 그리고 각 − U50 의 차이 D(전체·앞·뒤·2020년).

출력: exports/premise_us_size_accounts.csv · premise_us_size_contrasts.csv · premise_us_size_cohorts.csv
"""
from __future__ import annotations

import argparse
import time

import numpy as np
import pandas as pd

import premise_us_lib as PL
from premise_us_q1 import GATE_COL, merge_out

US = ["U50", "U30", "NC"]
TN = {0: "T1_small", 1: "T2_mid", 2: "T3_large"}


def terciles(f: pd.DataFrame, gate: np.ndarray, col: str = "turnover20") -> np.ndarray:
    t = np.full(len(f), -1, dtype=int)
    g = f[gate & f[col].notna().to_numpy()]
    r = g.groupby("k")[col].rank(method="first")
    n = g.groupby("k")[col].transform("size")
    t[g.index.to_numpy()] = np.minimum(2, ((r - 1) * 3 // n).astype(int).to_numpy())
    return t


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=None)
    ap.add_argument("--gates", nargs="+", default=["G1", "G2"])
    ap.add_argument("--lines", nargs="+", default=list(PL.LINES))
    ap.add_argument("--seeds", type=int, default=1000)
    ap.add_argument("--by", default="turnover20", help="3등분에 쓰는 열(기본: 20봉 중앙 거래대금)")
    ap.add_argument("--tag", default="")
    args = ap.parse_args()
    import attr_lib as AL

    data = PL.data_dir(args.data)
    allb, series = PL.load_series(data)
    del allb
    M = PL.make_market(series)
    t0 = time.time()
    for line in args.lines:
        f = PL.load_feat(data, line, with_tgt=True).reset_index(drop=True)
        if args.by != "turnover20":
            extra = pd.read_parquet(data / "us_panel" / f"mcap_{line}.parquet")
            f = f.merge(extra[["ticker", "date", args.by]], on=["ticker", "date"], how="left")
        M.set_line(line)
        M._paths = PL.BoundedDict(150_000)
        dd = f["dd"].to_numpy()
        acct, ct, coh = [], [], []
        for gate in args.gates:
            g = f[GATE_COL[gate]].to_numpy()
            ter = terciles(f, g, args.by)
            f["_ter"] = ter
            for t in (0, 1, 2):
                res, summ, per = {}, {}, {}
                for u in US:
                    mask = g & (ter == t) & PL.universe_mask(dd, u)
                    pools = PL.pools_by_date(f, mask, len(M.dates))
                    res[u] = PL.run_accounts(M, pools, args.seeds)
                    summ[u] = PL.acct_summary(M, res[u])
                    sz = [len(p) for p in pools]
                    acct.append({"line": line, "gate": gate, "by": args.by, "tercile": TN[t], "universe": u, "seeds": args.seeds, "pool_mean": float(np.mean(sz)),
                                 "pool_min": int(min(sz)), "small_pool_dates": int(sum(1 for x in sz if x < PL.SMALL_POOL)),
                                 "turnover_median_musd": float(f.loc[mask, "turnover20"].median() / 1e6),
                                 **{k: v for k, v in summ[u].items() if not k.startswith("_")}})
                    x = f[mask]
                    a = x.groupby("date").agg(mean=("c2c_250", "mean"), med=("c2c_250", "median"), idx=("idx_250", "mean"), n=("c2c_250", "count"))
                    y = x[x["complete"]].groupby("date").agg(R=("R_stop", "mean"), stop=("stop", "mean"))
                    per[u] = a[a["n"] > 0].join(y, how="left")
                for u in US:
                    pm = PL.period_of_dates(per[u].index)
                    for pn, m in pm.items():
                        z = per[u][m]
                        if len(z):
                            coh.append({"line": line, "gate": gate, "by": args.by, "tercile": TN[t], "universe": u, "period": pn, "dates": int(len(z)),
                                        "avg_n": float(z["n"].mean()), "mean_250": float(z["mean"].mean()), "median_250": float(z["med"].mean()),
                                        "mean_vs_index": float((z["mean"] - z["idx"]).mean()), "R_stop": float(z["R"].mean()), "stop_rate": float(z["stop"].mean())})
                    if u == "U50":
                        continue
                    c = PL.acct_contrast(M, res[u], res["U50"], summ[u], summ["U50"], mdd_seeds=0)
                    j = per[u].join(per["U50"], how="inner", lsuffix="_a", rsuffix="_b")
                    d1 = PL.boot_mean_diff(j["mean_a"].to_numpy(), j["mean_b"].to_numpy(), B=2000)
                    d2 = PL.boot_mean_diff(j["R_a"].to_numpy(), j["R_b"].to_numpy(), B=2000)
                    ct.append({"line": line, "gate": gate, "by": args.by, "tercile": TN[t], "a": u, "b": "U50", **c, "coh_d_mean_250": d1["d"],
                               "coh_lo": d1["lo"], "coh_hi": d1["hi"], "coh_share_dates_a_ahead": d1["share_pos"], "coh_d_R": d2["d"], "coh_R_lo": d2["lo"],
                               "coh_R_hi": d2["hi"]})
                print(f"  {line} {gate} {TN[t]}: " + " · ".join(f"{u} {summ[u]['ann_mean'] * 100:+.2f}%" for u in US) + f" · {time.time() - t0:.0f}s", flush=True)
        sfx = args.tag
        merge_out(PL.EXP / f"premise_us_size{sfx}_accounts.csv", pd.DataFrame(acct), ["line"])
        merge_out(PL.EXP / f"premise_us_size{sfx}_contrasts.csv", pd.DataFrame(ct), ["line"])
        merge_out(PL.EXP / f"premise_us_size{sfx}_cohorts.csv", pd.DataFrame(coh), ["line"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
