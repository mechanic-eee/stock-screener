"""Current USD/KRW for display and risk totals.

The rate used to be a constant typed into holdings.json (1,460) and drifted 9% away
from the market by December 2026. Uses the same cached price path as everything else;
any problem falls back to the caller's rate.
"""
from __future__ import annotations


def usdkrw(fallback: float = 1460.0) -> float:
    try:
        from .data import prices

        df = prices.get_prices("US", "KRW=X", years=1, max_age_days=0.5)
        v = float(df["close"].iloc[-1])
        if 500 < v < 5000:              # a wrong symbol or unit must not rescale the account
            return v
    except Exception:  # noqa: BLE001 — a missing rate is not worth failing a report
        pass
    return fallback
