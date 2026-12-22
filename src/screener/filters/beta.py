"""베타 — 지수 대비 민감도 1년 — optional indicator (weight 0). Low-beta funds; AQR's betting against beta.

Slope of daily log returns on the index over 250 days (KR: KOSPI, US: S&P 500).
"""
from __future__ import annotations

from .. import benchmark, indicators
from ..models import Filter, FilterOutcome, TickerData
from ._option import GATE, no_data, scored
from .base import register


def _apply(data: TickerData, p: dict) -> FilterOutcome:
    bench = benchmark.get_benchmark(data.market)
    v = indicators.beta(data.prices["close"], bench) if bench is not None and len(bench) else None
    if v is None:
        return no_data("지수 자료 없음 또는 상장 1년 미만")
    return scored("beta", v, f"베타 {v:.2f}", p)


register(
    Filter(
        key="beta",
        label="베타(시장 민감도)",
        description="베타: 지수가 1% 움직일 때 이 종목이 평균 몇 % 움직였나(최근 1년, 한국은 코스피, 미국은 S&P500). 낮을수록 시장이 흔들려도 덜 출렁여 점수가 높다. 저위험 펀드가 쓰는 기준.",
        weight=0.0,
        params=[GATE],
        fn=_apply,
    )
)
