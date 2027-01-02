#!/usr/bin/env python3
"""premise_q2.py — 전제 검증(한국 1부) Q2-lite: 재무가 있는 부분집합(졸업 종목)에서의 순위. 사전 등록 §5.

  python backtest/premise_q2.py --data <큰 자료 폴더> [--seeds 1000]

집합(모두: 과거 분기말 후보였던 적이 있음(≤ 신호일) · 그때 받아진 재무(Yc)가 한 해까지만 묵음 · 재무 네 신호 · ATR% ≤ 8 · 부도 재확인 · 엔진 가능)
  G30 = 지금 하락률 30 ~ 50% · G0 = 30% 미만 · G = G30 + G0 · C50 = 50% 이상(같은 재무 규칙의 폭락주)
  민감도 `_fresh` = 묵지 않은 재무(Yc = Y)만.
통계: 신호일별 순위상관(L·Lx 대 손절 없는 250거래일 수익 / 운영 출구 R) → 달 단위 평균·범위.
계좌: L 상위 15의 운영 계좌 대 같은 풀의 무작위 계좌(같은 개수) · C50 순위 계좌 · 앞선 검증의 운영 계좌(premise_verify_engine.py 가 저장).

출력: exports/premise_q2_ic.csv · premise_q2_accounts.csv · premise_q2_pools.csv
"""
from __future__ import annotations

import argparse
import time

import numpy as np
import pandas as pd

import premise_lib as PL
from premise_lib import AL

SETS = {"G30": (30.0, 50.0), "G0": (-np.inf, 30.0), "G": (-np.inf, 50.0), "C50": (50.0, np.inf)}


