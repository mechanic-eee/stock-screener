"""Fetch daily OHLCV with retries, caching to SQLite.

KR via Naver's daily chart page (adjusted; an index via FinanceDataReader, and via that page when the
library gets nothing), US via yfinance (keeps
Adj Close). Internally we store
open/high/low/close/adj_close/volume; the cache returns a screening frame whose
`close` is the adjusted close. Robustness (retries, backoff, optional sleep) is
ported from the predecessor project's chunk fetchers.
"""
from __future__ import annotations

import logging
import math
import re
import time
from datetime import datetime
from typing import Optional

import pandas as pd

from . import cache

log = logging.getLogger(__name__)

# Downloads that failed for good in this process: (market, ticker) -> time.monotonic(). Yahoo turns
# everything away for about 90 seconds every few minutes, which cost 24 to 139 US names a night
# (2026-12); engine.build_candidates asks for these again.
failed: dict[tuple[str, str], float] = {}
REFUSAL_SECONDS = 95.0      # a burst of refusals lasted 75-88 s


def wait_out_refusals(last: float) -> None:
    """Sleep until a burst of refusals, last seen at `last` (time.monotonic()), is over."""
    time.sleep(max(0.0, REFUSAL_SECONDS - (time.monotonic() - last)))


def _first_day(years: int) -> pd.Timestamp:
    return pd.Timestamp.now().normalize() - pd.Timedelta(days=years * 365 + 30)


class Refused(Exception):
    """The source turned the request away (HTTP 4xx). Asking again at once does not help, so _fetch
    does not retry it; the name goes into `failed` and the nightly scan asks once more later."""


# Korean stocks: Naver's daily chart page, the one FinanceDataReader reads (adjusted prices, no login).
# We ask it ourselves because FinanceDataReader (0.9.202) always asks for 6,000 bars and the page began
# answering 403 to anything over 3,000 (2026-12-31; measured 2027-01-01: 3,000 answered, 3,200 refused,
# with or without a browser User-Agent). FinanceDataReader turned that into an empty table and the words
# '"005930" invalid symbol or has no data', so every Korean price came back as "no data": the 21:00
# check reported 가격조회 실패 for every Korean holding and a scan would have found no Korean names.
KR_DAILY_URL = "https://fchart.stock.naver.com/sise.nhn"
KR_MAX_BARS = 3000          # about 12 years; a longer request gets the newest 3,000
_KR_STOCK = re.compile(r"\d{4}[0-9A-HJ-NP-TV-Z][0-9KLMN]$")    # FinanceDataReader's own test for a stock code
_KR_ITEM = re.compile(r'<item data="([^"]*)"')


def kr_bars_needed(first: pd.Timestamp, today: Optional[pd.Timestamp] = None) -> int:
    """How many daily bars reach back to `first`: every weekday since then and a margin (holidays only
    make the real number smaller), at most KR_MAX_BARS."""
    today = today if today is not None else pd.Timestamp.now().normalize()
    days = max(0, (today - first).days)
    return min(KR_MAX_BARS, math.ceil(days * 5 / 7) + 10)


def _kr_daily(ticker: str, first: pd.Timestamp) -> Optional[pd.DataFrame]:
    """Daily bars of one Korean stock from `first` on (Open/High/Low/Close/Volume, as FinanceDataReader
    names them), or None when the page has no bars for that code."""
    import requests

    r = requests.get(KR_DAILY_URL, timeout=20,
                     params={"timeframe": "day", "count": kr_bars_needed(first), "requestType": 0, "symbol": ticker})
    if 400 <= r.status_code < 500:
        raise Refused(f"the Korean price page answered {r.status_code}")
    r.raise_for_status()
    rows = [m.split("|") for m in _KR_ITEM.findall(r.text)]
    rows = [x for x in rows if len(x) == 6]
    if not rows:
        return None
    df = pd.DataFrame(rows, columns=["Date", "Open", "High", "Low", "Close", "Volume"])
    df["Date"] = pd.to_datetime(df["Date"], format="%Y%m%d")
    df = df.set_index("Date").apply(pd.to_numeric, errors="coerce").sort_index()
    return df.loc[first:]


