"""12-1개월 모멘텀 — optional indicator (weight 0). Jegadeesh & Titman 1993; AQR.

Return from 12 months ago to 1 month ago. The last month is left out because it tends to
reverse. Pure maths on cached closes.
"""
from __future__ import annotations

from .. import indicators
from ..models import Filter, FilterOutcome, TickerData
from ._option import GATE, no_data, scored
from .base import register


def _apply(data: TickerData, p: dict) -> FilterOutcome:
    v = indicators.momentum_12_1(data.prices["close"])
    if v is None:
        return no_data("상장 1년 미만")
    return scored("mom_12_1", v, f"12개월 {v * 100:+.0f}%", p)


register(
    Filter(
        key="mom_12_1",
        label="12개월 모멘텀",
        description="1년 전부터 한 달 전까지의 수익률. 최근 한 달은 되돌림이 잦아 뺀다. 오르던 주식이 계속 오르는 경향을 이용하는 AQR·퀀트 펀드의 대표 신호. 폭락주에서는 효과가 약한 편이다.",
        weight=0.0,
        params=[GATE],
        fn=_apply,
    )
)
