#!/usr/bin/env python3
"""scoreq_q1_explore.py — 질문 1의 **사후 탐색**(사전 등록에 없던 것, 판정에는 쓰지 않는다).

질문 1의 결과를 본 뒤에 "이 결과를 얼마나 믿을 수 있나"를 가늠하려고 덧붙였다.
  1. V15의 날짜별 헤드라인 Δ의 단순 t값·Newey-West t값(블록 부트스트랩과 다른 잣대)
  2. 12월 기준 D(상위 50 또는 상위 20% · 하위 10%)로 본 결과
  3. 국면 의존: 코호트 평균 수익률과 Δ의 관계, 미국 표본내를 앞뒤 절반으로 나눈 Δ
  4. 순위가 얼마나 바뀌나: 현행 L과 V15의 상위 15·상위 30 겹침
  5. 가치 묶음 단독 IC(세 점수 평균)

  python backtest/scoreq_q1_explore.py   → exports/scoreq_q1_explore.json
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import scoreq_lib as Q  # noqa: E402
import sigcand_common as C  # noqa: E402
from scoreq_q1_value import VAL3, VARIANTS  # noqa: E402

L = Q.L


def main() -> int:
    out: dict = {}
    data = {mk: Q.load(mk) for mk in ("KR", "US")}
    # 1. 날짜별 헤드라인 Δ의 t값
    print("1. V15 날짜별 헤드라인 Δ — 단순 t / Newey-West t(시차 3)")
    for mk in ("KR", "US"):
        for sname in ("in", "oos"):
            s = Q.samples(data[mk], mk)[sname]
            dl = Q.delta(s, Q.comp(s.df, Q.LIVE), Q.comp(s.df, VARIANTS["V15"]), boot=False)
            hs = dl["head"]["series"]
            t, tnw = C.tstat(hs), C.nw_tstat(hs, 3)
            per_h = {h: {"t": C.tstat(dl[h]["series"]), "t_nw": C.nw_tstat(dl[h]["series"], {60: 1, 120: 2, 250: 4}[h]),
                         "win": dl[h]["win"], "n": dl[h]["n"]} for _, h in s.cells if dl[h]["n"] > 2}
            out[f"t_{mk}_{sname}"] = {"mean": float(np.mean(hs)), "t": t, "t_nw3": tnw, "pos": int((hs > 0).sum()), "n": len(hs), "per_h": per_h}
            print(f"  [{mk} · {sname}] 평균 {np.mean(hs):+.4f} · t {t:+.1f} · NW t {tnw:+.1f} · 양수 {int((hs > 0).sum())}/{len(hs)} · "
                  + " · ".join(f"{h}d t {v['t']:+.1f}/NW {v['t_nw']:+.1f}" for h, v in per_h.items()))
    # 2. 12월 기준 D
    print("\n2. 12월 기준 D(세 지평 평균): 상위 50·상위 20%·하위 10%의 변화")
    sd = pd.read_csv(Q.EXP / "scoreq_q1_shapes.csv")
    for mk in ("KR", "US"):
        for sname in ("in", "oos", "fresh"):
            r = sd[(sd["market"] == mk) & (sd["sample"] == sname) & (sd["variant"] == "V15") & (sd["h"] == "avg")].set_index("shape")["d"]
            ok = bool(max(r["top50"], r["topQ20"]) >= 0 and r["botD10"] <= 0)
            out[f"decD_{mk}_{sname}"] = {"top50": float(r["top50"]), "topQ20": float(r["topQ20"]), "botD10": float(r["botD10"]), "pass": ok}
            print(f"  [{mk} · {sname}] top50 {r['top50']:+.1f} · topQ20 {r['topQ20']:+.1f} · botD10 {r['botD10']:+.1f} → {'통과' if ok else '탈락'}")
    # 3. 국면 의존
    print("\n3. 국면 의존 — (코호트 평균 수익률, V15 Δ)의 칸별 순위상관, 그리고 미국 표본내 앞뒤 절반")
    for mk in ("KR", "US"):
        xs, ys, ys0 = [], [], []
        for sname in ("in", "oos", "fresh"):
            s = Q.samples(data[mk], mk)[sname]
            base, var = Q.comp(s.df, Q.LIVE), Q.comp(s.df, VARIANTS["V15"])
            for c, h in s.cells:
                ok = s.ok(c)
                i0, i1 = s.ic(base, c), s.ic(var, c)
                for k, i in enumerate(ok):
                    xs.append(float(np.nanmean(s.R[c][s.idx[i]])))
                    ys.append(float(i1[k] - i0[k]))
                    ys0.append(float(i0[k]))
        xs, ys, ys0 = np.array(xs), np.array(ys), np.array(ys0)
        rho = L.pearson(L.rankdata(xs), L.rankdata(ys))
        rho0 = L.pearson(L.rankdata(xs), L.rankdata(ys0))
        up, dn = ys[xs > 10], ys[xs <= 0]
        out[f"regime_{mk}"] = {"cells": len(xs), "rho_cohort_ret_vs_delta": rho, "rho_cohort_ret_vs_L_ic": rho0,
                               "delta_when_cohort_gt10": float(up.mean()) if len(up) else None, "n_gt10": int(len(up)),
                               "delta_when_cohort_le0": float(dn.mean()) if len(dn) else None, "n_le0": int(len(dn))}
        print(f"  [{mk}] 칸 {len(xs)}개 · 순위상관(코호트 수익, Δ) {rho:+.2f} · (코호트 수익, L의 IC) {rho0:+.2f} · "
              f"코호트 평균 > +10%인 칸의 Δ {up.mean() if len(up) else np.nan:+.4f} ({len(up)}칸) · ≤ 0인 칸 {dn.mean() if len(dn) else np.nan:+.4f} ({len(dn)}칸)")
    pdv = pd.read_csv(Q.EXP / "scoreq_q1_perdate.csv")
    for mk, cut in (("US", "2021-03-31"), ("KR", "2023-09-30")):
        sub = pdv[(pdv["market"] == mk) & (pdv["sample"] == "in") & (pdv["variant"] == "V15")]
        a, b = sub[sub["date"] < cut], sub[sub["date"] >= cut]
        ha = a.groupby("date")["d"].mean()
        hb = b.groupby("date")["d"].mean()
        out[f"halves_{mk}"] = {"cut": cut, "first": float(ha.mean()), "first_pos": int((ha > 0).sum()), "first_n": len(ha),
                               "second": float(hb.mean()), "second_pos": int((hb > 0).sum()), "second_n": len(hb)}
        print(f"  [{mk} 표본내] {cut} 앞 {ha.mean():+.4f} (양수 {int((ha > 0).sum())}/{len(ha)}) · 뒤 {hb.mean():+.4f} (양수 {int((hb > 0).sum())}/{len(hb)})")
    us = pdv[(pdv["market"] == "US") & (pdv["sample"] == "in") & (pdv["variant"] == "V15")].copy()
    us["year"] = us["date"].str[:4]
    yr = us.groupby("year")["d"].mean().round(4)
    out["us_in_by_year"] = {k: float(v) for k, v in yr.items()}
    print("  [US 표본내] 코호트 연도별 V15 Δ(세 지평 평균): " + " · ".join(f"{k} {v:+.3f}" for k, v in yr.items()))
    # 4. 순위 변화
    print("\n4. 현행 L과 V15의 상위 N 겹침 (날짜 평균, 종목 수)")
    for mk in ("KR", "US"):
        df = data[mk][data[mk]["clean"]]
        rows = []
        for d, g in df.groupby("date"):
            a, b = Q.comp(g, Q.LIVE), Q.comp(g, VARIANTS["V15"])
            ok = np.isfinite(a) & np.isfinite(b)
            if ok.sum() < 60:
                continue
            t = g["ticker"].to_numpy()[ok]
            oa, ob = t[np.argsort(-a[ok], kind="mergesort")], t[np.argsort(-b[ok], kind="mergesort")]
            rows.append({"date": str(pd.Timestamp(d).date()), "n": int(ok.sum()), "ov15": len(set(oa[:15]) & set(ob[:15])),
                         "ov30": len(set(oa[:30]) & set(ob[:30])), "rho": L.pearson(L.rankdata(a[ok]), L.rankdata(b[ok]))})
        r = pd.DataFrame(rows)
        out[f"overlap_{mk}"] = {"ov15_mean": float(r["ov15"].mean()), "ov30_mean": float(r["ov30"].mean()), "rho_mean": float(r["rho"].mean()),
                                "last": r.iloc[-1].to_dict()}
        print(f"  [{mk}] 상위 15 중 같은 종목 평균 {r['ov15'].mean():.1f} · 상위 30 중 {r['ov30'].mean():.1f} · 순위상관 {r['rho'].mean():.3f} · "
              f"마지막 코호트({r.iloc[-1]['date']}) 상위 15 중 {int(r.iloc[-1]['ov15'])}, 상위 30 중 {int(r.iloc[-1]['ov30'])}")
    # 5. 가치 묶음 단독 IC
    print("\n5. 가치 묶음(세 점수 평균) 단독 IC")
    for mk in ("KR", "US"):
        for sname, s in Q.samples(data[mk], mk).items():
            with np.errstate(all="ignore"):
                v = np.nanmean(np.column_stack([Q.col(s.df, k) for k in VAL3]), axis=1)
            t = Q.ic_table(s, v)
            out[f"solo_{mk}_{sname}"] = {str(h): t[h]["ic"] for _, h in s.cells if t[h]["n"]}
            print(f"  [{mk} · {s.name}] " + " / ".join(f"{h}d {Q.f3(t[h]['ic'])} (t{Q.f1(t[h]['t'])}, {t[h]['pos']}/{t[h]['n']})" for _, h in s.cells if t[h]["n"]))
    (Q.EXP / "scoreq_q1_explore.json").write_text(json.dumps(out, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
