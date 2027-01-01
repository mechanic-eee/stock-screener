#!/usr/bin/env python3
"""struct_run.py — 매매 구조 검증(2027-01-01): 설계마다 순위 계좌 1개 + 무작위 계좌(달마다 새로 / 지속형) 시드 N개를 돌려
중간 결과를 캐시에 쓴다. 네트워크 없음. 표는 struct_agg.py 가 만든다.

  python backtest/struct_run.py --market KR                 # 1단계 + (있으면) 2단계 전부, 시드 1,000개
  python backtest/struct_run.py --market US --jobs 6
  python backtest/struct_run.py --market KR --designs B0 BE1 --seeds 200
  python backtest/struct_run.py --market KR --stage 2       # 2단계 설계만(B0 등 기준은 캐시에 있어야 한다)

출력(git 제외): exports/exit_ohlc_cache/struct/{KR,US}/<설계>.npz · <설계>.json · <설계>_trades.csv
사전 등록: exports/struct_prereg_2027-01-01.md
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

import struct_core as S  # noqa: E402
import struct_designs as SD  # noqa: E402

CACHE = S.TM.parent / "struct"
_W: dict = {}


def _init(mk: str, n_seeds: int) -> None:
    M = S.SMarket(mk)
    _W["M"], _W["n"] = M, n_seeds
    _W["iid"] = [M.random_picks(s) for s in range(n_seeds)]
    _W["sticky"] = [M.sticky_picks(s) for s in range(n_seeds)]


def run_design(name: str) -> dict:
    M: S.SMarket = _W["M"]
    n_seeds = _W["n"]
    ds = SD.all_designs()[name]
    t0 = time.time()
    M._gp.clear()            # 경로 캐시는 설계마다 비운다(출구 규칙마다 후보 전체의 경로가 쌓여 작업 하나가 1GB를 넘었다)
    mk = M.mk
    d0 = M.cp[0]
    dates = M.cal[d0:]
    nr = len(dates) - 1
    yrs = nr / 252.0
    m_front, m_back = S.sub_masks(dates, M.split)
    ridx = M.bench[d0 + 1:] / M.bench[d0:-1] - 1.0

    def matched(res: dict) -> np.ndarray:
        """전날 주식(+지수)에 넣어 둔 비중만큼만 지수를 든 가상 계좌의 일별 로그수익."""
        w = res["w"] if res["w_idx"] is None else res["w"] + res["w_idx"]
        return np.log1p(np.clip(w[:-1], 0.0, None) * ridx)

    # ---- 순위 계좌
    res = M.run(ds, M.ranked_picks(), detail=True)
    eq = res["equity"]
    tr = pd.DataFrame(res["trades"])
    trace = pd.DataFrame(res["trace"])
    vc = trace["why"].value_counts()
    closed = sum(v for kk, v in res["kinds"].items() if kk != "open")
    meta = {"market": mk, "design": name, "n_pos": res["n_pos"], "kinds": res["kinds"],
            "stop_share": res["kinds"].get("stop", 0) / closed if closed else None,
            "n_t2": res["n_t2"], "n_part": res["n_part"], "hold_sessions": res["hold_sessions"], "hold_days": res["hold_days"],
            "cost_paid": res["cost_paid"], "cost_sleeve": res["cost_sleeve"], "identity_gap": res["identity_gap"],
            "min_cash": float(res["min_cash"]), "invested_mean": res["invested_mean"],
            "days_invested": float((res["w"] > 1e-9).mean()),
            "sig_months": int(len(trace)), "months_bought": int((trace["bought"] > 0).sum()),
            "end_regime": int(vc.get("regime", 0)), "end_heat": int(vc.get("heat", 0)), "end_full": int(vc.get("full", 0)),
            "nobuy_heat": int(((trace["why"] == "heat") & (trace["bought"] == 0)).sum()),
            "heat_mean_when_holding": float(trace.loc[trace["n_hold"] > 0, "heat"].mean()) if (trace["n_hold"] > 0).any() else None,
            "reentry_blocked": int(trace["reentry_blocked"].fillna(0).sum()) if "reentry_blocked" in trace else 0,
            "mean_r_mult": float(tr["r_mult"].mean()) if len(tr) else None,
            "reentries": int(tr.duplicated("ticker").sum()) if len(tr) else 0}
    out = {"ranked_eq": eq, "ranked_w": res["w"], "ranked_matched": matched(res)}

    # ---- 무작위 계좌
    for sampler in ("iid", "sticky"):
        picks = _W[sampler]
        A = np.empty((n_seeds, nr), dtype=np.float32)
        mt = np.empty(n_seeds)
        npos = np.empty(n_seeds)
        nstop = np.empty(n_seeds)
        nclosed = np.empty(n_seeds)
        invm = np.empty(n_seeds)
        cost = np.empty(n_seeds)
        minc = np.empty(n_seeds)
        for s in range(n_seeds):
            r = M.run(ds, picks[s])
            A[s] = np.diff(np.log(r["equity"]))
            mt[s] = matched(r).sum() / yrs
            k = r["kinds"]
            npos[s], nstop[s] = r["n_pos"], k.get("stop", 0)
            nclosed[s] = sum(v for kk, v in k.items() if kk != "open")
            invm[s], cost[s], minc[s] = r["invested_mean"], (r["cost_paid"] + r["cost_sleeve"]) / yrs, r["min_cash"]
        A64 = A.astype(np.float64)
        out.update({f"{sampler}_ann": A64.sum(axis=1) / yrs,
                    f"{sampler}_ann_front": A64[:, m_front].sum(axis=1) / (m_front.sum() / 252.0),
                    f"{sampler}_ann_back": A64[:, m_back].sum(axis=1) / (m_back.sum() / 252.0),
                    f"{sampler}_mdd": S.rows_mdd(A64), f"{sampler}_mdd_front": S.rows_mdd(A64[:, m_front]),
                    f"{sampler}_mdd_back": S.rows_mdd(A64[:, m_back]), f"{sampler}_matched": mt,
                    f"{sampler}_npos": npos, f"{sampler}_nstop": nstop, f"{sampler}_nclosed": nclosed,
                    f"{sampler}_invested": invm, f"{sampler}_cost": cost, f"{sampler}_mincash": minc,
                    f"{sampler}_mean": A64.mean(axis=0)})
    d = CACHE / mk
    d.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(d / f"{name}.npz", **out)
    tr.to_csv(d / f"{name}_trades.csv", index=False)
    trace.to_csv(d / f"{name}_trace.csv", index=False)
    meta["seconds"] = round(time.time() - t0, 1)
    meta["n_seeds"] = n_seeds
    (d / f"{name}.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    return meta


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--market", choices=["KR", "US"], required=True)
    ap.add_argument("--stage", choices=["1", "2", "all"], default="all")
    ap.add_argument("--designs", nargs="+", default=None)
    ap.add_argument("--seeds", type=int, default=1000)
    ap.add_argument("--jobs", type=int, default=1)
    args = ap.parse_args()
    if args.designs:
        names = args.designs
    else:
        names = []
        if args.stage in ("1", "all"):
            names += [d.name for d in SD.STAGE1]
        if args.stage in ("2", "all"):
            names += [d.name for d in SD.stage2()]
    unknown = [n for n in names if n not in SD.all_designs()]
    if unknown:
        raise SystemExit(f"모르는 설계: {unknown}")
    t0 = time.time()
    print(f"[{args.market}] 설계 {len(names)}개 · 시드 {args.seeds}개 · 작업 {args.jobs}개", flush=True)
    if args.jobs <= 1:
        _init(args.market, args.seeds)
        for n in names:
            m = run_design(n)
            print(f"  {n:12s} 순위 계좌 포지션 {m['n_pos']:3d} · {m['seconds']}s · 누적 {time.time() - t0:.0f}s", flush=True)
    else:
        with ProcessPoolExecutor(max_workers=args.jobs, initializer=_init, initargs=(args.market, args.seeds)) as ex:
            for m in ex.map(run_design, names):
                print(f"  {m['design']:12s} 순위 계좌 포지션 {m['n_pos']:3d} · {m['seconds']}s · 누적 {time.time() - t0:.0f}s", flush=True)
    print(f"[{args.market}] 끝 {time.time() - t0:.0f}s", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
