#!/usr/bin/env python3
"""attr_acct_lines.py — 운영 계좌가 실제로 산 거래의 손절 검시를 줄마다(진입일 × 순위 정의) 다시 잰다. 계획서 보정 1 §B.

  한 줄(월말 · 한 가지 순위)의 계좌 거래는 27~90건짜리 한 경로다. 계좌 거래에서 잰 숫자(손절 뒤 수익, 되돌아온 비율,
  손절이 없었다면, 재진입)는 진입일과 순위 정의를 바꾼 줄마다 다시 재서, 부호가 모든 줄에서 같은지 본다.
  규칙과 통계의 정의는 attr_stops.py 의 A 집합과 같다(같은 함수 position_stats · flag_reentry 를 쓴다).

출력: exports/attr_acct_lines.csv (시장 · 줄 · 통계 · 값 · 건수)
  python backtest/attr_acct_lines.py
"""
from __future__ import annotations

import gc
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

import attr_lib as A  # noqa: E402
import attr_stops as S  # noqa: E402


def trades_with_stats(M: A.AMarket) -> pd.DataFrame:
    b0 = M.run_x(A.B0, M.ranked(), detail=True)
    rows = []
    for t in b0["trades"]:
        k = int(t["k"])
        c = next(c for c in M.top[k] if c.ticker == t["ticker"])
        st = A.position_stats(M.series[c.ticker], c.ei, c.atr, M.cp[k], M.cal, M.bench_tr, M.end_guard, full=True)
        r = {"k": k, "ticker": t["ticker"], "kind": t["kind"], "ret_acct": t["ret"], "r_mult": t["r_mult"], "t2": t["t2"]}
        r.update(st)
        rows.append(r)
    df = pd.DataFrame(rows)
    for col in ("x", "win_first", "loss_r", "back_e_cl", "back_e_hi", "back_1r_hi", "rw_e"):
        if col not in df.columns:
            df[col] = np.nan
    return S.flag_reentry(df)


def mean(x) -> float:
    x = pd.to_numeric(pd.Series(x), errors="coerce").dropna()
    return float(x.mean()) if len(x) else float("nan")


