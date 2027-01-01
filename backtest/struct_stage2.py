#!/usr/bin/env python3
"""struct_stage2.py — 매매 구조 검증(2027-01-01)의 2단계 설계: 합친 설계(탐색)와 레짐 교차 확인.

1단계 결과를 본 뒤 사전 등록 §6.4·§6.5의 규칙대로 조립했고, 돌리기 전에 커밋했다.
조립한 근거는 exports/struct_prereg_addendum_2027-01-01.md 에 있다.
"""
from __future__ import annotations

from dataclasses import replace

from struct_core import Design, XSpec

R05 = dict(risk=0.005, max_w=0.075, max_pos=12)
NS10 = dict(x=XSpec(stop_k=None), heat=None, max_pos=10, risk=1.0, max_w=0.06)


def _reg(base: Design, regime: str, tag: str, what: str) -> Design:
    return replace(base, name=f"{base.name}_{tag}", family="8 레짐", label=f"`{base.name}` + {what}", regime=regime, base=base.name)


_R05 = Design("R05_N12", "7 수량", "종목당 위험 0.5%, 최대 12종목, 비중 상한 7.5%", **R05)
_NS10 = Design("NS_EQ10", "2 손절", "손절 없음 + 10종목 × 6%", **NS10)
_CIDX = Design("CASH_IDX", "1 현금", "현금을 지수에 넣어 둔다", cash="index")
_REGS = (("off", "REGOFF", "레짐 끔"), ("half", "REGHALF", "200일선 아래에서 반액"), ("rev", "REGREV", "200일선 위에서 반액"))

STAGE2: list[Design] = [
    # 합친 설계(탐색). C2 는 R05_N12 그 자체라 새로 돌리지 않는다
    Design("C3", "9 합친 설계", "`R05_N12` + 현금을 지수에", cash="index", base="CASH_IDX", **R05),
    Design("C4", "9 합친 설계", "`R05_N12` + 현금에 연 3%", cash="r3", base="CASH_R3", **R05),
    # 레짐 교차 확인
    *[_reg(_NS10, r, t, w) for r, t, w in _REGS],
    *[_reg(_R05, r, t, w) for r, t, w in _REGS],
    *[_reg(_CIDX, r, t, w) for r, t, w in _REGS],
    Design("CASH_IDX_MA", "8 레짐", "지수가 200일 평균 이상일 때만 현금을 지수에", cash="index_ma"),
]
