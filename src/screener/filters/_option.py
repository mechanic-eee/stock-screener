"""Shared pieces of the optional Wall Street indicators (registry weight 0).

Definitions and curves: scoring.OPTION_CURVES and docs/월가-지표-옵션-2026-12-23.md. The app gives
a ticked indicator a suggested weight (evidence.suggested_weight); the scripts use weight 0.
"""
from __future__ import annotations

from .. import scoring
from ..models import FilterOutcome, Param

GATE = Param("min_score", "통과 최소 점수", "float", default=0.0, min=0.0, max=100.0, step=5.0,
             help="0이면 거르지 않고 점수만 반영합니다. 올리면 점수가 그보다 낮은 종목을 뺍니다.")


def scored(key: str, value: float, detail: str, p: dict, curve_x: float | None = None,
           score: float | None = None) -> FilterOutcome:
    s = scoring.option_score(key, value if curve_x is None else curve_x) if score is None else score
    return FilterOutcome(passed=s >= float(p["min_score"]), detail=f"{detail} ({s:.0f})", value=value, score=s)


def shown(v: float, fmt: str, lo: float = float("-inf"), hi: float = float("inf")) -> str:
    """The number as text, '+100.0%p 이상' once it is past the range where its size says anything
    (a margin on almost no sales, interest of a few dollars). The score uses the raw value."""
    return f"{fmt.format(hi)} 이상" if v > hi else f"{fmt.format(lo)} 이하" if v < lo else fmt.format(v)


def no_data(why: str) -> FilterOutcome:
    return FilterOutcome(passed=True, detail=why, score=50.0, available=False)
