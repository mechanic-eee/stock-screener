#!/usr/bin/env python3
"""premise_us_accounts.py — 전제 검증(미국) Q2·Q3의 계좌: 모집단별 순위 계좌, 같은 풀의 무작위 계좌, 고정 후보 둘, 한 종목 빼기. 네트워크 없음.

  python backtest/premise_us_accounts.py --data <큰 자료 폴더> [--lines me d08 d15 d22] [--seeds 1000] [--sticky 200] [--skip-loo]

계좌(재무 게이트 G2, 운영 규칙 B0). 이름 = 모집단_점수
  U50_L   지금의 방식을 새 패널로 돌린 것(**기준**)      U50_Lx  폭락주에서 drawdown 항만 뺀 것
  U30_L · U10_L · U0_L                                    NC_Lx   후보 (나) B: 덜 빠진 종목(30% 미만)
  UALL_Lx 후보 (가) A: 전 종목 + drawdown 항 제외         UALL_L  전 종목 + 운영 점수 그대로
순위를 자르는 순서: 네 신호가 다 있는 행을 점수 순(같으면 종목코드 순)으로 15위까지 자른 뒤 게이트(ATR·부도 재확인·엔진)를 건다.
무작위: 같은 풀에서 그 신호일의 순위 목록과 같은 개수(시드 0 ~ --seeds−1). 재진입을 맞춘 무작위(attr_lib.random_sticky)는 --sticky 개.
한 종목 빼기: 계좌가 산 종목을 하나씩 후보에서 빼고(다음 순위가 자리를 채운다) 다시 돌린다 — U50_L, NC_Lx, UALL_Lx, U30_L.
민감도 S2(운영 fundamental 필터의 탈락 판정을 순위 전에 적용), S3(운영의 컷 순서: 재무가 빈 행까지 넣어 15위를 자른 뒤 떨어뜨림) — U50_L, NC_Lx, UALL_Lx.

출력: exports/premise_us_q3_accounts.csv · premise_us_q3_contrasts.csv · premise_us_q3_trades.csv · premise_us_q3_loo.csv · premise_us_q3_loo_summary.csv
      <data>/us_panel/q3_<줄>.npz (계좌별 일별 로그수익, 무작위 시드 평균과 시드별 연 수익)
"""
from __future__ import annotations

import argparse
import time

import numpy as np
import pandas as pd

import premise_us_lib as PL
from premise_us_q1 import contrast_rows, merge_out

ACCTS = {"U50_L": ("U50", "L"), "U50_Lx": ("U50", "Lx"), "U30_L": ("U30", "L"), "U10_L": ("U10", "L"), "U0_L": ("U0", "L"),
         "NC_Lx": ("NC", "Lx"), "UALL_Lx": ("UALL", "Lx"), "UALL_L": ("UALL", "L")}
BASE = "U50_L"
LOO = ["U50_L", "NC_Lx", "UALL_Lx", "U30_L"]
SENS = ["U50_L", "NC_Lx", "UALL_Lx"]
STICKY = ["U50_L", "NC_Lx", "UALL_Lx"]
CAP_R = 10.0
DEPTH = 60


def deep_ranked(f: pd.DataFrame, mask: np.ndarray, score: str, n_dates: int, gate: str = "gate_f", depth: int = DEPTH) -> list[list]:
    """신호일마다 점수 순으로 앞의 depth 행: (종목, 게이트 통과 여부, 후보). 한 종목 빼기가 다시 자를 때 쓴다."""
    import tmsim_core as C

    out: list[list] = [[] for _ in range(n_dates)]
    sub = f[mask & f[score].notna().to_numpy()]
    for k, g in sub.groupby("k", sort=True):
        g = g.sort_values([score, "ticker"], ascending=[False, True]).head(depth)
        out[int(k)] = [(r.ticker, bool(getattr(r, gate)),
                        C.Cand(r.ticker, 0, float(getattr(r, score)), int(r.si), int(r.ei), float(r.atr), float(r.atr_pct)) if getattr(r, gate) else None)
                       for r in g.itertuples()]
    return out


