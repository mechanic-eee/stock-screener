"""매출 전년 대비 증감 — optional indicator (weight 0). Lynch and O'Neil start from growing sales.

Latest quarter (KR: latest report) against the same period a year earlier.
"""
from __future__ import annotations

from ..models import Filter, FilterOutcome, TickerData
from ._option import GATE, no_data, scored, shown
from .base import register


def _apply(data: TickerData, p: dict) -> FilterOutcome:
    v = getattr(data.fundamentals, "revenue_yoy", None)
    if v is None or v < -1:             # sales below zero (mortgage funds, reversals) have no growth rate
        return no_data("매출 비교 자료 없음")
    return scored("rev_growth", v, "매출 " + shown(v * 100, "{:+.0f}%", hi=1000), p)


register(
    Filter(
        key="rev_growth",
        label="매출 성장률",
        description="최근 분기 매출이 1년 전 같은 분기보다 얼마나 늘었나. 줄고 있으면 낮은 점수, 25% 넘게 늘면 높은 점수. 피터 린치와 윌리엄 오닐이 성장주의 출발점으로 본다.",
        weight=0.0,
        needs_fundamentals=True,
        params=[GATE],
        fn=_apply,
    )
)
