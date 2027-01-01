#!/usr/bin/env python3
"""scoreq_q3_defs.py — 질문 3: 운영과 검증의 정의 차이 중 로컬 자료로 잴 수 있는 미국 2건.

사전 등록: exports/score_questions_prereg_2027-01-01.md §5. 네트워크 없음(sigcand_edgar_facts.parquet 만 읽는다). 미국 표본내 31날짜.
  ② 이익률: 운영 = 최신 한 분기(3개월) / 검증 = 연간        ③ 부채비율: 운영 = 이자 붙는 차입금 ÷ 자본 / 검증 = 총부채 ÷ 자본
`fundamental` 점수 = 매출 성장·이익률·부채비율 하위 점수의 평균(운영 곡선 scoring.fundamental_* 그대로).
한 항목만 바꿔 두 번 만들고, 나머지 두 하위 점수는 검증 정의로 고정한다. Δ = 검증 정의 − 운영 정의.

분기 값: 10-Q·10-K 의 3개월 값(기간 80~100일). 4분기는 연간(350~380일) − 같은 회계연도의 9개월 누계(260~285일)로 유도.
T 시점에 공시된(filed ≤ T) 가장 최근 분기, 분기말이 T에서 200일 넘게 떨어졌으면 결측.

  python backtest/scoreq_q3_defs.py   → exports/scoreq_q3_*.csv, scoreq_q3_verdict.json
(① 한국 3개월 대 연간은 과거 시점 분기 보고서가 캐시에 없어 계산하지 못한다 — main 이 캐시를 세어 적는다.)
"""
from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import scoreq_lib as Q  # noqa: E402

L = Q.L
Q_STALE = 200


def quarter_index(facts: pd.DataFrame, tags: dict[str, list[str]]):
    """cik -> field -> end -> [(filed, prio, val)] — 3개월 값(직접 + 4분기 유도)."""
    tag2 = {t: (f, i) for f, ts in tags.items() for i, t in enumerate(ts)}
    f = facts[(facts["unit"] == "USD") & facts["tag"].isin(list(tag2)) & facts["start"].notna()].copy()
    f["dur"] = (pd.to_datetime(f["end"], errors="coerce") - pd.to_datetime(f["start"], errors="coerce")).dt.days
    out: dict = {}
    q = f[f["dur"].between(80, 100)]
    for r in q.itertuples(index=False):
        fld, prio = tag2[r.tag]
        out.setdefault(r.cik, {}).setdefault(fld, {}).setdefault(r.end, []).append((r.filed, prio, r.val))
    n_direct = len(q)
    fy = f[f["dur"].between(350, 380)]
    m9 = f[f["dur"].between(260, 285)]
    nine: dict = {}
    for r in m9.itertuples(index=False):
        nine.setdefault((r.cik, r.tag, r.start), []).append((r.filed, r.val))
    n_der = 0
    for r in fy.itertuples(index=False):
        lst = nine.get((r.cik, r.tag, r.start))
        if not lst:
            continue
        ok = [x for x in lst if x[0] <= r.filed]          # 연간 값이 공시된 시점에 알려져 있던 9개월 누계
        if not ok:
            continue
        fld, prio = tag2[r.tag]
        out.setdefault(r.cik, {}).setdefault(fld, {}).setdefault(r.end, []).append((r.filed, prio + 100, r.val - max(ok)[1]))
        n_der += 1
    return out, n_direct, n_der


def q_val(fi: dict, field: str, end: str, T: str):
    lst = fi.get(field, {}).get(end)
    ok = [x for x in (lst or []) if x[0] <= T]
    if not ok:
        return None
    best = min(x[1] for x in ok)
    return max(x for x in ok if x[1] == best)[2]


