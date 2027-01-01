#!/usr/bin/env python3
"""scoreq_diag.py — 자료 점검 두 가지(판정에 쓰지 않는다).

1. 한국 코호트별: 재무 신호·가치 지표가 있는 종목 수, 현행 L과 가치 묶음 0.15(V15)·0.10(V10)의 상위 15·30 겹침.
   (2026-09-30 코호트에 재무 신호가 없던 문제를 찾은 점검 — scoreq_fund_sept.py 참조)
2. 한국 시가총액의 단위 점검: 회계연도가 바뀌는 분기(3월 말 → 6월 말)에 같은 종목의 PSR 변화 ÷ 주가 변화가 2.5배 넘게 튀는 비율.
   2025년 보고서의 주식수에는 2026년 상반기 분할·병합 보정이 없다(options_panel.py). 2026년 전환이 2025년 전환보다 나쁜지 본다.

  python backtest/scoreq_diag.py   → exports/scoreq_diag.json
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import scoreq_lib as Q  # noqa: E402
from scoreq_q1_value import VAL3, VARIANTS  # noqa: E402

L = Q.L


def main() -> int:
    out: dict = {"overlap_kr": [], "psr_jump": []}
    df = Q.load("KR")
    df = df[df["clean"]]
    print("1. 한국 코호트별 점검")
    for d, g in df.groupby("date"):
        a, b, c = Q.comp(g, Q.LIVE), Q.comp(g, VARIANTS["V15"]), Q.comp(g, VARIANTS["V10"])
        ok = np.isfinite(a) & np.isfinite(b)
        t = g["ticker"].to_numpy()[ok]
        oa, ob, oc = (t[np.argsort(-x[ok], kind="mergesort")] for x in (a, b, c))
        rec = {"date": str(pd.Timestamp(d).date()), "n": int(ok.sum()), "fund": int(g["_score_fundamental"].notna().sum()),
               "val3": int(np.all([np.isfinite(Q.col(g, k)) for k in VAL3], axis=0).sum()),
               "v15_top15": len(set(oa[:15]) & set(ob[:15])), "v15_top30": len(set(oa[:30]) & set(ob[:30])),
               "v10_top15": len(set(oa[:15]) & set(oc[:15])), "v10_top30": len(set(oa[:30]) & set(oc[:30])),
               "rank_corr_v15": float(L.pearson(L.rankdata(a[ok]), L.rankdata(b[ok])))}
        out["overlap_kr"].append(rec)
        print("  " + " · ".join(f"{k} {v if not isinstance(v, float) else round(v, 3)}" for k, v in rec.items()))
    r = pd.DataFrame(out["overlap_kr"])
    out["overlap_kr_mean"] = {k: float(r[k].mean()) for k in ("v15_top15", "v15_top30", "v10_top15", "v10_top30", "rank_corr_v15")}
    print("  평균: " + json.dumps({k: round(v, 2) for k, v in out["overlap_kr_mean"].items()}))

    print("\n2. 한국 시가총액 단위 점검 — (PSR 변화 ÷ 주가 변화)가 2.5배 밖인 종목 비율")
    op = pd.read_parquet(Q.data_path("options_panel_KR.parquet"), columns=["ticker", "date", "_raw_psr"])
    px = pd.read_parquet(Q.data_path("wopt_oos_panel_KR.parquet"), columns=["ticker", "date", "close_T"])
    for x in (op, px):
        x["date"] = pd.to_datetime(x["date"])
    d = op.merge(px, on=["ticker", "date"])
    for a, b in (("2025-03-31", "2025-06-30"), ("2026-03-31", "2026-06-30"), ("2025-06-30", "2025-09-30"), ("2026-06-30", "2026-09-30")):
        x, y = d[d["date"] == a].set_index("ticker"), d[d["date"] == b].set_index("ticker")
        j = x.join(y, lsuffix="_a", rsuffix="_b", how="inner").dropna(subset=["_raw_psr_a", "_raw_psr_b"])
        ratio = (j["_raw_psr_b"] / j["_raw_psr_a"]) / (j["close_T_b"] / j["close_T_a"])
        big = int(((ratio > 2.5) | (ratio < 0.4)).sum())
        out["psr_jump"].append({"from": a, "to": b, "n": len(j), "outside_2.5x": big, "share": big / max(len(j), 1)})
        print(f"  {a} → {b}: 종목 {len(j)} · 2.5배 밖 {big} ({big / max(len(j), 1):.1%})")
    (Q.EXP / "scoreq_diag.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