def line_stats(df: pd.DataFrame) -> list[tuple[str, float, int]]:
    out: list[tuple[str, float, int]] = []
    cl = df[df["kind"] != "open"]
    sp = cl[cl["kind"] == "stop"]
    n = len(cl)
    out.append(("n_trades", float(len(df)), len(df)))
    out.append(("n_closed", float(n), n))
    out.append(("stop_share", len(sp) / n if n else np.nan, n))
    out.append(("ret_mean", mean(cl["ret_acct"]), n))
    out.append(("ret_median", float(cl["ret_acct"].median()) if n else np.nan, n))
    out.append(("win_share", float((cl["ret_acct"] > 0).mean()) if n else np.nan, n))
    out.append(("r_mean", mean(cl["r_mult"]), n))
    # 손절이 없었다면(같은 진입, 한 번에 진입한 포지션 기준). 창이 끝나지 않은 것은 지금까지의 수익이다
    out.append(("nostop_ret", mean(cl["hold_ret"]), n))
    out.append(("stop_ret", mean(cl["ret_2.5"]), n))
    out.append(("nostop_minus_stop", mean(cl["hold_ret"] - cl["ret_2.5"]), n))
    cc = cl[cl["complete"].astype(bool)]
    out.append(("nostop_minus_stop_complete", mean(cc["hold_ret"] - cc["ret_2.5"]), len(cc)))
    # 승자
    wn = cl[cl["winner"].astype(bool)]
    out.append(("winner_share", len(wn) / n if n else np.nan, n))
    cut = wn[wn["stop_2.5"].astype(bool) & (wn["trig_2.5"] < wn["win_first"])]
    out.append(("winners_cut_share", len(cut) / len(wn) if len(wn) else np.nan, len(wn)))
    out.append(("mae_win_p50", float(wn["mae_win_close_atr"].median()) if len(wn) else np.nan, len(wn)))
    out.append(("mae_win_p80", float(wn["mae_win_close_atr"].quantile(0.8)) if len(wn) else np.nan, len(wn)))
    # 손절된 것
    ns = len(sp)
    out.append(("stop_loss_mean", mean(sp["ret_2.5"]), ns))
    out.append(("stop_loss_r", mean(sp["loss_r"]), ns))
    out.append(("trig_median", float(sp["trig_2.5"].median()) if ns else np.nan, ns))
    out.append(("back_e_cl", mean(sp["back_e_cl"].astype(float)), ns))
    out.append(("back_e_hi", mean(sp["back_e_hi"].astype(float)), ns))
    out.append(("back_1r_hi", mean(sp["back_1r_hi"].astype(float)), ns))
    out.append(("rw_e", mean(sp["rw_e"]), ns))
    out.append(("back_e_cl_minus_rw", mean(sp["back_e_cl"].astype(float) - sp["rw_e"]), int(sp["rw_e"].notna().sum())))
    for h in A.POST:
        col, ic = f"post_{h}", f"post_idx_{h}"
        if col in sp.columns:
            d = sp[[col, ic]].dropna()
            out.append((f"post_{h}", mean(d[col]), len(d)))
            out.append((f"post_{h}_rel", mean(d[col] - d[ic]), len(d)))
            out.append((f"post_{h}_beat", float((d[col] > d[ic]).mean()) if len(d) else np.nan, len(d)))
        else:
            out += [(f"post_{h}", np.nan, 0), (f"post_{h}_rel", np.nan, 0), (f"post_{h}_beat", np.nan, 0)]
    # 재진입(손절 체결 뒤 60거래일 안에 같은 종목)
    re, ot = cl[cl["reentry60"]], cl[~cl["reentry60"]]
    out.append(("re60_n", float(len(re)), n))
    out.append(("re60_share", len(re) / n if n else np.nan, n))
    out.append(("re60_ret", mean(re["ret_acct"]), len(re)))
    out.append(("other_ret", mean(ot["ret_acct"]), len(ot)))
    out.append(("re60_minus_other", mean(re["ret_acct"]) - mean(ot["ret_acct"]), len(re)))
    out.append(("re60_stop_share", float((re["kind"] == "stop").mean()) if len(re) else np.nan, len(re)))
    out.append(("other_stop_share", float((ot["kind"] == "stop").mean()) if len(ot) else np.nan, len(ot)))
    out.append(("re60_r", mean(re["r_mult"]), len(re)))
    out.append(("other_r", mean(ot["r_mult"]), len(ot)))
    return out


def main() -> int:
    rows = []
    for mk in ("KR", "US"):
        M = A.AMarket(mk, "me", "ohlc")
        for day, rank in A.LINES[mk]:
            M.set_line(day, rank)
            df = trades_with_stats(M)
            key = A.line_key(day, rank)
            for stat, v, n in line_stats(df):
                rows.append({"market": mk, "line": key, "line_name": A.line_name(day, rank), "stat": stat, "value": v, "n": n})
            g = {s: v for s, v, _ in line_stats(df)}
            print(f"[{mk}] {key}: 거래 {int(g['n_trades'])} · 끝난 것 {int(g['n_closed'])} · 손절 {g['stop_share'] * 100:.0f}% · "
                  f"평균 {g['ret_mean'] * 100:+.1f}% · 손절 없었다면 − 있었던 것 {g['nostop_minus_stop'] * 100:+.1f}%p · "
                  f"재진입 {int(g['re60_n'])}건({g['re60_minus_other'] * 100:+.1f}%p)", flush=True)
        del M
        gc.collect()
    pd.DataFrame(rows).round(5).to_csv(A.EXP / "attr_acct_lines.csv", index=False)
    print(f"→ {A.EXP / 'attr_acct_lines.csv'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
