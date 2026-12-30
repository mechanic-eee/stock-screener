"""토스 서버 보호주문(§10): 구성·맞추기·대사·안전망·LOC·소수점·분할.  python tests/test_trading_protect.py

별도 언급이 없으면 now = 2026-12-22 21:00 KST(미국장 개장 전, 12/21 봉까지 완료)."""
import contextlib
import json
import sys
from datetime import date, timedelta

from _trading_helpers import ROOT, B, World, raises, run, utc
from screener.broker.paper import PaperBroker, toss_caps
from screener.trading import protection as PR
from screener.trading import service as S

sys.path.insert(0, str(ROOT / "scripts"))
import trader  # noqa: E402

D21, D22, D23, D24, D28 = (date(2026, 12, d) for d in (21, 22, 23, 24, 28))
STOP = dict(stop=39.5, stop_basis="touch", stop_mode="auto", take_profit=None, tp_basis="touch", tp_mode="alert",
            tp_shares=None, trail_atr_mult=None)
BOTH = {**STOP, "take_profit": 50.0, "tp_mode": "auto"}
PART = {**BOTH, "tp_shares": 10}


@contextlib.contextmanager
def world(mode="live", rules=None, h=None, closes=(45.0,) * 20, **env):
    """토스 능력의 브로커. rules를 주면 화면과 같은 경로(save_bracket)로 저장·승인까지 한다."""
    w = World(mode, holdings=[World.h(**{"stop_mode": "alert", **(h or {})})], toss=True, **env)
    w.set_bars(closes=list(closes))
    S.deps.reset()
    S.deps.config, S.deps.broker, S.deps.bars = (lambda: w.cfg), (lambda cfg: w.broker), w.bars
    S.deps.clock, S.deps.sleep = w.clock, w.clock.sleep
    try:
        if rules:
            w.saved = save(w, rules)
            assert w.saved["ok"], w.saved
        yield w
    finally:
        S.deps.reset()


def save(w, rules, **k):
    return S.save_bracket("US:U", **rules, confirm_live=True, **k)


def bar(w, d, o, h, lo, c, now=None):
    w.add_bar(d, o, h, lo, c)
    w.next_day(now or d + timedelta(days=1))


def view(w):
    return S.protection("US:U")["protection"]["US:U"]


# ---------------------------------------------------------------- 순수 함수
def test_desired_table():
    d, Sp = PR.desired, PR.Spec
    assert d("US", 40, 39.5, None) == [Sp(40, 39.5, 37.52)]                       # 39.5×0.95 = 37.525 → 내림
    assert d("US", 40, None, 50, 40) == [Sp(40, None, None, 50.0, 50.0)]
    assert d("US", 40, None, 50, 10) == [Sp(10, None, None, 50.0, 50.0)]
    assert d("US", 40, 39.5, 50, 40) == d("US", 40, 39.5, 50) == [Sp(40, 39.5, 37.52, 50.0, 50.0)]
    assert d("US", 40, 39.5, 50, 10) == [Sp(10, 39.5, 37.52, 50.0, 50.0), Sp(30, 39.5, 37.52)]
    # KR: 단일 손절은 시장가, OCO는 지정가. 호가 내림/익절은 올림
    assert d("KR", 120, 63735, None, stop_market=True) == [Sp(120, 63700.0, None)]
    assert d("KR", 120, 63735, 81350, 30, stop_market=True) == [Sp(30, 63700.0, 60500.0, 81400.0, 81400.0), Sp(90, 63700.0, None)]
    assert d("US", 40, 39.5, None, limit_pct=10) == [Sp(40, 39.5, 35.55)]
    # 소수 수량은 내림, 0주·대상 없음은 빈 목록
    assert d("US", 10.9, 39.5, None)[0].qty == 10 and d("US", 0.9, 39.5, None) == [] and d("US", 40, None, None) == []
    assert d("US", 40, 39.5, 50, 0) == [Sp(40, 39.5, 37.52)] and d("US", 40, None, 50, 0) == []
    assert d("US", 40, 50, 45) == [Sp(40, 50.0, 47.5)]                             # 손절 ≥ 익절(모순) → 손절만
    for specs in (d("US", 40, 39.5, 50, 10), d("KR", 120, 63735, 81350, 30, stop_market=True)):
        for s in specs:
            s.request("US", "U", D28).validate()


def test_spec_identity_and_expiry():
    a = PR.desired("US", 40, 39.5, 50, 10)
    assert [PR.spec_of(json.loads(json.dumps(s.request("US", "U", D28).to_dict()))) for s in a] == a
    assert len({s.digest for s in a}) == 2 and a[0].digest == PR.desired("US", 40, 39.5, 50, 10)[0].digest
    assert a[0].kinds == ("stop", "tp") and a[1].kinds == ("stop",)
    assert PR.expiring("2027-01-10", D22) and not PR.expiring("2027-01-22", D22)
    assert not PR.expiring("2027-01-01", D22, days=10) and PR.expiring("2026-12-26", D22, days=10)


# ---------------------------------------------------------------- 걸기·유지·교체
def test_saved_immediately_and_idempotent():
    with world(rules=PART) as w:
        a, b = w.broker.protects_sent
        assert (a.qty, a.stop_trigger, a.stop_limit, a.tp_trigger) == (10, 39.5, 37.52, 50.0) and (b.qty, b.tp_trigger) == (30, None)
        assert a.expires == D22 + timedelta(days=180)
        p = w.saved["protection"]
        assert p["supported"] and p["status"] == "watching" and [o["qty"] for o in p["orders"]] == [10, 30]
        assert w.rule()["status"] == w.rule("tp")["status"] == "resting" and "만료 2027-06-20" in w.rule()["detail"]
        for _ in range(2):
            w.daily()
            save(w, PART)
        assert len(w.broker.sent) == 2 and not w.broker.cancels                    # 같은 상태면 요청 0건
        assert sum("보호주문 등록" in m for m in w.msgs) == 1 or sum(m.count("보호주문 등록") for m in w.msgs) == 2
        assert "서버가 가격을 감시" in w.saved["notes"][0] and "PC" not in str(w.saved)
        json.dumps(S.portfolio())


def test_close_basis_and_alert_rules_are_not_on_server():
    with world(rules={**STOP, "stop_basis": "close"}) as w:
        assert not w.broker.sent and w.saved["protection"]["status"] == "none"
        save(w, {**STOP, "stop_mode": "alert"})
        w.daily()
        assert not w.broker.sent


