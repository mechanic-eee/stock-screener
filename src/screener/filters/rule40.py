"""매출 성장률 + 영업이익률 — optional indicator (weight 0). The growth-investor rule for software companies.

Both from the latest quarter.
"""
from __future__ import annotations

from ..models import Filter, FilterOutcome, TickerData
from ._option import GATE, no_data, scored, shown
from .base import register


def _apply(data: TickerData, p: dict) -> FilterOutcome:
    growth, margin = getattr(data.fundamentals, "revenue_yoy", None), getattr(data.fundamentals, "op_margin", None)
    if growth is None or growth < -1 or margin is None:      # below -100% = sales below zero, no rate
        return no_data("성장률·이익률 자료 없음")
    v = growth + margin
    return scored("rule40", v, "합계 " + shown(v * 100, "{:.0f}", -200, 200), p)


register(
    Filter(
        key="rule40",
        label="40의 법칙",
        description="매출 성장률(%) + 영업이익률(%). 합이 40을 넘으면 '성장과 이익의 균형이 좋다'고 본다. 적자라도 빠르게 크거나, 느려도 많이 남기면 통과. 소프트웨어·성장주 투자자가 쓰는 기준.",
        weight=0.0,
        needs_fundamentals=True,
        params=[GATE],
        fn=_apply,
    )
)
