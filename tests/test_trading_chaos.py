"""무작위 시나리오·죽음 주입·동시성·입력 오염 시험.

  python tests/test_trading_chaos.py                       전부(여러 프로세스로 나눠 60초 안)
  python tests/test_trading_chaos.py --only test_이름 …     고른 것만
  python tests/test_trading_chaos.py --defects [D06 ...]   이미 찾은 결함 재현(고쳐졌으면 '고쳐짐')
  python tests/test_trading_chaos.py --explore live 1 500 [0.25]   시드를 더 돌려 새 위반을 찾고 줄인다(마지막 값: 죽을 확률)

2026-12-23: 결함 36건을 고쳤고 재현 시험은 기본 실행에 들어 있다(test_fixed_defects_*). 새 결함을 찾으면 d37_… 로 재현을 더하고,
고치기 전까지 무작위 시험이 그것을 세기만 하게 하려면 KNOWN 표에 코드를 적는다(고친 뒤에는 반드시 지운다)."""
from __future__ import annotations

import contextlib
import json
import logging
import os
import subprocess
import sys
import tempfile
import time
import traceback
from collections import Counter, namedtuple
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path

logging.disable(logging.CRITICAL)

import _chaos_helpers as H  # noqa: E402
from _trading_helpers import KEYS, ROOT, B, Clock, StaticBars, World, load_config, trading_days, utc  # noqa: E402
from screener.broker.paper import PaperBroker  # noqa: E402
from screener.trading import service as S  # noqa: E402
from screener.trading import store as ST  # noqa: E402
from screener.trading.engine import Engine  # noqa: E402

D21, D22, D23, D24, D28 = (date(2026, 12, d) for d in (21, 22, 23, 24, 28))
STOP = dict(stop=39.5, stop_basis="touch", stop_mode="auto", take_profit=None, tp_basis="touch", tp_mode="alert", tp_shares=None, trail_atr_mult=None)
CLOSE = {**STOP, "stop_basis": "close"}
OFF = {**STOP, "stop_mode": "alert"}
BOTH = {**STOP, "take_profit": 50.0, "tp_mode": "auto"}
PART = {**BOTH, "tp_shares": 10}

# 무작위 시험이 붙이는 위반 코드 → 이미 아는 결함. 고치면 줄을 지운다.
KNOWN = {
    "I8b-수동전량": "(의도) 수동 매도가 전량을 잡으면 보호주문을 걷는다", "I1-페이퍼": "(페이퍼) 수동 매도·소수점으로 가상 보유가 장부와 벌어진다",
    "I10-분할-페이퍼": "(페이퍼 한계) 시세 소스가 분할을 조정하지 않은 날, 그날 등락이 커서 배수로 안 보이는 2:1 분할 — 실전은 잔고 수량으로 잡는다",
}


# ================================================================ 무대(FakeBroker, 토스 능력표)
@contextlib.contextmanager
def desk(rules=None, mode="live", h=None, closes=(45.0,) * 20, **env):
    """rules를 주면 화면과 같은 경로(save_bracket)로 저장·승인까지 한다. now = 2026-12-22 21:00 KST."""
    w = World(mode, holdings=[World.h(**{"stop_mode": "alert", **(h or {})})], toss=True, **env)
    w.set_bars(closes=list(closes))
    S.deps.reset()
    S.deps.config, S.deps.broker, S.deps.bars = (lambda: w.cfg), (lambda cfg: w.broker), w.bars
    S.deps.clock, S.deps.sleep = w.clock, w.clock.sleep
    try:
        if rules:
            assert save(w, rules)["ok"]
        yield w
    finally:
        S.deps.reset()


def save(w, rules, **k): return S.save_bracket("US:U", **rules, confirm_live=True, **k)
def daily(w): return S.run_daily(notifier=lambda t: w.msgs.append(t) or True)
def said(w) -> str: return "\n".join(w.msgs + w.store.read_state()["outbox"])
def guards(w): return [(r.qty, r.stop_trigger, r.tp_trigger) for r in w.broker.live_protects()]
def sells(w): return [(r.qty, r.when, r.order_type) for r in w.broker.sells_sent]
def working(w): return [o for o in w.broker.orders.values() if o["status"] in B.WORKING]


def bar(w, d, o, h, lo, c, now=None):
    w.add_bar(d, o, h, lo, c)
    w.next_day(now or d + timedelta(days=1))


def sell(qty, client="m1", **k):
    return S.submit_order({"market": "US", "ticker": "U", "side": "sell", "qty": qty, "order_type": "market", "when": "now", **k}, confirm=True, client_id=client)


def intraday(w, price, hour=16):
    w.clock.now, w.broker.quotes = utc(2026, 12, 22, hour), {"US:U": price}


# ================================================================ 1. 무작위 시나리오
def _random(scenarios, memory=True):
    total, known, n = Counter(), Counter(), 0
    with H.memory_files() if memory else contextlib.nullcontext():
        for sc in scenarios:
            bad, a, k = H.play(sc, tolerate=KNOWN)
            assert bad is None, f"시드 {sc.seed}({sc.mode}): {bad}\n  줄이기: python tests/test_trading_chaos.py --explore {sc.mode} {sc.seed} 1 <죽을 확률>"
            total.update(a.count)
            known.update({KNOWN[c]: v for c, v in k.items()})
            n += 1
    print(f"   시나리오 {n}개 · {dict(total)}")
    if known:
        print(f"   이미 아는 결함에 걸린 횟수: {dict(known)}")


def test_random_live(): _random(H.Scenario(s) for s in range(1, 31))
def test_random_live_with_deaths(): _random(H.Scenario(s, die=0.3) for s in range(1001, 1021))
def test_random_paper(): _random(H.Scenario(s, "paper", die=0.15) for s in range(1, 21))
# 넓은 탐색(시드 20001~)에서 위반을 냈던 시나리오 — 고친 뒤 그대로 회귀 시험으로 남긴다
FOUND = [("live", 9062), ("live", 20537), ("live", 20554), ("live", 20835), ("live", 21566), ("live", 21734), ("live", 31546), ("live", 40962), ("live", 41133), ("paper", 40083), ("paper", 40152), ("paper", 20057)]


def test_seeds_that_found_defects(): _random(H.Scenario(s, m, die=0.25) for m, s in FOUND)
def test_random_on_real_files(): _random([H.Scenario(239, die=0.4), H.Scenario(190, die=0.4)], memory=False)


def test_every_calendar_window():
    """서머타임 전환 주, 조기 폐장, 수능일, 연말연시, 추석·설, 7/3 휴장을 빠짐없이 — 두 시장 모두."""
    _random(H.Scenario(3000 + i, days=18, die=0.1, start=d, keys=["US:AAA", "KR:000010"]) for i, d in enumerate(H.WINDOWS))


# ================================================================ 2. 죽음·디스크 오류 주입
def k_breach(w): bar(w, D22, 40, 40, 38, 39)
def k_app_cancel(w): w.broker.orders["F1"]["status"] = B.ST_CANCELLED; bar(w, D22, 45, 45, 44, 45)      # noqa: E702


def k_fired(leg, qty=None, price=39.4, end=None, day=(44, 44, 38, 38.5)):
    def go(w):
        intraday(w, 45.0)
        w.broker.fire("F1", leg, qty, price, end)
        bar(w, D22, *day)
    return go


def k_trail(w):
    with w.store.edit_book() as b:
        b.find("US:U")["trail_atr_mult"] = 2.5
    bar(w, D22, 47, 48, 46.5, 48)


def k_partial(w):
    k_breach(w)
    daily(w)
    w.clock.now = utc(2026, 12, 23, 15)
    w.broker.fill("F1", 15, 38.0)
    w.broker.expire("F1")
    w.add_bar(D23, 38, 38, 36, 36)
    w.next_day(D24)


def k_split(w):
    w.bars.rows["US:U"] = [(r[0], *(x / 10 for x in r[1:])) for r in w.bars.rows["US:U"]]
    bar(w, D22, 4.5, 4.5, 4.4, 4.5)


DAILY_KERNELS = {       # 이름 → (규칙, 준비). 죽일 동작은 일일 점검
    "종가 손절 → LOC": (CLOSE, k_breach),
    "OCO 손절 체결 → 장부·원장": (BOTH, k_fired("stop")),
    "부분 익절 체결": (PART, k_fired("tp", price=50.0, day=(45, 51, 45, 49))),
    "트레일링 교체": (STOP, k_trail),
    "갭 하락, 자식 만료 → LOC": (BOTH, k_fired("stop", 0, end=B.ST_EXPIRED, day=(33, 34, 32, 33))),
    "갭 하락, 자식 살아 있음 → 취소 후 LOC": (BOTH, k_fired("stop", 0, day=(33, 34, 32, 33))),
    "프리마켓에 발동했다 만료": (STOP, k_fired("stop", 0, end=B.ST_EXPIRED, day=(44, 45, 43, 44))),
    "앱에서 보호주문 취소": (BOTH, k_app_cancel),
    "부분 체결 뒤 만료 → 재시도": (CLOSE, k_partial),
    "분할 감지 → 보호 취소": (BOTH, k_split),
}
SCREEN_KERNELS = {      # 이름 → (규칙, 화면 동작). 죽은 뒤 사용자가 같은 동작을 다시 한다
    "저장(OCO+단일 등록)": (None, lambda w: save(w, PART, confirm_immediate=True)),
    "저장(가격 변경 → 교체)": (STOP, lambda w: save(w, {**STOP, "stop": 41.0}, confirm_immediate=True)),
    "해제": (BOTH, lambda w: S.disarm_rule("US:U")),
    "수동 매도 + 보호 축소": (STOP, lambda w: sell(15, order_type="limit", limit_price=46, when="next_open")),
    "장부에서 삭제": (STOP, lambda w: S.delete_holding("US:U")),
}
Trial = namedtuple("Trial", "state said points broken")