def test_trailing_replaces_after_confirmed_cancel():
    with world(rules={**STOP, "trail_atr_mult": 2.5}, closes=(45.0,) * 30) as w:
        w.daily()
        new = w.book()["stop"]
        assert new > 39.5 and w.broker.cancels == ["F1"]
        assert [r.stop_trigger for r in w.broker.live_protects()] == [new] and w.rule()["status"] == "resting"
        w.daily()
        assert len(w.broker.sent) == 2


def test_unconfirmed_cancel_blocks_replacement():
    with world(rules=STOP) as w:
        w.broker.cancel_mode = "stuck"
        r = save(w, {**STOP, "stop": 41.0})
        assert r["ok"] and w.book()["stop"] == 41.0                                # 저장은 성공
        assert r["protection"]["status"] == "error" and "취소가 확인되지" in r["protection"]["detail"]
        assert len(w.broker.sent) == 1
        w.broker.cancel_mode = "ok"
        w.daily()
        assert [x.stop_trigger for x in w.broker.live_protects()] == [41.0] and view(w)["status"] == "watching"


def test_failed_registration_is_loud_and_retried():
    with world() as w:
        w.broker.protect_next = [("reject", "", "일시 오류")]
        r = save(w, STOP)
        assert r["ok"] and r["protection"]["status"] == "error" and "일시 오류" in r["protection"]["detail"]
        assert any("보호주문이 없습니다" in e for e in r["events"]) and w.rule()["status"] == "armed"
        w.daily()
        assert view(w)["status"] == "watching" and len(w.broker.sent) == 2
        assert w.broker.sent[1].client_key.endswith("#2")
        w.broker.protect_next = [("reject", B.REJ_AUTH, "403")]
        assert "허용 IP" in save(w, {**STOP, "stop": 41})["protection"]["detail"]


def test_renews_before_expiry():
    with world(rules=STOP, TRADING_STALE_BIZ_DAYS="10") as w:
        w.clock.now = utc(2027, 5, 25, 12)
        w.set_bars(closes=[45.0] * 20, end=date(2027, 5, 24))
        w.daily()
        assert w.broker.cancels == ["F1"] and w.broker.live_protects()[0].expires == date(2027, 5, 25) + timedelta(days=180)


def test_kr_uses_stop_market():
    h = World.h("005930", "KR", name="삼성전자", shares=120, stop=63700, stop_basis="touch", stop_mode="auto")
    w = World(holdings=[h], toss=True)
    w.set_bars("KR:005930", [70000.0] * 20, end=D22)
    w.arm("stop", "KR:005930")
    w.daily()
    r, = w.broker.sent
    assert (r.qty, r.stop_trigger, r.stop_limit) == (120, 63700.0, None)


def test_disarm_and_delete_remove_protection():
    with world(rules=BOTH) as w:
        save(w, {**BOTH, "tp_mode": "alert"})
        assert [(x.qty, x.tp_trigger) for x in w.broker.live_protects()] == [(40, None)]
        save(w, {**STOP, "stop_mode": "alert"})
        assert not w.broker.live_protects() and view(w)["status"] == "none"
        save(w, STOP)
        assert S.delete_holding("US:U")["ok"] and not w.broker.live_protects()


# ---------------------------------------------------------------- 체결·대사
def test_oco_stop_fill_books_and_clears_tp():
    with world(rules=BOTH) as w:
        w.clock.now = utc(2026, 12, 22, 16)
        w.broker.fire("F1", "stop", price=39.4)
        bar(w, D22, 44, 44, 38, 38.5)
        w.daily()
        assert w.book() is None and len(w.broker.sent) == 1 and not w.store.read_state()["rules"]
        t, = w.ledger()
        assert (t["qty"], t["sell"], t["date"]) == (40, 39.4, "2026-12-22") and t["note"].startswith("손절 자동")
        w.daily()
        assert len(w.ledger()) == 1 and sum("손절 매도 체결 40주" in m for m in w.msgs) == 1


def test_partial_tp_keeps_stop_on_the_rest():
    with world(rules=PART) as w:
        w.clock.now = utc(2026, 12, 22, 16)
        w.broker.fire("F1", "tp", price=50.0)
        bar(w, D22, 45, 51, 45, 49)
        w.daily()
        assert w.book()["shares"] == 30 and w.rule("tp")["status"] == "done" and w.ledger()[0]["note"].startswith("익절 자동")
        assert [(x.qty, x.stop_trigger, x.tp_trigger) for x in w.broker.live_protects()] == [(30, 39.5, None)]
        assert w.rule()["status"] == "resting" and len(w.broker.sent) == 2         # 남은 30주 손절은 그대로
    with world(rules=PART) as w:                                                   # 익절이 4주만 체결되고 끝났다
        w.clock.now = utc(2026, 12, 22, 16)
        w.broker.fire("F1", "tp", 4, 50.0, end=B.ST_EXPIRED)
        bar(w, D22, 45, 50, 45, 49)
        w.daily()
        assert w.book()["shares"] == 36
        assert sorted((x.qty, x.tp_trigger) for x in w.broker.live_protects()) == [(6, 50.0), (30, None)]


def test_gap_below_limit_falls_back_to_a_sale():
    """갭 하락으로 지정가 하한 아래 → 자식 주문 미체결. 만료됐든 아직 걸려 있든 정확히 한 번 더 판다."""
    for ended in (True, False):
        with world(rules=BOTH) as w:
            w.clock.now = utc(2026, 12, 22, 16)
            w.broker.fire("F1", "stop", 0, end=B.ST_EXPIRED if ended else None)
            if not ended:
                assert S.orders()[0]["open"]
            bar(w, D22, 33, 34, 32, 33)
            w.daily()
            s, = w.broker.sells_sent
            assert (s.qty, s.when, s.limit_price) == (40, "close", 28.05), ended    # LOC, 33×0.85
            assert w.rule()["status"] == "working" and not w.broker.live_protects()
            assert w.broker.cancels == ([] if ended else ["F1"])
            w.daily()
            assert len(w.broker.sells_sent) == 1 and len(w.broker.protects_sent) == 1


def test_fired_but_unfilled_is_visible_and_left_alone():
    with world(rules=BOTH) as w:
        w.clock.now = utc(2026, 12, 22, 16)
        w.broker.quotes = {"US:U": 36.0}
        w.broker.fire("F1", "stop", 0)
        w.daily()
        assert view(w)["status"] == "fired" and "37.52" in view(w)["detail"] and any("미체결" in m for m in w.msgs)
        assert len(w.broker.sent) == 1 and not w.broker.cancels


def test_cancelled_in_app_suspends():
    with world(rules=BOTH) as w:
        w.broker.orders["F1"]["status"] = B.ST_CANCELLED
        w.daily()
        w.daily()
        assert w.rule()["status"] == w.rule("tp")["status"] == "suspended" and len(w.broker.sent) == 1
        assert sum("재승인" in m for m in w.msgs) == 1
        save(w, BOTH)
        assert view(w)["status"] == "watching"


