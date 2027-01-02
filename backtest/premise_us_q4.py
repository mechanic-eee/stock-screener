#!/usr/bin/env python3
"""premise_us_q4.py — 전제 검증(미국) Q4: 모집단별 손절. 사전 등록 §5 Q4. 네트워크 없음(패널과 결과 변수만 읽는다).

  python backtest/premise_us_q4.py --data <큰 자료 폴더>

가격 게이트(G1) 풀의 모든 (신호일, 종목)을 운영 출구로 하나씩 재생한 결과(premise_us_targets.py)를 모집단별로 모은다.
250거래일 창이 끝난 신호일만 쓴다. 신호일마다 평균을 낸 뒤 달 단위로 묶어 평균하고, 달을 12개 묶음으로 다시 뽑아 범위를 낸다.

출력: exports/premise_us_q4_stops.csv (모집단 × 범위[네 줄 합·줄마다] × 구간) · premise_us_q4_contrasts.csv (각 모집단 − U50)
"""
from __future__ import annotations

import argparse

import numpy as np
import pandas as pd

import premise_us_lib as PL

U_ORDER = ["U50", "U30", "U10", "U0", "NC", "UALL"]
METRICS = ["stop_rate", "rw_stop", "stop_minus_rw", "R_stop", "R_hold", "R_stop_minus_hold", "loss_r", "ret_stop", "hold_ret", "winner", "ended",
           "post_20", "post_60", "post_120", "post_250", "post_vs_idx_20", "post_vs_idx_60", "post_vs_idx_120", "post_vs_idx_250", "back_e", "rw_e",
           "back_minus_rw", "r_unit", "n"]


def per_date(f: pd.DataFrame, mask: np.ndarray) -> pd.DataFrame:
    g = f[mask & f["gate"].to_numpy() & f["complete"].to_numpy()]
    st = g[g["stop"]]
    a = g.groupby("date").agg(n=("stop", "size"), stop_rate=("stop", "mean"), rw_stop=("rw_stop", "mean"), R_stop=("R_stop", "mean"),
                              R_hold=("R_hold", "mean"), ret_stop=("ret_stop", "mean"), hold_ret=("hold_ret", "mean"), winner=("winner", "mean"),
                              ended=("ended", "mean"), r_unit=("r_unit", "mean"))
    b = st.groupby("date").agg(loss_r=("loss_r", "mean"), back_e=("back_e_cl", "mean"), rw_e=("rw_e", "mean"),
                               **{f"post_{h}": (f"post_{h}", "mean") for h in (20, 60, 120, 250)},
                               **{f"pidx_{h}": (f"post_idx_{h}", "mean") for h in (20, 60, 120, 250)})
    a = a.join(b, how="left")
    a["stop_minus_rw"] = a["stop_rate"] - a["rw_stop"]
    a["R_stop_minus_hold"] = a["R_stop"] - a["R_hold"]
    a["back_minus_rw"] = a["back_e"] - a["rw_e"]
    for h in (20, 60, 120, 250):
        a[f"post_vs_idx_{h}"] = a[f"post_{h}"] - a[f"pidx_{h}"]
    return a


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=None)
    args = ap.parse_args()
    import attr_lib as AL

    data = PL.data_dir(args.data)
    per: dict = {}
    for line in PL.LINES:
        f = PL.load_feat(data, line, with_tgt=True)
        dd = f["dd"].to_numpy()
        for u in U_ORDER:
            a = per_date(f, PL.universe_mask(dd, u))
            a["mkey"] = PL.month_key(a.index)
            per[(line, u)] = a
        del f
    rows, ct = [], []
    scopes = [("all_lines", list(PL.LINES))] + [(ln, [ln]) for ln in PL.LINES]
    for scope, lines in scopes:
        monthly = {}
        for u in U_ORDER:
            cat = pd.concat([per[(ln, u)] for ln in lines])
            m = cat.groupby("mkey")[METRICS].mean().sort_index()
            monthly[u] = m
            pm = PL.period_of_dates(pd.to_datetime(m.index.astype(str), format="%Y%m") + pd.offsets.MonthEnd(0))
            for pn, mask in pm.items():
                x = m[mask]
                if not len(x):
                    continue
                r = {"scope": scope, "universe": u, "period": pn, "months": int(len(x))}
                for c in METRICS:
                    bm = AL.boot_mean(x[c].to_numpy(), B=2000)
                    r[c] = bm["mean"]
                    if c in ("stop_rate", "stop_minus_rw", "R_stop", "R_hold", "R_stop_minus_hold", "loss_r", "post_vs_idx_250", "back_minus_rw"):
                        r[f"{c}_lo"], r[f"{c}_hi"] = bm["lo"], bm["hi"]
                rows.append(r)
        for u in U_ORDER:
            if u == "U50":
                continue
            j = monthly[u].join(monthly["U50"], how="inner", lsuffix="_a", rsuffix="_b")
            pm = PL.period_of_dates(pd.to_datetime(j.index.astype(str), format="%Y%m") + pd.offsets.MonthEnd(0))
            for pn, mask in pm.items():
                x = j[mask]
                if not len(x):
                    continue
                r = {"scope": scope, "a": u, "b": "U50", "period": pn, "months": int(len(x))}
                for c in ("stop_rate", "stop_minus_rw", "R_stop", "R_hold", "R_stop_minus_hold", "loss_r", "post_vs_idx_250", "back_minus_rw", "r_unit"):
                    d = PL.boot_mean_diff(x[f"{c}_a"].to_numpy(), x[f"{c}_b"].to_numpy(), B=2000)
                    r[c], r[f"{c}_lo"], r[f"{c}_hi"], r[f"{c}_share_pos"] = d["d"], d["lo"], d["hi"], d["share_pos"]
                ct.append(r)
    pd.DataFrame(rows).to_csv(PL.EXP / "premise_us_q4_stops.csv", index=False)
    pd.DataFrame(ct).to_csv(PL.EXP / "premise_us_q4_contrasts.csv", index=False)
    s = pd.DataFrame(rows)
    print(s[(s["scope"] == "all_lines")][["universe", "period", "months", "n", "stop_rate", "rw_stop", "R_stop", "R_hold", "loss_r", "post_vs_idx_250",
                                          "back_e", "rw_e"]].round(3).to_string(index=False), flush=True)
    c = pd.DataFrame(ct)
    print(c[(c["scope"] == "all_lines")][["a", "period", "stop_rate", "stop_rate_lo", "stop_rate_hi", "R_stop", "R_stop_lo", "R_stop_hi", "R_hold",
                                          "R_hold_lo", "R_hold_hi"]].round(3).to_string(index=False), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
