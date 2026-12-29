"""엔진 시나리오(FakeBroker + 가짜 봉 + 주입한 시각).  python tests/test_trading_engine.py

별도 언급이 없으면 now = 2026-12-22 21:00 KST: 미국 12/21 봉까지 완료, 12/22 정규장 개장 전."""
from datetime import date, timedelta

from _trading_helpers import ALL, B, World, run, utc
from screener.trading.journal import Journal

D18, D21, D22, D23, D24, D28 = (date(2026, 12, d) for d in (18, 21, 22, 23, 24, 28))
FLAT = [45.0] * 20


def armed(mode="live", closes=FLAT, kind="stop", h=None, **env):
    """12/22 21:00에 승인된 상태에서 시작. 이후 add_bar로 새 봉을 더한다."""
    w = World(mode, holdings=[World.h(**(h or {}))], **env)
    w.set_bars(closes=closes)
    if kind:
        w.arm(kind)
    return w


def breach(w, close=39.0, day=D22, now=D23):
    w.add_bar(day, 44, 44.5, close - 0.5, close)
    w.next_day(now)


# ---------------------------------------------------------------- 손절
def test_close_stop_reserves_next_open_and_fills():
    w = armed()
    w.daily()
    assert not w.broker.sent
    breach(w)
    w.daily()
    r, = w.broker.sent
    assert (r.side, r.qty, r.when, r.order_type, r.limit_price) == ("sell", 40, "next_open", "limit", 37.83)   # 39 × 0.97
    assert w.rule()["status"] == "working" and w.book()["shares"] == 40
    w.daily()
    w.daily()
    assert len(w.broker.sent) == 1                                        # 같은 날 여러 번 돌려도 주문 1건
    w.clock.now = utc(2026, 12, 23, 14, 31)
    w.broker.fill("F1", price=38.5)
    w.next_day(D24)
    w.add_bar(D23, 38.5, 39, 38, 38.2)
    w.daily()
    assert w.book() is None and w.store.read_book().data["watch"] == [{"ticker": "NVO"}]
    t, = w.ledger()
    assert {k: t[k] for k in ("date", "ticker", "name", "market", "qty", "buy", "sell")} == {
        "date": "2026-12-23", "ticker": "U", "name": "유니티", "market": "US", "qty": 40, "buy": 20.0, "sell": 38.5}
    w.daily()
    assert len(w.ledger()) == 1 and len(w.broker.sent) == 1 and "US:U" not in w.store.read_state()["rules"]
    assert sum("체결 40주" in m for m in w.msgs) == 1 and all(m.startswith("🔴[실전]") for m in w.msgs)


def test_caps_shape_the_order():
    w = armed()
    w.broker.caps = B.Capabilities(market_order=ALL, next_open_market=ALL, next_open_limit=ALL, sellable_qty=True)
    breach(w)
    w.daily()
    assert (w.broker.sent[0].order_type, w.broker.sent[0].when) == ("market", "next_open")
    # 예약 불가 → 주문 없이 대기, 감시가 개장 뒤 제출
    w = armed()
    w.broker.caps = B.Capabilities(market_order={}, next_open_market={}, next_open_limit={}, sellable_qty=True)
    breach(w)
    w.daily()
    assert not w.broker.sent and w.rule()["status"] == "triggered" and "감시" in w.rule()["detail"]
    w.clock.now, w.broker.quotes = utc(2026, 12, 23, 14, 31), {"US:U": 38.0}
    w.eng().run_watch(15, max_ticks=1)
    r, = w.broker.sent
    assert (r.when, r.order_type, r.limit_price) == ("now", "limit", 37.81)    # 38 × 0.995
    # 정규장 중 점검이면 즉시 시장가
    w = armed()
    breach(w)
    w.clock.now, w.broker.quotes = utc(2026, 12, 23, 15), {"US:U": 38.0}
    w.daily()
    assert (w.broker.sent[0].order_type, w.broker.sent[0].when) == ("market", "now")


def test_stale_quote_blocks_then_recovers():
    w = armed()
    breach(w)
    w.clock.now = utc(2026, 12, 23, 15)
    w.broker.quotes = {"US:U": B.Quote("US", "U", 38.0, w.clock.now - timedelta(minutes=5))}
    w.daily()
    assert not w.broker.sent and w.rule()["pending"]["blocked"] == "quote"
    w.broker.quotes = {"US:U": 38.0}
    w.daily()
    assert len(w.broker.sent) == 1