def cut(deep: list[list], exclude: str | None = None, top: int = PL.N_PICK) -> list[list]:
    out = []
    for rows in deep:
        kept = [x for x in rows if x[0] != exclude][:top]
        out.append([x[2] for x in kept if x[1]])
    return out


def trade_stats(trades: list[dict]) -> dict:
    if not trades:
        return {"tr_n": 0}
    r = np.array([t["r_mult"] for t in trades], dtype=float)
    pnl = np.array([t["pnl"] for t in trades], dtype=float)
    by = pd.Series(pnl, index=[t["ticker"] for t in trades]).groupby(level=0).sum().sort_values(ascending=False)
    gp = pnl[pnl > 0].sum()
    return {"tr_n": int(len(r)), "tr_R_mean": float(r.mean()), "tr_R_median": float(np.median(r)), "tr_R_mean_cap10": float(np.minimum(r, CAP_R).mean()),
            "tr_R_max": float(r.max()), "tr_share_win": float((pnl > 0).mean()), "tr_best_trade_share_of_gross_profit": float(pnl.max() / gp) if gp > 0 else np.nan,
            "tr_best_ticker": str(by.index[0]), "tr_best_ticker_pnl": float(by.iloc[0]), "tr_total_pnl": float(pnl.sum()),
            "tr_best_ticker_share_of_gross_profit": float(by.iloc[0] / gp) if gp > 0 else np.nan, "tr_tickers": int(len(by))}


def level(AL, M, eq: np.ndarray) -> dict:
    r = np.diff(np.log(eq))
    lv = AL.level_metrics(eq, M.ddates, M.spy)
    mf, mb = M.front_back()
    m20 = PL.sub_mask(M.ddates, PL.Y2020[1], PL.Y2020[2])
    return {"ann_log": lv["ann_log"], "cagr": lv["cagr"], "mdd": lv["mdd"], "vol": lv["vol"], "ann_front": AL.ann(r[mf], M.spy),
            "ann_back": AL.ann(r[mb], M.spy), "ann_2020": AL.ann(r[m20], M.spy), "ann_ex2020": AL.ann(r[~m20], M.spy)}


