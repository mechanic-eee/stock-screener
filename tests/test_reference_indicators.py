"""2026-12-22 고도화 회귀 테스트 — 참고 지표 3종, 시세 단위 보정, 거래정지 봉, 미국 공시 플래그.

네트워크 없음. python tests/test_reference_indicators.py
"""
from __future__ import annotations

import datetime as dt
import sys
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

from screener import engine, fundamentals, indicators, scoring, us_events  # noqa: E402
from screener.data import cache, db  # noqa: E402
from screener.filters import base as fbase  # noqa: E402
from screener.models import TickerData  # noqa: E402

fbase.load_all()


def _frame(close, start="2024-01-02"):
    idx = pd.bdate_range(start, periods=len(close))
    c = pd.Series(np.asarray(close, float), index=idx)
    return pd.DataFrame({"open": c, "high": c * 1.01, "low": c * 0.99, "close": c, "volume": 1e6})


def test_long_horizon_stats():
    rng = np.random.default_rng(7)
    r = rng.normal(0, 0.02, 400)
    close = pd.Series(100 * np.cumprod(1 + r))
    mar, skew, prox = indicators.long_horizon_stats(close)
    w = close.to_numpy()[-251:]
    x = w[1:] / w[:-1] - 1
    assert abs(mar - np.abs(x).mean() * 100) < 1e-12
    assert abs(skew - ((x - x.mean()) ** 3).mean() / x.std() ** 3) < 1e-12
    assert abs(prox - close.iloc[-1] / close.iloc[-252:].max()) < 1e-12
    assert indicators.long_horizon_stats(close.iloc[:150]) is None          # 1년 미만
    assert indicators.long_horizon_stats(pd.Series([1.0] * 250 + [0.0])) is None
    flat = indicators.long_horizon_stats(pd.Series([50.0] * 300))
    assert flat[0] == 0.0 and flat[1] is None and flat[2] == 1.0            # 변동 0 → 왜도 정의 안 됨


def test_scores_direction_and_zero_weight():
    assert scoring.long_vol_score(1.0) > scoring.long_vol_score(3.0) > scoring.long_vol_score(6.0)
    assert scoring.skewness_score(-1.0) > scoring.skewness_score(2.0)
    assert scoring.high52_score(0.9) > scoring.high52_score(0.4)
    for k in ("long_vol", "skewness", "high52", "valuation"):
        assert fbase.get(k).weight == 0.0, k
    groups = {t: [f.key for f in fs] for t, fs in fbase.display_groups()}
    ref = next(v for t, v in groups.items() if "참고" in t)
    assert ref[:4] == ["long_vol", "skewness", "high52", "valuation"]
    assert all(fbase.get(k).weight == 0.0 for k in ref)          # 선택 지표는 스크립트 순위에 영향이 없다
    assert not any("미분류" in t for t in groups)
    assert fbase.label_tiers()[fbase.get("obv_accumulation").label][1] == "제외"   # 그룹 추가 뒤에도 이름이 밀리지 않음


def test_reference_filters_never_move_the_score():
    rng = np.random.default_rng(3)
    path = np.concatenate([np.linspace(100, 250, 150), np.linspace(250, 95, 300), np.linspace(95, 100, 150)])
    df = _frame(path * (1 + rng.normal(0, 0.01, 600)))
    d = TickerData(ticker="SYN", market="US", name="SYN", prices=df)
    base = {"years": 5, "min_drop_pct": 50}
    a = engine.apply_filters([d], base, {"atr_risk": {}}, fetch_news=False)[0]
    b = engine.apply_filters([d], base, {"atr_risk": {}, "long_vol": {}, "skewness": {}, "high52": {}}, fetch_news=False)[0]
    assert a["점수"] == b["점수"], (a["점수"], b["점수"])
    assert "하루 평균" in b[fbase.get("long_vol").label] and b["_values"]["high52"] <= 1.0
    c = engine.apply_filters([d], base, {"high52": {"min_score": 99}}, fetch_news=False)
    assert c == []                                                                # 게이트로는 쓸 수 있다
    short = TickerData(ticker="S", market="US", name="S", prices=_frame(np.linspace(300, 100, 120)))
    out = fbase.get("long_vol").apply(short, {})
    assert out.passed and not out.available


def test_share_drop_guard():
    row = {"revenue": 1e9, "op_income": 1e8, "net_income": 5e7, "total_debt": 1e8, "total_equity": 5e8, "total_assets": 9e8}
    def chg(now, before):
        return fundamentals._signals_from_rows([{**row, "period": "2026-06-30", "shares": now},
                                                {**row, "period": "2025-06-30", "shares": before}], "US").share_change_yoy
    assert chg(10e6, 100e6) is None                       # 1:10 병합
    assert chg(65e6, 100e6) is None                       # 정확히 -35%
    assert abs(chg(90e6, 100e6) + 0.10) < 1e-9            # 진짜 자사주 매입은 그대로
    assert abs(chg(250e6, 100e6) - 1.5) < 1e-9            # 희석도 그대로


