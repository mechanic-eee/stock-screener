"""Fetch daily OHLCV with retries, caching to SQLite.

KR via pykrx (adjusted), US via yfinance (keeps Adj Close). Internally we store
open/high/low/close/adj_close/volume; the cache returns a screening frame whose
`close` is the adjusted close. Robustness (retries, backoff, optional sleep) is
ported from the predecessor project's chunk fetchers.
"""
from __future__ import annotations

import logging
import math
import time
from datetime import datetime, timedelta
from typing import Optional

import pandas as pd

from . import cache

log = logging.getLogger(__name__)


def _fetch_kr(ticker: str, years: int) -> Optional[pd.DataFrame]:
    # FinanceDataReader returns adjusted prices; no KRX login needed.
    import FinanceDataReader as fdr

    start = (datetime.now() - timedelta(days=years * 365 + 30)).strftime("%Y-%m-%d")
    raw = fdr.DataReader(ticker, start)
    if raw is None or raw.empty:
        return None
    raw = raw.rename(columns={"Open": "open", "High": "high", "Low": "low",
                              "Close": "close", "Volume": "volume"})
    raw["adj_close"] = raw["close"]  # FDR Close is already adjusted
    raw.index = pd.to_datetime(raw.index)
    return raw[["open", "high", "low", "close", "adj_close", "volume"]]


_PRICE = ["open", "high", "low", "close", "adj_close"]


def adjust_for_dividends(close: pd.Series, dividends: pd.Series) -> pd.Series:
    """Close with every later dividend taken out (Yahoo's own formula): each ex-date scales all
    earlier bars by 1 - dividend / previous close."""
    paid = dividends.reindex(close.index).fillna(0.0) / close.where(close > 0).ffill().shift(1)
    keep = (1.0 - paid.fillna(0.0)).clip(lower=0.0)
    return close * keep[::-1].cumprod()[::-1].shift(-1).fillna(1.0)


def repair_splits(df: pd.DataFrame, splits: pd.Series,
                  dividends: Optional[pd.Series] = None) -> tuple[pd.DataFrame, list[str]]:
    """Put bars from before a split into today's share unit where the source has not done so.

    Yahoo sometimes lists a split without restating the older prices: Embraer's 4-for-1 of
    2026-11-16 left 78.73 then 18.90, which the screen read as a 76% crash. `splits` holds new
    shares per old share by date (0 = none). Returns the frame and one note per repair.

    A break is a bar that opens AND closes near 1/ratio of the previous close (a real move on the
    day is allowed for, more for ratios nothing else produces) and stays there: the level of the
    bars around it shifts too, or a single bad bar would do (APRE 2023-02-13). It is looked for on
    the listed date, the two bars after it, and the first bar of that year, because Yahoo also
    restates the current year only (7 of 379 names with splits, all broken at 2026-01-02).
    No break = already adjusted = left alone. Dividends do get restated, so the adjusted close of
    such a stock is off as well (NFE: 150 a share taken off a price of 36, below zero) and is
    rebuilt after a repair."""
    df = df.sort_index()
    notes: list[str] = []
    for day, ratio in sorted((pd.Timestamp(d), float(r)) for d, r in splits.items() if r and r > 0):
        if 0.7 < ratio < 1.4:
            continue                    # spin-off adjustments and stock dividends: too close to a normal day
        px = df[df["close"].gt(0) & df["open"].gt(0)]
        close, size = px["close"], abs(math.log(ratio))

        def broken(k: int) -> bool:
            if not 0 < k < len(px):
                return False
            def off(now, before):       # 0 = moved by exactly 1/ratio
                return abs(math.log(now / before * ratio))
            near = min(0.5, 0.25 * size)
            return (off(px["open"].iloc[k], close.iloc[k - 1]) < near and off(close.iloc[k], close.iloc[k - 1]) < near
                    and off(close.iloc[k:k + 5].median(), close.iloc[max(0, k - 5):k].median()) < size / 2)

        i = px.index.searchsorted(day)
        at = next((k for k in (i, i + 1, i + 2, px.index.searchsorted(pd.Timestamp(day.year, 1, 1))) if broken(k)), None)
        if at is not None:
            old = df.index < px.index[at]
            df = df.astype({c: float for c in (*_PRICE, "volume")})
            df.loc[old, _PRICE] /= ratio
            df.loc[old, "volume"] *= ratio
            notes.append(f"split {day:%Y-%m-%d} x{ratio:g}: bars before {px.index[at]:%Y-%m-%d} rescaled")
    if notes and dividends is not None:
        df["adj_close"] = adjust_for_dividends(df["close"], dividends)
    return df, notes