def test_alert_only_paths_never_order():
    # 알림 모드
    w = armed(kind=None, h={"stop_mode": "alert"})
    breach(w)
    w.daily()
    assert not w.broker.sent and sum("알림만" in m for m in w.msgs) == 1
    w.add_bar(D23, 38, 38.5, 37, 38)
    w.next_day(D24)
    w.daily()
    assert len(w.msgs) == 1                                               # 이탈 지속은 다시 알리지 않는다
    # auto지만 이 모드에서 미승인
    w = armed(kind=None)
    breach(w)
    w.daily()
    assert not w.broker.sent and "승인되지 않음" in w.msgs[0]
    # 승인가 ≠ 장부가(파일 직접 수정)
    w = armed()
    with w.store.edit_book() as b:
        b.find("US:U")["stop"] = 395.0
    breach(w)
    w.daily()
    assert not w.broker.sent and "재승인" in w.msgs[0]


def test_no_retroactive_trigger_and_breach_ack():
    w = armed(closes=[45.0] * 19 + [39.0])                                # 승인 전부터 이탈
    w.daily()
    assert not w.broker.sent
    w = armed(closes=[45.0] * 19 + [39.0], kind=None)
    w.arm(breach_ack=True)
    w.daily()
    assert len(w.broker.sent) == 1


def test_kill_switch():
    w = armed()
    breach(w)
    with w.store.edit_state() as st:
        st["kill"] = {"on": True, "reason": "휴가", "at": None}
    w.daily()
    w.daily()
    assert not w.broker.sent and sum("휴가" in m for m in w.msgs) == 1
    with w.store.edit_state() as st:
        st["kill"]["on"] = False
    w.daily()
    assert len(w.broker.sent) == 1                                        # 같은 봉이면 풀리는 즉시 집행
    # 킬 동안 가격이 회복됐으면 옛 트리거로 팔지 않는다
    w = armed()
    breach(w)
    with w.store.edit_state() as st:
        st["kill"]["on"] = True
    w.daily()
    w.add_bar(D23, 40, 46, 40, 45)
    w.next_day(D24)
    with w.store.edit_state() as st:
        st["kill"]["on"] = False
    w.daily()
    assert not w.broker.sent and w.rule()["status"] == "armed" and "해소" in w.msgs[-1]


def test_qty_mismatch_and_positions_error():
    w = armed()
    breach(w)
    w.broker.positions["US:U"] = 400
    w.daily()
    assert not w.broker.sent and any("수량 불일치" in m for m in w.msgs)
    w.broker.positions["US:U"] = 40
    w.broker.positions_error = True
    w.daily()
    assert not w.broker.sent
    w.broker.positions_error = False
    w.daily()
    assert len(w.broker.sent) == 1                                        # 해소되면 밀린 손절을 집행


def test_daily_limit():
    w = armed(TRADING_MAX_AUTO_ORDERS_PER_DAY="0")
    breach(w)
    w.daily()
    assert not w.broker.sent and "한도" in w.rule()["detail"]


def test_catch_up_oldest_first():
    w = armed()
    w.add_bar(D22, 44, 44, 38, 38.5)
    w.add_bar(D23, 44, 46, 44, 45.5)                                      # 회복했어도 손절은 집행한다
    w.next_day(D24)
    w.daily()
    assert len(w.broker.sent) == 1 and w.rule()["pending"]["bar_date"] == "2026-12-22"


def test_partial_bar_and_holiday():
    w = armed()
    w.add_bar(D22, 44, 44, 30, 30)
    w.clock.now = utc(2026, 12, 22, 16)                                   # 12/22 장중 부분봉
    w.broker.quotes = {"US:U": 30.0}
    w.daily()
    assert not w.broker.sent
    # 12/24(조기 폐장) 이탈 → 12/25 점검 → 다음 세션은 12/28(월)
    w = armed()
    for d in (D22, D23):
        w.add_bar(d, 45, 45, 45, 45)
    w.add_bar(D24, 40, 40, 38, 38)
    w.next_day(date(2026, 12, 25))
    w.daily()
    assert w.orders()[0].session == "2026-12-28"


def test_stale_data_is_not_judged():
    w = armed()
    w.next_day(D28)                                                       # 12/21 이후 봉 없음(3거래일)
    w.daily()
    w.daily()
    assert sum("판정 불가" in m for m in w.msgs) == 1 and not w.broker.sent


def test_expired_stop_retries_then_gives_up():
    w = armed(TRADING_MAX_EXIT_RETRIES="1")
    breach(w)
    w.daily()
    w.broker.expire("F1")
    w.add_bar(D23, 36, 36, 35, 35)
    w.next_day(D24)
    w.daily()
    assert len(w.broker.sent) == 2 and w.broker.sent[1].client_key.split(":")[4] == "2026-12-22#2"
    assert w.broker.sent[1].limit_price == 33.95                          # 새 종가 기준
    w.broker.expire("F2")
    w.add_bar(D24, 34, 34, 33, 33)
    w.next_day(D28)
    w.daily()
    assert len(w.broker.sent) == 2 and w.rule()["status"] == "error" and any("멈췄습니다" in m for m in w.msgs)


