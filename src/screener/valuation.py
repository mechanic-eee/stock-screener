"""Valuation / quality multiples — is the fallen stock actually *cheap*?

A −60% drawdown isn't the same as cheap: a former bubble can still be expensive,
while a solid business below book is a bargain. This adds the valuation
dimension (PER, PBR, ROE, dividend yield) the screen otherwise lacks.

US: yfinance `.info` (trailing PE, price/book, ROE, dividend yield).
KR: computed from market cap (tickers table) + DART equity/net-income (reuses
the fundamentals cache). KR net income is the year to date scaled to 12 months —
a screening estimate, not audited TTM.

Missing data -> unavailable bundle -> neutral 50 (fail-soft).
"""
from __future__ import annotations

import logging
import re
import time
from typing import Optional

from . import fundamentals as fundamentals_mod
from .data import cache
from .data import db as db_mod
from .models import ValuationBundle

log = logging.getLogger(__name__)

# Per-process cache of precomputed bundles, keyed by ticker. The hosted app can't
# fetch yfinance `.info` / DART live (blocked/rate-limited), so the daily scan
# bakes valuation bundles into a sidecar and the app primes them here — then
# get_valuation() returns the cached bundle with no network call.
_primed: dict[str, ValuationBundle] = {}

# US names Yahoo turned away in this process: ticker -> time.monotonic(). In four of five nights a burst
# of refusals met the few seconds in which the scan asks for these, and some 100 names lost PER and PBR.
refused: dict[str, float] = {}


def prime(mapping: dict[str, ValuationBundle]) -> None:
    """Seed the per-process valuation cache from a precomputed source (snapshot)."""
    for ticker, vb in mapping.items():
        if vb is not None:
            _primed[str(ticker)] = vb


def _failed(what: str, ticker: str, e: Exception) -> None:
    log.warning("%s failed US/%s: %s", what, ticker, e)
    if "Too Many Requests" in str(e):
        refused[ticker] = time.monotonic()


def _us_valuation_info(ticker: str) -> ValuationBundle:
    """Richest US source (PER/PBR/ROE + dividend), but Yahoo blocks `.info` from
    datacenter IPs (GitHub Actions), so it's the fallback, not the primary path."""
    import yfinance as yf

    try:
        info = yf.Ticker(ticker).info
    except Exception as e:  # noqa: BLE001 — fail-soft
        _failed("valuation .info", ticker, e)
        return ValuationBundle(available=False)
    per = info.get("trailingPE")
    pbr = info.get("priceToBook")
    roe = info.get("returnOnEquity")          # already a fraction
    dy = info.get("dividendYield")            # yfinance returns this in percent
    if all(v is None for v in (per, pbr, roe, dy)):
        return ValuationBundle(available=False)
    return ValuationBundle(
        available=True,
        per=float(per) if per else None,
        pbr=float(pbr) if pbr else None,
        roe=float(roe) if roe is not None else None,
        dividend_yield=(float(dy) / 100.0) if dy else None,
    )


def _listing(ticker: str) -> tuple[str, Optional[float]]:
    """(name, market cap) from the universe table; the cap is filled for KR only."""
    conn = db_mod.get_connection()
    try:
        r = conn.execute("SELECT name, market_cap FROM tickers WHERE ticker=?", (ticker,)).fetchone()
        return (r[0] or "", float(r[1]) if r[1] else None) if r else ("", None)
    finally:
        conn.close()


def _market_cap(ticker: str) -> Optional[float]:
    return _listing(ticker)[1]


def _cap_comparable(market: str, ticker: str, currency: Optional[str]) -> bool:
    """May the market cap be divided by the statements at all?

    KR preferred shares (code not ending in 0) carry only their own class's cap. US listings of
    foreign companies report in another currency, and a depositary share can stand for several
    ordinary shares, so price x ordinary shares is not the company's value unless the name says
    one share per unit. Unknown currency (rows cached before 2026-12) counts as local."""
    if market == "KR":
        return ticker.endswith("0") and currency in (None, "KRW")
    if currency not in (None, "USD"):
        return False
    name = _listing(ticker)[0].lower()
    return "deposit" not in name or bool(re.search(r"represent\w*\s+(one|1)\b", name))


def _split_since_report(ticker: str, raw: dict) -> bool:
    """Was the stock split after the balance sheet its share count comes from?

    Yahoo restates the price history on the day of a split, the share count only with the next
    report: for weeks an 8-for-1 split makes a company look eight times cheaper (SNDK, 2026-11).
    Multiplying by the ratio would repair that case but break depositary shares, whose change of
    unit is listed the same way (EMBJ), so the multiples wait for the next report instead.
    Ratios near 1 are spin-off price adjustments. A count that already moved by the ratio against
    the quarter before comes from a report written after the split."""
    f = 1.0
    for day, ratio in cache.load_splits(ticker):
        if day > str(raw["shares_period"]) and not 0.7 < ratio < 1.4:
            f *= ratio
    before = raw.get("shares_before")
    return f != 1.0 and not (before and abs(raw["shares"] / before / f - 1) < 0.3)


