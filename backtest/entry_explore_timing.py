#!/usr/bin/env python3
"""entry_explore_timing.py — 탐색(사전 등록 §7): "언제 사나"를 종목 단위로. **확정 검정과 분리된 사후 분석이다.**

  python backtest/entry_explore_timing.py        # 약 2분, 네트워크 없음

신호 뒤에 바로 사는 대신 조건이 맞을 때까지 기다리면 어떤가. 같은 풀 후보(진입일 줄을 모두 합친 것)에 네 가지 진입 방식을 적용한다.
통계는 달력 월 단위, "상위 15"는 운영 ATR 순위의 상위 15다.
  BASE   운영 그대로: 신호 다음 봉 시가
  DELAY  조건 없이 10봉 뒤 시가(기다리기만 한 효과를 따로 보기 위한 대조)
  BRK1   신호 뒤 20봉 안에 종가가 (신호일 종가 + 1 × ATR) 이상이 되면 그다음 봉 시가. 안 되면 사지 않는다
  HI20   신호 뒤 20봉 안에 종가가 직전 20봉 종가 고점을 넘으면 그다음 봉 시가. 안 되면 사지 않는다
  DIP1   신호 뒤 20봉 안에 저가가 (신호일 종가 − 1 × ATR) 이하가 되면 그 가격(시가가 더 낮으면 시가)에 산다. 안 되면 사지 않는다
손절 = 진입가 − 2.5 × ATR(진입 직전 봉의 ATR), 종가 판정·다음 봉 시가 매도, 진입 뒤 250 시장 거래일에 시간 청산 — 운영과 같다.
진입 뒤 시장 거래일이 60일 미만이면 뺀다.

출력: exports/entry_explore_timing.csv — 방식 × 시장 × 표본 × (풀 / 상위 15): 체결 비율, 체결된 포지션의 평균 R·손절 비율,
      신호 하나당 평균 R(안 산 것은 0), BASE 와의 차이(같은 날짜)
"""
from __future__ import annotations

import numpy as np
import pandas as pd

import entry_lib as E

C = E.C
WAIT, MIN_SESS = 20, 60


def path_R(M: C.Market, s, ei: int, entry: float, atr: float) -> tuple[float, float, int]:
    """(R, 손절 여부, 보유 시장 거래일). 진입 봉 ei 의 종가부터 손절을 본다."""
    cal = M.cal
    e0 = int(np.searchsorted(cal, s.dates[ei]))
    if M.nd - 1 - e0 < MIN_SESS or not (atr > 0):
        return np.nan, np.nan, -1
    last = int(np.searchsorted(s.dates, cal[min(e0 - 1 + C.HOLD, M.nd - 1)], side="right")) - 1
    closes = s.close[ei:last + 1]
    stop = entry - C.STOP_K * atr
    hit = np.flatnonzero(closes <= stop) if stop > 0 else np.array([], dtype=int)
    if len(hit) and hit[0] < len(closes) - 1:
        xb = ei + int(hit[0]) + 1
        return (float(s.open[xb]) - entry) / (C.STOP_K * atr), 1.0, int(np.searchsorted(cal, s.dates[xb])) - e0
    return (float(s.close[last]) - entry) / (C.STOP_K * atr), (1.0 if len(hit) else 0.0), int(np.searchsorted(cal, s.dates[last])) - e0


