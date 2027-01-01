#!/usr/bin/env python3
"""attr_waterfall.py — 계획서 §3(폭포) · §6(현금) · §7(재진입, 계좌 단위) · §8(레버, 계좌 단위).

  W0 지수 → W1 폭락주 전체 → W2 게이트 통과 풀 → W3 순위 상위 15(손절 없음) → W4 + 손절   [묶음 계좌, 전액 투자]
  → W5 + 위험 사이징 → W6 + 히트 6%·최대 6종목 → W7 + 레짐 → W8 + 비용 = 운영 계좌 B0      [계좌 시뮬레이터]
  무작위 사슬: W2 / W2s(풀 + 손절) / W5~W8 을 POOL 에서 무작위로 뽑아(시드 0~999) — 구조 대 순위.

출력(exports/): attr_waterfall_levels.csv · attr_waterfall_steps.csv · attr_random_levels.csv · attr_contrasts.csv ·
  attr_cash.csv · attr_equity_{KR,US}.csv · attr_waterfall.json
  python backtest/attr_waterfall.py [--seeds 1000] [--markets KR US]
"""
from __future__ import annotations

import argparse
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
CHAIN = ["W0", "W1", "W2", "W3", "W4", "W5", "W6", "W7", "W8"]
RCHAIN = ["W0", "W2", "W2", "W2", "W2s", "W5", "W6", "W7", "W8"]      # 무작위 사슬에서 같은 자리에 오는 계좌
LABEL = {
    "W0": "지수 보유", "W1": "폭락주 전체, 전액 투자", "W2": "게이트 통과 풀", "W3": "순위 상위 15, 손절 없음", "W4": "+ 손절",
    "W5": "+ 위험 사이징", "W6": "+ 히트 6%·최대 6종목", "W7": "+ 레짐", "W8": "+ 비용 = 운영 계좌",
    "W1f": "재무 4신호가 있는 종목 전체", "W3_6": "순위 상위 6", "W3_30": "순위 상위 30", "W3_50": "순위 상위 50",
    "W2s": "풀 + 손절", "W3w": "상위 15, 위험 사이징 비중(손절 없음)", "W4w": "상위 15 + 손절, 위험 사이징 비중",
    "W5a": "W5에서 트랜치 없이", "W6a": "W5 + 최대 6종목만", "W6b": "W5 + 히트만",
    "W4x": "상위 15 + 손절, 투자된 돈 1원당", "W2sx": "풀 + 손절, 투자된 돈 1원당",
}
CONTRASTS = [  # (이름, a, b, 설명) — a − b
    ("손절 끔", "L_NOSTOP", "W8", "운영 계좌에서 손절만 끈다(NOSTOP)"),
    ("트랜치 끔", "L_NOTRANCHE", "W8", "절반씩 두 번 대신 한 번에"),
    ("히트 한도 끔", "L_HEAT_OFF", "W8", "HEAT_OFF"),
    ("최대 6종목 끔", "L_MAX_OFF", "W8", "보유 수 상한 없음(히트 6%는 그대로)"),
    ("레짐 끔", "L_REG_OFF", "W8", "REG_OFF"),
    ("비용 0", "W7", "W8", ""),
    ("쉬는 현금 → 지수", "CASH_IDX", "W8", "쉬는 현금이 지수의 그날 수익을 번다"),
    ("쉬는 현금 → 연 3%", "CASH_3", "W8", ""),
    ("재진입 금지(60거래일)", "NOREENTRY", "W8", "손절 체결 뒤 60거래일 안에는 같은 종목을 다시 사지 않는다"),
    ("손절 4×ATR", "S40", "W8", "수량도 4×ATR 기준"),
    ("손절 7×ATR", "S70", "W8", "수량도 7×ATR 기준"),
]


