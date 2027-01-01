#!/usr/bin/env python3
"""tmsim_panel.py — 매매법 계좌 시뮬레이션(2027-01-01)의 진입 후보 패널. **월말마다** 시점 고정으로 다시 만든다.

분기말 패널(validation_panel_*_v1, wopt_oos_panel_*)과 같은 방식이다: 운영 필터를 그 날짜까지의 가격과
그 날짜에 공개돼 있던 연간 재무(DART 사업보고서 / EDGAR companyfacts `filed <= T`)에 그대로 부른다.
다른 점은 날짜가 분기말이 아니라 매달 말이라는 것뿐이다. 결과(수익)는 여기서 만들지 않는다.

  - 가격: exports/prices_{kr,us}.parquet(+ 상폐 KR) + 12-22 연장분(wopt_px_ext_*)을 wopt_oos_panel.load_linked 로 잇는다.
    US 는 v1 패널과 같게 prices_us.parquet 의 모든 티커를 쓴다(load_linked 는 끝까지 이어지는 티커만 남긴다).
  - 점수: drawdown(기본 필터) · atr_risk(종가만으로 계산 — 기존 패널과 같은 정의) · 펀더 4신호.
  - 재무: **캐시만 읽는다**(--fund cache 와 같음). 운영 캐시 폴더는 읽기 전용 절대경로로 가리키고, 없는 것은 결측으로 둔다.
    이 스크립트는 소켓 연결을 막아 둔다 — 네트워크 요청이 나가면 예외가 난다.

  python backtest/tmsim_panel.py --market KR --src <운영 exports 폴더(읽기 전용)>
  python backtest/tmsim_panel.py --market US --src ...
출력: exports/exit_ohlc_cache/tmsim/panel_{KR,US}.parquet (git 제외)
"""
from __future__ import annotations

import argparse
import socket
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
EXP = ROOT / "exports"
OUT = EXP / "exit_ohlc_cache" / "tmsim"
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass


def _no_network(*a, **k):
    raise RuntimeError("tmsim_panel: 네트워크 차단(캐시만 읽는다)")


socket.socket.connect = _no_network          # type: ignore[assignment]
socket.create_connection = _no_network       # type: ignore[assignment]

from screener import indicators  # noqa: E402
from screener.engine import LIQUIDITY_FLOORS  # noqa: E402
from screener.filters import base as fbase  # noqa: E402
from screener.models import TickerData  # noqa: E402

import wopt_oos_panel as W  # noqa: E402

MIN_HISTORY = W.MIN_HISTORY
STALE_DAYS = W.STALE_DAYS
LOOKBACK = 5 * 252


def month_ends(start: str, end: str) -> list[pd.Timestamp]:
    return [pd.Timestamp(d) for d in pd.date_range(start, end, freq="ME")]


def load_series(market: str):
    series, meta, cal = W.load_linked(market, use_ext=True)
    if market == "US":      # v1 패널과 같은 모집단: 끝까지 이어지지 않는 티커도 넣는다(끊긴 종목으로 표시)
        old = pd.read_parquet(EXP / "prices_us.parquet")[["ticker", "date", "adj_close", "volume"]]
        old["date"] = pd.to_datetime(old["date"])
        add = []
        for t, g in old[~old["ticker"].isin(series.keys())].sort_values(["ticker", "date"]).groupby("ticker", sort=False):
            o = pd.DataFrame({"date": g["date"].values, "close": g["adj_close"].astype(float).values,
                              "volume": g["volume"].astype(float).values})
            series[t] = o
            add.append({"ticker": t, "old_last": o["date"].iloc[-1], "linked": False, "factor": np.nan, "overlap_n": 0,
                        "overlap_maxdev": np.nan, "ext_rows": 0, "delisted_file": False, "last": o["date"].iloc[-1],
                        "ended": True})
        if add:
            meta = pd.concat([meta, pd.DataFrame(add)], ignore_index=True)
    return series, meta, cal