def trial(rules, setup, act, at=None, how="die", retry=False, torn=False) -> Trial:
    """준비 → (at번째 지점에서 장애) → 다시 켜기 → 점검 두 번 → 최종 상태."""
    with desk(rules) as w:
        setup(w)
        with contextlib.suppress(H.Crash), H.Hooks(w.broker, at, how, torn=torn) as hk:
            act(w)
        if retry and at is not None:
            act(w)
        daily(w)
        daily(w)
        rows = sorted(str((o["req"].order_type, o["qty"], getattr(o["req"], "stop_trigger", None), getattr(o["req"], "tp_trigger", None), o["req"].when, o["req"].limit_price))
                      for o in working(w))
        h, ru = w.book() or {}, w.store.read_state()["rules"].get("US:U", {})
        state = {"live": rows, "shares": h.get("shares"), "stop": h.get("stop"), "ledger": [(t["qty"], t["sell"]) for t in w.ledger()],
                 "rules": {k: (ru.get(k, {}).get("status"), ru.get(k, {}).get("level"), ru.get(k, {}).get("sold")) for k in ("stop", "tp")}}
        live, have, keys = sum(o["qty"] - o["filled"] for o in working(w)), w.broker.positions.get("US:U", 0), [r.client_key for r in w.broker.sent]
        broken = ([f"I1 살아 있는 매도 {live}주 > 보유 {have}주"] if live > have else []) + (["I5 같은 키로 두 번 전송"] if len(keys) != len(set(keys)) else [])
        return Trial(state, said(w), hk.names, broken)


def _deaths(kernels: dict, how: str, screen: bool = False, torn: bool = False, every: int = 1):
    n = 0
    for name, (rules, x) in kernels.items():
        setup, act = ((lambda w: None), x) if screen else (x, daily)
        base, seen = trial(rules, setup, act), 0
        assert not base.broken, (name, base.broken)
        for i, point in enumerate(base.points, 1):
            write = point.startswith(("쓰기 전", "저널 전"))
            if (how == "disk" and not write) or (torn and not point.startswith("저널 전")):
                continue
            seen += 1
            if seen % every:
                continue
            t, n = trial(rules, setup, act, i, how, screen, torn), n + 1
            where = f"{name} · {how} · {i}번째 지점({point})"
            assert not t.broken, f"{where}: {t.broken}"
            if not screen:          # 체결은 정확히 한 번 반영된다
                assert (t.state["shares"], t.state["ledger"]) == (base.state["shares"], base.state["ledger"]), f"{where}: {t.state} ≠ {base.state}"
            if "결과 불명" in t.said:  # 보냈는지 모르는 주문은 다시 보내지 않고 알린다(§3.7) — 최종 상태가 달라도 정상
                continue
            lost = [word for word in ("체결", "주문 접수", "취소되어") if word in base.said and word not in t.said]
            if how == "disk" and "기록하지 못했습니다" in t.said:       # 쓰기 실패 자체를 알렸고 같은 실행에서 다른 길로 마쳤다
                lost = []
            assert not lost, f"{where}: 알림이 사라짐 {lost}"
            if t.state != base.state:
                raise AssertionError(f"{where}: 다시 켠 뒤 상태가 다르고 설명도 없음\n  정상 {base.state}\n  결과 {t.state}\n  알림 {t.said[-300:]}")
    print(f"   {n}개 지점")


def test_death_at_every_point_of_daily():
    with H.memory_files():
        _deaths(DAILY_KERNELS, "die")


def test_death_at_every_point_of_screen_actions():
    with H.memory_files():
        _deaths(SCREEN_KERNELS, "die", screen=True)


def test_one_failed_write_at_every_point():
    with H.memory_files():
        _deaths(DAILY_KERNELS, "disk")
        _deaths(SCREEN_KERNELS, "disk", screen=True)


def test_power_cut_leaves_half_a_journal_line():
    _deaths(DAILY_KERNELS, "die", torn=True, every=4)       # 실제 파일이라 느리다 — 네 지점에 하나씩


# ---------------------------------------------------------------- 한 동작의 중간에 연결이 끊긴다
TPO = {**OFF, "take_profit": 50.0, "tp_mode": "auto"}
CLOSE_TP = {**CLOSE, "take_profit": 50.0, "tp_mode": "auto"}
SETS = {"손절": STOP, "익절": TPO, "OCO": BOTH, "부분 OCO": PART, "종가 손절+익절": CLOSE_TP}
PORT = ("get_positions", "place_order", "place_protect", "cancel_order", "get_order", "list_protects", "list_open_orders", "get_quote", "list_fills", "get_cash")
MUTATES = ("place_order", "place_protect", "cancel_order")


def _order(side, qty, cid="z"):
    return S.submit_order({"market": "US", "ticker": "U", "side": side, "qty": qty, "order_type": "limit", "limit_price": 46 if side == "sell" else 45, "when": "next_open"},
                          confirm=True, client_id=cid)


def _moved(rules):
    return {**rules, "stop": 41.0, **({"take_profit": 52.0} if rules["take_profit"] else {})}


def _unregistered(w, rules):
    S.set_kill(True)
    assert save(w, rules)["ok"]


def _shrunk(w, rules):
    w.broker.positions["US:U"] = 25


def _watching(px, first=None):
    def go(w, rules):
        if first:
            first(w)
        intraday(w, px)
    return go


def _tick(w, rules): return S.run_watch(15, notifier=lambda t: w.msgs.append(t) or True, max_ticks=3)


ACTIONS = {     # 이름 → (저장해 두고 시작하는가, 준비, 동작)
    "수동 매도 일부": (True, None, lambda w, r: _order("sell", 15)),
    "수동 매도 전량": (True, None, lambda w, r: _order("sell", 40)),
    "수동 매수": (True, None, lambda w, r: _order("buy", 2)),
    "새 가격으로 저장": (True, None, lambda w, r: save(w, _moved(r))),
    "처음 승인": (False, None, lambda w, r: save(w, r)),
    "끄기": (True, None, lambda w, r: S.disarm_rule("US:U")),
    "손절만 끄기": (True, None, lambda w, r: S.disarm_rule("US:U", "stop")),
    "내 주문 취소": (True, lambda w, r: _order("sell", 15, "y"), lambda w, r: S.cancel_order("manual:y")),
    "보호주문 모두 취소": (True, None, lambda w, r: S.cancel_protection()),
    "장부에서 삭제": (True, None, lambda w, r: S.delete_holding("US:U")),
    "가져오기(수량 줄어듦)": (True, _shrunk, lambda w, r: S.sync_apply()),
    "정지": (True, None, lambda w, r: S.set_kill(True)),
    "정지 해제 + 등록": (False, _unregistered, lambda w, r: S.set_kill(False, register=True)),
    "점검: 평온": (True, lambda w, r: bar(w, D22, 45, 45, 44, 45), lambda w, r: daily(w)),
    "점검: 손절 이탈": (True, lambda w, r: bar(w, D22, 40, 40, 38, 39), lambda w, r: daily(w)),
    "점검: 익절 도달": (True, lambda w, r: bar(w, D22, 45, 51, 45, 50.5), lambda w, r: daily(w)),
    "점검: 트레일링": (True, lambda w, r: k_trail(w), lambda w, r: daily(w)),
    "점검: 앱에서 일부 매도": (True, lambda w, r: (w.broker.positions.update({"US:U": 25}), bar(w, D22, 45, 45, 44, 45)), lambda w, r: daily(w)),
    "점검: 서버 체결": (True, lambda w, r: k_fired("stop" if r["stop_basis"] == "touch" and r["stop_mode"] == "auto" else "tp", price=39.4)(w), lambda w, r: daily(w)),
    "감시: 평온": (True, _watching(45.0), _tick),
    "감시: 보류된 손절": (True, _watching(38.0, k_breach), _tick),
    "감시: 익절 근처": (True, _watching(50.5), _tick),
}


class Cut:
    """n번째 증권사 호출부터("all") 또는 그 호출만("one") 실패한다. "lost": 그 호출이 처리된 뒤 응답을 잃는다(주문·취소만)."""

    def __init__(self, broker, n, how):
        self.b, self.n, self.how, self.i, self.names = broker, n, how, 0, []

    def __enter__(self):
        for name in PORT:
            def f(*a, _fn=getattr(self.b, name), _name=name, **k):
                self.i += 1
                self.names.append(_name)
                if self.n and (self.i == self.n or (self.how == "all" and self.i > self.n)):
                    if self.how != "lost":
                        raise B.BrokerError("연결 끊김")
                    if _name in MUTATES:
                        _fn(*a, **k)
                        raise B.BrokerError("응답 없음", unknown_outcome=True)
                return _fn(*a, **k)
            setattr(self.b, name, f)
        return self

    def __exit__(self, *exc):
        for name in PORT:
            delattr(self.b, name)


