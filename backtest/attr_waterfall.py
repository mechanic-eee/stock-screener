#!/usr/bin/env python3
"""attr_waterfall.py — 계획서 §3(폭포) · §6(현금) · §7(재진입, 계좌 단위) · §8(레버, 계좌 단위), 보정 1 반영.

  W0 지수 → W1 폭락주 전체 → W2 게이트 통과 풀 → W3 순위 상위 15(손절 없음) → W4 + 손절   [묶음 계좌, 전액 투자]
  → W5 + 위험 사이징 → W6 + 히트 6%·최대 6종목 → W7 + 레짐 → W8 + 비용 = 운영 계좌 B0      [계좌 시뮬레이터]
  무작위 사슬: W2 / W2s(풀 + 손절) / W5~W8 을 POOL 에서 무작위로 뽑아 — 구조 대 순위.

**줄의 묶음**(보정 1-B): 한국 = 진입일 {월말, 8, 15, 22일} × 순위 {운영 ATR, 연구} 8줄, 미국 = {월말, 15일} × 2 = 4줄.
시장별 첫 줄(월말 · 운영 ATR 순위)이 주 줄이다: 무작위 시드 1,000개 + 달 블록 부트스트랩 범위. 나머지 줄은 시드 300개, 값과 부호만.
옆줄: 운영 컷 순서(전체에서 15위를 자른 뒤 재무가 빈 종목을 떨어뜨림), 손절가 기준 = 신호일 종가.

출력(exports/): attr_waterfall_levels.csv · attr_waterfall_steps.csv · attr_random_levels.csv · attr_contrasts.csv ·
  attr_cash.csv · attr_lines_summary.csv · attr_equity_{KR,US}.csv(주 줄) · attr_waterfall.json
  python backtest/attr_waterfall.py [--seeds 1000] [--seeds-other 300] [--markets KR US]
"""
from __future__ import annotations

import argparse
import gc
import json
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

import attr_lib as A  # noqa: E402
import tmsim_core as C  # noqa: E402