def build_price_panel(market: str, series: dict, meta: pd.DataFrame, rdates: list[pd.Timestamp]) -> pd.DataFrame:
    floor_turn, floor_price = LIQUIDITY_FLOORS[market]
    base = fbase.base_filters()[0]
    atr_f = fbase.get("atr_risk")
    ended = dict(zip(meta["ticker"], meta["ended"]))
    is_deli = dict(zip(meta["ticker"], meta["delisted_file"]))
    rd = np.array(rdates, dtype="datetime64[ns]")
    recs, skipped_stale, t0 = [], 0, time.time()
    for ti, (ticker, s) in enumerate(series.items(), 1):
        if ti % 1000 == 0:
            print(f"  {ti}/{len(series)} tickers, {len(recs)} rows, {time.time() - t0:.0f}s", flush=True)
        n = len(s)
        if n < MIN_HISTORY:
            continue
        dates = pd.DatetimeIndex(s["date"].values)
        closev = s["close"].to_numpy(dtype=float)
        fr = None
        poss = dates.values.searchsorted(rd, side="right") - 1
        for T, pos in zip(rdates, poss):
            pos = int(pos)
            if pos < MIN_HISTORY:
                continue
            w = closev[max(0, pos - LOOKBACK + 1): pos + 1]
            peak = np.nanmax(w)
            if not (peak > 0) or (1.0 - closev[pos] / peak) < 0.45:      # 느슨한 사전 거름(정확한 판정은 운영 필터가 한다)
                continue
            if fr is None:
                fr = pd.DataFrame({"open": closev, "high": closev, "low": closev, "close": closev,
                                   "volume": s["volume"].to_numpy(dtype=float)}, index=dates)
            slice_fr = fr.iloc[: pos + 1]
            data = TickerData(ticker=ticker, market=market, name=ticker, prices=slice_fr)
            bout = base.apply(data, {"years": 5, "min_drop_pct": 50})
            if not bout.passed:
                continue
            last_close = float(closev[pos])
            turn = indicators.median_turnover(slice_fr["close"], slice_fr["volume"], days=20)
            if last_close < floor_price or not (turn >= floor_turn):
                continue
            stale = int((T - dates[pos]).days)
            if stale > STALE_DAYS:
                skipped_stale += 1
                continue
            a = atr_f.apply(data)
            recs.append({"ticker": ticker, "date": T, "pos": pos, "bar_date": dates[pos], "stale_days": stale,
                         "ended": bool(ended.get(ticker, False)), "delisted_file": bool(is_deli.get(ticker, False)),
                         "last_date": dates[-1], "close_T": last_close, "turnover20": float(turn),
                         "drawdown_pct": bout.value, "_score_drawdown": float(bout.score),
                         "_score_atr_risk": float(a.score) if a.available else np.nan,
                         "_val_atr_risk": float(a.value) if (a.available and a.value is not None) else np.nan})
    print(f"  cohort rows {len(recs)} (stale 가드로 제외 {skipped_stale}) {time.time() - t0:.0f}s", flush=True)
    return pd.DataFrame(recs)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--market", choices=["KR", "US"], required=True)
    ap.add_argument("--src", required=True, help="운영 exports 폴더(읽기 전용): 재무 캐시 4개가 있는 곳")
    ap.add_argument("--start", default=None)
    ap.add_argument("--end", default="2026-11-30")
    args = ap.parse_args()
    mk = args.market
    src = Path(args.src)
    W.OPS_EDGAR, W.OPS_DART = src / "edgar_cache", src / "dart_cache"
    W.OWN_EDGAR, W.OWN_DART = src / "wopt_edgar_cache", src / "wopt_dart_cache"      # cache 모드에서는 읽기만 한다
    start = args.start or ("2022-06-30" if mk == "KR" else "2017-06-30")
    rdates = month_ends(start, args.end)
    print(f"[{mk}] 월말 {rdates[0].date()} ~ {rdates[-1].date()} ({len(rdates)}개)", flush=True)
    series, meta, cal = load_series(mk)
    print(f"  tickers {len(series)} · 달력 끝 {cal.max().date()}", flush=True)
    panel = build_price_panel(mk, series, meta, rdates)
    t0 = time.time()
    added = W.add_fundamentals(panel, mk, "cache")
    new_cols = [c for c in added.columns if c not in panel.columns]
    panel = panel.join(added[new_cols])
    for c in new_cols:
        if c == "fund_period":
            panel[c] = panel[c].astype(object).where(panel[c].notna(), None)
        elif panel[c].dtype == object:
            panel[c] = panel[c].astype(float)
    panel = panel.sort_values(["date", "ticker"]).reset_index(drop=True)
    OUT.mkdir(parents=True, exist_ok=True)
    panel.to_parquet(OUT / f"panel_{mk}.parquet", index=False)
    f4 = panel[[f"_score_{k}" for k in ("fundamental", "altman_z", "piotroski", "gross_profit")]].notna()
    g = pd.DataFrame({"n": panel.groupby("date").size(), "fund4": f4.all(axis=1).groupby(panel["date"]).sum(),
                      "any_fund": panel["fund_available"].groupby(panel["date"]).sum()})
    print(g.to_string(), flush=True)
    print(f"panel rows {len(panel)} · 재무 {time.time() - t0:.0f}s → {OUT / f'panel_{mk}.parquet'}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
