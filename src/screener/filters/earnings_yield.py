"""이익수익률 EBIT ÷ (시가총액 + 차입금) — optional indicator (weight 0). Greenblatt's earnings yield.

The company bought whole, debts included: what operating profit does the price buy?
Negative EBIT scores 0. Skipped for banks and for statements in a foreign currency.
"""
from __future__ import annotations

from ..models import Filter, FilterOutcome, TickerData
from ._option import GATE, no_data, scored, shown
from .base import register


def _apply(data: TickerData, p: dict) -> FilterOutcome:
    v = getattr(data.valuation, "earnings_yield", None)
    if v is None:
        return no_data("이익수익률 자료 없음")
    return scored("earnings_yield", v, "이익수익률 " + shown(v * 100, "{:.1f}%", -100, 100), p)


register(
    Filter(
        key="earnings_yield",
        label="이익수익률",
        description="1년 영업이익 ÷ (시가총액 + 차입금). 회사를 빚까지 통째로 샀을 때 한 해에 버는 비율로, 높을수록 싸다. 5%면 보통, 10%를 넘으면 싼 편. 조엘 그린블라트의 '마법공식' 첫째 지표. 은행과 외화 재무제표 기업은 계산하지 않는다.",
        weight=0.0,
        needs_valuation=True,
        params=[GATE],
        fn=_apply,
    )
)