def test_foreign_protect_is_never_touched():
    with world() as w:
        oid = w.broker.app_protect("US:U", 40, 38.0)
        r = save(w, STOP)
        assert r["protection"]["status"] == "foreign" and r["protection"]["foreign"][0]["stop"] == 38.0
        assert any("두 번 팔릴" in e for e in r["events"])
        save(w, {**STOP, "stop": 41})
        save(w, {**STOP, "stop_mode": "alert"})
        w.daily()
        assert oid not in w.broker.cancels and w.broker.orders[oid]["status"] == "new"
        w.broker.orders[oid]["status"] = "cancelled"
        w.daily()
        assert view(w)["status"] == "none"


def test_already_met():
    with world() as w:                                                             # 손절: 그 자리에서 발동
        w.clock.now, w.broker.quotes = utc(2026, 12, 22, 16), {"US:U": 39.0}
        w.broker.protect_next = [("reject", B.REJ_ALREADY_MET)]
        save(w, STOP)
        s, = w.broker.sells_sent
        assert (s.qty, s.when, s.order_type) == (40, "now", "market") and w.rule()["status"] == "working"
        w.daily()
        assert len(w.broker.sent) == 2
    with world() as w:                                                             # 익절: 알림, 손절 보호는 유지
        w.clock.now, w.broker.quotes = utc(2026, 12, 22, 16), {"US:U": 51.0}
        w.broker.protect_next = [("reject", B.REJ_ALREADY_MET)]
        r = save(w, BOTH)
        assert not w.broker.sells_sent and [(x.qty, x.tp_trigger) for x in w.broker.live_protects()] == [(40, None)]
        assert any("이미 익절가를 넘어" in e for e in r["events"]) and w.rule()["status"] == "resting"
        n = len(w.broker.sent)
        bar(w, D22, 50, 52, 50, 51)
        w.daily()
        assert len(w.broker.sent) == n                                             # 아직 익절가 위 → 다시 두드리지 않는다
        bar(w, D23, 49, 49, 47, 48)
        w.daily()
        assert w.broker.live_protects()[0].tp_trigger == 50.0                      # 내려왔으니 OCO로


def test_duplicate_protect_stops_the_rule():
    with world() as w:
        w.broker.protect_next = [("reject", B.REJ_DUPLICATE)]
        r = save(w, BOTH)
        # OCO는 종목당 하나라 못 걸었다 → 익절 규칙은 멈추고, 단일 손절로라도 보호한다(대체 순서 ①)
        assert "토스 앱에서 건" in r["protection"]["detail"] and w.rule("tp")["status"] == "error"
        assert [(x.qty, x.stop_trigger, x.tp_trigger) for x in w.broker.live_protects()] == [(40, 39.5, None)]
        assert w.rule()["status"] == "resting"
        w.daily()
        assert len(w.broker.sent) == 2 and w.rule("tp")["status"] == "error"


def test_unknown_registration_never_repeated():
    with world() as w:
        w.broker.protect_next = ["timeout"]
        assert save(w, STOP)["protection"]["status"] == "error"
        for d in (D22, D23):
            bar(w, d, 45, 45, 45, 45)
            w.daily()
        assert len(w.broker.sent) == 1 and w.rule()["status"] == "error"
    with world() as w:                                                             # 실제로는 접수됨 → 찾아서 채택
        w.broker.protect_next = ["timeout_accepted"]
        assert save(w, STOP)["protection"]["status"] == "watching" and w.rule()["status"] == "resting"
        w.daily()
        assert len(w.broker.sent) == 1


def test_crash_after_registration_is_adopted():
    class Crash(BaseException):
        pass
    with world() as w:
        real = w.broker.place_protect

        def die(req):
            real(req)
            raise Crash
        w.broker.place_protect = die
        with contextlib.suppress(Crash):
            save(w, STOP)
        w.broker.place_protect = real
        w.daily()
        assert len(w.broker.sent) == 1 and len(w.broker.live_protects()) == 1 and view(w)["status"] == "watching"


def test_corporate_action_cancels_protection():
    with world(rules=BOTH) as w:
        w.bars.rows["US:U"] = [(r[0], *(x / 10 for x in r[1:])) for r in w.bars.rows["US:U"]]
        bar(w, D22, 4.5, 4.5, 4.4, 4.5)
        w.daily()
        assert w.broker.cancels == ["F1"] and w.rule()["status"] == w.rule("tp")["status"] == "suspended"
        assert len(w.broker.sent) == 1 and not w.broker.live_protects()


def app_sold(w, left, **k):
    w.broker.positions["US:U"] = left
    w.clock.sleep(600)
    w.daily()


def test_app_sale_shrinks_protection_at_the_same_price():
    for rules, want in ((STOP, [(25, 39.5, None)]), (PART, [(10, 39.5, 50.0), (15, 39.5, None)]), (BOTH, [(25, 39.5, 50.0)]),
                        ({**STOP, "stop_mode": "alert", "take_profit": 50.0, "tp_mode": "auto", "tp_shares": 30}, [(25, None, 50.0)])):
        with world(rules=rules) as w:
            w.msgs.clear()
            app_sold(w, 25)
            app_sold(w, 25)
            live = lambda: [(x.qty, x.stop_trigger, x.tp_trigger) for x in w.broker.live_protects()]      # noqa: E731, B023
            assert live() == want and w.book()["shares"] == 40, rules
            assert sum(m.count("로 줄였습니다") for m in w.msgs) == 1 and "수량 불일치" in view(w)["detail"]
            save(w, {**rules, "stop": 41.0 if rules["stop_mode"] == "auto" else 39.5})                     # 불일치인 동안 새 가격은 걸지 않는다
            assert live() == want
            app_sold(w, 30)                                                        # 다시 늘어도 키우지 않는다
            assert live() == want
            app_sold(w, 8)
            assert sum(x.qty for x in w.broker.live_protects()) == 8
            assert S.sync_apply()["ok"] and sum(x.qty for x in w.broker.live_protects()) == 8 and view(w)["status"] == "watching"


def test_app_sold_everything_cancels_protection():
    with world(rules=STOP) as w:
        w.write_book([w.book(), World.h("ETC", stop_mode="alert")])                # 다른 종목이 남아 있어 잔고가 통째로 비지는 않는다
        w.set_bars("US:ETC", [45.0] * 20)
        w.broker.positions["US:ETC"] = 40
        app_sold(w, 0)
        app_sold(w, 0)
        assert not w.broker.live_protects() and len(w.broker.sent) == 1 and sum(m.count("모두 판 것으로 보여") for m in w.msgs) == 1
        assert not any("보호주문이 지금 서버에 없습니다" in m for m in w.msgs) and w.book()["shares"] == 40


