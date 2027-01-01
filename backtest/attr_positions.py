#!/usr/bin/env python3
"""attr_positions.py — 수익 분해의 포지션 단위 자료(계좌와 무관한 경로 통계)를 만든다. 계획서 §2·§4·§5·§7, 보정 1.

  월말 패널의 모든 행 → 살 수 있는 것(ALL)마다 진입 시가·전향수익(60/120/250)·손절 격자,
  게이트 통과 풀(POOL)에는 손절 뒤 수익·되돌아온 비율·승자의 역행폭·잡음 기준선·진입 때의 가격 특징까지.
  순위는 두 가지를 함께 적는다: 주 줄 = 운영 ATR 순위(L, rank, in_top, top_ord, in_acct), 둘째 줄 = 계좌 연구의 순위(_s 가 붙은 열).
  12-29 실험의 분기말 상위 30 집합(D — 연구의 순위로 뽑힌 것)도 같은 함수로 다시 잰다(그 캐시의 OHLC).
  지수 대비는 bench_tr(미국 = 총수익지수)로.

출력(git 제외): exports/exit_ohlc_cache/attr/positions_{KR,US}.parquet, dec_{KR,US}.parquet
  python backtest/attr_positions.py
"""
from __future__ import annotations

import gc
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

import attr_lib as A  # noqa: E402
import exit_data as D  # noqa: E402

PANEL_COLS = ["close_T", "turnover20", "drawdown_pct", "_val_atr_risk", "ended", "delisted_file",
              "raw_revenue_yoy", "raw_op_margin", "raw_debt_to_equity", "raw_f_score", "raw_altman_z",
              "raw_gross_profitability", "atr_pct_ohlc", "_score_atr_risk_ohlc", "L_study", "L_ohlc"] + [f"_score_{k}" for k in D.L_KEYS]


def line_info(M: A.AMarket) -> dict:
    """지금 줄의 상위 15 순서, 운영 계좌가 산 것, 달마다 계좌가 한 일."""
    b0 = M.run_x(A.B0, M.ranked(), detail=True)
    return {"acct": {(t["k"], t["ticker"]) for t in b0["trades"]}, "trace": dict(enumerate(b0["trace"])),
            "top_ord": [{c.ticker: i + 1 for i, c in enumerate(t)} for t in M.top],
            "rank": M.panel.set_index(["date", "ticker"])["rank"]}


def build_market(mk: str) -> tuple[pd.DataFrame, np.ndarray]:
    t0 = time.time()
    M = A.AMarket(mk, "me", "study")
    sec = line_info(M)                       # 둘째 줄: 계좌 연구의 순위
    M.set_line("me", "ohlc")
    pri = line_info(M)                       # 주 줄: 운영 ATR 순위
    pn = M.panel.set_index(["date", "ticker"])
    rows = []
    for k in range(len(M.dates)):
        T, cp = M.dates[k], M.cp[k]
        pool = {c.ticker for c in M.pool[k]}
        f4 = {c.ticker for c in M.fund4[k]}
        tr, trs = pri["trace"].get(k, {}), sec["trace"].get(k, {})
        for c in M.all[k]:
            s = M.series[c.ticker]
            in_pool = c.ticker in pool
            st = A.position_stats(s, c.ei, c.atr, cp, M.cal, M.bench_tr, M.end_guard, full=in_pool)
            r = {"market": mk, "k": k, "date": T, "ticker": c.ticker, "cp": cp, "rank": c.rank, "L": c.L,
                 "atr_pct": c.atr_pct, "in_fund4": c.ticker in f4, "in_pool": in_pool,
                 "in_top": c.ticker in pri["top_ord"][k], "top_ord": pri["top_ord"][k].get(c.ticker, np.nan),
                 "in_acct": (k, c.ticker) in pri["acct"],
                 "in_top_s": c.ticker in sec["top_ord"][k], "top_ord_s": sec["top_ord"][k].get(c.ticker, np.nan),
                 "in_acct_s": (k, c.ticker) in sec["acct"], "regime_above": bool(M.regime[cp]),
                 "acct_why": tr.get("why"), "acct_bought": tr.get("bought", 0),
                 "acct_why_s": trs.get("why"), "acct_bought_s": trs.get("bought", 0)}
            r.update(st)
            if in_pool:
                r.update(A.entry_features(s, c.si))
            rows.append(r)
        if (k + 1) % 24 == 0:
            print(f"  [{mk}] {k + 1}/{len(M.dates)} 달 · {len(rows):,}행 · {time.time() - t0:.0f}s", flush=True)
    df = pd.DataFrame(rows)
    df = df.merge(pn[PANEL_COLS].reset_index(), on=["date", "ticker"], how="left")
    df = df.merge(sec["rank"].rename("rank_s").reset_index(), on=["date", "ticker"], how="left")
    # 가치 지표(분기말 날짜에만 있다)
    op = pd.read_parquet(A.EXP / f"options_panel_{mk}.parquet",
                         columns=["ticker", "date", "_raw_earnings_yield", "_raw_psr", "_raw_cfo_yield"])
    op["date"] = pd.to_datetime(op["date"])
    df = df.merge(op.drop_duplicates(["ticker", "date"]), on=["ticker", "date"], how="left")
    print(f"[{mk}] 포지션 {len(df):,} (풀 {int(df['in_pool'].sum()):,} · 상위15 {int(df['in_top'].sum()):,} [연구의 순위 {int(df['in_top_s'].sum()):,}, "
          f"둘 다 {int((df['in_top'] & df['in_top_s']).sum()):,}] · 계좌 {int(df['in_acct'].sum())} [연구 {int(df['in_acct_s'].sum())}]) {time.time() - t0:.0f}s", flush=True)
    bench_tr = M.bench_tr.copy()
    del M
    gc.collect()
    return df, bench_tr


def build_december(mk: str, bench: np.ndarray) -> pd.DataFrame:
    """12-29 실험의 진입 집합(분기말, 게이트를 통과한 앞의 30종목 — 계좌 연구의 순위)을 같은 함수로."""
    series, _ = D.load_cache(mk)
    cal = D.calendar(mk).values
    end_guard = cal[-1] - np.timedelta64(5, "D")
    ent = pd.read_parquet(D.CACHE / "entries.parquet")
    ent = ent[ent["market"] == mk]
    rows = []
    for e in ent.itertuples():
        s = series[e.ticker]
        st = A.position_stats(s, int(e.ei), float(e.atr), int(e.cp), cal, bench, end_guard, full=True)
        r = {"market": mk, "date": e.date, "sample": e.sample, "ticker": e.ticker, "rank": int(e.rank), "sel": int(e.sel),
             "L": float(e.L), "cp": int(e.cp), "atr_pct": float(e.atr_pct)}
        r.update(st)
        rows.append(r)
    df = pd.DataFrame(rows)
    dts = sorted(df["date"].unique())
    df["k"] = df["date"].map({d: i for i, d in enumerate(dts)})
    return df


def main() -> int:
    A.ATTR.mkdir(parents=True, exist_ok=True)
    for mk in ("KR", "US"):
        df, bench_tr = build_market(mk)
        df.to_parquet(A.ATTR / f"positions_{mk}.parquet", index=False)
        del df
        gc.collect()
        dd = build_december(mk, bench_tr)
        dd.to_parquet(A.ATTR / f"dec_{mk}.parquet", index=False)
        print(f"[{mk}] 12-29 집합 {len(dd)}행 · 날짜 {dd['date'].nunique()}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
