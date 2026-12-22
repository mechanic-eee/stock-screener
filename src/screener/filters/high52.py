"""52주 고가 근접도 — optional reference indicator (weight 0).

Nearness to the 52-week high (George & Hwang 2004).
Tested point-in-time and out of sample on 2026-12-22 and NOT added to the score:
docs/signal-candidates-2026-12-22.md. Turning it on shows the value and lets you
weight or gate it by hand. Pure maths on cached closes, no extra fetch.
"""
from __future__ import annotations

from .. import indicators, scoring
from ..models import Filter, FilterOutcome, Param, TickerData
from .base import register


def _apply(data: TickerData, p: dict) -> FilterOutcome:
    st = indicators.long_horizon_stats(data.prices["close"])
    v = st[2] if st else None
    if v is None:
        return FilterOutcome(passed=True, detail="짧은 시계열(1년 미만)", score=50.0, available=False)
    score = scoring.high52_score(v)
    return FilterOutcome(passed=score >= float(p["min_score"]), detail=f"52주 고가의 {v * 100:.0f}% ({score:.0f})",
                         value=round(v, 3), score=score)


register(
    Filter(
        key="high52",
        label="52주 고가 근접도",
        description="현재가 ÷ 52주 최고가. 1에 가까울수록 최근 1년 흐름이 강하다. 검증(2026-12): 2017~2024에는 통했지만 2025년 이후 표본외에서 효과가 사라져 점수에는 넣지 않았다.",
        weight=0.0,
        params=[
            Param("min_score", "통과 최소 점수", "float", default=0.0, min=0.0, max=100.0, step=5.0,
                  help="0이면 거르지 않고 값만 표시. 올리면 점수가 낮은 종목을 뺍니다."),
        ],
        fn=_apply,
    )
)
