"""서비스 파사드 + CLI.  python tests/test_trading_service.py"""
import contextlib
import io
import json
import sys
from datetime import date, timedelta

from _trading_helpers import KEYS, ROOT, B, World, load_config, raises, run, utc

sys.path.insert(0, str(ROOT / "scripts"))
import trader  # noqa: E402
from screener.broker import get_broker  # noqa: E402
from screener.trading import service as S  # noqa: E402

BR = dict(stop=39.5, stop_basis="close", stop_mode="alert", take_profit=None, tp_basis="touch", tp_mode="alert",
          tp_shares=None, trail_atr_mult=None)


@contextlib.contextmanager
def world(mode="paper", h=None, closes=(45.0,) * 20, **env):
    w = World(mode, holdings=[World.h(**{"stop_mode": "alert", **(h or {})})], **env)
    w.set_bars(closes=list(closes))
    S.deps.reset()
    S.deps.config, S.deps.broker, S.deps.bars = (lambda: w.cfg), (lambda cfg: w.broker), w.bars
    S.deps.clock, S.deps.sleep = w.clock, w.clock.sleep
    try:
        yield w
    finally:
        S.deps.reset()


def test_status_offline_and_config_error():
    with world() as w:
        s = S.status()
        assert s["mode"] == "paper" and s["config_errors"] == [] and s["kill"]["on"] is False and not s["watch"]["running"]
        assert s["session"]["US"] == {"open": False, "next": "2026-12-22T14:30:00+00:00", "closes": None}
        json.dumps(s)
        w.cfg.state_path.write_text("{", encoding="utf-8")
        s = S.status()
        assert s["config_errors"] and s["kill"]["on"]                     # 상태 파일이 깨지면 닫힌 쪽으로
    S.deps.config = lambda: load_config({"TRADING_MODE": "live", "TRADING_DATA_DIR": str(ROOT / "nope")}, ROOT)
    try:
        s = S.status()
        assert s["mode"] == "live" and len(s["config_errors"]) == 2 and not s["broker"]["ok"]
    finally:
        S.deps.reset()


def test_get_broker_never_falls_back():
    cfg = load_config({"TRADING_MODE": "live", "TRADING_LIVE_ACK": "REAL-MONEY", **KEYS}, ROOT)
    old = sys.modules.get("screener.broker.toss", ...)
    sys.modules["screener.broker.toss"] = None                            # 어댑터 파일이 없는 상황
    try:
        assert "토스" in str(raises(B.BrokerError, get_broker, cfg))
        S.deps.config = lambda: cfg
        assert S.make_engine().config_errors and S.make_engine().broker is None
        mock = load_config({"TRADING_MODE": "mock", **KEYS}, ROOT)
        assert "모의투자 서버가 없습니다" in str(raises(B.BrokerError, get_broker, mock))
    finally:
        S.deps.reset()
        if old is ...:
            del sys.modules["screener.broker.toss"]
        else:
            sys.modules["screener.broker.toss"] = old
    raises(B.BrokerError, get_broker, load_config({"TRADING_MODE": "live"}, ROOT))
    assert get_broker(load_config({}, ROOT)).name == "paper"


