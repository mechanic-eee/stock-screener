"""PSR 시가총액 ÷ 연매출 — optional indicator (weight 0). O'Shaughnessy / Ken Fisher.

Works for loss-making companies too, unlike PER. Lower is cheaper.
"""
from __future__ import annotations

from ..models import Filter, FilterOutcome, TickerData
from ._option import GATE, no_data, scored
from .base import register


def _apply(data: TickerData, p: dict) -> FilterOutcome:
    v = getattr(data.valuation, "psr", None)
    if v is None:
        return no_data("PSR 자료 없음")
    return scored("psr", v, "PSR " + ("{:.2f}배" if v < 1 else "{:,.1f}배").format(v), p)


register(
    Filter(
        key="psr",
        label="주가매출비율(PSR)",
        description="시가총액 ÷ 1년 매출. 낮을수록 싸다. 적자라 PER을 못 쓰는 회사에도 쓸 수 있다. 1배 아래면 싼 편, 10배를 넘으면 비싼 편. 켄 피셔와 오쇼너시가 즐겨 쓴 지표.",
        weight=0.0,
        needs_valuation=True,
        params=[GATE],
        fn=_apply,
    )
)