def main() -> int:
    import sigcand_fund_us as U
    from screener import scoring
    from sigcand_edgar_extract import TAGS
    # ① 한국: 캐시에 무엇이 있는지 센다
    kinds = Counter()
    for d in ("dart_cache", "wopt_dart_cache"):
        for fp in Q.data_path(d).glob("*.json"):
            kinds[(d, len(fp.stem.split("_")))] += 1
    print("① 한국 DART 캐시 파일 이름 형태(회사코드_연도 = 사업보고서만): " + ", ".join(f"{k[0]} {v}개(이름 조각 {k[1]}개)" for k, v in kinds.items()), flush=True)

    df = Q.load("US")
    df = df[df["sample"] == "in"].reset_index(drop=True)
    cmap = json.loads((Q.data_path("edgar_cache") / "_cik_map.json").read_text(encoding="utf-8"))
    t2c = {t: cmap.get(str(t).upper()) for t in df["ticker"].unique()}
    ciks = sorted({c for c in t2c.values() if c})
    facts = pd.read_parquet(Q.data_path("sigcand_edgar_facts.parquet"), filters=[("cik", "in", ciks)])
    for c in ("tag", "unit", "form", "fp"):
        facts[c] = facts[c].astype(str)
    facts["start"] = facts["start"].astype(object).where(facts["start"].notna(), None)
    idx, *_ = U.build_index(facts)
    qidx, n_direct, n_der = quarter_index(facts, {"revenue": TAGS["revenue"], "op_income": TAGS["op_income"]})
    del facts
    print(f"② 분기 값: 직접 3개월 {n_direct:,}건 · 4분기 유도 {n_der:,}건", flush=True)

    rec = []
    for t, d in zip(df["ticker"], df["date"]):
        r = {"yoy": np.nan, "m_a": np.nan, "m_q": np.nan, "de_tl": np.nan, "de_b": np.nan, "de_b0": np.nan, "q_age": np.nan, "has": False}
        cik = t2c.get(t)
        fi = idx.get(cik) if cik else None
        T = pd.Timestamp(d).strftime("%Y-%m-%d")
        if fi:
            e0, e1 = U.pick_ends(fi, T)
            if e0 is not None and (U._d(T) - U._d(e0)).days <= U.STALE_FIN_DAYS:
                r["has"] = True

                def g(f, end=e0):
                    return U.val_at(fi, f, end, T)
                rev, opi, ta, eq = g("revenue"), g("op_income"), g("total_assets"), g("equity")
                if opi is not None and rev:
                    r["m_a"] = opi / rev
                if e1 and rev:
                    rev1 = U.val_at(fi, "revenue", e1, T)
                    if rev1 not in (None, 0):
                        r["yoy"] = (rev - rev1) / abs(rev1)
                if ta is not None and eq is not None and eq > 0:
                    r["de_tl"] = (ta - eq) / eq
                    debt, missing = U.total_debt(g)
                    r["de_b0"] = debt / eq                      # 차입금 태그가 없으면 0으로 본 값(민감도)
                    if not missing:
                        r["de_b"] = debt / eq
        qi = qidx.get(cik) if cik else None
        if qi:
            ends = sorted(e for e, lst in qi.get("revenue", {}).items() if any(x[0] <= T for x in lst))
            for e in reversed(ends):
                if (U._d(T) - U._d(e)).days > Q_STALE:
                    break
                rv, oi = q_val(qi, "revenue", e, T), q_val(qi, "op_income", e, T)
                if rv and oi is not None:
                    r["m_q"], r["q_age"] = oi / rv, (U._d(T) - U._d(e)).days
                    break
        rec.append(r)
    x = pd.DataFrame(rec)
    df = pd.concat([df, x], axis=1)

    def sc(fn, v):
        v = np.asarray(v, float)
        return np.array([fn(float(a)) if np.isfinite(a) else np.nan for a in v])
    s_rev, s_ma, s_mq = sc(scoring.fundamental_revenue_score, df["yoy"]), sc(scoring.fundamental_margin_score, df["m_a"]), sc(scoring.fundamental_margin_score, df["m_q"])
    s_tl, s_b, s_b0 = (sc(scoring.fundamental_debt_score, df[c]) for c in ("de_tl", "de_b", "de_b0"))

    def fund(*subs):
        with np.errstate(all="ignore"):
            return np.nanmean(np.column_stack(subs), axis=1)      # 있는 하위 점수의 평균, 전부 없으면 NaN
    df["_x_f_val"] = fund(s_rev, s_ma, s_tl)
    df["_x_f_q"] = fund(s_rev, s_mq, s_tl)
    df["_x_f_b"] = fund(s_rev, s_ma, s_b)
    df["_x_f_b0"] = fund(s_rev, s_ma, s_b0)
    df["_x_s_ma"], df["_x_s_mq"], df["_x_s_tl"], df["_x_s_b"], df["_x_s_b0"] = s_ma, s_mq, s_tl, s_b, s_b0

    st = df["_score_fundamental"].to_numpy(float)
    both = np.isfinite(st) & np.isfinite(df["_x_f_val"].to_numpy(float))
    dif = np.abs(st[both] - df["_x_f_val"].to_numpy(float)[both])
    rho = np.mean([L.spearman_ic(g["_score_fundamental"].to_numpy(float), g["_x_f_val"].to_numpy(float)) for _, g in df.groupby("date")])
    check = {"rows": len(df), "stored_available": int(np.isfinite(st).sum()), "recomputed_available": int(np.isfinite(df["_x_f_val"]).sum()),
             "both": int(both.sum()), "exact_within_0.5": float((dif < 0.5).mean()), "median_abs_diff": float(np.median(dif)),
             "mean_rank_corr": float(rho)}
    print(f"검산 — 내 재계산(검증 정의) 대 패널의 _score_fundamental: {json.dumps(check, ensure_ascii=False)}", flush=True)
    print(f"자료: 연간 이익률 {np.isfinite(df['m_a']).mean():.0%} · 분기 이익률 {np.isfinite(df['m_q']).mean():.0%} (분기말~T 중앙 {np.nanmedian(df['q_age']):.0f}일) · "
          f"총부채/자본 {np.isfinite(df['de_tl']).mean():.0%} · 차입금/자본 {np.isfinite(df['de_b']).mean():.0%} (차입금 태그 없음을 0으로 보면 {np.isfinite(df['de_b0']).mean():.0%})")
    ok = np.isfinite(df["m_a"]) & np.isfinite(df["m_q"])
    rho_m = np.mean([L.spearman_ic(g["m_a"].to_numpy(float), g["m_q"].to_numpy(float)) for _, g in df[ok].groupby("date")])
    okd = np.isfinite(df["de_tl"]) & np.isfinite(df["de_b"])
    rho_d = np.mean([L.spearman_ic(g["de_tl"].to_numpy(float), g["de_b"].to_numpy(float)) for _, g in df[okd].groupby("date")])
    ratio = float(np.nanmedian((df["de_b"] / df["de_tl"])[okd & (df["de_tl"] > 0)]))
    print(f"두 정의의 순위상관(날짜 평균): 이익률 분기 대 연간 {rho_m:+.2f} · 부채비율 차입금 대 총부채 {rho_d:+.2f} · 차입금/총부채 중앙값 {ratio:.2f}")

    fw = [(f"fwd_{h}", h) for h in Q.H]
    live_wo = {k: w for k, w in Q.LIVE.items() if k != "fundamental"}
    items = {"② 이익률(연간 − 한 분기)": ("f_val", "f_q", "s_ma", "s_mq", ok),
             "③ 부채비율(총부채 − 차입금)": ("f_val", "f_b", "s_tl", "s_b", okd),
             "③' 부채비율(차입금 태그 없음 = 0)": ("f_val", "f_b0", "s_tl", "s_b0", np.isfinite(df["de_tl"]) & np.isfinite(df["de_b0"]))}
    rows, ver = [], {}
    for name, (fv, fo, sv, so_, mask) in items.items():
        s = Q.Sample(df[mask], name, fw)                       # 두 정의가 모두 계산되는 종목에서만 비교
        print(f"\n{name} — 비교 행 {len(s.df)} ({len(s.df) / len(df):.0%}), 날짜 {len(s.dates)}")
        for label, a, b in (("하위 점수 단독", Q.col(s.df, sv), Q.col(s.df, so_)),
                            ("fundamental 점수", Q.col(s.df, fv), Q.col(s.df, fo)),
                            ("L 합성", Q.comp(s.df, {**live_wo, fv: .25}), Q.comp(s.df, {**live_wo, fo: .25}))):
            ta, tb = Q.ic_table(s, a), Q.ic_table(s, b)
            dl = Q.delta(s, b, a)                              # Δ = 검증 − 운영
            print(f"  {label:<14} 검증 " + "/".join(Q.f3(ta[h]["ic"]) for h in Q.H) + " · 운영 " + "/".join(Q.f3(tb[h]["ic"]) for h in Q.H)
                  + " · Δ " + " | ".join(f"{h}d {Q.f3(dl[h]['d'])} {Q.ci(dl[h]['lo'], dl[h]['hi'])} ({dl[h]['win']}/{dl[h]['n']})" for h in Q.H)
                  + f" || 헤드라인 {Q.f3(dl['head']['d'])} {Q.ci(dl['head']['lo'], dl['head']['hi'])}")
            for h in Q.H:
                rows.append({"item": name, "level": label, "h": h, "ic_validation": ta[h]["ic"], "ic_operating": tb[h]["ic"],
                             "d": dl[h]["d"], "lo": dl[h]["lo"], "hi": dl[h]["hi"], "win": dl[h]["win"], "n": dl[h]["n"]})
            rows.append({"item": name, "level": label, "h": "head", "ic_validation": ta["head"], "ic_operating": tb["head"],
                         "d": dl["head"]["d"], "lo": dl["head"]["lo"], "hi": dl["head"]["hi"], "win": int((dl["head"]["series"] > 0).sum()),
                         "n": len(dl["head"]["series"])})
            if label == "L 합성":
                d, lo, hi = dl["head"]["d"], dl["head"]["lo"], dl["head"]["hi"]
                res = ("검증 정의로 바꾸기 권고" if (lo > 0 and d >= 0.005) else
                       "운영 정의 유지" if (hi < 0 or (abs(d) < 0.005 and lo <= 0 <= hi)) else "판단 불가")
                ver[name] = {"L_head_delta": d, "ci": [lo, hi], "rows": len(s.df), "result": res}
                sh = Q.shape_delta(s, b, a)
                print("  L 합성 형태 변화(검증 − 운영, 세 지평 평균 %p): " + " · ".join(f"{k} {Q.f1(sh[k]['avg'])}" for k in ("top15", "top30", "top50", "botD10")))
    pd.DataFrame(rows).to_csv(Q.EXP / "scoreq_q3_delta.csv", index=False)
    out = {"kr_cache_kinds": {f"{k[0]}|parts={k[1]}": v for k, v in kinds.items()}, "recompute_check": check,
           "rank_corr_margin_q_vs_a": float(rho_m), "rank_corr_de_b_vs_tl": float(rho_d), "median_borrowings_over_total_liab": ratio,
           "coverage": {c: float(np.isfinite(df[c]).mean()) for c in ("m_a", "m_q", "de_tl", "de_b", "de_b0")},
           "quarter_facts": {"direct": n_direct, "derived_q4": n_der}, "verdict": ver}
    (Q.EXP / "scoreq_q3_verdict.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print("\n사전 등록 판정: " + json.dumps(ver, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