def test_save_bracket_confirm_and_arm():
    with world() as w:
        before = w.cfg.book_path.read_bytes()
        r = S.save_bracket("US:U", **{**BR, "stop": 46, "stop_mode": "auto"})
        assert not r["ok"] and r["needs_confirm"] and r["warnings"][0].startswith("⛔")
        assert w.cfg.book_path.read_bytes() == before and not w.rule()
        r = S.save_bracket("US:U", **{**BR, "stop": 40.004, "stop_mode": "auto", "take_profit": 55, "tp_mode": "auto", "tp_shares": 10})
        assert r["ok"] and sorted(r["armed"]) == ["stop", "tp"] and r["stop"] == 40.0
        h = w.book()
        assert (h["stop"], h["stop_mode"], h["take_profit"], h["tp_shares"]) == (40.0, "auto", 55.0, 10) and h["shares"] == 40
        assert w.rule()["level"] == 40.0 and "PC가 꺼져" not in str(r) and "21시" in r["notes"][0]
        w.daily()
        assert w.rule("tp")["status"] == "resting"
        # 손절만 바꾸면 걸려 있는 익절은 그대로, 익절가를 바꾸면 옛 주문 취소
        stamp = w.rule("tp")["stamp"]
        full = {**BR, "stop": 41, "stop_mode": "auto", "take_profit": 55, "tp_mode": "auto", "tp_shares": 10}
        assert S.save_bracket("US:U", **full)["armed"] == ["stop"] and w.rule("tp")["stamp"] == stamp
        assert S.save_bracket("US:U", **{**full, "take_profit": 56})["armed"] == ["tp"] and w.orders()[0].status == "cancelled"
        # 알림으로 되돌리면 승인 해제
        assert S.save_bracket("US:U", **BR)["ok"] and not w.rule().get("armed_at") and w.book()["take_profit"] is None
        # 즉시 발동 확인 → 마지막 봉으로 발동
        r = S.save_bracket("US:U", **{**BR, "stop": 46, "stop_mode": "auto"}, confirm_immediate=True)
        assert r["ok"] and w.rule()["breach_ack"]
        w.daily()
        assert w.orders()[-1].kind == "stop"


def test_save_bracket_validation():
    with world() as w:
        for bad in ({"stop": -1}, {"stop": "x"}, {"stop_basis": "종가"}, {"tp_mode": "AUTO"}, {"tp_shares": 41, "take_profit": 50},
                    {"trail_atr_mult": 0.1}, {"stop": None, "stop_mode": "auto"}, {"take_profit": float("nan")}, {"tp_shares": 1.5}):
            r = S.save_bracket("US:U", **{**BR, **bad})
            assert not r["ok"] and r["errors"], bad
        assert not S.save_bracket("US:NONE", **BR)["ok"] and not S.save_bracket("bad", **BR)["ok"]
        w.bars.rows = {}
        assert not S.save_bracket("US:U", **{**BR, "stop_mode": "auto"})["ok"]     # 시세 없이는 승인 불가
        assert w.book()["stop_mode"] == "alert"
        assert S.save_bracket("US:U", **{**BR, "stop": 38})["ok"]                  # 알림 규칙 저장은 가능


def test_live_needs_explicit_consent():
    with world("live") as w:
        r = S.save_bracket("US:U", **{**BR, "stop_mode": "auto"})
        assert not r["ok"] and r["needs_confirm_live"] and not r["needs_confirm"] and w.book()["stop_mode"] == "alert"
        assert S.save_bracket("US:U", **{**BR, "stop": 38})["ok"]                  # 알림 규칙은 동의 불필요
        assert S.save_bracket("US:U", **{**BR, "stop_mode": "auto"}, confirm_live=True)["ok"]
        assert S.save_bracket("US:U", **{**BR, "stop_mode": "auto"})["armed"] == []       # 이미 승인된 내용 그대로면 재동의 불필요
        assert S.save_bracket("US:U", **{**BR, "stop": 38, "stop_mode": "auto"})["needs_confirm_live"]
        assert S.arm_rule("US:U", "stop")["ok"]
        assert S.disarm_rule("US:U")["ok"] and S.arm_rule("US:U", "stop")["needs_confirm_live"]


def test_arm_one_kind_does_not_arm_the_other():
    with world(h={"take_profit": 55.0, "tp_mode": "auto"}) as w:
        assert S.arm_rule("US:U", "stop")["ok"] and w.rule().get("armed_at") and not w.rule("tp").get("armed_at")


