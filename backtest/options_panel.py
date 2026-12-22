#!/usr/bin/env python3
"""선택 지표 15개(+기존 참고 지표)의 과거 시점 점수 패널 — 앱의 필터를 그대로 호출한다.

정의·곡선·판정 기준은 docs/월가-지표-옵션-2026-12-23.md §0에 먼저 고정했다. 네트워크 없음.
  표본내 = sigcand_panel_{KR,US} (KR은 2022-06~ 클린 날짜만 평가), 표본외 = wopt_oos_panel_{KR,US}
  가격 지표 = T 이전 종가·거래량, 재무 = T까지 공시된 연간 보고서
  시가총액 = 당시 주가 x 당시 주식수. 주식수는 US는 공시 주식수, KR은 순이익 ÷ 주당순이익으로 되살린 값(§0.5)

  python backtest/options_panel.py KR      (약 1분)
  python backtest/options_panel.py US      (약 1.5분)
출력: exports/options_panel_{KR,US}.parquet — 기존 패널 열 + _opt_<지표>(점수, 결측 NaN) + _raw_<지표>
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "backtest"))
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

from screener import benchmark, fundamentals as F, valuation as V  # noqa: E402
from screener.filters import base as fbase  # noqa: E402
from screener.models import FundamentalsBundle, TickerData, ValuationBundle  # noqa: E402

fbase.load_all()
EXP = ROOT / "exports"
PRICE = ["mom_12_1", "trend_template", "updown_vol", "beta", "max_ret", "long_vol", "skewness", "high52"]
FUND = ["roic", "cfo_assets", "interest_cover", "cash_runway", "rev_growth", "margin_trend", "rule40"]
VALUE = ["earnings_yield", "psr", "cfo_yield", "valuation"]
KEEP = ["ticker", "date", "pos", "fwd_60", "fwd_120", "fwd_250"]


def panels(market: str) -> pd.DataFrame:
    a = pd.read_parquet(EXP / f"sigcand_panel_{market}.parquet")
    b = pd.read_parquet(EXP / f"wopt_oos_panel_{market}.parquet")
    out = []
    for name, d in (("in", a), ("oos", b)):
        d["date"] = pd.to_datetime(d["date"])
        d = d[KEEP + [c for c in d.columns if c.startswith("_score_")]].copy()
        d["sample"] = name
        d["clean"] = True if (market == "US" or name == "oos") else d["date"] >= "2022-06-30"
        out.append(d)
    return pd.concat(out, ignore_index=True)


def price_series(market: str):
    """{표본: {종목: (날짜, 종가, 거래량)}} — 두 패널의 pos가 가리키는 바로 그 배열."""
    from composite_decile_backtest import load_prices
    from wopt_oos_panel import load_linked

    old, _ = load_prices(market)
    ins = {t: (g["date"].to_numpy(), g["adj_close"].to_numpy(float), g["volume"].to_numpy(float))
           for t, g in old.sort_values("date").groupby("ticker", sort=False)}
    linked, _meta, _cal = load_linked(market)
    oos = {t: (g["date"].to_numpy(), g["close"].to_numpy(float), g["volume"].to_numpy(float))
           for t, g in linked.items()}
    return {"in": ins, "oos": oos}


# ---------------------------------------------------------------- 재무 (T까지 공시된 연간 보고서)
def price_ratios(row: dict, cap: float) -> ValuationBundle:
    """운영 valuation과 같은 식(연간 행)."""
    vb = V._bundle_from({"total_equity": row["total_equity"]}, cap, row["net_income"])
    bank = row["current_assets"] is None
    if row["op_income"] is not None and row["borrowings"] is not None and not bank:
        vb.earnings_yield = row["op_income"] / (cap + row["borrowings"])
    if row["revenue"] and row["revenue"] > 0:
        vb.psr = cap / row["revenue"]
    if row["op_cash_flow"] is not None and not bank:
        vb.cfo_yield = row["op_cash_flow"] / cap
    return vb


class Dart:
    OWNERS = ("ifrs-full_ProfitLossAttributableToOwnersOfParent", "ifrs_ProfitLossAttributableToOwnersOfParent",
              "ifrs-full_ProfitLoss", "ifrs_ProfitLoss")
    EPS = ("ifrs-full_BasicEarningsLossPerShare", "ifrs_BasicEarningsLossPerShare")

    def __init__(self):
        self.corp = json.loads((ROOT / "data" / "dart_corp_map.json").read_text(encoding="utf-8"))
        self.memo: dict = {}

    def report(self, corp: str, year: int):
        """(정규화한 행, (이 해 순이익 ÷ EPS, 이 보고서가 다시 적은 전년 순이익 ÷ 전년 EPS)) — 캐시만 읽는다."""
        k = (corp, year)
        if k not in self.memo:
            out = (None, None)
            for d in ("dart_cache", "wopt_dart_cache"):
                fp = EXP / d / f"{corp}_{year}.json"
                if fp.exists():
                    rep = json.loads(fp.read_text(encoding="utf-8"))
                    if rep:
                        inc = [x for x in rep if x["sj"] in ("IS", "CIS") and x.get("thstrm")]
                        eps = (next((x for x in inc if x["account_id"] in self.EPS), None)
                               or next((x for x in inc if "기본" in x["account"] and "주당" in x["account"]), None))
                        ni = next((x for i in self.OWNERS for x in inc if x["account_id"] == i), None)

                        def count(f):
                            a, b = (ni or {}).get(f), (eps or {}).get(f)
                            return a / b if a and b and abs(b) >= 10 and a / b > 0 else None
                        out = (F._row_from_report(rep, year, "11011"), (count("thstrm"), count("frmtrm")))
                    break
            self.memo[k] = out
        return self.memo[k]

    def shares(self, corp: str, year: int):
        """year년 보고서의 주식수를 수정주가와 같은 단위로. 되살리지 못하면 None."""
        n = (self.report(corp, year)[1] or (None,))[0]
        if not n:
            return None
        for y in range(year, 2025):
            was, (now, again) = (self.report(corp, y)[1] or (None, None))[0], self.report(corp, y + 1)[1] or (None, None)
            if was and now and again and not .77 < again / was < 1.3 and .7 < now / again < 1.43:
                n *= again / was                # 분할·병합: 다음 해 보고서가 전년 주식수를 고쳐 적었고, 그해 주식수도 그 단위다
        return n

    def bundle(self, ticker: str, T: pd.Timestamp, turnover: float, price: float):
        import dart_pit

        corp = self.corp.get(ticker)
        if not corp:
            return None, None
        y = dart_pit.fiscal_year_asof(T.strftime("%Y-%m-%d"))
        have = [z for z in (y, y - 1) if self.report(corp, z)[0]]
        if not have:
            return None, None
        rows = [self.report(corp, z)[0] for z in have]
        n = self.shares(corp, have[0]) if ticker.endswith("0") else None        # 우선주는 회사 시총이 아니다
        cap = n * price if n else None
        if cap and turnover == turnover and turnover > 0 and not 2e-5 <= turnover / cap <= 0.5:
            cap = None
        return F._signals_from_rows(rows, "KR"), price_ratios(rows[0], cap) if cap else None


class Edgar:
    """연간 사실표(sigcand_edgar_facts) + 당시 주식수 x 당시 주가. 시총 이상치 가드는 sigcand_fund_eval과 같다."""

    def __init__(self, tickers):
        import sigcand_fund_us as U

        self.U = U
        cmap = json.loads((EXP / "edgar_cache" / "_cik_map.json").read_text(encoding="utf-8"))
        self.cik = {t: cmap.get(t.upper()) for t in tickers}
        facts = pd.read_parquet(EXP / "sigcand_edgar_facts.parquet")
        facts = facts[facts["cik"].isin({c for c in self.cik.values() if c})]
        self.idx, self.cover, self.bs, self.wav, self.flt = U.build_index(facts)
        self.yahoo = json.loads((EXP / "sigcand_yahoo_US.json").read_text(encoding="utf-8"))

    def _row(self, fi, end: str, T: str, period: str) -> dict:
        g = lambda f: self.U.val_at(fi, f, end, T)                                       # noqa: E731
        cash, sti = g("cash"), g("st_inv")
        r = {"period": period, "revenue": g("revenue"), "op_income": g("op_income"), "net_income": g("net_income"),
             "gross_profit": g("gross_profit"), "op_cash_flow": g("cfo"), "interest_expense": g("interest_exp"),
             "total_assets": g("total_assets"), "total_equity": g("equity"), "current_assets": g("current_assets"),
             "current_liabilities": g("current_liab"), "borrowings": self.U.total_debt(g)[0],
             "cash": cash + (sti or 0.0) if cash is not None else None}
        r.update({f"{k}_ytd": r[k] for k in F._KR_YTD})
        return r

    def mcap(self, ticker: str, cik: str, T: str, turnover: float):
        U, y = self.U, self.yahoo.get(ticker)
        if not y or not y.get("m"):
            return None
        px, _ = U.raw_close(y, T)
        sh, _src, _basis = U.shares_asof(cik, T, self.cover, self.bs, self.wav, y["splits"])
        if not px or not sh or not 2e5 <= sh <= 3e10:
            return None
        cap = px * sh
        fl = max((x for x in self.flt.get(cik, []) if x[1] <= T), default=None)
        if turnover == turnover and turnover > 0 and not 2e-5 <= turnover / cap <= 0.5:
            return None
        if fl and 1e6 <= fl[2] <= 3e12 and not 0.01 <= cap / fl[2] <= 100:
            return None
        return cap

    def bundle(self, ticker: str, T: pd.Timestamp, turnover: float, price: float):
        cik, Ts = self.cik.get(ticker), T.strftime("%Y-%m-%d")
        fi = self.idx.get(cik) if cik else None
        if not fi:
            return None, None
        e0, e1 = self.U.pick_ends(fi, Ts)
        if e0 is None or (self.U._d(Ts) - self.U._d(e0)).days > self.U.STALE_FIN_DAYS:
            return None, None
        # 연간 값이라 결산월과 무관하게 12개월치로 다룬다(기간 표기만 12월로 맞춤)
        rows = [self._row(fi, e0, Ts, "2001-12-31")] + ([self._row(fi, e1, Ts, "2000-12-31")] if e1 else [])
        fb = F._signals_from_rows(rows, "KR")
        cap = self.mcap(ticker, cik, Ts, turnover)
        return fb, price_ratios(rows[0], cap) if cap else None


def main() -> int:
    market = sys.argv[1]
    p = panels(market)
    b = pd.read_parquet(EXP / f"sigcand_bench_{market}.parquet")
    benchmark.prime({market: pd.Series(b["close"].to_numpy(float), index=pd.to_datetime(b["date"]))})
    series = price_series(market)
    src = Dart() if market == "KR" else Edgar(p["ticker"].unique())
    keys = PRICE + FUND + VALUE
    recs, bad = [], 0
    for r in p.itertuples(index=False):
        s, i = series[r.sample].get(r.ticker), int(r.pos)
        rec: dict = {}
        if s is None or i >= len(s[0]) or pd.Timestamp(s[0][i]) > r.date:
            bad += 1
            recs.append(rec)
            continue
        lo = max(0, i - 299)
        idx, close, vol = pd.DatetimeIndex(s[0][lo:i + 1]), s[1][lo:i + 1], s[2][lo:i + 1]
        d = TickerData(ticker=r.ticker, market=market, name=r.ticker,
                       prices=pd.DataFrame({"close": close, "volume": vol}, index=idx))
        turn = float(np.nanmedian(close[-20:] * vol[-20:]))
        fb, vb = src.bundle(r.ticker, r.date, turn, float(close[-1]))
        d.fundamentals = fb or FundamentalsBundle(available=False)
        d.valuation = vb or ValuationBundle(available=False)
        for k in keys:
            o = fbase.get(k).apply(d)
            rec[f"_opt_{k}"] = o.score if o.available else np.nan
            rec[f"_raw_{k}"] = o.value if (o.available and o.value is not None) else np.nan
        recs.append(rec)
    out = pd.concat([p, pd.DataFrame(recs, index=p.index)], axis=1)
    out.to_parquet(EXP / f"options_panel_{market}.parquet", index=False)
    print(f"[{market}] {len(out)}행 · 시세 정렬 불일치 {bad}")
    cov = out[out["clean"]].groupby("sample")[[f"_opt_{k}" for k in keys]].agg(lambda s: round(float(s.notna().mean()), 2))
    print(cov.T.to_string())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