def _midfail(rules, action, n, how) -> tuple:
    """→ (호출 수 — n이 None이면 호출 이름들, 어긴 것). 끊긴 직후와, 연결이 돌아온 뒤 두 번 점검한 다음을 모두 본다."""
    saved, setup, act = action
    with desk(rules if saved else None) as w:
        if setup:
            setup(w, rules)
        had = {k: any(t is not None for t in ts) for k, ts in (("stop", [g[1] for g in guards(w)]), ("tp", [g[2] for g in guards(w)]))}
        w.msgs.clear()
        sent0 = len(w.broker.sent)
        with w.store.edit_state() as st:
            st["outbox"] = []
        with Cut(w.broker, n, how) as c:
            r = act(w, rules)
        if n is None:
            return c.names, ""
        told, live, h = said(w) + " ".join((r or {}).get("errors") or []) + " ".join((r or {}).get("warnings") or []), guards(w), w.book()
        view = S.protection("US:U")["protection"]["US:U"] if h else {"status": "none"}
        selling = sum(o["qty"] - o["filled"] for o in working(w) if o["req"].order_type != B.TYPE_PROTECT and o["req"].side == "sell")
        have = w.broker.positions.get("US:U", 0)
        on = {k for k in ("stop", "tp") if h and w.rule(k).get("armed_at") and w.rule(k).get("status") not in ("done",) and h.get(f"{k}_mode") == "auto"
              and (h.get(f"{k}_basis") or ("close" if k == "stop" else "touch")) == "touch"}
        for k, i in (("stop", 1), ("tp", 2)):
            if had[k] and k in on and not any(g[i] is not None for g in live) and selling + sum(g[0] for g in live) * (selling > 0) < have:
                heard = said(w)
                if not any(x in heard for x in ("보호주문", "취소됨", "주문 접수")):
                    return c.i, f"{k} 보호가 사라졌는데 알림이 없음(응답 {told[:120]!r})"
                if view["status"] == "watching":
                    return c.i, f"{k} 보호가 사라졌는데 상태가 watching({view['detail']})"
        if sum(g[0] for g in live) + selling > have and len(w.broker.sent) > sent0:       # 이 동작이 만든 초과만(앱에서 먼저 판 것은 제외)
            return c.i, f"살아 있는 매도 {sum(g[0] for g in live)}+{selling}주 > 보유 {have}주"
        keys = [x.client_key for x in w.broker.sent]
        if len(keys) != len(set(keys)):
            return c.i, "같은 키로 두 번 보냄"
        w.broker.quotes = {}
        w.next_day(w.clock.now.date(), 12) if w.clock.now.hour < 12 else None
        if act is ACTIONS["가져오기(수량 줄어듦)"][2]:
            act(w, rules)               # 실패한 가져오기는 사용자가 다시 누른다(그 전까지는 불일치로 멈춰 있다)
        daily(w)
        daily(w)
        live, h, have = guards(w), w.book(), w.broker.positions.get("US:U", 0)
        selling = sum(o["qty"] - o["filled"] for o in working(w) if o["req"].order_type != B.TYPE_PROTECT and o["req"].side == "sell")
        if sum(g[0] for g in live) + selling > have:
            return c.i, f"복구 뒤 살아 있는 매도 {sum(g[0] for g in live)}+{selling}주 > 보유 {have}주"
        st = {k: w.rule(k) for k in ("stop", "tp")}
        if how == "lost" and any(x.get("status") == "error" for x in st.values()):
            return c.i, "" if "결과 불명" in said(w) else "결과 불명인데 알림이 없음"
        if h is None or w.store.read_state()["kill"]["on"]:
            return c.i, ""
        for k, i in (("stop", 1), ("tp", 2)):
            touch = (h.get(f"{k}_basis") or ("close" if k == "stop" else "touch")) == "touch"
            if h.get(f"{k}_mode") == "auto" and st[k].get("armed_at") and st[k].get("status") in ("armed", "resting", "triggered") and touch:
                cover, busy = sum(g[0] for g in live if g[i] is not None), selling
                want = int(have) if k == "stop" else min(int(have), int(h.get("tp_shares") or have))
                if st["stop"].get("status") not in ("working", "triggered") and cover < min(want, int(have) - busy):
                    return c.i, f"복구 뒤 {k} 보호 {cover}주(필요 {min(want, int(have) - busy)}주) · {st[k].get('detail')}"
            elif any(g[i] is not None for g in live) and h.get(f"{k}_mode") != "auto":
                return c.i, f"복구 뒤에도 꺼진 {k} 보호가 살아 있음"
        return c.i, ""


def _midfails(part, of=8) -> list[str]:
    bad, n = [], 0
    with H.memory_files():
        for i, (sname, aname) in enumerate((s, a) for s in SETS for a in ACTIONS):
            if i % of != part:
                continue
            names, _ = _midfail(SETS[sname], ACTIONS[aname], None, "all")
            for how in ("all", "one", "lost"):
                for at, name in enumerate(names, 1):
                    if how == "lost" and name not in MUTATES:
                        continue            # 조회는 응답을 잃는 것과 실패가 같다
                    _, why = _midfail(SETS[sname], ACTIONS[aname], at, how)
                    n += 1
                    if why:
                        bad.append(f"[{sname}] {aname} · {at}번째 호출 {how}: {why}")
    print(f"   {n}가지")
    return bad


def _no_midfail(part):
    bad = _midfails(part)
    assert not bad, f"{len(bad)}건\n" + "\n".join(bad[:12])


def test_connection_dies_midway_1(): _no_midfail(0)
def test_connection_dies_midway_2(): _no_midfail(1)
def test_connection_dies_midway_3(): _no_midfail(2)
def test_connection_dies_midway_4(): _no_midfail(3)
def test_connection_dies_midway_5(): _no_midfail(4)
def test_connection_dies_midway_6(): _no_midfail(5)
def test_connection_dies_midway_7(): _no_midfail(6)
def test_connection_dies_midway_8(): _no_midfail(7)


# ================================================================ 3. 동시성
def _cut_in(kernels, action, screen=False, every=1):
    """모든(every번째마다) 증권사 호출 지점에서 다른 화면이 끼어든다 → (이름, 지점, 끼어든 뒤 나간 주문, 무대 요약)."""
    for name, (rules, x) in kernels.items():
        setup, act = ((lambda w: None), x) if screen else (x, daily)
        points = [(i, p) for i, p in enumerate(trial(rules, setup, act).points, 1) if p.startswith("호출")]
        for i, point in points[::every]:
            with desk(rules) as w:
                setup(w)
                mark = []
                with H.Hooks(w.broker, i, act=lambda p: (mark.append(len(w.broker.sent)), action(w))):
                    act(w)
                if mark:
                    yield name, i, point, w.broker.sent[mark[0]:], w


def test_kill_switch_cuts_in():
    """킬 스위치를 켠 뒤에는 새 주문이 나가지 않는다. '보내기 직전'에 켠 것(이미 떠난 요청)만 예외다."""
    n = 0
    with H.memory_files():
        for kernels, screen in ((DAILY_KERNELS, False), (SCREEN_KERNELS, True)):
            for name, i, point, after, w in _cut_in(kernels, lambda w: S.set_kill(True, "비상"), screen):
                n += 1
                late = after[1:] if point in ("호출 전 place_order", "호출 전 place_protect") else after
                assert not late, f"{name} {i}({point}): 킬 스위치를 켠 뒤 주문이 나감 {late}"
    print(f"   끼어든 지점 {n}개")


def test_other_screen_edits_survive():
    """점검·저장 도중 다른 화면이 장부를 고쳐도 양쪽 변경이 모두 남는다."""
    def memo(w):
        with w.store.edit_book() as b:
            b.data["새필드"] = 1
            if b.find("US:U"):
                b.find("US:U")["thesis"] = "동시에 적음"
    n = 0
    with H.memory_files():
        for kernels, screen in ((DAILY_KERNELS, False), (SCREEN_KERNELS, True)):
            for name, i, point, _, w in _cut_in(kernels, memo, screen, every=2):
                n += 1
                d = w.store.read_book()
                assert d.data["새필드"] == 1 and (d.find("US:U") or {"thesis": "동시에 적음"})["thesis"] == "동시에 적음", (name, i, point)
    print(f"   끼어든 지점 {n}개")


class _Steady:
    def get(self, m, t, now): return B.Quote(m, t, 45.0, now)


def _parts(d, slow=0.0):
    """실제 프로세스끼리 나눠 쓰는 무대: 실전 설정 + 파일에 상태를 두는 PaperBroker(= 함께 쓰는 증권사)."""
    cfg = load_config({"TRADING_DATA_DIR": str(d), "TRADING_MODE": "live", "TRADING_LIVE_ACK": "REAL-MONEY", **KEYS}, ROOT)
    clock, rows = Clock(utc(2026, 12, 23, 12)), json.loads((Path(d) / "bars.test").read_text(encoding="utf-8"))
    bars = StaticBars({k: [(date.fromisoformat(r[0]), *r[1:]) for r in v] for k, v in rows.items()})
    br = PaperBroker(Path(d) / "paper_broker.json", _Steady(), clock, None, {}, profile="toss")
    if slow:
        real = br.place_order
        br.place_order = lambda req: (time.sleep(slow), real(req))[1]
    return cfg, clock, bars, br


def _worker(job: dict) -> None:
    d = Path(job["dir"])
    cfg, clock, bars, br = _parts(d, job.get("slow", 0))
    print("ready", flush=True)
    while not (d / "go").exists():
        time.sleep(0.005)
    if job["do"] == "daily":
        r = Engine(cfg, br, bars=bars, clock=clock, notifier=lambda t: True).run_daily()
        print(json.dumps({"ok": r["ok"], "errors": r["errors"]}, ensure_ascii=False), flush=True)
        return
    st = ST.Store(cfg)
    for _ in range(job["n"]):
        with st.edit_book() as b:
            b.data["cnt"] = b.data.get("cnt", 0) + 1
            b.find("US:ETC")["thesis"] = str(int(b.find("US:ETC").get("thesis") or 0) + 1)
        with st.edit_state() as s:
            s["cnt"] = s.get("cnt", 0) + 1
    print(json.dumps({"ok": True}), flush=True)


def _race(jobs):
    with tempfile.TemporaryDirectory(prefix="chaos-mp-") as tmp:
        d = Path(tmp)
        days = [x.isoformat() for x in trading_days("US", D22 - timedelta(days=60), 60) if x <= D22][-31:]
        flat = [[x, 45, 45.5, 44.5, 45] for x in days[:-1]]
        (d / "bars.test").write_text(json.dumps({"US:U": flat + [[days[-1], 44, 44.5, 38.5, 39.0]], "US:TR": flat + [[days[-1], 46, 49, 46, 48]], "US:ETC": flat}), encoding="utf-8")
        hs = [World.h("U"), World.h("TR", name="추적", trail_atr_mult=2.5), World.h("ETC", name="기타", stop=None, stop_mode="alert")]
        (d / "holdings.json").write_text(json.dumps({"holdings": hs, "watch": []}, ensure_ascii=False, indent=2), encoding="utf-8")
        (d / "paper_broker.json").write_text(json.dumps({"version": 1, "cash": {"KRW": 0, "USD": 0}, "book_seen": {}, "orders": {}, "fills": [], "seq": 0,
                                                         "positions": {f"US:{t}": {"qty": 40, "avg": 20.0, "name": ""} for t in ("U", "TR", "ETC")}}), encoding="utf-8")
        cfg, clock, bars, br = _parts(d)
        clock.now, eng = utc(2026, 12, 22, 12), Engine(cfg, br, bars=bars, clock=clock)
        with eng.store.edit_state() as s:
            s["kill"] = {"on": False, "reason": "", "at": None}
        eng.arm("US:U", "stop")
        eng.arm("US:TR", "stop")
        ps = [subprocess.Popen([sys.executable, "-X", "utf8", __file__, "--worker", json.dumps({**j, "dir": tmp})], stdout=subprocess.PIPE, stderr=subprocess.PIPE) for j in jobs]
        try:
            for p in ps:
                assert p.stdout.readline().strip() == b"ready", p.stderr.read().decode("utf-8", "ignore")[-800:]
            (d / "go").write_text("1")
            out = [json.loads(p.communicate(timeout=60)[0]) for p in ps]
        finally:
            for p in ps:
                if p.poll() is None:
                    p.kill()
        assert not list(d.glob("*.tmp"))
        return out, eng.journal.orders(), json.loads((d / "paper_broker.json").read_text(encoding="utf-8")), eng.store.read_book(), eng.store.read_state()