def test_shrink_does_not_misfire():
    def kept(w): return [x.qty for x in w.broker.live_protects()] == [40] and len(w.broker.sent) == 1
    with world(rules=STOP) as w:                                                   # 잔고가 통째로 비어 왔다
        w.broker.get_positions = lambda: []
        w.daily()
        assert kept(w)
    with world(rules=STOP) as w:                                                   # 조회 실패
        w.broker.positions_error = True
        w.daily()
        assert kept(w)
    for left, avg in ((4, 200.0), (20, 40.0), (25, 60.0)):                         # 10:1·2:1 병합, 평단이 크게 다름
        with world(rules=STOP) as w:
            w.broker.avg["US:U"] = avg
            app_sold(w, left)
            assert kept(w), (left, avg)
    with world(rules=STOP) as w:                                                   # 방금 산 5주가 잔고에 늦게 반영된다
        w.clock.now = utc(2026, 12, 22, 16)
        S.submit_order({"market": "US", "ticker": "U", "side": "buy", "qty": 5, "limit_price": 45, "when": "next_open"}, confirm=True, client_id="b")
        oid = w.broker.sent[-1] and list(w.broker.orders)[-1]
        w.broker.fill(oid, price=45)
        w.broker.positions["US:U"] = 38
        w.daily()
        assert [x.qty for x in w.broker.live_protects()] == [40] and w.book()["shares"] == 45
    with world(rules=STOP) as w:                                                   # 킬 스위치: 새로 걸 수 없으니 그대로 둔다
        S.set_kill(True)
        app_sold(w, 25)
        assert kept(w)


def test_shrink_failing_half_way_is_told():
    with world(rules=STOP) as w:
        w.broker.protect_next = [("reject", "", "일시 오류")]
        app_sold(w, 25)
        assert not w.broker.live_protects() and view(w)["status"] == "error" and any("지금 서버 보호주문이 없습니다" in m for m in w.msgs)
    with world(rules=STOP) as w:
        w.broker.cancel_mode = "stuck"
        app_sold(w, 25)
        assert len(w.broker.sent) == 1 and view(w)["status"] == "error" and any("취소를 요청했지만" in m for m in w.msgs)


def test_kill_switch_and_cancel_protection():
    with world(rules=STOP) as w:
        assert any("보호주문" in x for x in S.set_kill(True, "점검")["warnings"])
        w.daily()
        r = save(w, {**STOP, "stop": 41})
        assert len(w.broker.sent) == 1 and [x.stop_trigger for x in w.broker.live_protects()] == [39.5]
        assert "킬 스위치" in r["protection"]["detail"]
        r = S.cancel_protection()
        assert r["ok"] and r["cancelled"] == ["US:U"] and not w.broker.live_protects()
        S.set_kill(False)
        w.daily()
        assert len(w.broker.sent) == 1                                             # 걷어낸 것은 재승인 전엔 다시 안 건다


def test_old_order_fill_counts_for_rearmed_rule():
    """킬 스위치 중 익절가를 바꿔 옛 주문이 남아 있다가 체결돼도, 익절 수량을 두 번 팔지 않는다."""
    with world(rules=PART) as w:
        S.set_kill(True)
        save(w, {**PART, "take_profit": 52.0})
        w.clock.now = utc(2026, 12, 22, 16)
        w.broker.fire("F1", "tp", price=50.0)
        S.set_kill(False)                                                          # 풀자마자 다시 맞춘다
        bar(w, D22, 45, 51, 45, 49)
        w.daily()
        assert w.rule("tp")["status"] == "done" and w.book()["shares"] == 30
        assert [(x.qty, x.tp_trigger) for x in w.broker.live_protects()] == [(30, None)]


def test_release_registers_or_says_so_but_never_sells():
    with world() as w:
        S.set_kill(True)
        save(w, STOP)
        assert any("걸리지 않았습니다" in x for x in S.set_kill(False)["warnings"]) and not w.broker.sent
        S.set_kill(True)
        assert S.set_kill(False, register=True)["protection"]["US:U"]["status"] == "watching"
    with world() as w:                                                             # 정지 중에 손절가 아래로 내려갔다
        S.set_kill(True)
        save(w, STOP)
        w.clock.now = utc(2026, 12, 22, 16)
        w.bars.rows["US:U"].append((D22, 39, 39, 38, 38))
        w.broker.quotes = {"US:U": 38.0}
        r = S.set_kill(False, register=True)
        assert not w.broker.sent and any("다음 점검에서 판정" in x for x in r["warnings"])


def test_first_live_run_starts_killed():
    with world() as w:
        w.cfg.state_path.unlink()
        s = S.status()
        assert s["kill"]["on"] and "실전 첫 연결" in s["kill"]["reason"]
        assert save(w, STOP)["ok"] and not w.broker.sent and w.book()["stop_mode"] == "auto"
        w.daily()
        assert not w.broker.sent and not S.submit_order({"market": "US", "ticker": "U", "side": "sell", "qty": 1, "limit_price": 45,
                                                         "when": "next_open"}, confirm=True, client_id="x")["ok"]
        S.set_kill(False)
        w.daily()
        assert view(w)["status"] == "watching"
    assert World("paper").store.read_state()["kill"]["on"] is False


def test_protect_limit_is_separate_from_g7():
    with world(rules=STOP, TRADING_MAX_AUTO_ORDERS_PER_DAY="0") as w:
        assert view(w)["status"] == "watching"                                     # G7이 0이어도 보호주문은 걸린다
        for i in range(39):
            assert save(w, {**STOP, "stop": 40 + i * 0.01})["protection"]["status"] == "watching"
        assert len(w.broker.sent) == 40
        r = save(w, {**STOP, "stop": 41})
        assert len(w.broker.sent) == 40 and len(w.broker.live_protects()) == 1     # 41번째: 기존 보호는 남긴다
        assert "한도 40건" in r["protection"]["detail"]


def test_manual_sell_shrinks_protection():
    with world(rules=STOP) as w:
        r = S.submit_order({"market": "US", "ticker": "U", "side": "sell", "qty": 15, "limit_price": 46, "when": "next_open"},
                           confirm=True, client_id="m1")
        assert r["ok"] and [x.qty for x in w.broker.live_protects()] == [25] and r["protection"]["orders"][0]["qty"] == 25
        assert S.cancel_order("manual:m1")["ok"] and [x.qty for x in w.broker.live_protects()] == [40]


