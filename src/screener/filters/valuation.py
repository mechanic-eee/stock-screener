"""Valuation / quality score — cheap & sound, not just beaten-down (PER/PBR/ROE/배당).

Rewards low PER/PBR (cheap), high ROE (quality) and a dividend (downside
support). Complements the fundamental value-trap filter: that one *excludes*
broken businesses, this one *prefers* genuinely cheap, sound ones. Missing data
-> neutral 50, never excludes (fail-soft).

The engine fetches `data.valuation` lazily for survivors (yfinance .info for US,
DART+market-cap for KR), like the fundamentals filter.
"""
from __future__ import annotations

from .. import scoring
from ..models import Filter, FilterOutcome, Param, TickerData
from .base import register


def _apply(data: TickerData, p: dict) -> FilterOutcome:
    vb = data.valuation
    if vb is None or not vb.available:
        return FilterOutcome(passed=True, detail="밸류 데이터 없음(중립)", value=50.0,
                             score=50.0, available=False)
    if vb.per is None and vb.pbr is None:
        # ROE alone says nothing about the price. Typical case: statements in a foreign currency
        # or depositary shares, where no multiple can be formed (valuation._cap_comparable).
        return FilterOutcome(passed=True, detail="PER·PBR 계산 불가(외화 재무·예탁증서 등)",
                             score=50.0, available=False)

    score = scoring.valuation_score(vb.per, vb.pbr, vb.roe, vb.dividend_yield)
    parts: list[str] = []
    if vb.per is not None:
        parts.append(f"PER{vb.per:.0f}")
    if vb.pbr is not None:
        parts.append(f"PBR{vb.pbr:.1f}")
    if vb.roe is not None:
        parts.append(f"ROE{vb.roe * 100:.0f}%")
    if vb.dividend_yield:
        parts.append(f"배당{vb.dividend_yield * 100:.1f}%")
    detail = (" ".join(parts) if parts else "밸류") + f" ({score:.0f})"
    return FilterOutcome(passed=score >= float(p["min_score"]), detail=detail, value=score, score=score)


register(
    Filter(
        key="valuation",
        label="밸류에이션",
        description="PER·PBR·ROE·배당을 보여 주는 참고 지표. "
        "낮은 PER(주가÷이익)·PBR(주가÷자산)과 높은 ROE(자기자본이익률)에 높은 점수를 준다. "
        "검증(2026-12): 미국 폭락주에서는 싸다는 점이 이후 수익을 예측하지 못했고, 한국에서는 특히 PBR이 통했다. "
        "기본 점수에는 넣지 않았다(가중치 0). min_score를 올리면 비싼 종목을 거를 수 있다.",
        weight=0.0,  # reference only since 2026-12-22 (docs/signal-candidates §2.1): PER/PBR
        # cheapness has IC ~0 in the US (t<=1.4), only the ROE part ranks and it duplicates
        # profitability. Was 0.15, never validated, and fed by a US PER up to 4x too high.
        # KR was tested on 2026-12-23 and does rank, PBR above all (docs/월가-지표-옵션 §1.1).
        needs_valuation=True,
        params=[
            Param("min_score", "통과 최소 점수", "float", default=0.0, min=0.0, max=100.0, step=5.0,
                  help="0이면 제외하지 않고 점수만 기여. 올리면 비싼 종목을 거름."),
        ],
        fn=_apply,
    )
)