def test_three_processes_one_order():
    out, js, pb, _, _ = _race([{"do": "daily", "slow": 0.3}] * 3)
    assert all(r["ok"] for r in out), out
    assert [(o.kind, o.qty) for o in js.values()] == [("stop", 40)] and [(o["qty"], o["when"]) for o in pb["orders"].values()] == [(40, "close")]


def test_processes_keep_each_others_edits():
    out, js, _, book, st = _race([{"do": "daily", "slow": 0.2}, {"do": "edit", "n": 40}, {"do": "edit", "n": 40}])
    assert all(r["ok"] for r in out), out
    assert book.data["cnt"] == st["cnt"] == 80 and book.find("US:ETC")["thesis"] == "80"
    assert book.find("US:TR")["stop"] > 39.5 and st["rules"]["US:TR"]["stop"]["level"] == book.find("US:TR")["stop"] and len(js) == 1


# ================================================================ 4. 입력 오염
NAN, INF = float("nan"), float("inf")
DIRTY = [
    {}, {"shares": "40"}, {"shares": "40주"}, {"shares": -40}, {"shares": NAN}, {"shares": INF}, {"shares": None}, {"shares": True}, {"shares": [40]}, {"shares": 0.4}, {"shares": 1e18},
    {"cost": "20"}, {"cost": "1,200"}, {"cost": NAN}, {"cost": -3}, {"cost": {"a": 1}}, {"stop": "39.5"}, {"stop": "39,5"}, {"stop": -39.5}, {"stop": NAN}, {"stop": 0}, {"stop": 1e-9},
    {"stop": 1e12}, {"stop": [1]}, {"stop_basis": "종가"}, {"stop_basis": ["touch"]}, {"stop_mode": "AUTO"}, {"stop_mode": ["auto"]}, {"take_profit": NAN, "tp_mode": "auto"},
    {"take_profit": 10.0, "tp_mode": "auto"}, {"tp_shares": "열"}, {"trail_atr_mult": "x"}, {"trail_atr_mult": -2}, {"trail_atr_mult": 1e9}, {"market": "us"}, {"ticker": 5930},
    {"ticker": "A:B"}, {"ticker": "u"}, {"ticker": " U "}, {"ticker": None}, {"ticker": ["U"]}, {"name": None}, {"name": 12}, {"name": ["a"]},
]
BAD_KEYS = [{"market": "JP"}, {"market": None}, {"market": ""}, {"ticker": ""}]        # → D17


def polluted(patch=None, extra=None):
    """망가진 항목 하나 + 멀쩡한 두 종목(종가 손절이 발동한 ZZ, 보호주문을 걸어야 하는 YY)."""
    with desk(STOP) as w:
        with w.store.edit_book() as b:
            b.holdings.extend([World.h("ZZ", name="멀쩡"), World.h("YY", name="보호", stop_basis="touch")])
        for t in ("ZZ", "YY"):
            w.broker.positions[f"US:{t}"] = 40
            w.set_bars(f"US:{t}", [45.0] * 20)
            w.arm("stop", f"US:{t}")
        with w.store.edit_book() as b:
            b.find("US:U").update(patch or {})
            if extra is not None:
                b.holdings.insert(0, extra)
        n = len(w.broker.sent)
        w.add_bar(D22, 44, 44, 38, 38, key="US:ZZ")
        w.add_bar(D22, 45, 45, 44, 45, key="US:YY")
        bar(w, D22, 45, 45, 44, 45)
        r = daily(w)
        new = [(x.ticker, x.order_type == B.TYPE_PROTECT) for x in w.broker.sent[n:]]
        for v in (S.portfolio(), S.orders(), S.sync_preview(), S.disarm_rule("US:U")):
            json.dumps(v)
        return r, ("ZZ", False) in new, ("YY", True) in new, [x for x in new if x[0] not in ("ZZ", "YY")]


def test_one_dirty_row_does_not_stop_the_others():
    with H.memory_files():
        for patch, extra in [(p, None) for p in DIRTY] + [({}, "AAPL"), ({}, [1, 2])]:
            r, sold, guarded, mine = polluted(patch, extra)
            assert r["ok"] and sold and guarded and not mine, (patch, extra, r["errors"], sold, guarded, mine)
        for patch in BAD_KEYS:
            r, sold, guarded, mine = polluted(patch)
            assert r["ok"] and sold and guarded and not mine, patch
    print(f"   {len(DIRTY) + 2 + len(BAD_KEYS)}가지 통과")


def test_damaged_files_are_never_overwritten_and_always_reported():
    """장부·상태·저널이 깨져도: 덮어쓰지 않고, 주문을 내지 않고, 알린다(값이 null인 상태 파일은 D25)."""
    for which, text in (("book", '{"holdings": ['), ("book", "[]"), ("book", ""), ("state", "{"), ("state", "[]"), ("state", '{"rules": 3}')):
        with desk(CLOSE) as w:
            bar(w, D22, 40, 40, 38, 39)
            p = w.cfg.book_path if which == "book" else w.cfg.state_path
            p.write_text(text, encoding="utf-8")
            r = daily(w)
            assert not r["ok"] and not w.broker.sent and w.msgs and p.read_text(encoding="utf-8") == text, (which, text)
    with desk(CLOSE) as w:              # BOM이 붙은 장부, 모르는 필드가 있는 옛 상태 파일, 잘린 저널
        bar(w, D22, 40, 40, 38, 39)
        w.cfg.book_path.write_bytes(b"\xef\xbb\xbf" + w.cfg.book_path.read_bytes())
        st = json.loads(w.cfg.state_path.read_text(encoding="utf-8"))
        old = {k: v for k, v in st.items() if k not in ("settled", "protect", "outbox", "alerts")} | {"옛필드": 1}
        w.cfg.state_path.write_text(json.dumps(old, ensure_ascii=False), encoding="utf-8")
        with open(w.cfg.journal_path, "ab") as f:
            f.write(b'{"ts": "2026-12-22T12:00:00+00:00", "event": "sub')
        assert daily(w)["ok"] and sells(w) == [(40, "close", "limit")] and w.store.read_state()["옛필드"] == 1 and "읽을 수 없는 줄" in said(w)


def test_config_error_sends_nothing():
    """I4: 설정 오류가 생기면 점검·감시·저장·수동 주문 어느 길로도 새 주문이 나가지 않는다(이미 걸린 보호주문은 그대로)."""
    with H.memory_files():
        for name, (rules, setup) in DAILY_KERNELS.items():
            with desk(rules) as w:
                setup(w)
                n, cfg = len(w.broker.sent), replace(w.cfg, errors=("증권사 키가 없습니다",))
                S.deps.config = lambda c=cfg: c
                daily(w)
                save(w, {**STOP, "stop": 41.0}, confirm_immediate=True)
                S.arm_rule("US:U", "stop", confirm_live=True, confirm_immediate=True)
                w.clock.now, w.broker.quotes = utc(2026, 12, 28, 16), {"US:U": 30.0}
                sell(1)
                S.run_watch(15, max_ticks=3)
                assert len(w.broker.sent) == n and "설정 오류" in said(w), (name, w.broker.sent[n:])


