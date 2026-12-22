"""영업이익률의 전년 대비 변화 — optional indicator (weight 0). Turnaround investors look for the margin turning first.

Percentage points against the same quarter a year earlier.
"""
from __future__ import annotations

from ..models import Filter, FilterOutcome, TickerData
from ._option import GATE, no_data, scored, shown
from .base import register


def _apply(data: TickerData, p: dict) -> FilterOutcome:
    v = getattr(data.fundamentals, "op_margin_chg", None)
    if v is None:
        return no_data("이익률 비교 자료 없음")
    return scored("margin_trend", v, "이익률 " + shown(v * 100, "{:+.1f}%p", -100, 100), p)


register(
    Filter(
        key="margin_trend",
        label="영업이익률 개선",
        description="영업이익률(매출 중 영업이익 비율)이 1년 전 같은 분기보다 몇 %p 좋아졌나. 플러스면 장사가 나아지는 중. 턴어라운드를 노리는 투자자가 주가보다 먼저 확인하는 신호.",
        weight=0.0,
        needs_fundamentals=True,
        params=[GATE],
        fn=_apply,
    )
)