X = A.XCfg
BIG = A.BIG
# ---- 계좌 시뮬레이터로 돌리는 설정(순위 계좌와 무작위 계좌에 같이 쓴다)
ENGINE = {
    "W5": X("W5", regime="off", heat=None, max_pos=BIG, costs=False),
    "W6": X("W6", regime="off", costs=False),
    "W7": X("W7", costs=False),
    "W8": A.B0,
    # 참고 행
    "W5a": X("W5a", regime="off", heat=None, max_pos=BIG, costs=False, tranches=False),
    "W6a": X("W6a", regime="off", heat=None, max_pos=6, costs=False),
    "W6b": X("W6b", regime="off", heat=6.0, max_pos=BIG, costs=False),
    # 운영 계좌에서 하나씩만 끈 것
    "L_NOSTOP": X("L_NOSTOP", stop_k=None),
    "L_NOTRANCHE": X("L_NOTRANCHE", tranches=False),
    "L_HEAT_OFF": X("L_HEAT_OFF", heat=None),
    "L_MAX_OFF": X("L_MAX_OFF", max_pos=BIG),
    "L_REG_OFF": X("L_REG_OFF", regime="off"),
    # 레버(계획서 §6~§8)
    "CASH_IDX": X("CASH_IDX", cash="index"),
    "CASH_3": X("CASH_3", cash="rate3"),
    "NOREENTRY": X("NOREENTRY", reentry_block=60),
    "S40": X("S40", stop_k=4.0),
    "S70": X("S70", stop_k=7.0),
}
SIGSTOP = X("SIGSTOP", anchor="signal")
CHAIN = ["W0", "W1", "W2", "W3", "W4", "W5", "W6", "W7", "W8"]
RCHAIN = ["W0", "W2", "W2", "W2", "W2s", "W5", "W6", "W7", "W8"]      # 무작위 사슬에서 같은 자리에 오는 계좌
LABEL = {
    "W0": "지수 보유", "W1": "폭락주 전체, 전액 투자", "W2": "게이트 통과 풀", "W3": "순위 상위 15, 손절 없음", "W4": "+ 손절",
    "W5": "+ 위험 사이징", "W6": "+ 히트 6%·최대 6종목", "W7": "+ 레짐", "W8": "+ 비용 = 운영 계좌",
    "W1f": "재무 4신호가 있는 종목 전체", "W3_6": "순위 상위 6", "W3_30": "순위 상위 30", "W3_50": "순위 상위 50",
    "W2s": "풀 + 손절", "W3w": "상위 15, 위험 사이징 비중(손절 없음)", "W4w": "상위 15 + 손절, 위험 사이징 비중",
    "W5a": "W5에서 트랜치 없이", "W6a": "W5 + 최대 6종목만", "W6b": "W5 + 히트만",
    "W4x": "상위 15 + 손절, 투자된 돈만 이어 붙인 곡선", "W2sx": "풀 + 손절, 투자된 돈만 이어 붙인 곡선",
    "L_NOSTOP": "운영 계좌에서 손절만 끔", "L_NOTRANCHE": "운영 계좌에서 트랜치만 끔", "L_HEAT_OFF": "운영 계좌에서 히트 한도만 끔",
    "L_MAX_OFF": "운영 계좌에서 6종목 상한만 끔", "L_REG_OFF": "운영 계좌에서 레짐만 끔", "CASH_IDX": "운영 계좌 + 쉬는 현금을 지수에",
    "CASH_3": "운영 계좌 + 쉬는 현금에 연 3%", "NOREENTRY": "운영 계좌 + 재진입 금지(60거래일)", "S40": "운영 계좌, 손절 4×ATR",
    "S70": "운영 계좌, 손절 7×ATR", "W8_sig": "운영 계좌, 손절가 기준 = 신호일 종가",
    "W3_ops": "[운영 컷 순서] 순위 상위 15, 손절 없음", "W4_ops": "[운영 컷 순서] + 손절", "W5_ops": "[운영 컷 순서] + 위험 사이징",
    "W6_ops": "[운영 컷 순서] + 히트·6종목", "W7_ops": "[운영 컷 순서] + 레짐", "W8_ops": "[운영 컷 순서] 운영 계좌",
}
CONTRASTS = [  # (이름, a, b) — a − b
    ("손절 끔", "L_NOSTOP", "W8"), ("트랜치 끔", "L_NOTRANCHE", "W8"), ("히트 한도 끔", "L_HEAT_OFF", "W8"),
    ("최대 6종목 끔", "L_MAX_OFF", "W8"), ("레짐 끔", "L_REG_OFF", "W8"), ("비용 0", "W7", "W8"),
    ("쉬는 현금 → 지수", "CASH_IDX", "W8"), ("쉬는 현금 → 연 3%", "CASH_3", "W8"),
    ("재진입 금지(60거래일)", "NOREENTRY", "W8"), ("손절 4×ATR", "S40", "W8"), ("손절 7×ATR", "S70", "W8"),
]
MEMO = [("W1f", "W1"), ("W2", "W1f"), ("W3_6", "W3"), ("W3_30", "W3"), ("W3_50", "W3"), ("W3_50", "W2"), ("W3_30", "W2"),
        ("W2s", "W2"), ("W3w", "W3"), ("W4w", "W4"), ("W5", "W4w"), ("W5a", "W5"), ("W6a", "W5"), ("W6b", "W5"), ("W6", "W6a"), ("W6", "W6b"),
        ("W4", "W2s"), ("W3", "W2")]


def level(eq: np.ndarray, M: A.AMarket) -> dict:
    m = A.level_metrics(eq, M.ddates, M.spy)
    r = C.logret(eq)
    out = {"ann_log": m["ann_log"], "cagr": m["cagr"], "vol": m["vol"], "mdd": m["mdd"], "total": m["total"]}
    for i, (nm, lo, hi) in enumerate(A.PERIODS[M.mk]):
        mask = A.sub_mask(M.ddates, lo, hi)
        out[f"p{i}_ann_log"] = A.ann(r[mask], M.spy)
        out[f"p{i}_mdd"] = A.mdd_of(r[mask])
    return out


def contrast(ra: np.ndarray, rb: np.ndarray, M: A.AMarket, bm, subbm) -> dict:
    c = A.boot_contrast(ra, rb, bm, M.spy)
    out = {k: c[k] for k in ("d_ret", "d_ret_lo", "d_ret_hi", "mde", "p_pos", "d_mdd", "d_mdd_lo", "d_mdd_hi")}
    d = ra - rb
    for i, (nm, lo, hi) in enumerate(A.PERIODS[M.mk]):
        mask = A.sub_mask(M.ddates, lo, hi)
        out[f"p{i}_d_ret"] = A.ann(d[mask], M.spy)
        out[f"p{i}_d_mdd"] = A.mdd_of(ra[mask]) - A.mdd_of(rb[mask])
        if subbm is not None and subbm[i] is not None:
            sc = A.boot_contrast(ra, rb, subbm[i], M.spy)
            out[f"p{i}_lo"], out[f"p{i}_hi"] = sc["d_ret_lo"], sc["d_ret_hi"]
    yrs = pd.Series(d, index=pd.DatetimeIndex(M.ddates[1:])).groupby(lambda x: x.year).sum()
    out["years_pos"], out["years_n"] = int((yrs > 0).sum()), int(len(yrs))
    return out