def test_manual_sell_of_everything_removes_protection():
    with world(rules=STOP) as w:
        w.clock.now, w.broker.quotes = utc(2026, 12, 22, 16), {"US:U": 45.0}
        real = w.broker.place_order

        def place(req):                                                            # 접수 직후 전량 체결
            ack = real(req)
            w.broker.fill(ack.order_id, price=45.0)
            return ack
        w.broker.place_order = place
        assert S.submit_order({"market": "US", "ticker": "U", "side": "sell", "qty": 40, "order_type": "market", "when": "now"},
                              confirm=True, client_id="all")["ok"]
        assert w.book() is None and not w.broker.live_protects()


def test_manual_sell_retries_once_when_protection_locks_shares():
    """토스가 보호주문 수량을 묶는 경우: 넘치지 않게 줄였는데도 거절되면 → 전부 취소·확인 → 새 키로 한 번만 다시 → 남은 수량으로 다시 보호."""
    with world(rules=PART) as w:
        real, keys = w.broker.place_order, []

        def place(req):
            keys.append(req.client_key)
            if w.broker.live_protects():
                return B.OrderAck(B.ST_REJECTED, message="매도 가능 수량 부족", code="insufficient-sellable-quantity", reason=B.REJ_QTY)
            return real(req)
        w.broker.place_order = place
        pay = {"market": "US", "ticker": "U", "side": "sell", "qty": 10, "limit_price": 46, "when": "next_open"}
        for _ in range(2):
            r = S.submit_order(pay, confirm=True, client_id="q")
            assert r["ok"] and r["order"]["key"] == "manual:q#2"
        assert keys == ["manual:q", "manual:q#2"] and [x.qty for x in w.broker.live_protects()] == [10, 20]


def test_app_pause_and_reprice_are_told():
    from dataclasses import replace
    with world(rules=STOP) as w:
        real, patch = w.broker.get_order, {}
        w.broker.get_order = lambda oid: replace(real(oid), **patch)
        for patch_now, word in (({"paused": True}, "일시중지"), ({"stop_trigger": 38.0}, "앱에서 바뀌었습니다")):
            w.msgs.clear()
            patch.clear()
            patch.update(patch_now)
            w.daily()
            w.daily()
            assert sum(word in m for m in w.msgs) == 1 and view(w)["status"] == "error" and not w.broker.cancels, word
        save(w, STOP)                                                              # 다시 저장하면 이 화면의 값으로 되돌린다
        assert w.broker.cancels == ["F1"]
        patch.clear()
        w.daily()
        assert view(w)["status"] == "watching"


def test_app_pause_and_reprice_are_told_again_each_day():
    """앱에서 멈추거나 바꾼 보호주문: 바뀐 날 한 번, 그대로 두면 날마다 한 번, 원래대로 돌아오면 그친다.

    예전에는 바뀐 날 한 번뿐이었다 — 앱에서 멈춰 둔 채 잊으면 손절이 없는 상태가 아무 말 없이 이어졌다."""
    from dataclasses import replace
    for change, first, again, detail in (({"paused": True}, "일시중지됐습니다", "일시중지된 채입니다", ""),
                                         ({"stop_trigger": 38.0}, "앱에서 바뀌었습니다", "아직 증권사 앱에서 바꾼 값으로", "손절가 $39.50 → $38.00")):
        with world(rules=STOP) as w:
            real, patch = w.broker.get_order, dict(change)
            w.broker.get_order = lambda oid: replace(real(oid), **patch)
            said = lambda word: sum(m.count(word) for m in w.msgs)                 # noqa: E731
            w.daily()
            w.daily()
            assert (said(first), said(again)) == (1, 0), w.msgs                    # 바뀐 날: 처음 알림만
            for n, d in ((2, D22), (3, D23)):                                      # 그대로 둔 채 날이 바뀐다
                w.msgs.clear()
                bar(w, d, 45, 45.5, 44.5, 45)
                w.daily()
                w.daily()                                                          # 같은 날 다시 돌려도 한 번
                assert (said(first), said(again), said(f"{n}일째")) == (0, 1, 1), w.msgs
                assert not detail or said(detail) == 1, w.msgs
            assert view(w)["status"] == "error" and not w.broker.cancels and len(w.broker.protects_sent) == 1      # 알리기만 한다
            patch.clear()                                                          # 앱에서 원래대로 되돌렸다
            w.msgs.clear()
            bar(w, D24, 45, 45.5, 44.5, 45)
            w.daily()
            assert (said("다시 이 화면의 내용대로"), said(again)) == (1, 0) and view(w)["status"] == "watching"
            patch.update(change)                                                   # 같은 날 또 바꾸면 새 사건이다: 처음 알림, 1일째부터
            w.msgs.clear()
            w.daily()
            w.daily()
            assert (said(first), said(again)) == (1, 0), w.msgs
            w.msgs.clear()
            w.next_day(date(2026, 12, 26))                                         # 휴장일(새 봉 없음)에도 날은 센다
            w.daily()
            assert (said(again), said("2일째")) == (1, 1), w.msgs