def _fetch_us(ticker: str, years: int) -> Optional[pd.DataFrame]:
    import yfinance as yf

    end = datetime.now()
    start = end - timedelta(days=years * 365 + 30)
    yt = yf.Ticker(ticker)
    raw = yt.history(start=start, end=end, auto_adjust=False, raise_errors=False)
    if raw is None or raw.empty:
        return None
    raw = raw.rename(columns={"Open": "open", "High": "high", "Low": "low",
                              "Close": "close", "Adj Close": "adj_close", "Volume": "volume"})
    if "adj_close" not in raw.columns:
        raw["adj_close"] = raw["close"]
    raw.index = pd.to_datetime(raw.index).tz_localize(None)
    raw = raw[~raw.index.duplicated(keep="last")]
    if "Stock Splits" in raw.columns:
        try:
            cache.save_splits(ticker, raw["Stock Splits"])
        except Exception as e:  # noqa: BLE001 — valuation metadata, prices matter more
            log.warning("split save failed US/%s: %s", ticker, e)
        try:
            raw, notes = repair_splits(raw, raw["Stock Splits"], raw.get("Dividends"))
            for n in notes:
                log.warning("US/%s %s", ticker, n)
        except Exception as e:  # noqa: BLE001 — prices as the source sent them beat no prices
            log.warning("split repair failed US/%s: %s", ticker, e)
    return raw[["open", "high", "low", "close", "adj_close", "volume"]]


def _fetch(market: str, ticker: str, years: int, max_retries: int = 3) -> Optional[pd.DataFrame]:
    last_err = None
    for attempt in range(max_retries):
        try:
            df = _fetch_kr(ticker, years) if market == "KR" else _fetch_us(ticker, years)
            if df is None or df.empty:
                return None
            return df.sort_index()[~df.sort_index().index.duplicated(keep="last")]
        except Exception as e:  # noqa: BLE001
            last_err = e
            if attempt < max_retries - 1:
                time.sleep(2 ** attempt)
    log.warning("fetch failed %s/%s: %s", market, ticker, last_err)
    return None


def get_prices(
    market: str,
    ticker: str,
    years: int = 5,
    max_age_days: float = 1.0,
    use_cache: bool = True,
    sleep_between: float = 0.0,
) -> Optional[pd.DataFrame]:
    """Return a screening frame (index=date; open/high/low/close[=adj]/volume)."""
    if use_cache:
        cached = cache.load_prices(market, ticker, max_age_days)
        if cached is not None:
            return cached
    df = _fetch(market, ticker, years)
    if sleep_between:
        time.sleep(sleep_between)
    if df is None or df.empty:
        return None
    # adj_close is NOT NULL in the DB: fill from close, then drop rows still empty
    df = df.copy()
    df["adj_close"] = df["adj_close"].fillna(df["close"])
    df = df.dropna(subset=["adj_close"])
    if df.empty:
        return None
    try:
        cache.save_prices(market, ticker, df)
    except Exception as e:  # noqa: BLE001 — one bad ticker must not kill the scan
        log.warning("cache save failed %s/%s: %s", market, ticker, e)
    # canonical screening shape: adjusted close, O/H/L scaled to match
    return cache.screen_frame(df)
