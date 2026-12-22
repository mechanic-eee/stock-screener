"""상승일 거래량 ÷ 하락일 거래량 — optional indicator (weight 0). O'Neil's up/down volume ratio over 50 days.

Above 1: more shares change hands on up days (accumulation).
"""
from __future__ import annotations

from .. import indicators
from ..models import Filter, FilterOutcome, TickerData
from ._option import GATE, no_data, scored
from .base import register


def _apply(data: TickerData, p: dict) -> FilterOutcome:
    v = indicators.up_down_volume(data.prices["close"], data.prices["volume"])
    if v is None:
        return no_data("거래량 자료 부족")
    return scored("updown_vol", v, f"상승일 거래량 {v:.1f}배", p)


register(
    Filter(
        key="updown_vol",
        label="상승일 거래량 우위",
        description="최근 50일 동안 오른 날의 거래량 합 ÷ 내린 날의 거래량 합. 1보다 크면 오를 때 거래가 몰린다는 뜻으로, 오닐은 기관이 모으는 흔적으로 읽었다. 1.5를 넘으면 강한 편.",
        weight=0.0,
        params=[GATE],
        fn=_apply,
    )
)