def run_line(M: A.AMarket, day, rank: str, n_seeds: int, primary: bool) -> dict:
    t0 = time.time()
    mk = M.mk
    M.set_line(day, rank, "study")
    lk, ln = A.line_key(day, rank), A.line_name(day, rank)
    tag = {"market": mk, "line": lk, "line_name": ln, "day": str(day), "rank": rank, "primary": primary}
    dates, spy, years, d0 = M.ddates, M.spy, M.years, M.d0
    bm = M.boot_mat() if primary else None
    subbm = [M.sub_boot_mat(lo, hi) for _, lo, hi in A.PERIODS[mk]] if primary else None

    eqs: dict[str, np.ndarray] = {}
    extra: dict[str, dict] = {}
    eqs["W0"] = M.bench_tr[d0:] / M.bench_tr[d0]
    extra["W0"] = {"kind": "index", "invested_mean": 1.0}
    top_n = lambda n: [[c for c in pl if 0 < c.rank <= n] for pl in M.pool]     # noqa: E731  게이트를 통과한 순위 n위 안
    sleeves = {"W1": (M.all, None, "ew"), "W2": (M.pool, None, "ew"), "W3": (M.top, None, "ew"), "W4": (M.top, C.STOP_K, "ew"),
               "W1f": (M.fund4, None, "ew"), "W3_6": ([t[:6] for t in M.top], None, "ew"),
               "W3_30": (top_n(30), None, "ew"), "W3_50": (top_n(50), None, "ew"), "W2s": (M.pool, C.STOP_K, "ew"),
               "W3w": (M.top, None, "risk"), "W4w": (M.top, C.STOP_K, "risk")}
    for nm, (lists, sk, wt) in sleeves.items():
        s = M.sleeves(lists, sk, wt)
        eqs[nm] = s["equity"]
        extra[nm] = {"kind": "sleeve", "invested_mean": float(s["invested"].mean()), "n_pos": s["n_pos"],
                     "names_per_month": float(np.mean([len(x) for x in lists]))}
        if nm in ("W4", "W2s"):                  # 참고: 같은 묶음에서 "투자된 돈"만 이어 붙인 곡선(복리로 깎여 과장된다 — 본문은 산술 평균을 쓴다)
            eqs[nm + "x"] = s["equity_invested_only"]
            extra[nm + "x"] = {"kind": "sleeve_invested_only", "invested_mean": 1.0, "n_pos": s["n_pos"]}
    ranked = {}
    for nm, cfg in {**ENGINE, "W8_sig": SIGSTOP}.items():
        r = M.run_x(cfg, M.ranked(), detail=True)
        ranked[nm] = r
        eqs[nm] = r["equity"]
        tr = pd.DataFrame(r["trades"])
        extra[nm] = {"kind": "engine", "invested_mean": r["invested_mean"], "n_pos": r["n_pos"],
                     "stop_share": r["n_stop"] / r["n_closed"] if r["n_closed"] else np.nan,
                     "days_invested": float((r["invested"] > 1e-9).mean()), "cost_per_year": r["cost_paid"] / years,
                     "cash_income_per_year": r["cash_income"] / years, "min_cash": r["min_cash"],
                     "identity_gap": r["identity_gap"], "months_bought": int(sum(1 for t in r["trace"] if t["bought"] > 0)),
                     "months_regime": int(sum(1 for t in r["trace"] if t["why"] == "regime")),
                     "months_heat": int(sum(1 for t in r["trace"] if t["why"] == "heat")),
                     "avg_names_held": float(np.mean([t["n_hold"] for t in r["trace"]])),
                     "mean_pos_ret": float(tr["ret"].mean()) if len(tr) else np.nan,
                     "blocked_reentry": int(sum(t["blocked_reentry"] for t in r["trace"])),
                     "rebuy_share": r["n_rebuy"] / r["n_pos"] if r["n_pos"] else np.nan,
                     "re60_share": r["n_re60"] / r["n_pos"] if r["n_pos"] else np.nan}
    R = {nm: C.logret(eq) for nm, eq in eqs.items()}
    levels = [{**tag, "account": nm, "label": LABEL.get(nm, nm), **level(eq, M), **extra[nm]} for nm, eq in eqs.items()]
    small = M.small_pool_months()
    ok_mask = ~M.month_mask(small)
    n_top_mean = float(np.mean([len(x) for x in M.top]))
    n_pool_mean = float(np.mean([len(x) for x in M.pool]))

    # ---- 무작위 계좌
    nr = len(dates) - 1
    rr = {nm: np.empty((n_seeds, nr), dtype=np.float32) for nm in ENGINE}
    rinv = {nm: np.empty(n_seeds) for nm in ENGINE}
    rnpos = {nm: np.empty(n_seeds) for nm in ENGINE}
    rstop = {nm: np.empty(n_seeds) for nm in ENGINE}
    rreb = {nm: np.empty(n_seeds) for nm in ENGINE}
    st_r = np.empty((n_seeds, nr), dtype=np.float32)
    st_reb, st_npos = np.empty(n_seeds), np.empty(n_seeds)
    for seed in range(n_seeds):
        pk = M.random(seed)
        for nm, cfg in ENGINE.items():
            r = M.run_x(cfg, pk)
            rr[nm][seed] = C.logret(r["equity"])
            rinv[nm][seed], rnpos[nm][seed] = r["invested_mean"], r["n_pos"]
            rstop[nm][seed] = r["n_stop"] / r["n_closed"] if r["n_closed"] else np.nan
            rreb[nm][seed] = r["n_rebuy"]
        r = M.run_x(A.B0, M.random_sticky(seed))                  # 재진입을 맞춘 무작위(운영 규칙)
        st_r[seed], st_reb[seed], st_npos[seed] = C.logret(r["equity"]), r["n_rebuy"], r["n_pos"]
        if primary and (seed + 1) % 250 == 0:
            print(f"    [{mk} {ln}] 무작위 {seed + 1}/{n_seeds}  {time.time() - t0:.0f}s", flush=True)
    rmean = {nm: a.astype(np.float64).mean(axis=0) for nm, a in rr.items()}
    rmean["W2"], rmean["W2s"], rmean["W0"] = R["W2"], R["W2s"], R["W0"]
    rann, rmdd, rcagr = {}, {}, {}
    rand_levels = []
    for nm, a in rr.items():
        a64 = a.astype(np.float64)
        tot = a64.sum(axis=1)
        rann[nm] = tot / years
        rcagr[nm] = np.exp(tot) ** (1.0 / years) - 1.0
        cum = np.concatenate([np.zeros((n_seeds, 1)), np.cumsum(a64, axis=1)], axis=1)
        rmdd[nm] = 1.0 - np.exp(-(np.maximum.accumulate(cum, axis=1) - cum).max(axis=1))
        lv = next(x for x in levels if x["account"] == nm)
        rec = {**tag, "account": nm, "n_seeds": n_seeds, "ann_log_mean": float(rann[nm].mean()), "cagr_mean": float(rcagr[nm].mean()),
               **{f"cagr_p{q:02d}": float(np.quantile(rcagr[nm], q / 100)) for q in (5, 25, 50, 75, 95)},
               "ann_log_sd": float(rann[nm].std(ddof=1)),
               **{f"mdd_p{q:02d}": float(np.quantile(rmdd[nm], q / 100)) for q in (5, 50, 95)},
               "invested_mean": float(rinv[nm].mean()), "n_pos_mean": float(rnpos[nm].mean()),
               "stop_share_mean": float(np.nanmean(rstop[nm])), "rebuy_share": float(rreb[nm].sum() / max(rnpos[nm].sum(), 1.0)),
               "ranked_ann_log": lv["ann_log"], "ranked_cagr": lv["cagr"], "ranked_mdd": lv["mdd"],
               "ranked_pctile": float((rcagr[nm] < lv["cagr"]).mean()), "ranked_mdd_pctile": float((rmdd[nm] < lv["mdd"]).mean())}
        for i, (pn, lo, hi) in enumerate(A.PERIODS[mk]):
            mask = A.sub_mask(dates, lo, hi)
            sub = a64[:, mask].sum(axis=1) / (mask.sum() / spy)
            rec[f"p{i}_ann_log_mean"] = float(sub.mean())
            rec[f"p{i}_ranked_pctile"] = float((sub < lv[f"p{i}_ann_log"]).mean())
        if nm == "W8":
            # 작은 풀을 뺀 달만으로
            sub = a64[:, ok_mask].sum(axis=1) / (ok_mask.sum() / spy) if ok_mask.any() else np.full(n_seeds, np.nan)
            mine = A.ann(R["W8"][ok_mask], spy) if ok_mask.any() else np.nan
            st64 = st_r.astype(np.float64)
            st_cagr = np.exp(st64.sum(axis=1)) ** (1.0 / years) - 1.0
            rec.update(n_months=len(M.top), small_pool_months=len(small), n_top_mean=n_top_mean, n_pool_mean=n_pool_mean,
                       okpool_ranked_ann=mine, okpool_rand_ann_mean=float(np.nanmean(sub)), okpool_pctile=float((sub < mine).mean()),
                       okpool_years=float(ok_mask.sum() / spy),
                       sticky_cagr_mean=float(st_cagr.mean()), sticky_cagr_p05=float(np.quantile(st_cagr, .05)),
                       sticky_cagr_p50=float(np.quantile(st_cagr, .5)), sticky_cagr_p95=float(np.quantile(st_cagr, .95)),
                       sticky_pctile=float((st_cagr < lv["cagr"]).mean()), sticky_rebuy_share=float(st_reb.sum() / max(st_npos.sum(), 1.0)),
                       sticky_n_pos_mean=float(st_npos.mean()), ranked_rebuy_share=extra["W8"]["rebuy_share"],
                       ranked_re60_share=extra["W8"]["re60_share"],
                       top_overlap=float(np.mean([len({c.ticker for c in a_} & {c.ticker for c in b_}) / max(1, len(b_))
                                                  for a_, b_ in zip(M.top[:-1], M.top[1:])])))
        rand_levels.append(rec)
    rmean["STICKY"] = st_r.astype(np.float64).mean(axis=0)
    for nm in ("W2", "W2s"):      # 묶음 계좌의 무작위 기댓값 = 풀 전체
        lv = next(x for x in levels if x["account"] == nm)
        rand_levels.append({**tag, "account": nm, "n_seeds": 0, "ann_log_mean": lv["ann_log"], "cagr_mean": lv["cagr"],
                            "cagr_p50": lv["cagr"], "mdd_p50": lv["mdd"], "invested_mean": lv["invested_mean"],
                            **{f"p{i}_ann_log_mean": lv[f"p{i}_ann_log"] for i in range(len(A.PERIODS[mk]))}})

    # ---- 폭포 단계
    steps = []
    for i in range(1, len(CHAIN)):
        a, b = CHAIN[i], CHAIN[i - 1]
        rec = {**tag, "step": i, "to": a, "from": b, "label": LABEL[a], **contrast(R[a], R[b], M, bm, subbm)}
        rec["d_invested"] = extra[a]["invested_mean"] - extra[b]["invested_mean"]
        rec["invested_to"] = extra[a]["invested_mean"]
        ra_, rb_ = RCHAIN[i], RCHAIN[i - 1]
        if ra_ != rb_:
            rc = contrast(rmean[ra_], rmean[rb_], M, bm, None)
            rec.update({f"rand_{k}": v for k, v in rc.items() if k in ("d_ret", "d_ret_lo", "d_ret_hi") or k.endswith("_d_ret")})
            if ra_ in rann and rb_ in rann:
                dd = rann[ra_] - rann[rb_]
                rec.update(rand_share_pos=float((dd > 0).mean()), rand_d_mdd_mean=float((rmdd[ra_] - rmdd[rb_]).mean()),
                           rand_share_mdd_deeper=float((rmdd[ra_] > rmdd[rb_]).mean()))
                rec["rand_d_invested"] = float(rinv[ra_].mean() - rinv[rb_].mean())
            else:
                rec["rand_d_mdd_mean"] = rc["d_mdd"]
        else:
            rec.update(rand_d_ret=0.0)
        steps.append(rec)
    for i in range(2, len(CHAIN)):               # 순위 − 무작위(같은 단계)
        a, ra_ = CHAIN[i], RCHAIN[i]
        steps.append({**tag, "step": 100 + i, "to": a, "from": f"무작위({ra_})", "label": f"순위 − 무작위 @ {a}",
                      **contrast(R[a], rmean[ra_], M, bm, subbm)})
    for j, (a, b) in enumerate(MEMO):
        rec = {**tag, "step": 200 + j, "to": a, "from": b, "label": f"{LABEL.get(a, a)} − {LABEL.get(b, b)}", **contrast(R[a], R[b], M, bm, None)}
        rec["d_invested"] = extra[a]["invested_mean"] - extra[b]["invested_mean"]
        if a in rann and b in rann:
            dd = rann[a] - rann[b]
            rec.update(rand_d_ret=float(dd.mean()), rand_share_pos=float((dd > 0).mean()),
                       rand_d_mdd_mean=float((rmdd[a] - rmdd[b]).mean()), rand_share_mdd_deeper=float((rmdd[a] > rmdd[b]).mean()))
        steps.append(rec)

    # ---- 하나씩 끈 것·레버
    cons = []
    for nm, a, b in CONTRASTS:
        rec = {**tag, "contrast": nm, "a": a, "b": b, **contrast(R[a], R[b], M, bm, subbm)}
        rec["d_invested"] = extra[a]["invested_mean"] - extra[b]["invested_mean"]
        rec["n_pos_a"], rec["n_pos_b"] = extra[a]["n_pos"], extra[b]["n_pos"]
        dd = rann[a] - rann[b]
        rc = contrast(rmean[a], rmean[b], M, bm, None)
        rec.update(rand_d_ret=float(dd.mean()), rand_share_pos=float((dd > 0).mean()), rand_d_ret_p05=float(np.quantile(dd, 0.05)),
                   rand_d_ret_p95=float(np.quantile(dd, 0.95)), rand_d_mdd_mean=float((rmdd[a] - rmdd[b]).mean()),
                   rand_share_mdd_deeper=float((rmdd[a] > rmdd[b]).mean()), randmean_d_ret=rc["d_ret"],
                   randmean_lo=rc["d_ret_lo"], randmean_hi=rc["d_ret_hi"], rand_d_invested=float(rinv[a].mean() - rinv[b].mean()),
                   **{f"rand_p{i}_d_ret": rc[f"p{i}_d_ret"] for i in range(len(A.PERIODS[mk]))})
        cons.append(rec)
    cons.append({**tag, "contrast": "손절가 기준 = 신호일 종가", "a": "W8_sig", "b": "W8", **contrast(R["W8_sig"], R["W8"], M, bm, subbm),
                 "n_pos_a": extra["W8_sig"]["n_pos"], "n_pos_b": extra["W8"]["n_pos"]})
    for nm, a, b in (("운영 계좌 − 지수", "W8", "W0"), ("현금을 지수에 넣은 계좌 − 지수", "CASH_IDX", "W0"),
                     ("풀 전액 투자 − 지수", "W2", "W0"), ("폭락주 전체 전액 투자 − 지수", "W1", "W0")):
        cons.append({**tag, "contrast": nm, "a": a, "b": b, **contrast(R[a], R[b], M, bm, subbm)})
    for nm, a, rb_ in (("운영 계좌 − 무작위 평균", "W8", "W8"), ("현금→지수: 순위 − 무작위 평균", "CASH_IDX", "CASH_IDX"),
                       ("손절 끔: 순위 − 무작위 평균", "L_NOSTOP", "L_NOSTOP"), ("재진입 금지: 순위 − 무작위 평균", "NOREENTRY", "W8"),
                       ("운영 계좌 − 재진입을 맞춘 무작위 평균", "W8", "STICKY")):
        cons.append({**tag, "contrast": nm, "a": a, "b": f"무작위({rb_})", **contrast(R[a], rmean[rb_], M, bm, subbm)})
    cons.append({**tag, "contrast": "무작위 평균: 현금을 지수에 넣은 계좌 − 지수", "a": "무작위(CASH_IDX)", "b": "W0",
                 **contrast(rmean["CASH_IDX"], R["W0"], M, bm, subbm)})
    cons.append({**tag, "contrast": "무작위 평균: 운영 규칙 − 지수", "a": "무작위(W8)", "b": "W0", **contrast(rmean["W8"], R["W0"], M, bm, subbm)})

    # ---- 현금: 항등식 분해(일별 단순수익의 합, 연 환산)
    b0 = ranked["W8"]
    eq, inv, buy = b0["equity"], b0["inv_val"], b0["buy_val"]
    idx = eqs["W0"]
    ri = idx[1:] / idx[:-1] - 1.0
    ra = eq[1:] / eq[:-1] - 1.0
    w = np.minimum((inv[:-1] + buy[1:]) / eq[:-1], 1.0)          # 그날 일한 돈 ÷ 전날 자산
    held = w > 1e-12
    r_inv = np.where(held, ra / np.where(held, w, 1.0), 0.0)      # 투자된 돈 1원당 그날 수익
    cash_rows = []
    for nm, lo, hi in [("전체", str(pd.Timestamp(dates[0]).date()), "2027-01-01")] + [(p[0], p[1], p[2]) for p in A.PERIODS[mk]]:
        m = A.sub_mask(dates, lo, hi)
        yrs = m.sum() / spy
        cash_rows.append({**tag, "period": nm, "years": yrs, "index_sum": float(ri[m].sum() / yrs), "account_sum": float(ra[m].sum() / yrs),
                          "gap": float((ri[m] - ra[m]).sum() / yrs), "idle_cash_part": float(((1 - w[m]) * ri[m]).sum() / yrs),
                          "invested_part": float((w[m] * (ri[m] - r_inv[m])).sum() / yrs), "avg_w": float(w[m].mean()),
                          "invested_money_ret_ann": float((w[m] * r_inv[m]).sum() / max(w[m].sum(), 1e-12) * spy),
                          "index_on_same_days_ann": float((w[m] * ri[m]).sum() / max(w[m].sum(), 1e-12) * spy)})
    if primary:
        eqdf = pd.DataFrame({"date": pd.DatetimeIndex(dates).strftime("%Y-%m-%d"), **{nm: eq_ for nm, eq_ in eqs.items()},
                             **{f"RAND_{nm}": np.exp(np.concatenate([[0.0], np.cumsum(rmean[nm])])) for nm in ("W5", "W6", "W7", "W8", "CASH_IDX")}})
        eqdf.round(5).to_csv(A.EXP / f"attr_equity_{mk}.csv", index=False)
    aud = pd.DataFrame(M.all_audit)
    meta = {**tag, "years": years, "n_days": len(dates), "n_months": len(M.dates), "seeds": n_seeds, "spy": spy,
            "start": str(pd.Timestamp(dates[0]).date()), "end": str(pd.Timestamp(dates[-1]).date()), "index": M.index_name,
            "periods": [p[0] for p in A.PERIODS[mk]],
            "period_months": [int(sum(1 for d in M.dates if pd.Timestamp(lo) <= d < pd.Timestamp(hi))) for _, lo, hi in A.PERIODS[mk]],
            "all_audit": {k: int(aud[k].sum()) for k in ("n_panel", "n_all", "no_series", "stale", "no_entry")},
            "n_top_mean": n_top_mean, "n_pool_mean": n_pool_mean, "small_pool_months": len(small),
            "small_pool_dates": [str(M.dates[k].date()) for k in small][:60], "b0_trades": b0["n_pos"]}
    del rr, st_r
    gc.collect()

    # ---- 옆줄: 운영 컷 순서(전체에서 15위를 자른 뒤 재무가 빈 종목을 떨어뜨린다)
    M.set_line(day, rank, "ops")
    ops_extra = {"n_top_mean_ops": float(np.mean([len(x) for x in M.top])), "months_no_candidates_ops": int(sum(1 for x in M.top if not x)),
                 "top_missing_fund_mean": float(M.audit["top_missing_fund"].mean())}
    meta.update(ops_extra)
    for nm, sk in (("W3", None), ("W4", C.STOP_K)):
        s = M.sleeves(M.top, sk)
        levels.append({**tag, "account": nm + "_ops", "label": LABEL[nm + "_ops"], **level(s["equity"], M), "kind": "sleeve",
                       "invested_mean": float(s["invested"].mean()), "n_pos": s["n_pos"], "names_per_month": ops_extra["n_top_mean_ops"]})
    for nm in ("W5", "W6", "W7", "W8"):
        r = M.run_x(ENGINE[nm], M.ranked(), detail=True)
        levels.append({**tag, "account": nm + "_ops", "label": LABEL[nm + "_ops"], **level(r["equity"], M), "kind": "engine",
                       "invested_mean": r["invested_mean"], "n_pos": r["n_pos"],
                       "stop_share": r["n_stop"] / r["n_closed"] if r["n_closed"] else np.nan,
                       "months_bought": int(sum(1 for t in r["trace"] if t["bought"] > 0)),
                       "rebuy_share": r["n_rebuy"] / r["n_pos"] if r["n_pos"] else np.nan})
        if nm == "W8":
            cons.append({**tag, "contrast": "운영 컷 순서(15위를 먼저 자름)", "a": "W8_ops", "b": "W8",
                         **contrast(C.logret(r["equity"]), R["W8"], M, bm, subbm), "n_pos_a": r["n_pos"], "n_pos_b": extra["W8"]["n_pos"]})
    M.set_line(day, rank, "study")
    print(f"  [{mk} {ln}] W8 연 {next(x for x in levels if x['account'] == 'W8')['cagr']:+.4f} · 무작위 평균 "
          f"{next(x for x in rand_levels if x['account'] == 'W8')['cagr_mean']:+.4f} · 시드 {n_seeds} · {time.time() - t0:.0f}s", flush=True)
    return {"levels": levels, "steps": steps, "random": rand_levels, "contrasts": cons, "cash": cash_rows, "meta": meta}