def test_service_never_raises():
    """공개 함수에 이상한 입력: 예외가 밖으로 나오지 않고 JSON으로 바꿀 수 있는 답이 온다. 매수·미승인 주문도 나가지 않는다."""
    import random

    import pandas as pd

    class Weird:
        def __str__(self): raise RuntimeError
        __repr__ = __str__
    junk = [None, "", " ", "x", "US:U", "US:NONE", "KR:", ":", 0, -1, 1, 1.5, 1e308, NAN, INF, True, False, [], {}, [1], {"a": 1}, b"x", 10 ** 400, "9" * 400, "🙂",
            date(2026, 1, 1), Weird(), len, "\x00", "stop", "tp", "auto", "touch"]
    good = {"market": "US", "ticker": "U", "side": "sell", "qty": 5, "order_type": "limit", "limit_price": 45.0, "when": "next_open", "shares": 5, "cost": 10}
    n = 0
    with H.memory_files():
        for seed in range(50):
            rng = random.Random(seed)
            j = lambda: rng.choice(junk)        # noqa: E731
            pay = lambda: rng.choice([j(), {**good, **{rng.choice(list(good) + ["stop", "buy_date", "name"]): j() for _ in range(rng.randint(1, 3))}}])     # noqa: E731
            u, some = lambda: rng.choice(["US:U", j()]), lambda: {**OFF, **{rng.choice(list(OFF)): j() for _ in range(rng.randint(1, 3))}}     # noqa: E731
            calls = {
                "status": lambda: S.status(j()), "set_kill": lambda: (S.set_kill(j(), j()), S.set_kill(False))[1], "portfolio": lambda: S.portfolio(j()), "lookup": lambda: S.lookup(j(), j()),
                "suggest_bracket": lambda: S.suggest_bracket(j()), "find_ticker": lambda: S.find_ticker(j(), j()), "save_holding": lambda: S.save_holding(pay(), create=j()),
                "delete_holding": lambda: S.delete_holding(rng.choice([j(), "US:NONE"])), "save_bracket": lambda: S.save_bracket(u(), **some(), confirm_immediate=j(), confirm_live=False),
                "arm_rule": lambda: S.arm_rule(u(), j(), confirm_immediate=j(), confirm_live=False), "disarm_rule": lambda: S.disarm_rule(u(), j()), "sync_preview": lambda: S.sync_preview(),
                "sync_apply": lambda: S.sync_apply(rng.choice([j(), []])), "sizing": lambda: S.sizing(j(), j(), j()), "preview_order": lambda: S.preview_order(pay()),
                "submit_order": lambda: S.submit_order(pay(), confirm=False, client_id=j()), "cancel_order": lambda: S.cancel_order(j()), "protection": lambda: S.protection(j()),
                "cancel_protection": lambda: S.cancel_protection(j()), "broker_check": lambda: S.broker_check(), "orders": lambda: S.orders(j(), j()),
                "run_daily": lambda: S.run_daily(j() is None, None), "run_watch": lambda: S.run_watch(j(), None, rng.choice([0, 1])), "price_history": lambda: S.price_history(j(), j(), j()),
                "refresh_prices": lambda: S.refresh_prices(), "record_equity": lambda: S.record_equity(), "recheck_orders": lambda: S.recheck_orders(j())}
            public = {k for k, f in vars(S).items() if k[0] != "_" and getattr(f, "__module__", "") == S.__name__ and callable(f) and not isinstance(f, S._Deps)} - {"make_engine"}
            assert public == set(calls), f"시험하지 않는 공개 함수: {public ^ set(calls)}"
            with desk(mode=("live", "paper")[seed % 2]) as w:
                for call in calls.values():
                    v, n = call(), n + 1
                    if not (v is None or isinstance(v, pd.DataFrame)):
                        json.dumps(v)
                        assert isinstance(v, list) or "ok" in v
                assert seed % 2 or not w.broker.sent, "확인·승인 없이 주문이 나감"
    print(f"   호출 {n}번")


# ================================================================ 5. 찾아서 고친 결함(D01~D36)의 재현 — 옳은 동작을 주장한다
def strict(w):
    """실제 어댑터처럼: 현재가가 감시가를 이미 지났으면 등록을 거절한다."""
    real = w.broker.place_protect

    def place(req):
        p = w.broker.get_quote(req.market, req.ticker).price
        if (req.stop_trigger is not None and p <= req.stop_trigger) or (req.tp_trigger is not None and p >= req.tp_trigger):
            w.broker.sent.append(req)
            return B.OrderAck(B.ST_REJECTED, message="이미 감시가를 지남", reason=B.REJ_ALREADY_MET)
        return real(req)
    w.broker.place_protect = place


def d01_split_then_sync_sells_everything():
    """8:1 분할 뒤 [증권사에서 가져오기]: 장부 평단이 증권사와 3%만 달라도 분할로 못 알아보고, 옛 단위 손절가로 전량을 시장가에 판다."""
    with desk(STOP) as w:
        strict(w)
        w.broker.positions["US:U"] = 320
        w.broker.get_positions = lambda: [B.BrokerPosition("US", "U", 320, 20.6 / 8, 320, "유니티")]        # 장부 평단 20.0
        w.bars.rows["US:U"] = [(r[0], *(x / 8 for x in r[1:])) for r in w.bars.rows["US:U"]]
        bar(w, D22, 5.6, 5.7, 5.5, 5.6)
        w.clock.now, w.broker.quotes = utc(2026, 12, 23, 16), {"US:U": 5.6}
        r = S.sync_apply()
        assert not w.broker.sells_sent, f"동기화가 {sells(w)}를 냈다 — {r['events'][-1]}"


def d02_quantity_typo_sells_everything():
    """익절 수량을 파일에서 '10주'로 잘못 적으면(숫자로 못 읽음) 재승인 없이 전량 익절로 바뀐다."""
    with desk(PART) as w:
        with w.store.edit_book() as b:
            b.find("US:U")["tp_shares"] = "10주"
        bar(w, D22, 45, 45, 44, 45)
        daily(w)
        assert max((q for q, _, tp in guards(w) if tp), default=0) <= 10, f"서버에 걸린 익절: {guards(w)}"


def d03_unseen_take_profit_is_sold_again():
    """서버에서 익절 10주가 막 팔렸는데 화면은 모른다. 그때 익절가만 52로 올려 저장하면 10주를 더 판다."""
    with desk(PART) as w:
        intraday(w, 49.0)
        w.broker.fire("F1", "tp", price=50.0)
        save(w, {**PART, "take_profit": 52.0})
        assert not [g for g in guards(w) if g[2]], f"이미 10주를 팔았는데 다시 걸린 익절: {guards(w)}"


def _off_still_sells(prepare, off, rules=STOP):
    with desk(rules) as w:
        prepare(w)
        r = S.disarm_rule("US:U", off)
        assert r["ok"] and not guards(w), f"껐는데 살아 있는 보호주문 {guards(w)} · 화면에 보이는 말: [{r['protection']['status']}] {r['protection']['detail']}"


def d04a_off_but_alive_unknown_order():
    """결과를 모르는 수동 주문이 하나 있으면, 자동 매도를 꺼도 서버 보호주문이 취소되지 않고 남아 판다."""
    def prepare(w):
        w.broker.next = "timeout"
        sell(5, order_type="limit", limit_price=46, when="next_open")
    _off_still_sells(prepare, "stop")


def d04b_off_but_alive_after_trigger():
    """발동했다가 미체결인(또는 다시 감시로 돌아간) 보호주문은 자동 매도를 꺼도 취소되지 않는다."""
    def prepare(w):
        intraday(w, 45.0)
        w.broker.fire("F1", "stop", 0)
        daily(w)
        w.broker.orders["F1"]["leg"] = ""           # 토스: 주문 처리에 실패하면 감시로 돌아간다
    _off_still_sells(prepare, "stop")


def d04c_take_profit_off_while_stop_is_pending():
    """종가 손절이 발동했지만 보류된 상태(킬 스위치·불일치·한도)에서 익절을 끄면, 익절 보호주문이 '서버 감시 중'인 채 남아 판다."""
    def prepare(w):
        S.set_kill(True)
        k_breach(w)
        daily(w)
    _off_still_sells(prepare, "tp", {**CLOSE, "take_profit": 50.0, "tp_mode": "auto"})


def _guard_gone_silently(break_it):
    with desk(STOP) as w:
        daily(w)
        w.msgs.clear()
        break_it(w)
        bar(w, D22, 45, 45, 44, 45)
        daily(w)
        assert guards(w) or "유니티" in said(w), "서버 손절이 취소됐는데 알림이 한 줄도 없다"


def d05a_hand_edited_stop_drops_protection_silently():
    """장부의 손절가를 파일에서 39.5 → 39.0으로 고치면, 다음 점검이 서버 손절을 취소하고 아무 말도 하지 않는다."""
    def edit(w):
        with w.store.edit_book() as b:
            b.find("US:U")["stop"] = 39.0
    _guard_gone_silently(edit)


def d05b_basis_typo_drops_protection_silently():
    """stop_basis 오타(tuoch) 하나로 서버 손절이 조용히 사라진다."""
    def edit(w):
        with w.store.edit_book() as b:
            b.find("US:U")["stop_basis"] = "tuoch"
    _guard_gone_silently(edit)


def d05c_lost_state_file_drops_all_protection_silently():
    """상태 파일을 지우면(깨진 파일을 치우는 흔한 복구) 다음 점검이 서버 손절을 전부 취소하고 아무 말도 하지 않는다."""
    _guard_gone_silently(lambda w: w.cfg.state_path.unlink())


def _stop_survives(how):
    lost = []
    for i, point in enumerate(trial(CLOSE, k_breach, daily).points, 1):
        t = trial(CLOSE, k_breach, daily, i, how)
        if not t.state["live"] and "손절" not in t.said and "결과 불명" not in t.said:
            lost.append((i, point))
    assert not lost, f"다시 켜도 주문이 없고 손절 알림도 없는 지점: {lost}"


def d06a_crash_loses_the_stop():
    """일일 점검이 '이 봉은 봤다'(last_bar)를 먼저 적고 발동을 나중에 적는다. 그 사이에 죽으면 그 봉의 손절은 영영 사라진다."""
    _stop_survives("die")


def d06b_one_failed_write_loses_the_stop():
    """같은 자리에서 상태 파일 쓰기가 한 번 실패해도(백업·백신이 파일을 잡고 있음) 손절이 사라진다."""
    _stop_survives("disk")


def d07_breached_alert_stop_hides_take_profit():
    """손절은 알림만(이미 이탈), 익절은 종가 기준 자동: 종가가 익절가를 사흘 넘겨도 팔지 않고 알리지도 않는다."""
    with desk(h={"stop": 60.0}) as w:
        assert save(w, {**CLOSE, "stop": 60.0, "stop_mode": "alert", "take_profit": 50.0, "tp_basis": "close", "tp_mode": "auto"}, confirm_immediate=True)["ok"]
        daily(w)
        for d, px in ((D22, 51.0), (D23, 52.0), (D24, 53.0)):
            bar(w, d, px, px, px, px)
            daily(w)
        assert sells(w) or "익절" in said(w), "종가 51·52·53 ≥ 익절가 50인데 주문도 알림도 없다"


def d08_manual_market_sell_leaves_oversized_guard():
    """장중 시장가로 15주를 판다(응답은 '접수', 체결은 바로 뒤). 보호주문이 40주로 남아 보유 25주를 넘는다 → 발동해도 거절된다."""
    with desk(STOP) as w:
        intraday(w, 45.0)
        real = w.broker.place_order

        def place(req):
            ack = real(req)
            w.broker.fill(ack.order_id, price=45.0)
            return ack
        w.broker.place_order = place
        r = sell(15)
        assert sum(g[0] for g in guards(w)) <= w.broker.positions["US:U"], \
            f"보호주문 {guards(w)} > 보유 {w.broker.positions['US:U']}주 · 화면: [{r['protection']['status']}] {r['protection']['detail']}"