def test_opening_a_screen_asks_the_broker_and_never_orders():
    """화면을 열 때의 확인(recheck_orders): 앱에서 멈춘 보호주문과 그 사이의 체결이 21시 점검 없이도 보인다. 묻기만 한다."""
    from dataclasses import replace
    with world() as w:                                                             # 걸린 주문이 없으면 증권사에 묻지 않는다
        w.broker.get_order = lambda oid: 1 / 0
        r = S.recheck_orders()
        assert r["ok"] and not r["checked"] and r["why"] == "none"
    with world(rules=STOP) as w:
        real, patch, asked = w.broker.get_order, {}, []
        w.broker.get_order = lambda oid: asked.append(oid) or replace(real(oid), **patch)
        r = S.recheck_orders()
        assert r["ok"] and r["checked"] and asked == ["F1"] and not r["events"] and view(w)["status"] == "watching"
        assert S.recheck_orders()["why"] == "recent" and asked == ["F1"]           # 방금 물었다 → 다시 묻지 않는다
        patch["paused"] = True                                                     # 그 사이 앱에서 멈췄다
        w.clock.sleep(S.RECHECK_GAP_SEC)
        r = S.recheck_orders()
        assert r["checked"] and ["일시중지됐습니다" in e["text"] for e in r["events"]] == [True], r
        assert view(w)["status"] == "error" and "일시중지" in view(w)["detail"]
        assert len(w.broker.sent) == 1 and not w.broker.cancels and not w.msgs     # 주문·취소·텔레그램 없음
        w.daily()                                                                  # 알림은 대기열에 있다가 다음 점검이 보낸다(한 번)
        assert sum("일시중지됐습니다" in m for m in w.msgs) == 1 and not any("일시중지된 채" in m for m in w.msgs)
    with world(rules=STOP) as w:                                                   # 서버 손절이 발동해 다 팔렸다 → 장부·원장·규칙에 반영
        w.broker.fire("F1", "stop", price=39.0)
        r = S.recheck_orders()
        assert r["checked"] and any("체결 40주" in e["text"] for e in r["events"]), r
        assert w.book() is None and [(t["qty"], t["sell"]) for t in w.ledger()] == [(40, 39.0)] and w.rule()["status"] == "done"
        assert len(w.broker.sent) == 1 and not w.broker.cancels
        w.clock.sleep(S.RECHECK_GAP_SEC)
        assert S.recheck_orders()["why"] == "none" and len(w.ledger()) == 1        # 다시 열어도 한 번만 반영된다
    with world(rules=STOP) as w:                                                   # 앱에서 취소했다 → 규칙이 멈춘 것을 보여 줄 뿐, 다시 걸지 않는다
        w.broker.orders["F1"]["status"] = B.ST_CANCELLED
        r = S.recheck_orders()
        assert r["checked"] and w.rule()["status"] == "suspended" and view(w)["status"] == "none"
        assert len(w.broker.sent) == 1 and not w.broker.cancels
    with world(rules=STOP) as w:                                                   # 증권사가 답하지 않는다 → 그렇게 말한다(화면은 마지막 상태)
        def down(oid):
            raise B.BrokerError("연결 끊김")
        w.broker.get_order = down
        r = S.recheck_orders()
        assert r["ok"] and r["checked"] and r["unsynced"] == ["US:U"] and view(w)["status"] == "watching"
    with world(rules=STOP) as w:                                                   # 증권사에 연결되지 않았다
        S.deps.broker = lambda cfg: (_ for _ in ()).throw(B.BrokerError("키 없음"))
        assert S.recheck_orders()["why"] == "offline"
    with world(rules=STOP) as w:                                                   # 증권사가 한 번 '모른다'고 답했다가 다음에는 제대로 답한다
        real, patch = w.broker.get_order, {"status": B.ST_UNKNOWN, "message": "점검 중"}
        w.broker.get_order = lambda oid: replace(real(oid), **patch)
        r = S.recheck_orders()
        assert r["checked"] and r["unsynced"] == ["US:U"] and view(w)["status"] == "error" and "확인할 수 없습니다" in view(w)["detail"]
        patch.clear()
        w.clock.sleep(S.RECHECK_GAP_SEC)
        assert S.recheck_orders()["checked"] and view(w)["status"] == "watching", view(w)      # 화면에 옛 오류가 남지 않는다
        assert len(w.broker.sent) == 1 and not w.broker.cancels


def test_recheck_cannot_place_or_cancel_and_steps_aside():
    """확인에 쓰는 브로커는 조회만 통과시킨다. 엔진의 어느 경로가 부르더라도 주문·취소는 나가지 않는다. 다른 점검이 돌면 건너뛴다."""
    import threading

    from screener.trading.engine import ReadOnlyBroker
    from screener.trading.store import file_lock
    with world(rules=STOP) as w:
        ro = ReadOnlyBroker(w.broker)
        assert ro.get_order("F1").order_id == "F1" and ro.capabilities() is w.broker.caps and ro.name == "fake"
        for call in (lambda: ro.place_order(None), lambda: ro.place_protect(None), lambda: ro.cancel_order("F1")):
            raises(B.BrokerError, call)
        assert not hasattr(ro, "fire") and not hasattr(ro, "process") and not w.broker.cancels and len(w.broker.sent) == 1
        eng, seen = w.eng(), []
        real = eng.broker
        eng._reconcile = lambda *a, **k: seen.append(type(eng.broker).__name__)
        assert eng.recheck()["checked"] and seen == ["ReadOnlyBroker"] and eng.broker is real

        def boom(*a, **k):
            raise RuntimeError("x")
        eng._reconcile = boom
        raises(RuntimeError, eng.recheck)
        assert eng.broker is real                                                  # 예외로 끝나도 원래 브로커로 돌아온다
        held, done = threading.Event(), threading.Event()

        def other():                                                               # 다른 점검이 엔진 잠금을 쥐고 있다
            with file_lock(w.cfg.engine_lock_path, 1.0):
                held.set()
                done.wait(10)
        t = threading.Thread(target=other)
        t.start()
        try:
            assert held.wait(5)
            assert w.eng().recheck(wait=0.05) == {"checked": False, "busy": True, "events": [], "unsynced": []}
        finally:
            done.set()
            t.join()
    with world("paper", rules=STOP) as w:                                          # 페이퍼 브로커의 '상태를 바꾸는' 메서드도 보이지 않는다
        ro = ReadOnlyBroker(w.broker)
        assert all(hasattr(w.broker, x) and not hasattr(ro, x) for x in ("process", "on_quote", "reset_position"))
        raises(B.BrokerError, lambda: ro.place_protect(None))
        assert S.recheck_orders()["checked"] and view(w)["status"] == "watching" and len(w.broker.list_protects()) == 1


def test_class_share_spelling():
    h = World.h("BRK-B", stop_basis="touch")
    w = World(holdings=[h], toss=True)
    w.set_bars("US:BRK-B", [45.0] * 20)
    w.broker.positions = {"US:BRK.B": 40}                                          # 증권사 표기
    w.arm("stop", "US:BRK-B")
    w.daily()
    assert [x.ticker for x in w.broker.protects_sent] == ["BRK.B"] and not any("불일치" in m for m in w.msgs)
    w.clock.now = utc(2026, 12, 22, 16)
    w.broker.fire("F1", "stop", price=39.4)
    w.add_bar(D22, 44, 44, 38, 38.5, key="US:BRK-B")
    w.next_day(D23)
    w.daily()
    assert w.book("US:BRK-B") is None and w.ledger()[0]["ticker"] == "BRK-B"


def test_empty_balance_needs_explicit_keys():
    with world(rules=STOP) as w:
        w.broker.get_positions = lambda: []
        p = S.sync_preview()
        assert p["empty_balance"] and p["warnings"] and p["diffs"][0]["kind"] == "closed"
        r = S.sync_apply()
        assert r["empty_balance"] and not r["applied"] and w.book() and len(w.broker.live_protects()) == 1
        assert len(S.sync_apply(["US:U"])["applied"]) == 1 and w.book() is None and not w.broker.live_protects()


