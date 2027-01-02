#!/usr/bin/env python3
"""premise_verify_engine.py — 전제 검증(한국 1부)의 엔진·시세 대조. **사전 등록을 커밋한 뒤에 돌린다**(수익을 계산한다). 네트워크 없음.

  python backtest/premise_verify_engine.py --data <큰 자료 폴더> [--seeds 1000]

1. 기존 패널 + 기존 시세로 앞선 검증의 운영 계좌(B0, 운영 ATR 순위)를 세 가지로 돌린다:
   (가) struct_core.SMarket(앞선 검증의 시뮬레이터) (나) 이 연구의 PMarket(같은 후보 목록을 넣는다) (다) 두 번째 구현 audit_replay.World.
   세 곡선이 같아야 한다. 앞선 문서의 숫자(월말 −3.7%, 8일 +1.8%, 15일 0.0%, 22일 −5.1%)와도 같아야 한다.
2. 같은 풀에서 뽑은 무작위 계좌 1,000개의 분포가 앞선 문서와 같은가(월말: 중앙 −0.7%, 5 ~ 95% −7.7 ~ +12.5%).
3. 시세를 새로 받은 봉으로 바꾸면: 기존 풀의 같은 (신호일, 종목)에서 운영 ATR%·진입가·출구(사유·날짜)·수익이 얼마나 같은가.
   같은 순위표를 새 시세로 돌린 운영 계좌의 연 수익.
4. 전향수익: 분기말 패널(options_panel_KR)의 fwd_60/120/250 과 새 패널의 종가 기준 수익이 같은가.
5. 앞선 검증의 운영 계좌 일별 수익을 <data>/kr_panel/ref_b0_<줄>.npz 로 저장한다(Q2-lite 의 비교용).

출력: exports/premise_verify_engine.json
"""
from __future__ import annotations

import argparse
import json
import time

import numpy as np
import pandas as pd

import premise_lib as PL
from premise_lib import AL, C