def _keeps_guard_when_it_cannot_sell(w, key="US:U"):
    daily(w)
    assert guards(w) or w.broker.sells_sent, f"보호주문을 먼저 취소했는데 매도는 못 냈다 → 무방비. 상태: {w.rule('stop', key).get('detail')}"


def d09a_daily_limit_cancels_guard_first():
    """하루 주문 한도에 걸린 손절: 살아 있던 서버 보호주문만 취소되고 매도는 나가지 않는다."""
    with desk(STOP, TRADING_MAX_AUTO_ORDERS_PER_DAY="0") as w:
        bar(w, D22, 45, 45, 39.0, 41)
        _keeps_guard_when_it_cannot_sell(w)


def d09b_balance_hiccup_cancels_guard_first():
    """취소 직후 잔고 조회가 한 번 실패하면 보호주문도 매도 주문도 없는 상태로 하루를 보낸다."""
    with desk(STOP) as w:
        bar(w, D22, 45, 45, 39.0, 41)
        real, n = w.broker.get_positions, []

        def flaky():
            n.append(1)
            if len(n) == 2:
                raise B.BrokerError("잔고 일시 오류")
            return real()
        w.broker.get_positions = flaky
        _keeps_guard_when_it_cannot_sell(w)


def d09c_kr_cancels_guard_but_cannot_reserve():
    """국내는 다음 장 예약이 없다. 저가가 손절가에 닿은 날 21시 점검이 살아 있는 보호주문을 취소하고 아무 주문도 내지 못한다."""
    w = World(holdings=[World.h("005930", "KR", name="삼성전자", shares=120, stop=63700, stop_basis="touch")], toss=True)
    w.set_bars("KR:005930", [70000.0] * 20, end=D22)
    w.arm("stop", "KR:005930")
    w.daily()
    w.add_bar(D23, 65000, 65500, 63600, 64500, key="KR:005930")
    w.next_day(D23)
    w.daily()
    assert guards(w) or w.broker.sells_sent, f"무방비: {w.rule('stop', 'KR:005930')['detail']}"


def d10_oco_target_touched_but_unfilled_leaves_no_stop():
    """OCO 익절이 발동해 지정가에 미체결 → 서버의 손절 다리는 죽었다. 감시가 돌고 있어도 손절가 아래로 떨어질 때 팔지 않고, 상태는 '서버 감시 중'이다."""
    with desk(BOTH) as w:
        intraday(w, 49.0, 15)
        w.broker.fire("F1", "tp", 0)
        daily(w)
        detail = w.rule()["detail"]
        w.broker.quotes = {"US:U": 38.0}
        w.eng().run_watch(15, max_ticks=4)
        assert w.broker.sells_sent, f"현재가 38 ≤ 손절가 39.5인데 매도 없음(손절 상태: '{detail}')"


def d11_unknown_order_claims_the_stop_fill():
    """결과 불명 수동 매도(실제로는 접수 안 됨)가 서버 손절이 만든 자식 주문의 체결을 자기 것으로 채택 → 같은 체결이 원장·장부에 두 번."""
    with desk(STOP) as w:
        intraday(w, 45.0, 15)
        w.broker.next = "timeout"
        sell(40, order_type="limit", limit_price=46)
        w.broker.fire("F1", "stop", price=39.4)
        w.broker.fills[-1] = replace(w.broker.fills[-1], order_id="F1-C")      # 토스의 체결 내역은 자식 주문 번호로 나온다
        bar(w, D22, 44, 44, 38, 38.5)
        daily(w)
        assert [t["qty"] for t in w.ledger()] == [40], f"40주를 한 번 팔았는데 원장은 {[(t['qty'], t['note'][:5]) for t in w.ledger()]}"


def d12_sync_after_failed_lookup_books_the_fill_twice():
    """주문 조회가 잠깐 실패한 채 동기화하면, 다음 점검이 같은 체결을 또 뺀다 → 보유 20주인데 장부에서 종목과 규칙이 사라지고 보호주문도 취소된다."""
    with desk(STOP) as w:
        intraday(w, 45.0)
        sell(20)
        oid = next(i for i, o in w.broker.orders.items() if o["req"].order_type == "market")
        w.broker.fill(oid, price=45.0)
        real = w.broker.get_order

        def down(_):
            raise B.BrokerError("일시 오류")
        w.broker.get_order = down
        S.sync_apply()
        w.broker.get_order = real
        bar(w, D22, 45, 45, 44, 45)
        daily(w)
        assert (w.book() or {}).get("shares") == w.broker.positions["US:U"] == 20, f"증권사 {w.broker.positions['US:U']}주, 장부 {w.book()}, 보호 {guards(w)}"


def d13_reapproving_unknown_registers_a_second_guard():
    """네트워크가 끊긴 채 등록(실제로는 접수됨) → 안내대로 재승인하면 증권사에 다시 묻지 않고 하나 더 건다(보유 40주에 80주)."""
    with desk() as w:
        real, w.broker.protect_next = w.broker.list_protects, ["timeout_accepted"]

        def down():
            raise B.BrokerError("네트워크 끊김")
        w.broker.list_protects = down
        save(w, STOP)
        w.broker.list_protects = real
        save(w, STOP, confirm_immediate=True)
        assert sum(g[0] for g in guards(w)) <= 40, f"서버에 걸린 우리 보호주문: {guards(w)}"


def d14a_ten_minute_outage_disables_the_stop():
    """감시 중 증권사가 10분 멈추면(5분마다 거절) 재시도 3번을 다 쓰고 손절을 포기한다. 복구돼도 팔지 않는다."""
    with desk(CLOSE) as w:
        bar(w, D22, 40, 40, 38, 39)
        real, w.broker.place_order = w.broker.place_order, lambda req: B.OrderAck(B.ST_REJECTED, message="시스템 점검 중")
        daily(w)
        w.clock.now, w.broker.quotes = utc(2026, 12, 23, 15), {"US:U": 38.0}
        w.eng().run_watch(60, max_ticks=12)
        w.broker.place_order = real
        w.clock.now = utc(2026, 12, 23, 18)
        w.eng().run_watch(60, max_ticks=8)
        assert sells(w), f"복구 뒤에도 매도 없음: {w.rule()['detail']}"


def d14b_checks_while_closed_use_up_retries():
    """장이 닫힌 시간의 '지금 점검'은 세션 거절일 뿐인데 재시도로 센다. 세 번 누르면 다음 거래일 21시에 손절을 포기한다."""
    with desk(CLOSE) as w:
        real = w.broker.place_order

        def place(req):             # 토스: 그 거래일이 아니면 LOC·당일 지정가 모두 받지 않고, 이 계좌는 21시에 LOC를 받지 않는다
            if w.clock.now < utc(2026, 12, 28, 1) or req.when == "close":
                return B.OrderAck(B.ST_REJECTED, message="지금은 받지 않는 주문", reason=B.REJ_SESSION)
            return real(req)
        w.broker.place_order = place
        for d in (D22, D23):
            w.add_bar(d, 45, 45, 45, 45)
        w.add_bar(D24, 40, 40, 38, 38)
        for t in (utc(2026, 12, 24, 23), utc(2026, 12, 25, 1), utc(2026, 12, 25, 12), utc(2026, 12, 28, 12)):
            w.clock.now = t
            daily(w)
        assert sells(w), f"장이 열리는 날인데 매도 없음: {w.rule()['detail']}"


def d14c_no_fallback_when_retries_are_zero():
    """TRADING_MAX_EXIT_RETRIES=0이면 LOC가 세션 사유로 거절됐을 때 문서(§10.6)의 '지정가로 한 번 바꿔 낸다'가 실행되지 않는다."""
    with desk(CLOSE, TRADING_MAX_EXIT_RETRIES="0") as w:
        bar(w, D22, 40, 40, 38, 39)
        real = w.broker.place_order
        w.broker.place_order = lambda r: B.OrderAck(B.ST_REJECTED, message="접수 시간 아님", reason=B.REJ_SESSION) if r.when == "close" else real(r)
        daily(w)
        assert sells(w) == [(40, "next_open", "limit")], w.rule()["detail"]


def d15_stop_rejected_later_waits_another_day():
    """접수된 손절이 밤사이 거부된 것을 다음 21시 점검이 발견해도 '5분 뒤 재시도'만 적고 끝난다 → 하루가 더 밀린다."""
    with desk(CLOSE) as w:
        bar(w, D22, 40, 40, 38, 39)
        daily(w)
        w.broker.orders["F1"]["status"] = B.ST_REJECTED
        bar(w, D23, 38, 38, 36, 36)
        daily(w)
        assert len(sells(w)) == 2, f"다시 낸 주문 없음: {w.rule()['detail']}, 다음 시도 {w.rule().get('retry_after')} 이후(= 내일 21시 점검)"


def d16_refused_delete_already_removed_the_guard():
    """진행 중 주문 때문에 '삭제할 수 없습니다'라고 답하지만 보호주문은 이미 취소했다."""
    with desk(STOP) as w:
        sell(5, order_type="limit", limit_price=46, when="next_open")
        r = S.delete_holding("US:U")
        assert not r["ok"] and guards(w), f"삭제 거부({r['errors']}) 뒤 남은 보호주문: {guards(w)}"


def d17_one_bad_row_stops_guards_of_later_holdings():
    """장부에 시장 코드가 잘못된 항목이 하나 있으면(JP, 빈칸) 그 뒤 종목들의 보호주문 등록·갱신이 매일 중단된다."""
    for patch in BAD_KEYS:
        r, _, guarded, _ = polluted(patch)
        assert guarded, f"{patch}: 멀쩡한 YY의 보호주문이 걸리지 않음. 점검 결과 {r['errors']}"


def d18a_broken_ledger_stops_every_stop():
    """실현손익 원장 파일이 깨져 있으면 체결 하나를 적지 못해 점검 전체가 멈춘다 → 다른 종목의 손절도 나가지 않는다."""
    _others_still_sold(lambda w: w.cfg.ledger_path.write_text("{", encoding="utf-8"))