def _with_price_ratios(bundle: ValuationBundle, market: str, ticker: str,
                       market_cap: Optional[float]) -> ValuationBundle:
    """Add EBIT/EV, P/S and cash-flow yield (optional indicators, docs/월가-지표-옵션-2026-12-23.md).

    Skipped while the reporting currency is unknown: a wrong multiple is worse than none."""
    a = fundamentals_mod.annual_figures(ticker, market) if market_cap else {}
    if not a or not a["currency"]:
        return bundle
    if a["ebit"] is not None and a["borrowings"] is not None and not a["banklike"]:
        bundle.earnings_yield = a["ebit"] / (market_cap + a["borrowings"])
    if a["revenue"] and a["revenue"] > 0:
        bundle.psr = market_cap / a["revenue"]
    if a["cfo"] is not None and not a["banklike"]:
        bundle.cfo_yield = a["cfo"] / market_cap
    return bundle


def _fast_info_market_cap(ticker: str) -> Optional[float]:
    """Market cap via yfinance fast_info — the quote (v8) endpoint, same family
    as the price download that works fine on datacenter IPs (unlike `.info`)."""
    import yfinance as yf

    try:
        fi = yf.Ticker(ticker).fast_info
        # FastInfo: attribute access is snake_case (.market_cap); its .get() uses
        # camelCase ("marketCap"). Use the attribute to avoid that mismatch.
        mc = getattr(fi, "market_cap", None)
        return float(mc) if mc else None
    except Exception as e:  # noqa: BLE001 — fail-soft
        _failed("fast_info market cap", ticker, e)
        return None


def _raw(market: str, ticker: str) -> Optional[dict]:
    """Latest cached fundamentals (ensuring a fetch first). For US, a cache row
    predating the `shares` column (NULL shares) is refreshed once so the
    price-based market cap can be computed."""
    fundamentals_mod.get_fundamentals(market, ticker)  # ensure cached
    raw = fundamentals_mod.latest_raw(ticker)
    # a stamped row already asked for the share count: absent there means absent at the source
    if market == "US" and raw is not None and raw.get("shares") is None and not raw.get("lines_at"):
        fundamentals_mod.get_fundamentals(market, ticker, use_cache=False)
        raw = fundamentals_mod.latest_raw(ticker)
    return raw


def _bundle_from(raw: Optional[dict], market_cap: Optional[float],
                 ni_annual: Optional[float]) -> ValuationBundle:
    """PER/PBR/ROE from market cap, the latest cached equity and an ANNUAL net income
    (fundamentals.annual_net_income). ROE needs no market cap, so it's available even
    when the cap is missing. Dividend yield is unavailable on this path."""
    if not raw or not raw.get("total_equity"):
        return ValuationBundle(available=False)

    equity = float(raw["total_equity"])
    pbr = market_cap / equity if (market_cap and equity > 0) else None
    per = market_cap / ni_annual if (market_cap and ni_annual and ni_annual > 0) else None
    roe = ni_annual / equity if (ni_annual is not None and equity > 0) else None
    if all(v is None for v in (per, pbr, roe)):
        return ValuationBundle(available=False)
    return ValuationBundle(available=True, per=per, pbr=pbr, roe=roe, dividend_yield=None)


def _kr_valuation(ticker: str) -> ValuationBundle:
    raw, cap = _raw("KR", ticker), _market_cap(ticker)
    if raw and not _cap_comparable("KR", ticker, raw.get("currency")):
        cap = None
    bundle = _bundle_from(raw, cap, ni_annual=fundamentals_mod.annual_net_income(ticker, "KR"))
    return _with_price_ratios(bundle, "KR", ticker, cap)


def _us_valuation(ticker: str, last_price: Optional[float] = None) -> ValuationBundle:
    # Yahoo blocks .info AND fast_info from datacenter IPs (GitHub Actions), so
    # derive the market cap from the snapshot price x balance-sheet shares (both
    # from endpoints that work there). fast_info / .info are local-only fallbacks.
    raw = _raw("US", ticker)
    market_cap = None
    if raw and last_price and raw.get("shares") and not _split_since_report(ticker, raw):
        market_cap = float(last_price) * float(raw["shares"])
    if market_cap is None:
        market_cap = _fast_info_market_cap(ticker)
    if raw and not _cap_comparable("US", ticker, raw.get("currency")):
        market_cap = None       # PER/PBR/PSR would mix currencies or share units; ROE is unaffected
    bundle = _bundle_from(raw, market_cap,
                          ni_annual=fundamentals_mod.annual_net_income(ticker, "US"))
    if bundle.available:
        return _with_price_ratios(bundle, "US", ticker, market_cap)
    return _us_valuation_info(ticker)


OFFLINE = False


def set_offline(flag: bool = True) -> None:
    global OFFLINE
    OFFLINE = bool(flag)


def get_valuation(market: str, ticker: str, last_price: Optional[float] = None) -> ValuationBundle:
    """Valuation multiples for a ticker; available=False -> treat as neutral.

    `last_price` (latest close) lets US valuation compute market cap as
    price x shares when `.info`/`fast_info` are blocked (the hosted/Actions case).
    """
    cached = _primed.get(ticker)
    if cached is not None:
        return cached
    if OFFLINE:
        return ValuationBundle(available=False)   # 네트워크 금지(감시 경로, 2026-09-08)
    try:
        return _us_valuation(ticker, last_price) if market == "US" else _kr_valuation(ticker)
    except Exception as e:  # noqa: BLE001 — never kill the scan
        log.warning("valuation failed %s/%s: %s", market, ticker, e)
        return ValuationBundle(available=False)
