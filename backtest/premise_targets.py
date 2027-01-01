#!/usr/bin/env python3
"""premise_targets.py — 전제 검증(한국 1부)의 결과 변수. **사전 등록(exports/premise_prereg_2027-01-02.md)을 커밋한 뒤에만 돌린다.**

  python backtest/premise_targets.py --data <큰 자료 폴더> [--lines me d08 d15 d22]

패널의 모든 행에: 신호일 종가 → 60·120·250 시장 거래일 뒤 종가의 수익(fwd_h, 끊긴 종목은 마지막 종가까지)과 같은 창의 지수 수익(idx_h).
엔진이 살 수 있는 행(eng_ok)에: 다음 봉 시가 진입 · 2.5×ATR 종가 손절 · 250거래일 시간 청산으로 재생한 포지션 통계
  (수익 분해의 attr_lib.position_stats 를 그대로 부른다 — 손절 여부, 손절을 둔 수익, 손절 없는 수익, 잡음 기준선, 손절 뒤 수익 등).
  op_R = 손절을 둔 수익 ÷ (2.5×ATR÷진입가) · hold_R = 손절 없이 든 수익을 같은 단위로.

출력: <data>/kr_panel/tgt_<줄>.parquet
"""
from __future__ import annotations

import argparse
import time

import numpy as np
import pandas as pd

import premise_lib as PL
from premise_lib import AL

KEEP = ["entry", "e0", "fwd_60", "fwd_120", "fwd_250", "complete", "ended", "n_bars", "hold_ret", "stop_2.5", "ret_2.5", "trig_2.5",
        "winner", "max_close_ret", "mae_all_atr", "rw_stop", "rw_win", "sigma_daily", "loss_r", "post_20", "post_60", "post_120",
        "post_250", "post_idx_20", "post_idx_60", "post_idx_120", "post_idx_250", "back_e_cl", "back_e_hi", "back_1r_cl", "rw_e", "rw_1r"]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=None)
    ap.add_argument("--lines", nargs="+", default=list(PL.LINES))
    args = ap.parse_args()
    data = PL.data_dir(args.data)
    t0 = time.time()
    allb, series = PL.load_series(data)
    M = PL.PMarket(series)
    cal, bench, nd = M.cal, M.bench, M.nd
    print(f"시세 {len(allb)}종목 · {time.time() - t0:.0f}s", flush=True)
    for line in args.lines:
        f = pd.read_parquet(data / "kr_panel" / f"feat_{line}.parquet",
                            columns=["ticker", "date", "k", "bar_date", "close_T", "eng_ok", "si", "ei", "atr", "atr_pct"])
        M.set_line(line)
        cps = np.array(M.cp)
        n = len(f)
        out = {f"c2c_{h}": np.full(n, np.nan) for h in PL.HZ}
        out.update({f"idx_{h}": np.full(n, np.nan) for h in PL.HZ})
        out["trunc_250"] = np.zeros(n, dtype=bool)
        stats: list[dict | None] = [None] * n
        tick = f["ticker"].to_numpy()
        kk = f["k"].to_numpy()
        bar = f["bar_date"].to_numpy(dtype="datetime64[ns]")
        eng = f["eng_ok"].to_numpy()
        ei_a, atr_a = f["ei"].to_numpy(), f["atr"].to_numpy()
        for i in range(n):
            t = tick[i]
            ab = allb[t]
            cp = int(cps[kk[i]])
            pos = int(np.searchsorted(ab.dates, bar[i]))
            px = ab.close[pos]
            for h in PL.HZ:
                if cp + h <= nd - 1:
                    j = int(np.searchsorted(ab.dates, cal[cp + h], side="right")) - 1
                    out[f"c2c_{h}"][i] = ab.close[max(j, pos)] / px - 1.0
                    out[f"idx_{h}"][i] = bench[cp + h] / bench[cp] - 1.0
                    if h == 250 and j == len(ab.dates) - 1 and ab.dates[-1] < M.end_guard:
                        out["trunc_250"][i] = True
            if eng[i]:
                stats[i] = AL.position_stats(series[t], int(ei_a[i]), float(atr_a[i]), cp, cal, bench, M.end_guard, grid=(2.5,), full=True)
            if (i + 1) % 100000 == 0:
                print(f"    [{line}] {i + 1}/{n} · {time.time() - t0:.0f}s", flush=True)
        res = f[["ticker", "date", "k"]].copy()
        for c, v in out.items():
            res[c] = v
        for c in KEEP:
            res[f"p_{c}"] = [s.get(c, np.nan) if s is not None else np.nan for s in stats]
        risk = 2.5 * f["atr"].to_numpy() / res["p_entry"].to_numpy()
        res["op_R"] = res["p_ret_2.5"].to_numpy(dtype=float) / risk
        res["hold_R"] = res["p_hold_ret"].to_numpy(dtype=float) / risk
        for c in ("p_complete", "p_ended", "p_stop_2.5", "p_winner", "p_back_e_cl", "p_back_e_hi", "p_back_1r_cl"):
            res[c] = res[c].astype(float)
        res.to_parquet(data / "kr_panel" / f"tgt_{line}.parquet", index=False)
        print(f"  [{line}] {n}행 · 엔진 포지션 {int(eng.sum())} · 창이 끝난 것 {int(np.nansum(res['p_complete']))} · {time.time() - t0:.0f}s", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
