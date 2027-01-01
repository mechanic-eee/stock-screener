#!/usr/bin/env python3
"""audit_03_compare_replay.py — 두 번째 구현(audit_replay.py)과 원 연구의 산출물을 줄 단위로 비교한다.

  python backtest/audit_03_compare_replay.py [--tm tmsim_shipped] [--seeds 1000]
비교 대상: exports/tmsim_trades_{KR,US}.csv(B0 거래) · tmsim_equity_{KR,US}.csv(변형 8개 일별 곡선·투자 비중·레짐) ·
  tmsim_signals_{KR,US}.csv(신호일 상태) · tmsim_levels.csv · tmsim_random.csv(무작위 1,000개 분포).
출력: exports/audit_replay_compare.json, exports/audit_replay_trades_{KR,US}.csv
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
import audit_replay as A  # noqa: E402

EXP = A.EXP
pd.set_option("display.width", 250)
pd.set_option("display.max_columns", 40)
pd.set_option("display.max_rows", 300)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tm", default="tmsim_shipped")
    ap.add_argument("--seeds", type=int, default=1000)
    ap.add_argument("--markets", nargs="+", default=["KR", "US"])
    args = ap.parse_args()
    tmdir = EXP / "exit_ohlc_cache" / args.tm
    out: dict = {"intermediates": args.tm}
    lv = pd.read_csv(EXP / "tmsim_levels.csv")
    rnd = pd.read_csv(EXP / "tmsim_random.csv")
    for mk in args.markets:
        t0 = time.time()
        W = A.World(mk, tmdir)
        d0 = W.cp[0]
        dates = W.cal[d0:]
        res = {}
        print(f"===== {mk}: 월말 {len(W.months)}개, 달력 {pd.Timestamp(dates[0]).date()} ~ {pd.Timestamp(dates[-1]).date()} ({len(dates)}일), 적재 {time.time() - t0:.0f}s")
        theirs_eq = pd.read_csv(EXP / f"tmsim_equity_{mk}.csv")
        rep = {}
        for rules in A.VARIANTS:
            r = W.run(rules, W.ranked())
            m = A.metrics(r["equity"], dates)
            kinds = pd.Series([t["kind"] for t in r["trades"]]).value_counts().to_dict()
            closed = sum(v for k, v in kinds.items() if k != "open")
            mine = {"cagr": m["cagr"], "mdd": m["mdd"], "vol": m["vol"], "n_pos": len(r["trades"]), "invested_mean": float(r["invested"].mean()),
                    "stop_share": kinds.get("stop", 0) / closed if closed else float("nan"), "min_cash": r["min_cash"],
                    "identity_gap": float(r["equity"][-1] - (1.0 + r["pnl_sum"] - r["costs"])), "kinds": kinds,
                    "cost_per_year": r["costs"] / m["years"], "t2_share": float(np.mean([t["t2"] for t in r["trades"]]))}
            th = lv[(lv["market"] == mk) & (lv["variant"] == rules.name)].iloc[0]
            eq_diff = float(np.abs(r["equity"] - theirs_eq[rules.name].to_numpy()).max())
            rep[rules.name] = {"mine": mine, "theirs": {k: float(th[k]) for k in ("cagr", "mdd", "vol", "n_pos", "invested_mean", "stop_share", "t2_share", "cost_per_year")},
                               "equity_max_abs_diff": eq_diff, "equity_end_mine": float(r["equity"][-1]), "equity_end_theirs": float(theirs_eq[rules.name].iloc[-1])}
            res[rules.name] = r
            print(f"  {rules.name:10s} mine cagr {m['cagr']:+.4f} mdd {m['mdd']:.4f} n {len(r['trades']):3d} inv {r['invested'].mean():.3f} | "
                  f"theirs cagr {th['cagr']:+.4f} mdd {th['mdd']:.4f} n {int(th['n_pos']):3d} inv {th['invested_mean']:.3f} | 곡선 최대 차이 {eq_diff:.2e} "
                  f"| 현금 최저 {r['min_cash']:.3f} 항등식 {mine['identity_gap']:.1e}")
        # ---- B0 거래 줄 단위
        mine_tr = pd.DataFrame(res["B0"]["trades"])
        mine_tr.round(6).to_csv(EXP / f"audit_replay_trades_{mk}.csv", index=False)
        th_tr = pd.read_csv(EXP / f"tmsim_trades_{mk}.csv", dtype={"ticker": str})
        key = ["signal", "ticker"]
        mm = th_tr.merge(mine_tr, on=key, how="outer", suffixes=("_t", "_m"), indicator=True)
        both = mm[mm["_merge"] == "both"]
        same = both[(both["entry_date_t"] == both["entry_date_m"]) & (both["exit_date_t"] == both["exit_date_m"]) & (both["kind_t"] == both["kind_m"])
                    & ((both["entry_t"] - both["entry_m"]).abs() < 1e-6 * both["entry_t"].abs() + 1e-9)
                    & ((both["exit_t"] - both["exit_m"]).abs() < 1e-6 * both["exit_t"].abs() + 1e-9)
                    & (both["t2_t"] == both["t2_m"])
                    & ((both["weight1_t"] - both["weight1_m"]).abs() < 2e-5) & ((both["weight2_t"] - both["weight2_m"]).abs() < 2e-5)
                    & ((both["ret_t"] - both["ret_m"]).abs() < 2e-5)]
        rep["B0_trades"] = {"theirs": len(th_tr), "mine": len(mine_tr), "only_theirs": int((mm["_merge"] == "left_only").sum()),
                            "only_mine": int((mm["_merge"] == "right_only").sum()), "identical_all_fields": len(same)}
        print(f"  B0 거래: 저쪽 {len(th_tr)} · 내 것 {len(mine_tr)} · 저쪽에만 {rep['B0_trades']['only_theirs']} · 내 것에만 {rep['B0_trades']['only_mine']} · 모든 항목 일치 {len(same)}")
        diff = mm[~mm.index.isin(same.index)]
        if len(diff):
            print(diff.to_string())
        # ---- 신호일 상태
        th_sig = pd.read_csv(EXP / f"tmsim_signals_{mk}.csv")
        my_sig = pd.DataFrame(res["B0"]["log"])
        sg = th_sig.merge(my_sig, on="date", suffixes=("_t", "_m"))
        sg_bad = sg[(sg["above_t"] != sg["above_m"]) | (sg["n_hold_t"] != sg["n_hold_m"]) | ((sg["heat_t"] - sg["heat_m"]).abs() > 2e-3)
                    | (sg["bought_t"] != sg["bought_m"]) | (sg["why_t"] != sg["why_m"])]
        rep["B0_signal_days"] = {"n": len(sg), "mismatch": len(sg_bad)}
        print(f"  B0 신호일 {len(sg)}개 중 상태 불일치 {len(sg_bad)}")
        if len(sg_bad):
            print(sg_bad.to_string())
        # ---- 투자 비중·레짐·지수 곡선
        rep["invested_max_abs_diff"] = float(np.abs(res["B0"]["invested"] - theirs_eq["B0_invested"].to_numpy()).max())
        rep["regime_mismatch_days"] = int((W.above[d0:].astype(int) != theirs_eq["regime_above"].to_numpy()).sum())
        idx = W.index[d0:] / W.index[d0]
        rep["index_curve_max_abs_diff"] = float(np.abs(idx - theirs_eq["INDEX"].to_numpy()).max())
        mi = A.metrics(idx, dates)
        rep["index"] = {"cagr": mi["cagr"], "mdd": mi["mdd"]}
        print(f"  투자 비중 최대 차이 {rep['invested_max_abs_diff']:.2e} · 레짐 불일치 {rep['regime_mismatch_days']}일 · 지수 곡선 최대 차이 {rep['index_curve_max_abs_diff']:.2e} · 지수 연 {mi['cagr']:+.4f} 낙폭 {mi['mdd']:.4f}")
        # ---- 무작위 기준선(B0 규칙)
        if args.seeds:
            t1 = time.time()
            cagr = np.empty(args.seeds)
            mdd = np.empty(args.seeds)
            npos, stopsh, inv = [], [], []
            curves = np.empty((args.seeds, len(dates)))
            for seed in range(args.seeds):
                r = W.run(A.VARIANTS[0], W.random(seed))
                m = A.metrics(r["equity"], dates)
                cagr[seed], mdd[seed] = m["cagr"], m["mdd"]
                curves[seed] = r["equity"]
                kinds = pd.Series([t["kind"] for t in r["trades"]]).value_counts().to_dict()
                closed = sum(v for k, v in kinds.items() if k != "open")
                npos.append(len(r["trades"]))
                stopsh.append(kinds.get("stop", 0) / closed if closed else np.nan)
                inv.append(float(r["invested"].mean()))
            b0 = rep["B0"]["mine"]["cagr"]
            th = rnd[(rnd["market"] == mk) & (rnd["variant"] == "B0")].iloc[0]
            mine_r = {"cagr_p05": float(np.quantile(cagr, .05)), "cagr_p50": float(np.quantile(cagr, .5)), "cagr_p95": float(np.quantile(cagr, .95)),
                      "cagr_mean": float(cagr.mean()), "mdd_p05": float(np.quantile(mdd, .05)), "mdd_p50": float(np.quantile(mdd, .5)),
                      "mdd_p95": float(np.quantile(mdd, .95)), "ranked_pctile": float((cagr < b0).mean()),
                      "ranked_pctile_le": float((cagr <= b0).mean()), "n_pos_mean": float(np.mean(npos)), "stop_share_mean": float(np.nanmean(stopsh)),
                      "invested_mean": float(np.mean(inv)), "share_random_negative": float((cagr < 0).mean())}
            theirs_r = {k: float(th[k]) for k in ("cagr_p05", "cagr_p50", "cagr_p95", "cagr_mean", "mdd_p05", "mdd_p50", "mdd_p95", "ranked_pctile",
                                                  "rand_n_pos_mean", "rand_stop_share_mean", "rand_invested_mean")}
            q = {f"RAND_p{p:02d}": float(np.abs(np.quantile(curves, p / 100, axis=0) - theirs_eq[f"RAND_p{p:02d}"].to_numpy()).max()) for p in (5, 50, 95)}
            rep["random_B0"] = {"seeds": args.seeds, "mine": mine_r, "theirs": theirs_r, "quantile_curve_max_abs_diff": q}
            print(f"  무작위 {args.seeds}개 ({time.time() - t1:.0f}s): 내 것 {json.dumps({k: round(v, 4) for k, v in mine_r.items()})}")
            print(f"      저쪽 {json.dumps({k: round(v, 4) for k, v in theirs_r.items()})}")
            print(f"      분위 곡선 최대 차이 {q}")
        out[mk] = rep
    (EXP / "audit_replay_compare.json").write_text(json.dumps(out, ensure_ascii=False, indent=1, default=float), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
