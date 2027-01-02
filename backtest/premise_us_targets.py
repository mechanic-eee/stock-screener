#!/usr/bin/env python3
"""premise_us_targets.py — 전제 검증(미국): 패널 행마다의 **결과 변수**. 사전 등록(exports/premise_us_prereg_2027-01-02.md)을 커밋한 뒤에만 돌린다.

  python backtest/premise_us_targets.py --data <큰 자료 폴더> [--lines me d08 d15 d22]

패널의 모든 행
  c2c_60·120·250   신호 봉 종가 → 60·120·250 시장 거래일 뒤(그날까지의 마지막 봉) 종가. 창이 달력에서 아직 안 끝났으면 빈칸.
                   종목 봉이 먼저 끊기면 마지막 종가까지 든 것으로 계산하고 cut_<h> 로 표시한다.
  b2b_60·120·250   기존 검증 패널과 같은 정의(종목의 봉 번호로 h개 뒤) — 대조용
  idx_60·120·250   같은 창의 S&P 500 총수익지수 수익
엔진이 살 수 있는 행(eng_ok) — 포지션 하나를 운영 출구로 재생(계좌 한도 없음). attr_lib.position_stats 그대로:
  entry(진입 시가), complete(250거래일 창이 끝났는가), ended(종목 봉이 먼저 끊겼는가), hold_ret(손절 없이 창 끝까지), stop(손절됐는가),
  ret_stop(손절 규칙의 수익), trig(손절 발동 봉 번호), rw_stop(추세 없는 무작위 주가라면 손절될 확률), loss_r(손절 한 번의 손실, R),
  post_20·60·120·250 / post_idx_*(손절 체결 뒤의 수익과 같은 창의 지수), back_e_cl(원래 청산일까지 종가가 진입가를 다시 넘었는가), rw_e(그 기준선),
  r_unit(1R = 2.5 × ATR ÷ 진입가), R_stop = ret_stop ÷ r_unit, R_hold = hold_ret ÷ r_unit, fwd_250(진입가 → 250번째 시장 거래일 종가), winner(+30% 종가를 본 적이 있는가)
출력: <data>/us_panel/tgt_<줄>.parquet
"""
from __future__ import annotations

import argparse
import time

import numpy as np
import pandas as pd

import premise_us_lib as PL


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=None)
    ap.add_argument("--lines", nargs="+", default=list(PL.LINES))
    args = ap.parse_args()
    import attr_lib as AL

    data = PL.data_dir(args.data)
    t0 = time.time()
    allb, series = PL.load_series(data)
    M = PL.make_market(series)
    cal, tr, nd = M.cal, M.bench_tr, M.nd
    for line in args.lines:
        f = pd.read_parquet(data / "us_panel" / f"feat_{line}.parquet", columns=["ticker", "date", "k", "pos", "eng_ok", "si", "ei", "atr"])
        M.set_line(line)
        cp = np.array(M.cp)
        n = len(f)
        out = {f"{p}_{h}": np.full(n, np.nan) for p in ("c2c", "b2b", "idx") for h in PL.HZ}
        cut = {h: np.zeros(n, dtype=bool) for h in PL.HZ}
        pcols = ["entry", "hold_ret", "ret_stop", "rw_stop", "loss_r", "post_20", "post_60", "post_120", "post_250", "post_idx_20", "post_idx_60",
                 "post_idx_120", "post_idx_250", "rw_e", "r_unit", "fwd_250", "trig", "n_bars"]
        pos_out = {c: np.full(n, np.nan) for c in pcols}
        flags = {c: np.zeros(n, dtype=bool) for c in ("complete", "ended", "stop", "back_e_cl", "winner")}
        kk, pp = f["k"].to_numpy(), f["pos"].to_numpy()
        eng, si_a, ei_a, atr_a = f["eng_ok"].to_numpy(), f["si"].to_numpy(), f["ei"].to_numpy(), f["atr"].to_numpy(float)
        for t, ix in f.groupby("ticker", sort=False).indices.items():
            ab = allb[t]
            da, ca = ab.dates, ab.close
            nb = len(ca)
            last_ok = da[-1] < M.end_guard                       # 종목 봉이 달력 끝보다 먼저 끊겼다
            s = series.get(t)
            for i in ix:
                c0, pos = int(cp[kk[i]]), int(pp[i])
                px = ca[pos]
                for h in PL.HZ:
                    if c0 + h <= nd - 1:
                        j = int(np.searchsorted(da, cal[c0 + h], side="right")) - 1
                        out[f"c2c_{h}"][i] = ca[max(j, pos)] / px - 1.0
                        out[f"idx_{h}"][i] = tr[c0 + h] / tr[c0] - 1.0
                        cut[h][i] = bool(j == nb - 1 and da[-1] < cal[c0 + h] and last_ok)
                        if pos + h < nb:
                            out[f"b2b_{h}"][i] = ca[pos + h] / px - 1.0
                        elif last_ok:
                            out[f"b2b_{h}"][i] = ca[-1] / px - 1.0
                if eng[i] and s is not None:
                    st = AL.position_stats(s, int(ei_a[i]), float(atr_a[i]), c0, cal, tr, M.end_guard, grid=(2.5,), full=True)
                    ru = 2.5 * st["atr"] / st["entry"]
                    pos_out["entry"][i], pos_out["hold_ret"][i], pos_out["ret_stop"][i] = st["entry"], st["hold_ret"], st["ret_2.5"]
                    pos_out["rw_stop"][i], pos_out["r_unit"][i], pos_out["fwd_250"][i] = st["rw_stop"], ru, st["fwd_250"]
                    pos_out["trig"][i], pos_out["n_bars"][i] = st["trig_2.5"], st["n_bars"]
                    flags["complete"][i], flags["ended"][i], flags["stop"][i], flags["winner"][i] = st["complete"], st["ended"], st["stop_2.5"], st["winner"]
                    if st["stop_2.5"]:
                        pos_out["loss_r"][i] = st["loss_r"]
                        for h in (20, 60, 120, 250):
                            pos_out[f"post_{h}"][i], pos_out[f"post_idx_{h}"][i] = st[f"post_{h}"], st[f"post_idx_{h}"]
                        flags["back_e_cl"][i] = st["back_e_cl"]
                        pos_out["rw_e"][i] = st["rw_e"]
        res = f[["ticker", "date", "k"]].copy()
        for c, v in out.items():
            res[c] = v
        for h in PL.HZ:
            res[f"cut_{h}"] = cut[h]
        for c, v in pos_out.items():
            res[c] = v
        for c, v in flags.items():
            res[c] = v
        res["R_stop"] = res["ret_stop"] / res["r_unit"]
        res["R_hold"] = res["hold_ret"] / res["r_unit"]
        res.to_parquet(data / "us_panel" / f"tgt_{line}.parquet", index=False)
        print(f"  [{line}] {n}행 · 재생 {int(eng.sum())} · 창이 끝난 것 {int(res['complete'].sum())} · {time.time() - t0:.0f}s", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