def level(eq: np.ndarray, dates: np.ndarray, mk: str) -> dict:
    m = C.level_metrics(eq, dates)
    r = C.logret(eq)
    out = {"ann_log": m["ann_log"], "cagr": m["cagr"], "vol": m["vol"], "mdd": m["mdd"], "total": m["total"]}
    for i, (nm, lo, hi) in enumerate(A.PERIODS[mk]):
        mask = A.sub_mask(dates, lo, hi)
        out[f"p{i}_ann_log"] = A.ann_log(r[mask])
        out[f"p{i}_mdd"] = C.mdd_from_logret(r[mask])
    return out


def contrast(ra, rb, days, dates, mk, subdays) -> dict:
    c = C.boot_contrast(ra, rb, days)
    out = {k: c[k] for k in ("d_ret", "d_ret_lo", "d_ret_hi", "mde", "p_pos", "d_mdd", "d_mdd_lo", "d_mdd_hi")}
    d = ra - rb
    for i, (nm, lo, hi) in enumerate(A.PERIODS[mk]):
        mask = A.sub_mask(dates, lo, hi)
        out[f"p{i}_d_ret"] = A.ann_log(d[mask])
        sd = subdays[i]
        if sd:
            bs = np.array([d[ix].sum() / (len(ix) / 252.0) for ix in sd])
            out[f"p{i}_lo"], out[f"p{i}_hi"] = float(np.quantile(bs, 0.025)), float(np.quantile(bs, 0.975))
        out[f"p{i}_d_mdd"] = C.mdd_from_logret(ra[mask]) - C.mdd_from_logret(rb[mask])
    yrs = pd.Series(d, index=pd.DatetimeIndex(dates[1:])).groupby(lambda x: x.year).sum()
    out["years_pos"], out["years_n"] = int((yrs > 0).sum()), int(len(yrs))
    return out


