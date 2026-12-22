"""최근 한 달 최대 일일 상승률(MAX) — optional indicator (weight 0). Bali, Cakici & Whitelaw 2011: lottery stocks disappoint.

Lower is better.
"""
from __future__ import annotations

from .. import indicators
from ..models import Filter, FilterOutcome, TickerData
from ._option import GATE, no_data, scored, shown
from .base import register


def _apply(data: TickerData, p: dict) -> FilterOutcome:
    v = indicators.max_daily_gain(data.prices["close"])
    if v is None:
        return no_data("시세 부족")
    return scored("max_ret", v, "하루 최대 " + shown(v, "+{:.0f}%", hi=100), p)


register(
    Filter(
        key="max_ret",
        label="한 달 최대 급등폭",
        description="최근 한 달 중 하루에 가장 많이 오른 폭. 클수록 '한 방'을 노리는 돈이 몰린 복권형 종목이라 점수가 낮다. 이런 종목은 이후 수익이 평균적으로 나빴다.",
        weight=0.0,
        params=[GATE],
        fn=_apply,
    )
)
