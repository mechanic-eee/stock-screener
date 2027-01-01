#!/usr/bin/env python3
"""entry_targets.py — 진입 조건 검증(2027-01-01)의 목표 열. **사전 등록과 그 수정을 커밋한 뒤에만 돌린다.**

  python backtest/entry_targets.py                 # KR 4줄 + US 2줄, 약 2분

입력: exports/exit_ohlc_cache/tmsim/entry/feat_{mk}_{line}.parquet (entry_features.py), us_SP500TR.parquet(미국 총수익지수)
출력: exports/exit_ohlc_cache/tmsim/entry/tgt_{mk}_{line}.parquet (git 제외), exports/entry_targets_summary.csv

포지션의 경로(언제 얼마에 나가는가)는 계좌 시뮬레이터의 tmsim_core.Market.path 를 그대로 부른다(순위와 무관하다).
정의는 사전 등록 §2. 미국의 지수 대비 목표는 총수익지수로 잰다(수정 A3).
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


def targets(M: C.Market, feat: pd.DataFrame, bench: np.ndarray) -> pd.DataFrame:
    """M 은 이 줄의 패널로 지어져 있어야 한다(날짜 번호 k 가 같아야 한다). bench = 지수 대비에 쓰는 지수."""
    cal, nd = M.cal, M.nd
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
        # ---- 손절 발동. 창이 자료 끝에 걸린 날짜는 종목 전부를 결측으로 둔다: 발동한 종목만 값을 남기면
        #      그 날짜의 손절 비율이 100%로 치우친다(첫 실행의 정의가 그랬다 — 결과 문서 '사전 등록과 달라진 점').
        trig = p.trig_rel
        for nb in (20, 60):
            rec[f"stop{nb}"] = np.nan if rec["sess_avail"] < nb else (1.0 if 0 <= trig < nb else 0.0)
        rec["stop250"] = np.nan if cp + C.HOLD > nd - 1 else (1.0 if trig >= 0 else 0.0)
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


SUM_COLS = ("op_R", "op_R_2t", "op_ret", "op_xs", "stop20", "stop60", "stop250", "fwd_60", "fwd_120", "fwd_250",
            "xs_60", "xs_120", "xs_250", "mae_atr_60", "mfe_atr_60", "mae_atr_250", "mfe_atr_250")


def summary(f: pd.DataFrame, mk: str, line: str) -> list[dict]:
    out = []
    for smp in ("disc", "hold"):
        for grp, col in (("pool", "pool"), ("top15_ohlc", "top15_ohlc"), ("top15_close", "top15")):
            g = f[f[col] & (f["sample"] == smp)]
            by = g.groupby("date")
            rec = {"market": mk, "line": line, "sample": smp, "group": grp, "rows": int(len(g)), "dates": int(g["date"].nunique()),
                   "dates_op_R": int(by["op_R"].apply(lambda x: x.notna().any()).sum()) if len(g) else 0}
            for c in SUM_COLS:
                rec[c] = float(E.month_mean(by[c].mean(), by[c].mean().index).mean()) if len(g) else np.nan     # 날짜 → 달 → 평균
            rec["op_R_median"] = float(g["op_R"].median()) if len(g) else np.nan
            rec["kind_stop"] = float((g["kind"] == "stop").mean()) if len(g) else np.nan
            rec["kind_open"] = float((g["kind"] == "open").mean()) if len(g) else np.nan
            rec["kind_delist"] = float((g["kind"] == "delist").mean()) if len(g) else np.nan
            out.append(rec)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--markets", nargs="+", default=list(E.MKS))
    args = ap.parse_args()
    summ = []
    for mk in args.markets:
        t0 = time.time()
        M = C.Market(mk)
        bench = E.bench_tr(M)
        allf = []
        for line in E.LINES[mk]:
            feat = pd.read_parquet(E.OUT / f"feat_{mk}_{line}.parquet")
            E.relist(M, E.panel_df(mk, line))
            t = targets(M, feat, bench)
            f = feat[["ticker", "date", "pool", "top15", "top15_ohlc", "sample", "line"]].merge(t, on=["ticker", "date"])
            for h in H:       # 코호트(풀) 상대
                base = f[f["pool"]].groupby("date")[f"fwd_{h}"].mean().rename("_b")
                f = f.merge(base, left_on="date", right_index=True, how="left")
                f[f"rel_{h}"] = f[f"fwd_{h}"] - f.pop("_b")
            f.drop(columns=["pool", "top15", "top15_ohlc", "sample", "line"]).to_parquet(E.OUT / f"tgt_{mk}_{line}.parquet", index=False)
            summ += summary(f, mk, line)
            allf.append(f)
            print(f"[{mk} {line}] 목표 {len(t)}행 · {time.time() - t0:.0f}s", flush=True)
        summ += summary(pd.concat(allf, ignore_index=True), mk, "all")
    s = pd.DataFrame(summ)
    s.round(4).to_csv(E.EXP / "entry_targets_summary.csv", index=False)
    pd.set_option("display.width", 250)
    pd.set_option("display.max_columns", 40)
    pd.set_option("display.max_rows", 200)
    print(s[s["line"] == "all"][["market", "sample", "group", "dates", "op_R", "op_R_2t", "op_ret", "op_xs", "stop20", "stop60", "stop250",
                               "xs_60", "xs_250", "kind_stop"]].round(3).to_string(index=False))
    print(s[(s["group"] != "pool")][["market", "line", "sample", "group", "dates", "op_R", "stop60", "stop250", "op_xs"]].round(3).to_string(index=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
