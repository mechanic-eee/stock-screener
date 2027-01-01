#!/usr/bin/env python3
"""audit_14_ops_atr.py — 순위의 ATR 점수를 **운영 정의(OHLC true range)** 로 바꾸면 머리기사 숫자와 변형 비교가 어떻게 달라지는가.

원 연구는 순위에 종가만으로 계산한 ATR 점수를 썼다(사전 등록 §8에 적힘, "순위 상관 0.94 ~ 0.96"). 운영 랭킹은 OHLC ATR을 쓴다
(src/screener/filters/atr_risk.py — 스냅샷의 high/low). 게이트·손절은 두 쪽 모두 OHLC다.
여기서는 두 번째 구현으로 (가) 연구의 순위 (나) 운영 ATR 순위 두 가지에서 변형 8개와 무작위 계좌를 같이 돌린다.

  python backtest/audit_14_ops_atr.py [--seeds 1000]
출력: exports/audit_ops_atr_levels.csv, exports/audit_ops_atr_summary.json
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
SPLIT = np.datetime64("2024-12-31")


def yearly(eq: np.ndarray, dates: np.ndarray) -> dict:
    s = pd.Series(eq, index=pd.DatetimeIndex(dates))
    last = s.groupby(s.index.year).last()
    prev = last.shift(1)
    prev.iloc[0] = s.iloc[0]
    return {int(y): float(v) for y, v in (last / prev - 1).items()}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", type=int, default=1000)
    ap.add_argument("--markets", nargs="+", default=["KR", "US"])
    args = ap.parse_args()
    rows, summ = [], {}
    for mk in args.markets:
        W = A.World(mk, EXP / "exit_ohlc_cache" / "tmsim_shipped")
        dates = W.cal[W.cp[0]:]
        years = float((dates[-1] - dates[0]) / np.timedelta64(1, "D")) / 365.25
        summ[mk] = {}
        for mode in ("study", "ohlc"):
            t0 = time.time()
            W.recandidate(atr_score="panel" if mode == "study" else "ohlc")
            res = {}
            for rules in A.VARIANTS:
                r = W.run(rules, W.ranked())
                m = A.metrics(r["equity"], dates)
                kinds = pd.Series([t["kind"] for t in r["trades"]]).value_counts().to_dict()
                closed = sum(v for k, v in kinds.items() if k != "open")
                tr = pd.DataFrame(r["trades"])
                res[rules.name] = r
                rows.append({"market": mk, "ranking_atr": mode, "variant": rules.name, "cagr": m["cagr"], "ann_log": m["ann_log"], "mdd": m["mdd"], "vol": m["vol"],
                             "n_pos": len(tr), "stop_share": kinds.get("stop", 0) / closed if closed else np.nan, "invested": float(r["invested"].mean()),
                             "mean_ret": float(tr["ret"].mean()), "median_ret": float(tr["ret"].median()), "end_equity": float(r["equity"][-1])})
            b0 = res["B0"]
            tr = pd.DataFrame(b0["trades"])
            rec = {"B0": {k: v for k, v in rows[-8].items() if k not in ("market", "ranking_atr", "variant")},
                   "B0_years": yearly(b0["equity"], dates),
                   "B0_reentries": int(tr.duplicated("ticker").sum()),
                   "B0_log_why": pd.Series([x["why"] for x in b0["log"]]).value_counts().to_dict(),
                   "B0_months_bought": int(sum(x["bought"] > 0 for x in b0["log"])),
                   "B0_heat_mean_when_holding": float(np.mean([x["heat"] for x in b0["log"] if x["n_hold"] > 0])),
                   "contrasts_ann_log": {v.name: float(A.metrics(res[v.name]["equity"], dates)["ann_log"] - A.metrics(b0["equity"], dates)["ann_log"]) for v in A.VARIANTS[1:]},
                   "contrasts_mdd": {v.name: float(A.metrics(res[v.name]["equity"], dates)["mdd"] - A.metrics(b0["equity"], dates)["mdd"]) for v in A.VARIANTS[1:]}}
            if args.seeds:
                lr = np.empty((args.seeds, len(dates) - 1))
                cg, md, ns, ss, iv = (np.empty(args.seeds) for _ in range(5))
                for seed in range(args.seeds):
                    rr = W.run(A.VARIANTS[0], W.random(seed))
                    mm = A.metrics(rr["equity"], dates)
                    cg[seed], md[seed] = mm["cagr"], mm["mdd"]
                    lr[seed] = np.diff(np.log(rr["equity"]))
                    kk = pd.Series([t["kind"] for t in rr["trades"]]).value_counts().to_dict()
                    cl = sum(v for k2, v in kk.items() if k2 != "open")
                    ns[seed], ss[seed], iv[seed] = len(rr["trades"]), (kk.get("stop", 0) / cl if cl else np.nan), rr["invested"].mean()
                mean_curve = np.exp(np.concatenate([[0.0], np.cumsum(lr.mean(axis=0))]))
                rb = np.diff(np.log(b0["equity"]))
                d = rb - lr.mean(axis=0)
                front = (dates[1:] <= SPLIT)
                rec["random"] = {"p05": float(np.quantile(cg, .05)), "p50": float(np.quantile(cg, .5)), "p95": float(np.quantile(cg, .95)),
                                 "pctile_of_B0": float((cg < rec["B0"]["cagr"]).mean()), "mdd_p50": float(np.quantile(md, .5)),
                                 "n_pos_mean": float(ns.mean()), "stop_share_mean": float(np.nanmean(ss)), "invested_mean": float(iv.mean()),
                                 "B0_minus_random_mean_ann_log": float(d.sum() / (len(d) / 252.0)),
                                 "front": float(d[front].sum() / (front.sum() / 252.0)), "back": float(d[~front].sum() / ((~front).sum() / 252.0)),
                                 "random_mean_years": yearly(mean_curve, dates)}
            summ[mk][mode] = rec
            print(f"[{mk} · 순위 ATR = {mode}] B0 연 {rec['B0']['cagr']:+.4f} 낙폭 {rec['B0']['mdd']:.4f} 포지션 {rec['B0']['n_pos']} 손절 {rec['B0']['stop_share']:.2f} 투자 {rec['B0']['invested']:.3f} "
                  f"재진입 {rec['B0_reentries']} 히트 평균 {rec['B0_heat_mean_when_holding']:.1f} 매수한 달 {rec['B0_months_bought']} {rec['B0_log_why']}")
            print("    연도별 " + json.dumps({k: round(v, 3) for k, v in rec["B0_years"].items()}))
            print("    변형 − B0 (연 로그수익) " + json.dumps({k: round(v, 4) for k, v in rec["contrasts_ann_log"].items()}))
            print("    변형 − B0 (최대 낙폭) " + json.dumps({k: round(v, 4) for k, v in rec["contrasts_mdd"].items()}))
            if args.seeds:
                x = rec["random"]
                print(f"    무작위 {args.seeds}개: 5% {x['p05']:+.4f} 중앙 {x['p50']:+.4f} 95% {x['p95']:+.4f} · B0의 자리 {x['pctile_of_B0']:.3f} · B0 − 무작위 평균 {x['B0_minus_random_mean_ann_log']:+.4f} "
                      f"(앞 {x['front']:+.4f} / 뒤 {x['back']:+.4f}) · 무작위 손절 {x['stop_share_mean']:.3f} 투자 {x['invested_mean']:.3f} ({time.time() - t0:.0f}s)", flush=True)
                print("    무작위 평균 연도별 " + json.dumps({k: round(v, 3) for k, v in x["random_mean_years"].items()}))
            pd.DataFrame(rows).round(5).to_csv(EXP / "audit_ops_atr_levels.csv", index=False)
            (EXP / "audit_ops_atr_summary.json").write_text(json.dumps(summ, ensure_ascii=False, indent=1, default=float), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