def test_unknown_order_must_be_acknowledged_before_rearm():
    with world("live") as w:
        assert S.save_bracket("US:U", **{**BR, "stop_mode": "auto"}, confirm_live=True)["ok"]
        w.add_bar(date(2026, 12, 22), 40, 40, 38, 39)
        w.next_day(date(2026, 12, 23))
        w.broker.next = "timeout"
        w.daily()
        r = S.arm_rule("US:U", "stop", confirm_live=True)
        assert not r["ok"] and any("확인되지 않은 주문" in x for x in r["warnings"])
        assert S.arm_rule("US:U", "stop", confirm_live=True, confirm_immediate=True)["ok"]
        w.daily()
        assert len(w.broker.sent) == 2 and w.orders()[0].status == "abandoned"


def test_suggest_bracket_r_definition():
    with world(h={"cost": 40.0, "stop": 35.0}) as w:                      # 손절 < 평단 → 평단 기준
        r = S.suggest_bracket("US:U")
        assert (r["r_basis"], r["tp_2r"], r["tp_3r"], r["breakeven"]) == ("cost", 50.0, 55.0, 40.0)
        assert r["stop_2_5atr"] < 45 and r["atr"] > 0
        with w.store.edit_book() as b:
            b.find("US:U")["stop"] = 41.0                                 # 이익 잠금 → 현재가 기준
        r = S.suggest_bracket("US:U")
        assert (r["r_basis"], r["tp_2r"], r["tp_3r"]) == ("price", 53.0, 57.0)
        with w.store.edit_book() as b:
            b.find("US:U")["stop"] = None
        r = S.suggest_bracket("US:U")
        assert r["tp_2r"] is None and r["tp_3r"] is None
        assert not S.suggest_bracket("US:X")["ok"]


def test_portfolio_matches_review_heat():
    import review
    with world() as w:
        hs = [World.h(stop_mode="alert"), World.h("005930", "KR", name="삼성전자", shares=120, cost=90000, stop=63735),
              World.h("NOSTOP", stop=None, shares=3), World.h("DEAD", shares=7)]
        w.write_book(hs)
        w.set_bars("KR:005930", [70000.0] * 20, end=date(2026, 12, 22))
        w.set_bars("US:NOSTOP", [10.0] * 20)
        w.cfg.portfolio_path.write_text('{"cash_krw": 50000, "cash_usd": 2500.0}', encoding="utf-8")
        p = S.portfolio()
        json.dumps(p)
        price = {x["ticker"]: x["price"] for x in p["positions"]}
        st, _ = review._account_heat([{"h": h, "price": price[h["ticker"]]} for h in hs], p["fx"], 50000, 2500.0)
        t = p["totals"]
        assert round(t["heat_pct"], 2) == st["heat_pct"] and round(t["open_risk_usd"]) == st["open_risk_usd"]
        assert price["DEAD"] is None and any("DEAD" in x or "유니티" in x for x in p["warnings"])    # 부분 결과
        u = p["positions"][0]
        assert u["pnl_pct"] == 125.0 and u["rule_state"]["stop"]["status"] == "alert" and u["armed"] == {"stop": False, "tp": False}
        assert S.price_history("US", "U").shape == (20, 5) and S.price_history("US", "NONE").empty


def test_portfolio_totals_and_rule_flags_for_screen():
    with world(h={"stop": 44.0}) as w:
        w.cfg.portfolio_path.write_text('{"cash_krw": 1460000, "cash_usd": 500}', encoding="utf-8")
        t = S.portfolio()["totals"]
        assert t["account_usd"] == 40 * 45 + 500 + 1000 and t["heat_cap_pct"] == 6.0
        w.cfg.account_state_path.write_text('{"cap_pct": 5}', encoding="utf-8")
        assert S.portfolio()["totals"]["heat_cap_pct"] == 5.0
        w.cfg.account_state_path.write_text("[", encoding="utf-8")
        assert S.portfolio()["totals"]["heat_cap_pct"] == 6.0             # 깨진 파일이 화면을 막지 않는다
        # 알림만 규칙이 이탈하면 breached로 알 수 있다(상태 코드는 alert 그대로)
        assert S.portfolio()["positions"][0]["rule_state"]["stop"]["breached"] is False
        w.add_bar(date(2026, 12, 22), 44, 44, 42, 43)
        w.next_day(date(2026, 12, 23))
        w.daily()
        r = S.portfolio()["positions"][0]["rule_state"]["stop"]
        assert r["status"] == "alert" and r["breached"] is True


