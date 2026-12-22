"""track.py 기업행위(분할·병합) 보정 회귀 테스트 — 네트워크 없음.

2026-12 실측: 002780(10:1 병합)은 기준가 1,101원이 새 단위 시세와 비교돼 +377.7%로,
025560(분할)은 −88.1%로 표시됐다. 보정은 "기록일 주변 봉이 전부 같은 방향으로 1.5배 넘게
어긋날 때만" 걸려야 하고, 평범한 급등락·배당 조정에는 걸리면 안 된다.

  python tests/test_track_corp_action.py
"""
from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

import track  # noqa: E402


def test_factor_pure():
    f = track._corp_action_factor
    # 10:1 병합 — 기록 1,101원, 새 단위 종가 ≈ 11,010원
    assert abs(f(1101, [11010, 10950, 11200]) - 10.0) < 0.01
    # 분할 — 기록 47,450원, 새 단위 ≈ 5,330원 (계수 < 1)
    k = f(47450, [5330, 5280])
    assert k is not None and abs(k - 5330 / 47450) < 1e-9
    # 평범한 변동: 주변 봉 중 하나라도 정상 범위면 기업행위 아님
    assert f(100, [140, 160, 170]) is None          # +40%는 정상 범위(1.5배 미만)
    assert f(100, [151, 149]) is None               # 하나가 경계 안쪽
    assert f(100, [60, 70]) is None                 # 0.67 미만이 아닌 봉이 있음(0.70)
    assert f(100, [96.5, 97.0]) is None             # 배당 조정 수준
    # 방향이 섞이면(데이터 오류) 보정하지 않는다
    assert f(100, [300, 20]) is None
    # 방어: 빈 값·0·None·문자열
    assert f(0, [10]) is None and f(100, []) is None and f(None, [10]) is None
    assert f(100, [None, 0]) is None and f("abc", [10]) is None
    # 문자열 숫자는 받아 준다(표에서 파싱된 값)
    assert abs(f("1101", [11010]) - 10.0) < 0.01


def test_corp_action_lookup(monkeypatch_prices):
    idx = pd.bdate_range("2026-05-18", "2026-06-05")
    close = pd.Series([11000.0 + 10 * i for i in range(len(idx))], index=idx)
    monkeypatch_prices(pd.DataFrame({"close": close}))
    # 기록일이 토요일(5/23) → 가장 가까운 봉(5/22 금)을 쓴다
    ca = track._corp_action("KR", "002780", date(2026, 5, 23), 1101)
    assert ca is not None and ca["bar"] == date(2026, 5, 22)
    assert abs(ca["adj_ref"] - float(close.loc["2026-05-22"])) < 1e-6
    assert abs(ca["factor"] - float(close.loc["2026-05-22"]) / 1101) < 1e-9
    # 기준가가 이미 새 단위면 None
    assert track._corp_action("KR", "002780", date(2026, 5, 25), 11050) is None
    # 기록일이 시세 범위 밖이면 판단 불가 → None(기존 동작 유지)
    assert track._corp_action("KR", "002780", date(2025, 1, 2), 1101) is None
    # 날짜·기준가 없음
    assert track._corp_action("KR", "002780", None, 1101) is None
    assert track._corp_action("KR", "002780", date(2026, 5, 25), None) is None


def test_corp_action_survives_fetch_failure(monkeypatch_prices):
    monkeypatch_prices(None)
    assert track._corp_action("US", "XXXX", date(2026, 5, 25), 10.0) is None

    def boom(*a, **k):
        raise RuntimeError("network down")
    from screener.data import prices as prices_mod
    orig = prices_mod.get_prices
    prices_mod.get_prices = boom
    try:
        assert track._corp_action("US", "XXXX", date(2026, 5, 25), 10.0) is None
    finally:
        prices_mod.get_prices = orig


def _run():
    from screener.data import prices as prices_mod
    orig = prices_mod.get_prices

    def patcher(frame):
        prices_mod.get_prices = lambda *a, **k: frame

    try:
        test_factor_pure()
        test_corp_action_lookup(patcher)
        test_corp_action_survives_fetch_failure(patcher)
    finally:
        prices_mod.get_prices = orig
    print("✅ track 기업행위 보정 테스트 통과 (3)")


if __name__ == "__main__":
    _run()