def test_reject_waits_for_next_run():
    w = armed()
    breach(w)
    w.broker.next = "reject"
    w.daily()
    assert len(w.broker.sent) == 1 and w.rule()["status"] == "triggered" and any("증거금" in m for m in w.msgs)
    w.clock.sleep(600)
    w.daily()
    assert len(w.broker.sent) == 2 and w.rule()["status"] == "working"


def test_partial_fill_then_expiry():
    w = armed()
    breach(w)
    w.daily()
    w.clock.now = utc(2026, 12, 23, 15)
    w.broker.fill("F1", 15, 38.0)
    w.daily()
    assert w.book()["shares"] == 25 and [t["qty"] for t in w.ledger()] == [15]
    w.broker.fill("F1", 5, 37.0)
    w.broker.expire("F1")
    w.add_bar(D23, 38, 38, 36, 36)
    w.next_day(D24)
    w.daily()
    assert w.book()["shares"] == 20 and [(t["qty"], t["sell"]) for t in w.ledger()] == [(15, 38.0), (5, 37.0)]
    assert w.broker.sent[1].qty == 20


# ---------------------------------------------------------------- 결과 불명·크래시
def test_unknown_outcome_is_never_resent():
    w = armed()
    breach(w)
    w.broker.next = "timeout"
    w.daily()
    for d in (D23, D24):
        w.add_bar(d, 38, 38, 37, 37)
        w.next_day(d + timedelta(days=1))
        w.daily()
    assert len(w.broker.sent) == 1 and w.rule()["status"] == "error"
    assert sum("다시 보내지 않습니다" in m for m in w.msgs) == 1


def test_unknown_but_accepted_is_adopted():
    w = armed()
    breach(w)
    w.broker.next = "timeout_accepted"
    w.daily()
    assert len(w.broker.sent) == 1 and w.rule()["status"] == "working" and w.orders()[0].order_id == "F1"
    w.clock.now = utc(2026, 12, 23, 15)
    w.broker.fill("F1", price=38)
    w.daily()
    assert w.book() is None and len(w.ledger()) == 1


def test_unexpected_exception_is_unknown():
    w = armed()
    breach(w)
    w.broker.next = ZeroDivisionError()
    w.daily()
    w.daily()
    assert len(w.broker.sent) == 1 and w.rule()["status"] == "error"


def test_crash_between_intent_and_submit():
    class Crash(BaseException):
        pass

    w = armed()
    breach(w)
    real = w.broker.place_order

    def die(req):
        real(req)
        raise Crash
    w.broker.place_order = die
    try:
        w.eng().run_daily()
    except Crash:
        pass
    w.broker.place_order = real
    assert w.orders()[0].status == "unknown"
    w.daily()
    assert len(w.broker.sent) == 1 and w.rule()["status"] == "working"    # 증권사에서 찾아 채택, 재전송 없음


def test_crash_while_booking_fill():
    """장부는 썼는데 book_done 전에 죽은 경우·장부를 쓰기 전에 죽은 경우 모두 정확히 한 번 반영."""
    from screener.trading import store as S
    for stage in ("before_book", "after_book"):
        w = armed()
        breach(w)
        w.daily()
        w.clock.now = utc(2026, 12, 23, 15)
        w.broker.fill("F1", 15, 38.0)
        e = w.eng()
        orig_append, orig_write = e.journal.append, S.write_json

        class Crash(BaseException):
            pass

        def append(ev, key, **f):
            if ev == "book_done":
                raise Crash
            orig_append(ev, key, **f)
            if ev == "book_begin" and stage == "before_book":
                raise Crash
        e.journal.append = append
        try:
            e.run_daily()
            raise AssertionError("크래시가 나야 한다")
        except Crash:
            pass
        assert S.write_json is orig_write
        w.daily()
        w.daily()
        assert w.book()["shares"] == 25, stage
        assert [t["qty"] for t in w.ledger()] == [15], stage


# ---------------------------------------------------------------- 익절
TP = {"stop_mode": "alert", "take_profit": 50.0, "tp_mode": "auto"}


