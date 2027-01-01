#!/usr/bin/env python3
"""entry_features.py — 진입 조건 검증(2027-01-01)의 특징 패널. **목표(이후 수익·손절)는 여기서 만들지 않는다.**

  python backtest/entry_features.py --market KR --src <운영 exports 폴더(읽기 전용)>     # 약 2분
  python backtest/entry_features.py --market US --src ...                                 # 약 6분

입력: exports/exit_ohlc_cache/tmsim/{panel,ohlc}_{KR,US}.parquet (tmsim_panel.py · tmsim_ohlc.py), exports/wopt_bench.parquet,
      --src 의 재무 캐시(dart_cache · wopt_dart_cache · edgar_cache/_cik_map.json · sigcand_edgar_facts.parquet · sigcand_yahoo_US.json)
출력: exports/exit_ohlc_cache/tmsim/entry/feat_{KR,US}.parquet · dates_{KR,US}.parquet (git 제외),
      exports/entry_feature_coverage_{KR,US}.csv (특징별 가용률·분위)

가격 특징은 시뮬레이터가 쓰는 수정 OHLC(거래된 봉)에서, 선택 지표(가치·퀄리티 등)는 앱의 필터를
options_panel.py 와 같은 방식으로 그 날짜까지의 종가·거래량과 그 날짜에 공개돼 있던 연간 재무에 불러 만든다.
네트워크는 막아 둔다.
"""
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import numpy as np
import pandas as pd

import entry_lib as E

C, D = E.C, E.D

OPT_VALUE = ["earnings_yield", "psr", "cfo_yield", "valuation"]
OPT_QUALITY = ["roic", "cfo_assets", "interest_cover", "cash_runway", "rev_growth", "margin_trend", "rule40"]
OPT_PRICE = ["mom_12_1", "trend_template", "updown_vol", "beta", "max_ret", "long_vol", "skewness", "high52"]


def option_features(mk: str, cand: pd.DataFrame, src: Path) -> pd.DataFrame:
    """선택 지표 점수(_opt_*)·원값(_raw_*)과 시점 고정 시가총액(mcap_pit). options_panel.main 과 같은 호출."""
    import tmsim_panel as TP
    import options_panel as OP
    from screener import benchmark
    from screener.filters import base as fbase
    from screener.models import FundamentalsBundle, TickerData, ValuationBundle

    OP.EXP = src                                   # 재무 캐시는 --src 에서 읽기만 한다
    b = pd.read_parquet(E.EXP / "wopt_bench.parquet")
    b = b[b["market"] == mk].sort_values("date")
    benchmark.prime({mk: pd.Series(b["close"].to_numpy(float), index=pd.to_datetime(b["date"].values))})
    series, _meta, _cal = TP.load_series(mk)
    arr = {t: (s["date"].to_numpy(), s["close"].to_numpy(float), s["volume"].to_numpy(float))
           for t, s in series.items() if t in set(cand["ticker"])}
    srcobj = OP.Dart() if mk == "KR" else OP.Edgar(cand["ticker"].unique())
    keys = OPT_PRICE + OPT_QUALITY + OPT_VALUE
    filt = {k: fbase.get(k) for k in keys}
    recs, bad, t0 = [], 0, time.time()
    for n, (ticker, T, pos) in enumerate(zip(cand["ticker"], cand["date"], cand["pos"]), 1):
        rec: dict = {}
        s, i = arr.get(ticker), int(pos)
        if s is None or i >= len(s[0]) or pd.Timestamp(s[0][i]) > T:
            bad += 1
            recs.append(rec)
            continue
        lo = max(0, i - 299)
        close, vol = s[1][lo:i + 1], s[2][lo:i + 1]
        d = TickerData(ticker=ticker, market=mk, name=ticker,
                       prices=pd.DataFrame({"close": close, "volume": vol}, index=pd.DatetimeIndex(s[0][lo:i + 1])))
        turn = float(np.nanmedian(close[-20:] * vol[-20:]))
        price = float(close[-1])
        fb, vb = srcobj.bundle(ticker, T, turn, price)
        d.fundamentals = fb or FundamentalsBundle(available=False)
        d.valuation = vb or ValuationBundle(available=False)
        for kk in keys:
            o = filt[kk].apply(d)
            rec[f"_opt_{kk}"] = o.score if o.available else np.nan
            rec[f"_raw_{kk}"] = o.value if (o.available and o.value is not None) else np.nan
        rec["mcap_pit"] = _mcap(mk, srcobj, ticker, T, turn, price)
        recs.append(rec)
        if n % 5000 == 0:
            print(f"  선택 지표 {n}/{len(cand)}  {time.time() - t0:.0f}s", flush=True)
    print(f"  선택 지표 끝: {len(cand)}행 · 시세 정렬 불일치 {bad} · {time.time() - t0:.0f}s", flush=True)
    return pd.DataFrame(recs, index=cand.index)


def _mcap(mk: str, src, ticker: str, T: pd.Timestamp, turn: float, price: float) -> float:
    """시점 고정 시가총액. options_panel 의 Dart.bundle / Edgar.mcap 과 같은 계산(가드 포함)."""
    try:
        if mk == "KR":
            import dart_pit

            corp = src.corp.get(ticker)
            if not corp or not ticker.endswith("0"):
                return np.nan
            y = dart_pit.fiscal_year_asof(T.strftime("%Y-%m-%d"))
            have = [z for z in (y, y - 1) if src.report(corp, z)[0]]
            if not have:
                return np.nan
            nsh = src.shares(corp, have[0])
            cap = nsh * price if nsh else None
            if cap and turn == turn and turn > 0 and not 2e-5 <= turn / cap <= 0.5:
                cap = None
            return float(cap) if cap else np.nan
        cik = src.cik.get(ticker)
        if not cik:
            return np.nan
        cap = src.mcap(ticker, cik, T.strftime("%Y-%m-%d"), turn)
        return float(cap) if cap else np.nan
    except Exception:  # noqa: BLE001 — 자료가 비면 결측
        return np.nan


