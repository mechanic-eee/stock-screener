#!/usr/bin/env python3
"""premise_us_q2.py — 전제 검증(미국) Q2의 포지션 단위 부분: 순위상관과 "상위 15 대 풀". 사전 등록 §5 Q2. 네트워크 없음.

  python backtest/premise_us_q2.py --data <큰 자료 폴더>

재무 게이트(G2) 풀에서, 모집단마다
  · 신호일별 순위상관(Spearman): L·Lx 대 ① 손절 없는 250거래일 수익(hold_ret) ② 운영 출구의 실현 R(R_stop).
    풀이 20종목 이상이고 250거래일 창이 끝난 신호일만. 네 줄을 합쳐 달 단위로 평균하고 달 블록으로 범위를 낸다.
  · 포지션 단위: 순위 상위 15(네 신호가 다 있는 행을 점수 순으로 15위까지 자른 뒤 게이트를 통과한 것 — 계좌의 후보 목록과 같다)와
    풀 전체의 실현 R — 평균, 중앙값, 10R에서 자른 평균, 손절 비율. 차이(상위 15 − 풀)의 범위는 달 단위 군집 부트스트랩.

순위 계좌·무작위 계좌·한 종목 빼기는 premise_us_accounts.py 가 한다.
출력: exports/premise_us_q2_ic.csv · premise_us_q2_positions.csv
"""
from __future__ import annotations

import argparse

import numpy as np
import pandas as pd

import premise_us_lib as PL

U_ORDER = ["U50", "U30", "U10", "U0", "NC", "UALL"]
CAP_R = 10.0
MIN_POOL_IC = 20


def add_rank(f: pd.DataFrame, um: np.ndarray, score: str) -> np.ndarray:
    """그 모집단의 네 신호가 다 있는 행 안에서의 순위(1 = 최고). 나머지는 0."""
    rk = np.zeros(len(f), dtype=int)
    sub = f[um & f["fund4"].to_numpy() & f[score].notna().to_numpy()].sort_values(["k", score, "ticker"], ascending=[True, False, True])
    rk[sub.index.to_numpy()] = sub.groupby("k").cumcount().to_numpy() + 1
    return rk


