#!/usr/bin/env python3
"""premise_p2_verify_engine.py — 전제 검증(한국 2부)의 순위 파이프라인 대조. 사전 등록 부록 §5. 네트워크 없음.

  python backtest/premise_p2_verify_engine.py --data <큰 자료 폴더> [--seeds 10]

1. **앞선 검증의 운영 계좌를 새 패널에서 다시 만든다.** 새 패널을 기존 패널의 행(재무가 있던 행)으로 좁히고, 하락률 점수를
   기존 정의(2021-04 이후의 봉)로 바꿔 L을 매긴 뒤, 2부의 순위 함수로 상위 15를 잘라 새 시세로 돌린다.
   신호일마다 상위 목록이 앞선 시뮬레이터(struct_core.SMarket)와 같은 종목인지, 계좌의 연 수익이 앞선 문서와 같은지 본다.
2. **두 번째 구현으로 2부의 계좌를 다시 돌린다.** audit_replay.World 에 새 패널의 점수 칸(재무 네 신호, 운영 ATR 점수, 하락률 점수)을
   넘기면 그쪽이 L을 제 손으로 합성하고 순위·게이트·계좌를 따로 계산한다. 폭락주(L)와 덜 빠진 종목(Lx)의 순위 목록,
   순위 계좌, 무작위 계좌 몇 개가 이 연구의 것과 같은지 본다(월말 줄).

출력: exports/premise_p2_verify_engine.json
"""
from __future__ import annotations

import argparse
import json
import shutil
import time

import numpy as np
import pandas as pd

import premise_lib as PL
import premise_part2 as P2
from premise_lib import AL, C, D

