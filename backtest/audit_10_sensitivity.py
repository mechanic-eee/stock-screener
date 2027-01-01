#!/usr/bin/env python3
"""audit_10_sensitivity.py — 원 연구가 "재지 않는다"고 적은 해석 차이를 두 번째 구현으로 잰다.

  ops_order   운영 순서: 결측 종목까지 넣고 상위 15를 자른 뒤 결측을 떨어뜨린다(연구는 결측을 먼저 빼고 순위)
  ohlc_atr    순위의 ATR 점수를 운영 정의(OHLC true range)로 계산(연구는 종가만으로 계산한 값)
  ops_both    위 둘 다
  stop_signal 손절가 = 신호일 종가 − 2.5×ATR (to_watchlist 초안. 연구는 진입 시가 − 2.5×ATR)
  drop_failed 운영 랭킹처럼 fundamental 필터가 passed=False(자본잠식·약신호 2개)인 종목을 순위표에서 뺀다
  heat_entry  히트를 설계 문서의 식 (진입가 − 손절가)로 센다 — 연구는 "한도를 없애는 것과 같다"고 적었다
  no_reentry3 (탐색) 손절된 종목을 3개월 동안 다시 사지 않는다
  delist50    (무작위 계좌에만 영향) 상폐로 끝난 포지션의 마지막 종가를 50% 깎는다

설정마다 순위 계좌(B0 규칙)와 무작위 계좌 N개를 돌려 연 수익·낙폭·백분위를 적는다.
  python backtest/audit_10_sensitivity.py [--seeds 1000] [--markets KR US]
출력: exports/audit_sensitivity.csv
"""
from __future__ import annotations

import argparse
import dataclasses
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

CONFIGS = [
    ("study", dict(), dict()),
    ("ops_order", dict(rank_mode="ops"), dict()),
    ("ohlc_atr", dict(atr_score="ohlc"), dict()),
    ("ops_both", dict(rank_mode="ops", atr_score="ohlc"), dict()),
    ("drop_failed", dict(drop_failed=True), dict()),
    ("stop_signal", dict(), dict(stop_anchor="signal")),
    ("heat_entry", dict(), dict(heat_basis="entry")),
    ("heat_off", dict(), dict(heat_cap=None)),
    ("no_reentry3", dict(), dict(no_reentry_months=3)),
    ("delist50", dict(), dict(delist_haircut=0.5)),
]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", type=int, default=1000)
    ap.add_argument("--markets", nargs="+", default=["KR", "US"])
    ap.add_argument("--only", nargs="*", default=None)
    args = ap.parse_args()
    rows = []
    for mk in args.markets:
        W = A.World(mk, EXP / "exit_ohlc_cache" / "tmsim_shipped")
        dates = W.cal[W.cp[0]:]
        base_top = None
        for name, cand_kw, rule_kw in CONFIGS:
            if args.only and name not in args.only:
                continue
            t0 = time.time()
            W.recandidate(**cand_kw)
            rules = dataclasses.replace(A.Rules("B0"), **rule_kw)
            r = W.run(rules, W.ranked())
            m = A.metrics(r["equity"], dates)
            kinds = pd.Series([t["kind"] for t in r["trades"]]).value_counts().to_dict()
            closed = sum(v for k, v in kinds.items() if k != "open")
            tops = [tuple(c.ticker for c in t) for t in W.top]
            if name == "study":
                base_top = tops
            same6 = float(np.mean([a[:6] == b[:6] for a, b in zip(tops, base_top)])) if base_top else np.nan
            overlap = float(np.mean([len(set(a) & set(b)) / max(1, len(b)) for a, b in zip(tops, base_top)])) if base_top else np.nan
            six = float(np.mean([len(set(a[:6]) & set(b[:6])) for a, b in zip(tops, base_top)])) if base_top else np.nan
            why = pd.Series([x["why"] for x in r["log"]]).value_counts().to_dict()
            rec = {"market": mk, "config": name, "cagr": m["cagr"], "mdd": m["mdd"], "n_pos": len(r["trades"]), "invested": float(r["invested"].mean()),
                   "stop_share": kinds.get("stop", 0) / closed if closed else np.nan, "exit_delist": kinds.get("delist", 0),
                   "n_top_mean": float(np.mean([len(t) for t in W.top])), "months_no_candidates": int(sum(len(t) == 0 for t in W.top)),
                   "top15_missing_mean": float(np.mean(W.n_top_missing)), "first6_same_as_study": same6, "top_overlap_with_study": overlap, "first6_common_with_study": six,
                   "end_regime": why.get("regime", 0), "end_heat": why.get("heat", 0), "end_full": why.get("full", 0),
                   "end_exhausted": why.get("cands_exhausted", 0), "months_bought": int(sum(x["bought"] > 0 for x in r["log"]))}
            if args.seeds:
                cg = np.empty(args.seeds)
                md = np.empty(args.seeds)
                nd_ = 0
                for seed in range(args.seeds):
                    rr = W.run(rules, W.random(seed))
                    mm = A.metrics(rr["equity"], dates)
                    cg[seed], md[seed] = mm["cagr"], mm["mdd"]
                    nd_ += sum(1 for t in rr["trades"] if t["kind"] == "delist")
                rec.update(rand_p05=float(np.quantile(cg, .05)), rand_p50=float(np.quantile(cg, .5)), rand_p95=float(np.quantile(cg, .95)),
                           rand_mean=float(cg.mean()), pctile=float((cg < m["cagr"]).mean()), rand_mdd_p50=float(np.quantile(md, .5)),
                           rand_delist_exits_per_account=nd_ / args.seeds)
            rows.append(rec)
            print(f"[{mk}] {name:12s} cagr {m['cagr']:+.4f} mdd {m['mdd']:.4f} n {len(r['trades']):3d} inv {rec['invested']:.3f} stop {rec['stop_share']:.2f} "
                  f"top {rec['n_top_mean']:.1f} miss15 {rec['top15_missing_mean']:.1f} first6same {same6:.2f} first6common {six:.1f}/6 top15overlap {overlap:.2f} "
                  + (f"| rand p05 {rec['rand_p05']:+.4f} p50 {rec['rand_p50']:+.4f} p95 {rec['rand_p95']:+.4f} pctile {rec['pctile']:.3f} delist/acct {rec['rand_delist_exits_per_account']:.2f}" if args.seeds else "")
                  + f" ({time.time() - t0:.0f}s)", flush=True)
            pd.DataFrame(rows).round(5).to_csv(EXP / "audit_sensitivity.csv", index=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
