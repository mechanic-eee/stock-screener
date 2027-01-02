#!/usr/bin/env python3
"""premise_us_decomp.py — 전제 검증(미국): 지금의 방식(폭락주의 순위 계좌)이 앞선 검증의 계좌와 왜 다른가. 사전 등록 밖의 참고 계산(보고서 §12).

  python backtest/premise_us_decomp.py --data <큰 자료 폴더>

같은 엔진·같은 규칙에서 후보 목록만 세 가지로 바꾼다(월말·15일 줄).
  A  기존 패널에 재무가 있던 행 · 기존 정의의 하락률(2016-06 이후의 봉만) — 앞선 검증의 계좌
  B  기존 정의의 하락률 · 새로 채운 재무까지
  C  실제 5년 하락률 · 새 재무 — 이 검증의 기준(U50_L)
출력: exports/premise_us_baseline_decomp.csv (계좌 수준과, 순위 상위 15가 A 와 C 사이에 몇 종목 같은지 — 연도별)
"""
from __future__ import annotations

import argparse

import numpy as np
import pandas as pd

import premise_us_lib as PL
from premise_us_accounts import cut, deep_ranked


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=None)
    args = ap.parse_args()
    import attr_lib as AL

    data = PL.data_dir(args.data)
    allb, series = PL.load_series(data)
    del allb
    M = PL.make_market(series)
    out = []
    for line, oldfp in (("me", PL.EXP / "exit_ohlc_cache" / "tmsim" / "panel_US.parquet"),
                        ("d15", PL.EXP / "exit_ohlc_cache" / "struct_in" / "panel_US_d15.parquet")):
        old = pd.read_parquet(oldfp)
        old["date"] = pd.to_datetime(old["date"])
        old["f4_old"] = old[[f"_score_{k}" for k in PL.FUND4]].notna().all(axis=1)
        f = PL.load_feat(data, line).reset_index(drop=True).merge(old[["ticker", "date", "f4_old"]], on=["ticker", "date"], how="left")
        f["f4_old"] = f["f4_old"].fillna(False).astype(bool)
        f["gate_old"] = f["gate"] & ~f["distress"]
        M.set_line(line)
        n = len(M.dates)
        variants = {"A_old_rows_old_dd": ((f["dd_old"] >= 50) & f["f4_old"] & f["fund4"], "L_old"),
                    "B_old_dd_new_fundamentals": ((f["dd_old"] >= 50) & f["fund4"], "L_old"),
                    "C_true_5y_dd_new_fundamentals": ((f["dd"] >= 50) & f["fund4"], "L")}
        tops = {}
        for nm, (mask, sc) in variants.items():
            top = cut(deep_ranked(f, mask.to_numpy(), sc, n, gate="gate_old"))
            tops[nm] = top
            r = M.run_x(AL.B0, PL.list_picks(top))
            lr = np.diff(np.log(r["equity"]))
            mf, mb = M.front_back()
            out.append({"line": line, "variant": nm, "ann_log": float(lr.sum() / M.years), "ann_front": AL.ann(lr[mf], M.spy), "ann_back": AL.ann(lr[mb], M.spy),
                        "mdd": AL.mdd_of(lr), "n_pos": r["n_pos"], "avg_list": float(np.mean([len(x) for x in top]))})
        a, b, c = (tops[k] for k in variants)
        yrs = pd.Series([d.year for d in M.dates])
        ov = pd.Series([len({x.ticker for x in p} & {x.ticker for x in q}) for p, q in zip(a, c)])
        rec = {"line": line, "variant": "overlap_top15_A_vs_C_by_year", "identical_lists_A_B": sum(1 for p, q in zip(a, b) if [x.ticker for x in p] == [x.ticker for x in q]),
               "identical_lists_A_C": sum(1 for p, q in zip(a, c) if [x.ticker for x in p] == [x.ticker for x in q]), "signal_dates": n}
        rec.update({f"y{int(y)}": float(v) for y, v in ov.groupby(yrs).mean().items()})
        out.append(rec)
    d = pd.DataFrame(out)
    d.to_csv(PL.EXP / "premise_us_baseline_decomp.csv", index=False)
    print(d.round(4).to_string(index=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
