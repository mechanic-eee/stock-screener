#!/usr/bin/env python3
"""sigcand 1군 — 순차(전진선택) 검정: 저변동성 축을 먼저 보강한 합성점수 대비, 나머지 후보에 잔차가 남는가.

사전 등록 기준 ②는 "현행 합성점수 대비 잔차"라 장기 변동성·왜도·52주 고가가 모두 통과했다. 그러나 셋은
서로 상관돼 있어(변동성의 다른 표현), 가장 강한 축을 먼저 넣은 뒤에도 남는 것만 별도 신호로 볼 수 있다.

  comp_A = 현행 가중치에서 atr_risk만 0.20→0.40 (가중만 상향, 추정량 그대로)
  comp_B = atr_risk(14) 0.20 + 장기변동성(vol250) 점수 0.20 (추정량 보강)

출력: exports/sigcand_sequential.md
Usage: python backtest/sigcand_sequential.py
"""
from __future__ import annotations

import numpy as np
import pandas as pd

import sigcand_common as C


def cell(d, col, control, hs=(120, 250)) -> str:
    out = []
    for h in hs:
        r = C.summarize(C.within_bin_ic_series(d, col, f"fwd_{h}", control))
        out.append(C.fmt_ic(r["ic"], r["t"]))
    return " / ".join(out)


def main() -> int:
    from screener import scoring
    L: list[str] = []

    def emit(s=""):
        print(s, flush=True)
        L.append(s)

    W = C.registry_weights()
    keys_all = C.PRICE_KEYS + C.FUND_KEYS
    feats = ["rvol_250", "mar_250", "atr_pct", "skew_250", "skew_120", "up10_250", "max_250", "high52_prox",
             "max_1m", "dd_speed"]
    for market in ("KR", "US"):
        panel = C.load_panel(market)
        df = panel.merge(pd.read_parquet(C.EXPORTS / f"sigcand_feat_price_{market}.parquet"), on=["ticker", "date"], how="left") \
                  .merge(pd.read_parquet(C.EXPORTS / f"sigcand_feat_vol_{market}.parquet"), on=["ticker", "date"], how="left")
        df["_s_vol250"] = df["mar_250"].map(lambda x: scoring.atr_risk_score(x) if x == x else np.nan)
        df["comp_A"] = C.weighted_composite(df, {**W, "atr_risk": 0.40}, keys_all)
        df["comp_B"] = C.weighted_composite(df, W, keys_all, {"v": ("_s_vol250", 0.20)})
        samples = [("US 전체(31날짜)", df)] if market == "US" else \
            [("KR 클린(11날짜)", df[df["clean"]]), ("KR 전체(28날짜, 참고)", df)]
        for label, d in samples:
            emit(f"### {label}")
            emit("")
            emit("| 후보 | 잔차[현행 합성] 120/250d | 잔차[comp_A: ATR 가중 0.40] | 잔차[comp_B: ATR14+vol250] |")
            emit("|---|---:|---:|---:|")
            for f in feats:
                emit(f"| {f} | {cell(d, f, 'composite_now')} | {cell(d, f, 'comp_A')} | {cell(d, f, 'comp_B')} |")
            emit("")
    (C.EXPORTS / "sigcand_sequential.md").write_text("\n".join(L) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
