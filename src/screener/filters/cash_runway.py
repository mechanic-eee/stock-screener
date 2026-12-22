"""현금 ÷ 월 현금 유출(런웨이) — optional indicator (weight 0). Distressed and biotech investors ask this first.

A company whose operations bring cash in has no runway problem: full score.
"""
from __future__ import annotations

from ..models import Filter, FilterOutcome, TickerData
from ._option import GATE, no_data, scored
from .base import register


def _apply(data: TickerData, p: dict) -> FilterOutcome:
    fb = data.fundamentals
    cfo, months = getattr(fb, "cfo_assets", None), getattr(fb, "runway_months", None)
    if cfo is not None and cfo >= 0:
        return scored("cash_runway", 999.0, "현금 벌고 있음", p, score=100.0)
    if months is None:
        return no_data("현금 자료 없음")
    return scored("cash_runway", months, "10년 넘게 버팀" if months > 120 else f"{months:.0f}개월 버팀", p)


register(
    Filter(
        key="cash_runway",
        label="현금 소진 기간",
        description="런웨이. 영업에서 현금이 새는 회사가 지금 현금으로 몇 달을 버티는지 본다. 12개월 아래면 증자·차입이 임박했을 수 있고, 24개월을 넘으면 여유가 있다. 현금을 벌고 있는 회사는 만점.",
        weight=0.0,
        needs_fundamentals=True,
        params=[GATE],
        fn=_apply,
    )
)
