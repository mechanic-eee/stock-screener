"""장기 변동성(1년) — optional reference indicator (weight 0).

Low-volatility factor over one year (Blitz & van Vliet; Ang et al. 2006).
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
    v = st[0] if st else None
    if v is None:
        return FilterOutcome(passed=True, detail="짧은 시계열(1년 미만)", score=50.0, available=False)
    score = scoring.long_vol_score(v)
    return FilterOutcome(passed=score >= float(p["min_score"]), detail=f"하루 평균 ±{v:.1f}% ({score:.0f})",
                         value=round(v, 3), score=score)


register(
    Filter(
        key="long_vol",
        label="장기 변동성(1년)",
        description="최근 1년 하루 평균 등락폭(%). 낮을수록 차분한 종목이라 점수가 높다. 월가의 저변동성 팩터. 검증(2026-12): 순위 예측력은 두 시장·표본외에서 올랐지만 상위 50종목의 중앙값 수익은 나아지지 않아 점수에는 넣지 않았다. 큰 손실(-50% 이하)이 나는 종목을 가려내는 참고용.",
        weight=0.0,
        params=[
            Param("min_score", "통과 최소 점수", "float", default=0.0, min=0.0, max=100.0, step=5.0,
                  help="0이면 거르지 않고 값만 표시. 올리면 점수가 낮은 종목을 뺍니다."),
        ],
        fn=_apply,
    )
)
