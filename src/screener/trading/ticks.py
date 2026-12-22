"""Price tick (호가단위) rules — the canonical copy.

KR: the unified KRX tick table effective 2023-01-25 (KOSPI/KOSDAQ/KONEX share one
table). US: $0.01 at/above $1.00, $0.0001 below (Reg NMS Rule 612).

Decimal arithmetic throughout: float floor-division on prices like 81400/100 is
fine, but 0.29/0.01 is 28.999999999999996 — a silent off-by-one-tick on a sell.
The UI component (`screener/ui/bracket_chart`) carries the same table in JS; a
test pins the two together.
"""
from __future__ import annotations

from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP

# (exclusive upper bound, tick) — first row whose bound exceeds the price wins
KR_TICKS: tuple[tuple[int, int], ...] = (
    (2_000, 1),
    (5_000, 5),
    (20_000, 10),
    (50_000, 50),
    (200_000, 100),
    (500_000, 500),
)
KR_TICK_TOP = 1_000

US_TICK = Decimal("0.01")
US_TICK_SUB_DOLLAR = Decimal("0.0001")


def tick_size(market: str, price: float) -> float:
    """Tick that applies AT ``price`` (the band the price itself sits in)."""
    if price is None or not (price > 0):
        raise ValueError(f"price must be positive, got {price!r}")
    if market == "KR":
        for bound, tick in KR_TICKS:
            if price < bound:
                return float(tick)
        return float(KR_TICK_TOP)
    if market == "US":
        return float(US_TICK if price >= 1 else US_TICK_SUB_DOLLAR)
    raise ValueError(f"unknown market: {market!r}")


def _round(market: str, price: float, mode: str) -> float:
    if price is None or not (price > 0):
        raise ValueError(f"price must be positive, got {price!r}")
    p = Decimal(str(price))
    t = Decimal(str(tick_size(market, price)))
    q = (p / t).to_integral_value(rounding=mode) * t
    if mode == ROUND_CEILING or mode == ROUND_HALF_UP:
        # rounding up may cross into the next band, whose tick is coarser:
        # re-snap upward on the new band's grid so the result is always valid.
        t2 = Decimal(str(tick_size(market, float(q)))) if q > 0 else t
        if t2 != t:
            q = (q / t2).to_integral_value(rounding=ROUND_CEILING) * t2
    if q <= 0:  # a floor below the first tick — the smallest valid price
        q = t
    return float(q)


def round_down(market: str, price: float) -> float:
    """Largest valid price <= ``price`` (use for sell limits: more marketable)."""
    return _round(market, price, ROUND_FLOOR)


def round_up(market: str, price: float) -> float:
    """Smallest valid price >= ``price`` (use for buy limits)."""
    return _round(market, price, ROUND_CEILING)


def round_nearest(market: str, price: float) -> float:
    """Nearest valid price (use for user-entered levels)."""
    return _round(market, price, ROUND_HALF_UP)


def is_valid(market: str, price: float) -> bool:
    try:
        return abs(round_nearest(market, price) - price) < 1e-9
    except ValueError:
        return False


def decimals(market: str, price: float) -> int:
    """Display/serialization precision for a price in this market."""
    if market == "KR":
        return 0
    return 2 if price >= 1 else 4


def fmt_price(market: str, price) -> str:
    if price is None:
        return "—"
    if market == "KR":
        return f"{price:,.0f}원"
    return f"${price:,.{decimals('US', price)}f}"