# The KOSPI index: FinanceDataReader reads it from the exchange (KRX), and the exchange can turn a whole
# address away for a day. The cloud scan of 2027-01-01 got "KRX has temporarily restricted access from
# this IP", so that day's published index file had no Korean index and the hosted app had nothing to
# compare Korean names with (relative strength, beta, trend template, the market badge). The chart page
# has the same index under its own name: 506 of 506 closes equal, 2024-12-02 to 2026-12-30. Its volume
# column is in the page's own unit; of an index only the close is used.
_KR_INDEX_ON_PAGE = {"KS11": "KOSPI"}


def _kr_other(ticker: str, first: pd.Timestamp) -> Optional[pd.DataFrame]:
    """An index (KS11) or anything else that is not a stock code: FinanceDataReader, which reads those
    somewhere else. When that fails or comes back empty for an index the chart page has, the page."""
    on_page = _KR_INDEX_ON_PAGE.get(ticker.upper())
    why = None
    try:
        import FinanceDataReader as fdr

        raw = fdr.DataReader(ticker, first.strftime("%Y-%m-%d"))
        if raw is None or raw.empty:
            why = "no bars"
    except Exception as e:  # noqa: BLE001 — whatever the library raises, the page is asked next
        if on_page is None:
            raise
        raw, why = None, str(e)[:120]
    if on_page and why:
        log.warning("KR/%s: FinanceDataReader gave nothing (%s); asking the chart page for %s", ticker, why, on_page)
        raw = _kr_daily(on_page, first)
    return raw


def _fetch_kr(ticker: str, years: int) -> Optional[pd.DataFrame]:
    first = _first_day(years)
    if _KR_STOCK.match(ticker.upper()):
        raw = _kr_daily(ticker.upper(), first)
    else:
        raw = _kr_other(ticker, first)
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


def fill_last_close(raw: pd.DataFrame, header: dict) -> pd.DataFrame:
    """Give the newest day its close when Yahoo sent the day without one.

    For hours after the US close the daily row can hold open, high, low and volume but an empty
    close, while the header of the same answer already has the official price. On 2026-12-22 that
    was 1,247 of 1,253 US names; the row was dropped and the list was ranked on the day before.
    Only the newest row is filled, only when the header's last trade is from that very day, and only
    with a price inside the day's range."""
    if raw.empty or pd.notna(raw["Close"].iloc[-1]):
        return raw
    price, when, day = header.get("regularMarketPrice"), header.get("regularMarketTime"), raw.index[-1]
    if not price or when is None:
        return raw
    # a number up to yfinance 1.3, a Timestamp in 1.9
    when = pd.Timestamp(when, unit="s", tz="UTC") if isinstance(when, (int, float)) else pd.Timestamp(when)
    in_range = raw["Low"].iloc[-1] - 0.01 <= price <= raw["High"].iloc[-1] + 0.01
    if when.tz_convert(day.tz).date() != day.date() or not in_range:
        return raw
    raw = raw.copy()
    raw.loc[day, [c for c in ("Close", "Adj Close") if c in raw.columns]] = float(price)
    return raw


def _fetch_us(ticker: str, years: int) -> Optional[pd.DataFrame]:
    import yfinance as yf

    yt = yf.Ticker(ticker)
    raw = yt.history(start=_first_day(years), end=datetime.now(), auto_adjust=False, raise_errors=False)
    if raw is None or raw.empty:
        return None
    try:    # the header is read where yfinance keeps it: its public accessor sends another request
        raw = fill_last_close(raw, getattr(getattr(yt, "_price_history", None), "_history_metadata", None) or {})
    except Exception as e:  # noqa: BLE001 — without it the empty row is dropped below, as before
        log.warning("last close fill failed US/%s: %s", ticker, e)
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
            failed.pop((market, ticker), None)
            if df is None or df.empty:
                return None
            return df.sort_index()[~df.sort_index().index.duplicated(keep="last")]
        except Refused as e:
            last_err = e
            break
        except Exception as e:  # noqa: BLE001
            last_err = e
            if attempt < max_retries - 1:
                time.sleep(2 ** attempt)
    log.warning("fetch failed %s/%s: %s", market, ticker, last_err)
    failed[(market, ticker)] = time.monotonic()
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
            # the table keeps bars older than a download has; with them the "5-year high" of a rerun
            # reached further back (2026-12-23: 37 KR scores moved, one name passed at -54% instead of -48%)
            return cached[cached.index >= _first_day(years)]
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