PUBLISHED = {"me": -0.0369, "d08": 0.0181, "d15": -0.0002, "d22": -0.0510}
OLD_PANELS = {"me": PL.EXP / "exit_ohlc_cache/tmsim/panel_KR.parquet", "d08": PL.EXP / "exit_ohlc_cache/struct_in/panel_KR_d08.parquet",
              "d15": PL.EXP / "exit_ohlc_cache/struct_in/panel_KR_d15.parquet", "d22": PL.EXP / "exit_ohlc_cache/struct_in/panel_KR_d22.parquet"}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=None)
    ap.add_argument("--fund-tag", default="p2")
    ap.add_argument("--seeds", type=int, default=10)
    args = ap.parse_args()
    data = PL.data_dir(args.data)
    fund_name = f"fund_{args.fund_tag}.parquet"
    from screener import scoring
    import audit_replay as AR
    import struct_core as SC

    t0 = time.time()
    _a, series = PL.load_series(data)
    del _a
    M = PL.PMarket(series)
    w = D.l_weights()
    out: dict = {"reproduce_b0": {}, "second_implementation": {}}
    S = None
    feats = {}
    for line in PL.LINES:
        f = PL.load_feat(data, line, with_fund=True, fund_name=fund_name).reset_index(drop=True)
        feats[line] = f
        M.set_line(line)
        nk = len(M.dates)
        old = pd.read_parquet(OLD_PANELS[line], columns=["ticker", "date", "_score_fundamental", "_score_altman_z", "_score_piotroski", "_score_gross_profit"])
        old["date"] = pd.to_datetime(old["date"])
        old["o_f4"] = old[["_score_fundamental", "_score_altman_z", "_score_piotroski", "_score_gross_profit"]].notna().all(axis=1)
        key = f[["ticker", "date"]].merge(old[["ticker", "date", "o_f4"]], on=["ticker", "date"], how="left")["o_f4"].fillna(False).to_numpy(dtype=bool)
        dd_old_score = np.array([float(scoring.drawdown_score(x)) if np.isfinite(x) else np.nan for x in f["dd_old"]])
        Sm = np.column_stack([dd_old_score, f["atr_score"].to_numpy(float)] + [f[f"f_s_{k}"].to_numpy(float) for k in PL.FUND4])
        f["L_olddef"] = C.WL.composite(Sm, w)
        rank_mask = key & f["f_fund4"].to_numpy() & (f["dd_old"] >= 50.0).to_numpy()
        ok = f["gate"].to_numpy() & f["f_fund4"].to_numpy() & ~f["f_distress"].to_numpy()
        top = P2.ranked_study(f, rank_mask, ok, "L_olddef", nk)
        rr, st = P2.ranked_stats(M, top)
        S = SC.SMarket("KR", f"{line}_ohlc") if S is None else S.set_line(f"{line}_ohlc")
        same = sum(1 for k in range(nk) if [c.ticker for c in top[k]] == [c.ticker for c in S.top[k]])
        inter = [len({c.ticker for c in top[k]} & {c.ticker for c in S.top[k]}) for k in range(nk)]
        n_old = [len(S.top[k]) for k in range(nk)]
        out["reproduce_b0"][line] = {"dates": nk, "dates_with_identical_top_list": same, "mean_overlap": float(np.mean(inter)),
                                     "mean_old_list": float(np.mean(n_old)), "cagr_new_panel": st["cagr"], "cagr_published": PUBLISHED[line],
                                     "mdd_new_panel": st["mdd"], "n_pos": st["n_pos"]}
        print(f"[{line}] {json.dumps(out['reproduce_b0'][line])} · {time.time() - t0:.0f}s", flush=True)
        M._paths.clear()
    del S
    # ---- 2. 두 번째 구현(월말 줄)
    line = "me"
    f = feats[line]
    M.set_line(line)
    nk = len(M.dates)
    tmp = data / "kr_panel" / "replay_tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    if not (tmp / "ohlc_KR.parquet").exists():
        shutil.copyfile(data / "kr_panel" / "bars.parquet", tmp / "ohlc_KR.parquet")
    dd = f["dd"].to_numpy()
    f4 = f["f_fund4"].to_numpy()
    ok = f["gate"].to_numpy() & f4 & ~f["f_distress"].to_numpy()
    W = None
    for name, u, sc in (("U50_L", "U50", "f_L"), ("NC", "NC", "f_Lx")):
        um = PL.universe_mask(dd, u)
        x = f[um]
        panel = x[["ticker", "date"]].copy()
        panel["_score_drawdown"] = x["dd_score"].to_numpy() if sc == "f_L" else np.nan
        panel["_score_atr_risk"] = x["atr_score"].to_numpy()
        for k in PL.FUND4:
            panel[f"_score_{k}"] = x[f"f_s_{k}"].to_numpy()
        panel["_val_altman_z"], panel["_val_piotroski"] = x["f_v_altman_z"].to_numpy(), x["f_v_piotroski"].to_numpy()
        panel["_val_atr_risk"], panel["_pass_fundamental"] = 3.0, True
        if W is None:
            W = AR.World("KR", tmp, panel=panel)
        else:
            W.recandidate(panel=panel)
        top = P2.ranked_study(f, um & f4, ok, sc, nk)
        same_top = sum(1 for k in range(nk) if [c.ticker for c in W.top[k]] == [c.ticker for c in top[k]])
        ew = W.run(AR.Rules("B0"), W.ranked(), want_detail=False)["equity"]
        ep = M.run_x(AL.B0, PL.list_picks(top))["equity"]
        # 무작위: 두 번째 구현의 풀 순서(L 내림차순, 종목코드)와 같게 이쪽 풀을 세운다
        pools = [[] for _ in range(nk)]
        for k, g in f[ok & um].groupby("k"):
            g = g.sort_values([sc, "ticker"], ascending=[False, True])
            pools[int(k)] = [C.Cand(r.ticker, 0, float(getattr(r, sc)), int(r.si), int(r.ei), float(r.atr), float(r.atr_pct)) for r in g.itertuples()]
        same_pool = sum(1 for k in range(nk) if [c.ticker for c in W.pool[k]] == [c.ticker for c in pools[k]])
        diffs = []
        for s in range(args.seeds):
            a = W.run(AR.Rules("B0"), W.random(s), want_detail=False)["equity"]

            def pk(k, s=s):
                n = len(top[k])
                if n == 0:
                    return []
                order = np.random.default_rng([s, k]).permutation(len(pools[k]))[:n]
                return [pools[k][i] for i in order]
            b = M.run_x(AL.B0, pk)["equity"]
            diffs.append(float(np.max(np.abs(a - b))))
        out["second_implementation"][name] = {"dates": nk, "dates_with_identical_top_list": same_top, "dates_with_identical_pool": same_pool,
                                              "ranked_max_abs_equity_diff": float(np.max(np.abs(ew - ep))),
                                              "ranked_cagr_second_impl": float(np.expm1(np.log(ew[-1]) / M.years)),
                                              "random_seeds": args.seeds, "random_max_abs_equity_diff": float(max(diffs))}
        print(f"[me] {name}: {json.dumps(out['second_implementation'][name])} · {time.time() - t0:.0f}s", flush=True)
        M._paths.clear()
    shutil.rmtree(tmp, ignore_errors=True)
    (PL.EXP / "premise_p2_verify_engine.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
