#!/usr/bin/env python3
"""entry_explore_premise.py — 탐색(사전 등록 §7): 같은 손절·시간 청산 규칙을 폭락하지 않은 종목에 적용하면. **사후 분석이다.**

  python backtest/entry_explore_premise.py        # 약 4분, 네트워크 없음 (entry_premise.py 를 먼저 돌려야 한다)

전제 점검(entry_premise.py)의 종목·날짜 그대로(보통주, 유동성 하한 통과), 묶음 = 5년 고가 대비 폭락(≥ 50%) / 중간(30 ~ 50%) / 나머지(< 30%).
모든 종목에 OHLC가 있는 것은 아니므로 **종가만으로 근사한 운영 출구**를 세 묶음에 똑같이 적용한다:
  ATR ≈ 2 × (종가만으로 계산한 ATR 14)   — 운영 ATR(OHLC)이 종가 ATR의 약 2.0배라는 12-22 문서 §10의 실측
  게이트 ATR% ≤ 8 · 진입 = 신호 다음 봉의 종가 · 손절 = 진입가 − 2.5 × ATR, 종가가 그 이하이면 다음 봉 종가에 매도 · 신호 뒤 250 시장 거래일 종가에 시간 청산
  진입 뒤 시장 거래일이 60일 미만이면 뺀다.
근사가 얼마나 맞는지는 풀(진짜 OHLC로 계산한 op_R)과 겹치는 행에서 대조한다.

출력: exports/entry_explore_premise.csv — 시장 × 표본 × 묶음: 평균 R·손절 비율·평균 수익, 폭락 − 나머지 차이와 구간
"""
from __future__ import annotations

import numpy as np
import pandas as pd

import entry_lib as E

HOLD, STOP_K, ATR_X, MIN_SESS = 250, 2.5, 2.0, 60


def main() -> int:
    import tmsim_panel as TP
    from screener.indicators import atr

    rows, checks = [], []
    for mk in E.MKS:
        pr = pd.read_parquet(E.OUT / f"premise_{mk}.parquet")
        series, _meta, cal = TP.load_series(mk)
        calv = cal.values
        nd = len(calv)
        recs = []
        for ticker, g in pr.groupby("ticker", sort=False):
            s = series[ticker]
            dates = s["date"].to_numpy()
            c = s["close"].to_numpy(float)
            cs = pd.Series(c)
            a = atr(cs, cs, cs, 14).to_numpy(float) * ATR_X
            n = len(c)
            for T, grp in zip(g["date"], g["group"]):
                pos = int(np.searchsorted(dates, np.datetime64(T), side="right")) - 1
                e = pos + 1
                if e >= n or not (a[pos] > 0) or a[pos] / c[pos] * 100.0 > 8.0:
                    continue
                cp = int(np.searchsorted(calv, np.datetime64(T), side="right")) - 1
                e0 = int(np.searchsorted(calv, dates[e]))
                if nd - 1 - e0 < MIN_SESS or e0 - cp > 5:
                    continue
                last = int(np.searchsorted(dates, calv[min(cp + HOLD, nd - 1)], side="right")) - 1
                entry, risk = c[e], STOP_K * a[pos]
                closes = c[e + 1:last + 1]
                hit = np.flatnonzero(closes <= entry - risk)
                if len(hit):
                    xb = min(e + 1 + int(hit[0]) + 1, last)
                    exit_px, stopped = c[xb], 1.0
                else:
                    exit_px, stopped = c[last], 0.0
                recs.append((ticker, T, grp, (exit_px - entry) / risk, stopped, exit_px / entry - 1.0))
        r = pd.DataFrame(recs, columns=["ticker", "date", "group", "R", "stopped", "ret"])
        r["sample"] = E.sample_of(r["date"])
        # 근사 점검: 풀과 겹치는 행
        tg = pd.read_parquet(E.OUT / f"tgt_{mk}_me.parquet")[["ticker", "date", "op_R", "stop250"]]
        m = r.merge(tg, on=["ticker", "date"]).dropna(subset=["op_R"])
        checks.append({"market": mk, "rows": int(len(m)), "corr_R": float(np.corrcoef(m["R"], m["op_R"])[0, 1]),
                       "mean_R_approx": float(m["R"].mean()), "mean_R_ohlc": float(m["op_R"].mean()),
                       "stop_approx": float(m["stopped"].mean()), "stop_ohlc": float(m["stop250"].mean())})
        by = r.groupby(["date", "group"]).agg(R=("R", "mean"), stop=("stopped", "mean"), ret=("ret", "mean"), n=("R", "size")).reset_index()
        w = by.pivot(index="date", columns="group")
        smp = pd.Series(E.sample_of(w.index), index=w.index)
        for s_ in ("disc", "hold"):
            x = w[smp == s_]
            for grp in ("crash", "mid", "rest"):
                rows.append({"market": mk, "sample": s_, "group": grp, "n_dates": int(x[("R", grp)].notna().sum()),
                             "n_names": float(x[("n", grp)].mean()), "R": float(x[("R", grp)].mean()), "stop_share": float(x[("stop", grp)].mean()),
                             "ret": float(x[("ret", grp)].mean())})
            for a_, b_ in (("crash", "rest"), ("crash", "mid"), ("mid", "rest")):
                d = E.summarize((x[("R", a_)] - x[("R", b_)]).to_numpy(float), 11)
                rows.append({"market": mk, "sample": s_, "group": f"{a_} − {b_}", "n_dates": d["n_dates"], "R": d["mean"], "R_t": d["t_nw"],
                             "R_lo": d["lo"], "R_hi": d["hi"], "R_share_pos": d["share_pos"],
                             "stop_share": float((x[("stop", a_)] - x[("stop", b_)]).mean()), "ret": float((x[("ret", a_)] - x[("ret", b_)]).mean())})
        print(f"[{mk}] 끝 · 근사 점검 {checks[-1]}", flush=True)
    out = pd.DataFrame(rows)
    out.round(5).to_csv(E.EXP / "entry_explore_premise.csv", index=False)
    pd.DataFrame(checks).round(4).to_csv(E.EXP / "entry_explore_premise_check.csv", index=False)
    pd.set_option("display.width", 220)
    print(out.round(3).to_string(index=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
