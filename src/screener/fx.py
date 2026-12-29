"""USD/KRW: the current rate for display and risk totals, and past rates for the tax ledger.

The rate used to be a constant typed into holdings.json (1,460) and drifted 9% away
from the market by December 2026. Uses the same cached price path as everything else;
any problem falls back to the caller's rate.

Past rates (`History`): the rate for a day is the last market close strictly BEFORE that day.
The official base rate of day D is worked out from the previous business day's trading
(Foreign Exchange Transactions Regulation, art. 1-2), so the close of D itself is the wrong
day. A market close is still not the official base rate; fx_rates.json next to the ledger
({"YYYY-MM-DD": rate}) lets the user type official rates, and those win. docs/세금-원장.md §3.
"""
from __future__ import annotations

import json
from bisect import bisect_left
from datetime import date, timedelta
from pathlib import Path
from typing import Callable, Iterable, Optional

FX_FILE = "fx_rates.json"
MAX_GAP_DAYS = 7        # an older close than this is a hole in the data, not the day's rate


def sane(v) -> Optional[float]:
    """The rate as a float, or None: a wrong symbol or unit must not rescale the account."""
    try:
        f = None if v is None or isinstance(v, bool) else float(str(v).replace(",", ""))     # "1,449.5" typed by hand
    except (TypeError, ValueError):
        return None
    return f if f is not None and 500 < f < 5000 else None


def usdkrw(fallback: float = 1460.0) -> float:
    try:
        from .data import prices

        df = prices.get_prices("US", "KRW=X", years=1, max_age_days=0.5)
        v = sane(df["close"].iloc[-1])
        if v is not None:
            return v
    except Exception:  # noqa: BLE001 — a missing rate is not worth failing a report
        pass
    return fallback


def market_closes(years: int = 3, *, get: Optional[Callable] = None, today: Optional[date] = None) -> list[tuple[date, float]]:
    """Daily closes, oldest first, through the cached price path. Never raises: [] on any problem.

    usdkrw() keeps the cache fresh with one year of bars, so a fresh cache may not reach back
    `years`; then the whole range is downloaded once (the cache keeps the older bars afterwards)."""
    try:
        if get is None:
            from .data import prices

            get = prices.get_prices
        df = get("US", "KRW=X", years=years, max_age_days=0.5)
        want = (today or date.today()) - timedelta(days=years * 365 - 45)
        if df is None or df.empty or df.index[0].date() > want:
            full = get("US", "KRW=X", years=years, use_cache=False)
            if full is not None and not full.empty:
                df = full
        return [(ts.date(), r) for ts, r in ((ts, sane(v)) for ts, v in df["close"].items()) if r is not None]
    except Exception:  # noqa: BLE001 — the ledger then marks every row as "no rate"
        return []


def read_overrides(path) -> dict[date, float]:
    """fx_rates.json: {"YYYY-MM-DD": rate}. Never raises; entries that are not a date and a sane rate are skipped."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    out: dict[date, float] = {}
    for k, v in (data.items() if isinstance(data, dict) else ()):
        try:
            d = date.fromisoformat(str(k).strip())
        except ValueError:
            continue
        if sane(v) is not None:
            out[d] = sane(v)
    return out


class History:
    """Past rates. `on(day)` is the rate to use for `day`, or None when it is not known.

    `asof` (today) keeps a day in the future from borrowing an older close: its rate does not exist yet."""

    def __init__(self, closes: Iterable[tuple[date, float]] = (), overrides: Optional[dict] = None,
                 asof: Optional[date] = None):
        points = sorted((d, r) for d, r in ((d, sane(v)) for d, v in closes) if r is not None)
        self._days, self._rates = [d for d, _ in points], [r for _, r in points]
        self.overrides, self.asof = dict(overrides or {}), asof

    def on(self, day: date) -> Optional[float]:
        if day in self.overrides:
            return self.overrides[day]
        if self.asof is not None and day > self.asof:
            return None
        i = bisect_left(self._days, day)        # _days[i - 1] is the last close before `day`
        if i == 0 or (day - self._days[i - 1]).days > MAX_GAP_DAYS:
            return None
        return self._rates[i - 1]

    @property
    def latest(self) -> Optional[float]:
        return self._rates[-1] if self._rates else None


def history(folder=None, *, closes: Optional[Iterable] = None, asof: Optional[date] = None, years: int = 3) -> History:
    """Rates for the ledger in `folder`: its fx_rates.json, if there is one, wins over market data.
    Pass `closes` to keep it off the network."""
    return History(market_closes(years, today=asof) if closes is None else closes,
                   read_overrides(Path(folder) / FX_FILE) if folder is not None else None, asof)
