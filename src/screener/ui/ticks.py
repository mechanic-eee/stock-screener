"""UI-side price helpers — a thin layer over ``screener.trading.ticks``.

The tick rules live there and only there; this module re-exports them and adds
the one thing a UI needs on top: moving a price by N ticks (keyboard arrows).
"""
from __future__ import annotations

from screener.trading.ticks import (  # noqa: F401  (re-export)
    KR_TICK_TOP, KR_TICKS, US_TICK, US_TICK_SUB_DOLLAR,
    decimals, fmt_price, is_valid, round_down, round_nearest, round_up, tick_size,
)

__all__ = ["KR_TICKS", "KR_TICK_TOP", "US_TICK", "US_TICK_SUB_DOLLAR", "decimals",
           "fmt_price", "is_valid", "round_down", "round_nearest", "round_up",
           "tick_size", "step"]


def step(market: str, price: float, n: int) -> float:
    """``price`` moved by ``n`` ticks (negative = down), re-reading the tick at every
    band boundary. Never goes below the smallest valid price."""
    p = round_nearest(market, price)
    for _ in range(abs(int(n))):
        if n > 0:
            # nearest, not up: 0.0003 + 0.0001 is a hair above 0.0004 in binary
            p = round_nearest(market, p + tick_size(market, p))
        else:
            # just under p: at a boundary (2,000원) the LOWER band's tick applies
            p = round_down(market, p * (1 - 1e-9))
    return p