def run_market(mk: str, n_seeds: int) -> dict:
    t0 = time.time()
    M = A.AMarket(mk)
    d0 = M.cp[0]
    dates = M.cal[d0:]
    days = M.boot_days()
    subdays = [A.sub_boot_days(M, lo, hi) for _, lo, hi in A.PERIODS[mk]]
    years = float((dates[-1] - dates[0]) / np.timedelta64(1, "D")) / 365.25
    print(f"[{mk}] 적재 {time.time() - t0:.0f}s · {len(dates)}거래일 · {years:.2f}년", flush=True)

    eqs: dict[str, np.ndarray] = {}
    extra: dict[str, dict] = {}
    eqs["W0"] = M.bench[d0:] / M.bench[d0]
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
        if nm in ("W4", "W2s"):                  # 참고: 같은 묶음에서 "투자된 돈 1원당" 수익만 이어 붙인 곡선
            eqs[nm + "x"] = s["equity_invested_only"]
            extra[nm + "x"] = {"kind": "sleeve_invested_only", "invested_mean": 1.0, "n_pos": s["n_pos"]}
    ranked = {}
    for nm, cfg in ENGINE.items():
        r = M.run_x(cfg, M.ranked(), detail=True)
        ranked[nm] = r
        eqs[nm] = r["equity"]
        tr = pd.DataFrame(r["trades"])
        extra[nm] = {"kind": "engine", "invested_mean": r["invested_mean"], "n_pos": r["n_pos"],
                     "stop_share": r["n_stop"] / r["n_closed"] if r["n_closed"] else np.nan,
                     "days_invested": float((r["invested"] > 1e-9).mean()), "cost_per_year": r["cost_paid"] / years,
                     "cash_income_per_year": r["cash_income"] / years, "min_cash": r["min_cash"],
                     "identity_gap": r["identity_gap"], "months_bought": int(sum(1 for t in r["trace"] if t["bought"] > 0)),
                     "avg_names_held": float(np.mean([t["n_hold"] for t in r["trace"]])),
                     "mean_pos_ret": float(tr["ret"].mean()) if len(tr) else np.nan,
                     "blocked_reentry": int(sum(t["blocked_reentry"] for t in r["trace"]))}
    R = {nm: C.logret(eq) for nm, eq in eqs.items()}
    levels = [{"market": mk, "account": nm, "label": LABEL.get(nm, nm), **level(eq, dates, mk), **extra[nm]} for nm, eq in eqs.items()]
    print(f"[{mk}] 순위·묶음 계좌 {time.time() - t0:.0f}s", flush=True)

    # ---- 무작위 계좌
    nr = len(dates) - 1
    rr = {nm: np.empty((n_seeds, nr), dtype=np.float32) for nm in ENGINE}
    rinv = {nm: np.empty(n_seeds) for nm in ENGINE}
    rnpos = {nm: np.empty(n_seeds) for nm in ENGINE}
    rstop = {nm: np.empty(n_seeds) for nm in ENGINE}
    t1 = time.time()
    for seed in range(n_seeds):
        pk = M.random(seed)
        for nm, cfg in ENGINE.items():
            r = M.run_x(cfg, pk)
            rr[nm][seed] = C.logret(r["equity"])
            rinv[nm][seed], rnpos[nm][seed] = r["invested_mean"], r["n_pos"]
            rstop[nm][seed] = r["n_stop"] / r["n_closed"] if r["n_closed"] else np.nan
        if (seed + 1) % 100 == 0:
            print(f"  [{mk}] 무작위 {seed + 1}/{n_seeds}  {time.time() - t1:.0f}s", flush=True)
    rmean = {nm: a.astype(np.float64).mean(axis=0) for nm, a in rr.items()}
    rmean["W2"], rmean["W2s"], rmean["W0"] = R["W2"], R["W2s"], R["W0"]
    rann, rmdd, rcagr = {}, {}, {}
    rand_levels = []
    for nm, a in rr.items():
        a64 = a.astype(np.float64)
        tot = a64.sum(axis=1)
        rann[nm] = tot / (nr / 252.0)
        rcagr[nm] = np.exp(tot) ** (1.0 / years) - 1.0
        cum = np.concatenate([np.zeros((n_seeds, 1)), np.cumsum(a64, axis=1)], axis=1)
        rmdd[nm] = 1.0 - np.exp(-(np.maximum.accumulate(cum, axis=1) - cum).max(axis=1))
        lv = next(x for x in levels if x["account"] == nm)
        rec = {"market": mk, "account": nm, "n_seeds": n_seeds, "ann_log_mean": float(rann[nm].mean()),
               "cagr_mean": float(rcagr[nm].mean()),
               **{f"cagr_p{q:02d}": float(np.quantile(rcagr[nm], q / 100)) for q in (5, 25, 50, 75, 95)},
               "ann_log_sd": float(rann[nm].std(ddof=1)),
               **{f"mdd_p{q:02d}": float(np.quantile(rmdd[nm], q / 100)) for q in (5, 50, 95)},
               "invested_mean": float(rinv[nm].mean()), "n_pos_mean": float(rnpos[nm].mean()),
               "stop_share_mean": float(np.nanmean(rstop[nm])),
               "ranked_ann_log": lv["ann_log"], "ranked_cagr": lv["cagr"], "ranked_mdd": lv["mdd"],
               "ranked_pctile": float((rcagr[nm] < lv["cagr"]).mean()), "ranked_mdd_pctile": float((rmdd[nm] < lv["mdd"]).mean())}
        for i, (pn, lo, hi) in enumerate(A.PERIODS[mk]):
            mask = A.sub_mask(dates, lo, hi)
            sub = a64[:, mask].sum(axis=1) / (mask.sum() / 252.0)
            rec[f"p{i}_ann_log_mean"] = float(sub.mean())
            rec[f"p{i}_ranked_pctile"] = float((sub < lv[f"p{i}_ann_log"]).mean())
        rand_levels.append(rec)
    for nm in ("W2", "W2s"):      # 묶음 계좌의 무작위 기댓값 = 풀 전체
        lv = next(x for x in levels if x["account"] == nm)
        rand_levels.append({"market": mk, "account": nm, "n_seeds": 0, "ann_log_mean": lv["ann_log"], "cagr_mean": lv["cagr"],
                            "cagr_p50": lv["cagr"], "mdd_p50": lv["mdd"], "invested_mean": lv["invested_mean"],
                            **{f"p{i}_ann_log_mean": lv[f"p{i}_ann_log"] for i in range(len(A.PERIODS[mk]))}})

    # ---- 폭포 단계
    steps = []
    for i in range(1, len(CHAIN)):
        a, b = CHAIN[i], CHAIN[i - 1]
        rec = {"market": mk, "step": i, "to": a, "from": b, "label": LABEL[a], **contrast(R[a], R[b], days, dates, mk, subdays)}
        la, lb = extra[a], extra[b]
        rec["d_invested"] = la["invested_mean"] - lb["invested_mean"]
        rec["invested_to"] = la["invested_mean"]
        ra_, rb_ = RCHAIN[i], RCHAIN[i - 1]
        if ra_ != rb_:
            rc = contrast(rmean[ra_], rmean[rb_], days, dates, mk, subdays)
            rec.update({f"rand_{k}": v for k, v in rc.items() if k in ("d_ret", "d_ret_lo", "d_ret_hi") or k.endswith("_d_ret")})
            if ra_ in rann and rb_ in rann:
                dd = rann[ra_] - rann[rb_]
                rec.update(rand_share_pos=float((dd > 0).mean()), rand_d_mdd_mean=float((rmdd[ra_] - rmdd[rb_]).mean()),
                           rand_share_mdd_deeper=float((rmdd[ra_] > rmdd[rb_]).mean()))
                rec["rand_d_invested"] = float(rinv[ra_].mean() - rinv[rb_].mean())
        else:
            rec.update(rand_d_ret=0.0)
        steps.append(rec)
    # 순위 − 무작위(같은 단계)
    for i in range(2, len(CHAIN)):
        a, ra_ = CHAIN[i], RCHAIN[i]
        rc = contrast(R[a], rmean[ra_], days, dates, mk, subdays)
        steps.append({"market": mk, "step": 100 + i, "to": a, "from": f"무작위({ra_})", "label": f"순위 − 무작위 @ {a}", **rc})
    # 참고 행(앞 계좌 대비)
    memo = [("W1f", "W1"), ("W2", "W1f"), ("W3_6", "W3"), ("W3_30", "W3"), ("W3_50", "W3"), ("W3_50", "W2"), ("W3_30", "W2"),
            ("W2s", "W2"), ("W3w", "W3"), ("W4w", "W4"), ("W5", "W4w"), ("W5a", "W5"), ("W6a", "W5"), ("W6b", "W5"), ("W6", "W6a"), ("W6", "W6b"),
            ("W4", "W2s"), ("W3", "W2"), ("W4x", "W3"), ("W4", "W4x"), ("W2sx", "W2"), ("W2s", "W2sx"), ("W4x", "W2sx")]
    for j, (a, b) in enumerate(memo):
        rec = {"market": mk, "step": 200 + j, "to": a, "from": b, "label": f"{LABEL.get(a, a)} − {LABEL.get(b, b)}",
               **contrast(R[a], R[b], days, dates, mk, subdays)}
        rec["d_invested"] = extra[a]["invested_mean"] - extra[b]["invested_mean"]
        if a in rann and b in rann:
            dd = rann[a] - rann[b]
            rec.update(rand_d_ret=float(dd.mean()), rand_share_pos=float((dd > 0).mean()),
                       rand_d_mdd_mean=float((rmdd[a] - rmdd[b]).mean()), rand_share_mdd_deeper=float((rmdd[a] > rmdd[b]).mean()))
        steps.append(rec)

    # ---- 하나씩 끈 것·레버
    cons = []
    for nm, a, b, note in CONTRASTS:
        rec = {"market": mk, "contrast": nm, "a": a, "b": b, "note": note, **contrast(R[a], R[b], days, dates, mk, subdays)}
        rec["d_invested"] = extra[a]["invested_mean"] - extra[b]["invested_mean"]
        rec["n_pos_a"], rec["n_pos_b"] = extra[a]["n_pos"], extra[b]["n_pos"]
        dd = rann[a] - rann[b]
        rc = contrast(rmean[a], rmean[b], days, dates, mk, subdays)
        rec.update(rand_d_ret=float(dd.mean()), rand_share_pos=float((dd > 0).mean()), rand_d_ret_p05=float(np.quantile(dd, 0.05)),
                   rand_d_ret_p95=float(np.quantile(dd, 0.95)), rand_d_mdd_mean=float((rmdd[a] - rmdd[b]).mean()),
                   rand_share_mdd_deeper=float((rmdd[a] > rmdd[b]).mean()), randmean_d_ret=rc["d_ret"],
                   randmean_lo=rc["d_ret_lo"], randmean_hi=rc["d_ret_hi"],
                   rand_d_invested=float(rinv[a].mean() - rinv[b].mean()),
                   **{f"rand_p{i}_d_ret": rc[f"p{i}_d_ret"] for i in range(len(A.PERIODS[mk]))})
        cons.append(rec)
    # 지수 대비·무작위 대비(수준)
    for nm, a, b in (("운영 계좌 − 지수", "W8", "W0"), ("현금을 지수에 넣은 계좌 − 지수", "CASH_IDX", "W0")):
        cons.append({"market": mk, "contrast": nm, "a": a, "b": b, "note": "", **contrast(R[a], R[b], days, dates, mk, subdays)})
    for nm, a in (("운영 계좌 − 무작위 평균", "W8"), ("현금→지수: 순위 − 무작위 평균", "CASH_IDX"), ("손절 끔: 순위 − 무작위 평균", "L_NOSTOP")):
        cons.append({"market": mk, "contrast": nm, "a": a, "b": f"무작위({a})", "note": "",
                     **contrast(R[a], rmean[a], days, dates, mk, subdays)})
    cons.append({"market": mk, "contrast": "무작위 평균: 현금을 지수에 넣은 계좌 − 지수", "a": "무작위(CASH_IDX)", "b": "W0", "note": "",
                 **contrast(rmean["CASH_IDX"], R["W0"], days, dates, mk, subdays)})
    cons.append({"market": mk, "contrast": "무작위 평균: 운영 규칙 − 지수", "a": "무작위(W8)", "b": "W0", "note": "",
                 **contrast(rmean["W8"], R["W0"], days, dates, mk, subdays)})

    # ---- 현금: 항등식 분해(일별 단순수익의 합)
    b0 = ranked["W8"]
    eq, inv, buy = b0["equity"], b0["inv_val"], b0["buy_val"]
    idx = eqs["W0"]
    ri = idx[1:] / idx[:-1] - 1.0
    ra = eq[1:] / eq[:-1] - 1.0
    w = (inv[:-1] + buy[1:]) / eq[:-1]                       # 그날 일한 돈 ÷ 전날 자산
    w = np.minimum(w, 1.0)
    held = w > 1e-12
    r_inv = np.where(held, ra / np.where(held, w, 1.0), 0.0)  # 투자된 돈 1원당 그날 수익
    cash_rows = []
    for nm, lo, hi in [("전체", str(pd.Timestamp(dates[0]).date()), "2027-01-01")] + [(p[0], p[1], p[2]) for p in A.PERIODS[mk]]:
        m = A.sub_mask(dates, lo, hi)
        yrs = m.sum() / 252.0
        cash_rows.append({"market": mk, "period": nm, "years": yrs,
                          "index_sum": float(ri[m].sum() / yrs), "account_sum": float(ra[m].sum() / yrs),
                          "gap": float((ri[m] - ra[m]).sum() / yrs),
                          "idle_cash_part": float(((1 - w[m]) * ri[m]).sum() / yrs),
                          "invested_part": float((w[m] * (ri[m] - r_inv[m])).sum() / yrs),
                          "avg_w": float(w[m].mean()),
                          "invested_money_ret_ann": float((w[m] * r_inv[m]).sum() / max(w[m].sum(), 1e-12) * 252.0),
                          "index_on_same_days_ann": float((w[m] * ri[m]).sum() / max(w[m].sum(), 1e-12) * 252.0)})
    # ---- 곡선
    eqdf = pd.DataFrame({"date": pd.DatetimeIndex(dates).strftime("%Y-%m-%d"), **{nm: eq_ for nm, eq_ in eqs.items()},
                         **{f"RAND_{nm}": np.exp(np.concatenate([[0.0], np.cumsum(rmean[nm])])) for nm in ("W5", "W6", "W7", "W8", "CASH_IDX")}})
    eqdf.round(5).to_csv(A.EXP / f"attr_equity_{mk}.csv", index=False)
    tr = pd.DataFrame(b0["trades"])
    print(f"[{mk}] 끝 {time.time() - t0:.0f}s", flush=True)
    return {"levels": levels, "steps": steps, "random": rand_levels, "contrasts": cons, "cash": cash_rows,
            "meta": {"market": mk, "years": years, "n_days": len(dates), "n_months": len(M.dates), "seeds": n_seeds,
                     "start": str(pd.Timestamp(dates[0]).date()), "end": str(pd.Timestamp(dates[-1]).date()),
                     "periods": [p[0] for p in A.PERIODS[mk]],
                     "period_months": [int(sum(1 for d in M.dates if pd.Timestamp(lo) <= d < pd.Timestamp(hi))) for _, lo, hi in A.PERIODS[mk]],
                     "all_audit": {k: int(pd.DataFrame(M.all_audit)[k].sum()) for k in ("n_panel", "n_all", "no_series", "stale", "no_entry")},
                     "b0_trades": len(tr)}}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--markets", nargs="+", default=["KR", "US"])
    ap.add_argument("--seeds", type=int, default=1000)
    args = ap.parse_args()
    res = {mk: run_market(mk, args.seeds) for mk in args.markets}
    cat = lambda key: pd.DataFrame([r for mk in args.markets for r in res[mk][key]])      # noqa: E731
    lv, st, rd, cn, ch = cat("levels"), cat("steps"), cat("random"), cat("contrasts"), cat("cash")
    lv.round(5).to_csv(A.EXP / "attr_waterfall_levels.csv", index=False)
    st.round(5).to_csv(A.EXP / "attr_waterfall_steps.csv", index=False)
    rd.round(5).to_csv(A.EXP / "attr_random_levels.csv", index=False)
    cn.round(5).to_csv(A.EXP / "attr_contrasts.csv", index=False)
    ch.round(5).to_csv(A.EXP / "attr_cash.csv", index=False)
    (A.EXP / "attr_waterfall.json").write_text(json.dumps({"generated": "2027-01-01", "plan": "exports/attr_plan_2027-01-01.md",
                                                           "bootstrap": {"B": C.BOOT_B, "block_months": C.BOOT_BLOCK, "seed": C.BOOT_SEED},
                                                           "meta": {mk: res[mk]["meta"] for mk in args.markets}},
                                                          ensure_ascii=False, indent=1), encoding="utf-8")
    pd.set_option("display.width", 260)
    pd.set_option("display.max_columns", 40)
    pd.set_option("display.max_rows", 300)
    print(lv[["market", "account", "ann_log", "cagr", "mdd", "invested_mean", "n_pos", "stop_share"]].round(3).to_string())
    print(st[["market", "step", "to", "from", "d_ret", "d_ret_lo", "d_ret_hi", "d_mdd", "d_mdd_lo", "d_mdd_hi", "d_invested", "rand_d_ret", "rand_share_pos"]].round(3).to_string())
    print(cn[["market", "contrast", "d_ret", "d_ret_lo", "d_ret_hi", "d_mdd", "rand_d_ret", "rand_share_pos", "rand_d_mdd_mean"]].round(3).to_string())
    print(ch.round(3).to_string())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