def test_tp_resting_cycle():
    w = armed(kind="tp", h={**TP, "tp_shares": 10})
    w.daily()
    r, = w.broker.sent
    assert (r.qty, r.limit_price, r.when, r.order_type) == (10, 50.0, "next_open", "limit") and w.rule("tp")["status"] == "resting"
    w.daily()
    assert len(w.broker.sent) == 1
    w.broker.expire("F1")
    w.add_bar(D22, 45, 47, 44, 46)
    w.next_day(D23)
    w.daily()
    assert len(w.broker.sent) == 2 and w.orders()[1].session == "2026-12-23"       # 만료 → 재걸기
    w.clock.now = utc(2026, 12, 23, 15)
    w.broker.fill("F2", price=50.0)
    w.add_bar(D23, 47, 51, 47, 49)
    w.next_day(D24)
    w.daily()
    assert w.book()["shares"] == 30 and w.rule("tp")["status"] == "done"
    assert w.ledger()[0]["sell"] == 50.0 and w.ledger()[0]["qty"] == 10
    w.daily()
    assert len(w.broker.sent) == 2                                        # 다 팔았으면 다시 걸지 않는다
    assert sum("주문 접수" in m for m in w.msgs) == 1                      # 매일 재걸기는 한 번만 알린다


def test_tp_partial_then_remaining():
    w = armed(kind="tp", h={**TP, "tp_shares": 10})
    w.daily()
    w.clock.now = utc(2026, 12, 22, 15)
    w.broker.fill("F1", 4, 50)
    w.broker.expire("F1")
    w.add_bar(D22, 45, 50, 45, 46)
    w.next_day(D23)
    w.daily()
    assert w.broker.sent[1].qty == 6 and w.book()["shares"] == 36


def test_tp_late_and_close_basis():
    # 걸린 주문 없이 고가만 닿음 → 알림만
    w = armed(kind=None, h={**TP, "tp_mode": "alert"})
    w.add_bar(D22, 45, 51, 45, 46)
    w.next_day(D23)
    w.daily()
    assert not w.broker.sent and "사후 확인" in w.msgs[0]
    # 종가 기준 익절
    w = armed(kind="tp", h={**TP, "tp_basis": "close", "tp_shares": 10})
    w.daily()
    assert not w.broker.sent
    w.add_bar(D22, 45, 51, 45, 50.5)
    w.next_day(D23)
    w.daily()
    assert w.broker.sent[0].qty == 10 and w.broker.sent[0].limit_price == 48.98


def test_kr_tp_above_limit_up_not_sent():
    h = World.h("005930", "KR", name="삼성전자", stop=40000, stop_mode="alert", take_profit=100000, tp_mode="auto")
    w = World(holdings=[h])
    w.set_bars("KR:005930", [70000.0] * 20, end=D22)
    w.arm("tp", "KR:005930")
    w.daily()
    assert not w.broker.sent and "상한가" in w.rule("tp", "KR:005930")["detail"]


def both(w=None, **env):
    w = armed(kind="tp", h={"take_profit": 50.0, "tp_mode": "auto"}, **env)
    w.arm("stop")
    w.daily()
    assert len(w.broker.sent) == 1 and w.rule("tp")["status"] == "resting"
    return w


def test_stop_cancels_resting_tp_first():
    w = both()
    breach(w)
    w.daily()
    assert w.broker.cancels == ["F1"] and w.broker.sent[1].qty == 40 and w.rule()["status"] == "working"
    assert w.orders()[0].status == "cancelled"
    w.daily()
    assert len(w.broker.sent) == 2                                        # 손절 중엔 익절을 다시 걸지 않는다


def test_stop_when_cancel_unconfirmed():
    for mode in ("stuck", "fail"):
        w = both()
        w.broker.orders["F1"]["qty"] = 40
        with w.store.edit_book() as b:                                    # 익절이 일부만 잡고 있는 상황
            b.find("US:U")["shares"] = 100
        w.broker.positions["US:U"] = 100
        w.broker.cancel_mode = mode
        breach(w)
        w.daily()
        assert w.broker.sent[1].qty == 60, mode                           # 매도 가능 수량만
        assert any("취소가 확인되지 않아" in m for m in w.msgs)
    w = both()
    w.broker.cancel_mode = "stuck"
    breach(w)
    w.daily()
    assert len(w.broker.sent) == 1 and w.rule()["status"] == "triggered"  # 전량 묶임 → 보류(이중 매도 금지)


def test_tp_filled_during_cancel():
    w = both()
    w.broker.cancel_mode = "filled"
    breach(w)
    w.daily()
    assert len(w.broker.sent) == 1 and w.book() is None and w.ledger()[0]["qty"] == 40


def test_disarm_and_level_change_cancel_orphan():
    w = armed(kind="tp", h=TP)
    w.daily()
    with w.store.edit_book() as b:
        b.find("US:U")["take_profit"] = 55.0
    w.daily()
    assert w.broker.cancels == ["F1"] and len(w.broker.sent) == 1


