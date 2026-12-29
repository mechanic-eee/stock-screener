"""세금 원장 화면의 시험·캡처용 원장. 종목·수량·금액·환율은 전부 지어낸 값이다(이 저장소는 공개다).

    from _perf_samples_tax import write_sample
    write_sample(folder)        # folder/realized_ledger.json + folder/fx_rates.json

tests/_desk_world.py의 무대(2026-12-22 21:05 KST)에 맞춘 날짜다. 한 화면에 여러 경우가 보이게 골랐다:
증권사 결제일·수수료·매수일이 다 있는 줄, 매수 환율을 직접 적은 줄, 손실, 국내주식(비과세),
옛 형식이라 결제일·수수료가 없는 줄(근사 표시), 결제일을 추정하는 최근 매도, 지난해 귀속 한 건.
"""
from __future__ import annotations

import json
from pathlib import Path

TRADES = [
    {"date": "2025-10-14", "ticker": "EXOL", "name": "옛날소프트", "market": "US", "qty": 12, "buy": 40.0, "sell": 52.5,
     "note": "손절 주문 체결 #a000000001"},
    {"date": "2026-02-10", "ticker": "EXRB", "name": "예시로보틱스", "market": "US", "qty": 15, "buy": 31.2, "sell": 44.8,
     "fee": 0.67, "tax": 0.02, "settle_date": "2026-02-12", "buy_date": "2025-09-08", "note": "익절 자동 체결 #a000000002"},
    {"date": "2026-04-21", "ticker": "EXPH", "name": "데모파마", "market": "US", "qty": 25, "buy": 62.1, "sell": 55.4,
     "fee": 1.39, "tax": 0.04, "settle_date": "2026-04-23", "buy_fx": 1392.5, "note": "손절 자동 체결 #a000000003"},
    {"date": "2026-06-09", "ticker": "999010", "name": "가상바이오", "market": "KR", "qty": 40, "buy": 18900, "sell": 21350,
     "fee": 0.0, "tax": 1537.0, "settle_date": "2026-06-11", "note": "익절 자동 체결 #a000000004"},
    {"date": "2026-08-18", "ticker": "EXEN", "name": "모의에너지", "market": "US", "qty": 60, "buy": 12.4, "sell": 19.85,
     "note": "익절 주문 체결 #a000000005"},
    {"date": "2026-11-12", "ticker": "EXRB", "name": "예시로보틱스", "market": "US", "qty": 25, "buy": 31.2, "sell": 58.9,
     "fee": 1.47, "tax": 0.04, "settle_date": "2026-11-16", "buy_date": "2025-09-08", "note": "익절 자동 체결 #a000000006"},
    {"date": "2026-12-17", "ticker": "EXSM", "name": "샘플모터스", "market": "US", "qty": 10, "buy": 88.0, "sell": 97.5,
     "fee": 0.98, "tax": 0.03, "buy_date": "2026-10-05", "note": "수동 청산 기록 #a000000007"},
]
# 결제일에 쓸 환율(사용자가 fx_rates.json에 적은 것처럼). 시험·캡처는 시장 환율을 받지 않는다
RATES = {"2025-09-10": 1388.0, "2025-10-16": 1421.0, "2026-02-12": 1452.5, "2026-04-23": 1437.0, "2026-08-20": 1398.5,
         "2026-10-07": 1409.0, "2026-11-16": 1461.0, "2026-12-21": 1474.5}


def write_sample(folder, trades=None) -> Path:
    """예시 원장과 환율 파일을 쓰고 원장 경로를 돌려준다. ``trades``를 주면 그 줄들로 쓴다."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "realized_ledger.json"
    path.write_text(json.dumps({"trades": TRADES if trades is None else trades}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (folder / "fx_rates.json").write_text(json.dumps({"_note": "지어낸 예시 환율", **RATES}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path