def test_live_cash_comes_from_the_broker():
    old = '{"cash_krw": 9000, "cash_usd": 3000}'
    with world("live") as w:
        w.cfg.portfolio_path.write_text(old, encoding="utf-8")
        w.broker.cash = {"KRW": 21000.0, "USD": 23.5}
        p = S.portfolio()
        assert (p["totals"]["cash_krw"], p["totals"]["cash_usd"]) == (21000.0, 23.5)
        assert not any("현금" in x for x in p["warnings"])

        def down():
            raise B.BrokerError("연결 실패")
        w.broker.get_cash = down
        p = S.portfolio()                       # 못 읽으면 기록값 + 경고(조용히 옛 값을 보이지 않는다)
        assert p["ok"] and p["totals"]["cash_usd"] == 3000 and any("현금" in x for x in p["warnings"])
    with world("paper") as w:
        w.cfg.portfolio_path.write_text(old, encoding="utf-8")
        p = S.portfolio()
        assert p["totals"]["cash_usd"] == 3000 and not any("현금" in x for x in p["warnings"])


def test_portfolio_price_timeout_returns_partial():
    import time
    with world() as w:
        get = w.bars.get
        w.bars.get = lambda *a: (time.sleep(0.6), get(*a))[1]
        t0 = time.monotonic()
        p = S.portfolio(price_timeout=0.05)
        assert time.monotonic() - t0 < 0.5 and p["ok"] and p["positions"][0]["price"] is None
        assert "시간 초과" in p["positions"][0]["price_note"] and p["positions"][0]["shares"] == 40


def test_lookup_unlisted_ticker():
    with world() as w:
        w.set_bars("US:ZZAA", [50.0] * 20)
        r = S.lookup("us", "zzaa")
        assert r["ok"] and (r["key"], r["name"], r["price"], r["shares"]) == ("US:ZZAA", "ZZAA", 50.0, 0) and r["price_note"] == ""
        assert r["atr"] > 0 and r["stop_2_5atr"] == round(50 - 2.5 * r["atr"], 2)
        assert S.lookup("US", "U")["name"] == "유니티" and S.lookup("US", "U")["shares"] == 40
        json.dumps(r)
        for bad in (("US", "ZZNONE"), ("JP", "X"), ("KR", "12"), ("US", "")):
            assert S.lookup(*bad)["ok"] is False and S.lookup(*bad)["errors"], bad


def test_kill_reason_can_be_added_later():
    with world() as w:
        at = S.set_kill(True)["kill"]["at"]
        w.clock.sleep(300)
        k = S.set_kill(True, "시세 이상")["kill"]
        assert k == {"on": True, "reason": "시세 이상", "at": at}         # 정지 시각은 그대로
        assert S.set_kill(False)["kill"]["at"] != at
        w.clock.sleep(5)
        assert S.set_kill(True)["kill"]["at"] != at                       # 다시 정지하면 새 시각


def test_order_rows_carry_cost_level_stop():
    with world(h={"stop_mode": "auto"}) as w:
        assert S.arm_rule("US:U", "stop")["ok"]
        w.add_bar(date(2026, 12, 22), 40, 40, 38, 39)
        w.next_day(date(2026, 12, 23))
        w.daily()
        o = S.orders()[0]
        assert (o["kind"], o["cost"], o["level"], o["stop"]) == ("stop", 20.0, 39.5, None) and "39.50" in o["reason"]
        w.set_bars("US:ZZAA", [50.0] * 20, end=date(2026, 12, 22))
        r = S.submit_order(order(side="buy", ticker="ZZAA", limit_price=50.0, qty=2, stop=45), confirm=True, client_id="s")
        assert r["ok"] and r["order"]["stop"] == 45.0 and r["order"]["level"] is None
        json.dumps(S.orders())