PUBLISHED = {"me": (-0.0369, 0.255), "d08": (0.0181, 0.153), "d15": (-0.0002, 0.164), "d22": (-0.0510, 0.242)}      # 수익 분해 §10의 표(연 수익, 낙폭)
PUB_RANDOM_ME = (-0.077, -0.007, 0.125)                                                                              # 독립 검증 §F: 5% / 중앙 / 95%


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=None)
    ap.add_argument("--seeds", type=int, default=1000)
    args = ap.parse_args()
    data = PL.data_dir(args.data)
    import audit_replay as AR
    import struct_core as SC

    t0 = time.time()
    out: dict = {"lines": {}}
    S = None
    W = None
    _allb, new_series = PL.load_series(data)
    del _allb
    M_new = PL.PMarket(new_series)
    for line in PL.LINES:
        S = SC.SMarket("KR", f"{line}_ohlc") if S is None else S.set_line(f"{line}_ohlc")
        d0 = S.cp[0]
        dates = S.cal[d0:]
        r_s = S.run(SC.Design("B0"), S.ranked_picks(), detail=True)
        eq_s = r_s["equity"]
        years = float((dates[-1] - dates[0]) / np.timedelta64(1, "D")) / 365.25
        cagr = float((eq_s[-1] / eq_s[0]) ** (1 / years) - 1)
        rr = np.diff(np.log(eq_s))
        rec = {"smarket_cagr": cagr, "smarket_mdd": AL.mdd_of(rr), "published_cagr": PUBLISHED[line][0], "published_mdd": PUBLISHED[line][1],
               "n_pos": int(r_s["n_pos"]), "pool_mean": float(np.mean([len(p) for p in S.pool])), "top_mean": float(np.mean([len(p) for p in S.top]))}
        # (나) PMarket + 기존 시세 + 같은 후보 목록
        M_old = PL.PMarket(S.series, S.cal, S.bench)
        M_old.set_dates(S.dates)
        r_p = M_old.run_x(AL.B0, PL.list_picks(S.top))
        rec["pmarket_vs_smarket_max_abs_equity_diff"] = float(np.max(np.abs(r_p["equity"] - eq_s)))
        # (다) 두 번째 구현
        if W is None:
            W = AR.World("KR", C.TM, atr_score="ohlc")
        else:
            W.recandidate(atr_score="ohlc", panel=pd.read_parquet(SC.SMarket.panel_path("KR", line)))
        r_w = W.run(AR.Rules("B0"), W.ranked(), want_detail=False)
        rec["audit_replay_vs_smarket_max_abs_equity_diff"] = float(np.max(np.abs(r_w["equity"] - eq_s)))
        np.savez_compressed(data / "kr_panel" / f"ref_b0_{line}.npz", b0=rr, dates=dates.astype("datetime64[ns]").astype(np.int64))
        # 2. 무작위 분포(같은 풀, 순위 상위와 같은 개수)
        if args.seeds:
            res = PL.run_accounts(M_old, S.pool, args.seeds, n_fn=lambda k, top=S.top: len(top[k]))
            ann = res["A"].astype(np.float64).sum(axis=1) / M_old.years
            cg = np.expm1(ann)
            rec.update(random_cagr_p05=float(np.quantile(cg, 0.05)), random_cagr_p50=float(np.quantile(cg, 0.5)),
                       random_cagr_p95=float(np.quantile(cg, 0.95)), random_ann_mean=float(ann.mean()),
                       place=float((cg < cagr).mean()), random_stop_share=float(res["n_stop"].sum() / res["n_closed"].sum()),
                       random_invested=float(res["invested"].mean()))
            if line == "me":
                rec["published_random_p05_p50_p95"] = list(PUB_RANDOM_ME)
        # 3. 새 시세로 바꾸면
        M_new.set_dates(S.dates)
        n = miss = same_kind = same_x = 0
        atr_ratio, ret_diff, r_diff = [], [], []
        top_new = []
        for k, pool in enumerate(S.pool):
            tset = {c.ticker for c in S.top[k]}
            tn = []
            for c in pool:
                c2 = M_new.cand(c.ticker, k, c.rank, c.L)
                n += 1
                if c2 is None:
                    miss += 1
                    continue
                if c.ticker in tset:
                    tn.append(c2)
                p, p2 = M_old.path(c, k, True), M_new.path(c2, k, True)
                atr_ratio.append(c2.atr_pct / c.atr_pct)
                same_kind += int(p.kind == p2.kind)
                same_x += int(p.kind == p2.kind and p.x == p2.x)
                ret_diff.append((p2.exit_px / p2.entry) - (p.exit_px / p.entry))
                r_diff.append((p2.exit_px - p2.entry) / (2.5 * p2.atr) - (p.exit_px - p.entry) / (2.5 * p.atr))
            top_new.append(sorted(tn, key=lambda c: c.rank))
        ar, rd_, rdf = np.array(atr_ratio), np.array(ret_diff), np.array(r_diff)
        r_n = M_new.run_x(AL.B0, PL.list_picks(top_new))
        rn = np.diff(np.log(r_n["equity"]))
        rec.update(pool_positions=n, not_in_new_data=miss, atr_ratio_median=float(np.median(ar)),
                   atr_within_1pct=float((np.abs(ar - 1) <= 0.01).mean()), atr_within_5pct=float((np.abs(ar - 1) <= 0.05).mean()),
                   same_exit_kind=float(same_kind / max(1, len(ar))), same_exit_kind_and_day=float(same_x / max(1, len(ar))),
                   ret_within_half_pp=float((np.abs(rd_) <= 0.005).mean()), ret_abs_diff_p99=float(np.quantile(np.abs(rd_), 0.99)),
                   R_abs_diff_median=float(np.median(np.abs(rdf))), R_mean_old_minus_new=float(-rdf.mean()),
                   b0_same_ranks_new_bars_cagr=float(np.expm1(AL.ann(rn, M_new.spy))), b0_same_ranks_new_bars_mdd=AL.mdd_of(rn),
                   b0_same_ranks_new_bars_npos=int(r_n["n_pos"]))
        M_old._paths.clear()
        M_new._paths.clear()
        S._gp.clear()
        out["lines"][line] = rec
        print(f"[{line}] {json.dumps({k: (round(v, 5) if isinstance(v, float) else v) for k, v in rec.items()}, ensure_ascii=False)} · {time.time() - t0:.0f}s", flush=True)
    # 4. 전향수익: 분기말 패널과
    op = pd.read_parquet(PL.EXP / "options_panel_KR.parquet", columns=["ticker", "date", "fwd_60", "fwd_120", "fwd_250"])
    op["date"] = pd.to_datetime(op["date"])
    f = pd.read_parquet(data / "kr_panel" / "feat_me.parquet", columns=["ticker", "date"])
    t = pd.read_parquet(data / "kr_panel" / "tgt_me.parquet", columns=["ticker", "date", "c2c_60", "c2c_120", "c2c_250"])
    m = op.merge(f.merge(t, on=["ticker", "date"]), on=["ticker", "date"], how="inner")
    fw = {"rows_compared": int(len(m)), "dates": int(m["date"].nunique())}
    for h in PL.HZ:
        a, b = m[f"fwd_{h}"].to_numpy(float) / 100.0, m[f"c2c_{h}"].to_numpy(float)
        ok = np.isfinite(a) & np.isfinite(b)
        d = np.abs(a - b)[ok]
        fw[f"h{h}"] = {"n": int(ok.sum()), "within_0.1pp": float((d <= 0.001).mean()), "within_1pp": float((d <= 0.01).mean()),
                       "abs_diff_p99": float(np.quantile(d, 0.99)), "mean_old": float(a[ok].mean()), "mean_new": float(b[ok].mean()),
                       "old_only_value": int((np.isfinite(a) & ~np.isfinite(b)).sum()), "new_only_value": int((~np.isfinite(a) & np.isfinite(b)).sum())}
    out["forward_returns_vs_quarter_end_panel"] = fw
    print(json.dumps(fw, ensure_ascii=False), flush=True)
    (PL.EXP / "premise_verify_engine.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