def test_leftover_shares_come_back_with_their_notes():
    with world(rules=STOP, h={"thesis": "내 메모", "모르는칸": [1]}) as w:
        w.broker.positions["US:U"] = 50                                            # 앱에서 10주를 더 샀다
        w.clock.now = utc(2026, 12, 22, 16)
        w.broker.fire("F1", "stop", price=39.4)
        bar(w, D22, 44, 44, 38, 38.5)
        w.daily()
        assert w.book() is None and any("10주가 남아" in m for m in w.msgs)
        assert S.sync_apply(["US:U"])["ok"]
        h = w.book()
        assert (h["shares"], h["thesis"], h["모르는칸"], h["stop"], h["stop_mode"]) == (10, "내 메모", [1], None, "alert")


def test_loc_from_the_order_page():
    with world() as w:
        pay = {"market": "US", "ticker": "U", "side": "sell", "qty": 5, "limit_price": 40, "when": "close"}
        assert S.submit_order(pay, confirm=True, client_id="c")["ok"] and w.broker.sent[0].when == "close"
        assert not S.preview_order({**pay, "order_type": "market"})["ok"]
        r = S.preview_order({**pay, "when": "next_open", "limit_price": 46})
        assert any("즉시 유효" in x for x in r["warnings"])
        S.submit_order({**pay, "when": "next_open", "limit_price": 46}, confirm=True, client_id="n")
        assert "다음 정규장(" not in "".join(w.store.read_state()["outbox"])


def test_watch_does_not_double_up_with_server():
    with world(rules=STOP) as w:
        w.clock.now, w.broker.quotes = utc(2026, 12, 22, 16), {"US:U": 39.0}
        w.eng().run_watch(15, max_ticks=4)
        assert not w.broker.sells_sent                                             # 서버가 맡은 규칙은 로컬이 팔지 않는다


def test_mid_session_arming_ignores_earlier_low():
    with world() as w:
        w.clock.now, w.broker.quotes = utc(2026, 12, 22, 18), {"US:U": 45.0}
        save(w, STOP)
        bar(w, D22, 45, 46, 38, 45)                                                # 저가 38은 승인 전 오전에 찍힌 값
        w.daily()
        assert not w.broker.sells_sent and view(w)["status"] == "watching"


# ---------------------------------------------------------------- 종가 손절 = LOC
def test_loc_and_fallback():
    with world(rules={**STOP, "stop_basis": "close"}) as w:
        bar(w, D22, 40, 40, 38, 39)
        w.daily()
        s, = w.broker.sent
        assert (s.when, s.order_type, s.limit_price) == ("close", "limit", 33.15) and w.orders()[-1].session == "2026-12-23"
    with world(rules={**STOP, "stop_basis": "close"}) as w:
        bar(w, D22, 40, 40, 38, 39)
        real, n = w.broker.place_order, []

        def place(req):
            if req.when == "close":
                n.append(req)
                return B.OrderAck(B.ST_REJECTED, message="접수 시간 아님", reason=B.REJ_SESSION)
            return real(req)
        w.broker.place_order = place
        w.daily()
        w.daily()
        s, = w.broker.sent
        assert len(n) == 1 and (s.when, s.limit_price, s.qty) == ("next_open", 37.83, 40)     # 대체 1회
        assert s.client_key != n[0].client_key and w.rule()["status"] == "working" and not w.rule().get("retries")


# ---------------------------------------------------------------- 소수점·분할
def test_fractional_shares():
    with world(rules=STOP, h={"shares": 10.5}) as w:
        assert [x.qty for x in w.broker.live_protects()] == [10] and not any("불일치" in m for m in w.msgs)
        p = S.portfolio()["positions"][0]
        assert p["shares"] == 10.5 and any("소수점 0.5주" in x for x in p["warnings"]) and p["value"] == 472.5
        w.clock.now = utc(2026, 12, 22, 16)
        w.broker.fire("F1", "stop", price=39.0)
        bar(w, D22, 44, 44, 38, 38)
        w.daily()
        w.daily()
        assert w.book()["shares"] == 0.5 and w.ledger()[0]["qty"] == 10 and w.rule()["status"] == "done"
        assert len(w.broker.sent) == 1
        w.broker.positions["US:U"] = 0.6
        w.daily()
        assert any("불일치" in m for m in w.msgs)                                  # 소수 부분 차이도 잡는다


def test_split_sync():
    with world(rules={**BOTH, "tp_shares": 5}) as w:
        w.broker.positions["US:U"] = 320
        w.broker.get_positions = lambda: [B.BrokerPosition("US", "U", 320, 2.5, 320, "유니티")]    # 1 → 8주, 평단 20 → 2.5
        d, = S.sync_preview()["diffs"]
        assert d["kind"] == "split" and d["factor"] == 8
        r = S.sync_apply()
        h = w.book()
        assert r["ok"] and (h["shares"], h["cost"], h["stop"], h["take_profit"], h["tp_shares"]) == (320, 2.5, 4.94, 6.25, 40)
        assert not w.rule().get("armed_at") and not w.broker.live_protects() and len(w.broker.sent) == 2
    f = S._split_factor
    assert f(1, 640.0, 8, 80.0) == 8 and abs(f(100, 1, 10, 10.05) - 0.1) < 1e-9
    assert f(40, 20, 80, 20) is None and f(40, 20, 40, 20) is None and f(40, None, 80, 10) is None     # 추가 매수는 분할이 아니다


def test_sync_qty_resizes_protection():
    with world(rules=STOP) as w:
        w.broker.positions["US:U"] = 25
        w.broker.get_positions = lambda: [B.BrokerPosition("US", "U", 25, 20.0, 25)]
        r = S.sync_apply()
        assert r["applied"][0]["kind"] == "qty" and [x.qty for x in w.broker.live_protects()] == [25]
        assert r["protection"]["US:U"]["status"] == "watching"


# ---------------------------------------------------------------- 페이퍼(토스 프로필)
def test_paper_profile_caps_and_loc():
    with world("paper") as w:
        c = w.broker.capabilities()
        assert c.server_protect == {"KR": True, "US": True} and not c.can("next_open_market", "US") and not c.can("next_open_limit", "KR")
        assert c.can("close_auction_limit", "US") and c.protect_stop_market == {"KR": True, "US": False} and c.sellable_qty
        R = B.OrderRequest
        assert w.broker.place_order(R("US", "U", "sell", 1, "market", None, "next_open")).status == "rejected"
        assert w.broker.place_order(R("KR", "005930", "sell", 1, "limit", 100, "next_open")).status == "rejected"
        ids = [w.broker.place_order(R("US", "U", "sell", 1, "limit", p, "close")).order_id for p in (40.0, 44.0)]
        w.add_bar(D22, 45, 47, 41, 42)
        w.next_day(D23)
        w.broker.process({"US:U": w.bars.get("US", "U", w.clock())})
        assert [(w.broker.get_order(i).status, w.broker.get_order(i).avg_fill_price) for i in ids] == [("filled", 42), ("expired", None)]
        raises(B.BrokerError, PaperBroker, w.cfg.paper_broker_path, w.quotes, w.clock, profile="kis")
    assert toss_caps().can("server_protect", "US")
    w = World("paper")
    raises(B.NotSupported, w.broker.place_protect, B.ProtectRequest("US", "U", 1, D28, 39.0, 38.0))       # 프로필 없으면 미지원


