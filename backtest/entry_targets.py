#!/usr/bin/env python3
"""entry_targets.py — 진입 조건 검증(2027-01-01)의 목표 열. **사전 등록(exports/entry_prereg_2027-01-01.md)을 커밋한 뒤에만 돌린다.**

  python backtest/entry_targets.py                 # KR + US, 약 1분

입력: exports/exit_ohlc_cache/tmsim/entry/feat_{KR,US}.parquet (entry_features.py)
출력: exports/exit_ohlc_cache/tmsim/entry/tgt_{KR,US}.parquet (git 제외), exports/entry_targets_summary.csv

포지션의 경로(언제 얼마에 나가는가)는 계좌 시뮬레이터의 tmsim_core.Market.path 를 그대로 부른다.
정의는 사전 등록 §2.
"""
from __future__ import annotations

import argparse
import time

import numpy as np
import pandas as pd

import entry_lib as E

C = E.C
H = (60, 120, 250)
MIN_SESS = 60            # 주 목표 op_R: 진입 뒤 시장 거래일이 이만큼은 있어야 한다


def targets(M: C.Market, feat: pd.DataFrame) -> pd.DataFrame:
    cal, bench, nd = M.cal, M.bench, M.nd
    rows = []
    for r in feat[["ticker", "date", "k", "cp", "si", "ei", "atr", "atr_pct", "rank", "L"]].itertuples(index=False):
        s = M.series[r.ticker]
        k, cp, ei = int(r.k), int(r.cp), int(r.ei)
        p = M.path(C.Cand(r.ticker, int(r.rank), float(r.L), int(r.si), ei, float(r.atr), float(r.atr_pct)), k, True)
        entry, atr = p.entry, float(r.atr)
        risk = C.STOP_K * atr
        rec = {"ticker": r.ticker, "date": r.date, "entry": entry, "entry_gap": entry / float(s.close[int(r.si)]) - 1.0,
               "kind": p.kind, "trig_rel": int(p.trig_rel), "hold": int(p.x - p.e0), "sess_avail": int(nd - 1 - p.e0)}
        # ---- 운영 출구
        op_ret = p.exit_px / entry - 1.0
        rec["op_ret"] = op_ret
        rec["op_R"] = (p.exit_px - entry) / risk if risk > 0 else np.nan
        if p.t2 != -1:                       # 2트랜치(계좌와 같은 집행): 절반씩, 2차는 15봉 뒤 시가
            rec["op_ret_2t"] = p.exit_px / ((entry + p.t2_px) / 2.0) - 1.0
            rec["op_R_2t"] = (0.5 * (p.exit_px - entry) + 0.5 * (p.exit_px - p.t2_px)) / risk
        else:
            rec["op_ret_2t"] = op_ret
            rec["op_R_2t"] = 0.5 * (p.exit_px - entry) / risk
        idx_in = bench[p.e0 - 1]
        idx_out = bench[p.x - 1] if p.kind == "stop" else bench[p.x]
        rec["op_idx"] = idx_out / idx_in - 1.0
        rec["op_xs"] = op_ret - rec["op_idx"]
        # ---- 손절 발동
        n_obs = p.last - ei + 1
        ended = p.kind == "delist"
        trig = p.trig_rel
        for nb in (20, 60):
            if 0 <= trig < nb:
                rec[f"stop{nb}"] = 1.0
            elif n_obs >= nb or ended:
                rec[f"stop{nb}"] = 0.0
            else:
                rec[f"stop{nb}"] = np.nan
        rec["stop250"] = 1.0 if trig >= 0 else (np.nan if p.kind == "open" else 0.0)
        # ---- 손절 없는 경로
        for h in H:
            if cp + h <= nd - 1:
                j = int(np.searchsorted(s.dates, cal[cp + h], side="right")) - 1
                fwd = float(s.close[j]) / entry - 1.0
                rec[f"fwd_{h}"] = fwd
                rec[f"xs_{h}"] = fwd - (bench[cp + h] / bench[cp] - 1.0)
                if h in (60, 250) and atr > 0:
                    rec[f"mae_atr_{h}"] = (entry - float(s.low[ei:j + 1].min())) / atr
                    rec[f"mfe_atr_{h}"] = (float(s.high[ei:j + 1].max()) - entry) / atr
            else:
                rec[f"fwd_{h}"] = rec[f"xs_{h}"] = np.nan
                if h in (60, 250):
                    rec[f"mae_atr_{h}"] = rec[f"mfe_atr_{h}"] = np.nan
        # 청산 전까지 가장 멀리 간 순행 폭(ATR 단위)
        xb = ei + trig if trig >= 0 else p.last
        rec["mfe_pre_exit_atr"] = (float(s.high[ei:xb + 1].max()) - entry) / atr if atr > 0 else np.nan
        rows.append(rec)
    t = pd.DataFrame(rows)
    t.loc[t["sess_avail"] < MIN_SESS, ["op_R", "op_ret", "op_R_2t", "op_ret_2t", "op_xs", "op_idx"]] = np.nan
    return t


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--markets", nargs="+", default=list(E.MKS))
    args = ap.parse_args()
    summ = []
    for mk in args.markets:
        t0 = time.time()
        feat = pd.read_parquet(E.OUT / f"feat_{mk}.parquet")
        M = C.Market(mk)
        t = targets(M, feat)
        f = feat[["ticker", "date", "pool", "top15", "sample"]].merge(t, on=["ticker", "date"])
        for h in H:       # 코호트(풀) 상대
            base = f[f["pool"]].groupby("date")[f"fwd_{h}"].mean().rename("_b")
            f = f.merge(base, left_on="date", right_index=True, how="left")
            f[f"rel_{h}"] = f[f"fwd_{h}"] - f.pop("_b")
        f.drop(columns=["pool", "top15", "sample"]).to_parquet(E.OUT / f"tgt_{mk}.parquet", index=False)
        for smp in ("disc", "hold"):
            for grp, mask in (("pool", f["pool"]), ("top15", f["top15"])):
                g = f[mask & (f["sample"] == smp)]
                by = g.groupby("date")
                rec = {"market": mk, "sample": smp, "group": grp, "rows": int(len(g)), "dates": int(g["date"].nunique()),
                       "dates_op_R": int(by["op_R"].apply(lambda x: x.notna().any()).sum())}
                for c in ("op_R", "op_R_2t", "op_ret", "op_xs", "stop20", "stop60", "stop250", "fwd_60", "fwd_120", "fwd_250",
                          "xs_60", "xs_120", "xs_250", "mae_atr_60", "mfe_atr_60", "mae_atr_250", "mfe_atr_250"):
                    rec[c] = float(by[c].mean().mean())            # 날짜 동일가중
                rec["op_R_median"] = float(g["op_R"].median())
                rec["kind_stop"] = float((g["kind"] == "stop").mean())
                rec["kind_open"] = float((g["kind"] == "open").mean())
                rec["kind_delist"] = float((g["kind"] == "delist").mean())
                summ.append(rec)
        print(f"[{mk}] 목표 {len(t)}행 · {time.time() - t0:.0f}s", flush=True)
    s = pd.DataFrame(summ)
    s.round(4).to_csv(E.EXP / "entry_targets_summary.csv", index=False)
    pd.set_option("display.width", 250)
    pd.set_option("display.max_columns", 40)
    print(s.round(3).T.to_string())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
