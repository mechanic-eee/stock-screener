"""Market benchmark price series, for relative-strength comparison.

Reuses the price fetch+SQLite cache (the index is fetched like any ticker:
US=^GSPC or ^SPX via yfinance, KR=KS11 via FinanceDataReader) and memoizes per process,
so a whole scan compares against one benchmark fetched once.
"""
from __future__ import annotations

import logging
from typing import Optional

import pandas as pd

from .data import prices as prices_mod

log = logging.getLogger(__name__)

# S&P 500, KOSPI. Yahoo lists the S&P 500 under two symbols with identical closes, and can take the
# newest day back from one of them: on 2026-12-23 ^GSPC had the 22nd at 03:20 UTC and not at 04:33.
_BENCH = {"US": ("^GSPC", "^SPX"), "KR": ("KS11",)}
_cache: dict[str, Optional[pd.Series]] = {}


def index_prices(market: str, **kw) -> Optional[pd.DataFrame]:
    """The market's index from whichever of its symbols has the newer last day (get_prices options)."""
    got = [prices_mod.get_prices(market, sym, **kw) for sym in _BENCH.get(market, ())]
    got = [df for df in got if df is not None and not df.empty]
    return max(got, key=lambda df: df.index.max()) if got else None     # the first symbol wins a tie


def prime(mapping: dict[str, Optional[pd.Series]]) -> None:
    """Seed the per-process cache from a precomputed source (e.g. the snapshot).

    The hosted app can't reliably fetch ^GSPC/KS11 live (rate-limited/blocked),
    so the daily scan bakes the benchmark series into the snapshot and the app
    primes them here — get_benchmark() then returns the cached series without
    any network call, and the relative-strength filter actually works.
    """
    for market, series in mapping.items():
        if series is not None and not series.empty:
            s = series.dropna()
            s.index = pd.to_datetime(s.index)
            _cache[market] = s


def peek(market: str) -> Optional[pd.Series]:
    """Cached/primed-only lookup — never triggers a live fetch.

    The app's header renders on every rerun; on the hosted app a cache miss in
    get_benchmark() would block first paint on a (datacenter-blocked) network
    call. The regime badge therefore only ever *peeks*.
    """
    return _cache.get(market)


def get_benchmark(market: str, years: int = 2, max_age_days: float = 1.0) -> Optional[pd.Series]:
    """Benchmark close series for a market (date-indexed), or None if unavailable.

    The nightly scan passes its own, shorter `max_age_days`: a run that starts a little earlier than
    the day before would otherwise reuse yesterday's index and measure freshness against it."""
    if market in _cache:
        return _cache[market]
    series: Optional[pd.Series] = None
    try:
        df = index_prices(market, years=years, max_age_days=max_age_days)
        if df is not None:
            s = df["close"].dropna()
            s.index = pd.to_datetime(s.index)
            series = s
    except Exception as e:  # noqa: BLE001 — fail-soft to neutral RS
        log.warning("benchmark fetch failed %s: %s", market, e)
    _cache[market] = series
    return series