def test_external_cancel_suspends():
    w = armed(kind="tp", h=TP)
    w.daily()
    w.broker.orders["F1"]["status"] = B.ST_CANCELLED
    w.daily()
    assert w.rule("tp")["status"] == "suspended" and len(w.broker.sent) == 1
    w.arm("tp")
    w.daily()
    assert len(w.broker.sent) == 2


# ---------------------------------------------------------------- 트레일링
def test_trailing_ratchets_up_only():
    w = armed(closes=[45.0] * 30, h={"trail_atr_mult": 2.5})
    a = w.eng().bars.get("US", "U", w.clock()).atr
    want = int((45 - 2.5 * a) * 100) / 100
    w.daily()
    assert w.book()["stop"] == want == w.rule()["level"] and want > 39.5
    w.add_bar(D22, 44, 44.5, 43.5, 44)                                    # 하락 → 유지
    w.next_day(D23)
    w.daily()
    assert w.book()["stop"] == want and not w.broker.sent
    w.add_bar(D23, 50, 50.5, 49.5, 50)
    w.next_day(D24)
    w.daily()
    up = w.book()["stop"]
    assert up > want and w.rule()["level"] == up                          # 승인가도 함께 → 계속 자동
    w.add_bar(D24, 44, 44, 42, 42)
    w.next_day(D28)
    w.daily()
    assert len(w.broker.sent) == 1


def test_trailing_not_applied_to_older_bars():
    """캐치업: 나중 봉으로 올린 손절가를 앞선 봉에 소급하지 않는다."""
    w = armed(closes=[45.0] * 30, h={"trail_atr_mult": 1.0})
    w.add_bar(D22, 45, 45.5, 44.5, 45)
    w.add_bar(D23, 60, 60.5, 59.5, 60)
    w.next_day(D24)
    w.daily()
    assert w.book()["stop"] > 45 and not w.broker.sent


# ---------------------------------------------------------------- G11 기업행위
def rescaled(w, k):
    w.bars.rows["US:U"] = [(r[0], *(x * k for x in r[1:])) for r in w.bars.rows["US:U"]]


def test_split_no_fake_stop():
    for how in ("rewritten", "adj", "raw"):
        w = armed()
        if how == "rewritten":                                            # 과거 봉까지 새 단위로 다시 쓰임
            w.add_bar(D22, 45, 45.5, 44.5, 45)
            rescaled(w, 0.1)
        elif how == "adj":                                                # 원주가는 불연속, 수정주가만 연속
            w.bars.rows["US:U"] = [(*r, r[4] / 10) for r in w.bars.rows["US:U"]] + [(D22, 4.5, 4.55, 4.45, 4.5, 4.5)]
        else:                                                             # 소스가 아직 조정하지 않음
            w.add_bar(D22, 4.5, 4.55, 4.45, 4.5)
        w.next_day(D23)
        w.daily()
        w.daily()
        assert not w.broker.sent and w.rule()["status"] == "suspended", how
        assert sum("기업행위 감지" in m for m in w.msgs) == 1, how
        # 새 단위로 고치고 재승인 → 정상 동작
        with w.store.edit_book() as b:
            b.find("US:U").update(stop=3.95, shares=400)
        w.broker.positions["US:U"] = 400
        w.arm()
        w.daily()
        assert not w.broker.sent and w.rule()["status"] == "armed", how
        w.add_bar(D23, 4.4, 4.4, 3.8, 3.9)
        if how == "adj":
            w.bars.rows["US:U"][-1] += (3.9,)
        w.next_day(D24)
        w.daily()
        assert w.broker.sent[0].qty == 400, how


def test_reverse_split_no_fake_tp():
    # 익절 지정가가 걸린 채 1:10 병합 → 옛 단위 주문 취소, 새로 걸지 않음
    w = armed(kind="tp", h=TP)
    w.daily()
    w.add_bar(D22, 45, 45.5, 44.5, 45)
    rescaled(w, 10)
    w.next_day(D23)
    w.daily()
    assert w.broker.cancels == ["F1"] and len(w.broker.sent) == 1 and w.rule("tp")["status"] == "suspended"
    # 페이퍼: 새 단위 고가 455로 익절 50이 '체결'되면 안 된다
    w = armed("paper", kind="tp", h=TP)
    w.daily()
    w.add_bar(D22, 45, 45.5, 44.5, 45)
    rescaled(w, 10)
    w.next_day(D23)
    w.daily()
    assert w.orders()[0].status == "cancelled" and w.orders()[0].filled_qty == 0


