"""영업현금흐름 ÷ 총자산 — optional indicator (weight 0). One of the profitability measures in AQR's quality factor."""
from __future__ import annotations

from ..models import Filter, FilterOutcome, TickerData
from ._option import GATE, no_data, scored, shown
from .base import register


def _apply(data: TickerData, p: dict) -> FilterOutcome:
    v = getattr(data.fundamentals, "cfo_assets", None)
    if v is None:
        return no_data("현금흐름 자료 없음")
    return scored("cfo_assets", v, "현금창출 " + shown(v * 100, "{:+.0f}%", -100, 100), p)


register(
    Filter(
        key="cfo_assets",
        label="현금창출력",
        description="1년 영업현금흐름 ÷ 총자산. 가진 자산으로 실제 현금을 얼마나 만들어 내는지 본다. 플러스면 스스로 버는 회사, 10%를 넘으면 좋다. AQR 퀄리티 팩터의 구성 지표.",
        weight=0.0,
        needs_fundamentals=True,
        params=[GATE],
        fn=_apply,
    )
)
