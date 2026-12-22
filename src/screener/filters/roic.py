"""ROIC EBIT ÷ (자기자본 + 차입금) — optional indicator (weight 0). Greenblatt's second leg; Morningstar's moat test.

Pre-tax. KR borrowings are summed from the balance sheet lines (total_debt there is
total liabilities). Skipped for banks and when equity + debt <= 0.
"""
from __future__ import annotations

from ..models import Filter, FilterOutcome, TickerData
from ._option import GATE, no_data, scored, shown
from .base import register


def _apply(data: TickerData, p: dict) -> FilterOutcome:
    v = getattr(data.fundamentals, "roic", None)
    if v is None:
        return no_data("ROIC 자료 없음")
    return scored("roic", v, "ROIC " + shown(v * 100, "{:.0f}%", -100, 200), p)


register(
    Filter(
        key="roic",
        label="자본수익률(ROIC)",
        description="ROIC(투하자본이익률): 1년 영업이익 ÷ (자기자본 + 차입금). 사업에 넣은 돈이 한 해에 몇 %를 벌어 오는지 본다. 8% 안팎이면 본전, 15%를 넘으면 좋은 사업. 그린블라트와 모닝스타가 쓰는 '좋은 회사' 기준(세전).",
        weight=0.0,
        needs_fundamentals=True,
        params=[GATE],
        fn=_apply,
    )
)
