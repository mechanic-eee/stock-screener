#!/usr/bin/env python3
"""audit_24_variants_across_dates.py — 변형 7개의 (변형 − B0) 차이가 진입일(월말·8·15·22일)과 순위의 ATR 정의(종가만·OHLC)를
바꿔도 같은 부호인가. audit_15_midmonth.py 가 만들어 둔 패널을 읽는다(없는 날짜는 건너뛴다). 무작위 계좌는 돌리지 않는다.

  python backtest/audit_24_variants_across_dates.py [--markets KR]
출력: exports/audit_variants_across_dates.csv
"""
from __future__ import annotations

import argparse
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
MID = EXP / "exit_ohlc_cache" / "audit_mid"
pd.set_option("display.width", 250)
pd.set_option("display.max_rows", 200)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--markets", nargs="+", default=["KR"])
    args = ap.parse_args()
    rows = []
    for mk in args.markets:
        W = A.World(mk, EXP / "exit_ohlc_cache" / "tmsim_shipped")
        panels = {"month_end": W.panel.copy()}
        for day in (8, 15, 22):
            fp = MID / f"panel_{mk}_d{day:02d}.parquet"
            if fp.exists():
                panels[f"day{day:02d}"] = pd.read_parquet(fp)
        for pname, panel in panels.items():
            for mode in ("panel", "ohlc"):
                W.recandidate(atr_score=mode, panel=panel)
                dates = W.cal[W.cp[0]:]
                years_td = (len(dates) - 1) / 252.0
                base = W.run(A.VARIANTS[0], W.ranked())
                mb = A.metrics(base["equity"], dates)
                rows.append({"market": mk, "entry": pname, "ranking_atr": "closeonly" if mode == "panel" else "ohlc", "variant": "B0", "cagr": mb["cagr"],
                             "mdd": mb["mdd"], "n_pos": len(base["trades"]), "d_ann_log": 0.0, "d_mdd": 0.0})
                for rules in A.VARIANTS[1:]:
                    r = W.run(rules, W.ranked())
                    m = A.metrics(r["equity"], dates)
                    rows.append({"market": mk, "entry": pname, "ranking_atr": "closeonly" if mode == "panel" else "ohlc", "variant": rules.name, "cagr": m["cagr"],
                                 "mdd": m["mdd"], "n_pos": len(r["trades"]), "d_ann_log": (np.log(r["equity"][-1]) - np.log(base["equity"][-1])) / years_td,
                                 "d_mdd": m["mdd"] - mb["mdd"]})
    df = pd.DataFrame(rows)
    df.round(5).to_csv(EXP / "audit_variants_across_dates.csv", index=False)
    for mk, g in df.groupby("market"):
        print(f"===== {mk}: B0 연 수익")
        print(g[g["variant"] == "B0"].pivot(index="entry", columns="ranking_atr", values="cagr").round(4).to_string())
        v = g[g["variant"] != "B0"]
        print("변형 − B0, 연 로그수익 차이(%p)")
        print((v.pivot_table(index="variant", columns=["entry", "ranking_atr"], values="d_ann_log") * 100).round(1).to_string())
        print("변형 − B0, 최대 낙폭 차이(%p, + = 변형이 더 깊다)")
        print((v.pivot_table(index="variant", columns=["entry", "ranking_atr"], values="d_mdd") * 100).round(1).to_string())
        s = v.groupby("variant").agg(n=("d_ann_log", "size"), ret_pos=("d_ann_log", lambda x: int((x > 0).sum())), mdd_deeper=("d_mdd", lambda x: int((x > 0).sum())),
                                     ret_min=("d_ann_log", "min"), ret_max=("d_ann_log", "max"), mdd_min=("d_mdd", "min"), mdd_max=("d_mdd", "max"))
        print("부호 요약(설정 수 n 가운데 수익이 높았던 수, 낙폭이 더 깊었던 수)")
        print(s.round(4).to_string())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
