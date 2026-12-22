#!/usr/bin/env python3
"""wopt_oos_panel.py — 순수 표본외(기본 2025-03 ~ 2026-09 분기말) 검증 패널 생성.

composite_decile_backtest.build_panel 과 같은 방식(= production 필터를 과거 시점 가격 슬라이스에 그대로 호출)
으로 점수를 만들되, 아래가 다르다.
  1. 시세 = 기존 parquet(KR ~2026-05-22 / US ~2026-06-26) + 연장분(wopt_fetch_prices.py) 체인링크.
  2. 점수뿐 아니라 **원값(_val_*)과 게이트 통과 여부(_pass_*)** 도 저장 → 점수곡선 대안·게이트 영향 검증 가능.
  3. **stale 가드:** T 시점의 마지막 봉이 7일 넘게 낡았으면(거래정지·상폐 후) 코호트에서 뺀다.
     (기존 build_panel 은 이 가드가 없어 상폐된 종목이 이후 분기 코호트에 수익률 0%로 계속 들어간다 — 보고서 '발견한 문제' 참조)
  4. 전향수익률 창이 **시장 달력 기준으로** 아직 끝나지 않았으면 전 종목 NaN(상폐 종목만 값이 생기는 편향 방지).
     창이 끝났는데 종목 시세가 먼저 끊겼으면(상폐·소멸) 마지막 체결가까지 보유한 것으로 계산하고 trunc_h=True 로 표시.
  5. 재무 = PIT. US=EDGAR companyfacts(`filed<=T` 연간), KR=DART 사업보고서(T>=다음해 4/1).
     운영 캐시(exports/edgar_cache, dart_cache)는 **읽기만** 하고, 없는 것은 --fund fetch 일 때만 받아
     exports/wopt_edgar_cache, exports/wopt_dart_cache 에 쓴다(EDGAR는 edgar_pit 의 UA·속도제한 그대로).

  python backtest/wopt_oos_panel.py --market KR --fund count   # 캐시에 없는 재무 건수만 센다(네트워크 없음)
  python backtest/wopt_oos_panel.py --market KR --fund fetch   # 없는 재무를 받아서 패널 완성
  python backtest/wopt_oos_panel.py --market US --fund cache   # 캐시에 있는 것만 사용
출력: exports/wopt_oos_panel_{KR,US}.parquet (+ wopt_oos_linkmeta_{KR,US}.parquet)
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
EXP = ROOT / "exports"
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

from screener import benchmark, indicators  # noqa: E402
from screener import fundamentals as fund  # noqa: E402
from screener.engine import LIQUIDITY_FLOORS  # noqa: E402
from screener.filters import base as fbase  # noqa: E402
from screener.models import FundamentalsBundle, TickerData  # noqa: E402

import wopt_lib as L  # noqa: E402

fbase.load_all()

HORIZONS = [60, 120, 250]
MIN_HISTORY = 252
STALE_DAYS = 7
OPS_EDGAR = EXP / "edgar_cache"          # 읽기 전용(운영 캐시로 가는 링크)
OPS_DART = EXP / "dart_cache"            # 읽기 전용
OWN_EDGAR = EXP / "wopt_edgar_cache"     # 새로 받은 것만(슬림)
OWN_DART = EXP / "wopt_dart_cache"

PKEYS = [k for k in L.PRICE_KEYS if k != "drawdown"]
FKEYS = list(L.FUND_KEYS)


def rebalance_dates(start: str, end: str) -> list[pd.Timestamp]:
    out = []
    for y in range(int(start[:4]), int(end[:4]) + 1):
        for md in ("03-31", "06-30", "09-30", "12-31"):
            d = pd.Timestamp(f"{y}-{md}")
            if pd.Timestamp(start) <= d <= pd.Timestamp(end):
                out.append(d)
    return out


# --------------------------------------------------------------------------- #
# 시세: 기존 + 연장분 체인링크
# --------------------------------------------------------------------------- #
def load_linked(market: str, use_ext: bool = True):
    """반환: {ticker: DataFrame[date, close, volume]}, meta DataFrame(ticker별 링크 품질·끊김 여부), 시장 달력."""
    if market == "KR":
        old = pd.read_parquet(EXP / "prices_kr.parquet")[["ticker", "date", "adj_close", "volume"]]
        deli = pd.read_parquet(EXP / "prices_kr_delisted.parquet")[["ticker", "date", "adj_close", "volume"]]
        ext_path, px_col = EXP / "wopt_px_ext_kr.parquet", "close"
    else:
        old = pd.read_parquet(EXP / "prices_us.parquet")[["ticker", "date", "adj_close", "volume"]]
        old["date"] = pd.to_datetime(old["date"])
        last = old.groupby("ticker")["date"].transform("max")
        old = old[last == old["date"].max()]          # 보통주 5,122 (2026-06-26 까지 있는 티커)
        deli = pd.DataFrame(columns=old.columns)
        ext_path, px_col = EXP / "wopt_px_ext_us.parquet", "adj_close"
    old["date"] = pd.to_datetime(old["date"])
    deli["date"] = pd.to_datetime(deli["date"])
    ext = pd.read_parquet(ext_path) if (use_ext and ext_path.exists()) else None
    ext_by = {}
    if ext is not None:
        ext["date"] = pd.to_datetime(ext["date"])
        ext = ext.sort_values(["ticker", "date"])
        ext_by = {t: g for t, g in ext.groupby("ticker", sort=False)}

    series: dict[str, pd.DataFrame] = {}
    meta = []
    for t, g in old.sort_values(["ticker", "date"]).groupby("ticker", sort=False):
        o = pd.DataFrame({"date": g["date"].values, "close": g["adj_close"].astype(float).values,
                          "volume": g["volume"].astype(float).values})
        rec = {"ticker": t, "old_last": o["date"].iloc[-1], "linked": False, "factor": np.nan,
               "overlap_n": 0, "overlap_maxdev": np.nan, "ext_rows": 0, "delisted_file": False}
        e = ext_by.get(t)
        if e is not None and len(e):
            e = e[np.isfinite(e[px_col].astype(float)) & (e[px_col].astype(float) > 0)]
            common = np.intersect1d(o["date"].values, e["date"].values)
            if len(common):
                dstar = common.max()
                o_px = float(o.loc[o["date"] == dstar, "close"].iloc[0])
                e_px = float(e.loc[e["date"] == dstar, px_col].iloc[0])
                if o_px > 0 and e_px > 0:
                    factor = o_px / e_px
                    oo = o.set_index("date")["close"].reindex(common)
                    ee = e.set_index("date")[px_col].astype(float).reindex(common) * factor
                    rec.update(linked=True, factor=factor, overlap_n=len(common),
                               overlap_maxdev=float(np.nanmax(np.abs(oo.values / ee.values - 1.0))))
                    new = e[e["date"] > o["date"].iloc[-1]]
                    if len(new):
                        adj = new[px_col].astype(float).values * factor
                        raw_close = new["close"].astype(float).values
                        vol = new["volume"].astype(float).values
                        with np.errstate(invalid="ignore", divide="ignore"):
                            vol_adj = np.where(adj > 0, raw_close * vol / adj, 0.0)   # 거래대금 보존
                        o = pd.concat([o, pd.DataFrame({"date": new["date"].values, "close": adj,
                                                        "volume": vol_adj})], ignore_index=True)
                        rec["ext_rows"] = len(new)
        rec["last"] = o["date"].iloc[-1]
        series[t] = o
        meta.append(rec)
    for t, g in deli.sort_values(["ticker", "date"]).groupby("ticker", sort=False):
        o = pd.DataFrame({"date": g["date"].values, "close": g["adj_close"].astype(float).values,
                          "volume": g["volume"].astype(float).values})
        series[t] = o
        meta.append({"ticker": t, "old_last": o["date"].iloc[-1], "linked": False, "factor": np.nan,
                     "overlap_n": 0, "overlap_maxdev": np.nan, "ext_rows": 0, "delisted_file": True,
                     "last": o["date"].iloc[-1]})
    meta = pd.DataFrame(meta)

    # 시장 달력 = 벤치마크 거래일(연장분과 같은 날 받은 것). 없으면 종목 날짜 합집합.
    bpath = EXP / "wopt_bench.parquet"
    cal = None
    if use_ext and bpath.exists():
        b = pd.read_parquet(bpath)
        b = b[b["market"] == market]
        cal = pd.DatetimeIndex(sorted(pd.to_datetime(b["date"]).unique()))
    if cal is None or not len(cal):
        cal = pd.DatetimeIndex(sorted(set(np.concatenate([s["date"].values for s in series.values()]))))
    glast = cal.max()
    meta["ended"] = meta["last"] < (glast - pd.Timedelta(days=5))
    return series, meta, cal


def prime_bench(market: str) -> int:
    bpath = EXP / "wopt_bench.parquet"
    if not bpath.exists():
        return 0
    b = pd.read_parquet(bpath)
    b = b[b["market"] == market].sort_values("date")
    s = pd.Series(b["close"].astype(float).values, index=pd.to_datetime(b["date"].values))
    benchmark.prime({market: s})
    return len(s)


# --------------------------------------------------------------------------- #
# 가격 패널
# --------------------------------------------------------------------------- #
def build_price_panel(market: str, series: dict, meta: pd.DataFrame, cal: pd.DatetimeIndex,
                      rdates: list[pd.Timestamp]) -> pd.DataFrame:
    floor_turn, floor_price = LIQUIDITY_FLOORS[market]
    base = fbase.base_filters()[0]
    ended = dict(zip(meta["ticker"], meta["ended"]))
    is_deli = dict(zip(meta["ticker"], meta["delisted_file"]))
    cal_vals = cal.values
    win_ok = {}
    for T in rdates:
        cp = int(np.searchsorted(cal_vals, np.datetime64(T), side="right")) - 1
        win_ok[T] = {h: (cp + h) < len(cal_vals) for h in HORIZONS}
    recs = []
    skipped_stale = 0
    t0 = time.time()
    for ti, (ticker, s) in enumerate(series.items(), 1):
        if ti % 500 == 0:
            print(f"  {ti}/{len(series)} tickers, {len(recs)} cohort rows, {time.time() - t0:.0f}s", flush=True)
        n = len(s)
        if n < MIN_HISTORY:
            continue
        dates = pd.DatetimeIndex(s["date"].values)
        closev = s["close"].values
        fr = pd.DataFrame({"open": closev, "high": closev, "low": closev, "close": closev,
                           "volume": s["volume"].values}, index=dates)
        for T in rdates:
            pos = int(dates.searchsorted(T, side="right")) - 1
            if pos < MIN_HISTORY:
                continue
            stale = int((T - dates[pos]).days)
            slice_fr = fr.iloc[: pos + 1]
            data = TickerData(ticker=ticker, market=market, name=ticker, prices=slice_fr)
            bout = base.apply(data, {"years": 5, "min_drop_pct": 50})
            if not bout.passed:
                continue
            last_close = float(slice_fr["close"].iloc[-1])
            turn = indicators.median_turnover(slice_fr["close"], slice_fr["volume"], days=20)
            if last_close < floor_price or not (turn >= floor_turn):
                continue
            if stale > STALE_DAYS:
                skipped_stale += 1
                continue
            rec = {"ticker": ticker, "date": T, "pos": pos, "bar_date": dates[pos], "stale_days": stale,
                   "ended": bool(ended.get(ticker, False)), "delisted_file": bool(is_deli.get(ticker, False)),
                   "last_date": dates[-1], "close_T": last_close, "turnover20": float(turn),
                   "drawdown_pct": bout.value, "_score_drawdown": float(bout.score), "_val_drawdown": bout.value,
                   "_pass_drawdown": True}
            for k in PKEYS:
                out = fbase.get(k).apply(data)
                rec[f"_score_{k}"] = float(out.score) if out.available else np.nan
                rec[f"_val_{k}"] = float(out.value) if (out.available and out.value is not None) else np.nan
                rec[f"_pass_{k}"] = bool(out.passed)
            for h in HORIZONS:
                j = pos + h
                rec[f"trunc_{h}"] = False
                if not win_ok[T][h]:
                    rec[f"fwd_{h}"] = np.nan
                elif j < n:
                    rec[f"fwd_{h}"] = (closev[j] - closev[pos]) / closev[pos] * 100.0
                elif ended.get(ticker, False):
                    rec[f"fwd_{h}"] = (closev[-1] - closev[pos]) / closev[pos] * 100.0
                    rec[f"trunc_{h}"] = True
                else:
                    rec[f"fwd_{h}"] = np.nan
            recs.append(rec)
    print(f"  cohort rows {len(recs)}  (stale 가드로 제외 {skipped_stale})  {time.time() - t0:.0f}s", flush=True)
    return pd.DataFrame(recs)


# --------------------------------------------------------------------------- #
# 재무 (PIT) — 운영 캐시는 읽기만
# --------------------------------------------------------------------------- #
def _slim_companyfacts(cf: dict) -> dict:
    import edgar_pit
    want = {t for tags in edgar_pit.TAGS.values() for t in tags}
    g = (cf.get("facts", {}) or {}).get("us-gaap", {}) or {}
    dei = (cf.get("facts", {}) or {}).get("dei", {}) or {}
    return {"cik": cf.get("cik"), "entityName": cf.get("entityName"),
            "facts": {"us-gaap": {k: v for k, v in g.items() if k in want},
                      "dei": {k: v for k, v in dei.items() if k == "EntityCommonStockSharesOutstanding"}}}


class EdgarSource:
    def __init__(self, mode: str):
        import edgar_pit
        self.ep = edgar_pit
        self.mode = mode
        self.cmap = json.loads((OPS_EDGAR / "_cik_map.json").read_text(encoding="utf-8"))  # 읽기만(갱신 안 함)
        self.miss, self.fetched, self.failed = set(), 0, 0
        if mode == "fetch":
            OWN_EDGAR.mkdir(parents=True, exist_ok=True)

    def companyfacts(self, ticker: str):
        cik = self.cmap.get(ticker.upper())
        if not cik:
            return None
        for d in (OPS_EDGAR, OWN_EDGAR):
            fp = d / f"CIK{cik}.json"
            if fp.exists():
                try:
                    return json.loads(fp.read_text(encoding="utf-8"))
                except Exception:  # noqa: BLE001
                    return None
        self.miss.add(cik)
        if self.mode != "fetch":
            return None
        fp = OWN_EDGAR / f"CIK{cik}.json"
        try:
            raw = self.ep._get(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json")
            time.sleep(0.12)                      # EDGAR fair-access (<10 req/s) — edgar_pit 과 동일
            cf = _slim_companyfacts(json.loads(raw))
            fp.write_text(json.dumps(cf), encoding="utf-8")
            self.fetched += 1
            return cf
        except Exception:  # noqa: BLE001 — 404(외국 발행인·XBRL 없음) 등은 음성 캐시
            fp.write_text("null", encoding="utf-8")
            self.failed += 1
            return None

    def bundle(self, cf, T: str) -> FundamentalsBundle:
        if not cf:
            return FundamentalsBundle(available=False)
        rows = self.ep.pit_rows(cf, T)
        return fund._signals_from_rows(rows, market="KR") if rows else FundamentalsBundle(available=False)


class DartSource:
    def __init__(self, mode: str):
        import dart_pit
        self.dp = dart_pit
        self.mode = mode
        self.cmap = json.loads((ROOT / "data" / "dart_corp_map.json").read_text(encoding="utf-8"))
        self.key = None
        if mode == "fetch":
            try:
                from dotenv import load_dotenv
                load_dotenv(ROOT / ".env")
            except Exception:  # noqa: BLE001
                pass
            self.key = os.getenv("DART_API_KEY") or None      # 값은 어디에도 출력하지 않는다
            if not self.key:
                print("  DART_API_KEY 없음 → 캐시에 있는 것만 사용", flush=True)
                self.mode = "cache"
            OWN_DART.mkdir(parents=True, exist_ok=True)
        self.miss, self.fetched, self.failed = set(), 0, 0
        self._mem: dict[tuple[str, int], list] = {}
        # 한도 초과(status 020)·차단은 _dart_report 가 빈 리스트로 돌려줘 '자료 없음'과 구분되지 않는다.
        # 빈 응답이 30건 연속이면 차단으로 보고 수집을 멈추며, 그 구간의 빈 결과는 캐시에 쓰지 않는다.
        self._pending_empty: list[tuple[str, int]] = []
        self.aborted = False

    def report(self, corp: str, year: int):
        k = (corp, year)
        if k in self._mem:
            return self._mem[k]
        rep = None
        for d in (OPS_DART, OWN_DART):
            fp = d / f"{corp}_{year}.json"
            if fp.exists():
                try:
                    rep = json.loads(fp.read_text(encoding="utf-8"))
                    break
                except Exception:  # noqa: BLE001
                    rep = None
        else:
            self.miss.add(k)
            if self.mode == "fetch" and self.key:
                try:
                    rep = fund._dart_report(self.key, corp, year, "11011")
                    time.sleep(0.05)
                    self.fetched += 1
                    if rep:
                        for c2, y2 in self._pending_empty:       # 앞선 빈 응답은 진짜 '자료 없음'
                            (OWN_DART / f"{c2}_{y2}.json").write_text("[]", encoding="utf-8")
                        self._pending_empty = []
                        (OWN_DART / f"{corp}_{year}.json").write_text(json.dumps(rep), encoding="utf-8")
                    else:
                        self._pending_empty.append(k)
                        if len(self._pending_empty) >= 30:
                            print("  ⚠️ DART 빈 응답 30건 연속 — 한도/차단으로 보고 수집 중단(이 구간은 캐시에 안 씀)",
                                  flush=True)
                            self.aborted = True
                            self.mode = "cache"
                            self._pending_empty = []
                except Exception as e:  # noqa: BLE001 — 예외문에 키가 섞일 수 있어 유형만 출력
                    self.failed += 1
                    if self.failed <= 5:
                        print(f"  DART fetch 실패 {corp}_{year}: {type(e).__name__}", flush=True)
                    rep = None
        self._mem[k] = rep
        return rep

    def flush(self) -> None:
        for c2, y2 in self._pending_empty:
            (OWN_DART / f"{c2}_{y2}.json").write_text("[]", encoding="utf-8")
        self._pending_empty = []

    def bundle(self, ticker: str, T: str) -> FundamentalsBundle:
        corp = self.cmap.get(ticker)
        if not corp:
            return FundamentalsBundle(available=False)
        Y = self.dp.fiscal_year_asof(T)
        rows = []
        for yr in (Y, Y - 1):
            rep = self.report(corp, yr)
            if rep:
                rows.append(fund._row_from_report(rep, yr, "11011"))
        return fund._signals_from_rows(rows, market="KR") if rows else FundamentalsBundle(available=False)


RAW_FIELDS = ["revenue_yoy", "op_margin", "debt_to_equity", "f_score", "altman_z", "accrual_ratio",
              "gross_profitability", "share_change_yoy"]


def add_fundamentals(panel: pd.DataFrame, market: str, mode: str) -> pd.DataFrame:
    src = EdgarSource(mode) if market == "US" else DartSource(mode)
    empty_px = pd.DataFrame({"open": [], "high": [], "low": [], "close": [], "volume": []})
    out_rows = []
    t0 = time.time()
    groups = list(panel.groupby("ticker", sort=False))
    for gi, (ticker, g) in enumerate(groups, 1):
        if gi % 200 == 0:
            print(f"  fund {gi}/{len(groups)} tickers  miss={len(src.miss)} fetched={src.fetched} "
                  f"failed={src.failed}  {time.time() - t0:.0f}s", flush=True)
        cf = src.companyfacts(ticker) if market == "US" else None
        for idx, T in zip(g.index, g["date"]):
            Ts = pd.Timestamp(T).strftime("%Y-%m-%d")
            fb = src.bundle(cf, Ts) if market == "US" else src.bundle(ticker, Ts)
            data = TickerData(ticker=ticker, market=market, name=ticker, prices=empty_px)
            data.fundamentals = fb
            rec = {"_idx": idx, "fund_available": bool(fb.available), "fund_period": fb.period,
                   "capital_impairment": bool(fb.capital_impairment) if fb.available else False}
            for f in RAW_FIELDS:
                v = getattr(fb, f, None)
                rec[f"raw_{f}"] = float(v) if v is not None else np.nan
            for k in FKEYS:
                o = fbase.get(k).apply(data)
                rec[f"_score_{k}"] = float(o.score) if o.available else np.nan
                rec[f"_val_{k}"] = float(o.value) if (o.available and o.value is not None) else np.nan
                rec[f"_pass_{k}"] = bool(o.passed)
            out_rows.append(rec)
    add = pd.DataFrame(out_rows).set_index("_idx")
    if hasattr(src, "flush"):
        src.flush()
    print(f"  재무: 캐시에 없던 건 {len(src.miss)} · 새로 받은 건 {src.fetched} · 실패/없음 {src.failed} "
          f"{'· ⚠️ 중단됨' if getattr(src, 'aborted', False) else ''}({time.time() - t0:.0f}s)", flush=True)
    return panel.join(add)


def count_fund_misses(panel: pd.DataFrame, market: str) -> None:
    """네트워크 없이, 받아야 할 재무 건수만 센다."""
    if market == "US":
        cmap = json.loads((OPS_EDGAR / "_cik_map.json").read_text(encoding="utf-8"))
        tick = panel["ticker"].unique()
        no_cik = [t for t in tick if not cmap.get(t.upper())]
        ciks = {cmap[t.upper()] for t in tick if cmap.get(t.upper())}
        miss = [c for c in ciks if not (OPS_EDGAR / f"CIK{c}.json").exists() and not (OWN_EDGAR / f"CIK{c}.json").exists()]
        print(f"  [US] 코호트 종목 {len(tick)} · CIK 없음 {len(no_cik)} · companyfacts 캐시 없음 {len(miss)} (= 받아야 할 요청 수)")
    else:
        import dart_pit
        cmap = json.loads((ROOT / "data" / "dart_corp_map.json").read_text(encoding="utf-8"))
        need = set()
        no_corp = set()
        for t, T in zip(panel["ticker"], panel["date"]):
            corp = cmap.get(t)
            if not corp:
                no_corp.add(t)
                continue
            Y = dart_pit.fiscal_year_asof(pd.Timestamp(T).strftime("%Y-%m-%d"))
            need.add((corp, Y))
            need.add((corp, Y - 1))
        miss = [k for k in need if not (OPS_DART / f"{k[0]}_{k[1]}.json").exists()
                and not (OWN_DART / f"{k[0]}_{k[1]}.json").exists()]
        by_year = pd.Series([k[1] for k in miss]).value_counts().sort_index().to_dict() if miss else {}
        print(f"  [KR] 코호트 종목 {panel['ticker'].nunique()} · corp_code 없음 {len(no_corp)} · "
              f"필요 (법인,연도) {len(need)} · 캐시 없음 {len(miss)} {by_year} "
              f"(요청 수는 연결재무 없는 법인에서 최대 2배)")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--market", choices=["KR", "US"], required=True)
    ap.add_argument("--start", default="2025-03-31")
    ap.add_argument("--end", default="2026-09-30")
    ap.add_argument("--fund", choices=["none", "count", "cache", "fetch"], default="cache")
    ap.add_argument("--no-ext", action="store_true", help="연장분 없이 기존 parquet 만(재현 확인용)")
    ap.add_argument("--tag", default="oos")
    ap.add_argument("--reuse-price", action="store_true",
                    help="이미 저장된 패널의 가격 부분을 재사용하고 재무만 붙인다(가격 패널 재계산 생략)")
    args = ap.parse_args()

    out = EXP / f"wopt_{args.tag}_panel_{args.market}.parquet"
    if args.reuse_price and out.exists():
        panel = pd.read_parquet(out)
        panel["date"] = pd.to_datetime(panel["date"])
        drop = [c for c in panel.columns
                if c.startswith("raw_") or c in ("fund_available", "fund_period", "capital_impairment")
                or any(c == f"{p}{k}" for p in ("_score_", "_val_", "_pass_") for k in FKEYS)]
        panel = panel.drop(columns=drop)
        print(f"[{args.market}] 저장된 가격 패널 재사용: {len(panel)}행", flush=True)
    else:
        rdates = rebalance_dates(args.start, args.end)
        print(f"[{args.market}] rebalance {rdates[0].date()} ~ {rdates[-1].date()} ({len(rdates)}개)", flush=True)
        nb = prime_bench(args.market)
        print(f"  benchmark primed: {nb} rows", flush=True)
        series, meta, cal = load_linked(args.market, use_ext=not args.no_ext)
        lk = meta[~meta["delisted_file"]]
        print(f"  tickers {len(series)} (상폐파일 {int(meta['delisted_file'].sum())}) · 달력 끝 {cal.max().date()} · "
              f"체인링크 성공 {int(lk['linked'].sum())}/{len(lk)} · 끊긴 종목(ended) {int(meta['ended'].sum())}",
              flush=True)
        if lk["linked"].any():
            f = lk.loc[lk["linked"], "factor"]
            dev = lk.loc[lk["linked"], "overlap_maxdev"]
            print(f"  링크 계수: 중앙 {f.median():.4f} · |계수−1|>1% {int(((f - 1).abs() > 0.01).sum())}종목 · "
                  f"겹침 구간 최대 괴리 >0.5% {int((dev > 0.005).sum())}종목 (그 사이 수정주가 이벤트)", flush=True)
        meta.to_parquet(EXP / f"wopt_{args.tag}_linkmeta_{args.market}.parquet", index=False)
        panel = build_price_panel(args.market, series, meta, cal, rdates)
    if panel.empty:
        print("no cohort rows", flush=True)
        return 1
    if args.fund == "count":
        count_fund_misses(panel, args.market)
    elif args.fund in ("cache", "fetch"):
        # 전향수익률이 아직 하나도 없는 날짜(예: 2026-09-30)는 평가할 수 없으므로 재무를 받지 않는다
        has_ret = panel[[f"fwd_{h}" for h in HORIZONS]].notna().any(axis=1)
        ok_dates = set(panel.loc[has_ret, "date"].unique())
        todo = panel[panel["date"].isin(ok_dates)]
        print(f"  재무 대상: {len(todo)}행 / {todo['ticker'].nunique()}종목 "
              f"(수익률 없는 날짜 {panel['date'].nunique() - len(ok_dates)}개는 생략)", flush=True)
        added = add_fundamentals(todo, args.market, args.fund)
        new_cols = [c for c in added.columns if c not in panel.columns]
        panel = panel.join(added[new_cols])
        for c in new_cols:      # 재무를 안 붙인 행은 결측 — parquet 저장을 위해 형을 정리
            if c == "fund_period":
                panel[c] = panel[c].astype(object).where(panel[c].notna(), None)
            elif panel[c].dtype == object:
                panel[c] = panel[c].astype(float)
        panel = panel.sort_values(["ticker", "date"]).reset_index(drop=True)

    panel.to_parquet(out, index=False)
    g = panel.groupby("date").agg(n=("ticker", "size"), ended=("ended", "sum"),
                                  f60=("fwd_60", lambda s: int(s.notna().sum())),
                                  f120=("fwd_120", lambda s: int(s.notna().sum())),
                                  f250=("fwd_250", lambda s: int(s.notna().sum())),
                                  r60=("fwd_60", "mean"), r120=("fwd_120", "mean"), r250=("fwd_250", "mean"))
    print(g.round(1).to_string(), flush=True)
    if "_score_fundamental" in panel:
        cov = panel[[f"_score_{k}" for k in FKEYS]].notna().groupby(panel["date"]).mean().round(2)
        print("펀더 가용률:\n" + cov.to_string(), flush=True)
    print(f"panel: {out}  rows {len(panel)}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
