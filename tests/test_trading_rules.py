"""rules·ticks 전 분기.  python tests/test_trading_rules.py"""
from datetime import date

from _trading_helpers import raises, run
from screener.trading import rules as R
from screener.trading import ticks as T

D1, D2 = date(2026, 12, 21), date(2026, 12, 22)


def ex(**k):
    return R.rules_from_holding({"ticker": "U", "market": "US", "shares": 43, **k})


def bar(o, h, lo, c, d=D1):
    return R.Bar(d, o, h, lo, c)


def test_normalize_is_safe():
    r = ex(stop="abc", stop_basis="종가", stop_mode="AUTO", take_profit=True, tp_basis=1, tp_mode="yes", tp_shares=-3, trail_atr_mult="nan")
    assert (r.stop, r.take_profit, r.tp_shares, r.trail_atr_mult) == (None,) * 4
    assert (r.stop_basis, r.stop_mode, r.tp_basis, r.tp_mode) == ("close", "alert", "touch", "alert")
    assert ex(stop=0).stop is None and ex(stop="39.5").stop == 39.5
    assert R.rules_from_holding({"shares": None}).shares == 0
    r = ex(stop=1, take_profit=2, tp_shares=100)
    assert r.tp_qty == 43 and ex(tp_shares=10).tp_qty == 10 and ex().tp_qty == 43
    assert r.level("tp") == 2 and r.basis("stop") == "close" and r.mode("tp") == "alert" and r.has("stop")


def test_stop():
    r = ex(stop=40, stop_mode="auto")
    assert R.evaluate(r, [bar(42, 43, 39, 41)]) is None                   # 종가 기준은 저가를 보지 않는다
    t = R.evaluate(r, [bar(42, 43, 39, 40)])                              # 같으면 발동
    assert t.kind == "stop" and t.qty == 43 and not t.live and t.bar_date == D1
    assert R.evaluate(r, live_price=30) is None                           # 종가 기준은 현재가로 발동하지 않는다
    r = ex(stop=40, stop_basis="touch")
    assert R.evaluate(r, [bar(42, 43, 40, 41)]).ref_price == 40
    t = R.evaluate(r, live_price=39.9)
    assert t.live and t.bar_date is None
    assert R.evaluate(r, live_price=40.1) is None and R.evaluate(r, live_price=0) is None
    assert R.evaluate(r, live_price=39, kinds=["tp"]) is None
    assert R.evaluate(R.rules_from_holding({"shares": 0, "stop": 40}), [bar(1, 1, 1, 1)]) is None


def test_take_profit():
    r = ex(take_profit=50, tp_shares=10)
    t = R.evaluate(r, [bar(45, 50, 44, 46)])
    assert t.late and t.kind == "tp" and t.qty == 10                      # 사후 확인은 late
    t = R.evaluate(r, live_price=50)
    assert t.live and not t.late
    r = ex(take_profit=50, tp_basis="close")
    assert R.evaluate(r, [bar(45, 51, 44, 49)]) is None and R.evaluate(r, live_price=60) is None
    t = R.evaluate(r, [bar(45, 51, 44, 50)])
    assert not t.late and t.qty == 43


def test_priority_and_order():
    r = ex(stop=40, stop_basis="touch", take_profit=50)
    assert R.evaluate(r, [bar(45, 51, 39, 45)]).kind == "stop"            # 같은 봉 → 손절
    t = R.evaluate(r, [bar(45, 51, 44, 45), bar(45, 46, 39, 45, D2)])
    assert t.kind == "tp" and t.bar_date == D1                            # 오래된 봉부터
    assert R.evaluate(r, [bar(45, 46, 39, 45)], live_price=60).kind == "stop"


def test_trailed_stop():
    f = R.trailed_stop
    assert f(90, 110, 4, 2.5) == 100 and f(None, 110, 4, 2.5) == 100
    assert f(100, 110, 4, 2.5) is None and f(105, 110, 4, 2.5) is None    # 하향·동일 없음
    for bad in ((90, 110, None, 2.5), (90, 110, 0, 2.5), (90, 110, 4, None), (90, 110, 4, 0), (90, 0, 4, 2), (90, 10, 9, 2)):
        assert f(*bad) is None


def test_warnings_and_rr():
    w = R.level_warnings
    assert w("US", 50, 40, 60, 2) == []
    assert any(x.startswith("⛔") for x in w("US", 50, 51, 60)) and any(x.startswith("⛔") for x in w("US", 50, 40, 50))
    assert len([x for x in w("US", None, 60, 50)]) == 1
    assert "휩쏘" in w("US", 50, 49, None, 2)[0] and "장중" in w("US", 50, 47.5, None, 2, "touch")[0]
    assert R.risk_reward(100, 90, 120) == 2 and R.risk_reward(100, 100, 120) is None and R.risk_reward(100, 90, None) is None


def test_ticks():
    for p, t in ((1999, 1), (2000, 5), (4999, 5), (5000, 10), (20000, 50), (50000, 100), (200000, 500), (500000, 1000)):
        assert T.tick_size("KR", p) == t, p
    assert T.tick_size("US", 1) == 0.01 and T.tick_size("US", 0.99) == 0.0001
    assert T.round_down("KR", 63735) == 63700 and T.round_up("KR", 63735) == 63800 and T.round_nearest("KR", 63750) == 63800
    assert T.round_up("KR", 1999.5) == 2000 and T.round_up("KR", 199950) == 200000
    assert T.round_down("US", 0.29) == 0.29 and T.round_down("US", 39.999) == 39.99 and T.round_up("US", 0.99999) == 1.0
    assert T.round_down("US", 0.00001) == 0.0001
    assert T.is_valid("US", 36.58) and not T.is_valid("KR", 63735) and not T.is_valid("US", 0)
    raises(ValueError, T.tick_size, "JP", 1)
    raises(ValueError, T.round_down, "US", -1)
    assert T.fmt_price("KR", 1234.4) == "1,234원" and T.fmt_price("US", 0.5) == "$0.5000" and T.fmt_price("US", None) == "—"


if __name__ == "__main__":
    run(globals(), "rules·ticks")
