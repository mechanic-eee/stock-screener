#!/usr/bin/env python3
"""premise_explore_bins.py — 전제 검증(한국 1부)의 **탐색** 둘(사전 등록에 없던 것 — 보고서의 탐색 절에 개수와 함께 싣는다).

  python backtest/premise_explore_bins.py --data <큰 자료 폴더>

1. 하락률을 9칸으로 잘게 나눈 곡선: 풀의 포지션(창이 끝난 신호일)에서 칸별 평균 R(손절 둠·없음), 손절 비율, 250거래일 수익의 지수 대비.
2. 모멘텀을 맞춘 비교: 신호일마다 풀을 12-1 모멘텀으로 3등분하고 그 안에서 `NC` − `U50`, `U30` − `U50` (평균 R, 250거래일 수익).
   "덜 빠진 종목"이 그저 "최근에 오른 종목"인지 보려는 것이다.
신호일마다 평균 → 같은 달의 신호일(네 줄)을 평균 → 달 단위 평균과 12개월 블록 범위.

출력: exports/premise_explore_ddbins.csv · premise_explore_momctl.csv
"""
from __future__ import annotations

import argparse

import numpy as np
import pandas as pd

import premise_lib as PL
from premise_lib import AL

EDGES = [-np.inf, 10, 20, 30, 40, 50, 60, 70, 80, np.inf]
LABELS = ["10% 미만", "10 ~ 20%", "20 ~ 30%", "30 ~ 40%", "40 ~ 50%", "50 ~ 60%", "60 ~ 70%", "70 ~ 80%", "80% 이상"]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=None)
    args = ap.parse_args()
    data = PL.data_dir(args.data)
    fs = []
    for line in PL.LINES:
        f = PL.load_feat(data, line, with_fund=False, with_tgt=True)
        f = f[f["gate"] & (f["p_complete"] == 1.0)].copy()
        f["line"] = line
        f["xs250"] = f["c2c_250"] - f["idx_250"]
        f["bin"] = pd.cut(f["dd"], EDGES, labels=LABELS, right=False)
        f["mz"] = -1
        for _k, g in f[f["mom_12_1"].notna()].groupby("k"):
            r = g["mom_12_1"].rank(method="first").to_numpy()
            f.loc[g.index, "mz"] = np.minimum((r - 1) * 3 // len(g), 2).astype(int)
        fs.append(f)
    F = pd.concat(fs, ignore_index=True)
    F["month"] = PL.month_key(F["date"])
    stats = [("op_R", "평균 R(손절 둠)"), ("hold_R", "평균 R(손절 없음)"), ("p_stop_2.5", "250거래일 안 손절"), ("xs250", "250거래일 수익의 지수 대비"),
             ("c2c_250", "250거래일 수익")]
    rows = []
    for per, pm in (("전체", np.ones(len(F), dtype=bool)), ("앞", F["front"].to_numpy()), ("뒤", ~F["front"].to_numpy())):
        x = F[pm]
        for col, lab in stats:
            g = x.groupby(["line", "date", "bin"], observed=True)[col].mean().reset_index()
            g["month"] = PL.month_key(g["date"])
            piv = g.pivot_table(index="month", columns="bin", values=col, aggfunc="mean", observed=True).sort_index()
            n = x.groupby("bin", observed=True).size()
            for b in LABELS:
                if b in piv:
                    rows.append({"period": per, "stat": lab, "bin": b, **AL.boot_mean(piv[b].to_numpy(dtype=float)), "positions": int(n.get(b, 0))})
    pd.DataFrame(rows).round(5).to_csv(PL.EXP / "premise_explore_ddbins.csv", index=False)
    rows = []
    dd = F["dd"].to_numpy()
    for z in range(3):
        for per, pm in (("전체", np.ones(len(F), dtype=bool)), ("앞", F["front"].to_numpy()), ("뒤", ~F["front"].to_numpy())):
            for col, lab in (("op_R", "평균 R(손절 둠)"), ("c2c_250", "250거래일 수익"), ("p_stop_2.5", "250거래일 안 손절")):
                base = pm & (F["mz"].to_numpy() == z)
                lv = {}
                for u in ("U50", "U30", "NC"):
                    g = F[base & PL.universe_mask(dd, u)].groupby(["line", "date"])[col].agg(["mean", "size"]).reset_index()
                    g = g[g["size"] >= 5]
                    g["month"] = PL.month_key(g["date"])
                    lv[u] = g.groupby("month")["mean"].mean()
                for a in ("NC", "U30"):
                    d = (lv[a] - lv["U50"]).dropna().sort_index().to_numpy(dtype=float)
                    rows.append({"mom_tercile": z, "period": per, "stat": lab, "contrast": f"{a} − U50", "a_mean": float(lv[a].mean()),
                                 "b_mean": float(lv["U50"].mean()), **AL.boot_mean(d), "share_pos": float((d > 0).mean()) if len(d) else np.nan})
    pd.DataFrame(rows).round(5).to_csv(PL.EXP / "premise_explore_momctl.csv", index=False)
    pd.set_option("display.width", 220)
    b = pd.read_csv(PL.EXP / "premise_explore_ddbins.csv")
    print(b[b["period"] == "전체"].pivot_table(index="bin", columns="stat", values="mean", sort=False).round(3).to_string())
    m = pd.read_csv(PL.EXP / "premise_explore_momctl.csv")
    print(m[m["period"] == "전체"].round(3).to_string(index=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