def test_buy_carries_planned_take_profit():
    with world("live") as w:
        w.set_bars("US:ZZAA", [50.0] * 20)
        buy = order(side="buy", ticker="ZZAA", limit_price=50.0, qty=2, stop=45, take_profit=60.004)
        for bad in (50, 49, 45, "x", -1):                                 # 매수가 이하·손절가 이하·숫자 아님
            r = S.preview_order({**buy, "take_profit": bad})
            assert not r["ok"] and any("익절가" in e for e in r["errors"]), bad
        assert not S.submit_order({**buy, "take_profit": 49}, confirm=True, client_id="t0")["ok"] and not w.broker.sent
        r = S.submit_order(buy, confirm=True, client_id="t1")
        assert r["ok"] and (r["order"]["stop"], r["order"]["take_profit"]) == (45.0, 60.0)
        assert S.submit_order({**buy, "take_profit": None}, confirm=True, client_id="t2")["ok"]
        w.broker.fill("F1", price=50)
        w.daily()
        assert [o["take_profit"] for o in S.orders()] == [None, 60.0]
        assert w.book("US:ZZAA").get("take_profit") is None and not w.rule("tp", "US:ZZAA").get("armed_at")     # 엔진은 아무것도 하지 않는다


def test_sizing_exposes_formula_inputs():
    with world() as w:
        w.set_bars("US:ZZAA", [100.0] * 20)
        w.cfg.portfolio_path.write_text('{"account_usd": 10000, "risk_pct": 1, "max_pos_pct": 15, "cash_usd": 9000}', encoding="utf-8")
        w.broker.initial_cash = {"USD": 9000}
        z = S.preview_order(order(side="buy", ticker="ZZAA", limit_price=100.0, qty=1, stop=95.0))["sizing"]
        assert (z["account"], z["risk_pct"], z["max_pos_pct"], z["risk_per_share"]) == (10000, 1.0, 15.0, 5.0)
        assert z["shares"] == 15 and z["capped_by_max_position"]          # 1% ÷ $5 = 20주 → 비중 15% 상한에 15주
        q = S.sizing("US", 100.0, 95.0)                                   # 네트워크 없이 같은 값
        assert q["ok"] and {k: q[k] for k in z} == z and q["errors"] == []
        assert not S.sizing("US", 100.0, 101.0)["ok"] and not S.sizing("US", None, 95)["ok"] and not S.sizing("US", 100, 0)["ok"]


def test_holding_crud():
    with world() as w:
        r = S.save_holding({"ticker": "aapl", "market": "US", "name": "애플", "shares": 3, "cost": 190.5, "buy_date": "2026-03-02"}, create=True)
        assert r["ok"] and w.book("US:AAPL")["buy_date"] == "2026-03-02" and w.book("US:AAPL")["stop"] is None
        assert not S.save_holding({"ticker": "AAPL", "market": "US", "shares": 3, "cost": 1}, create=True)["ok"]
        for bad in ({"shares": 1.5, "market": "KR", "ticker": "005930"}, {"shares": 0}, {"cost": "x"}, {"buy_date": "2026-13-01"}, {"buy_date": "2027-01-01"}, {"ticker": "A B"},
                    {"market": "JP"}, {"market": "KR"}):
            assert not S.save_holding({"ticker": "MSFT", "market": "US", "shares": 1, "cost": 1, **bad}, create=True)["ok"], bad
        with w.store.edit_book() as b:
            b.find("US:AAPL")["planned_add"] = {"date": "2027-01-01"}
        assert S.save_holding({"ticker": "AAPL", "market": "US", "cost": 200}, create=False)["ok"]
        h = w.book("US:AAPL")
        assert h["cost"] == 200 and h["shares"] == 3 and h["planned_add"] and h["name"] == "애플"
        assert S.delete_holding("US:AAPL")["ok"] and w.book("US:AAPL") is None and not S.delete_holding("US:AAPL")["ok"]
        assert w.store.read_book().data["watch"]


