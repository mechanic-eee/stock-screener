#!/usr/bin/env python3
"""scoreq_q1_value.py — 질문 1: 한국 점수(L)에 가치 지표(이익수익률·PSR·현금흐름 수익률)를 넣을까.

사전 등록: exports/score_questions_prereg_2027-01-01.md §1·§2. 네트워크 없음.
  python backtest/scoreq_q1_value.py --baseline   # §1.4 기준선 재현만 (실험 전 확인)
  python backtest/scoreq_q1_value.py              # 전부 → exports/scoreq_baseline.csv, scoreq_q1_*.csv, scoreq_q1_verdict.json
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import scoreq_lib as Q  # noqa: E402

L = Q.L
VAL3 = ("earnings_yield", "psr", "cfo_yield")
VARIANTS = {
    "V15": {**Q.LIVE, **{k: .05 for k in VAL3}},
    "V10": {**Q.LIVE, **{k: .10 / 3 for k in VAL3}},
    "V20": {**Q.LIVE, **{k: .20 / 3 for k in VAL3}},
    "EY15": {**Q.LIVE, "earnings_yield": .15},
    "PSR15": {**Q.LIVE, "psr": .15},
    "CFY15": {**Q.LIVE, "cfo_yield": .15},
    "VAL15": {**Q.LIVE, "valuation": .15},
}
# 12월 문서의 L 수치(재현 대상)
DEC = {("KR", "in"): (0.129, 0.151, 0.160), ("US", "in"): (0.067, 0.089, 0.099),
       ("KR", "oos"): (0.038, 0.004, 0.002), ("US", "oos"): (0.097, 0.133, 0.150)}
DEC_SHAPE = {("KR", "in", "top50"): (3.5, 5.2, 7.1), ("KR", "in", "topQ20"): (2.5, 4.3, 5.9), ("KR", "in", "botD10"): (-4.3, -7.0, -5.8),
             ("KR", "oos", "top50"): (-1.5, -5.0, -13.3), ("KR", "oos", "botD10"): (1.7, 12.8, 10.4)}


def baseline(data: dict) -> pd.DataFrame:
    print("=" * 100 + "\n§1.4 기준선 재현 — 현행 L의 per-date IC (괄호 = t, +날짜/날짜 수) vs 12월 문서\n" + "=" * 100)
    rows = []
    for mk in ("KR", "US"):
        for sname, s in Q.samples(data[mk], mk).items():
            base = Q.comp(s.df, Q.LIVE)
            t = Q.ic_table(s, base)
            cells = []
            for i, (c, h) in enumerate(s.cells):
                r = t[h]
                if not r["n"]:
                    continue
                ref = DEC.get((mk, sname), (np.nan,) * 3)[i]
                rows.append({"market": mk, "sample": sname, "h": h, "kind": "ic", "value": r["ic"], "t": r["t"], "pos": r["pos"],
                             "n": r["n"], "dec": ref, "diff": r["ic"] - ref if ref == ref else np.nan})
                cells.append(f"{h}d {Q.f3(r['ic'])} (t{Q.f1(r['t'])}, {r['pos']}/{r['n']})" + (f" [12월 {ref:+.3f}]" if ref == ref else ""))
            print(f"  [{mk} · {s.name}] 행 {len(s.df)} · 날짜 {len(s.dates)} | " + " · ".join(cells))
            for k in ("top15", "top30", "top50", "topQ20", "botD10"):
                vals = []
                for i, (c, h) in enumerate(s.cells):
                    a = s.shapes(base, c)[k]
                    if not len(a) or not np.isfinite(a).any():
                        continue
                    m, tt, n = L.mean_t(a)
                    ref = DEC_SHAPE.get((mk, sname, k), (np.nan,) * 3)[i]
                    rows.append({"market": mk, "sample": sname, "h": h, "kind": k, "value": m, "t": tt,
                                 "pos": int(np.nansum(a > 0)), "n": n, "dec": ref, "diff": m - ref if ref == ref else np.nan})
                    vals.append(f"{h}d {m:+.1f} (t{Q.f1(tt)})" + (f" [12월 {ref:+.1f}]" if ref == ref else ""))
                if vals:
                    print(f"      {k:<7} " + " · ".join(vals))
    out = pd.DataFrame(rows)
    out.to_csv(Q.EXP / "scoreq_baseline.csv", index=False)
    ic = out[(out["kind"] == "ic") & out["dec"].notna()]
    print(f"\n  IC 재현: 12월 수치와의 최대 차이 {ic['diff'].abs().max():.4f} (칸 {len(ic)}개, ±0.001 넘는 칸 {int((ic['diff'].abs() > 0.0015).sum())}개 — 12월 수치는 소수 셋째 자리 반올림)")
    return out


def coverage(data: dict) -> None:
    print("\n자료가 있는 비율 (가치 지표) — 표본별")
    for mk in ("KR", "US"):
        for sname, s in Q.samples(data[mk], mk).items():
            cells = [f"{k} {np.isfinite(Q.col(s.df, k)).mean():.0%}" for k in (*VAL3, "valuation")]
            allv = np.all([np.isfinite(Q.col(s.df, k)) for k in VAL3], axis=0).mean()
            print(f"  [{mk} · {s.name}] " + " · ".join(cells) + f" · 셋 다 {allv:.0%}")


def redundancy(data: dict) -> None:
    print("\n겹침(날짜별 순위상관의 평균) — 가치 묶음(세 점수 평균) 대 현행 L·구성 신호, 표본내")
    for mk in ("KR", "US"):
        s = Q.samples(data[mk], mk)["in"]
        v = np.nanmean(np.column_stack([Q.col(s.df, k) for k in VAL3]), axis=1)
        others = {"L": Q.comp(s.df, Q.LIVE), **{k: Q.col(s.df, k) for k in Q.LIVE}}
        cells = []
        for name, x in others.items():
            cs = [L.spearman_ic(v[ix], x[ix]) for ix in s.idx]
            cells.append(f"{name} {np.nanmean(cs):+.2f}")
        print(f"  [{mk}] " + " · ".join(cells))


def complete_case(data: dict) -> list[dict]:
    """세 가치 지표가 모두 있는 종목만으로 두 합성을 같은 종목에서 비교."""
    rows = []
    for mk in ("KR", "US"):
        df = data[mk]
        ok = np.all([np.isfinite(Q.col(df, k)) for k in VAL3], axis=0)
        for sname, s in Q.samples(df[ok], mk).items():
            if not len(s.df):
                continue
            for v in ("V15",):
                dl = Q.delta(s, Q.comp(s.df, Q.LIVE), Q.comp(s.df, VARIANTS[v]), boot=(sname != "fresh"))
                rows.append({"market": mk, "sample": sname, "variant": v, "d_head_cc": dl["head"]["d"],
                             "lo": dl["head"]["lo"], "hi": dl["head"]["hi"], "rows": len(s.df),
                             **{f"d{h}": dl[h]["d"] for _, h in s.cells if dl[h]["n"]}})
    return rows


def verdict(dd: pd.DataFrame, sd: pd.DataFrame, cc: pd.DataFrame) -> dict:
    def g(mk, sname, v, h, c="d"):
        r = dd[(dd["market"] == mk) & (dd["sample"] == sname) & (dd["variant"] == v) & (dd["h"].astype(str) == str(h))]
        return float(r[c].iloc[0]) if len(r) else np.nan

    def sh(mk, sname, v, k):
        r = sd[(sd["market"] == mk) & (sd["sample"] == sname) & (sd["variant"] == v) & (sd["shape"] == k) & (sd["h"].astype(str) == "avg")]
        return float(r["d"].iloc[0]) if len(r) else np.nan
    out = {}
    for mk in ("KR", "US"):
        v = "V15"
        los = [g(mk, "in", v, h, "lo") for h in Q.H]
        ds = [g(mk, "in", v, h) for h in Q.H]
        n_lo = sum(x > 0 for x in los)
        a_h = n_lo >= 2 and all((lo > 0) or (d >= 0) for lo, d in zip(los, ds))
        A = bool(g(mk, "in", v, "head", "lo") > 0 and a_h)
        E = bool(g(mk, "in", v, "head") >= 0.01)
        C1 = bool(g(mk, "oos", v, "head") >= 0)
        fr = [g(mk, "fresh", v, h) for h in Q.H]
        fr = [x for x in fr if x == x]
        C2 = bool(len(fr) > 0 and np.mean(fr) >= 0 and sum(x >= 0 for x in fr) >= min(2, len(fr)))
        d_cells = {s: {k: sh(mk, s, v, k) for k in ("top15", "top30", "botD10")} for s in ("in", "oos")}
        d_ok = {s: bool(x["top15"] >= -1.0 and x["top30"] >= -1.0 and x["botD10"] <= 1.0) for s, x in d_cells.items()}
        d_strict = {s: bool(x["top15"] >= 0 and x["top30"] >= 0 and x["botD10"] <= 0) for s, x in d_cells.items()}
        D = d_ok["in"] and d_ok["oos"]
        sign = np.sign(g(mk, "in", v, "head")), np.sign(g(mk, "oos", v, "head"))
        r1 = all(np.sign(g(mk, "in", x, "head")) == sign[0] and np.sign(g(mk, "oos", x, "head")) == sign[1] for x in ("V10", "V20"))
        r2 = all(g(mk, "in", x, "head") >= 0 for x in ("EY15", "PSR15", "CFY15"))
        c = cc[(cc["market"] == mk) & (cc["sample"] == "in") & (cc["variant"] == v)]
        ccd = float(c["d_head_cc"].iloc[0]) if len(c) else np.nan
        full = g(mk, "in", v, "head")
        r3 = bool(np.sign(ccd) == np.sign(full) and abs(ccd) >= 0.5 * abs(full))
        r4 = bool(g(mk, "in", v, "head", "loo_min") > 0)
        R = bool(r1 and r2 and r3 and r4)
        if A and E and C1 and C2 and D and R:
            res = "변경 권고"
        elif full < 0 or (g(mk, "oos", v, "head") < 0 and len(fr) and np.mean(fr) < 0) or (not d_ok["in"] and not d_ok["oos"]):
            res = "변경하지 않음"
        else:
            res = "판단 불가(계속 관찰)"
        out[mk] = {"A": A, "A_horizons_lo_gt0": int(n_lo), "E": E, "C1": C1, "C2": C2, "D": D, "D_by_sample": d_ok,
                   "D_strict_by_sample": d_strict, "R": R, "R1_dose": bool(r1), "R2_singles": bool(r2), "R3_complete_case": r3,
                   "R4_leave_one_out": r4, "in_head": full, "in_head_ci": [g(mk, "in", v, "head", "lo"), g(mk, "in", v, "head", "hi")],
                   "in_head_ci_block2": [g(mk, "in", v, "head", "lo2"), g(mk, "in", v, "head", "hi2")],
                   "oos_head": g(mk, "oos", v, "head"), "fresh_cells": fr, "fresh_mean": float(np.mean(fr)) if fr else np.nan,
                   "complete_case_head": ccd, "loo_min": g(mk, "in", v, "head", "loo_min"), "shape_delta": d_cells, "result": res}
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--baseline", action="store_true")
    args = ap.parse_args()
    data = {mk: Q.load(mk) for mk in ("KR", "US")}
    baseline(data)
    if args.baseline:
        return 0
    coverage(data)
    redundancy(data)
    D, S, P, B = [], [], [], []
    for mk in ("KR", "US"):
        d, s, p, b = Q.run_variants(data[mk], mk, Q.LIVE, VARIANTS)
        D += d; S += s; P += p; B += b
    dd, sd, pdv = pd.DataFrame(D), pd.DataFrame(S), pd.DataFrame(P)
    Q.print_delta(dd, "질문 1 — 가치 변형의 Δ IC (현행 L 대비)")
    Q.print_shapes(sd, "질문 1 — 실전 형태 변화")
    cc = pd.DataFrame(complete_case(data))
    print("\n세 가치 지표가 모두 있는 종목만(V15, 헤드라인 Δ):")
    for r in cc.itertuples():
        print(f"  [{r.market} · {r.sample}] {Q.f3(r.d_head_cc)} {Q.ci(r.lo, r.hi)} (행 {r.rows})")
    print("\nV15 날짜별 헤드라인 Δ (KR)")
    for sname in ("in", "oos", "fresh"):
        sub = pdv[(pdv["market"] == "KR") & (pdv["sample"] == sname) & (pdv["variant"] == "V15")]
        piv = sub.pivot_table(index="date", columns="h", values="d")
        print(f"  [{sname}]\n" + piv.round(3).to_string())
    ver = verdict(dd, sd, cc)
    print("\n사전 등록 판정 (V15)")
    for mk, v in ver.items():
        print(f"  [{mk}] " + json.dumps(v, ensure_ascii=False))
    dd.to_csv(Q.EXP / "scoreq_q1_delta.csv", index=False)
    sd.to_csv(Q.EXP / "scoreq_q1_shapes.csv", index=False)
    pdv.to_csv(Q.EXP / "scoreq_q1_perdate.csv", index=False)
    cc.to_csv(Q.EXP / "scoreq_q1_complete_case.csv", index=False)
    (Q.EXP / "scoreq_q1_verdict.json").write_text(json.dumps(ver, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