def pos_stats(x: np.ndarray, stop: np.ndarray) -> dict:
    x = x[np.isfinite(x)]
    if not len(x):
        return {"n": 0, "mean": np.nan, "median": np.nan, "mean_cap10": np.nan, "stop_share": np.nan, "share_above_10R": np.nan, "max": np.nan}
    return {"n": int(len(x)), "mean": float(x.mean()), "median": float(np.median(x)), "mean_cap10": float(np.minimum(x, CAP_R).mean()),
            "stop_share": float(stop.mean()), "share_above_10R": float((x > CAP_R).mean()), "max": float(x.max())}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=None)
    args = ap.parse_args()
    import attr_lib as AL

    data = PL.data_dir(args.data)
    ic_dates, pos_parts = [], []
    for line in PL.LINES:
        f = PL.load_feat(data, line, with_tgt=True).reset_index(drop=True)
        dd = f["dd"].to_numpy()
        ok = f["gate_f"].to_numpy() & f["complete"].to_numpy()
        for u in U_ORDER:
            um = PL.universe_mask(dd, u)
            g = f[um & ok]
            for T, x in g.groupby("date"):
                if len(x) < MIN_POOL_IC:
                    continue
                r = {"line": line, "universe": u, "date": T, "n": len(x)}
                for sc in ("L", "Lx"):
                    r[f"ic_{sc}_hold"] = PL.spearman(x[sc].to_numpy(float), x["hold_ret"].to_numpy(float))
                    r[f"ic_{sc}_R"] = PL.spearman(x[sc].to_numpy(float), x["R_stop"].to_numpy(float))
                r["ic_dd_hold"] = PL.spearman(x["dd"].to_numpy(float), x["hold_ret"].to_numpy(float))
                r["ic_atr_R"] = PL.spearman(-x["atr_pct"].to_numpy(float), x["R_stop"].to_numpy(float))
                ic_dates.append(r)
            scores = ["L", "Lx"] if u in ("U50", "UALL") else ["L"]
            for sc in scores:
                rk = add_rank(f, um, sc)
                top = (rk > 0) & (rk <= PL.N_PICK) & ok
                pool = um & ok
                part = f.loc[pool, ["date", "k", "ticker", "R_stop", "R_hold", "stop", "hold_ret", "ret_stop"]].copy()
                part["top"] = top[pool]
                part["line"], part["universe"], part["score"] = line, u, sc
                pos_parts.append(part)
        del f
    icd = pd.DataFrame(ic_dates)
    icd["mkey"] = PL.month_key(icd["date"])
    rows = []
    cols = ["ic_L_hold", "ic_L_R", "ic_Lx_hold", "ic_Lx_R", "ic_dd_hold", "ic_atr_R"]
    for u in U_ORDER:
        for scope, lines in [("all_lines", list(PL.LINES))] + [(ln, [ln]) for ln in PL.LINES]:
            x = icd[(icd["universe"] == u) & icd["line"].isin(lines)]
            if x.empty:
                continue
            m = x.groupby("mkey")[cols + ["n"]].mean().sort_index()
            pm = PL.period_of_dates(pd.to_datetime(m.index.astype(str), format="%Y%m") + pd.offsets.MonthEnd(0))
            for pn, mask in pm.items():
                y = m[mask]
                if not len(y):
                    continue
                r = {"universe": u, "scope": scope, "period": pn, "months": int(len(y)), "signal_dates": int(len(x)) if pn == "all" else np.nan,
                     "avg_pool": float(y["n"].mean())}
                for c in cols:
                    bm = AL.boot_mean(y[c].to_numpy(), B=2000)
                    r[c], r[f"{c}_lo"], r[f"{c}_hi"] = bm["mean"], bm["lo"], bm["hi"]
                    r[f"{c}_share_pos"] = float((y[c].dropna() > 0).mean())
                rows.append(r)
    pd.DataFrame(rows).to_csv(PL.EXP / "premise_us_q2_ic.csv", index=False)

    P = pd.concat(pos_parts, ignore_index=True)
    P["mkey"] = PL.month_key(P["date"])
    prow = []
    for (u, sc), g0 in P.groupby(["universe", "score"]):
        for scope, lines in [("all_lines", list(PL.LINES))] + [(ln, [ln]) for ln in PL.LINES]:
            g1 = g0[g0["line"].isin(lines)]
            pm = PL.period_of_dates(g1["date"])
            for pn, mask in pm.items():
                g = g1[mask.to_numpy() if hasattr(mask, "to_numpy") else mask]
                if g.empty:
                    continue
                t, p = g[g["top"]], g
                a, b = pos_stats(t["R_stop"].to_numpy(float), t["stop"].to_numpy(bool)), pos_stats(p["R_stop"].to_numpy(float), p["stop"].to_numpy(bool))
                h_t, h_p = pos_stats(t["R_hold"].to_numpy(float), t["stop"].to_numpy(bool)), pos_stats(p["R_hold"].to_numpy(float), p["stop"].to_numpy(bool))
                r = {"universe": u, "score": sc, "scope": scope, "period": pn, "months": int(g["mkey"].nunique())}
                r.update({f"top_{k}": v for k, v in a.items()})
                r.update({f"pool_{k}": v for k, v in b.items()})
                r.update({"top_Rhold_mean": h_t["mean"], "top_Rhold_median": h_t["median"], "pool_Rhold_mean": h_p["mean"], "pool_Rhold_median": h_p["median"]})
                for nm, fn in (("mean", lambda s: s), ("mean_cap10", lambda s: np.minimum(s, CAP_R))):
                    gg = g.assign(v=fn(g["R_stop"].to_numpy(float)))
                    mt = gg[gg["top"]].groupby("mkey")["v"].agg(["sum", "count"])
                    mp = gg.groupby("mkey")["v"].agg(["sum", "count"])
                    j = mp.join(mt, how="left", rsuffix="_t").fillna(0.0).sort_index()
                    d = AL.boot_diff_ratio(j["sum_t"].to_numpy(), j["count_t"].to_numpy(), j["sum"].to_numpy(), j["count"].to_numpy(), B=2000)
                    r[f"d_{nm}"], r[f"d_{nm}_lo"], r[f"d_{nm}_hi"] = d["mean"], d["lo"], d["hi"]
                r["d_median"] = a["median"] - b["median"]
                r["d_stop_share"] = a["stop_share"] - b["stop_share"]
                prow.append(r)
    pd.DataFrame(prow).to_csv(PL.EXP / "premise_us_q2_positions.csv", index=False)
    s = pd.DataFrame(rows)
    print(s[(s["scope"] == "all_lines")][["universe", "period", "months", "avg_pool", "ic_L_hold", "ic_L_hold_lo", "ic_L_hold_hi", "ic_L_R", "ic_L_R_lo",
                                          "ic_L_R_hi", "ic_Lx_hold", "ic_Lx_R"]].round(3).to_string(index=False), flush=True)
    q = pd.DataFrame(prow)
    print(q[(q["scope"] == "all_lines") & (q["period"] == "all")][["universe", "score", "top_n", "top_mean", "top_median", "top_mean_cap10", "top_stop_share",
                                                                   "pool_n", "pool_mean", "pool_median", "pool_mean_cap10", "pool_stop_share", "d_mean",
                                                                   "d_mean_lo", "d_mean_hi", "d_mean_cap10", "d_mean_cap10_lo", "d_mean_cap10_hi"]].round(3).to_string(index=False), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
