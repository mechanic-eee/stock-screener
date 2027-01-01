#!/usr/bin/env python3
"""scoreq_q2_ddcurve.py — 질문 2: drawdown 점수곡선의 정점(현행 65%)을 얕게 옮길까. L 기준 재확인.

사전 등록: exports/score_questions_prereg_2027-01-01.md §3. 곡선 함수는 12월과 같은 wopt_insample.dd_curve.
  python backtest/scoreq_q2_ddcurve.py   → exports/scoreq_q2_delta.csv, scoreq_q2_shapes.csv, scoreq_q2_verdict.json
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import scoreq_lib as Q  # noqa: E402
import wopt_insample as INS  # noqa: E402

CURVES = {"dd55": "종 정점55", "dd50": "종 정점50", "dd60": "종 정점60", "ddmono": "단조↓(얕을수록)", "dd75": "종 정점75"}
PRIMARY = "dd55"


def with_dd(market: str) -> pd.DataFrame:
    df = Q.load(market)
    a = pd.read_parquet(Q.data_path(f"sigcand_panel_{market}.parquet"), columns=["ticker", "date", "drawdown_pct"])
    b = pd.read_parquet(Q.data_path(f"wopt_oos_panel_{market}.parquet"), columns=["ticker", "date", "drawdown_pct"])
    dd = pd.concat([a, b], ignore_index=True)
    dd["date"] = pd.to_datetime(dd["date"])
    df = df.merge(dd.drop_duplicates(["ticker", "date"]), on=["ticker", "date"], how="left")
    x = df["drawdown_pct"].to_numpy(float)
    err = np.nanmax(np.abs(INS.dd_curve("현행(종, 정점65)", x) - df["_score_drawdown"].to_numpy(float)))
    print(f"[{market}] 낙폭 원값 결측 {int(np.isnan(x).sum())}행 · 현행 곡선 재적용 최대 오차 {err:.2e}", flush=True)
    for k, name in CURVES.items():
        df[f"_x_{k}"] = INS.dd_curve(name, x)
    return df.sort_values(["date", "ticker"]).reset_index(drop=True)


def main() -> int:
    variants = {k: {**{s: w for s, w in Q.LIVE.items() if s != "drawdown"}, k: Q.LIVE["drawdown"]} for k in CURVES}
    D, S, P, solo = [], [], [], []
    for mk in ("KR", "US"):
        df = with_dd(mk)
        d, s, p, _ = Q.run_variants(df, mk, Q.LIVE, variants)
        D += d; S += s; P += p
        for sname, sm in Q.samples(df, mk).items():      # 신호 단독 IC
            for k in ("drawdown", *CURVES):
                t = Q.ic_table(sm, Q.col(sm.df, k))
                solo.append({"market": mk, "sample": sname, "curve": k, **{f"ic{h}": t[h]["ic"] for _, h in sm.cells if t[h]["n"]},
                             **{f"t{h}": t[h]["t"] for _, h in sm.cells if t[h]["n"]}, "head": t["head"]})
    dd, sd, so = pd.DataFrame(D), pd.DataFrame(S), pd.DataFrame(solo)
    print("\n신호 단독 IC (60/120/250d, 헤드라인)")
    for r in so.itertuples():
        print(f"  [{r.market} · {r.sample}] {r.curve:<9} " + " / ".join(Q.f3(getattr(r, f"ic{h}", np.nan)) for h in Q.H) + f" → {Q.f3(r.head)}")
    Q.print_delta(dd, "질문 2 — 곡선을 바꾼 L 합성의 Δ IC (현행 곡선 대비)")
    Q.print_shapes(sd, "질문 2 — 실전 형태 변화")

    def g(mk, sname, v, h, c="d"):
        r = dd[(dd["market"] == mk) & (dd["sample"] == sname) & (dd["variant"] == v) & (dd["h"].astype(str) == str(h))]
        return float(r[c].iloc[0]) if len(r) else np.nan

    def sh(mk, sname, v, k):
        r = sd[(sd["market"] == mk) & (sd["sample"] == sname) & (sd["variant"] == v) & (sd["shape"] == k) & (sd["h"].astype(str) == "avg")]
        return float(r["d"].iloc[0]) if len(r) else np.nan
    ver = {}
    for v in CURVES:
        fr = {mk: [x for x in (g(mk, "fresh", v, h) for h in Q.H) if x == x] for mk in ("KR", "US")}
        A = all(g(mk, "in", v, "head", "lo") > 0 for mk in ("KR", "US"))
        E = all(g(mk, "in", v, "head") >= 0.01 for mk in ("KR", "US"))
        C1 = all(g(mk, "oos", v, "head") >= 0 for mk in ("KR", "US"))
        C2 = all(len(fr[mk]) and np.mean(fr[mk]) >= 0 for mk in ("KR", "US"))
        cells = {s: {k: sh("KR", s, v, k) for k in ("top15", "top30", "botD10")} for s in ("in", "oos")}
        Dk = all(x["top15"] >= -1.0 and x["top30"] >= -1.0 and x["botD10"] <= 1.0 for x in cells.values())
        ver[v] = {"A": bool(A), "E": bool(E), "C1": bool(C1), "C2": bool(C2), "D": bool(Dk),
                  "in_head": {mk: g(mk, "in", v, "head") for mk in ("KR", "US")},
                  "in_ci": {mk: [g(mk, "in", v, "head", "lo"), g(mk, "in", v, "head", "hi")] for mk in ("KR", "US")},
                  "oos_head": {mk: g(mk, "oos", v, "head") for mk in ("KR", "US")},
                  "fresh_mean": {mk: float(np.mean(fr[mk])) if fr[mk] else np.nan for mk in ("KR", "US")},
                  "fresh_cells": fr, "kr_shape_delta": cells,
                  "result": "곡선 변경 권고" if (A and E and C1 and C2 and Dk) else "곡선 유지"}
    print("\n사전 등록 판정 (주 후보 = dd55)")
    for v, x in ver.items():
        print(f"  {v}: " + json.dumps(x, ensure_ascii=False))
    dd.to_csv(Q.EXP / "scoreq_q2_delta.csv", index=False)
    sd.to_csv(Q.EXP / "scoreq_q2_shapes.csv", index=False)
    so.to_csv(Q.EXP / "scoreq_q2_solo_ic.csv", index=False)
    (Q.EXP / "scoreq_q2_verdict.json").write_text(json.dumps(ver, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
