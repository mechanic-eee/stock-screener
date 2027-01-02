#!/usr/bin/env python3
"""premise_part2.py — 전제 검증(한국) **2부**: 전 종목의 재무로, 운영과 같은 재무 게이트와 순위 점수를 모집단마다 적용한다.

사전 등록: exports/premise_prereg_part2_addendum_2027-01-02.md (이 스크립트의 결과를 계산하기 전에 커밋했다)

  python backtest/premise_panel.py --src <기존 캐시가 있는 exports 폴더> --extra-cache <새 캐시 폴더> --fund-only   # → kr_panel/fund_p2.parquet
  python backtest/premise_part2.py --data <큰 자료 폴더> [--seeds 1000] [--lines me d08 d15 d22]

풀 = 유동성 하한 + ATR% ≤ 8 + 엔진 가능 + **재무 네 신호 + 부도 재확인** (모든 모집단에 같게).
순위 = 그 모집단에서 네 신호가 다 있는 패널 행을 점수 순으로 15위까지 자른 뒤 게이트를 통과한 것(앞선 검증의 엔진과 같은 순서).
  점수 L(운영 가중치, drawdown 점수는 주 정의의 하락률) / Lx(drawdown 항 제외).
계좌: U50_L(지금의 방식, 기준) · U50_Lx · U30 · U10 · U0 · NC(후보 나) · UALL_L · UALL_Lx(후보 가)
무작위: 같은 풀에서 순위 목록과 같은 개수, 시드별. 규모 3등분(거래대금) 안에서는 15개씩.

출력: exports/premise_p2_accounts.csv(순위 계좌와 그 풀의 무작위) · premise_p2_random.csv · premise_p2_contrasts.csv ·
      premise_p2_ic.csv · premise_p2_pools.csv · <data>/kr_panel/p2/<줄>.npz
"""
from __future__ import annotations

import argparse
import time

import numpy as np
import pandas as pd

import premise_lib as PL
from premise_lib import AL, C

US = ["U50", "U30", "U10", "U0", "NC", "UALL"]
# 계좌 이름 → (모집단, 점수)
RANKED = {"U50_L": ("U50", "f_L"), "U50_Lx": ("U50", "f_Lx"), "U30": ("U30", "f_L"), "U10": ("U10", "f_L"), "U0": ("U0", "f_L"),
          "NC": ("NC", "f_Lx"), "UALL_L": ("UALL", "f_L"), "UALL_Lx": ("UALL", "f_Lx")}
PRIMARY = {"U50": "U50_L", "U30": "U30", "U10": "U10", "U0": "U0", "NC": "NC", "UALL": "UALL_Lx"}     # 무작위가 개수를 맞추는 순위 목록
BASE = "U50_L"


def ranked_study(f: pd.DataFrame, rank_mask: np.ndarray, ok_mask: np.ndarray, score: str, nk: int, top: int = PL.N_PICK) -> list[list]:
    """rank_mask 인 행을 점수 순(같으면 종목코드 순)으로 세워 top 위까지 자르고, 그 가운데 ok_mask(게이트 통과)인 것만."""
    out: list[list] = [[] for _ in range(nk)]
    sub = f[rank_mask & f[score].notna().to_numpy()]
    okv = pd.Series(ok_mask, index=f.index)
    for k, g in sub.groupby("k", sort=True):
        g = g.sort_values([score, "ticker"], ascending=[False, True]).head(top)
        lst = []
        for i, r in enumerate(g.itertuples()):
            if okv[r.Index]:
                lst.append(C.Cand(r.ticker, i + 1, float(getattr(r, score)), int(r.si), int(r.ei), float(r.atr), float(r.atr_pct)))
        out[int(k)] = lst
    return out


def ranked_stats(M: PL.PMarket, top: list[list]) -> tuple[np.ndarray, dict]:
    r = M.run_x(AL.B0, PL.list_picks(top), detail=True)
    rr = np.diff(np.log(r["equity"]))
    mf, mb = M.front_back()
    kinds = r["kinds"]
    closed = sum(v for kk, v in kinds.items() if kk != "open")
    tr = pd.DataFrame(r["trades"])
    return rr, {"ann": AL.ann(rr, M.spy), "cagr": float(np.expm1(AL.ann(rr, M.spy))), "mdd": AL.mdd_of(rr), "ann_front": AL.ann(rr[mf], M.spy),
                "ann_back": AL.ann(rr[mb], M.spy), "n_pos": int(r["n_pos"]), "stop_share": kinds.get("stop", 0) / closed if closed else np.nan,
                "invested": float(np.mean(r["invested"])), "list_mean": float(np.mean([len(t) for t in top])),
                "mean_r_mult": float(tr["r_mult"].mean()) if len(tr) else np.nan,
                "months_bought": int(sum(1 for x in r["trace"] if x["bought"] > 0))}