def test_halt_bars_and_unit_repair():
    f = pd.DataFrame({"open": [100, 0, 101.0], "high": [102, 0, 103.0], "low": [99, 0, 100.0],
                      "close": [100, 100, 102.0], "adj_close": [100, 100, 102.0], "volume": [1, 0, 1]},
                     index=pd.bdate_range("2026-01-05", periods=3))
    s = cache.screen_frame(f)
    assert list(s.loc[s.index[1], ["open", "high", "low"]]) == [100, 100, 100]    # 거래정지일
    assert s["high"].iloc[0] == 102 and s["low"].iloc[2] == 100                   # 정상 봉은 그대로

    path = Path(tempfile.mkdtemp()) / "t.db"
    gc, ini = db.get_connection, db.init_db
    db.get_connection, db.init_db = (lambda *a, **k: gc(path)), (lambda *a, **k: ini(path))
    try:
        idx = pd.bdate_range("2025-01-01", periods=300)
        def fr(c, i, adj=None):
            c = pd.Series(np.asarray(c, float), index=i)
            return pd.DataFrame({"open": c, "high": c * 1.02, "low": c * .98, "close": c,
                                 "adj_close": c if adj is None else c * adj, "volume": 1000.0})
        base = np.linspace(1000, 1100, 300)
        cache.save_prices("KR", "AAA", fr(base, idx))
        cache.save_prices("KR", "AAA", fr(base[200:] * 10, idx[200:]))            # 10:1 병합 뒤 짧은 재수집
        got = cache.load_prices("KR", "AAA", 1.0)
        assert np.allclose(got["close"], base * 10) and np.allclose(got["high"], base * 10.2)
        assert abs(got["volume"].iloc[0] - 100) < 1 and got["volume"].iloc[-1] == 1000
        cache.save_prices("KR", "AAA", fr(base[200:] * 10, idx[200:]))            # 다시 받아도 두 번 곱하지 않는다
        assert np.allclose(cache.load_prices("KR", "AAA", 1.0)["close"], base * 10)
        # 배당 조정: 수정종가만 0.98배, 원종가 그대로 → 수정종가만 맞춘다
        cache.save_prices("US", "BBB", fr(base, idx))
        cache.save_prices("US", "BBB", fr(base[200:], idx[200:], adj=0.98))
        raw, _ = cache.load_raw_prices("BBB")
        assert np.allclose(raw["close"], base) and np.allclose(raw["adj_close"], base * 0.98)
        # 겹치는 구간의 단위가 섞여 있으면 손대지 않는다
        cache.save_prices("KR", "CCC", fr(np.r_[base[:205], base[205:] * 10], idx))
        cache.save_prices("KR", "CCC", fr(base[200:] * 10, idx[200:]))
        assert np.allclose(cache.load_prices("KR", "CCC", 1.0)["close"].iloc[:200], base[:200])
    finally:
        db.get_connection, db.init_db = gc, ini


def test_us_event_flags():
    today = dt.date(2026, 12, 22)
    forms = ["8-K", "8-K", "8-K", "NT 10-Q", "424B5", "424B5", "S-3", "10-Q", "8-K", "S-3", "8-K/A"]
    dates = ["2026-12-01", "2026-06-01", "2025-11-01", "2026-08-10", "2026-11-20", "2026-10-02", "2026-09-01",
             "2026-11-05", "2026-10-30", "2026-01-05", "bad-date"]
    items = ["3.01,9.01", "4.01", "1.03", "", "", "", "", "", "2.02,9.01", "", "4.02"]
    got = us_events.event_flags(forms, dates, items, today)
    assert got == ["🔴 상장폐지·상장요건 미달 통보 2026-12-01", "🔴 정기보고서 지연 신고(NT) 2026-08-10",
                   "🟠 증자 진행(424B5) 2026-11-20 외 1건", "🟠 감사인 교체 2026-06-01",
                   "🟡 증자 등록(S-3/S-1) 2026-09-01"], got        # 1년 넘은 파산 공시·실적 8-K·잘못된 날짜는 빠진다
    assert us_events.event_flags([], [], [], today) == []
    f25 = us_events.event_flags(["25-NSE"], ["2026-11-09"], [""], today)     # 만기 채권도 내는 서식 → 치명 등급 금지
    assert len(f25) == 1 and f25[0].startswith("🟠"), f25
    us_events.CIK_MAP = Path(tempfile.mkdtemp()) / "none.json"
    assert us_events.flags_for("ZZZZ") is None                    # 조회 불가는 '없음'이 아니라 미수행


def test_deal_pinned_flag():
    sys.path.insert(0, str(ROOT / "scripts"))
    import recommend as rec

    rng = np.random.default_rng(5)
    wild = list(50 * np.cumprod(1 + rng.normal(0, 0.03, 260)))
    assert rec.deal_pinned(wild) is None
    pinned = wild + [80.0 * (1 + x) for x in rng.normal(0, 0.001, 12)]       # 급등 뒤 제안가에 고정
    assert "인수 제안가" in (rec.deal_pinned(pinned) or "")
    calm = list(50 * np.cumprod(1 + rng.normal(0, 0.004, 260)))               # 원래 조용한 종목은 아니다
    assert rec.deal_pinned(calm) is None
    assert rec.deal_pinned(pinned[-100:]) is None and rec.deal_pinned([]) is None
    ev = us_events.event_flags(["8-K"], ["2026-04-10"], ["2.04"], dt.date(2026, 12, 22))
    assert ev[0].startswith("🟠"), ev                                          # 자발적 채권 상환도 내는 항목


def test_fx_falls_back():
    from screener import fx
    from screener.data import prices

    real = prices.get_prices
    try:
        prices.get_prices = lambda *a, **k: _frame([1338.0, 1340.0])
        assert fx.usdkrw(1460.0) == 1340.0
        prices.get_prices = lambda *a, **k: _frame([0.00075])          # 뒤집힌 단위는 쓰지 않는다
        assert fx.usdkrw(1460.0) == 1460.0
        prices.get_prices = lambda *a, **k: None
        assert fx.usdkrw(1460.0) == 1460.0
    finally:
        prices.get_prices = real


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for t in tests:
        t()
    print(f"✅ 참고 지표·시세 위생·미국 공시 테스트 통과 ({len(tests)})")