def order(**k):
    return {"market": "US", "ticker": "U", "side": "sell", "qty": 5, "order_type": "limit", "limit_price": 45.0, "when": "next_open", **k}


def test_submit_is_idempotent_by_client_id():
    with world("live") as w:
        assert not S.submit_order(order(), confirm=False, client_id="t1")["ok"] and not w.broker.sent
        assert not S.submit_order(order(), confirm=True, client_id="")["ok"]
        a = S.submit_order(order(), confirm=True, client_id="t1")
        b = S.submit_order(order(), confirm=True, client_id="t1")
        assert a["ok"] and b["ok"] and b["duplicate"] and a["order"]["key"] == b["order"]["key"] == "manual:t1"
        assert len(w.broker.sent) == 1
        w.broker.next = "timeout"
        c = S.submit_order(order(), confirm=True, client_id="t2")
        d = S.submit_order(order(), confirm=True, client_id="t2")
        assert not c["ok"] and c["status"] == "unknown" and d["duplicate"] and len(w.broker.sent) == 2
        assert [o["key"] for o in S.orders()] == ["manual:t2", "manual:t1"]
        assert S.cancel_order("manual:t1")["ok"] and not S.cancel_order("manual:t2")["ok"] and not S.cancel_order("zzz")["ok"]
        assert [o["key"] for o in S.orders(open_only=True)] == ["manual:t2"]


def test_preview_sell_and_buy_guards():
    with world("live") as w:
        assert S.preview_order(order())["ok"]
        assert not S.preview_order(order(qty=41))["ok"] and not S.preview_order(order(qty=0))["ok"] and not S.preview_order(order(side="short"))["ok"]
        assert not S.preview_order(order(when="now"))["ok"]                       # 장 닫힘
        assert S.preview_order(order(limit_price=30))["needs_confirm"]            # 헐값 매도 확인
        assert not S.preview_order(order(order_type="market"))["ok"]              # 시초 시장가 미지원 어댑터
        buy = order(side="buy", ticker="AAPL", limit_price=100.0, qty=10, stop=95.0)
        w.set_bars("US:AAPL", [100.0] * 20)
        w.cfg.portfolio_path.write_text('{"account_usd": 10000, "risk_pct": 1, "max_pos_pct": 15}', encoding="utf-8")
        r = S.preview_order(buy)
        assert r["ok"] and r["est_notional"] == 1000 and r["sizing"]["shares"] == 15 and not r["needs_confirm"]
        assert not S.preview_order({**buy, "qty": 21})["ok"]                      # 1회 한도 $2,000
        w.broker.cash = {"USD": 10}
        assert not S.preview_order(buy)["ok"]
        w.broker.cash = {"USD": 1e4}
        w.cfg.account_state_path.write_text('{"block_new": true, "reasons": ["히트 8%"]}', encoding="utf-8")
        r = S.preview_order(buy)
        assert r["ok"] and "히트 8%" in r["needs_confirm"][0]
        S.set_kill(True, "점검")
        assert not S.preview_order(order())["ok"] and not S.submit_order(order(), confirm=True, client_id="k")["ok"]


def test_manual_buy_fill_updates_live_book():
    with world("live") as w:
        w.set_bars("US:AAPL", [100.0] * 20)
        r = S.submit_order(order(side="buy", ticker="AAPL", limit_price=100.0, qty=3, stop=90, name="애플"), confirm=True, client_id="b1")
        assert r["ok"]
        w.broker.fill("F1", price=99.5)
        w.daily()
        h = w.book("US:AAPL")
        assert (h["shares"], h["cost"], h["stop"], h["name"]) == (3, 99.5, 90.0, "애플") and not w.ledger()