def d18b_comma_in_cost_stops_every_stop():
    """평단을 '1,200'처럼 적은 종목이 체결되는 날에는 다른 종목의 손절 판정까지 건너뛴다."""
    def patch(w):
        with w.store.edit_book() as b:
            b.find("US:U")["cost"] = "1,200"
        save(w, {**STOP, "stop": 40.0})
    _others_still_sold(patch)


def _others_still_sold(break_it):
    with desk(STOP) as w:
        with w.store.edit_book() as b:
            b.holdings.append(World.h("ZZ", name="다른종목"))
        w.broker.positions["US:ZZ"] = 40
        w.set_bars("US:ZZ", [45.0] * 20)
        w.arm("stop", "US:ZZ")
        break_it(w)
        intraday(w, 45.0)
        w.broker.fire(next(i for i, o in w.broker.orders.items() if o["status"] == "new"), "stop", price=39.4)
        w.add_bar(D22, 44, 44, 38, 38, key="US:ZZ")
        bar(w, D22, 44, 44, 38, 38.5)
        r = daily(w)
        assert [x for x in w.broker.sells_sent if x.ticker == "ZZ"], f"ZZ 종가 38 ≤ 39.5인데 매도 없음. 점검 결과: {r['errors']}"


def d19_kill_switch_ignored_mid_replacement():
    """보호주문을 취소·확인하는 사이(최대 10초) 킬 스위치를 켜도 새 보호주문이 나간다."""
    with desk(STOP) as w:
        real = w.broker.cancel_order
        w.broker.cancel_order = lambda oid: (S.set_kill(True, "비상"), real(oid))[1]
        n = len(w.broker.sent)
        save(w, {**STOP, "stop": 41.0})
        assert len(w.broker.sent) == n, f"킬 스위치를 켠 뒤 나간 주문: {w.broker.sent[n:]}"


def d20_kill_off_does_not_register_guards():
    """처음 연결할 때처럼 정지 상태에서 저장한 규칙은, 명령줄·서비스로 정지를 풀어도 다음 21시까지 서버에 걸리지 않고 옛 사유가 남는다."""
    with desk() as w:
        S.set_kill(True, "실전 첫 연결")
        save(w, STOP)
        r = S.set_kill(False)
        assert guards(w) or r["warnings"], f"정지 해제 응답에 안내 없음, 보호 상태: {S.protection('US:U')['protection']['US:U']['detail']}"


def d21_cancelled_in_app_comes_back():
    """앱에서 취소한 보호주문을 반영하는 도중에 죽으면(쓰기 두 번 사이), '자동 매도를 멈췄습니다'라고 알려 놓고 다음 점검이 다시 건다."""
    back = [(i, p) for i, p in enumerate(trial(BOTH, k_app_cancel, daily).points, 1)
            if (t := trial(BOTH, k_app_cancel, daily, i)).state["live"] and "멈췄습니다" in t.said]
    assert not back, f"되살아나는 지점: {back}"


def d22_fill_alert_lost_after_crash():
    """체결을 저널에 적은 뒤 알리기 전에 죽으면, 장부에는 반영되지만 '팔렸다'는 알림은 영영 오지 않는다."""
    base = trial(BOTH, k_fired("stop"), daily)
    mute = [(i, p) for i, p in enumerate(base.points, 1) if "체결" not in trial(BOTH, k_fired("stop"), daily, i).said]
    assert not mute, f"체결 알림이 사라지는 지점: {mute}"


def d23_target_quantity_blocks_switching_off():
    """익절 30주가 끝나 10주가 남으면(익절 수량 30 > 보유 10) 손절 끄기·켜기·저장이 모두 거부된다."""
    with desk({**BOTH, "tp_shares": 30}) as w:
        intraday(w, 49.0)
        w.broker.fire("F1", "tp", price=50.0)
        bar(w, D22, 45, 51, 45, 49)
        daily(w)
        r = S.disarm_rule("US:U", "stop")
        assert r["ok"], r["errors"]


def d24_guard_back_to_watching_is_frozen():
    """발동했다 감시로 돌아간 보호주문은 저널에 '발동'이 남아, 이후 트레일링으로 손절가를 올려도 서버 가격이 바뀌지 않는다."""
    with desk(STOP) as w:
        intraday(w, 45.0)
        w.broker.fire("F1", "stop", 0)
        daily(w)
        w.broker.orders["F1"]["leg"] = ""
        with w.store.edit_book() as b:
            b.find("US:U")["trail_atr_mult"] = 1.0
        w.set_bars(closes=[45.0] * 30)
        bar(w, D22, 48, 49, 47.5, 48)
        daily(w)
        assert [g[1] for g in guards(w)] == [w.book()["stop"]], f"장부 손절가 {w.book()['stop']}, 서버 {guards(w)}"


def d25a_null_in_state_file_dies_silently():
    """상태 파일의 값 하나가 null이면 점검이 통째로 죽고 텔레그램 알림도 없다."""
    for field in ("outbox", "alerts", "settled"):
        with desk(CLOSE) as w:
            bar(w, D22, 40, 40, 38, 39)
            st = json.loads(w.cfg.state_path.read_text(encoding="utf-8"))
            w.cfg.state_path.write_text(json.dumps({**st, field: None}), encoding="utf-8")
            r = daily(w)
            assert r["ok"] or w.msgs, f"{field}=null: {r['errors']}, 알림 0건"


def d25b_skipped_daily_is_silent():
    """다른 작업이 잠금을 쥐고 있어 21시 점검이 통째로 건너뛰어져도 알림이 없다."""
    import threading
    with desk(CLOSE, TRADING_LOCK_TIMEOUT_SEC="0") as w:
        held, go = threading.Event(), threading.Event()

        def holder():
            with ST.file_lock(w.cfg.engine_lock_path, 1):
                held.set()
                go.wait(10)
        t = threading.Thread(target=holder)
        t.start()
        held.wait(5)
        r = daily(w)
        go.set()
        t.join()
        assert not r.get("skipped") or w.msgs, "점검을 건너뛰었는데 알림 0건"


def d26_outbox_drops_the_oldest_alert():
    """텔레그램이 막힌 동안 알림이 60건을 넘으면 가장 오래된 것(손절 발동)부터 사라진다."""
    with desk(CLOSE) as w:
        bar(w, D22, 40, 40, 38, 39)
        S.run_daily(notifier=lambda t: False)
        for i in range(60):
            w.eng()._emit(f"다른 알림 {i}")
        assert "손절 발동" in "\n".join(w.store.read_state()["outbox"]), "대기열에서 손절 알림이 밀려났다"


def d27_second_mismatch_is_silent():
    """같은 숫자의 수량 불일치가 다시 생기면 120일 동안 알리지 않는다(그동안 자동 매도는 멈춰 있다)."""
    with desk(STOP) as w:
        for _ in range(2):
            w.msgs.clear()
            w.broker.positions["US:U"] = 25
            daily(w)
            heard = "수량 불일치" in said(w)
            w.broker.positions["US:U"] = 40
            daily(w)
        assert heard, "두 번째 불일치: 알림 0건"


def d28_unknown_fill_price_is_booked_as_zero():
    """증권사가 체결가를 아직 주지 않으면 원장에 매도가 0원으로 적히고 고쳐지지 않는다(손익 −100%)."""
    with desk(STOP) as w:
        intraday(w, 45.0)
        w.broker.fire("F1", "stop", price=39.4)
        real = w.broker.get_order
        w.broker.get_order = lambda oid: replace(real(oid), avg_fill_price=None)
        bar(w, D22, 44, 44, 38, 38.5)
        daily(w)
        w.broker.get_order = real
        daily(w)
        assert w.ledger() and w.ledger()[0]["sell"] > 0, w.ledger()


def d29_empty_balance_wipes_the_book():
    """증권사가 빈 잔고를 한 번 주었을 때 동기화하면 장부의 모든 종목과 규칙이 지워지고 보호주문도 취소된다."""
    with desk(BOTH) as w:
        w.broker.get_positions = lambda: []
        S.sync_apply()
        assert w.book() and guards(w), f"장부 {w.book()}, 보호 {guards(w)}"


def d30_oco_refused_leaves_the_rest_unprotected():
    """OCO(10주)가 거절되면 나머지 30주의 단일 손절은 시도하지도 않는다 → 40주 모두 무방비(알림은 온다)."""
    with desk() as w:
        w.broker.protect_next = [("reject", "", "이 종목은 OCO를 쓸 수 없습니다")]
        save(w, PART)
        assert [g for g in guards(w) if g[1]], f"보호주문 {guards(w)}"


def d31_unclear_order_state_is_ignored():
    """증권사가 살아 있는 보호주문을 '확인 불가'로 답하면(토스: 발동했는데 주문을 조회할 수 없음) 알리지 않고 계속 '서버 감시 중'이라고 한다."""
    with desk(STOP) as w:
        daily(w)
        w.msgs.clear()
        real = w.broker.get_order
        w.broker.get_order = lambda oid: replace(real(oid), status=B.ST_UNKNOWN, leg="stop", message="발동해 만든 주문을 조회할 수 없습니다")
        bar(w, D22, 45, 45, 44, 45)
        daily(w)
        assert "유니티" in said(w), f"알림 0건, 화면: {S.protection('US:U')['protection']['US:U']['detail']}"


def d32_cancelling_one_guard_removes_the_other_quietly():
    """앱에서 OCO 10주만 취소하면 엔진이 남은 손절 30주도 취소한다. 알림은 '10주가 취소되어'라고만 한다."""
    with desk(PART) as w:
        daily(w)
        w.msgs.clear()
        w.broker.orders["F1"]["status"] = B.ST_CANCELLED
        bar(w, D22, 45, 45, 44, 45)
        daily(w)
        assert guards(w) or "30주" in said(w), said(w)


