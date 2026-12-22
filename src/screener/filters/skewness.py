"""복권형 급등(왜도) — optional reference indicator (weight 0).

Lottery-like stocks underperform (Boyer, Mitton & Vorkink 2010; Bali et al. 2011).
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
    v = st[1] if st else None
    if v is None:
        return FilterOutcome(passed=True, detail="짧은 시계열(1년 미만)", score=50.0, available=False)
    score = scoring.skewness_score(v)
    return FilterOutcome(passed=score >= float(p["min_score"]), detail=f"왜도 {v:+.1f} ({score:.0f})",
                         value=round(v, 3), score=score)


register(
    Filter(
        key="skewness",
        label="복권형 급등(왜도)",
        description="최근 1년 수익률 분포의 치우침. 드물게 크게 튀는 '복권형' 종목일수록 값이 크고 점수가 낮다. 검증(2026-12): 순위 예측력은 올랐지만 상위 50종목 중앙값 수익은 나아지지 않아 점수에는 넣지 않았다.",
        weight=0.0,
        params=[
            Param("min_score", "통과 최소 점수", "float", default=0.0, min=0.0, max=100.0, step=5.0,
                  help="0이면 거르지 않고 값만 표시. 올리면 점수가 낮은 종목을 뺍니다."),
        ],
        fn=_apply,
    )
)
