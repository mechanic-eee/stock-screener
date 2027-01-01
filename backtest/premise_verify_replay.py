#!/usr/bin/env python3
"""premise_verify_replay.py — 새 모집단의 무작위 계좌를 **두 번째 구현**(audit_replay.World)으로 다시 돌려 이 연구의 계좌와 견준다.

  python backtest/premise_verify_replay.py --data <큰 자료 폴더> [--line me] [--seeds 20]

premise_verify_engine.py 는 기존 패널·기존 시세에서 세 구현이 같다는 것을 보였다. 여기서는 **새로 받은 시세와 새 풀**(재무 없음)에서
같은지를 본다. audit_replay 는 tmsim_core·attr_lib 를 쓰지 않고 하루씩 도는 별도 구현이고, ATR 도 제 손으로 계산한다.
  · 두 번째 구현에 풀의 행을 그대로 넘긴다(재무 점수 칸은 같은 값으로 채워 순위가 종목코드 순이 되게 한다 → 같은 난수로 같은 종목이 뽑힌다).
  · 신호일마다 두 구현의 풀이 같은 종목인지, 시드마다 일별 자산이 같은지 본다.

출력: exports/premise_verify_replay.json
"""
from __future__ import annotations

import argparse
import json
import shutil
import time

import numpy as np
import pandas as pd

import premise_lib as PL
from premise_lib import AL


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=None)
    ap.add_argument("--line", default="me")
    ap.add_argument("--seeds", type=int, default=20)
    ap.add_argument("--universes", nargs="+", default=["U50", "NC"])
    args = ap.parse_args()
    data = PL.data_dir(args.data)
    import audit_replay as AR

    t0 = time.time()
    tmp = data / "kr_panel" / "replay_tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    if not (tmp / "ohlc_KR.parquet").exists():
        shutil.copyfile(data / "kr_panel" / "bars.parquet", tmp / "ohlc_KR.parquet")
    f = PL.load_feat(data, args.line, with_fund=False).reset_index(drop=True)
    _a, series = PL.load_series(data)
    del _a
    M = PL.PMarket(series).set_line(args.line)
    nk = len(M.dates)
    out = {"line": args.line, "seeds": args.seeds, "universes": {}}
    W = None
    for u in args.universes:
        m = f["gate"].to_numpy() & PL.universe_mask(f["dd"].to_numpy(), u)
        pools = PL.pools_by_date(f, m, nk)
        panel = f.loc[m, ["ticker", "date"]].copy()
        for k in AR.WEIGHTS:
            panel[f"_score_{k}"] = 50.0
        panel["_val_altman_z"], panel["_val_piotroski"], panel["_val_atr_risk"], panel["_pass_fundamental"] = 5.0, 9.0, 3.0, True
        if W is None:
            W = AR.World("KR", tmp, panel=panel)
        else:
            W.recandidate(panel=panel)
        same_pool = sum(1 for k in range(nk) if [c.ticker for c in W.pool[k]] == [c.ticker for c in pools[k]])
        atr_dev = max((abs(a.atr / b.atr - 1.0) for k in range(nk) for a, b in zip(W.pool[k], pools[k]) if a.ticker == b.ticker), default=0.0)
        diffs, ann_w, ann_p = [], [], []
        for s in range(args.seeds):
            ew = W.run(AR.Rules("B0"), W.random(s), want_detail=False)["equity"]
            ep = M.run_x(AL.B0, PL.random_picks(pools, s))["equity"]
            diffs.append(float(np.max(np.abs(ew - ep))))
            ann_w.append(float(np.log(ew[-1]) / M.years))
            ann_p.append(float(np.log(ep[-1]) / M.years))
        out["universes"][u] = {"dates": nk, "dates_with_identical_pool": same_pool, "max_rel_atr_diff": float(atr_dev),
                               "seeds_identical_equity_1e-9": int(sum(d < 1e-9 for d in diffs)), "max_abs_equity_diff": float(max(diffs)),
                               "mean_ann_second_impl": float(np.mean(ann_w)), "mean_ann_this_study": float(np.mean(ann_p))}
        print(f"[{args.line}] {u}: {json.dumps(out['universes'][u])} · {time.time() - t0:.0f}s", flush=True)
        M._paths.clear()
    (PL.EXP / "premise_verify_replay.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    shutil.rmtree(tmp, ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