def test_corporate_action_warns_alert_rules():
    w = armed(kind=None, h={"stop_mode": "alert"})
    w.daily()
    w.add_bar(D22, 45, 45.5, 44.5, 45)
    rescaled(w, 0.1)
    w.next_day(D23)
    r = w.daily()
    assert len(w.msgs) == 1 and "기업행위 감지" in w.msgs[0] and "손절 발동" not in w.msgs[0]
    assert "기업행위" in r["holdings"][0]["text"]


def test_presplit_level_on_first_sight():
    """처음 보는 장부 가격이 이미 옛 단위일 때(분할을 모르는 장부) — 가짜 이탈 알림도, 승인도 없다."""
    from _trading_helpers import raises
    from screener.trading.store import StoreError
    w = armed(kind=None, closes=[100.0 + i % 90 for i in range(200)], h={"stop": 1600.0, "stop_mode": "auto"})
    w.daily()
    w.daily()
    assert len(w.msgs) == 1 and "분할·병합 전 단위" in w.msgs[0] and "손절 발동" not in w.msgs[0]
    raises(StoreError, w.arm, breach_ack=True)
    with w.store.edit_book() as b:
        b.find("US:U").update(stop=90.0)
    w.arm()
    w.daily()
    assert w.rule()["status"] == "armed" and not w.broker.sent
    w = armed(kind=None, closes=[1000.0] * 100, h={"stop_mode": "alert", "stop": 900, "take_profit": 50.0})
    w.daily()
    assert "분할·병합 전 단위" in w.msgs[0] and "익절" not in w.msgs[0].split("—")[0]


# ---------------------------------------------------------------- 페이퍼
def test_paper_never_touches_book_quantities():
    w = armed("paper", kind="tp", h={"take_profit": 46.0, "tp_mode": "auto", "tp_shares": 10})
    w.arm("stop")
    before = w.cfg.book_path.read_bytes()
    w.daily()
    w.add_bar(D22, 45, 47, 44, 46)                                        # 익절 체결
    w.next_day(D23)
    w.daily()
    assert w.rule("tp")["status"] == "done" and w.broker.get_positions()[0].qty == 30
    w.add_bar(D23, 45, 45, 38, 39)                                        # 손절 발동 → 남은 30주만
    w.next_day(D24)
    w.daily()
    assert w.orders()[-1].qty == 30
    w.add_bar(D24, 38.5, 39, 38, 38.5)
    w.next_day(D28)
    w.daily()
    w.daily()
    o = w.orders()[-1]
    assert (o.status, o.avg_fill_price) == ("filled", 38.5) and w.rule()["status"] == "done" and len(w.orders()) == 2
    assert w.cfg.book_path.read_bytes() == before and not w.cfg.ledger_path.exists()
    assert all(m.startswith("🧪[페이퍼]") for m in w.msgs)


def test_paper_broker_rules():
    w = World("paper")
    w.set_bars(closes=FLAT)
    pb, R = w.broker, B.OrderRequest
    assert pb.place_order(R("US", "U", "sell", 5, "market")).status == "rejected"          # 장 닫힘
    w.clock.now, w.quotes.prices = utc(2026, 12, 22, 15), {"US:U": 45.0}
    a = pb.place_order(R("US", "U", "sell", 5, "market"))
    assert a.status == "filled" and pb.get_order(a.order_id).avg_fill_price == 45
    assert pb.get_order(pb.place_order(R("US", "U", "sell", 5, "limit", 44.0)).order_id).avg_fill_price == 45
    wait = pb.place_order(R("US", "U", "sell", 5, "limit", 46.0))
    assert wait.status == "new" and pb.get_positions()[0].sellable_qty == 25
    assert pb.place_order(R("US", "U", "sell", 26, "limit", 46.0)).status == "rejected"    # 초과 매도 금지
    assert pb.place_order(R("KR", "005930", "buy", 1, "limit", 63735, "next_open")).status == "rejected"   # 호가
    nx = [pb.place_order(R("US", "U", "sell", 1, t, p, "next_open")).order_id
          for t, p in (("market", None), ("limit", 44.0), ("limit", 47.0), ("limit", 60.0))]
    w.add_bar(D22, 50, 51, 44, 50)                                        # 지정가 46 대기분: 고가 51 ≥ 46 → 46에 체결
    w.add_bar(D23, 45, 48, 44, 45)
    w.clock.now = utc(2026, 12, 24, 12)
    s = {"US:U": w.bars.get("US", "U", w.clock())}
    assert pb.process(s) == 5 and pb.process(s) == 0
    assert pb.get_order(wait.order_id).avg_fill_price == 46
    assert [(pb.get_order(i).status, pb.get_order(i).avg_fill_price) for i in nx] == [
        ("filled", 45), ("filled", 45), ("filled", 47), ("expired", None)]
    assert pb.cancel_order(nx[0]).status == "rejected"
    # 장부 수량이 바뀌면 차이만큼 따라간다(40→50: 페이퍼 22주 → 32주)
    with w.store.edit_book() as b:
        b.find("US:U")["shares"] = 50
    assert pb.get_positions()[0].qty == 32
    # 매수: 가상 현금
    assert pb.place_order(R("US", "ZZ", "buy", 10**6, "limit", 10.0, "next_open")).status == "rejected"