def pair(M: PL.PMarket, a: np.ndarray, b: np.ndarray) -> dict:
    c = AL.boot_contrast(a, b, M.boot_mat(), M.spy)
    mf, mb = M.front_back()
    d = a - b
    return {"d": c["d_ret"], "d_lo": c["d_ret_lo"], "d_hi": c["d_ret_hi"], "mde": c["mde"], "d_front": AL.ann(d[mf], M.spy),
            "d_back": AL.ann(d[mb], M.spy), "d_mdd": c["d_mdd"], "d_mdd_lo": c["d_mdd_lo"], "d_mdd_hi": c["d_mdd_hi"]}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=None)
    ap.add_argument("--fund-tag", default="p2")
    ap.add_argument("--seeds", type=int, default=1000)
    ap.add_argument("--lines", nargs="+", default=list(PL.LINES))
    args = ap.parse_args()
    data = PL.data_dir(args.data)
    fund_name = f"fund_{args.fund_tag}.parquet"
    out_dir = data / "kr_panel" / "p2"
    out_dir.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    _a, series = PL.load_series(data)
    del _a
    M = PL.PMarket(series)
    acc, rnd, ctr, icd, pools_rows = [], [], [], [], []
    for line in args.lines:
        f = PL.load_feat(data, line, with_fund=True, with_tgt=True, fund_name=fund_name).reset_index(drop=True)
        M.set_line(line)
        nk = len(M.dates)
        mf, mb = M.front_back()
        dd = f["dd"].to_numpy()
        f4 = f["f_fund4"].to_numpy()
        ok = f["gate"].to_numpy() & f4 & ~f["f_distress"].to_numpy()          # 풀의 조건
        um = {u: PL.universe_mask(dd, u) for u in US}
        idx_r = np.diff(np.log(M.bench[M.d0:]))
        ref_fp = data / "kr_panel" / f"ref_b0_{line}.npz"
        ref = np.load(ref_fp)["b0"] if ref_fp.exists() else None
        save = {"dates": M.ddates.astype("datetime64[ns]").astype(np.int64), "idx_r": idx_r}
        # ---- 순위 목록과 순위 계좌
        tops, rr, rs = {}, {}, {}
        for name, (u, sc) in RANKED.items():
            tops[name] = ranked_study(f, um[u] & f4, ok, sc, nk)
            rr[name], rs[name] = ranked_stats(M, tops[name])
            save[f"rk_{name}"] = rr[name]
        # ---- 무작위 계좌(풀마다) + 순위 계좌의 자리
        pools, res, sm = {}, {}, {}
        for u in US:
            pools[u] = PL.pools_by_date(f, ok & um[u], nk)
            top_p = tops[PRIMARY[u]]
            res[u] = PL.run_accounts(M, pools[u], args.seeds, n_fn=lambda k, tp=top_p: len(tp[k]))
            sm[u] = PL.acct_summary(M, res[u])
            n = np.array([len(p) for p in pools[u]])
            pools_rows.append({"line": line, "universe": u, "pool_mean": float(n.mean()), "pool_min": int(n.min()),
                               "small_dates": int((n < PL.SMALL_POOL).sum()), "dates": nk})
            rnd.append({"line": line, "set": u, **{k: v for k, v in sm[u].items() if not k.startswith("_")}, "idx_ann": AL.ann(idx_r, M.spy),
                        "loss_share": float((sm[u]["_ann"] < 0).mean()), "beat_index_share": float((sm[u]["_ann"] > AL.ann(idx_r, M.spy)).mean())})
            save[f"rd_{u}_ann"], save[f"rd_{u}_front"], save[f"rd_{u}_back"] = sm[u]["_ann"], sm[u]["_af"], sm[u]["_ab"]
            save[f"rd_{u}_mean"] = res[u]["A"].mean(axis=0, dtype=np.float64)
            print(f"    [{line}] 무작위 {u}: 풀 {n.mean():.0f} · {time.time() - t0:.0f}s", flush=True)
        for name, (u, sc) in RANKED.items():
            rmean = res[u]["A"].mean(axis=0, dtype=np.float64)
            s = rs[name]
            c = pair(M, rr[name], rmean)
            acc.append({"line": line, "account": name, "universe": u, "score": sc, **s, "idx_ann": AL.ann(idx_r, M.spy),
                        "rand_mean": sm[u]["ann_mean"], "rand_med": sm[u]["ann_med"], "rand_p05": sm[u]["ann_p05"], "rand_p95": sm[u]["ann_p95"],
                        "rand_mdd": sm[u]["mdd_mean"], "place": float((sm[u]["_ann"] < s["ann"]).mean()),
                        "place_front": float((sm[u]["_af"] < s["ann_front"]).mean()), "place_back": float((sm[u]["_ab"] < s["ann_back"]).mean()),
                        "d_rand": c["d"], "d_rand_lo": c["d_lo"], "d_rand_hi": c["d_hi"], "d_rand_mde": c["mde"],
                        "d_rand_front": s["ann_front"] - sm[u]["ann_front"], "d_rand_back": s["ann_back"] - sm[u]["ann_back"]})
            if name != BASE:
                ctr.append({"line": line, "kind": "순위 계좌", "a": name, "b": BASE, "within": "전체 풀", **pair(M, rr[name], rr[BASE])})
            if ref is not None:
                ctr.append({"line": line, "kind": "순위 계좌", "a": name, "b": "기존 운영 계좌(B0)", "within": "전체 풀", **pair(M, rr[name], ref)})
            ctr.append({"line": line, "kind": "순위 계좌", "a": name, "b": "KOSPI", "within": "전체 풀", **pair(M, rr[name], idx_r)})
        # ---- 무작위끼리: 모집단 − U50
        for u in [x for x in US if x != "U50"]:
            ctr.append({"line": line, "kind": "무작위(재무 게이트)", "a": u, "b": "U50", "within": "전체 풀",
                        **PL.acct_contrast(M, res[u], res["U50"], sm[u], sm["U50"], mdd_seeds=200 if u in ("NC", "U30", "UALL") else 0)})
        # ---- 규모 3등분(재무 게이트를 건 전 종목 풀의 거래대금)
        z = np.full(len(f), -1, dtype=int)
        for _k, g in f[ok].groupby("k"):
            r = g["turnover20"].rank(method="first").to_numpy()
            z[g.index.to_numpy()] = np.minimum((r - 1) * 3 // len(g), 2).astype(int)
        for zz in range(3):
            tres, tsm = {}, {}
            for u in ("U50", "U30", "NC"):
                pl = PL.pools_by_date(f, ok & um[u] & (z == zz), nk)
                tres[u] = PL.run_accounts(M, pl, args.seeds)
                tsm[u] = PL.acct_summary(M, tres[u])
                n = np.array([len(p) for p in pl])
                rnd.append({"line": line, "set": f"{u}_tz{zz}", **{k: v for k, v in tsm[u].items() if not k.startswith("_")},
                            "idx_ann": AL.ann(idx_r, M.spy), "pool_mean": float(n.mean()), "small_dates": int((n < PL.SMALL_POOL).sum())})
            for u in ("NC", "U30"):
                ctr.append({"line": line, "kind": "무작위(재무 게이트)", "a": u, "b": "U50", "within": f"tz{zz}",
                            **PL.acct_contrast(M, tres[u], tres["U50"], tsm[u], tsm["U50"], mdd_seeds=0)})
        # ---- 순위상관(풀, 창이 끝난 신호일, 20종목 이상)
        comp = f[ok & (f["p_complete"] == 1.0).to_numpy()]
        cdd = comp["dd"].to_numpy()
        for u in US:
            sub = comp[PL.universe_mask(cdd, u)]
            for (k, T), g in sub.groupby(["k", "date"]):
                if len(g) < 20:
                    continue
                for sc in ("f_L", "f_Lx"):
                    for tg, col in (("hold250", "p_hold_ret"), ("op_R", "op_R"), ("stop250", "p_stop_2.5")):
                        icd.append({"line": line, "universe": u, "date": T, "score": sc, "target": tg, "n": len(g),
                                    "ic": PL.spearman(g[sc].to_numpy(float), g[col].to_numpy(float))})
        np.savez_compressed(out_dir / f"{line}.npz", **save)
        M._paths.clear()
        print(f"  [{line}] 끝 · {time.time() - t0:.0f}s", flush=True)
    pd.DataFrame(acc).round(6).to_csv(PL.EXP / "premise_p2_accounts.csv", index=False)
    pd.DataFrame(rnd).round(6).to_csv(PL.EXP / "premise_p2_random.csv", index=False)
    pd.DataFrame(ctr).round(6).to_csv(PL.EXP / "premise_p2_contrasts.csv", index=False)
    pd.DataFrame(pools_rows).round(3).to_csv(PL.EXP / "premise_p2_pools.csv", index=False)
    ic = pd.DataFrame(icd)
    ic["month"] = PL.month_key(ic["date"])
    ic["front"] = ic["date"] <= pd.Timestamp("2024-12-31")
    rows = []
    for line in ["all"] + list(args.lines):
        x = ic if line == "all" else ic[ic["line"] == line]
        for per, m in (("전체", np.ones(len(x), dtype=bool)), ("앞", x["front"].to_numpy()), ("뒤", ~x["front"].to_numpy())):
            for (u, sc, tg), g in x[m].groupby(["universe", "score", "target"]):
                v = g.groupby("month" if line == "all" else "date")["ic"].mean().sort_index().to_numpy(dtype=float)
                okv = np.isfinite(v)
                rows.append({"line": line, "period": per, "universe": u, "score": sc, "target": tg, **AL.boot_mean(v),
                             "share_pos": float((v[okv] > 0).mean()) if okv.any() else np.nan, "n_names_mean": float(g["n"].mean())})
    pd.DataFrame(rows).round(5).to_csv(PL.EXP / "premise_p2_ic.csv", index=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
