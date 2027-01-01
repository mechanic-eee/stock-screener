#!/usr/bin/env python3
"""struct_designs.py — 매매 구조 검증(2027-01-01)의 설계 목록. 사전 등록(exports/struct_prereg_2027-01-01.md) §3과 같다.

1단계(STAGE1)는 사전 등록을 커밋하기 전에 적어 둔 목록이다. 2단계(STAGE2: 합친 설계와 레짐 교차 확인)는 1단계 결과를
본 뒤 사전 등록의 규칙(§6)대로 조립해 `exports/struct_prereg_addendum_2027-01-01.md`에 적고, 돌리기 전에 커밋한다.
"""
from __future__ import annotations

from dataclasses import replace

from struct_core import Design, XSpec

X0 = XSpec()                                   # 운영: 2.5×ATR 종가 손절, 익절·트레일링 없음, 250일
B0 = Design("B0", "기준", "운영 그대로")

STAGE1: list[Design] = [
    B0,
    # 1. 놀고 있는 현금
    Design("CASH_R3", "1 현금", "현금에 연 3% 이자", cash="r3"),
    Design("CASH_IDX", "1 현금", "현금을 지수에 넣어 둔다", cash="index"),
    # 2. 손절 설계
    Design("NOSTOP", "2 손절", "(참고) 손절 없음, 수량·히트는 그대로", x=XSpec(stop_k=None)),
    Design("NS_EQ10", "2 손절", "손절 없음 + 10종목 × 6%", x=XSpec(stop_k=None), heat=None, max_pos=10, risk=1.0, max_w=0.06),
    Design("NS_EQ20", "2 손절", "손절 없음 + 20종목 × 3%", x=XSpec(stop_k=None), heat=None, max_pos=20, risk=1.0, max_w=0.03),
    Design("DS6", "2 손절", "재난 손절만: 6×ATR", x=XSpec(stop_k=6.0)),
    Design("DS35", "2 손절", "재난 손절만: −35%", x=XSpec(stop_k=None, stop_pct=0.35)),
    Design("WT6_BE1", "2 손절", "6×ATR로 시작, +1R 뒤 본전으로", x=XSpec(stop_k=6.0, be_r=1.0)),
    Design("TS60", "2 손절", "시간 손절: 60거래일 뒤 본전 아래면 매도", x=XSpec(tstop=60)),
    Design("TS120", "2 손절", "시간 손절: 120거래일 뒤 본전 아래면 매도", x=XSpec(tstop=120)),
    # 3. 재진입
    Design("NORE60", "3 재진입", "손절 뒤 60거래일 재매수 금지", noreentry=60),
    Design("NORE120", "3 재진입", "손절 뒤 120거래일 재매수 금지", noreentry=120),
    # 4. 히트의 정의
    Design("HEAT_OFF", "4 히트", "(참고) 히트 한도 없음", heat=None),
    Design("HEAT_DOC", "4 히트", "히트 = 매수가 − 손절가(설계 문서식)", heat_def="doc"),
    Design("BE1", "4 히트", "+1R 뒤 손절가를 본전으로(히트도 그만큼 준다)", x=XSpec(be_r=1.0)),
    Design("BE1_HINIT", "4 히트", "(분해) BE1과 같은 출구, 히트는 처음 손절가로", x=XSpec(be_r=1.0), heat_def="init"),
    # 5. 이익 처리
    Design("TP2H_BE", "5 이익", "+2R에 절반 매도 후 손절가를 본전으로", x=XSpec(tp_r=2.0, tp_be=True)),
    Design("TRAIL2R", "5 이익", "+2R 뒤부터 3×ATR 트레일링(매도 없음)", x=XSpec(trail_r=2.0)),
    # 6. 보유 기간·순위 청산
    Design("T120", "6 보유", "시간 청산 120거래일", x=XSpec(hold=120)),
    Design("T500", "6 보유", "시간 청산 500거래일", x=XSpec(hold=500)),
    Design("RANKX", "6 보유", "월말 순위가 하위 절반이면 매도", x=XSpec(rank_exit=True)),
    # 7. 수량
    Design("EQW10", "7 수량", "같은 비중 10%(손절 위험 1.5% 상한)", risk=0.015, max_w=0.10),
    Design("R05_N12", "7 수량", "종목당 위험 0.5%, 최대 12종목, 비중 상한 7.5%", risk=0.005, max_w=0.075, max_pos=12),
    # 8. 레짐 — B0 위의 참고값(REG_OFF·REG_HALF는 앞 실험의 재현, REG_REV는 새로). 판정은 2단계의 교차 확인으로 한다
    Design("REG_OFF", "8 레짐", "(참고) 레짐 규칙 끔", regime="off"),
    Design("REG_HALF", "8 레짐", "(참고) 200일선 아래에서 반액", regime="half"),
    Design("REG_REV", "8 레짐", "(참고) 거꾸로: 200일선 위에서 반액", regime="rev"),
]

# 앞 실험(tmsim)의 변형을 이 엔진으로 옮긴 것 — 재현 확인(struct_verify.py)에만 쓴다
TMSIM_EQUIV = {
    "B0": B0,
    "REG_OFF": Design("REG_OFF", regime="off"),
    "REG_HALF": Design("REG_HALF", regime="half"),
    "HEAT_OFF": Design("HEAT_OFF", heat=None),
    "MAX10": Design("MAX10", max_pos=10),
    "MAX10_R06": Design("MAX10_R06", max_pos=10, risk=0.006),
    "QTR": Design("QTR", quarterly=True),
    "NOSTOP": Design("NOSTOP", x=XSpec(stop_k=None)),
}

# 포지션 단위 비교(계좌 한도 없음)에 쓰는 출구 규칙 — 사전 등록 §5
POSITION_SPECS: dict[str, XSpec] = {
    "S25": X0,
    "NOSTOP": XSpec(stop_k=None),
    "DS6": XSpec(stop_k=6.0),
    "DS35": XSpec(stop_k=None, stop_pct=0.35),
    "WT6_BE1": XSpec(stop_k=6.0, be_r=1.0),
    "BE1": XSpec(be_r=1.0),
    "TS60": XSpec(tstop=60),
    "TS120": XSpec(tstop=120),
    "TP2H_BE": XSpec(tp_r=2.0, tp_be=True),
    "TP2H": XSpec(tp_r=2.0, tp_be=False),          # 12-29 실험의 TP2H(손절가를 올리지 않는다) — 이어 보기용
    "TRAIL2R": XSpec(trail_r=2.0),
    "T120": XSpec(hold=120),
    "T500": XSpec(hold=500),
    "RANKX": XSpec(rank_exit=True),
}


def stage2() -> list[Design]:
    """합친 설계와 레짐 교차 확인. 1단계 결과를 본 뒤 struct_stage2.py 에 적는다(없으면 빈 목록)."""
    try:
        import struct_stage2 as S2
    except ImportError:
        return []
    return list(S2.STAGE2)


def all_designs() -> dict[str, Design]:
    out = {d.name: d for d in STAGE1}
    for d in stage2():
        out[d.name] = d
    return out


def with_regime(d: Design, regime: str, name: str, label: str) -> Design:
    return replace(d, name=name, regime=regime, label=label, family="8 레짐", base=d.name)
