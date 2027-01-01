#!/usr/bin/env python3
"""premise_by_year.py — 전제 검증(한국 1부): 해마다 같은 방향이었나(사전 등록에 없던 나눔 — 보고서에 그렇게 적는다). 네트워크 없음.

  python backtest/premise_by_year.py --data <큰 자료 폴더>      # premise_q1.py · premise_targets.py 뒤에

1. 무작위 계좌(시드 평균)의 달력 연도별 수익: 모집단별, 줄별. premise_q1.py 가 저장한 일별 평균 곡선에서 낸다.
2. 신호 연도별 코호트: 풀의 250거래일 수익(동일가중)과 포지션 평균 R — 신호일 평균 → 달 단위 → 연도 평균.

출력: exports/premise_by_year.csv
"""
from __future__ import annotations

import argparse

import numpy as np
import pandas as pd

import premise_lib as PL

US = ["U50", "U30", "U10", "U0", "NC", "UALL"]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=None)
    args = ap.parse_args()
    data = PL.data_dir(args.data)
    rows = []
    for line in PL.LINES:
        z = np.load(data / "kr_panel" / "q1" / f"{line}.npz")
        dates = pd.DatetimeIndex(z["dates"].astype("datetime64[ns]"))[1:]
        for u in US + ["IDX"]:
            r = pd.Series(z["idx_r"] if u == "IDX" else z[f"ac_{u}_mean"], index=dates)
            for y, v in r.groupby(r.index.year).sum().items():
                rows.append({"kind": "무작위 계좌(시드 평균)의 그 해 수익", "line": line, "year": int(y), "universe": u, "value": float(np.expm1(v)),
                             "n": int((r.index.year == y).sum())})
    fs = []
    for line in PL.LINES:
        f = PL.load_feat(data, line, with_fund=False, with_tgt=True)
        f = f[f["gate"]].copy()
        f["line"] = line
        fs.append(f[["line", "date", "dd", "c2c_250", "idx_250", "op_R", "p_stop_2.5", "p_complete"]])
    F = pd.concat(fs, ignore_index=True)
    F["month"] = PL.month_key(F["date"])
    F["year"] = F["date"].dt.year
    dd = F["dd"].to_numpy()
    for col, lab, need_complete in (("c2c_250", "신호 연도별 250거래일 수익(풀, 동일가중)", False), ("op_R", "신호 연도별 평균 R(손절 둠)", True),
                                    ("p_stop_2.5", "신호 연도별 250거래일 안 손절", True)):
        base = np.isfinite(F[col].to_numpy(dtype=float)) & ((F["p_complete"].to_numpy() == 1.0) if need_complete else True)
        lv = {}
        for u in US:
            g = F[base & PL.universe_mask(dd, u)].groupby(["line", "date"])[col].mean().reset_index()
            g["month"], g["year"] = PL.month_key(g["date"]), g["date"].dt.year
            lv[u] = g.groupby(["year", "month"])[col].mean()
            for y, v in lv[u].groupby(level=0):
                rows.append({"kind": lab, "line": "all", "year": int(y), "universe": u, "value": float(v.mean()), "n": int(len(v))})
        d = (lv["NC"] - lv["U50"]).dropna()
        for y, v in d.groupby(level=0):
            rows.append({"kind": lab, "line": "all", "year": int(y), "universe": "NC − U50", "value": float(v.mean()), "n": int(len(v)),
                         "share_pos": float((v > 0).mean())})
        if col == "c2c_250":
            g = F[base].groupby(["line", "date"])["idx_250"].first().reset_index()
            g["month"], g["year"] = PL.month_key(g["date"]), g["date"].dt.year
            for y, v in g.groupby(["year", "month"])["idx_250"].mean().groupby(level=0):
                rows.append({"kind": lab, "line": "all", "year": int(y), "universe": "IDX", "value": float(v.mean()), "n": int(len(v))})
    out = pd.DataFrame(rows)
    out.round(5).to_csv(PL.EXP / "premise_by_year.csv", index=False)
    pd.set_option("display.width", 220)
    a = out[out["kind"].str.startswith("무작위")]
    print((a.pivot_table(index=["line", "year"], columns="universe", values="value") * 100).round(1)[["IDX", "UALL", "U50", "U30", "NC"]].to_string())
    for k in out["kind"].unique():
        if k.startswith("무작위"):
            continue
        b = out[out["kind"] == k]
        print(k)
        print(b.pivot_table(index="year", columns="universe", values="value").round(3).to_string())
        print(b[b["universe"] == "NC − U50"][["year", "value", "n", "share_pos"]].round(3).to_string(index=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