def d33_confirmed_immediate_target_is_not_sold():
    """익절가가 현재가 아래면 '켜면 바로 매도됩니다'에 확인을 받지만, 저장 뒤에는 팔지 않고 '직접 매도하세요'라고 한다."""
    with desk() as w:
        intraday(w, 45.0)
        strict(w)
        r = save(w, {**OFF, "take_profit": 44.0, "tp_mode": "auto"}, confirm_immediate=True)
        assert sells(w) or not any("바로 매도" in x for x in r["warnings"]), r["events"]


def d34_interrupted_booking_is_never_finished():
    """체결 두 건 중 하나를 장부에 적다 쓰기가 실패한 뒤 화면에서 저장하면, 나중 체결이 먼저 반영돼 앞의 것은 끝내 빠지지 않는다(알림은 온다)."""
    points = trial(PART, two_stops_filled, daily).points
    i = next(i for i, p in enumerate(points, 1) if p == "쓰기 전 holdings.json")
    with desk(PART) as w:
        two_stops_filled(w)
        with H.Hooks(w.broker, i, "disk"):
            daily(w)
        save(w, {**PART, "stop": 39.0}, confirm_immediate=True)
        daily(w)
        have = (w.book() or {}).get("shares", 0)
        assert have == w.broker.positions["US:U"], f"장부 {have}주, 증권사 {w.broker.positions['US:U']}주 · {said(w)[-120:]}"


def d35_failed_replacement_leaves_a_day_unprotected():
    """트레일링으로 바꿔 거는 중 새 등록이 한 번 거절되면, 옛 보호주문은 이미 취소됐고 같은 실행에서 다시 걸지도 되돌리지도 않는다(알림은 온다)."""
    with desk(STOP) as w:
        k_trail(w)
        w.broker.protect_next = [("reject", "", "일시 오류")]
        daily(w)
        assert guards(w), f"다음 21시 점검까지 보호 없음 · {said(w)[-60:]}"


def d36_leftover_shares_vanish_from_the_book():
    """앱에서 10주를 더 산 날 밤 서버 손절 40주가 체결되면, 장부에서 종목이 사라지고 증권사에 남은 10주는 아무도 말하지 않는다."""
    with desk(STOP) as w:
        w.broker.positions["US:U"] = 50
        intraday(w, 45.0)
        w.broker.fire("F1", "stop", price=39.4)
        bar(w, D22, 44, 44, 38, 38.5)
        daily(w)
        assert w.book() or "10주" in said(w) or "불일치" in said(w), f"증권사 {w.broker.positions['US:U']}주, 장부 없음, 알림: {said(w)[-60:]}"


def d37_manual_sell_keeps_a_guard_behind_a_pending_stop():
    """손절이 발동했지만 증권사가 받아 주지 않아 보류된 동안(되돌린 보호주문이 살아 있음) 전량을 수동으로 팔면, 보호주문이 줄지 않고 남는다."""
    for when, shares in (("busy", 40), ("busy", 12.5), ("kill", 12.5), ("fired", 12.5)):
        with desk(STOP, h={"shares": shares}) as w:
            if when == "busy":
                real = w.broker.place_order
                w.broker.place_order = lambda r: B.OrderAck(B.ST_REJECTED, message="접수 시간 아님", reason=B.REJ_SESSION)
                bar(w, D22, 45, 45, 39.0, 41)
                daily(w)
                assert w.rule()["status"] == "triggered" and guards(w)
                w.broker.place_order = real
            elif when == "fired":
                intraday(w, 38.0)
                w.broker.fire("F1", "stop", 0)
                daily(w)
            n = int(shares)
            if when == "kill":
                S.set_kill(True)
                assert not sell(n, order_type="limit", limit_price=46, when="next_open")["ok"] and guards(w)
                continue
            intraday(w, 41.0)
            for i, q in enumerate((n // 2, n - n // 2)):
                r = sell(q, client=f"m{i}", order_type="limit", limit_price=46)
                live = sum(o["qty"] - o["filled"] for o in working(w))
                assert live <= shares, f"{when} {shares}: 살아 있는 매도 {live}주 > 보유 {shares}주 · {r['errors']}"
                assert r["ok"], r["errors"]


def two_stops_filled(w):
    intraday(w, 45.0)
    w.broker.fire("F1", "stop", price=39.4)
    w.broker.fire("F2", "stop", price=39.4)
    bar(w, D22, 44, 44, 38, 38.5)


def _fixed(part):
    """고친 결함의 재현은 그대로 회귀 시험이 된다(실제 파일로 — 죽음·쓰기 실패가 섞여 있다)."""
    # 모든 지점에서 죽여 보는 네 건은 test_death_*·test_one_failed_write_*가 같은 것을 더 넓게 본다(--defects 로는 따로 돌릴 수 있다)
    for did, fn in [d for d in KNOWN_DEFECTS if d[0] not in ("D06A", "D06B", "D21", "D22")][part::3]:
        try:
            fn()
        except AssertionError as e:
            raise AssertionError(f"{did} 재발({fn.__name__}): {fn.__doc__.strip()} — {e}") from e


def test_fixed_defects_1(): _fixed(0)
def test_fixed_defects_2(): _fixed(1)
def test_fixed_defects_3(): _fixed(2)


KNOWN_DEFECTS = [(k[:4].rstrip("_").upper(), v) for k, v in list(globals().items()) if k[:1] == "d" and k[1:3].isdigit() and callable(v)]


# ================================================================ 실행
TESTS = {k: v for k, v in list(globals().items()) if k.startswith("test_") and callable(v)}


def run_one(name: str) -> int:
    t = time.time()
    try:
        TESTS[name]()
    except Exception:       # noqa: BLE001
        print(f"❌ {name} ({time.time() - t:.0f}초)")
        traceback.print_exc()
        return 1
    print(f"✅ {name} ({time.time() - t:.0f}초)")
    return 0


COST = {     # 대략의 초. 오래 걸리는 것부터 가장 한가한 프로세스에 나눠 준다(없으면 2초)
    **{f"test_connection_dies_midway_{i}": 6 for i in range(1, 9)}, "test_random_live": 14, "test_random_live_with_deaths": 12, "test_death_at_every_point_of_daily": 13, "test_power_cut_leaves_half_a_journal_line": 11, "test_random_paper": 10,
    "test_fixed_defects_1": 9, "test_fixed_defects_2": 9, "test_fixed_defects_3": 9, "test_one_failed_write_at_every_point": 7, "test_death_at_every_point_of_screen_actions": 7,
    "test_processes_keep_each_others_edits": 6, "test_three_processes_one_order": 6, "test_random_on_real_files": 5, "test_kill_switch_cuts_in": 4, "test_every_calendar_window": 4,
}


def run_all(jobs: int) -> int:
    """시험을 jobs개의 프로세스에 나눠 담아 한꺼번에 돌린다(시험마다 프로세스를 새로 띄우면 import에만 몇 초씩 든다)."""
    bins, t0 = [[0, []] for _ in range(max(1, min(jobs, len(TESTS))))], time.time()
    for name in sorted(TESTS, key=lambda n: -COST.get(n, 2)):
        least = min(bins, key=lambda x: x[0])
        least[0] += COST.get(name, 2)
        least[1].append(name)
    live = [subprocess.Popen([sys.executable, "-X", "utf8", __file__, "--only", *names], stdout=subprocess.PIPE, stderr=subprocess.STDOUT) for _, names in bins]
    bad = 0
    for p in live:
        print(p.communicate()[0].decode("utf-8", "replace").rstrip(), flush=True)
        bad += p.returncode != 0
    print(f"{'❌ 카오스 시험 실패(위의 ❌)' if bad else '✅ 카오스 시험 통과'} ({len(TESTS)}건, {time.time() - t0:.0f}초) · 고친 결함 {len(KNOWN_DEFECTS)}건의 재현 포함")
    return 1 if bad else 0


def reproduce(ids: list[str]) -> int:
    left = 0
    for did, fn in KNOWN_DEFECTS:
        if ids and not any(did.startswith(i.upper()) for i in ids):
            continue
        try:
            fn()
            print(f"🟢 {did} 고쳐짐 — {fn.__doc__.strip()}\n      ({fn.__name__}) KNOWN 표에서 지우세요")
        except AssertionError as e:
            left += 1
            print(f"🔴 {did} 재현됨 — {fn.__doc__.strip()}\n      ({fn.__name__}) {e}")
        except Exception as e:  # noqa: BLE001 — 인터페이스가 바뀌면 재현 시험도 고쳐야 한다
            left += 1
            print(f"⚠️ {did} 확인 불가 — {fn.__name__}: {e.__class__.__name__}: {e}")
    print(f"재현된 결함 {left}건")
    return 1 if left else 0


def explore(mode: str, start: int, n: int, die: float = 0.0) -> int:
    """새 위반을 찾으면 줄여서 단계별로 보여 준다."""
    with H.memory_files():
        for seed in range(start, start + n):
            sc = H.Scenario(seed, mode, die=die)
            bad, _, _ = H.play(sc, tolerate=KNOWN)
            if bad is None:
                continue
            steps = H.shrink(sc, bad[0], KNOWN)
            print(f"시드 {seed}: {bad}\n줄인 단계 {len(steps)}개:")
            for s in steps:
                print("  ", sc.when(s["at"]).isoformat(timespec="minutes"), {k: v for k, v in s.items() if k != "at"})
            print("  →", H.play(sc, steps, KNOWN)[0])
            return 1
    print(f"새 위반 없음(시드 {start}~{start + n - 1})")
    return 0


if __name__ == "__main__":
    a = sys.argv[1:]
    if a[:1] == ["--worker"]:
        _worker(json.loads(a[1]))
        sys.exit(0)
    H.fast_io()
    if a[:1] == ["--only"]:
        sys.exit(max([run_one(name) for name in a[1:]]))
    if a[:1] == ["--defects"]:
        sys.exit(reproduce(a[1:]))
    if a[:1] == ["--explore"]:
        sys.exit(explore(a[1], int(a[2]), int(a[3]), float(a[4]) if len(a) > 4 else 0.0))
    sys.exit(run_all(int(a[1]) if a[:1] == ["--jobs"] else max(2, min(12, (os.cpu_count() or 2) - 4))))
