#!/usr/bin/env python3
"""struct_run.py — 매매 구조 검증(2027-01-01): 줄(진입일 × 순위의 ATR 정의)마다, 설계마다 순위 계좌 1개 +
무작위 계좌(달마다 새로 / 지속형) 시드 N개를 돌려 중간 결과를 캐시에 쓴다. 네트워크 없음. 표는 struct_agg.py 가 만든다.

  python backtest/struct_run.py --market KR                     # 한국 8줄 × 설계 39개 × 시드 1,000개 (약 30분)
  python backtest/struct_run.py --market US                     # 미국 4줄 (약 25분, 메모리 약 1GB)
  python backtest/struct_run.py --market KR --lines me_ohlc --designs B0 R05_N12 --seeds 200

프로세스 하나로 돈다(시세를 한 번만 읽고 줄을 바꿔 가며 후보만 다시 만든다). 다른 작업과 겹치지 않게 시장 하나씩 돌린다.
출력(git 제외): exports/exit_ohlc_cache/struct/{KR,US}/<줄>/<설계>.npz · .json · _trades.csv · _trace.csv, 줄마다 _line.npz · _line.json
사전 등록: exports/struct_prereg_2027-01-01.md · 수정 1: exports/struct_prereg_amendment_2027-01-01.md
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

import struct_core as S  # noqa: E402
import struct_designs as SD  # noqa: E402

CACHE = S.TM.parent / "struct"


def line_meta(M: S.SMarket) -> None:
    """줄의 달력·지수·풀 크기. 집계(struct_agg.py)가 시세를 다시 읽지 않도록 여기서 써 둔다."""
    d0 = M.cp[0]
    d = CACHE / M.mk / M.line
    d.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(d / "_line.npz", dates=M.cal[d0:].astype("datetime64[ns]").astype(np.int64), cp=np.array(M.cp) - d0,
                        idx_eq=M.bench_tr[d0:] / M.bench_tr[d0], idx_price_eq=M.bench[d0:] / M.bench[d0],
                        regime=M.regime[d0:].astype(bool))
    small = M.small_pool_months()
    meta = {"market": M.mk, "line": M.line, "label": S.line_label(M.line), "start": str(pd.Timestamp(M.cal[d0]).date()),
            "end": str(pd.Timestamp(M.cal[-1]).date()), "years": M.years, "sessions_per_year": M.spy, "n_signals": len(M.cp),
            "top_mean": float(np.mean([len(t) for t in M.top])), "pool_mean": float(np.mean([len(t) for t in M.pool])),
            "pool_min": int(min(len(t) for t in M.pool)), "small_pool_months": small, "n_small_pool": len(small),
            "months_below_200d": int(sum(1 for c in M.cp if not M.regime[c])),
            "atr_ratio_median": None if M.atr_mode == "study" else M.atr_ratio_median,
            "index": "S&P 500 총수익지수" if M.mk == "US" else "KOSPI(가격지수)"}
    (d / "_line.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")


def run_design(M: S.SMarket, name: str, picks: dict, n_seeds: int) -> dict:
    ds = SD.all_designs()[name]
    t0 = time.time()
    M._gp.clear()            # 경로 캐시는 설계마다 비운다(출구 규칙마다 후보 전체의 경로가 쌓여 1GB를 넘는다)
    mk = M.mk
    d0 = M.cp[0]
    dates = M.cal[d0:]
    nr = len(dates) - 1
    yrs, spy = M.years, M.spy
    m_front, m_back = S.sub_masks(dates, M.split)
    ridx = M.bench_tr[d0 + 1:] / M.bench_tr[d0:-1] - 1.0

    def matched(res: dict) -> np.ndarray:
        """전날 주식(+지수)에 넣어 둔 비중만큼만 지수를 든 가상 계좌의 일별 로그수익."""
        w = res["w"] if res["w_idx"] is None else res["w"] + res["w_idx"]
        return np.log1p(np.clip(w[:-1], 0.0, None) * ridx)

    # ---- 순위 계좌
    res = M.run(ds, M.ranked_picks(), detail=True)
    tr = pd.DataFrame(res["trades"])
    trace = pd.DataFrame(res["trace"])
    vc = trace["why"].value_counts()
    closed = sum(v for kk, v in res["kinds"].items() if kk != "open")
    meta = {"market": mk, "line": M.line, "design": name, "n_pos": res["n_pos"], "kinds": res["kinds"],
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
            "reentries": int(res["n_rebuy"])}
    out = {"ranked_eq": res["equity"], "ranked_w": res["w"], "ranked_matched": matched(res)}

    # ---- 무작위 계좌
    for sampler in ("iid", "sticky"):
        pk = picks[sampler]
        A = np.empty((n_seeds, nr), dtype=np.float32)
        mt, npos, nstop, nclosed, invm, cost, minc, rebuy = (np.empty(n_seeds) for _ in range(8))
        for s in range(n_seeds):
            r = M.run(ds, pk[s])
            A[s] = np.diff(np.log(r["equity"]))
            mt[s] = matched(r).sum() / yrs
            k = r["kinds"]
            npos[s], nstop[s], rebuy[s] = r["n_pos"], k.get("stop", 0), r["n_rebuy"]
            nclosed[s] = sum(v for kk, v in k.items() if kk != "open")
            invm[s], cost[s], minc[s] = r["invested_mean"], (r["cost_paid"] + r["cost_sleeve"]) / yrs, r["min_cash"]
        A64 = A.astype(np.float64)
        out.update({f"{sampler}_ann": A64.sum(axis=1) / yrs,
                    f"{sampler}_ann_front": A64[:, m_front].sum(axis=1) / (m_front.sum() / spy),
                    f"{sampler}_ann_back": A64[:, m_back].sum(axis=1) / (m_back.sum() / spy),
                    f"{sampler}_mdd": S.rows_mdd(A64), f"{sampler}_mdd_front": S.rows_mdd(A64[:, m_front]),
                    f"{sampler}_mdd_back": S.rows_mdd(A64[:, m_back]), f"{sampler}_matched": mt,
                    f"{sampler}_npos": npos, f"{sampler}_nstop": nstop, f"{sampler}_nclosed": nclosed, f"{sampler}_rebuy": rebuy,
                    f"{sampler}_invested": invm, f"{sampler}_cost": cost, f"{sampler}_mincash": minc,
                    f"{sampler}_mean": A64.mean(axis=0)})
    d = CACHE / mk / M.line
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
    ap.add_argument("--lines", nargs="+", default=None)
    ap.add_argument("--stage", choices=["1", "2", "all"], default="all")
    ap.add_argument("--designs", nargs="+", default=None)
    ap.add_argument("--seeds", type=int, default=1000)
    ap.add_argument("--resume", action="store_true", help="캐시에 이미 있는 (줄, 설계)는 건너뛴다")
    args = ap.parse_args()
    lines = args.lines or S.LINES[args.market]
    if args.designs:
        names = args.designs
    else:
        names = []
        if args.stage in ("1", "all"):
            names += [d.name for d in SD.STAGE1]
        if args.stage in ("2", "all"):
            names += [d.name for d in SD.stage2()]
    unknown = [n for n in names if n not in SD.all_designs()] + [x for x in lines if x not in S.LINES[args.market]]
    if unknown:
        raise SystemExit(f"모르는 설계·줄: {unknown}")
    t0 = time.time()
    print(f"[{args.market}] 줄 {len(lines)}개 · 설계 {len(names)}개 · 시드 {args.seeds}개", flush=True)
    M = None
    for line in lines:
        M = S.SMarket(args.market, line) if M is None else M.set_line(line)
        line_meta(M)
        picks = {"iid": [M.random_picks(s) for s in range(args.seeds)], "sticky": [M.sticky_picks(s) for s in range(args.seeds)]}
        print(f"  [{line}] {S.line_label(line)} · 신호 {len(M.cp)}개 · 시작 {pd.Timestamp(M.cal[M.cp[0]]).date()} · {time.time() - t0:.0f}s", flush=True)
        for n in names:
            if args.resume and (CACHE / args.market / line / f"{n}.json").exists():
                continue
            m = run_design(M, n, picks, args.seeds)
            print(f"    {n:16s} 순위 계좌 포지션 {m['n_pos']:3d} · {m['seconds']}s · 누적 {time.time() - t0:.0f}s", flush=True)
    print(f"[{args.market}] 끝 {time.time() - t0:.0f}s", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
