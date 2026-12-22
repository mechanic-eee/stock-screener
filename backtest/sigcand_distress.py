#!/usr/bin/env python3
"""sigcand 3군 확정 검정 — 두 시장에서 살아남은 부실·상환능력 후보(Ohlson O-score, 이자보상배율)의 독립성.

A. 포화되지 않은 원값 통제(ROA·총부채/총자산·CFO/TA·서로) 5분위 내 잔차 + 다중 부분 IC + 하위기간
B. 합성점수 실험: 날짜 내 백분위 점수(곡선 튜닝 없음)를 현행 합성에 얹었을 때 IC·상위10 엣지
   (비교군: 같은 방식의 ROA·CFO/TA 백분위 점수 — '수익성 수준을 더 넣는 것'과 구분되는가)
C. (US) 기존 edgar_pit의 매출 태그 선택 한계 정량화: 회사 단위 첫 태그만 쓰면 PIT 시점에 매출이 비는 행 비율

입력: 기존 산출물만(sigcand_feat_fund_{KR,US_extra}.parquet 등). 출력: exports/sigcand_distress.md
Usage: python backtest/sigcand_distress.py
"""
from __future__ import annotations

import json

import numpy as np
import pandas as pd

import sigcand_common as C
from sigcand_fund_cluster import ic2, load, par2