def test_sync():
    with world() as w:
        assert S.sync_preview()["supported"] is False and not S.sync_apply()["ok"]
    with world("live") as w:
        w.write_book([World.h(), World.h("GONE", shares=5)])
        w.broker.positions = {"US:U": 400, "US:NEW": 7}
        d = {x["key"]: x["kind"] for x in S.sync_preview()["diffs"]}
        assert d == {"US:U": "qty", "US:NEW": "new", "US:GONE": "closed"}
        assert len(S.sync_apply(["US:U"])["applied"]) == 1 and w.book()["shares"] == 400 and w.book("US:GONE")
        assert S.sync_apply()["ok"] and w.book("US:GONE") is None and w.book("US:NEW")["shares"] == 7
        assert S.sync_preview()["diffs"] == [] and w.store.read_book().data["watch"]


def test_sync_does_not_double_count_fills():
    with world("live") as w:
        S.submit_order(order(qty=10), confirm=True, client_id="s1")
        w.broker.fill("F1", price=45)                                     # 증권사 30주, 장부는 아직 40주
        assert S.sync_apply()["ok"]
        w.daily()
        assert w.book()["shares"] == 30


def test_exceptions_become_errors():
    with world() as w:
        w.cfg.book_path.write_text("{", encoding="utf-8")
        for r in (S.portfolio(), S.save_holding({}, create=True), S.delete_holding("US:U"), S.save_bracket("US:U", **BR),
                  S.preview_order(order()), S.run_daily(), S.suggest_bracket("US:U")):
            assert r["ok"] is False and r["errors"]
        w.cfg.journal_path.mkdir()
        assert S.orders() == []


def cli(*a):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = trader.main(list(a))
    return code, buf.getvalue()


def test_cli():
    with world() as w:
        code, out = cli("status")
        assert code == 0 and "페이퍼" in out
        assert cli("arm", "--ticker", "u", "--kind", "stop")[0] == 0 and w.rule()["armed_at"]
        assert cli("arm", "--ticker", "u", "--kind", "tp")[0] == 1                  # 익절가 없음
        w.add_bar(date(2026, 12, 22), 40, 40, 38, 39)
        w.next_day(date(2026, 12, 23))
        code, out = cli("daily", "--dry-run")
        assert code == 0 and "냈을 주문 1건" in out and not w.orders()
        code, out = cli("daily")
        assert code == 0 and "🧪[페이퍼]" in out and len(w.orders()) == 1
        assert "stop sell 40주" in cli("orders", "--open")[1]
        assert cli("disarm", "--ticker", "U")[0] == 0 and w.orders()[0].status == "cancelled"
        args = ("order", "--ticker", "U", "--market", "US", "--side", "sell", "--qty", "1", "--limit", "39", "--when", "next_open")
        assert cli(*args)[0] == 0 and len(w.orders()) == 1                          # --yes 없으면 검토만
        assert cli(*args, "--yes")[0] == 0 and cli(*args, "--yes")[0] == 0 and len(w.orders()) == 3
        assert cli("kill", "on", "--reason", "점검")[0] == 0 and cli(*args, "--yes")[0] == 1 and cli("kill", "off")[0] == 0
        assert cli("sync")[0] == 0
        w.clock.now = utc(2026, 12, 23, 22)
        assert cli("watch")[0] == 0
    with world("live") as w:
        assert cli("arm", "--ticker", "U", "--kind", "stop")[0] == 1
        assert cli("arm", "--ticker", "U", "--kind", "stop", "--confirm-live")[0] == 0
    S.deps.config = lambda: load_config({"TRADING_MODE": "live", "TRADING_DATA_DIR": str(ROOT / "nope")}, ROOT)
    try:
        assert cli("status")[0] == 2 and cli("watch")[0] == 2
    finally:
        S.deps.reset()


def test_watch_status_flag():
    with world() as w:
        with w.store.edit_state() as st:
            st["watch"] = {"pid": 1, "last_tick": (w.clock() - timedelta(seconds=30)).isoformat()}
        assert S.status()["watch"]["running"]
        w.clock.sleep(600)
        assert not S.status()["watch"]["running"]


if __name__ == "__main__":
    run(globals(), "서비스·CLI")
