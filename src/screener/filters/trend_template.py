"""미너비니 추세 템플릿 — optional indicator (weight 0). Mark Minervini's eight conditions for an uptrend.

Moving averages stacked upwards, off the lows, near the highs, beating the index.
Pure maths on cached closes and the primed index.
"""
from __future__ import annotations

from .. import benchmark, indicators
from ..models import Filter, FilterOutcome, TickerData
from ._option import GATE, no_data, scored
from .base import register


def _apply(data: TickerData, p: dict) -> FilterOutcome:
    got = indicators.trend_template(data.prices["close"], benchmark.get_benchmark(data.market))
    if got is None:
        return no_data("상장 1년 미만")
    met, checked = got
    return scored("trend_template", float(met), f"{checked}개 중 {met}개", p, curve_x=met / checked)


register(
    Filter(
        key="trend_template",
        label="추세 템플릿",
        description="마크 미너비니의 상승 추세 8조건 중 몇 개를 채웠나: 50·150·200일 평균선이 위로 차례로 정렬됐는지, 52주 저점에서 25% 이상 올랐는지, 52주 고점 근처인지, 1년 수익률이 지수를 이겼는지. 폭락주는 대부분 0~3개다.",
        weight=0.0,
        params=[GATE],
        fn=_apply,
    )
)
