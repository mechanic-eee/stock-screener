#!/usr/bin/env python3
"""entry_features.py — 진입 조건 검증(2027-01-01)의 특징 패널. **목표(이후 수익·손절)는 여기서 만들지 않는다.**

  python backtest/entry_features.py --market KR --src <운영 exports 폴더(읽기 전용)>     # 줄 4개, 약 5분
  python backtest/entry_features.py --market US --src ...                                 # 줄 2개, 약 15분(메모리 약 2GB — 다른 무거운 실행과 겹치지 않게)

줄(진입일): 한국 월말·8일·15일·22일, 미국 월말·15일(사전 등록 수정 A2).
입력: exports/exit_ohlc_cache/tmsim/{panel,ohlc}_{KR,US}.parquet (tmsim_panel.py · tmsim_ohlc.py),
      exports/exit_ohlc_cache/tmsim/entry/lines/panel_{KR,US}_d??.parquet (독립 검증이 같은 함수로 만든 옮긴 줄의 패널을 복사한 것),
      exports/wopt_bench.parquet,
      --src 의 재무 캐시(dart_cache · wopt_dart_cache · edgar_cache/_cik_map.json · sigcand_edgar_facts.parquet · sigcand_yahoo_US.json)
출력: exports/exit_ohlc_cache/tmsim/entry/feat_{mk}_{line}.parquet · dates_{mk}_{line}.parquet · opt_{mk}_{line}.parquet (git 제외),
      exports/entry_feature_coverage_{KR,US}.csv (특징별 가용률·분위, 줄을 합친 풀), exports/entry_feature_check.json (시뮬레이터와의 대조)

가격 특징은 시뮬레이터가 쓰는 수정 OHLC(거래된 봉)에서, 선택 지표(가치·퀄리티 등)는 앱의 필터를
options_panel.py 와 같은 방식으로 그 날짜까지의 종가·거래량과 그 날짜에 공개돼 있던 연간 재무에 불러 만든다.
순위는 두 정의(운영 ATR = 기준, 종가 ATR = 연구 정의)를 모두 붙인다. 네트워크는 막아 둔다.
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
KEYS = OPT_PRICE + OPT_QUALITY + OPT_VALUE


class Options:
    """선택 지표 점수(_opt_*)·원값(_raw_*)과 시점 고정 시가총액(mcap_pit). options_panel.main 과 같은 호출. 시장마다 한 번 만든다."""

    def __init__(self, mk: str, src: Path, tickers):
        import tmsim_panel as TP
        import options_panel as OP
        from screener import benchmark
        from screener.filters import base as fbase

        OP.EXP = src                                   # 재무 캐시는 --src 에서 읽기만 한다
        self.mk = mk
        b = pd.read_parquet(E.EXP / "wopt_bench.parquet")
        b = b[b["market"] == mk].sort_values("date")
        benchmark.prime({mk: pd.Series(b["close"].to_numpy(float), index=pd.to_datetime(b["date"].values))})
        series, _meta, _cal = TP.load_series(mk)
        want = set(tickers)
        self.arr = {t: (s["date"].to_numpy(), s["close"].to_numpy(float), s["volume"].to_numpy(float))
                    for t, s in series.items() if t in want}
        del series
        self.src = OP.Dart() if mk == "KR" else OP.Edgar(sorted(want))
        self.filt = {k: fbase.get(k) for k in KEYS}

    def build(self, cand: pd.DataFrame) -> pd.DataFrame:
        from screener.models import FundamentalsBundle, TickerData, ValuationBundle

        recs, bad, t0 = [], 0, time.time()
        for n, (ticker, T, pos) in enumerate(zip(cand["ticker"], cand["date"], cand["pos"]), 1):
            rec: dict = {"ticker": ticker, "date": T}
            s, i = self.arr.get(ticker), int(pos)
            if s is None or i >= len(s[0]) or pd.Timestamp(s[0][i]) > T:
                bad += 1
                recs.append(rec)
                continue
            lo = max(0, i - 299)
            close, vol = s[1][lo:i + 1], s[2][lo:i + 1]
            d = TickerData(ticker=ticker, market=self.mk, name=ticker,
                           prices=pd.DataFrame({"close": close, "volume": vol}, index=pd.DatetimeIndex(s[0][lo:i + 1])))
            turn = float(np.nanmedian(close[-20:] * vol[-20:]))
            price = float(close[-1])
            fb, vb = self.src.bundle(ticker, T, turn, price)
            d.fundamentals = fb or FundamentalsBundle(available=False)
            d.valuation = vb or ValuationBundle(available=False)
            for kk in KEYS:
                o = self.filt[kk].apply(d)
                rec[f"_opt_{kk}"] = o.score if o.available else np.nan
                rec[f"_raw_{kk}"] = o.value if (o.available and o.value is not None) else np.nan
            rec["mcap_pit"] = self._mcap(ticker, T, turn, price)
            recs.append(rec)
            if n % 5000 == 0:
                print(f"    선택 지표 {n}/{len(cand)}  {time.time() - t0:.0f}s", flush=True)
        print(f"    선택 지표 끝: {len(cand)}행 · 시세 정렬 불일치 {bad} · {time.time() - t0:.0f}s", flush=True)
        return pd.DataFrame(recs)

    def _mcap(self, ticker: str, T: pd.Timestamp, turn: float, price: float) -> float:
        """시점 고정 시가총액. options_panel 의 Dart.bundle / Edgar.mcap 과 같은 계산(가드 포함)."""
        src = self.src
        try:
            if self.mk == "KR":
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


def opt_cache(mk: str, line: str) -> pd.DataFrame | None:
    """이미 만든 선택 지표(같은 종목·날짜)는 다시 만들지 않는다. 월말 줄은 1차 실행의 특징 패널에서 가져온다."""
    fp = E.OUT / f"opt_{mk}_{line}.parquet"
    if fp.exists():
        return pd.read_parquet(fp)
    old = E.OUT / f"feat_{mk}.parquet"
    if line == "me" and old.exists():
        f = pd.read_parquet(old)
        keep = ["ticker", "date"] + [c for c in f.columns if c.startswith("_opt_") or c.startswith("_raw_")] + ["mcap_pit"]
        f[keep].to_parquet(fp, index=False)
        return f[keep]
    return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--market", choices=["KR", "US"], required=True)
    ap.add_argument("--src", required=True, help="운영 exports 폴더(읽기 전용): 재무 캐시가 있는 곳")
    ap.add_argument("--lines", nargs="+", default=None)
    args = ap.parse_args()
    mk, src = args.market, Path(args.src)
    lines = args.lines or list(E.LINES[mk])
    E.OUT.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    M = C.Market(mk)
    cfp = E.EXP / "entry_feature_check.json"
    checks = json.loads(cfp.read_text(encoding="utf-8")) if cfp.exists() else {}
    opts, feats = None, []
    for line in lines:
        p = E.panel_df(mk, line)
        cand, check = E.build_candidates(M, p, line)
        print(f"[{mk} {line}] 후보 {check} · {time.time() - t0:.0f}s", flush=True)
        feat = E.add_price_features(M, cand)
        dates = E.date_features(M, feat)
        opt = opt_cache(mk, line)
        if opt is None or len(opt.merge(feat[["ticker", "date"]], on=["ticker", "date"])) < len(feat):
            if opts is None:
                allt = set()
                for ln in lines:
                    allt |= set(E.panel_df(mk, ln)["ticker"].unique())
                opts = Options(mk, src, allt & set(M.series.keys()))
            opt = opts.build(feat)
            opt.to_parquet(E.OUT / f"opt_{mk}_{line}.parquet", index=False)
        feat = feat.merge(opt, on=["ticker", "date"], how="left")
        feat["value3"] = feat[["_opt_earnings_yield", "_opt_psr", "_opt_cfo_yield"]].mean(axis=1)   # 있는 것만 평균(운영 합성과 같은 규칙)
        feat["log_mcap"] = np.log10(feat["mcap_pit"].where(feat["mcap_pit"] > 0))
        check["options_panel_match"] = compare_with_options_panel(mk, feat, src)
        feat["fund_period"] = feat["fund_period"].astype(str)
        feat.to_parquet(E.OUT / f"feat_{mk}_{line}.parquet", index=False)
        dates.to_parquet(E.OUT / f"dates_{mk}_{line}.parquet", index=False)
        checks[f"{mk}_{line}"] = check
        feats.append(feat)
        print(f"[{mk} {line}] 저장 · 풀 {int(feat['pool'].sum())}행 · 상위 15 두 정의가 겹치는 수(날짜 평균) {check['top15_common_mean']:.1f} · {time.time() - t0:.0f}s", flush=True)
    cfp.write_text(json.dumps(checks, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    allf = pd.concat(feats, ignore_index=True)
    num = [c for c in allf.columns if c not in ("ticker", "date", "market", "sample", "fund_period", "k", "cp", "si", "ei", "pos", "line", "month")
           and allf[c].dtype != object]
    cov = coverage(allf, num)
    cov.insert(0, "market", mk)
    cov.round(4).to_csv(E.EXP / f"entry_feature_coverage_{mk}.csv", index=False)
    g = allf[allf["pool"]].groupby(["line", "sample"])
    print("풀 행 수:", g.size().to_dict(), flush=True)
    print(f"[{mk}] 끝 {time.time() - t0:.0f}s", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
