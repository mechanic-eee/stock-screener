"""영업이익 ÷ 이자비용 — optional indicator (weight 0). The first number a lender looks at.

KR interest: expense line, else the cash flow add-back, else interest paid. Skipped for
banks and for companies that report no interest line.
"""
from __future__ import annotations

from ..models import Filter, FilterOutcome, TickerData
from ._option import GATE, no_data, scored, shown
from .base import register


def _apply(data: TickerData, p: dict) -> FilterOutcome:
    v = getattr(data.fundamentals, "interest_cover", None)
    if v is None:
        return no_data("이자비용 자료 없음")
    text = "이자의 " + shown(v, "{:.1f}배" if v < 100 else "{:.0f}배", hi=999)
    return scored("interest_cover", v, "영업적자(이자 못 벎)" if v <= 0 else text, p)


register(
    Filter(
        key="interest_cover",
        label="이자보상배율",
        description="1년 영업이익 ÷ 1년 이자. 번 돈으로 이자를 몇 번 낼 수 있는지 본다. 1배 아래면 이자도 못 버는 '한계기업', 3배면 보통, 8배를 넘으면 안전. 채권·부실기업 투자자가 가장 먼저 보는 숫자.",
        weight=0.0,
        needs_fundamentals=True,
        params=[GATE],
        fn=_apply,
    )
)