def base_mask(f: pd.DataFrame, fresh: bool) -> np.ndarray:
    m = f["gate"].to_numpy() & f["q_last"].notna().to_numpy() & f["c_fund4"].to_numpy() & ~f["c_distress"].to_numpy()
    st = f["stale"].to_numpy(dtype=float)
    return m & ((st == 0) if fresh else (st <= 1))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=None)
    ap.add_argument("--seeds", type=int, default=1000)
    args = ap.parse_args()
    data = PL.data_dir(args.data)
    t0 = time.time()
    _a, series = PL.load_series(data)
    del _a
    M = PL.PMarket(series)
    ic_rows, ac_rows, pool_rows = [], [], []
    for line in PL.LINES:
        f = PL.load_feat(data, line, with_fund=True, with_tgt=True).reset_index(drop=True)
        M.set_line(line)
        nk = len(M.dates)
        dd = f["dd"].to_numpy()
        ref_fp = data / "kr_panel" / f"ref_b0_{line}.npz"
        ref = np.load(ref_fp) if ref_fp.exists() else None
        ranked_r = {}
        for fresh in (False, True):
            bm = base_mask(f, fresh)
            sfx = "_fresh" if fresh else ""
            for name, (lo, hi) in SETS.items():
                m = bm & (dd >= lo) & (dd < hi)
                sub = f[m]
                n = sub.groupby("k").size().reindex(range(nk), fill_value=0)
                pool_rows.append({"line": line, "set": name + sfx, "rows": int(m.sum()), "tickers": int(sub["ticker"].nunique()),
                                  "pool_mean": float(n.mean()), "pool_median": float(n.median()), "pool_min": int(n.min()),
                                  "small_dates": int((n < PL.SMALL_POOL).sum()), "dates": nk,
                                  "stale1_share": float((sub["stale"] == 1).mean()) if len(sub) else np.nan,
                                  "delisted_share": float((sub["status"] == "delisted").mean()) if len(sub) else np.nan})
                # ---- 순위상관(창이 끝난 신호일만)
                cs = sub[sub["p_complete"] == 1.0]
                for (k, T), g in cs.groupby(["k", "date"]):
                    if len(g) < 20:
                        continue
                    for sc in ("c_L", "c_Lx"):
                        for tg, col in (("hold250", "p_hold_ret"), ("op_R", "op_R"), ("stop250", "p_stop_2.5")):
                            ic_rows.append({"line": line, "set": name + sfx, "date": T, "score": sc, "target": tg, "n": len(g),
                                            "ic": PL.spearman(g[sc].to_numpy(float), g[col].to_numpy(float))})
                # ---- 계좌
                top = PL.ranked_lists(f, m, "c_L", nk)
                pools = PL.pools_by_date(f, m, nk)
                r = M.run_x(AL.B0, PL.list_picks(top), detail=True)
                rr = np.diff(np.log(r["equity"]))
                ranked_r[name + sfx] = rr
                kinds = r["kinds"]
                closed = sum(v for kk, v in kinds.items() if kk != "open")
                res = PL.run_accounts(M, pools, args.seeds, n_fn=lambda k, top=top: len(top[k]))
                sm = PL.acct_summary(M, res)
                mf, mb = M.front_back()
                rec = {"line": line, "set": name + sfx, "ranked_ann": AL.ann(rr, M.spy), "ranked_cagr": float(np.expm1(AL.ann(rr, M.spy))),
                       "ranked_mdd": AL.mdd_of(rr), "ranked_front": AL.ann(rr[mf], M.spy), "ranked_back": AL.ann(rr[mb], M.spy),
                       "n_pos": r["n_pos"], "stop_share": kinds.get("stop", 0) / closed if closed else np.nan,
                       "invested": float(np.mean(r["invested"])), "top_mean": float(np.mean([len(t) for t in top])),
                       "rand_mean": sm["ann_mean"], "rand_med": sm["ann_med"], "rand_p05": sm["ann_p05"], "rand_p95": sm["ann_p95"],
                       "rand_mdd": sm["mdd_mean"], "rand_stop_share": sm["stop_share"], "rand_invested": sm["invested"],
                       "place": float((sm["_ann"] < AL.ann(rr, M.spy)).mean()), "idx_ann": AL.ann(np.diff(np.log(M.bench[M.d0:])), M.spy)}
                c = AL.boot_contrast(rr, res["A"].mean(axis=0, dtype=np.float64), M.boot_mat(), M.spy)
                rec.update(d_rand=c["d_ret"], d_rand_lo=c["d_ret_lo"], d_rand_hi=c["d_ret_hi"], d_rand_mde=c["mde"],
                           d_rand_front=rec["ranked_front"] - sm["ann_front"], d_rand_back=rec["ranked_back"] - sm["ann_back"])
                ac_rows.append(rec)
                print(f"    [{line}] {name + sfx}: 풀 평균 {n.mean():.0f} · 순위 계좌 연 {rec['ranked_ann'] * 100:+.1f}% · 무작위 평균 {sm['ann_mean'] * 100:+.1f}% · "
                      f"자리 {rec['place']:.0%} · {time.time() - t0:.0f}s", flush=True)
            # ---- 순위 계좌끼리: 졸업 − C50, 졸업 − 앞선 검증의 운영 계좌
            for name in ("G30", "G0", "G"):
                a = ranked_r[name + sfx]
                for bname, b in (("C50" + sfx, ranked_r["C50" + sfx]), ("기존 운영 계좌(B0)", ref["b0"] if ref is not None else None)):
                    if b is None:
                        continue
                    c = AL.boot_contrast(a, b, M.boot_mat(), M.spy)
                    mf, mb = M.front_back()
                    ac_rows.append({"line": line, "set": f"{name + sfx} − {bname}", "d_rand": c["d_ret"], "d_rand_lo": c["d_ret_lo"],
                                    "d_rand_hi": c["d_ret_hi"], "d_rand_mde": c["mde"], "d_rand_front": AL.ann((a - b)[mf], M.spy),
                                    "d_rand_back": AL.ann((a - b)[mb], M.spy), "ranked_mdd": AL.mdd_of(a) - AL.mdd_of(b)})
        M._paths.clear()
    ic = pd.DataFrame(ic_rows)
    ic["month"] = PL.month_key(ic["date"])
    ic["front"] = ic["date"] <= pd.Timestamp("2024-12-31")
    rows = []
    for line in ["all"] + list(PL.LINES):
        x = ic if line == "all" else ic[ic["line"] == line]
        for per, m in (("전체", np.ones(len(x), dtype=bool)), ("앞", x["front"].to_numpy()), ("뒤", ~x["front"].to_numpy())):
            y = x[m]
            for (st, sc, tg), g in y.groupby(["set", "score", "target"]):
                v = g.groupby("month" if line == "all" else "date")["ic"].mean().sort_index().to_numpy(dtype=float)
                ok = np.isfinite(v)
                rows.append({"line": line, "period": per, "set": st, "score": sc, "target": tg, **AL.boot_mean(v),
                             "share_pos": float((v[ok] > 0).mean()) if ok.any() else np.nan, "n_names_mean": float(g["n"].mean())})
    pd.DataFrame(rows).round(5).to_csv(PL.EXP / "premise_q2_ic.csv", index=False)
    pd.DataFrame(ac_rows).round(6).to_csv(PL.EXP / "premise_q2_accounts.csv", index=False)
    pd.DataFrame(pool_rows).round(4).to_csv(PL.EXP / "premise_q2_pools.csv", index=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
