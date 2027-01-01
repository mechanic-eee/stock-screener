#!/usr/bin/env python3
"""attr_market_ew.py — (계획서에 없던 추가 측정) 폭락주 모집단이 지수에 뒤진 것을 둘로 나눈다.

  지수(시가총액 가중) → 유동성 하한을 넘는 **모든 종목의 동일가중 평균** → 그중 폭락주(월말 패널에 든 종목)
  앞 차이 = "작은 종목을 똑같이 산 것 대 대형주 지수"(폭락주와 무관한 시장 구조), 뒤 차이 = 폭락주라서 생긴 차이.

패널과 같은 시세(수정종가, wopt_oos_panel.load_linked + 미국 끊긴 티커)를 쓴다. 종가 → 종가(신호일 종가에서 h 거래일 뒤 종가).
폭락주도 같은 방식으로 다시 재서 견준다(본문 §2의 "다음 날 시가 진입"과 하루치 차이가 난다).
한국은 상폐 종목 포함, 미국은 생존 종목만. 유동성 하한·이력 252봉·신호 봉 7일 안은 패널과 같다.

출력: exports/attr_market_ew.csv(월별) · attr_market_ew_summary.csv
  python backtest/attr_market_ew.py
"""
from __future__ import annotations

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
import tmsim_panel as TP  # noqa: E402  (소켓 연결을 막는다 — 네트워크 없음)
from screener.engine import LIQUIDITY_FLOORS  # noqa: E402


def build(mk: str) -> pd.DataFrame:
    series, meta, cal = TP.load_series(mk)
    calv = cal.values
    b = pd.read_parquet(A.EXP / "wopt_bench.parquet")
    b = b[b["market"] == mk].sort_values("date")
    bench = b["close"].to_numpy(dtype=float)
    if mk == "US":                           # 미국 주가에는 배당이 들어 있으므로 지수도 총수익지수로 견준다(계획서 보정 1-C)
        t = pd.read_parquet(A.ATTR / "us_IDX_SP500TR.parquet")
        bench = pd.Series(t["close"].to_numpy(dtype=float), index=pd.to_datetime(t["date"])).reindex(pd.DatetimeIndex(calv)).to_numpy(dtype=float)
    panel = pd.read_parquet(A.TM / f"panel_{mk}.parquet", columns=["ticker", "date"])
    panel["date"] = pd.to_datetime(panel["date"])
    crashed = set(zip(panel["ticker"], panel["date"]))
    rdates = sorted(panel["date"].unique())
    rd = np.array(rdates, dtype="datetime64[ns]")
    cps = np.searchsorted(calv, rd, side="right") - 1
    floor_turn, floor_price = LIQUIDITY_FLOORS[mk]
    nd = len(calv)
    acc = {(i, h, g): [0.0, 0] for i in range(len(rdates)) for h in A.HZ for g in ("mkt", "crashed", "rest")}
    for t, s in series.items():
        n = len(s)
        if n < TP.MIN_HISTORY:
            continue
        dates = s["date"].to_numpy(dtype="datetime64[ns]")
        close = s["close"].to_numpy(dtype=float)
        tv = pd.Series(close * s["volume"].to_numpy(dtype=float)).replace([np.inf, -np.inf], np.nan)
        med = tv.rolling(20, min_periods=1).median().to_numpy()
        poss = np.searchsorted(dates, rd, side="right") - 1
        for i, pos in enumerate(poss):
            pos = int(pos)
            if pos < TP.MIN_HISTORY:
                continue
            if (rd[i] - dates[pos]) / np.timedelta64(1, "D") > TP.STALE_DAYS:
                continue
            px = close[pos]
            if not (px >= floor_price) or not (med[pos] >= floor_turn):
                continue
            g = "crashed" if (t, pd.Timestamp(rd[i])) in crashed else "rest"
            cp = int(cps[i])
            for h in A.HZ:
                if cp + h > nd - 1:
                    continue
                j = int(np.searchsorted(dates, calv[cp + h], side="right")) - 1
                r = close[max(j, pos)] / px - 1.0
                for gg in ("mkt", g):
                    a = acc[(i, h, gg)]
                    a[0] += r
                    a[1] += 1
    rows = []
    for i, T in enumerate(rdates):
        cp = int(cps[i])
        r = {"market": mk, "k": i, "date": pd.Timestamp(T).strftime("%Y-%m-%d")}
        for h in A.HZ:
            for g in ("mkt", "crashed", "rest"):
                s_, n_ = acc[(i, h, g)]
                r[f"{g}_{h}"] = s_ / n_ if n_ else np.nan
                r[f"n_{g}_{h}"] = n_
            r[f"idx_{h}"] = bench[cp + h] / bench[cp] - 1.0 if cp + h <= nd - 1 else np.nan
        rows.append(r)
    return pd.DataFrame(rows)


