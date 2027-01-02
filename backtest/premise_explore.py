#!/usr/bin/env python3
"""premise_explore.py — 전제 검증(한국 1부)의 **탐색**(사전 등록 §8). 확정 분석이 아니다.

  python backtest/premise_explore.py --data <큰 자료 폴더> [--seeds 300]

재무 없이 가격만으로 만든 순위를 각 모집단의 풀 안에서 상위 15로 뽑아 운영 계좌 규칙으로 돌린다.
  순위 4가지: 12-1 모멘텀(높은 순) · 낮은 변동성(운영 ATR% 낮은 순) · 52주 고가 근접(높은 순) · 6개월 수익(높은 순)
  모집단 4가지: U50 · U30 · NC · UALL      줄 4개  →  계좌 64개
같은 풀의 무작위 계좌(같은 개수)와 견준다: 자리, 평균과의 차이.

출력: exports/premise_explore_rankings.csv
"""
from __future__ import annotations

import argparse
import time

import numpy as np
import pandas as pd

import premise_lib as PL
from premise_lib import AL

RANKS = {"mom_12_1": ("mom_12_1", False), "low_atr": ("atr_pct", True), "hi52": ("hi52", False), "ret_6m": ("ret_6m", False)}
EU = ("U50", "U30", "NC", "UALL")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=None)
    ap.add_argument("--seeds", type=int, default=300)
    args = ap.parse_args()
    data = PL.data_dir(args.data)
    t0 = time.time()
    _a, series = PL.load_series(data)
    del _a
    M = PL.PMarket(series)
    rows = []
    for line in PL.LINES:
        f = PL.load_feat(data, line, with_fund=False).reset_index(drop=True)
        M.set_line(line)
        nk = len(M.dates)
        dd, gate = f["dd"].to_numpy(), f["gate"].to_numpy()
        mf, mb = M.front_back()
        for u in EU:
            m = gate & PL.universe_mask(dd, u)
            pools = PL.pools_by_date(f, m, nk)
            res = PL.run_accounts(M, pools, args.seeds)
            sm = PL.acct_summary(M, res)
            rmean = res["A"].mean(axis=0, dtype=np.float64)
            for rn, (col, asc) in RANKS.items():
                top = PL.ranked_lists(f, m, col, nk, ascending=asc)
                r = M.run_x(AL.B0, PL.list_picks(top), detail=True)
                rr = np.diff(np.log(r["equity"]))
                kinds = r["kinds"]
                closed = sum(v for kk, v in kinds.items() if kk != "open")
                c = AL.boot_contrast(rr, rmean, M.boot_mat(), M.spy)
                rows.append({"line": line, "universe": u, "ranking": rn, "ann": AL.ann(rr, M.spy), "cagr": float(np.expm1(AL.ann(rr, M.spy))),
                             "mdd": AL.mdd_of(rr), "ann_front": AL.ann(rr[mf], M.spy), "ann_back": AL.ann(rr[mb], M.spy), "n_pos": r["n_pos"],
                             "stop_share": kinds.get("stop", 0) / closed if closed else np.nan, "invested": float(np.mean(r["invested"])),
                             "rand_mean": sm["ann_mean"], "rand_front": sm["ann_front"], "rand_back": sm["ann_back"], "rand_mdd": sm["mdd_mean"],
                             "place": float((sm["_ann"] < AL.ann(rr, M.spy)).mean()), "d": c["d_ret"], "d_lo": c["d_ret_lo"], "d_hi": c["d_ret_hi"],
                             "idx_ann": AL.ann(np.diff(np.log(M.bench[M.d0:])), M.spy)})
            print(f"  [{line}] {u} · {time.time() - t0:.0f}s", flush=True)
        M._paths.clear()
    pd.DataFrame(rows).round(6).to_csv(PL.EXP / "premise_explore_rankings.csv", index=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