def test_paper_protect_fill_rules():
    """(시가, 고가, 저가, 종가) → (상태, 발동 쪽, 체결가). 손절 40 / 지정가 38 / 익절 50."""
    cases = [((45, 46, 41, 45), ("new", "", None)), ((45, 46, 39.5, 41), ("filled", "stop", 40)),       # 감시가에 발동
             ((39, 41, 37, 40), ("filled", "stop", 39)), ((36, 38.5, 35, 38), ("filled", "stop", 38)),   # 갭: 시가 / 지정가까지 반등
             ((36, 37.9, 35, 37), ("expired", "stop", None)), ((52, 53, 51, 52), ("filled", "tp", 52)),
             ((45, 50, 44, 46), ("filled", "tp", 50)), ((45, 51, 39, 45), ("filled", "stop", 40))]        # 둘 다 → 손절
    for ohlc, want in cases:
        w = World("paper", toss=True)
        w.set_bars(closes=[45.0] * 20)
        oid = w.broker.place_protect(B.ProtectRequest("US", "U", 40, date(2027, 1, 20), 40.0, 38.0, 50.0, 50.0)).order_id
        bar(w, D22, *ohlc)
        w.broker.process({"US:U": w.bars.get("US", "U", w.clock())})
        s = w.broker.get_order(oid)
        assert (s.status, s.leg, s.avg_fill_price) == want, ohlc
    w = World("paper", toss=True)
    pb, R = w.broker, B.ProtectRequest
    w.quotes.prices = {"US:U": 45.0}
    ok = R("US", "U", 40, date(2027, 1, 20), 40.0, 38.0, 50.0, 50.0)
    assert pb.place_protect(ok).status == "new" and pb.place_protect(ok).reason == B.REJ_DUPLICATE
    assert pb.place_protect(R("US", "U", 5, date(2027, 1, 20), 46.0, 45.0)).reason == B.REJ_ALREADY_MET
    assert pb.place_protect(R("US", "U", 5, date(2027, 1, 20), 40.0)).status == "rejected"               # US 시장가 손절 불가
    assert pb.place_protect(R("US", "U", 41, date(2027, 1, 20), 40.0, 38.0)).status == "rejected"
    assert pb.get_positions()[0].sellable_qty == 40 and len(pb.list_protects()) == 1 and not pb.list_open_orders()


def test_paper_end_to_end():
    with world("paper", rules=PART) as w:
        before = w.cfg.book_path.read_bytes()
        assert w.saved["protection"]["status"] == "watching"
        bar(w, D22, 45, 51, 44, 49)                                                # 10주 익절
        w.daily()
        assert w.rule("tp")["status"] == "done" and w.broker.get_positions()[0].qty == 30 and w.rule()["status"] == "resting"
        bar(w, D23, 33, 34, 32, 33, now=D24)                                       # 갭 하락 → 지정가 미체결 → LOC
        w.daily()
        o = w.orders()[-1]
        assert (o.kind, o.qty, o.request["when"], o.request["limit_price"]) == ("stop", 30, "close", 28.05)
        bar(w, D24, 32, 32, 30, 31, now=D28)
        w.daily()
        o = w.orders()[-1]
        assert (o.status, o.avg_fill_price) == ("filled", 31) and w.rule()["status"] == "done"
        assert not w.broker.list_protects() and w.cfg.book_path.read_bytes() == before and not w.cfg.ledger_path.exists()


def test_paper_watch_fires_protect():
    with world("paper", rules=STOP) as w:
        w.clock.now, w.quotes.prices = utc(2026, 12, 22, 16), {"US:U": 39.0}
        w.eng().run_watch(15, max_ticks=2)
        o, = w.orders()
        assert (o.status, o.leg, o.avg_fill_price) == ("filled", "stop", 39.0) and w.rule()["status"] == "done"


def test_legacy_resting_tp_is_replaced_by_server_order():
    with world() as w:
        toss = w.broker.caps
        w.broker.caps = B.Capabilities(market_order=toss.market_order, next_open_limit={"US": True}, sellable_qty=True)
        save(w, {**STOP, "stop_mode": "alert", "take_profit": 50.0, "tp_mode": "auto"})
        w.daily()
        assert w.broker.sells_sent[0].limit_price == 50.0 and not w.broker.protects_sent
        w.broker.caps = toss
        w.daily()
        assert w.broker.cancels == ["F1"] and [x.tp_trigger for x in w.broker.live_protects()] == [50.0]


def test_dry_run_places_nothing():
    for mode in ("live", "paper"):
        with world(mode, rules=STOP) as w:
            with w.store.edit_book() as b:
                b.find("US:U")["trail_atr_mult"] = 2.5
            w.set_bars(closes=[45.0] * 30)
            snap = {p.name: p.read_bytes() for p in w.dir.iterdir()}
            r = w.eng().run_daily(dry_run=True)
            assert r["ok"] and [o["kind"] for o in r["orders"]] == ["protect"]
            assert {p.name: p.read_bytes() for p in w.dir.iterdir()} == snap, mode


def test_cli_and_status():
    import io

    def cli(*a):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            return trader.main(list(a)), buf.getvalue()
    with world(rules=BOTH) as w:
        b = S.status()["broker"]
        assert b["server_protect"] and b["caps"]["protect_stop_market"] == {"KR": True, "US": False}
        json.dumps(S.status())
        code, out = cli("protect")
        assert code == 0 and "watching" in out and "39.5" in out
        assert cli("broker-check")[0] == 0
        w.broker.connection_report = lambda: {"ok": False, "token": "정상", "errors": ["허용 IP 아님"]}
        code, out = cli("broker-check")
        assert code == 1 and "token: 정상" in out and "허용 IP" in out
        code, out = cli("protect", "--ticker", "U", "--cancel")
        assert code == 0 and not w.broker.live_protects() and "none" in cli("protect", "--ticker", "U")[1]
        assert "보호주문" in cli("orders")[1] or "protect" in cli("orders")[1]


if __name__ == "__main__":
    run(globals(), "서버 보호주문")