def variants(M: C.Market, s, si: int) -> dict[str, tuple[float, float, int]]:
    n = len(s.dates)
    out = {}
    nan = (np.nan, np.nan, -1)
    atr0, c0 = float(s.atr14[si]), float(s.close[si])
    out["BASE"] = path_R(M, s, si + 1, float(s.open[si + 1]), atr0)
    e0 = int(np.searchsorted(M.cal, s.dates[si + 1]))
    if M.nd - 1 - e0 < MIN_SESS + WAIT + 1:            # 기다리는 창과 그 뒤 60일이 자료 안에 다 들어오는 신호만 견준다
        out["DELAY"] = out["BRK1"] = out["HI20"] = out["DIP1"] = nan
        return out
    j = si + 10
    out["DELAY"] = path_R(M, s, j + 1, float(s.open[j + 1]), float(s.atr14[j])) if j + 1 < n else nan
    end = min(si + WAIT, n - 2)
    cl = s.close
    out["BRK1"] = out["HI20"] = out["DIP1"] = (0.0, np.nan, 0)            # 체결 안 됨 = 신호당 R 0
    for j in range(si + 1, end + 1):
        if cl[j] >= c0 + atr0:
            out["BRK1"] = path_R(M, s, j + 1, float(s.open[j + 1]), float(s.atr14[j]))
            break
    for j in range(si + 1, end + 1):
        if j >= 20 and cl[j] > cl[j - 20:j].max():
            out["HI20"] = path_R(M, s, j + 1, float(s.open[j + 1]), float(s.atr14[j]))
            break
    lim = c0 - atr0
    for j in range(si + 1, end + 1):
        if s.low[j] <= lim:
            px = min(float(s.open[j]), lim)
            out["DIP1"] = path_R(M, s, j, px, float(s.atr14[j - 1]))
            break
    return out


def mm(s: pd.Series) -> float:
    s = s.dropna()
    return float(E.month_mean(s, s.index).mean()) if len(s) else np.nan


def main() -> int:
    rows = []
    for mk in E.MKS:
        M = C.Market(mk)
        feat, _ = E.load_lines(mk, with_targets=False)
        f = feat[feat["pool"]][["ticker", "date", "si", "top15_ohlc", "sample", "line"]].reset_index(drop=True)
        recs = []
        for t, si in zip(f["ticker"], f["si"]):
            v = variants(M, M.series[t], int(si))
            recs.append({f"{name}_{x}": val for name, tup in v.items() for x, val in zip(("R", "stop", "hold"), tup)})
        r = pd.concat([f, pd.DataFrame(recs)], axis=1)
        for smp in ("disc", "hold"):
            for grp, mask in (("pool", np.ones(len(r), bool)), ("top15", r["top15_ohlc"].to_numpy(bool))):
                g = r[mask & (r["sample"] == smp).to_numpy()]
                base = g.groupby("date")["BASE_R"].mean()
                for name in ("BASE", "DELAY", "BRK1", "HI20", "DIP1"):
                    filled = g[g[f"{name}_hold"] > 0] if name not in ("BASE", "DELAY") else g[g[f"{name}_R"].notna()]
                    valid = g[g[f"{name}_R"].notna()]
                    per_sig = valid.groupby("date")[f"{name}_R"].mean()
                    d = (per_sig - base).dropna()
                    s = E.summarize(E.month_mean(d, d.index).to_numpy(), 11)
                    by = filled.groupby("date")
                    rows.append({"market": mk, "sample": smp, "group": grp, "entry": name, "n_dates": int(per_sig.notna().sum()), "n_months": s["n_dates"],
                                 "fill_share": float(len(filled) / len(valid)) if len(valid) else np.nan,
                                 "R_per_trade": mm(by[f"{name}_R"].mean()) if len(filled) else np.nan,
                                 "stop_share": mm(by[f"{name}_stop"].mean()) if len(filled) else np.nan,
                                 "hold_sessions": float(filled[f"{name}_hold"].mean()) if len(filled) else np.nan,
                                 "R_per_signal": mm(per_sig), "d_vs_base": s["mean"], "d_t": s["t_nw"], "d_lo": s["lo"], "d_hi": s["hi"],
                                 "d_share_pos": s["share_pos"]})
        print(f"[{mk}] 진입 방식 5가지 끝", flush=True)
    out = pd.DataFrame(rows)
    out.round(5).to_csv(E.EXP / "entry_explore_timing.csv", index=False)
    pd.set_option("display.width", 250)
    pd.set_option("display.max_rows", 200)
    print(out.round(3).to_string(index=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