# ---------------------------------------------------------------- 모드·동시성·설정
def test_modes_are_isolated():
    w = armed("paper")
    env = {"TRADING_DATA_DIR": str(w.dir), "TRADING_MODE": "live", "TRADING_LIVE_ACK": "REAL-MONEY"}
    from _trading_helpers import KEYS, ROOT, FakeBroker, load_config
    from screener.trading.engine import Engine
    cfg = load_config({**env, **KEYS}, ROOT)
    fb = FakeBroker(w.clock)
    fb.positions = {"US:U": 40}
    breach(w)
    msgs = []
    r = Engine(cfg, fb, bars=w.bars, clock=w.clock, notifier=msgs.append).run_daily()
    assert r["ok"] and not fb.sent and "승인되지 않음" in msgs[0]          # 페이퍼 승인은 실전에서 무효
    w.daily()
    assert len(w.orders()) == 1                                           # 페이퍼는 페이퍼대로 주문
    assert not Journal(cfg.journal_path, w.clock).orders()                # 실전 저널에는 아무것도 없다


def test_mock_updates_mock_book_only():
    w = armed("mock")
    (w.dir / "holdings.json").write_text('{"holdings": []}', encoding="utf-8")
    breach(w)
    w.daily()
    w.clock.now = utc(2026, 12, 23, 15)
    w.broker.fill("F1", price=38)
    w.daily()
    assert w.book() is None and not w.cfg.ledger_path.exists()
    assert (w.dir / "holdings.json").read_text(encoding="utf-8") == '{"holdings": []}'


def test_config_error_alerts_without_orders():
    from _trading_helpers import ROOT, load_config
    from screener.trading.engine import Engine
    w = armed()
    breach(w)
    cfg = load_config({"TRADING_DATA_DIR": str(w.dir), "TRADING_MODE": "live"}, ROOT)
    msgs = []
    r = Engine(cfg, w.broker, bars=w.bars, clock=w.clock, notifier=msgs.append).run_daily()
    assert r["config_errors"] and not w.broker.sent and "설정 오류" in msgs[0] and "손절 발동" in msgs[0]


def test_dry_run_has_no_side_effects():
    for mode in ("paper", "live"):
        w = armed(mode)
        breach(w)
        snap = {p.name: p.read_bytes() for p in w.dir.iterdir()}
        r = w.eng().run_daily(dry_run=True)
        assert r["ok"] and len(r["orders"]) == 1 and r["orders"][0]["qty"] == 40 and not w.msgs
        assert {p.name: p.read_bytes() for p in w.dir.iterdir()} == snap, mode
        if mode == "live":
            assert not w.broker.sent
        w.daily()
        assert len(w.orders()) == 1


def test_engine_lock_and_corrupt_files():
    import threading
    from screener.trading.store import file_lock
    w = armed(TRADING_LOCK_TIMEOUT_SEC="0")
    hold, go = threading.Event(), threading.Event()

    def holder():
        with file_lock(w.cfg.engine_lock_path, 1):
            hold.set()
            go.wait(10)
    t = threading.Thread(target=holder)
    t.start()
    hold.wait(5)
    r = w.eng().run_daily()
    go.set()
    t.join()
    assert r["skipped"] and not r["ok"]
    w.cfg.state_path.write_text("{", encoding="utf-8")
    breach(w)
    r = w.eng().run_daily()
    assert not r["ok"] and not w.broker.sent and "점검 실패" in w.msgs[-1]


def test_failed_notification_is_retried():
    w = armed(kind=None, h={"stop_mode": "alert"})
    breach(w)
    e = w.eng()
    e.notifier = lambda t: False
    e.run_daily()
    w.daily()
    assert len(w.msgs) == 1 and "손절 발동" in w.msgs[0]


# ---------------------------------------------------------------- 감시
TOUCH = {"stop_basis": "touch"}


def watching(price, h=TOUCH, **k):
    w = armed(h=h, **k)
    w.clock.now, w.broker.quotes = utc(2026, 12, 22, 15), {"US:U": price}
    return w