def lines_summary(st: pd.DataFrame, cn: pd.DataFrame) -> pd.DataFrame:
    """줄 묶음의 부호 요약. '방향'은 그 시장의 모든 줄에서 부호가 같을 때만(+ / −), 아니면 '갈림'."""
    rows = []
    for mk, g in st.groupby("market"):
        for (step, lab), x in g.groupby(["step", "label"], sort=True):
            for what, col in (("순위: 연 수익 차이", "d_ret"), ("순위: 낙폭 차이", "d_mdd"), ("순위: 투자 비중 차이", "d_invested"),
                              ("무작위: 연 수익 차이", "rand_d_ret"), ("무작위: 낙폭 차이", "rand_d_mdd_mean")):
                if col not in x or not x[col].notna().any():
                    continue
                s = A.sign_summary(x[col].tolist())
                pr = x[x["primary"]]
                rows.append({"market": mk, "kind": "step" if step < 200 else "memo", "key": int(step), "label": lab, "what": what, **s,
                             "primary": float(pr[col].iloc[0]) if len(pr) else np.nan,
                             "by_line": "; ".join(f"{l}={v * 100:+.1f}" for l, v in zip(x["line"], x[col]) if np.isfinite(v))})
    for mk, g in cn.groupby("market"):
        for lab, x in g.groupby("contrast", sort=False):
            for what, col in (("순위: 연 수익 차이", "d_ret"), ("순위: 낙폭 차이", "d_mdd"), ("무작위: 연 수익 차이", "rand_d_ret"),
                              ("무작위: 낙폭 차이", "rand_d_mdd_mean")):
                if col not in x or not x[col].notna().any():
                    continue
                s = A.sign_summary(x[col].tolist())
                pr = x[x["primary"]]
                rows.append({"market": mk, "kind": "contrast", "key": 0, "label": lab, "what": what, **s,
                             "primary": float(pr[col].iloc[0]) if len(pr) else np.nan,
                             "by_line": "; ".join(f"{l}={v * 100:+.1f}" for l, v in zip(x["line"], x[col]) if np.isfinite(v))})
    return pd.DataFrame(rows)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--markets", nargs="+", default=["KR", "US"])
    ap.add_argument("--seeds", type=int, default=1000, help="주 줄(월말 · 운영 ATR 순위)의 무작위 시드 수")
    ap.add_argument("--seeds-other", type=int, default=300, help="나머지 줄의 무작위 시드 수")
    ap.add_argument("--summary-only", action="store_true", help="저장된 단계·대비 표에서 줄 묶음 요약만 다시 만든다")
    args = ap.parse_args()
    if args.summary_only:
        st, cn = pd.read_csv(A.EXP / "attr_waterfall_steps.csv"), pd.read_csv(A.EXP / "attr_contrasts.csv")
        lines_summary(st, cn).round(5).to_csv(A.EXP / "attr_lines_summary.csv", index=False)
        return 0
    res = []
    for mk in args.markets:
        t0 = time.time()
        M = A.AMarket(mk)
        print(f"[{mk}] 적재 {time.time() - t0:.0f}s · 지수 = {M.index_name}", flush=True)
        for i, (day, rank) in enumerate(A.LINES[mk]):
            res.append(run_line(M, day, rank, args.seeds if i == 0 else args.seeds_other, primary=(i == 0)))
        del M
        gc.collect()
    cat = lambda key: pd.DataFrame([r for x in res for r in x[key]])      # noqa: E731
    lv, st, rd, cn, ch = cat("levels"), cat("steps"), cat("random"), cat("contrasts"), cat("cash")
    lv.round(5).to_csv(A.EXP / "attr_waterfall_levels.csv", index=False)
    st.round(5).to_csv(A.EXP / "attr_waterfall_steps.csv", index=False)
    rd.round(5).to_csv(A.EXP / "attr_random_levels.csv", index=False)
    cn.round(5).to_csv(A.EXP / "attr_contrasts.csv", index=False)
    ch.round(5).to_csv(A.EXP / "attr_cash.csv", index=False)
    sm = lines_summary(st, cn)
    sm.round(5).to_csv(A.EXP / "attr_lines_summary.csv", index=False)
    (A.EXP / "attr_waterfall.json").write_text(json.dumps({
        "generated": "2027-01-01", "plan": "exports/attr_plan_2027-01-01.md (보정 1)",
        "bootstrap": {"B": C.BOOT_B, "block_months": C.BOOT_BLOCK, "seed": C.BOOT_SEED, "only_primary_lines": True},
        "seeds": {"primary": args.seeds, "other": args.seeds_other}, "lines": [x["meta"] for x in res]},
        ensure_ascii=False, indent=1, default=float), encoding="utf-8")
    pd.set_option("display.width", 260)
    pd.set_option("display.max_columns", 40)
    pd.set_option("display.max_rows", 400)
    p = lv[lv["account"].isin(CHAIN)]
    print(p.pivot_table(index=["market", "line"], columns="account", values="cagr", sort=False)[CHAIN].round(3).to_string())
    print(sm[(sm["kind"] == "step") & (sm["key"] < 100) & (sm["what"].isin(["순위: 연 수익 차이", "순위: 낙폭 차이"]))]
          [["market", "label", "what", "n", "n_pos", "n_neg", "min", "max", "primary", "direction"]].round(3).to_string())
    print(sm[(sm["kind"] == "contrast")][["market", "label", "what", "n", "n_pos", "n_neg", "min", "max", "primary", "direction"]].round(3).to_string())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