def summarize(mk: str, df: pd.DataFrame) -> list:
    out = []
    d = pd.to_datetime(df["date"])
    slices = [("전체", "전체", np.ones(len(df), dtype=bool))]
    for y in sorted(d.dt.year.unique()):
        slices.append(("연도", str(y), (d.dt.year == y).to_numpy()))
    for nm, lo, hi in A.PERIODS[mk]:
        slices.append(("구간", nm, ((d > pd.Timestamp(lo)) & (d <= pd.Timestamp(hi))).to_numpy()))
    for st, sn, m in slices:
        x = df[m]
        for h in A.HZ:
            for nm, v in (("지수", x[f"idx_{h}"]), ("모든 종목 동일가중", x[f"mkt_{h}"]), ("폭락주(종가 기준)", x[f"crashed_{h}"]),
                          ("폭락주가 아닌 종목", x[f"rest_{h}"]),
                          ("모든 종목 동일가중 − 지수", x[f"mkt_{h}"] - x[f"idx_{h}"]),
                          ("폭락주 − 모든 종목 동일가중", x[f"crashed_{h}"] - x[f"mkt_{h}"]),
                          ("폭락주 − 폭락주가 아닌 종목", x[f"crashed_{h}"] - x[f"rest_{h}"]),
                          ("폭락주 − 지수", x[f"crashed_{h}"] - x[f"idx_{h}"])):
                bm = A.boot_mean(v.to_numpy(dtype=float))
                vv = v.to_numpy(dtype=float)
                out.append({"market": mk, "slice_type": st, "slice": sn, "h": h, "item": nm, **bm,
                            "share_pos": float((vv[np.isfinite(vv)] > 0).mean()) if np.isfinite(vv).any() else np.nan})
    return out


def main() -> int:
    dfs, sms = [], []
    for mk in ("KR", "US"):
        df = build(mk)
        dfs.append(df)
        sms += summarize(mk, df)
        print(f"[{mk}] 월말 {len(df)}개 · 종목 수(250일 창) 중앙 {df['n_mkt_250'].replace(0, np.nan).median():.0f} · "
              f"그중 폭락주 {df['n_crashed_250'].replace(0, np.nan).median():.0f}", flush=True)
    pd.concat(dfs, ignore_index=True).round(5).to_csv(A.EXP / "attr_market_ew.csv", index=False)
    sm = pd.DataFrame(sms)
    sm.round(5).to_csv(A.EXP / "attr_market_ew_summary.csv", index=False)
    pd.set_option("display.width", 220)
    s = sm[(sm["slice_type"].isin(["전체", "구간"])) & (sm["h"] == 250)]
    print(s.assign(mean=(s["mean"] * 100).round(1), lo=(s["lo"] * 100).round(1), hi=(s["hi"] * 100).round(1))
          [["market", "slice", "item", "mean", "lo", "hi", "n", "share_pos"]].to_string(index=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