def test_watch_debounce_and_fire():
    w = watching(39.0)
    w.eng().run_watch(15, max_ticks=1)
    assert not w.broker.sent
    e = w.eng()
    seq = iter([39.0, 41.0, 39.0, 41.0])                                  # 단발 이탈은 무시
    orig = w.broker.get_quote
    w.broker.get_quote = lambda m, t: B.Quote(m, t, next(seq), w.clock())
    e.run_watch(15, max_ticks=4)
    assert not w.broker.sent
    w.broker.get_quote = orig
    r = w.eng().run_watch(15, max_ticks=4)
    assert r["ok"] and len(w.broker.sent) == 1
    q = w.broker.sent[0]
    assert (q.when, q.order_type, q.qty) == ("now", "market", 40)
    st = w.store.read_state()["watch"]
    assert st["pid"] is None and st["last_tick"]
    w.broker.fill("F1", price=39)
    w.eng().run_watch(15, max_ticks=1)
    assert w.book() is None and w.ledger()[0]["date"] == "2026-12-22"


def test_watch_ignores_stale_and_close_basis():
    w = watching(39.0)
    w.broker.quotes = {"US:U": B.Quote("US", "U", 39.0, w.clock.now - timedelta(minutes=10))}
    w.eng().run_watch(15, max_ticks=3)
    assert not w.broker.sent and sum("감시 불가" in m for m in w.msgs) == 1
    w = watching(39.0, h={})
    w.eng().run_watch(15, max_ticks=3)
    assert not w.broker.sent


def test_watch_split_day_guard():
    w = watching(4.5)                                                     # 12/21 종가 45 → 10:1 분할 당일 4.5
    w.eng().run_watch(15, max_ticks=3)
    assert not w.broker.sent and w.rule()["status"] == "suspended"
    w = watching(39.0)
    w.broker.quotes = {"US:U": B.Quote("US", "U", 39.0, w.clock.now + timedelta(seconds=30), prev_close=450.0)}
    w.eng().run_watch(15, max_ticks=3)
    assert not w.broker.sent and w.rule()["status"] == "suspended"        # 증권사 기준가 단위가 다름


def test_watch_stops_when_closed():
    w = watching(45.0)
    w.clock.now = utc(2026, 12, 22, 20, 59, 0)
    r = w.eng().run_watch(30)
    assert r["ok"] and r["ticks"] == 2
    w.clock.now = utc(2026, 12, 22, 14, 20)                               # 개장 10분 전이면 기다린다
    assert w.eng().run_watch(60, max_ticks=3)["ticks"] == 3


def test_watch_places_and_fills_paper_tp():
    w = armed("paper", kind="tp", h=TP)
    w.clock.now, w.quotes.prices = utc(2026, 12, 22, 15), {"US:U": 45.0}
    w.eng().run_watch(15, max_ticks=1)
    assert w.rule("tp")["status"] == "resting" and w.orders()[0].request["when"] == "now"
    w.quotes.prices = {"US:U": 50.5}
    w.eng().run_watch(15, max_ticks=1)
    assert w.orders()[0].avg_fill_price == 50.0 and w.rule("tp")["status"] == "done"


def test_no_secrets_in_files():
    import os
    from _trading_helpers import KEYS
    os.environ.update(KEYS)
    try:
        w = armed()
        breach(w)
        w.broker.next = B.BrokerError(f"id={KEYS['TOSS_CLIENT_ID']} secret={KEYS['TOSS_CLIENT_SECRET']} 오류")
        w.daily()
        text = "".join(p.read_text(encoding="utf-8", errors="ignore") for p in w.dir.iterdir()) + "".join(w.msgs)
        assert "거부" in text and not any(v in text for v in KEYS.values())
    finally:
        for k in KEYS:
            os.environ.pop(k, None)


def test_ledger_row_carries_the_buy_date_when_it_reads_as_a_date():
    """세금 계산이 매수 때 환율을 찾을 수 있게 장부의 매수일을 원장에 옮긴다. 날짜로 읽히지 않는 메모는 옮기지 않는다."""
    for written, want in (("2026-10-13", "2026-10-13"), ("2026-10-13 2차 매수", "2026-10-13"), ("10월 중순", None), (None, None)):
        w = armed(h={"buy_date": written} if written else None)
        breach(w)
        w.daily()
        w.clock.now = utc(2026, 12, 23, 14, 31)
        w.broker.fill("F1", price=38.5)
        w.next_day(D24)
        w.add_bar(D23, 38.5, 39, 38, 38.2)
        w.daily()
        t, = w.ledger()
        assert t.get("buy_date") == want and (want is not None) == ("buy_date" in t), (written, t)


if __name__ == "__main__":
    run(globals(), "엔진 시나리오")