def run_ranked(AL, M, top: list[list]) -> dict:
    res = M.run_x(AL.B0, PL.list_picks(top), detail=True)
    res["r"] = np.diff(np.log(res["equity"]))
    return res


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=None)
    ap.add_argument("--lines", nargs="+", default=list(PL.LINES))
    ap.add_argument("--seeds", type=int, default=1000)
    ap.add_argument("--sticky", type=int, default=200)
    ap.add_argument("--skip-loo", action="store_true")
    args = ap.parse_args()
    import attr_lib as AL

    data = PL.data_dir(args.data)
    allb, series = PL.load_series(data)
    del allb
    M = PL.make_market(series)
    t0 = time.time()
    for line in args.lines:
        f = PL.load_feat(data, line).reset_index(drop=True)
        M.set_line(line)
        M._paths = PL.BoundedDict(150_000)
        nd_ = len(M.dates)
        dd = f["dd"].to_numpy()
        tr = M.bench_tr[M.d0:]
        idx_lv = level(AL, M, tr / tr[0])
        rows, ctr, trades, loo_rows, loo_sum = [], [], [], [], []
        store = {}
        ranked = {}
        for name, (u, sc) in ACCTS.items():
            um = PL.universe_mask(dd, u)
            base = um & f["fund4"].to_numpy()
            deep = deep_ranked(f, base, sc, nd_)
            top = cut(deep)
            pool = PL.pools_by_date(f, um & f["gate_f"].to_numpy(), nd_)
            res = run_ranked(AL, M, top)
            ranked[name] = res
            lv = level(AL, M, res["equity"])
            rnd = PL.run_accounts(M, pool, args.seeds, n_fn=lambda k, top=top: len(top[k]))
            rs = PL.acct_summary(M, rnd)
            mr = rnd["A"].mean(axis=0, dtype=np.float64)
            c = AL.boot_contrast(res["r"], mr, M.boot_mat(), M.spy)
            mf, mb = M.front_back()
            m20 = PL.sub_mask(M.ddates, PL.Y2020[1], PL.Y2020[2])
            row = {"line": line, "acct": name, "universe": u, "score": sc, "variant": "main", **lv,
                   "n_pos": res["n_pos"], "n_stop": res["n_stop"], "n_closed": res["n_closed"],
                   "stop_share": res["n_stop"] / max(1, res["n_closed"]), "invested": res["invested_mean"], "pos_per_year": res["n_pos"] / M.years,
                   "n_rebuy": res["n_rebuy"], "avg_list": float(np.mean([len(x) for x in top])), "pool_mean": float(np.mean([len(x) for x in pool])),
                   "small_pool_dates": int(sum(1 for x in pool if len(x) < PL.SMALL_POOL)),
                   "rnd_mean": rs["ann_mean"], "rnd_median": rs["ann_med"], "rnd_p05": rs["ann_p05"], "rnd_p95": rs["ann_p95"],
                   "rnd_mdd_mean": rs["mdd_mean"], "rnd_stop_share": rs["stop_share"], "rnd_invested": rs["invested"],
                   "pctile": float((rs["_ann"] < lv["ann_log"]).mean()), "above_rnd_median": bool(lv["ann_log"] > rs["ann_med"]),
                   "d_rnd": c["d_ret"], "d_rnd_lo": c["d_ret_lo"], "d_rnd_hi": c["d_ret_hi"], "d_rnd_se": c["d_ret_se"],
                   "d_rnd_front": AL.ann((res["r"] - mr)[mf], M.spy), "d_rnd_back": AL.ann((res["r"] - mr)[mb], M.spy),
                   "d_rnd_2020": AL.ann((res["r"] - mr)[m20], M.spy), "d_rnd_ex2020": AL.ann((res["r"] - mr)[~m20], M.spy),
                   "pctile_front": float((rs["_af"] < lv["ann_front"]).mean()), "pctile_back": float((rs["_ab"] < lv["ann_back"]).mean()),
                   "index_ann_log": idx_lv["ann_log"], **trade_stats(res["trades"])}
            if name in STICKY and args.sticky:
                M.top, M.pool = top, pool
                st = np.array([np.log(M.run_x(AL.B0, M.random_sticky(s))["equity"][-1]) / M.years for s in range(args.sticky)])
                row["sticky_seeds"], row["sticky_mean"], row["pctile_sticky"] = args.sticky, float(st.mean()), float((st < lv["ann_log"]).mean())
            rows.append(row)
            store[f"r_{name}"] = res["r"]
            store[f"rndmean_{name}"] = mr
            store[f"rndann_{name}"] = rs["_ann"]
            for t in res["trades"]:
                trades.append({"line": line, "acct": name, **{k: t[k] for k in ("signal", "ticker", "rank", "L", "atr_pct", "entry_date", "exit_date", "kind",
                                                                               "entry", "exit", "t2", "ret", "pnl", "fee", "r_mult", "weight1", "weight2")}})
            print(f"  {line} {name}: 연 {lv['ann_log'] * 100:+.2f}% (앞 {lv['ann_front'] * 100:+.1f} / 뒤 {lv['ann_back'] * 100:+.1f}) · 낙폭 {lv['mdd'] * 100:.1f}% · "
                  f"포지션 {res['n_pos']} · 무작위 평균 {rs['ann_mean'] * 100:+.2f}% · 자리 {row['pctile'] * 100:.0f}% · {time.time() - t0:.0f}s", flush=True)
            # ---- 한 종목 빼기
            if name in LOO and not args.skip_loo:
                by = pd.DataFrame(res["trades"]).groupby("ticker")["pnl"].sum().sort_values(ascending=False) if res["trades"] else pd.Series(dtype=float)
                anns = {}
                for tk in by.index:
                    r2 = M.run_x(AL.B0, PL.list_picks(cut(deep, exclude=tk)))
                    eq = r2["equity"]
                    a2 = float(np.log(eq[-1]) / M.years)
                    anns[tk] = (a2, np.diff(np.log(eq)))
                    loo_rows.append({"line": line, "acct": name, "removed": tk, "removed_pnl": float(by[tk]), "ann_log": a2, "d_vs_full": a2 - lv["ann_log"],
                                     "n_pos": r2["n_pos"]})
                if len(by):
                    best = by.index[0]
                    vals = np.array([v[0] for v in anns.values()])
                    loo_sum.append({"line": line, "acct": name, "full_ann": lv["ann_log"], "tickers_bought": int(len(by)), "best_ticker": best,
                                    "best_ticker_pnl": float(by.iloc[0]), "ann_without_best": anns[best][0], "loo_min": float(vals.min()),
                                    "loo_max": float(vals.max()), "loo_median": float(np.median(vals)),
                                    "rnd_median": rs["ann_med"], "without_best_above_rnd_median": bool(anns[best][0] > rs["ann_med"]),
                                    "pctile_without_best": float((rs["_ann"] < anns[best][0]).mean())})
                    store[f"rloo_{name}"] = anns[best][1]
            # ---- 민감도 S2·S3
            if name in SENS:
                for var, mask, gate_col in (("S2_pass_fund", base & f["pass_fund"].to_numpy(), "gate_f"), ("S3_ops_cut_order", um, "gate_f")):
                    t2 = cut(deep_ranked(f, mask, sc, nd_, gate=gate_col))
                    r2 = run_ranked(AL, M, t2)
                    l2 = level(AL, M, r2["equity"])
                    rows.append({"line": line, "acct": name, "universe": u, "score": sc, "variant": var, **l2, "n_pos": r2["n_pos"], "n_stop": r2["n_stop"],
                                 "n_closed": r2["n_closed"], "stop_share": r2["n_stop"] / max(1, r2["n_closed"]), "invested": r2["invested_mean"],
                                 "pos_per_year": r2["n_pos"] / M.years, "avg_list": float(np.mean([len(x) for x in t2])),
                                 "pctile": float((rs["_ann"] < l2["ann_log"]).mean()), "index_ann_log": idx_lv["ann_log"], **trade_stats(r2["trades"])})
                    store[f"r_{name}__{var}"] = r2["r"]
        # ---- 대비: 각 계좌 − 기준, 그리고 지수
        rb = ranked[BASE]["r"]
        r_idx = np.diff(np.log(tr))
        for name in ACCTS:
            if name != BASE:
                ctr += contrast_rows(AL, M, ranked[name]["r"], rb, {"line": line, "a": name, "b": BASE, "variant": "main"})
            ctr += contrast_rows(AL, M, ranked[name]["r"], r_idx, {"line": line, "a": name, "b": "INDEX_TR", "variant": "main"})
        for name in SENS:
            for var in ("S2_pass_fund", "S3_ops_cut_order"):
                if name != BASE:
                    ctr += contrast_rows(AL, M, store[f"r_{name}__{var}"], store[f"r_{BASE}__{var}"], {"line": line, "a": name, "b": BASE, "variant": var})
        for name in LOO:
            if name != BASE and f"rloo_{name}" in store and f"rloo_{BASE}" in store:
                ctr += contrast_rows(AL, M, store[f"rloo_{name}"], store[f"rloo_{BASE}"], {"line": line, "a": name, "b": BASE, "variant": "each_without_its_best_ticker"})
        merge_out(PL.EXP / "premise_us_q3_accounts.csv", pd.DataFrame(rows), ["line"])
        merge_out(PL.EXP / "premise_us_q3_contrasts.csv", pd.DataFrame(ctr), ["line"])
        merge_out(PL.EXP / "premise_us_q3_trades.csv", pd.DataFrame(trades), ["line"])
        if loo_rows:
            merge_out(PL.EXP / "premise_us_q3_loo.csv", pd.DataFrame(loo_rows), ["line"])
            merge_out(PL.EXP / "premise_us_q3_loo_summary.csv", pd.DataFrame(loo_sum), ["line"])
        np.savez_compressed(data / "us_panel" / f"q3_{line}.npz", **store)
        print(f"{line} 끝 · {time.time() - t0:.0f}s", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