def main() -> int:
    L: list[str] = []

    def emit(s=""):
        print(s, flush=True)
        L.append(s)

    W = C.registry_weights()
    keys_all = C.PRICE_KEYS + C.FUND_KEYS
    data = {"KR": load("KR"), "US": load("US")}
    samples = [("KR 클린(11날짜)", data["KR"][data["KR"]["clean"]]), ("KR 전체(28날짜, 참고)", data["KR"]),
               ("US 전체(31날짜)", data["US"])]
    for label, d in samples:
        d = d.copy()
        emit(f"### {label} — n={len(d)}")
        emit("")
        emit("**A. 원값 통제 잔차** (120d / 250d)")
        emit("")
        ctl = ["roa", "lev_ta", "cfo_ta", "opm", "oscore", "int_cov", "rvol_250"]
        emit("| 후보 | 원 IC | " + " | ".join(f"잔차[{c}]" for c in ctl) + " | 부분IC[합성+roa+lev_ta+cfo_ta+cur_ratio] |")
        emit("|---|---:|" + "---:|" * (len(ctl) + 1))
        for c in ("oscore", "int_cov", "roa", "cfo_ta"):
            pc = [x for x in ("composite_now", "roa", "lev_ta", "cfo_ta", "cur_ratio") if x != c]
            emit(f"| {c} | {ic2(d, c)} | " + " | ".join("—" if k == c else ic2(d, c, k) for k in ctl) + f" | {par2(d, c, pc)} |")
        emit("")
        emit("상관: " + " · ".join(f"{a}×{b} {C.cross_corr(d, a, b):+.2f}" for a, b in (
            ("oscore", "int_cov"), ("oscore", "roa"), ("oscore", "lev_ta"), ("oscore", "composite_now"),
            ("int_cov", "roa"), ("int_cov", "opm"), ("int_cov", "lev_ta"), ("int_cov", "composite_now"),
            ("oscore", "_score_altman_z"), ("int_cov", "_score_altman_z"))))
        emit(f"altman 점수 포화: 0점 {float((d['_score_altman_z'] <= 0.01).mean()):.0%} · 100점 {float((d['_score_altman_z'] >= 99.99).mean()):.0%} "
             f"(결측 {float(d['_score_altman_z'].isna().mean()):.0%})")
        dates = sorted(d["date"].unique())
        half = dates[len(dates) // 2]
        cells = []
        for c in ("oscore", "int_cov"):
            s = C.ic_series(d, c, "fwd_250")
            a, b = s[s.index < half], s[s.index >= half]
            cells.append(f"{c} 전반 {C.fmt_ic(a.mean(), C.tstat(a.values))} / 후반 {C.fmt_ic(b.mean(), C.tstat(b.values))} / "
                         f"부호일치 날짜 {float(((s < 0) if c == 'oscore' else (s > 0)).mean()):.0%}")
        emit(f"하위기간(250d, 분기점 {pd.Timestamp(half).date()}): " + " · ".join(cells))
        cg = {c: C.coverage_gap(d, c, "fwd_250") for c in ("oscore", "int_cov")}
        emit("커버리지: " + " · ".join(f"{c} {v['coverage']:.0%} (있음−없음 250d {v['gap']:+.1f}%p, t{v['t']:+.1f})" for c, v in cg.items()))
        emit("")
        # ---- B. 합성 실험 ----
        for c, inv in (("oscore", True), ("int_cov", False), ("roa", False), ("cfo_ta", False)):
            pct = d.groupby("date")[c].rank(pct=True) * 100.0
            d[f"_p_{c}"] = (100.0 - pct) if inv else pct
        variants = {
            "현행": {},
            "+ O-score 0.15": {"o": ("_p_oscore", 0.15)},
            "+ 이자보상 0.15": {"i": ("_p_int_cov", 0.15)},
            "+ O-score 0.10 + 이자보상 0.10": {"o": ("_p_oscore", 0.10), "i": ("_p_int_cov", 0.10)},
            "(비교) + ROA 0.15": {"r": ("_p_roa", 0.15)},
            "(비교) + CFO/TA 0.15": {"c": ("_p_cfo_ta", 0.15)},
        }
        emit("**B. 합성점수 실험** (날짜 내 백분위 점수를 현행 가중치에 추가)")
        emit("")
        emit("| 합성 | 120d IC (t) | 250d IC (t) | 상위10 엣지 120d | 상위10 엣지 250d | 상위 20% − 코호트 250d |")
        emit("|---|---:|---:|---:|---:|---:|")
        for name, extra in variants.items():
            d["_c"] = C.weighted_composite(d, W, keys_all, extra)
            e1, e2 = C.topn_edge(d, "_c", 120), C.topn_edge(d, "_c", 250)
            q = []
            for _, g in d.dropna(subset=["_c", "fwd_250"]).groupby("date"):
                if len(g) >= 25:
                    top = g[g["_c"] >= g["_c"].quantile(0.8)]
                    q.append(top["fwd_250"].mean() - g["fwd_250"].mean())
            emit(f"| {name} | {ic2(d, '_c').replace(' / ', ' | ')} | {e1['edge']:+.1f}%p (t{e1['t']:+.1f}) | "
                 f"{e2['edge']:+.1f}%p (t{e2['t']:+.1f}) | {np.mean(q):+.1f}%p (t{C.tstat(q):+.1f}) |")
        emit("")
        d["_c_o"] = C.weighted_composite(d, W, keys_all, {"o": ("_p_oscore", 0.15)})
        d["_c_i"] = C.weighted_composite(d, W, keys_all, {"i": ("_p_int_cov", 0.15)})
        emit(f"순차: O-score를 넣은 합성 5분위 내 int_cov 잔차 {ic2(d, 'int_cov', '_c_o')} · "
             f"이자보상을 넣은 합성 5분위 내 oscore 잔차 {ic2(d, 'oscore', '_c_i')}")
        emit("")

    # ---- C. edgar_pit 매출 태그 한계 ----
    emit("### C. (US) 기존 `edgar_pit._facts_for`의 매출 태그 선택 — 회사 단위 첫 태그 vs 기간 단위 폴백")
    emit("")
    import sigcand_fund_us as U
    import edgar_pit  # noqa: F401  (TAGS만 참조 — 네트워크 호출 없음)
    old_tags = edgar_pit.TAGS["revenue"]
    panel = pd.read_parquet(C.EXPORTS / "validation_panel_US_v1.parquet", columns=["ticker", "date"])
    cmap = json.loads((C.EXPORTS / "edgar_cache" / "_cik_map.json").read_text(encoding="utf-8"))
    t2c = {t: cmap.get(t.upper()) for t in panel["ticker"].unique()}
    facts = pd.read_parquet(C.EXPORTS / "sigcand_edgar_facts.parquet",
                            columns=["cik", "tag", "unit", "start", "end", "val", "filed", "form", "fp"])
    facts = facts[facts["cik"].isin({c for c in t2c.values() if c}) & facts["tag"].isin(old_tags + ["Assets"])
                  & (facts["unit"] == "USD")]
    present = facts[facts["tag"].isin(old_tags)].groupby("cik")["tag"].agg(lambda s: set(s.astype(str)))
    first_tag = {cik: next((t for t in old_tags if t in tags), None) for cik, tags in present.items()}
    ann = facts[facts["form"].isin(["10-K", "10-K/A"]) & (facts["fp"] == "FY")]
    rev: dict = {}
    ta: dict = {}
    for r in ann.itertuples(index=False):
        if r.tag == "Assets":
            if not r.start:
                ta.setdefault(r.cik, {}).setdefault(r.end, []).append(r.filed)
            continue
        if not r.start:
            continue
        try:
            dur = (U._d(r.end) - U._d(r.start)).days
        except ValueError:
            continue
        if 350 <= dur <= 380:
            rev.setdefault(r.cik, {}).setdefault(str(r.tag), {}).setdefault(r.end, []).append(r.filed)
    n = n_old = n_new = 0
    by_year: dict = {}
    for r in panel.itertuples(index=False):
        cik = t2c.get(r.ticker)
        if not cik or cik not in ta:
            continue
        T = pd.Timestamp(r.date).strftime("%Y-%m-%d")
        ends = [e for e, fl in ta[cik].items() if any(x <= T for x in fl)]
        if not ends:
            continue
        e0 = max(ends)
        n += 1
        rv = rev.get(cik, {})
        ft = first_tag.get(cik)
        old_ok = bool(ft and any(x <= T for x in rv.get(ft, {}).get(e0, [])))
        new_ok = any(any(x <= T for x in rv.get(t, {}).get(e0, [])) for t in old_tags)
        n_old += old_ok
        n_new += new_ok
        y = by_year.setdefault(T[:4], [0, 0, 0])
        y[0] += 1
        y[1] += old_ok
        y[2] += new_ok
    emit(f"- 연간 재무가 있는 패널 행 {n}개 중 최신 회계연도 매출이 잡히는 비율: 회사 단위 첫 태그(현행 방식) **{n_old / n:.1%}** vs "
         f"기간 단위 폴백(같은 4개 태그) **{n_new / n:.1%}** → 현행 방식이 놓치는 행 {(n_new - n_old) / n:.1%}")
    emit("- 연도별(현행 / 폴백): " + " · ".join(f"{y} {v[1] / v[0]:.0%}/{v[2] / v[0]:.0%}" for y, v in sorted(by_year.items())))
    emit("")
    (C.EXPORTS / "sigcand_distress.md").write_text("\n".join(L) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