def compare_with_options_panel(mk: str, feat: pd.DataFrame, src: Path) -> dict:
    """분기말 날짜에서 12-23 선택 지표 패널과 같은 값이 나오는지(같은 함수·같은 자료이므로 같아야 한다)."""
    fp = E.EXP / f"options_panel_{mk}.parquet"
    if not fp.exists():
        fp = src / f"options_panel_{mk}.parquet"
    if not fp.exists():
        return {}
    old = pd.read_parquet(fp)
    old["date"] = pd.to_datetime(old["date"])
    m = feat.merge(old, on=["ticker", "date"], suffixes=("", "__old"))
    out = {"rows_common": int(len(m))}
    for kk in OPT_VALUE + OPT_QUALITY + ["long_vol", "mom_12_1"]:
        a, b = m[f"_opt_{kk}"].to_numpy(float), m[f"_opt_{kk}__old"].to_numpy(float)
        both = np.isfinite(a) & np.isfinite(b)
        out[kk] = {"both": int(both.sum()), "only_new": int((np.isfinite(a) & ~np.isfinite(b)).sum()),
                   "only_old": int((~np.isfinite(a) & np.isfinite(b)).sum()),
                   "same_within_0.5": float((np.abs(a[both] - b[both]) <= 0.5).mean()) if both.any() else None}
    return out


def coverage(feat: pd.DataFrame, cols: list[str]) -> pd.DataFrame:
    rows = []
    for smp in ("disc", "hold"):
        g = feat[(feat["sample"] == smp) & feat["pool"]]
        for c in cols:
            x = pd.to_numeric(g[c], errors="coerce").astype(float)
            q = x.quantile([0.05, 0.25, 0.5, 0.75, 0.95]) if x.notna().any() else pd.Series([np.nan] * 5)
            rows.append({"sample": smp, "feature": c, "n": int(len(g)), "avail": float(x.notna().mean()) if len(g) else np.nan,
                         "p05": q.iloc[0], "p25": q.iloc[1], "p50": q.iloc[2], "p75": q.iloc[3], "p95": q.iloc[4],
                         "mean": float(x.mean()) if x.notna().any() else np.nan})
    return pd.DataFrame(rows)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--market", choices=["KR", "US"], required=True)
    ap.add_argument("--src", required=True, help="운영 exports 폴더(읽기 전용): 재무 캐시가 있는 곳")
    ap.add_argument("--no-options", action="store_true", help="선택 지표를 만들지 않는다(가격 특징만)")
    ap.add_argument("--coverage-only", action="store_true", help="저장된 특징 패널로 가용률 표만 다시 만든다")
    args = ap.parse_args()
    mk, src = args.market, Path(args.src)
    E.OUT.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    if args.coverage_only:
        feat = pd.read_parquet(E.OUT / f"feat_{mk}.parquet")
        dates = pd.read_parquet(E.OUT / f"dates_{mk}.parquet")
        return report(mk, feat, dates, t0)
    M = C.Market(mk)
    cand, check = E.build_candidates(M)
    print(f"[{mk}] 후보 {check} · {time.time() - t0:.0f}s", flush=True)
    feat = E.add_price_features(M, cand)
    dates = E.date_features(M, feat)
    if not args.no_options:
        opt = option_features(mk, feat, src)
        feat = pd.concat([feat, opt], axis=1)
        feat["value3"] = feat[["_opt_earnings_yield", "_opt_psr", "_opt_cfo_yield"]].mean(axis=1)   # 있는 것만 평균(운영 합성과 같은 규칙)
        feat["log_mcap"] = np.log10(feat["mcap_pit"].where(feat["mcap_pit"] > 0))
        check["options_panel_match"] = compare_with_options_panel(mk, feat, src)
        print(json.dumps(check["options_panel_match"], ensure_ascii=False), flush=True)
    feat["fund_period"] = feat["fund_period"].astype(str)
    feat.to_parquet(E.OUT / f"feat_{mk}.parquet", index=False)
    dates.to_parquet(E.OUT / f"dates_{mk}.parquet", index=False)
    (E.OUT / f"feat_check_{mk}.json").write_text(json.dumps(check, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    return report(mk, feat, dates, t0)


def report(mk: str, feat: pd.DataFrame, dates: pd.DataFrame, t0: float) -> int:
    num =[c for c in feat.columns if c not in ("ticker", "date", "market", "sample", "fund_period", "k", "cp", "si", "ei", "pos")
           and feat[c].dtype != object]
    cov = coverage(feat, num)
    cov.insert(0, "market", mk)
    cov.round(4).to_csv(E.EXP / f"entry_feature_coverage_{mk}.csv", index=False)
    pd.set_option("display.width", 220)
    pd.set_option("display.max_rows", 300)
    print(cov[cov["sample"] == "disc"].drop(columns=["market", "sample"]).round(3).to_string(index=False), flush=True)
    g = feat[feat["pool"]].groupby("sample")
    print("풀 행 수:", g.size().to_dict(), "· 날짜당 평균:", (g.size() / g["date"].nunique()).round(1).to_dict(), flush=True)
    print(dates.groupby("sample")[["idx_above200", "breadth_ma200", "breadth_ma50", "knife_share", "n_pool"]].mean().round(3).to_string(), flush=True)
    print(f"[{mk}] 끝 {time.time() - t0:.0f}s → {E.OUT / f'feat_{mk}.parquet'}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
