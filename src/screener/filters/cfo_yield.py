"""영업현금흐름 ÷ 시가총액 — optional indicator (weight 0). Cash-flow yield (Lakonishok, Shleifer & Vishny 1994).

Harder to dress up than net income. Skipped for banks.
"""
from __future__ import annotations

from ..models import Filter, FilterOutcome, TickerData
from ._option import GATE, no_data, scored, shown
from .base import register


def _apply(data: TickerData, p: dict) -> FilterOutcome:
    v = getattr(data.valuation, "cfo_yield", None)
    if v is None:
        return no_data("현금흐름 수익률 자료 없음")
    return scored("cfo_yield", v, "현금흐름 수익률 " + shown(v * 100, "{:.1f}%", -100, 100), p)


register(
    Filter(
        key="cfo_yield",
        label="현금흐름 수익률",
        description="1년 동안 영업으로 들어온 현금 ÷ 시가총액. 높을수록 싸다. 회계 이익보다 꾸미기 어려운 숫자라 가치투자자가 이익과 함께 본다. 10%를 넘으면 싼 편.",
        weight=0.0,
        needs_valuation=True,
        params=[GATE],
        fn=_apply,
    )
)
