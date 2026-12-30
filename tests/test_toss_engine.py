"""토스증권 연결을 실제 엔진째로 돌린다 — 네트워크 0, 실제 키 0.  python tests/test_toss_engine.py

``service.*`` → 엔진 → ``TossBroker`` → ``requests``까지 진짜 코드를 쓰고, 맨 끝의 전송 계층만 상태를 가진 가짜 토스 서버(``Toss``)로
바꾼다. 서버는 공식 명세(v1.2.32)대로 답하고, 시각이 흐르면 예정된 체결가와 장 시간에 따라 스스로 조건주문을 발동시키고 체결·만료시킨다.
문서에 없는 동작은 스위치(``QUIRKS``)로 두고 같은 시나리오를 양쪽으로 돌린다.

엔진이 적은 것은 믿지 않는다: 서버의 잔고·주문이 정답이고, 장부·원장·알림을 거기에 맞춰 본다(``Desk.check``, ``Desk.settled``).
계좌번호는 공식 예시 값이고 보유 수량·가격은 지어낸 값이다."""
import contextlib
import heapq
import io
import json
import math
import sys
from collections import Counter
from dataclasses import replace
from datetime import date, datetime, time, timedelta, timezone
from types import SimpleNamespace
from urllib.parse import unquote, urlsplit

from _chaos_helpers import Crash, Hooks, fast_io, memory_files
from _trading_helpers import ROOT, Clock, World, run, trading_days
from test_broker_toss import CLIENT, FX, KST, NO_ROUTE, RESET, SECRET, TIMEOUT, FakeToss, Rig, check_schema, err, iso, no_secret, official
from screener.broker import base as B
from screener.broker import toss as T
from screener.trading import market_hours as mh
from screener.trading import service as S
from screener.trading import ticks
from screener.trading.bars import BarSource, build_series
from screener.trading.store import read_json, shares_of

sys.path.insert(0, str(ROOT / "scripts"))
import trader  # noqa: E402

UTC, DAY = timezone.utc, timedelta(days=1)
QUIRKS = dict(
    reserve=False,          # 조건주문이 매도 가능 수량을 잠그는가
    release_lag=0,          # 잠근다면, 조건주문을 지운 뒤 풀리기까지(초)
    over=False,             # 보유보다 많은 조건주문을 받는가
    balance_lag=0,          # 체결이 잔고 조회에 보이기까지(초)
    fill_lag=0,             # 접수한 주문이 (팔릴 수 있는 가격이면) 체결되기까지(초)
    loc_early=True,         # 정규장 전에도 LOC를 받는가
    unfilled="completed",   # 발동한 주문이 다 체결되지 않고 끝난 조건주문: completed | watching | ordered | gone
    split="cancel",         # 주식 분할 때 조건주문: cancel | keep | adjust
    cancel_lag=0,           # 주문 취소의 접수에서 완료까지(초, 그동안 PENDING_CANCEL)
    order_lag=0,            # 감시가 도달에서 주문 접수까지(초, 그동안 ORDERING)
    keep_refusal=True,      # 같은 키로 다시 물으면 거절도 그대로 되돌려 주는가
)


def kst(day, hh=21, mm=0, ss=0):
    """2026년 12월 ``day``일 한국시간."""
    return datetime(2026, 12, 1, tzinfo=KST).astimezone(UTC) + timedelta(days=day - 1, hours=hh, minutes=mm, seconds=ss)


def mkt(sym):
    return "KR" if sym[0].isdigit() else "US"


def num(v):
    return f"{v:.6f}".rstrip("0").rstrip(".")


def costs(o, amount):
    """체결 기록의 수수료·세금(문자열). 요율은 지어낸 값이고 모양만 실계좌 응답을 따른다: 누적 금액 기준, 달러는 센트·원화는 원 단위."""
    usd, sell = o["currency"] == "USD", o["side"] == "SELL"
    if usd:
        return {"commission": num(math.floor(amount * 0.1 + 1e-9) / 100), "tax": num(math.ceil(amount * 0.00229 - 1e-9) / 100 if sell else 0)}
    return {"commission": "0", "tax": num(math.floor(amount * 0.002) if sell else 0)}


def trade_day(m, t):
    """미국 거래일은 뉴욕 시각 전일 20:00 ~ 당일 20:00(공식 FAQ)."""
    local = t.astimezone(mh.TZ[m])
    return (local + timedelta(hours=4)).date() if m == "US" else local.date()


def hours(m, d):
    """그 거래일의 세션 {이름: (시작, 끝)} — 장 운영 정보 공식 예시의 시간표. 휴장이면 빈 dict."""
    ses = mh.session_for(m, d)
    at = lambda day, hh, mm=0: datetime.combine(day, time(hh, mm), mh.TZ[m]).astimezone(UTC)        # noqa: E731
    if ses is None:
        return {}
    if m == "KR":
        return {"preMarket": (at(d, 8), ses.open), "regularMarket": (ses.open, ses.close), "afterMarket": (ses.close, at(d, 20))}
    return {"dayMarket": (at(d - DAY, 20), at(d, 3, 50)), "preMarket": (at(d, 4), ses.open), "regularMarket": (ses.open, ses.close),
            "afterMarket": (ses.close, at(d, 18))}


def group_of(method, path):
    """호출 한도 그룹과 초당 한도(overview.md 'Rate Limits')."""
    p, get = path.removeprefix("/api/v1/").split("/")[0], method == "GET"
    return {"accounts": ("ACCOUNT", 1), "holdings": ("ASSET", 5), "prices": ("MARKET_DATA", 15), "market-calendar": ("MARKET_INFO", 3),
            "buying-power": ("ORDER_INFO", 6), "sellable-quantity": ("ORDER_INFO", 6), "orders": ("ORDER_HISTORY", 5) if get else ("ORDER", 10),
            "conditional-orders": ("CONDITIONAL_ORDER_HISTORY", 10) if get else ("CONDITIONAL_ORDER", 5)}.get(p, ("AUTH", 5))


class Toss(FakeToss):
    """살아 있는 가짜 토스 서버. ``tick``으로 예정한 체결가가 시각 순서대로 흘러가며 주문을 체결시키고 조건주문을 발동시킨다."""
    LIVE = ("PENDING", "PARTIAL_FILLED", "PENDING_CANCEL", "PENDING_REPLACE")

    def __init__(self, clock, **quirks):
        super().__init__(clock)
        self.q = {**QUIRKS, **quirks}
        assert set(self.q) == set(QUIRKS), quirks
        self.pos, self.avg, self.px, self.px_at, self.names, self.reg, self.base = {}, {}, {}, {}, {}, {}, {}
        self.cash, self.t, self.heap, self.n = {"KRW": 5_000_000.0, "USD": 3500.5}, clock(), [], 0
        self.up, self.parent, self.mine, self.gone, self.lagged, self.depth, self.unit = {}, {}, set(), {}, [], {}, {}
        self.releasing: list = []
        self.trades, self.log, self.bad, self.over, self.made, self.throttled, self.buckets = [], [], [], [], Counter(), 0, {}
        self.calls, self.faults, self.valid_until, self.latency = 0, {}, None, 0.0
        d0 = clock().date()
        for m in ("KR", "US"):
            for d in (d0 + DAY * i for i in range(-2, 40)):
                h = hours(m, d)
                if h:
                    self.at(h["regularMarket"][1], lambda m=m, d=d: self._auction(m, d))
                    self.at(h["afterMarket"][1], lambda m=m, d=d: self._day_over(m, d))
        for d in (d0 + DAY * i for i in range(-1, 400)):
            self.at(datetime.combine(d + DAY, time(0), KST), lambda d=d: self._expire(d))

    # ---- 시간 ----
    def at(self, when, fn):
        """그 시각에 할 일을 예약한다(이미 지난 시각이면 다음 진행 때 바로)."""
        self.n += 1
        heapq.heappush(self.heap, (when.astimezone(UTC), self.n, fn))

    def later(self, sec, fn):
        self.at(self.t + timedelta(seconds=sec), fn) if sec else fn()

    def advance(self):
        now = self.clock()
        while self.heap and self.heap[0][0] <= now:
            when, _, fn = heapq.heappop(self.heap)
            self.t = max(self.t, when)
            fn()
        self.t = max(self.t, now)

    def note(self, text):
        self.log.append(f"{self.t.astimezone(KST):%m/%d %H:%M:%S} {text}")

    def session(self, m):
        return next((n for n, (a, b) in hours(m, trade_day(m, self.t)).items() if a <= self.t < b), None)

    # ---- 시장 ----
    def hold(self, sym, qty, avg, px, name=""):
        self.pos[sym], self.avg[sym], self.px[sym], self.names[sym], self.px_at[sym] = qty, float(avg), float(px), name or sym, self.t
        first = trade_day(mkt(sym), self.t)
        days = [d for d in trading_days(mkt(sym), first - DAY * 130, 100) if d < first][-80:]
        done = mh.session_for(mkt(sym), first)
        if done and done.close <= self.t:           # 오늘 정규장은 이미 끝났다
            days.append(first)
        self.base[sym] = [(d, px, px * 1.01, px * 0.99, px) for d in days]

    def tick(self, when, sym, *prices, every=60):
        """``when``부터 ``every``초 간격으로 그 가격에 체결된다."""
        for i, p in enumerate(prices):
            self.at(when + timedelta(seconds=every * i), lambda p=p: self._tick(sym, float(p)))

    def _tick(self, sym, px):
        m, ses = mkt(sym), self.session(mkt(sym))
        assert ses, f"거래 시간이 아닌 체결: {sym} {self.t}"
        self.px[sym], self.px_at[sym] = px, self.t
        if ses == "regularMarket":
            self.reg.setdefault((sym, trade_day(m, self.t)), []).append((self.t, px))
        for oid in [i for i, o in self.orders.items() if o["symbol"] == sym]:
            self.match(oid)
        for cid in [i for i, g in self.groups.items() if g["symbol"] == sym]:
            self._look(cid)

    def _auction(self, m, d):
        """정규장 종료: 조용했던 종목은 그날 봉을 만들고, LOC를 공식 종가로 체결하거나 취소한다."""
        ses = mh.session_for(m, d)
        for sym in [y for y in self.px if mkt(y) == m]:
            if (sym, d) not in self.reg and not any(r[0] == d for r in self.base[sym]):
                self.reg[(sym, d)] = [(ses.open, self.px[sym]), (ses.close - timedelta(seconds=1), self.px[sym])]
        for oid, o in list(self.orders.items()):
            if o["timeInForce"] == "CLS" and self.open_(o) and mkt(o["symbol"]) == m:
                if self.px[o["symbol"]] >= float(o["price"]):
                    self._exec(oid, self.rest(o), self.px[o["symbol"]])
                else:
                    self._end(oid)

    def _day_over(self, m, d):
        for oid, o in list(self.orders.items()):
            if self.open_(o) and mkt(o["symbol"]) == m:
                self._end(oid)

    def _expire(self, d):
        for cid, g in self.groups.items():
            if g["status"] in ("WATCHING", "PAUSED") and g["expireDate"] <= d.isoformat():
                g["status"] = g["first"]["status"] = "EXPIRED"
                self.note(f"조건주문 {cid} 만료")

    def split(self, when, sym, f):
        """1주 → f주(``when``은 새 단위로 거래되기 직전)."""
        def go():
            self.pos[sym], self.avg[sym], self.px[sym] = round(self.pos[sym] * f, 6), self.avg[sym] / f, self.px[sym] / f
            self.unit[sym] = (trade_day(mkt(sym), self.t + timedelta(hours=1)), f)
            self.note(f"{sym} {f}:1 분할")
            for oid, o in list(self.orders.items()):
                if o["symbol"] == sym and self.open_(o):
                    self._end(oid)
            for cid, g in list(self.groups.items()):
                if g["symbol"] != sym or g["status"] not in ("WATCHING", "PAUSED"):
                    continue
                if self.q["split"] == "cancel":
                    self.gone[cid] = self.groups.pop(cid)
                elif self.q["split"] == "adjust":
                    g["quantity"] = num(float(g["quantity"]) * f)
                    for leg in filter(None, (g["first"], g["second"])):
                        leg.update({k: num(round(float(leg[k]) / f, 2 if mkt(sym) == "US" else 0)) for k in ("triggerPrice", "orderPrice") if leg[k]})
        self.at(when, go)

    # ---- 주문 ----
    def open_(self, o):
        return o["status"] in self.LIVE and not o.get("closed")

    @staticmethod
    def rest(o):
        return round(float(o["quantity"]) - float(o["execution"]["filledQuantity"]), 6)

    def match(self, oid, fresh=False):
        """팔 수 있으면 체결한다. 막 접수된 주문은 현재가에, 호가창에 걸려 있던 주문은 자기 가격에."""
        o = self.orders[oid]
        sym, sell, lim = o["symbol"], o["side"] == "SELL", o["price"] and float(o["price"])
        ses = self.session(mkt(sym))
        if o["status"] not in ("PENDING", "PARTIAL_FILLED") or o.get("closed") or o["timeInForce"] == "CLS" or ses is None or \
                (ses != "regularMarket" and (lim is None or mkt(sym) == "KR")):
            return
        px = self.px[sym]
        if lim is None or (px >= lim if sell else px <= lim):
            q = min(self.rest(o), self.depth.get(sym, 1e9))
            if q > 0:
                self._exec(oid, q, px if fresh or lim is None else lim)

    def _exec(self, oid, q, px):
        o, ex = self.orders[oid], self.orders[oid]["execution"]
        sym, sign, done = o["symbol"], -1 if o["side"] == "SELL" else 1, float(ex["filledQuantity"])
        avg = (float(ex["averageFilledPrice"] or 0) * done + px * q) / (done + q)
        ex.update(filledQuantity=num(done + q), averageFilledPrice=num(avg), filledAmount=num(avg * (done + q)), filledAt=iso(self.t),
                  **costs(o, avg * (done + q)))
        o["status"] = "FILLED" if self.rest(o) <= 0 else "PARTIAL_FILLED"
        have = self.pos.get(sym, 0)
        if sign > 0:
            self.avg[sym] = (self.avg.get(sym, 0) * have + px * q) / (have + q)
            self.names.setdefault(sym, sym)
        self.pos[sym] = round(have + sign * q, 6)
        self.cash["KRW" if mkt(sym) == "KR" else "USD"] -= sign * px * q
        assert self.pos[sym] >= 0, f"가짜 서버 오류: 없는 주식이 팔렸다 {sym}"
        self.lagged.append((self.t + timedelta(seconds=self.q["balance_lag"]), sym, sign * q))
        self.trades.append({"id": oid, "sym": sym, "side": o["side"], "qty": q, "px": px, "day": trade_day(mkt(sym), self.t), "mine": oid in self.mine})
        self.note(f"{o['side']} {sym} {num(q)}주 @ {num(px)} 체결 ({oid})")
        if o["status"] == "FILLED":
            self._child_over(oid, True)

    def _end(self, oid, status="CANCELED"):
        o = self.orders[oid]
        self.end(oid, status, self.t)
        self.note(f"주문 {oid} {status} (체결 {o['execution']['filledQuantity']}/{o['quantity']})")
        self._child_over(oid, False)

    def _child_over(self, oid, filled):
        """조건주문이 만든 주문이 끝났다 → 조건주문의 마지막 상태."""
        cid, name = self.parent.get(oid, (None, None))
        g = self.groups.get(cid)
        if g is None:
            return
        some = float(self.orders[oid]["execution"]["filledQuantity"]) > 0
        how = "completed" if filled or (some and self.q["unfilled"] == "watching") else self.q["unfilled"]
        if how == "completed":
            g["status"] = g[name]["status"] = "COMPLETED"
        elif how == "watching":                     # 주문 처리에 실패하면 감시로 돌아간다
            for leg in filter(None, (g["first"], g["second"])):
                leg.update(status="WATCHING", triggeredOrderId=None)
            g["status"] = "WATCHING"
        elif how == "gone":
            self.gone[cid] = self.groups.pop(cid)

    def sellable(self, sym, skip=None):
        """진짜 매도 가능 수량."""
        q = self.pos.get(sym, 0) - sum(self.rest(o) for o in self.orders.values() if o["symbol"] == sym and o["side"] == "SELL" and self.open_(o))
        if self.q["reserve"]:
            q -= sum(float(g["quantity"]) for c, g in self.groups.items()
                     if c != skip and g["symbol"] == sym and g["status"] in ("WATCHING", "PAUSED", "ORDERING"))
            q -= sum(n for until, y, n in self.releasing if y == sym and until > self.t)
        return round(q, 6)

    def exposure(self, sym):
        """우리가 낸 살아 있는 매도의 합(OCO는 한 건, 발동한 조건주문은 만들어진 주문으로 센다)."""
        return round(sum(self.rest(o) for i, o in self.orders.items() if i in self.mine and o["symbol"] == sym and o["side"] == "SELL" and self.open_(o))
                     + sum(float(g["quantity"]) for i, g in self.groups.items()
                           if i in self.mine and g["symbol"] == sym and g["status"] in ("WATCHING", "PAUSED", "ORDERING")), 6)

    def _audit(self, sym):
        if self.exposure(sym) > self.pos.get(sym, 0) + 1e-9:
            self.over.append(f"{self.t.astimezone(KST):%m/%d %H:%M} {sym} 보유 {self.pos.get(sym, 0)}주에 우리 매도 {self.exposure(sym)}주")

    def _invalid(self, why, **data):
        self.bad.append(why)
        return err(400, "invalid-request", why, **data)

    def _bad_price(self, m, *prices):
        return next((p for p in prices if p is not None and not ticks.is_valid(m, float(p))), None)

    def accept(self, b):
        """POST /orders — 세션·호가·수량·현금을 명세대로 따진다."""
        sym, m, sell = b["symbol"], mkt(b["symbol"]), b["side"] == "SELL"
        ses, qty, market = self.session(m), float(b["quantity"]), b["orderType"] == "MARKET"
        if sym not in self.px:
            return official("prices", "404 stock-not-found")
        if qty != int(qty) and not (m == "US" and market and sell):
            return self._invalid("소수점 수량")
        if self._bad_price(m, b.get("price")):
            return self._invalid(f"호가 단위 {b['price']}", field="price")
        if ses is None or (m == "KR" and ses != "regularMarket"):
            return official("order_create", "422 order-hours-closed")
        if ses != "regularMarket" and (market or (b["timeInForce"] == "CLS" and not self.q["loc_early"])):
            return official("order_create", "422 order-type-not-allowed")
        if any(self.open_(o) and o["symbol"] == sym and (o["side"] == "SELL") != sell for o in self.orders.values()):
            return official("order_create", "409 opposite-pending-order-exists")
        if sell and qty > self.sellable(sym):
            return err(422, "insufficient-sellable-quantity", "매도 가능 수량이 부족합니다.")
        if not sell and qty * float(b.get("price") or self.px[sym]) > self.cash["KRW" if m == "KR" else "USD"]:
            return official("order_create", "422 insufficient-buying-power")
        oid = self.new_order(sym, b["side"], b["quantity"], b.get("price"), b["timeInForce"], at=self.t)
        self.made[b["clientOrderId"]] += 1
        self.mine.add(oid)
        self.note(f"주문 접수 {oid}: {b['side']} {sym} {b['quantity']}주 {b.get('price') or '시장가'} {b['timeInForce']}")
        self._audit(sym)
        self.later(self.q["fill_lag"], lambda: self.match(oid, True))
        return 200, {"result": {"orderId": oid, "clientOrderId": b["clientOrderId"]}}

    def once(self, s, make):
        if self.q["keep_refusal"]:
            return super().once(s, make)
        key = s.body["clientOrderId"]
        out = super().once(s, make)
        if out[0] >= 400 and self.keys.get(key, (0, 0, 0))[2] is out:
            del self.keys[key]
        return out

    def order_api(self, s):
        if s.method == "GET":
            return super().order_api(s)
        if s.path == "/api/v1/orders":
            check_schema(s.body)
            assert ("price" in s.body) == (s.body["orderType"] == "LIMIT") and "clientOrderId" in s.body
            return self.once(s, lambda: self.accept(s.body))
        oid = s.path.split("/")[4]
        o = self.orders.get(oid)
        ended = {"FILLED": "already-filled", "CANCELED": "already-canceled", "REPLACED": "already-modified", "REJECTED": "already-rejected",
                 "PENDING_CANCEL": "already-processing"}
        if o is None:
            return official("order_cancel", "404 order-not-found")
        if o["status"] in ended:
            return official("order_cancel", f"409 {ended[o['status']]}")
        self.note(f"주문 취소 요청 {oid}")
        if self.q["cancel_lag"]:
            o["status"] = "PENDING_CANCEL"
        self.later(self.q["cancel_lag"], lambda: self._end(oid))
        self.n += 1
        return 200, {"result": {"orderId": f"cancel-request-{self.n}"}}      # 원주문과 다른 새 번호(명세)

    # ---- 조건주문 ----
    def met(self, cid, name, px):
        g = self.groups[cid]
        up = name == "first" if g["type"] == "OCO" else self.up[cid]
        return px >= float(g[name]["triggerPrice"]) if up else px <= float(g[name]["triggerPrice"])

    def _look(self, cid):
        g = self.groups[cid]
        ses = self.session(g["market"])
        if g["status"] != "WATCHING" or ses is None or (g["market"] == "KR" and ses != "regularMarket"):
            return
        for name in ("first", "second"):
            if g[name] and g[name]["status"] == "WATCHING" and self.met(cid, name, self.px[g["symbol"]]):
                other = "second" if name == "first" else "first"
                g["status"] = g[name]["status"] = "ORDERING"
                if g[other]:
                    g[other]["status"] = "CANCELED"
                self.note(f"조건주문 {cid} {name} 발동 @ {num(self.px[g['symbol']])}")
                return self.later(self.q["order_lag"], lambda: self._ordered(cid, name))

    def _ordered(self, cid, name):
        g = self.groups[cid]
        sym = g["symbol"]
        if float(g["quantity"]) > self.sellable(sym, skip=cid):
            for leg in filter(None, (g["first"], g["second"])):
                leg["status"] = "WATCHING"
            g["status"] = "WATCHING"
            return self.note(f"조건주문 {cid} 수량 부족 → 다시 감시")
        oid = self.new_order(sym, "SELL", g["quantity"], g[name]["orderPrice"], at=self.t)
        if cid in self.mine:
            self.mine.add(oid)
        self.parent[oid] = (cid, name)
        g["status"], g[name]["status"], g[name]["triggeredOrderId"] = "ORDERED", "ORDERED", oid
        self.note(f"조건주문 {cid} → 주문 {oid} {g['quantity']}주 {g[name]['orderPrice'] or '시장가'}")
        self.match(oid, True)

    def register(self, b, foreign=False):
        """POST /conditional-orders. SINGLE에는 방향 항목이 없어 등록 순간의 현재가로 '내려오면'인지 '올라가면'인지가 정해진다."""
        sym, m, oco = b["symbol"], mkt(b["symbol"]), b["type"] == "OCO"
        legs = [b["first"]] + ([b["second"]] if oco else [])
        px, today = self.px.get(sym), self.t.astimezone(KST).date()
        if px is None:
            return official("conditional_create", "404 stock-not-found")
        bad = self._bad_price(m, *[x.get("orderPrice") for x in legs], *[x["triggerPrice"] for x in legs])
        if bad:
            return self._invalid(f"호가 단위 {bad}", field="orderPrice")
        if not today.isoformat() <= b["expireDate"] <= today.replace(year=today.year + 1).isoformat():
            return self._invalid(f"만료일 {b['expireDate']}")
        trig = [float(x["triggerPrice"]) for x in legs]
        if (oco and not trig[0] > px > trig[1]) or (not oco and trig[0] == px):
            return err(422, "condition-already-met", "설정한 가격이 이미 조건을 충족했습니다.")
        if oco and any(g["symbol"] == sym and g["type"] != "SINGLE" and g["status"] not in ("COMPLETED", "EXPIRED") for g in self.groups.values()):
            return err(422, "duplicate-conditional-order", "이미 그룹 조건주문이 있습니다.")
        if float(b["quantity"]) > (self.sellable(sym) if self.q["reserve"] else 1e9 if self.q["over"] else self.pos.get(sym, 0)):
            return err(422, "insufficient-sellable-quantity", "매도 가능 수량이 부족합니다.")
        cid = self.new_group(b, self.t)
        self.up[cid] = trig[0] > px
        self.note(f"조건주문 등록 {cid}: {b['type']} {sym} {b['quantity']}주 {[(x['triggerPrice'], x.get('orderPrice')) for x in legs]}")
        if not foreign:
            self.mine.add(cid)
            self.made[b["clientOrderId"]] += 1
            self._audit(sym)
        return 200, {"result": {"conditionalOrderId": cid, "clientOrderId": b.get("clientOrderId")}}

    def group_api(self, s):
        if s.method == "POST":
            check_schema(s.body, "conditional")
            legs = [s.body["first"]] + ([s.body["second"]] if "second" in s.body else [])
            assert (len(legs) == 2) == (s.body["type"] == "OCO") and all(("orderPrice" in g) == (s.body["orderType"] == "LIMIT") for g in legs)
            return self.once(s, lambda: self.register(s.body))
        if s.method == "GET":
            return super().group_api(s)
        cid = s.path.split("/")[4]
        g = self.groups.get(cid)
        if g is None:
            return official("conditional_modify", "404 conditional-order-not-found")
        if g["status"] in ("ORDERING", "COMPLETED", "EXPIRED"):
            return official("conditional_delete", "409 already-processing")
        self.gone[cid] = self.groups.pop(cid)       # 이미 만들어진 주문은 그대로 남는다(명세)
        if g["status"] != "ORDERED":
            self.releasing.append((self.t + timedelta(seconds=self.q["release_lag"]), g["symbol"], float(g["quantity"])))
        self.note(f"조건주문 삭제 {cid} ({g['status']})")
        return 204, None

    # ---- 창구 ----
    def send(self, request, **k):
        """``faults[몇 번째 호출]``에 적어 둔 장애를 그 호출에 한 번 낸다. ``latency``초는 요청이 오가는 시간이다."""
        self.calls += 1
        self.clock.sleep(self.latency)
        fault = self.faults.pop(self.calls, None)
        if fault:
            self.script(request.method, unquote(urlsplit(request.url).path), FAULTS[fault](self))
            self.note(f"장애 {fault}: {request.method} {urlsplit(request.url).path}")
        return super().send(request, **k)

    def issue(self):
        """새 토큰 — 이전 것은 즉시 무효(클라이언트당 1개)."""
        self.valid = f"fake-access-token-{len(self.issued) + 1}"
        self.issued.append(self.valid)
        self.valid_until = self.t + timedelta(seconds=self.expires_in)
        return self.valid

    def visible(self):
        """잔고 조회에 보이는 수량(반영이 늦은 체결은 아직 빠져 있다)."""
        late = [(y, d) for at, y, d in self.lagged if at > self.t]
        return {y: round(q - sum(d for s, d in late if s == y), 6) for y, q in self.pos.items()}

    def handle(self, s):
        self.advance()
        group, limit = group_of(s.method, s.path)
        if group == "ORDER_INFO" and "09:00" <= f"{self.t.astimezone(KST):%H:%M}" < "09:10":
            limit = 3
        left, at = self.buckets.get(group, (limit, self.t))
        left = min(limit, left + (self.t - at).total_seconds() * limit)
        head = {"X-Request-Id": "01HXYZABCDEFG123456789", "X-RateLimit-Limit": str(limit), "X-RateLimit-Remaining": str(int(left))}
        if left < 1:
            self.throttled += 1
            return *official("prices", "429 rate-limit-exceeded"), {**head, "Retry-After": "1"}
        self.buckets[group] = (left - 1, self.t)
        out = self.answer(s)
        return out[0], out[1], head

    def answer(self, s):
        if s.path == "/oauth2/token":
            if s.body != {"grant_type": "client_credentials", "client_id": CLIENT, "client_secret": SECRET}:
                return official("token", "401 invalid_client")
            return 200, {"access_token": self.issue(), "token_type": "Bearer", "expires_in": self.expires_in}
        tok = s.headers.get("Authorization", "").removeprefix("Bearer ")
        if tok != self.valid:
            return official("order_get", "401 token-revoked" if tok in self.issued else "401 invalid-token")
        if self.t >= self.valid_until:
            return official("order_get", "401 expired-token")
        if s.path == "/api/v1/accounts":
            return 200, {"result": self.accounts}
        if s.path == "/api/v1/prices":
            y = s.query["symbols"]
            return (200, {"result": [{"symbol": y, "timestamp": iso(self.px_at[y]), "lastPrice": num(self.px[y]), "currency": "KRW" if mkt(y) == "KR" else "USD"}]}) \
                if y in self.px else official("prices", "404 stock-not-found")
        if s.path.startswith("/api/v1/market-calendar/"):
            return 200, {"result": self.calendar(s.path[-2:], date.fromisoformat(s.query["date"]) if "date" in s.query else None)}
        if s.headers.get("X-Tossinvest-Account") != "1":
            return official("order_create", "400 account-header-required")
        if s.path == "/api/v1/holdings":
            item = FX["holdings"]["ok"]["withHoldings"]["result"]["items"][0]
            return 200, {"result": {**FX["holdings"]["ok"]["emptyHoldings"]["result"], "items": [
                {**item, "symbol": y, "name": self.names[y], "marketCountry": mkt(y), "currency": "KRW" if mkt(y) == "KR" else "USD", "quantity": num(q),
                 "lastPrice": num(self.px[y]), "averagePurchasePrice": num(self.avg[y])} for y, q in self.visible().items() if q > 0]}}
        if s.path == "/api/v1/buying-power":
            return 200, {"result": {"currency": s.query["currency"], "cashBuyingPower": num(self.cash[s.query["currency"]])}}
        if s.path == "/api/v1/sellable-quantity":
            return 200, {"result": {"sellableQuantity": num(max(0, self.sellable(s.query["symbol"])))}}
        return self.order_api(s) if s.path.startswith("/api/v1/orders") else self.group_api(s)

    def calendar(self, m, day):
        day = day or mh.local_date(m, self.t)

        def one(d):
            h = {k: {"startTime": iso(a), "endTime": iso(b)} for k, (a, b) in hours(m, d).items()}
            return {"date": d.isoformat(), "integrated": h or None} if m == "KR" else \
                {"date": d.isoformat(), **{k: h.get(k) for k in ("dayMarket", "preMarket", "regularMarket", "afterMarket")}}
        step = lambda d, k: next(e for i in range(1, 15) if mh.is_trading_day(m, e := d + DAY * k * i))      # noqa: E731
        return {"today": one(day), "previousBusinessDay": one(step(day, -1)), "nextBusinessDay": one(step(day, 1))}

    # ---- 사용자가 토스 앱에서 하는 일 ----
    def app_guard(self, sym, qty, trigger, price=None, second=None):
        leg = lambda t, p: {"orderSide": "SELL", "triggerPrice": str(t), **({"orderPrice": str(p)} if p else {})}     # noqa: E731
        body = {"symbol": sym, "type": "OCO" if second else "SINGLE", "quantity": str(qty), "orderType": "LIMIT" if price else "MARKET",
                "expireDate": (self.t.astimezone(KST).date() + DAY * 60).isoformat(), "first": leg(trigger, price), **({"second": leg(*second)} if second else {})}
        out = self.register(body, foreign=True)
        assert out[0] == 200, out
        return out[1]["result"]["conditionalOrderId"]

    def app_edit(self, cid, leg="first", **new):
        """감시가·주문가만 바꾸는 간단 수정: 번호가 그대로다(명세). 방향은 지금 가격으로 다시 정해진다."""
        g = self.groups[cid]
        g[leg].update({k: str(v) for k, v in new.items()})
        self.up[cid] = float(g["first"]["triggerPrice"]) > self.px[g["symbol"]]
        self.note(f"앱에서 {cid} 간단 수정 {new}")

    def app_rewrite(self, cid, qty=None, **new):
        """그 밖의 수정: 옛 조건주문이 사라지고 새 번호가 생긴다(명세)."""
        g = self.gone[cid] = self.groups.pop(cid)
        self.seq += 1
        new_id = f"conditional-id-{self.seq}"
        self.groups[new_id] = json.loads(json.dumps({**g, "conditionalOrderId": new_id, "quantity": str(qty or g["quantity"]), "createdAt": iso(self.t)}))
        self.up[new_id] = self.up[cid]
        self.app_edit(new_id, **new)
        return new_id

    def app_pause(self, cid, on=True):
        g = self.groups[cid]
        for x in (g, g["first"], g["second"]):
            if x:
                x["status"] = "PAUSED" if on else "WATCHING"

    def app_delete(self, cid):
        self.gone[cid] = self.groups.pop(cid)

    def app_trade(self, sym, side, qty, px=None):
        """앱에서 시장가로 바로 사거나 판다."""
        self.px.setdefault(sym, px)
        oid = self.new_order(sym, side, qty, at=self.t)
        self._exec(oid, qty, self.px[sym])
        return oid


FAULTS = {
    "유실(접수됨)": lambda v: "lost",
    "유실(접수 안 됨)": lambda v: TIMEOUT,
    "끊김": lambda v: RESET,
    "연결 안 됨": lambda v: NO_ROUTE,
    "500(접수 안 됨)": lambda v: official("order_get", "500 internal-error"),
    "500(접수됨)": lambda v: lambda s: (v.handle(s), official("order_get", "500 internal-error"))[1],
    "점검": lambda v: err(500, "maintenance", retryAfterSeconds=2),
    "점검 안내 화면": lambda v: (503, "<html><body>서비스 점검 중</body></html>".encode()),
    "깨진 응답(접수됨)": lambda v: lambda s: (v.handle(s)[0], b'{"result": {"ord'),
    "429": lambda v: (*official("prices", "429 rate-limit-exceeded"), {"Retry-After": "2"}),
    "429(오래)": lambda v: (*official("prices", "429 rate-limit-exceeded"), {"Retry-After": "60"}),
    "토큰 빼앗김": lambda v: lambda s: (v.issue(), v.handle(s))[1],
    "토큰 만료": lambda v: lambda s: (setattr(v, "valid_until", v.t), v.handle(s))[1],
}


class MarketBars(BarSource):
    """일봉 = 서버가 본 정규장 체결. 분할 뒤에는 실제 소스처럼 과거 봉이 새 단위로 다시 쓰인다."""

    def __init__(self, srv):
        self.srv = srv

    def get(self, market, ticker, now):
        v = self.srv
        sym = next((y for y in v.px if y.replace(".", "-") == ticker.replace(".", "-")), None)
        if sym is None:
            return build_series(market, ticker, [], now)
        rows = list(v.base[sym]) if sym in v.base else []
        for (y, d), seen in sorted(v.reg.items(), key=lambda x: x[0][1]):
            ps = [p for t, p in seen if t <= now]
            if y == sym and ps:
                rows.append((d, ps[0], max(ps), min(ps), ps[-1]))
        day, f = v.unit.get(sym, (None, 1))
        rows = [(d, *(x / f for x in r)) if day and d < day else (d, *r) for d, *r in rows]
        return build_series(market, ticker, [(*r, r[4]) for r in rows], now)


class Desk(Rig):
    """사용자의 PC 한 대와 토스 계좌 하나. 화면·점검·감시는 서로 다른 프로세스처럼 연결을 따로 쓰고, 장부와 토큰 파일만 같이 쓴다."""

    def __init__(self, now=kst(22), held=(("AAPL", 10, 155.3, 185.0),), book=None, disk=False, **quirks):
        self.files = contextlib.nullcontext({}) if disk else memory_files()
        self.fs = self.files.__enter__()
        self.clock, self.sleeps = Clock(now), []
        self.srv = Toss(self.clock, **quirks)
        for h in held:
            self.srv.hold(*h)
        self.srv.advance()                          # 지난 장의 마감 처리는 끝난 상태에서 시작한다
        rows = [{"ticker": h[0], "market": mkt(h[0]), "name": h[4] if len(h) > 4 else h[0], "shares": h[1], "cost": h[2], "stop": None,
                 "stop_basis": "close"} for h in held]
        self.w = World(now=now, holdings=rows if book is None else book)
        self.w.clock, self.tmp, self.msgs = self.clock, self.w.tmp, self.w.msgs
        self.path, self.http = self.w.cfg.token_path, None
        self.http = self.connect()
        self.conn, self.bars = self.http, MarketBars(self.srv)

    def __enter__(self):
        S.deps.reset()
        S.deps.config, S.deps.bars, S.deps.clock, S.deps.sleep = (lambda: self.w.cfg), self.bars, self.clock, self.sleep
        S.deps.broker = lambda cfg: T.TossBroker(cfg, clock=self.clock, http=self.conn, account_seq="")
        return super().__enter__()

    def __exit__(self, et, *a):
        S.deps.reset()
        if et is not None:
            print("\n".join(["---- 서버 기록", *self.srv.log[-60:], "---- 알림", *self.msgs[-8:]]))
        else:
            kept = [p.read_text(encoding="utf-8", errors="ignore") for p in self.w.dir.glob("*") if p.is_file()]
            no_secret("".join(kept + self.msgs) + str({k: v for k, v in self.fs.items() if "token" not in k}), self.srv)
        self.files.__exit__(None, None, None)
        super().__exit__(et, *a)

    # ---- 동작 ----
    def _as(self, conn, fn, *a, **k):
        self.conn = conn
        r = fn(*a, **k)
        self.conn = self.http
        self.check()
        return r

    def app(self, fn, *a, **k):
        """화면(오래 떠 있는 프로세스)에서 누른 것."""
        return self._as(self.http, fn, *a, **k)

    def daily(self, **k):
        """예약 작업이 새 프로세스로 돌리는 점검."""
        r = self._as(self.connect(), S.run_daily, notifier=lambda t: self.msgs.append(t) or True, **k)
        return r

    def watch(self, n, every=600.0):
        return self._as(self.connect(), S.run_watch, every, lambda t: self.msgs.append(t) or True, n)

    def go(self, when):
        """그 시각까지 시간이 흐른다."""
        assert when >= self.clock.now, when
        self.clock.now = when
        self.srv.advance()
        return self

    def save(self, key="US:AAPL", stop=None, tp=None, *, qty=None, basis="touch", now=False, ok=True, **k):
        r = self.app(S.save_bracket, key, **{**dict(stop=stop, stop_basis=basis, stop_mode="auto" if stop else "alert", take_profit=tp, tp_basis="touch",
                                                    tp_mode="auto" if tp else "alert", tp_shares=qty, trail_atr_mult=None, confirm_immediate=now, confirm_live=True), **k})
        assert not ok or r["ok"], r
        return r

    def sell(self, key="US:AAPL", qty=10, cid="c1", **k):
        p = {"market": key[:2], "ticker": key[3:], "side": "sell", "qty": qty, "order_type": "market", "when": "now", **k}
        return self.app(S.submit_order, p, confirm=True, client_id=cid)

    # ---- 보기 ----
    def rule(self, kind="stop", key="US:AAPL"):
        return self.w.store.rule(key, kind)

    def book(self, key="US:AAPL"):
        return self.w.store.read_book().find(key)

    def guard(self, key="US:AAPL"):
        return S.protection(key)["protection"][key]

    def ledger(self):
        return read_json(self.w.cfg.ledger_path, {"trades": []})["trades"]

    def said(self):
        return "\n".join(self.msgs + self.w.store.read_state()["outbox"])

    def groups(self, sym="AAPL", *status):
        return [g for g in self.srv.groups.values() if g["symbol"] == sym and g["status"] in (status or ("WATCHING", "PAUSED", "ORDERING", "ORDERED"))]

    def exposed(self, sym="AAPL"):
        return self.srv.exposure(sym)

    def live(self, sym="AAPL"):
        """우리가 건, 아직 발동하지 않은 조건주문의 [(감시가[, OCO의 손절 감시가], 수량)]."""
        return sorted((g["first"]["triggerPrice"], *(() if not g["second"] else (g["second"]["triggerPrice"],)), g["quantity"])
                      for g in self.groups(sym, "WATCHING", "PAUSED", "ORDERING") if g["conditionalOrderId"] in self.srv.mine)

    # ---- 언제나 참이어야 하는 것 ----
    def check(self):
        v = self.srv
        assert not v.broken, v.broken
        assert not v.bad, f"명세에 어긋난 요청: {v.bad}"
        assert not v.over, v.over
        twice = [k for k, n in v.made.items() if n > 1]
        assert not twice, f"같은 키로 두 건이 만들어졌다: {twice}"

    def settled(self):
        """장부 = 증권사 잔고, 실현손익 원장 = 우리 주문의 체결."""
        for sym, q in self.srv.pos.items():
            key = next((k for k in (f"{mkt(sym)}:{sym}", f"{mkt(sym)}:{sym.replace('.', '-')}") if self.book(k)), f"{mkt(sym)}:{sym}")
            assert shares_of(self.book(key)) == q, f"{sym} 장부 {shares_of(self.book(key))}주 ≠ 증권사 {q}주"
        want, got = Counter(), Counter()
        for t in self.srv.trades:
            if t["mine"] and t["side"] == "SELL":
                want[t["sym"].replace(".", "-")] += t["qty"]
                want[t["sym"].replace(".", "-") + " 금액"] += round(t["qty"] * t["px"], 4)
        for t in self.ledger():
            got[t["ticker"].replace(".", "-")] += t["qty"]
            got[t["ticker"].replace(".", "-") + " 금액"] += round(t["qty"] * t["sell"], 4)
        assert set(want) == set(got) and all(abs(want[k] - got[k]) < 0.02 for k in want), f"원장 {dict(got)} ≠ 우리 체결 {dict(want)}"


def acts(d, n=0):
    """서버가 본 (조건)주문 동작의 순서. 예: ["조건주문 등록", "조건주문 삭제"]."""
    out = [" ".join(x.split()[2:4]) for x in d.srv.log[n:] if x.split()[2] in ("조건주문", "주문")]
    return [x for x in out if x in ("조건주문 등록", "조건주문 삭제", "주문 접수", "주문 취소")]


def rows(d):
    return [(t["date"], t["ticker"], t["qty"], t["sell"], t["note"].split()[0]) for t in d.ledger()]


def last_order(d):
    """우리가 마지막으로 낸 일반 주문의 (유효 조건, 유형, 수량)."""
    o = [o for i, o in d.srv.orders.items() if i in d.srv.mine and i not in d.srv.parent][-1]
    return o["timeInForce"], o["orderType"], o["quantity"]


def spec(g):
    return g["type"], g["orderType"], g["quantity"], g["expireDate"], g["first"]["triggerPrice"], g["first"]["orderPrice"]


# ================================================================ 1. 승인·변경·해제·정지
def test_rules_reach_toss_with_documented_fields():
    for reserve in (False, True):
        with Desk(reserve=reserve, held=(("AAPL", 10, 155.3, 185.0), ("005930", 30, 65000, 72000))) as d:
            r = d.save(stop=170.0)
            assert r["armed"] == ["stop"] and r["protection"]["status"] == "watching"
            assert spec(d.groups()[0]) == ("SINGLE", "LIMIT", "10", "2027-06-20", "170.00", "161.50")
            d.save("KR:005930", stop=68_040)                            # 호가(100원)에 맞춰 등록된다. 국내 단일 손절은 시장가
            assert spec(d.groups("005930")[0]) == ("SINGLE", "MARKET", "30", "2027-06-20", "68000", None)
            d.save("KR:005930", stop=68_000, tp=80_000)                 # OCO는 지정가만 된다
            assert d.groups("005930")[0]["second"]["orderPrice"] == "64600" and d.live("005930") == [("80000", "68000", "30")]
            d.save(stop=170.0, tp=200.0)
            assert d.live() == [("200.00", "170.00", "10")]
            d.save(stop=170.0, tp=200.0, qty=4)                         # 일부 익절: OCO 4주 + 나머지 6주의 손절
            assert d.live() == [("170.00", "6"), ("200.00", "170.00", "4")]
            d.save(tp=200.0)
            assert d.live() == [("200.00", "10")] and d.rule("tp")["status"] == "resting"
            assert not d.srv.throttled                                  # 호출 한도는 스스로 지킨다


def test_price_change_never_leaves_two_orders():
    for q in ({}, dict(reserve=True), dict(reserve=True, release_lag=3), dict(cancel_lag=2, order_lag=2)):
        with Desk(**q) as d:
            d.save(stop=170.0, tp=200.0)
            r = d.save(stop=172.0, tp=200.0)
            assert acts(d) == ["조건주문 등록", "조건주문 삭제", "조건주문 등록"], d.srv.log      # 옛것이 없어진 뒤에 새것
            assert r["protection"]["status"] == "watching" and d.live() == [("200.00", "172.00", "10")], q
            n = len(d.srv.log)
            d.save(stop=172.0, tp=200.0), d.daily()
            assert not acts(d, n)                                       # 바뀐 것이 없으면 건드리지 않는다


def test_ticks_in_every_price_band():
    """감시가·주문가가 가격대마다 다른 호가에 맞는다(어긋나면 가짜 서버가 400을 주고 ``check``가 잡는다)."""
    for px, stop, tp, want in ((1_990, 1_903, 2_093, ("2095", "1903", "1807")), (4_990, 4_763, 5_243, ("5240", "4765", "4525")), (19_990, 19_003, 21_053, ("21050", "19000", "18050")),
                               (49_950, 47_553, 52_403, ("52400", "47550", "45150")), (199_800, 190_103, 209_503, ("209500", "190100", "180500")),
                               (499_500, 475_503, 524_003, ("524000", "475500", "451500")), (612_000, 580_003, 645_003, ("645000", "580000", "551000"))):
        with Desk(held=(("005930", 30, px, px),)) as d:
            d.save("KR:005930", stop=stop, tp=tp)
            g = d.groups("005930")[0]
            assert (g["first"]["orderPrice"], g["second"]["triggerPrice"], g["second"]["orderPrice"]) == want
    for px, stop, tp, want in ((0.95, 0.90341, 1.0249, ("1.02", "0.9034", "0.8582")), (1.04, 1.0149, 1.1, ("1.10", "1.01", "0.9595"))):
        with Desk(held=(("AAPL", 100, 0.9, px),)) as d:
            d.save(stop=stop, tp=tp)
            g = d.groups()[0]
            assert (g["first"]["orderPrice"], g["second"]["triggerPrice"], g["second"]["orderPrice"]) == want


def test_guard_is_renewed_before_and_after_it_expires():
    with Desk() as d:
        d.w.cfg = replace(d.w.cfg, protect_days=10)
        d.save(stop=170.0)
        for day, expires in ((26, "2027-01-01"), (28, "2027-01-07")):   # 남은 기간이 절반 아래로 내려가면 바꿔 건다
            d.go(kst(day)).daily()
            assert [g["expireDate"] for g in d.groups()] == [expires]
        d.go(kst(45)).daily()                                           # PC가 오래 꺼져 있어 만료됐다 → 다시 건다
        assert [g["expireDate"] for g in d.groups()] == ["2027-01-24"] and d.rule()["status"] == "resting"


def test_disarm_kill_and_release():
    with Desk() as d:
        d.save(stop=170.0, tp=200.0)
        assert d.app(S.disarm_rule, "US:AAPL", "stop")["ok"] and d.live() == [("200.00", "10")]
        assert d.app(S.disarm_rule, "US:AAPL")["ok"] and not d.groups()
        d.save(stop=170.0)
        r = d.app(S.set_kill, True, "시험")
        assert "계속 발동할 수 있습니다" in " ".join(r["warnings"]) and d.live() == [("170.00", "10")]
        n = len(d.srv.log)
        r = d.save(stop=173.0)                                          # 정지 중: 새로 걸 수 없으니 옛 보호를 남겨 둔다
        assert r["protection"]["status"] == "error" and d.live() == [("170.00", "10")] and not d.sell(qty=1)["ok"] and not acts(d, n)
        r = d.app(S.set_kill, False, register=True)
        assert r["protection"]["US:AAPL"]["status"] == "watching" and d.live() == [("173.00", "10")]
        d.app(S.set_kill, True)
        assert d.app(S.cancel_protection)["cancelled"] == ["US:AAPL"] and not d.groups() and d.rule()["status"] == "suspended"
        d.app(S.set_kill, False, register=True), d.daily()
        assert not d.groups()                                           # 걷어낸 것은 재승인 전에는 다시 걸리지 않는다
        d.save(stop=173.0)
        assert d.live() == [("173.00", "10")]


# ================================================================ 2. PC가 꺼진 사이의 손절
def test_stop_fires_while_the_pc_is_off():
    with Desk(disk=True) as d:
        d.save(stop=170.0)
        d.srv.tick(kst(23, 1), "AAPL", 172, 169.5, 168)                 # 23일 01:01 한국 = 22일 미국 거래일
        d.go(kst(23, 21)).daily()
        assert d.book() is None and rows(d) == [("2026-12-22", "AAPL", 10, 169.5, "손절")] and "✅ AAPL 손절 매도 체결 10주 @ $169.50, 손익 +9.1%" in d.said()
        n = len(d.msgs)
        d.daily(), d.go(kst(23, 23, 40)).watch(3), d.go(kst(24)).daily()
        assert len(d.msgs) == n and not d.w.store.read_state()["outbox"]     # 같은 체결을 두 번 적거나 알리지 않는다
        d.settled()
    with Desk() as d:                                                   # 두 번에 나눠 체결
        d.save(stop=170.0)
        d.srv.depth["AAPL"] = 4
        d.srv.tick(kst(23, 1), "AAPL", 169)
        d.go(kst(23, 1, 5)).daily()
        assert d.book()["shares"] == 6 and "손절 발동 — 지정가 $161.50에 미체결 (4/10주)" in d.said() and d.guard()["status"] == "fired"
        d.srv.depth.clear()
        d.srv.tick(kst(23, 2), "AAPL", 165)
        d.go(kst(23, 21)).daily()
        assert d.book() is None and [r[2] for r in rows(d)] == [4, 6]
        d.settled()
    with Desk(held=(("005930", 30, 65000, 72000),)) as d:               # 국내: 정규장에서만 발동, 시장가
        d.save("KR:005930", stop=68000)
        d.srv.tick(kst(23, 8, 10), "005930", 67000)                     # 프리마켓(NXT) 가격에는 발동하지 않는다
        d.srv.tick(kst(23, 9, 0, 5), "005930", 68500, 67900)
        d.go(kst(23, 8, 30))
        assert d.groups("005930", "WATCHING")
        d.go(kst(23, 21)).daily()
        assert rows(d) == [("2026-12-23", "005930", 30, 67900.0, "손절")]
        d.settled()


def test_fill_is_recorded_the_way_toss_settled_it():
    """실계좌 1주 시험(2026-12-28): 토스는 센트 아래 자리에서 팔았는데 원장에는 센트까지만 적혔다 — 주문 단건 조회가 센트 아래를 버리기 때문이다.
    같은 체결 기록에 있는 수수료·세금·결제일은 읽지도 않았다."""
    with Desk() as d:
        d.save(stop=170.0)
        d.srv.tick(kst(23, 1), "AAPL", 172, 169.4248)                   # 센트 아래 자리에서 체결됐다
        d.go(kst(23, 21)).daily()
        assert d.ledger() == [{"date": "2026-12-22", "ticker": "AAPL", "name": "AAPL", "market": "US", "qty": 10, "buy": 155.3, "sell": 169.4248,
                               "fee": 1.69, "tax": 0.04, "settle_date": "2026-12-25", "note": d.ledger()[0]["note"]}], d.ledger()
        assert "✅ AAPL 손절 매도 체결 10주 @ $169.42, 손익 +9.1%, 수수료·세금 $1.73" in d.said(), d.said()
        d.settled()
    with Desk() as d:                                                   # 두 번에 나눠 체결: 비용도 그때그때의 몫만 적고, 합은 토스의 누적과 같다
        d.save(stop=170.0)
        d.srv.depth["AAPL"] = 4
        d.srv.tick(kst(23, 1), "AAPL", 169.4248)
        d.go(kst(23, 1, 5)).daily()
        d.srv.depth.clear()
        d.srv.tick(kst(23, 2), "AAPL", 165)
        d.go(kst(23, 21)).daily()
        assert [(t["qty"], t["sell"], t["fee"], t["tax"]) for t in d.ledger()] == [(4, 169.4248, 0.67, 0.02), (6, 161.5, 0.97, 0.02)], d.ledger()
        ex = next(o["execution"] for o in d.srv.orders.values() if o["side"] == "SELL")
        assert (ex["commission"], ex["tax"]) == ("1.64", "0.04")
        d.settled()
    with Desk(held=(("005930", 30, 65000, 72000),)) as d:               # 국내: 수수료 0원도 '0원이라고 들었다'로 적고, 거래세가 세금 칸에 온다
        d.save("KR:005930", stop=68000)
        d.srv.tick(kst(23, 9, 0, 5), "005930", 68500, 67900)
        d.go(kst(23, 21)).daily()
        t = d.ledger()[0]
        assert (t["sell"], t["fee"], t["tax"]) == (67900.0, 0.0, 4074.0) and "수수료·세금 4,074원" in d.said(), (t, d.said())
        d.settled()
    with Desk() as d:                                                   # 목록 조회가 막힌 날: 체결은 그대로 반영하고 가격만 센트까지 안다
        d.save(stop=170.0)
        d.srv.tick(kst(23, 1), "AAPL", 172, 169.4248)
        d.go(kst(23, 21))
        real = d.srv.order_api
        d.srv.order_api = lambda s: err(400, "invalid-request") if s.method == "GET" and "symbol" in s.query and s.query["status"] == "CLOSED" else real(s)
        d.daily()
        assert d.book() is None and [(t["qty"], t["sell"]) for t in d.ledger()] == [(10, 169.42)], (d.book(), d.ledger())


def test_server_stop_still_watching_below_its_price_is_reported():
    """실계좌 1주 시험(2026-12-28): 다른 시세는 손절가 아래인데 토스 현재가가 20분쯤 움직이지 않아 조건주문이 '감시 중'으로 남았다.
    그동안 아무 말이 없었다 — 실시간 감시는 서버에 걸린 규칙을 보지 않았고, 일일 점검은 다음 날 완료된 봉으로야 넘겨받는다."""
    day, quiet = date(2026, 12, 22), "아직 '감시 중'입니다"
    with Desk() as d:
        d.save(stop=170.0)
        d.srv.tick(kst(22, 23, 31), "AAPL", 172)
        d.srv.tick(kst(22, 23, 39, 30), "AAPL", 172)                    # 토스가 본 마지막 체결
        d.go(kst(22, 23, 40))
        d.srv.reg[("AAPL", day)].append((kst(22, 23, 39, 45), 169.0))  # 다른 시세(일봉 소스)에만 있는 체결
        n = len(d.srv.log)
        d.watch(1)
        assert "⚠️ AAPL 가격이 손절가 $170.00 아래인데 서버 손절 주문 10주는 아직 '감시 중'입니다 — 증권사 현재가 $172.00, 다른 시세 $169.00(지연될 수 있음). " \
               "서버는 증권사 시세가 손절가에 닿아야 팝니다. 두 번 팔리지 않게 여기서는 팔지 않았습니다" in d.said(), d.said()
        assert d.live() == [("170.00", "10")] and acts(d, n) == [] and d.book()["shares"] == 10        # 알리기만 한다
        pf = d.app(S.portfolio)                                         # 화면을 열어도 보인다(상세를 열지 않아도)
        assert [w for w in pf["warnings"] if w.startswith("AAPL: ⛔ 가격 $169.00이 손절가 $170.00 아래인데 서버 손절 주문은 아직 '감시 중'입니다")], pf["warnings"]
        d.go(kst(22, 23, 50)).watch(1)
        assert d.said().count(quiet) == 1                               # 같은 날 같은 주문으로 되풀이하지 않는다
        d.srv.tick(kst(23, 0, 5), "AAPL", 169.5)                        # 토스 시세가 닿으면 서버가 판다 — 우리가 판 것은 없다
        d.go(kst(23, 0, 10)).watch(1)
        assert d.book() is None and rows(d) == [("2026-12-22", "AAPL", 10, 169.5, "손절")] and d.said().count(quiet) == 1
        d.settled()
    with Desk() as d:                                                   # 시세가 막 닿아 서버가 2초 뒤에 판다 → 잠깐 기다렸다 다시 묻고, 틀린 경고를 하지 않는다
        d.save(stop=170.0)
        d.srv.tick(kst(22, 23, 31), "AAPL", 172)
        d.go(kst(22, 23, 40))

        def just_touched(s):
            d.srv.px["AAPL"], d.srv.px_at["AAPL"] = 169.5, d.srv.t      # 시세에는 보이는데 조건주문은 아직 '감시 중'인 순간
            d.srv.later(2, lambda: d.srv._tick("AAPL", 169.5))
            return d.srv.handle(s)
        d.srv.script("GET", "/api/v1/prices", just_touched)
        d.watch(1)
        assert quiet not in d.said() and d.book() is None and "✅ AAPL 손절 매도 체결 10주 @ $169.50" in d.said(), d.said()
        d.settled()
    with Desk() as d:                                                   # 다시 물었더니 증권사도 상태를 모른다 → 그 알림이면 충분하다. '감시 중'이라고 단정하지 않는다
        d.save(stop=170.0)
        d.srv.tick(kst(22, 23, 39, 30), "AAPL", 172)
        d.go(kst(22, 23, 40))
        d.srv.reg[("AAPL", day)].append((kst(22, 23, 39, 45), 169.0))
        real, odd = d.srv.group_api, []

        def strange(s):
            out = real(s)
            return (200, {"result": {**out[1]["result"], "status": "BRAND_NEW"}}) if odd and s.method == "GET" and "conditional-id" in s.path else out
        d.srv.group_api = strange
        d.srv.script("GET", "/api/v1/prices", lambda s: (odd.append(1), d.srv.handle(s))[1])
        d.watch(1)
        assert "상태를 증권사가 확인해 주지 못했습니다" in d.said() and quiet not in d.said(), d.said()
    with Desk() as d:                                                   # 밤 점검: 프리마켓의 토스 시세가 손절가 아래인데 주문이 그대로다
        d.save(stop=170.0)
        d.go(kst(23, 20, 59, 30))
        d.srv.px["AAPL"], d.srv.px_at["AAPL"] = 169.0, d.clock()        # 서버가 발동시키지 못한 가격(실제로 있던 일의 재현)
        d.go(kst(23, 21)).daily()
        assert "서버 손절 주문 10주는 아직 '감시 중'입니다 — 증권사 현재가 $169.00. " in d.said() and d.live() == [("170.00", "10")], d.said()
        d.go(kst(23, 23, 39, 30))
        d.srv.px_at["AAPL"] = d.clock()
        d.go(kst(23, 23, 40)).watch(1)                                  # 같은 날 정규장에서도 그대로면 한 번 더 알린다(밤 알림이 정규장 알림을 막지 않는다)
        assert d.said().count(quiet) == 2, d.said()
        d.go(kst(23, 23, 49, 30))
        d.srv.px_at["AAPL"] = d.clock()
        d.go(kst(23, 23, 50)).watch(1)
        assert d.said().count(quiet) == 2, d.said()
    with Desk() as d:                                                   # 시세를 새로 받지 못해 남은 '어제의 장중 봉'은 지금 가격이 아니다
        d.save(stop=170.0)
        d.srv.tick(kst(22, 23, 31), "AAPL", 172)
        d.go(kst(22, 23, 40))
        d.srv.reg[("AAPL", day)].append((kst(22, 23, 39, 45), 169.0))  # 어제 장중, 다른 시세에만 있던 체결
        d.srv.tick(kst(23, 23, 39, 30), "AAPL", 172)
        d.go(kst(23, 23, 40))

        class Stuck(MarketBars):                                        # 어제 23:40에 받아 둔 표가 그대로 온다
            def get(self, market, ticker, now):
                return super().get(market, ticker, kst(22, 23, 40))
        S.deps.bars = Stuck(d.srv)
        assert S.deps.bars.get("US", "AAPL", d.clock()).partial.close == 169.0
        d.watch(1)
        assert quiet not in d.said() and not [w for w in d.app(S.portfolio)["warnings"] if "감시 중" in w], d.said()
    with Desk(held=(("005930", 30, 65000, 72000),)) as d:               # 국내 시간외 가격은 서버가 보지 않는 것이 정상 — 밤 점검이 떠들지 않는다
        d.save("KR:005930", stop=68000)
        d.srv.tick(kst(23, 16, 30), "005930", 67000)
        d.go(kst(23, 21)).daily()
        assert quiet not in d.said() and d.groups("005930", "WATCHING"), d.said()


def test_gap_through_the_limit_is_sold_the_next_day():
    for how in ("completed", "watching", "ordered", "gone"):            # 체결되지 않고 끝난 조건주문이 어떻게 남는지는 문서에 없다
        for part in (0, 4):
            with Desk(unfilled=how) as d:
                d.save(stop=170.0)
                d.srv.depth["AAPL"] = part
                d.srv.tick(kst(22, 23, 31), "AAPL", 162, 150, 149)      # 162에 발동(지정가 161.50) → 바로 그 아래로
                d.go(kst(23, 9)).srv.depth.clear()
                d.go(kst(23, 21)).daily()
                assert last_order(d) == ("CLS", "LIMIT", str(10 - part)) and d.rule()["status"] == "working" and not d.live(), (how, part)
                assert d.exposed() == 10 - part
                d.srv.tick(kst(24, 3), "AAPL", 148)
                d.go(kst(24)).daily()
                assert d.book() is None and rows(d)[-1] == ("2026-12-23", "AAPL", 10 - part, 148.0, "손절"), (how, part)
                d.settled()


# ================================================================ 3. OCO
def test_partial_take_profit_then_stop():
    with Desk() as d:
        d.save(stop=170.0, tp=200.0, qty=4)
        d.srv.tick(kst(23, 1), "AAPL", 199, 200.5)
        d.go(kst(23, 21)).daily()
        assert d.rule("tp")["status"] == "done" and d.live() == [("170.00", "6")] and d.book()["shares"] == 6
        d.srv.tick(kst(24, 1), "AAPL", 169)
        d.go(kst(24)).daily()
        assert d.book() is None and [r[2:] for r in rows(d)] == [(4, 200.5, "익절"), (6, 169.0, "손절")]
        d.settled()


def test_take_profit_unfilled_while_price_falls_through_the_stop():
    with Desk() as d:                                                   # PC 꺼짐: 다음 점검이 판다
        d.save(stop=170.0, tp=200.0)
        d.srv.depth["AAPL"] = 3
        d.srv.tick(kst(23, 1), "AAPL", 200, 180, 169, 165)
        d.go(kst(23, 1, 5)).daily()
        assert d.book()["shares"] == 7 and "이 7주의 손절은 지금 서버에 없습니다" in d.said()
        d.srv.depth.clear()
        d.go(kst(23, 21)).daily()
        assert last_order(d) == ("CLS", "LIMIT", "7")
        d.go(kst(24)).daily()
        assert [r[2:] for r in rows(d)] == [(3, 200.0, "익절"), (7, 165.0, "손절")]
        d.settled()
    with Desk() as d:                                                   # 감시가 돌고 있음: 익절 주문을 취소하고 바로 판다
        d.save(stop=170.0, tp=200.0)
        d.srv.depth["AAPL"] = 0
        d.srv.tick(kst(23, 1), "AAPL", 200)
        d.srv.at(kst(23, 1, 1), d.srv.depth.clear)
        d.srv.tick(kst(23, 2), "AAPL", 180, 169, 168, 167)
        d.go(kst(23, 0, 50)).watch(60, every=90)
        assert acts(d)[-2:] == ["주문 취소", "주문 접수"] and last_order(d) == ("DAY", "MARKET", "10")
        d.go(kst(23, 21)).daily()
        assert d.book() is None and rows(d)[0][4] == "손절"
        d.settled()


def test_unfilled_take_profit_is_watched_again():
    for how in ("completed", "watching", "ordered", "gone"):
        for part in (0, 3):
            with Desk(unfilled=how) as d:
                d.save(stop=170.0, tp=200.0)
                d.srv.depth["AAPL"] = part
                d.srv.tick(kst(23, 1), "AAPL", 200, 199)
                d.go(kst(23, 9)).srv.depth.clear()
                d.go(kst(23, 21)).daily()
                if (how, part) == ("gone", 0):                          # 사용자가 조건주문을 지우고 같은 값으로 직접 낸 것과 구분되지 않는다 → 멈추고 알린다
                    assert not d.live() and d.rule()["status"] == "suspended" and "자동 매도를 멈췄습니다" in d.said()
                    continue
                assert d.live() == [("200.00", "170.00", str(10 - part))] and d.rule("tp")["status"] == d.rule()["status"] == "resting", (how, part)
                assert "토스 앱에서 건 조건주문" not in d.said()         # 할 일을 끝낸 우리 OCO가 목록에 남아 있어도(ordered) 새 OCO를 막지 못한다
                d.settled()


# ================================================================ 4. 종가 기준 손절
def test_close_stop_goes_out_as_loc_or_day_limit():
    for early, tif in ((True, "CLS"), (False, "DAY")):                  # 21시(프리마켓)에 LOC를 받는지는 문서에 없다
        with Desk(loc_early=early) as d:
            d.save(stop=170.0, basis="close")
            assert not d.groups()
            d.srv.tick(kst(23, 5, 50), "AAPL", 168)
            d.go(kst(23, 21)).daily()
            assert last_order(d) == (tif, "LIMIT", "10")
            d.srv.tick(kst(24, 5, 50), "AAPL", 167)
            d.go(kst(24)).daily()
            assert rows(d) == [("2026-12-23", "AAPL", 10, 167.0 if early else 168.0, "손절")]      # LOC는 그날 종가, 당일 지정가는 접수 즉시
            d.settled()


def test_close_stop_waits_for_a_day_that_can_fill_it():
    with Desk() as d:                                                   # 아침 7시 반의 "지금 점검": 토스에 내면 8시에 사라진다
        d.save(stop=170.0, basis="close")
        d.srv.tick(kst(23, 5, 50), "AAPL", 168)
        d.go(kst(23, 7, 30)).daily()
        assert not d.srv.orders and d.rule()["status"] == "triggered" and "예약주문이 없어" in d.said()
        d.go(kst(23, 21)).daily()
        assert last_order(d) == ("CLS", "LIMIT", "10") and not d.rule().get("retries")      # 기다린 것은 실패로 세지 않는다
    with Desk(now=kst(24)) as d:                                        # 24일 조기 폐장(03:00) → 25일 휴장 → 주말 → 28일
        d.save(stop=170.0, basis="close")
        d.srv.tick(kst(25, 2, 59), "AAPL", 168)
        for day in (25, 26, 27):
            d.go(kst(day)).daily()
            assert not d.srv.orders and d.rule()["status"] == "triggered"
        d.go(kst(28)).daily()
        d.srv.tick(kst(29, 5, 59), "AAPL", 166)
        d.go(kst(29)).daily()
        assert rows(d) == [("2026-12-28", "AAPL", 10, 166.0, "손절")]
        d.settled()


def test_korean_close_stop_waits_for_the_session():
    with Desk(held=(("005930", 30, 65000, 72000),)) as d:
        d.save("KR:005930", stop=68000, basis="close")
        d.srv.tick(kst(23, 15, 20), "005930", 67000)
        d.go(kst(23, 21)).daily()
        assert not d.srv.orders and "장 시작 때 감시가 켜져 있어야" in d.said()
        d.srv.tick(kst(24, 9, 0, 5), "005930", 66500, 66400, 66300)
        d.go(kst(24, 8, 59)).watch(8, every=20)
        assert last_order(d) == ("DAY", "MARKET", "30")
        d.go(kst(24)).daily()
        assert rows(d) == [("2026-12-24", "005930", 30, 66500.0, "손절")]
        d.settled()


# ================================================================ 5. 보호 중인 종목을 손으로 판다
def test_manual_sell_with_a_live_guard():
    for q in ({}, dict(reserve=True), dict(reserve=True, release_lag=3)):       # 조건주문이 수량을 잠그는지, 언제 풀리는지는 문서에 없다
        for qty, left in ((10, []), (4, [("170.00", "6")])):
            with Desk(now=kst(23, 0), **q) as d:
                d.save(stop=170.0)
                r = d.sell(qty=qty)
                assert r["ok"] and last_order(d) == ("DAY", "MARKET", str(qty)) and d.live() == left, (q, qty)
                assert not d.sell(qty=qty)["errors"] and len(d.srv.trades) == 1     # 같은 버튼을 두 번 눌러도 한 건
                assert "🚨" not in d.said(), d.said()                    # 매도 → 재등록 사이의 찰나를 '보호 없음'이라고 알리지 않는다
                d.go(kst(23, 21)).daily()
                d.settled()
        with Desk(**q) as d:                                            # 정규장 전: 지정가가 걸려 있는 동안 남은 수량만 보호, 취소하면 되돌린다
            d.save(stop=170.0, tp=200.0)
            r = d.sell(qty=4, order_type="limit", limit_price=190.0, when="next_open")
            assert last_order(d) == ("DAY", "LIMIT", "4") and d.live() == [("200.00", "170.00", "6")]
            assert d.app(S.cancel_order, r["order"]["key"])["ok"] and d.live() == [("200.00", "170.00", "10")] and "🚨" not in d.said()
            d.settled()


def test_fill_and_balance_arrive_late_after_a_manual_sell():
    """체결 확인과 잔고 조회의 시차를 '수량 불일치'로 읽지 않는다: 남은 수량을 그 자리에서 다시 보호한다."""
    for q in [dict(fill_lag=x / 10) for x in range(1, 12)] + [dict(fill_lag=2), dict(balance_lag=1), dict(balance_lag=5)]:
        with Desk(now=kst(23, 0), **q) as d:
            d.srv.latency = 0.08
            d.save(stop=170.0)
            r = d.sell(qty=4)
            assert r["ok"] and d.live() == [("170.00", "6")] and r["protection"]["status"] == "watching" and "불일치" not in d.said() and "🚨" not in d.said(), q
            d.go(kst(23, 0, 5)).daily()
            assert d.live() == [("170.00", "6")] and d.guard()["status"] == "watching", q
            d.settled()


# ================================================================ 6·7. 응답 유실·장애·토큰
def approved(d, what):
    """시험할 동작들. (준비, 장애를 넣을 동작)을 차례로 한다."""
    if what == "새 손절":
        yield
        d.save(stop=170.0, ok=False)
    elif what == "가격 변경":
        d.save(stop=170.0, tp=200.0)
        yield
        d.save(stop=172.0, tp=200.0, ok=False)
    elif what == "끄기":
        d.save(stop=170.0)
        yield
        d.app(S.disarm_rule, "US:AAPL")
    elif what == "종가 손절":
        d.save(stop=170.0, basis="close")
        d.srv.tick(kst(23, 5, 50), "AAPL", 168)
        d.go(kst(23, 21))
        yield
        d.daily()
    elif what == "체결 반영":
        d.save(stop=170.0)
        d.srv.tick(kst(23, 1), "AAPL", 169)
        d.go(kst(23, 21))
        yield
        d.daily()
    elif what == "미체결 손절":
        d.save(stop=170.0)
        d.srv.tick(kst(23, 0), "AAPL", 150)
        d.go(kst(23, 6, 5))                                             # 애프터마켓: 만들어진 매도 주문이 아직 살아 있다
        yield
        d.daily()
    elif what == "일부 매도":
        d.go(kst(23, 0)).save(stop=170.0)
        yield
        d.sell(qty=4)


WHATS = ("새 손절", "가격 변경", "끄기", "종가 손절", "체결 반영", "미체결 손절", "일부 매도")


def guarded(d):
    """승인된 손절이 서버에 걸려 있거나, 매도가 진행 중이거나, 왜 없는지 화면과 알림에 나와 있다."""
    h, r = d.book(), d.rule()
    if h is None or h.get("stop_mode") != "auto" or h.get("stop_basis") != "touch" or not r.get("armed_at"):
        return True
    return bool(d.live()) or r["status"] in ("working", "triggered", "done", "error", "suspended") or (d.guard()["status"] == "error" and "AAPL" in d.said())


def recover(d, died=False):
    """장애가 풀린 뒤의 점검들. 끝에는 장부·원장이 증권사와 맞고, 손절은 걸려 있거나 멈췄다고 알린 상태다."""
    assert died or guarded(d), d.rule()
    d.srv.faults.clear()
    d.go(d.clock.now + timedelta(minutes=5)).daily()
    d.go(max(d.clock.now + timedelta(hours=1), kst(24))).daily()
    d.go(kst(26)).daily()
    d.settled()
    assert guarded(d) and d.rule().get("status") != "suspended", d.rule()       # 우리가 한 취소를 '사용자가 취소했다'로 읽지 않는다


def count_calls(what, **q):
    with Desk(**q) as d:
        step = approved(d, what)
        next(step)
        n = d.srv.calls
        next(step, None)
        return d.srv.calls - n


def test_every_call_can_fail():
    """동작마다, 호출마다: 한 번의 장애와 거기서부터 계속되는 장애. 무엇을 넣을지는 호출 번호에 따라 돌려 가며 고른다.

    두 번 나가지 않고(``check``: 같은 키로 만들어진 주문 ≤ 1, 우리 매도의 합 ≤ 보유), 장애가 풀리면 장부·원장·보호가 맞는다."""
    kinds, turn = list(FAULTS), 0
    for what in WHATS:
        for k in range(1, count_calls(what) + 1):
            for n in (1, 99):
                turn += 1
                with Desk(**[{}, dict(reserve=True), dict(order_lag=2, cancel_lag=2), dict(over=True, keep_refusal=False)][turn % 4]) as d:
                    step = approved(d, what)
                    next(step)
                    fault = kinds[(turn * 5) % len(kinds)]
                    d.srv.faults.update({d.srv.calls + k + i: fault for i in range(n)})
                    try:
                        next(step, None)
                        recover(d)
                    except AssertionError as e:
                        raise AssertionError(f"{what} {k}번째 호출부터 {n}번 {fault}: {e}") from e


def test_process_dies_at_every_call():
    """HTTP 요청의 앞·뒤에서 프로세스가 죽는다(그 뒤의 파일 쓰기도 없다). 새 프로세스가 이어받는다."""
    turn = 0
    for what in WHATS:
        for k in range(1, count_calls(what) + 1):
            turn += 1
            with Desk(unfilled=("completed", "watching", "ordered", "gone")[turn % 4]) as d:
                step = approved(d, what)
                next(step)
                hooks, plain, at = Hooks(SimpleNamespace()), d.srv.send, d.srv.calls + k

                def send(request, **kw):
                    if hooks.dead or (d.srv.calls + 1 == at and turn % 2):
                        hooks.dead = True
                        raise Crash("보내기 전")
                    r = plain(request, **kw)
                    if d.srv.calls == at:
                        hooks.dead = True
                        raise Crash("보낸 뒤")
                    return r
                d.srv.send = send
                with hooks, contextlib.suppress(Crash):
                    next(step, None)
                del d.srv.send
                d.http = d.conn = d.connect()
                try:
                    recover(d, died=True)
                except AssertionError as e:
                    raise AssertionError(f"{what} {k}번째 호출 {'앞' if turn % 2 else '뒤'}: {e}") from e


def test_lost_answers_are_settled_by_asking_again():
    for fault, made in (("유실(접수됨)", 1), ("500(접수됨)", 1), ("깨진 응답(접수됨)", 1), ("유실(접수 안 됨)", 0)):
        for what, path in (("새 손절", "conditional-orders"), ("종가 손절", "orders")):
            with Desk() as d:                                           # 한 번 잃음 → 같은 키로 다시 물어 확정
                step = approved(d, what)
                next(step)
                d.srv.script("POST", f"/api/v1/{path}", FAULTS[fault](d.srv))
                next(step, None)
                assert sum(d.srv.made.values()) == 1 and len({s.raw for s in d.srv.of("POST", f"/api/v1/{path}")}) == 1, (fault, what)
                recover(d)
            with Desk() as d:                                           # 끝내 답을 못 받음 → 다시 보내지 않고, 목록에서 찾거나 멈추고 알린다
                step = approved(d, what)
                next(step)
                d.srv.script("POST", f"/api/v1/{path}", FAULTS[fault](d.srv), *[TIMEOUT] * 3)
                next(step, None)
                assert sum(d.srv.made.values()) == made, (fault, what)
                assert d.rule()["status"] == ("error" if not made else "resting" if what == "새 손절" else "working"), (fault, what)
                assert made or "결과 불명" in d.said()
                d.go(d.clock.now + timedelta(minutes=30)).daily()
                assert sum(d.srv.made.values()) == made


def test_maintenance_is_a_refusal_not_an_unknown_outcome():
    for what, path in (("새 손절", "conditional-orders"), ("종가 손절", "orders")):
        with Desk() as d:
            step = approved(d, what)
            next(step)
            d.srv.script("POST", f"/api/v1/{path}", *[err(500, "maintenance", retryAfterSeconds=2)] * 8)
            next(step, None)
            assert not d.srv.made and d.rule()["status"] in ("armed", "triggered") and "점검 중" in d.said()     # 규칙이 꺼지지 않는다
            d.srv.scripts.clear()
            d.go(d.clock.now + timedelta(minutes=10)).daily()
            assert d.live() == [("170.00", "10")] if what == "새 손절" else last_order(d) == ("CLS", "LIMIT", "10")
            recover(d)


def test_blocked_ip_and_stolen_token():
    with Desk() as d:
        d.save(stop=170.0)
        d.srv.script("GET", "*", *[err(403, "ip-not-allowed")] * 40)    # 집 공인 IP가 바뀌었다
        d.go(kst(23)).daily()
        assert "허용 IP" in d.said() and d.live() == [("170.00", "10")]       # 이미 걸린 보호는 토스 서버에 남아 있다
        d.srv.scripts.clear()
    with Desk() as d:                                                   # 다른 기기가 같은 키로 토큰을 계속 새로 받는다
        plain = d.srv.answer

        def stolen(s):
            out = plain(s)
            if s.path != "/oauth2/token" and len(d.srv.sent) % 3 == 0:
                d.srv.issue()
            return out
        d.srv.answer = stolen
        d.save(stop=170.0)
        d.srv.tick(kst(23, 1), "AAPL", 169)
        d.go(kst(23)).daily()
        assert d.book() is None and rows(d) == [("2026-12-22", "AAPL", 10, 169.0, "손절")] and len(d.srv.issued) > 5
        d.settled()


# ================================================================ 8. 소수점·클래스주·분할
def test_fractional_and_class_shares():
    for reserve in (False, True):
        with Desk(held=(("AAPL", 10.5, 155.3, 185.0),), reserve=reserve) as d:
            d.save(stop=170.0, tp=200.0, qty=4)
            assert d.live() == [("170.00", "6"), ("200.00", "170.00", "4")]
            d.srv.tick(kst(23, 1), "AAPL", 169)
            d.go(kst(23)).daily()
            assert d.book()["shares"] == 0.5 and d.srv.pos["AAPL"] == 0.5 and "불일치" not in d.said()
            d.settled()
    for ours, theirs in (("BRK-B", "BRK.B"), ("BRK.B", "BRK-B")):       # 토스가 어느 표기를 쓰는지는 문서에 없다
        book = [{"ticker": ours, "market": "US", "name": "클래스주", "shares": 10, "cost": 400.0, "stop": None, "stop_basis": "close"}]
        with Desk(held=((theirs, 10, 400.0, 480.0),), book=book) as d:
            d.save(f"US:{ours}", stop=470.0)
            assert d.live(theirs) == [("470.00", "10")]
            d.srv.tick(kst(23, 1), theirs, 469)
            d.go(kst(23)).daily()
            assert d.book(f"US:{ours}") is None and rows(d)[0][1:4] == (ours, 10, 469.0)
        with Desk(held=((theirs, 10, 400.0, 480.0),), book=book) as d:  # 표기를 배우려는 첫 잔고 조회가 실패해도 틀린 표기로 내지 않는다
            d.save(f"US:{ours}", stop=470.0, basis="close")
            d.srv.tick(kst(23, 5, 50), theirs, 460)
            d.go(kst(23))
            for k in range(1, 12):
                d.srv.faults.update({d.srv.calls + k + i: "유실(접수 안 됨)" for i in range(3)})
                d.daily()
                d.srv.faults.clear()
                assert "찾을 수 없는 종목" not in d.said(), k
            assert last_order(d) == ("CLS", "LIMIT", "10")
        with Desk(now=kst(23, 0)) as d:                                 # 처음 사는 클래스주
            d.srv.hold(theirs, 0, 0, 480.0)
            r = d.app(S.submit_order, {"market": "US", "ticker": ours, "side": "buy", "qty": 1, "order_type": "limit", "limit_price": 481.0, "when": "now", "stop": 450},
                      confirm=True, client_id="b1")
            d.daily()
            assert r["ok"] and d.srv.pos[theirs] == 1 and d.book(f"US:{ours}")["shares"] == 1


def test_split_on_the_holding():
    for how in ("cancel", "keep", "adjust"):                            # 분할 때 토스가 조건주문을 어떻게 하는지는 문서에 없다
        for tp in (None, 200.0):
            with Desk(split=how) as d:
                d.save(stop=170.0, tp=tp)
                d.srv.split(kst(23, 9, 30), "AAPL", 4)
                d.srv.tick(kst(23, 11), "AAPL", 46.4)                   # 데이마켓부터 새 단위. keep이면 옛 손절가(170)에 발동하지만 하한 161.50에 막힌다
                d.go(kst(23, 21)).daily()
                assert not d.srv.trades and not d.live() and d.exposed() == 0 and d.rule()["status"] == "suspended" and "기업행위 감지" in d.said(), how
                assert [x["kind"] for x in d.app(S.sync_apply)["applied"]] == ["split"]
                h = d.book()
                assert (h["shares"], h["cost"], h["stop"], h.get("take_profit")) == (40, 38.825, 42.5, tp and 50.0)
                d.daily()
                assert not d.live()                                     # 새 단위로 다시 승인하기 전에는 걸지 않는다
                d.save(stop=42.5, tp=h.get("take_profit"))
                assert d.live() == [("50.00", "42.50", "40") if tp else ("42.50", "40")]
                d.settled()
    with Desk(held=(("005930", 30, 65000, 72000),), split="keep") as d:     # 국내 단일 손절은 시장가라 토스가 그대로 두면 막을 수 없다 → 남은 주식을 알린다
        d.save("KR:005930", stop=68000)
        d.srv.split(kst(23, 8, 30), "005930", 5)
        d.srv.tick(kst(23, 9, 0, 5), "005930", 14400)
        d.go(kst(23)).daily()
        assert [(t["qty"], t["px"]) for t in d.srv.trades] == [(30, 14400)] and "120주가 남아 있습니다" in d.said() and "기업행위 감지" in d.said()
        d.app(S.sync_apply)
        assert d.book("KR:005930")["shares"] == 120 and not d.live("005930")


# ================================================================ 9. 토스 앱에서 바꾼 것
def test_edits_made_in_the_app():
    for new, told in ((dict(triggerPrice="180.00", orderPrice="171.00"), "손절가 $170.00 → $180.00"),
                      (dict(triggerPrice="176.00", orderPrice="176.00"), "손절가 $170.00 → $176.00"),       # 주문가 = 감시가: 응답만 보면 익절과 구분되지 않는다
                      (dict(triggerPrice="170.00", orderPrice="170.00"), "")):
        with Desk() as d:
            d.save(stop=170.0)
            d.srv.app_edit(d.groups()[0]["conditionalOrderId"], **new)
            d.go(kst(22, 22)).daily()
            assert ("증권사 앱에서 바뀌었습니다" in d.said()) == bool(told) and told in d.said() and len(d.groups()) == 1      # 되돌리지 않는다
            d.srv.tick(kst(23, 1), "AAPL", new["triggerPrice"], 190)
            d.go(kst(23)).daily()
            assert rows(d) == [("2026-12-22", "AAPL", 10, float(new["triggerPrice"]), "손절")] and "익절" not in d.said()
            d.settled()
    with Desk() as d:                                                   # 저장하면 이 화면의 값으로 되돌린다
        d.save(stop=170.0)
        d.srv.app_edit(d.groups()[0]["conditionalOrderId"], triggerPrice="180.00", orderPrice="180.00")
        d.go(kst(22, 22)).daily()
        d.save(stop=170.0)
        assert d.live() == [("170.00", "10")] and d.guard()["status"] == "watching"


def test_held_back_sell_is_told_again_each_day_until_it_goes_out():
    """국내 종가 기준 손절은 21시에 주문할 수 없다. 장중에 감시를 켜지 않으면 날마다 보류된다 — 하루에 한 번 다시 알린다.

    예전에는 처음 한 번뿐이라, 발동한 손절이 며칠째 팔리지 않아도 아무 말이 없었다."""
    first, again = "자동 매도 보류", "팔지 못했습니다"
    with Desk(held=(("005930", 30, 65000, 72000),)) as d:
        said = lambda word: sum(m.count(word) for m in d.msgs)                     # noqa: E731
        d.save("KR:005930", stop=68000, basis="close")
        d.srv.tick(kst(23, 15, 20), "005930", 67000)
        d.go(kst(23, 21)).daily()
        d.go(kst(23, 21, 30)).daily()                                              # 같은 날 다시 돌려도 처음 알림 한 번
        assert (said(first), said(again)) == (1, 0) and "장 시작 때 감시가 켜져 있어야" in d.said(), d.msgs
        for n, day, close in ((2, 24, 66500), (3, 25, 66000)):                     # 감시를 켜지 않은 채 장이 지나간다(25일은 휴장)
            if day == 24:
                d.srv.tick(kst(24, 15, 20), "005930", close)
            d.msgs.clear()
            d.go(kst(day, 21)).daily()
            d.go(kst(day, 21, 30)).daily()
            assert (said(first), said(again), said(f"{n}일째 팔지 못했습니다")) == (0, 1, 1), d.msgs
            assert said("다음 장중에 실시간 감시를 켜 두면") == 1 and said("최근 종가 66,500원(12/24)") == 1, d.msgs
            assert not d.srv.orders and d.rule(key="KR:005930")["status"] == "triggered"
        d.msgs.clear()
        d.srv.tick(kst(28, 9, 0, 5), "005930", 66000, 65900)                       # 28일 장중에 감시를 켰다 → 팔린다
        d.go(kst(28, 8, 59)).watch(8, every=20)
        assert last_order(d) == ("DAY", "MARKET", "30") and said(again) == 0, d.msgs
        d.go(kst(28)).daily()
        d.go(kst(29)).daily()
        assert said(again) == 0 and rows(d) == [("2026-12-28", "005930", 30, 66000.0, "손절")], (d.msgs, rows(d))
        d.settled()
    with Desk() as d:                                                              # 전체 정지로 막힌 손절도 같다. 풀면 그친다
        said = lambda word: sum(m.count(word) for m in d.msgs)                     # noqa: E731
        d.save(stop=170.0, basis="close")
        d.app(S.set_kill, True, "점검")
        d.srv.tick(kst(23, 5, 59), "AAPL", 168)
        d.go(kst(23)).daily()
        assert (said(first), said(again)) == (1, 0) and d.rule()["status"] == "triggered", d.msgs
        d.msgs.clear()
        d.srv.tick(kst(24, 2, 59), "AAPL", 167)
        d.go(kst(24)).daily()
        assert (said(again), said("2일째 팔지 못했습니다"), said("전체 정지를 해제해야")) == (1, 1, 1), d.msgs
        assert not d.srv.orders


def test_opening_a_screen_only_reads_from_toss():
    """화면을 열 때의 확인은 토스에 조회만 보낸다. 앱에서 멈춘 조건주문과 그 사이의 체결을 알아보되 등록·삭제·주문·취소는 0건이다."""
    with Desk() as d:
        d.save(stop=170.0)
        c, n = d.groups()[0]["conditionalOrderId"], len(d.srv.log)
        d.srv.app_pause(c)
        r = d.app(S.recheck_orders)
        assert r["checked"] and "일시중지" in d.guard()["detail"] and d.live() == [("170.00", "10")], r
        d.srv.app_pause(c, False)
        d.go(kst(22, 21, 5))
        assert d.app(S.recheck_orders)["checked"] and d.guard()["status"] == "watching"
        d.srv.tick(kst(22, 23, 31), "AAPL", 169.5)                                 # 밤사이 서버 손절이 발동해 팔렸다
        d.go(kst(23, 8))
        r = d.app(S.recheck_orders)
        assert r["checked"] and any("체결 10주" in e["text"] for e in r["events"]), r
        assert rows(d) == [("2026-12-22", "AAPL", 10, 169.5, "손절")] and d.book() is None
        assert acts(d, n) == [], acts(d, n)                                        # 우리가 보낸 것은 조회뿐이다
        d.settled()


def test_paused_replaced_or_cancelled_in_the_app():
    with Desk() as d:                                                   # 일시중지 → 재개
        d.save(stop=170.0)
        c = d.groups()[0]["conditionalOrderId"]
        d.srv.app_pause(c)
        d.go(kst(22, 22)).daily()
        assert "일시중지됐습니다" in d.said() and "일시중지" in d.guard()["detail"]
        d.srv.app_pause(c, False)
        d.go(kst(22, 22, 5)).daily()
        assert d.guard()["status"] == "watching" and "다시 이 화면의 내용대로" in d.said()
    with Desk() as d:                                                   # 일시중지된 동안에는 실시간 감시가 대신 판다
        d.save(stop=170.0)
        d.srv.app_pause(d.groups()[0]["conditionalOrderId"])
        d.srv.tick(kst(23, 0), "AAPL", 169, 168, 167)
        d.go(kst(22, 23, 55)).watch(20, every=30)
        assert last_order(d) == ("DAY", "MARKET", "10") and not d.groups()
        d.go(kst(23)).daily()
        d.settled()
    for act in ("cancel", "rewrite"):
        with Desk() as d:
            d.save(stop=170.0)
            c = d.groups()[0]["conditionalOrderId"]
            d.srv.app_delete(c) if act == "cancel" else d.srv.app_rewrite(c, qty=5, triggerPrice="165.00", orderPrice="160.00")
            d.go(kst(22, 22)).daily()
            assert d.rule()["status"] == "suspended" and "자동 매도를 멈췄습니다" in d.said() and not d.live()      # 사용자의 뜻이다 → 다시 걸지 않는다
            assert ("앱에서 만든 조건주문(5주)" in d.said()) == (act == "rewrite") == bool(d.guard()["foreign"])
            d.go(kst(23)).daily()
            assert not d.live()


def test_shares_sold_in_the_app_shrink_the_guard():
    """앱에서 3주를 팔면 10주짜리 손절은 보유(7주)보다 크다. 다음 점검이 같은 가격의 7주로 줄인다. 점검 전에 발동했으면 알리고, 동기화하면 남은 수량으로 판다."""
    with Desk() as d:
        d.save(stop=170.0)
        d.srv.app_trade("AAPL", "SELL", 3)
        d.go(kst(23)).daily()
        assert [g["quantity"] for g in d.groups()] == ["7"] and d.exposed() == 7 and "10주 → 7주로 줄였습니다" in d.said() and d.book()["shares"] == 10
        d.srv.tick(kst(23, 23, 31), "AAPL", 169.5)
        d.go(kst(24)).daily()                                           # 줄여 둔 7주가 서버에서 팔렸다
        assert "AAPL" not in d.srv.pos or not d.srv.pos["AAPL"]
    with Desk() as d:
        d.save(stop=170.0)
        d.srv.app_trade("AAPL", "SELL", 3)
        d.srv.tick(kst(23, 1), "AAPL", 169, 165)
        d.go(kst(23)).daily()
        assert d.srv.pos["AAPL"] == 7 and "수량 불일치: 장부 10주 / 증권사 7주" in d.said() and d.rule()["status"] == "triggered"
        d.app(S.sync_apply), d.daily()
        assert last_order(d) == ("CLS", "LIMIT", "7") and d.exposed() == 7
        d.go(kst(24)).daily()
        assert d.book() is None and rows(d)[0][2:] == (7, 165.0, "손절")
        d.settled()


def test_fired_order_outlives_its_conditional_order():
    with Desk() as d:                                                   # 발동해 미체결인 조건주문을 앱에서 지웠다 → 매도 주문은 남는다(명세)
        d.save(stop=170.0)
        c = d.groups()[0]["conditionalOrderId"]
        d.srv.tick(kst(22, 23, 31), "AAPL", 150)
        d.srv.at(kst(23, 0), lambda: d.srv.app_delete(c))
        d.srv.tick(kst(23, 2), "AAPL", 163)
        d.go(kst(23, 1)).daily()
        assert "손절 발동 — 지정가 $161.50에 미체결" in d.said() and d.guard()["status"] == "fired" and d.exposed() == 10
        d.go(kst(23)).daily()
        assert rows(d) == [("2026-12-22", "AAPL", 10, 161.5, "손절")]
        d.settled()
    with Desk() as d:                                                   # 만들어진 매도 주문을 앱에서 취소했다 → 사용자의 뜻이다
        d.save(stop=170.0)
        d.srv.tick(kst(22, 23, 31), "AAPL", 150)
        d.srv.at(kst(23, 0), lambda: d.srv._end(d.groups()[0]["first"]["triggeredOrderId"]))
        d.go(kst(23)).daily()
        assert d.rule()["status"] == "suspended" and not d.live() and d.exposed() == 0
        d.settled()
    with Desk() as d:                                                   # 우리가 낸 LOC를 앱에서 취소했다
        d.save(stop=170.0, basis="close")
        d.srv.tick(kst(23, 5, 50), "AAPL", 168)
        d.go(kst(23)).daily()
        d.srv.at(kst(23, 22), lambda: d.srv._end(list(d.srv.orders)[-1]))
        d.go(kst(24)).daily()
        assert d.rule()["status"] == "suspended" and len(d.srv.orders) == 1 and "취소됨" in d.said()
        d.settled()


def test_other_things_the_user_keeps_in_the_app():
    with Desk() as d:                                                   # 매수 조건주문은 손절과 겹치지 않는다 → "두 번 팔릴 수 있습니다"라고 하지 않는다
        d.save(stop=170.0)
        d.srv.register({"symbol": "AAPL", "type": "SINGLE", "quantity": "5", "orderType": "LIMIT", "expireDate": "2027-02-01",
                        "first": {"orderSide": "BUY", "triggerPrice": "150.00", "orderPrice": "150.00"}}, foreign=True)
        d.go(kst(22, 22)).daily()
        assert d.guard()["status"] == "watching" and "앱에서 만든 조건주문" not in d.said()
        d.srv.app_guard("AAPL", 2, "160.00", "159.00")                  # 매도 조건주문은 알린다. 건드리지는 않는다
        d.go(kst(22, 22, 5)).daily()
        assert d.guard()["foreign"] == [{"qty": 2, "stop": 160.0, "tp": None}] and "앱에서 만든 조건주문(2주)" in d.said() and len(d.groups()) == 3
    with Desk() as d:                                                   # 앱에 걸어 둔 지정가 매도가 수량을 쥐고 있으면 손절이 발동해도 팔리지 않는다 → 미리 알린다
        d.srv.new_order("AAPL", "SELL", 10, "200.00", at=d.srv.t)
        d.save(stop=170.0)
        assert "앱에 걸어 둔 매도 주문 10주가 있습니다" in d.said()
        d.daily()
        assert d.said().count("앱에 걸어 둔 매도 주문") == 1
    for why in ("매수 대기", "거래 제한"):                                 # 매수 대기 주문이 있으면 토스가 매도를 거절한다(409). 그동안 손절이 스스로 꺼지지 않는다
        with Desk(held=(("005930", 30, 65000, 72000),)) as d:
            d.save("KR:005930", stop=68000, basis="close")
            d.srv.tick(kst(23, 15, 20), "005930", 67000)
            d.go(kst(23, 21)).daily()
            if why == "매수 대기":
                buy = d.go(kst(24, 9)).srv.new_order("005930", "BUY", 10, "60000", at=kst(24, 9))
            else:
                d.srv.script("POST", "/api/v1/orders", *[official("order_create", "422 stock-restricted")] * 99)
            d.srv.tick(kst(24, 9, 0, 5), "005930", *[66500] * 100)
            d.go(kst(24, 9, 1)).watch(60, every=60)
            assert d.rule(key="KR:005930")["status"] == "triggered" and not d.rule(key="KR:005930").get("retries") and d.said().count("주문 거부") == 1, why
            d.srv.scripts.clear()
            if why == "매수 대기":
                d.srv._end(buy)
            d.watch(10, every=60)
            assert last_order(d) == ("DAY", "MARKET", "30") and d.srv.pos["005930"] == 0
            d.go(kst(24)).daily()
            d.settled()


# ================================================================ 가격이 손절가를 지나는 바로 그 순간
def test_price_crosses_while_the_stop_is_being_registered():
    """단일 조건주문에는 방향 항목이 없다: 현재가를 확인하고 등록하는 사이 가격이 지나면 '오르면 매도'로 걸린다."""
    for lag in (0, 2):
        with Desk(now=kst(23, 0), order_lag=lag) as d:
            d.srv.script("POST", "/api/v1/conditional-orders", lambda s: (d.srv._tick("AAPL", 169.9), d.srv.handle(s))[1])
            d.save(stop=170.0, ok=False)
            assert not d.groups() and last_order(d) == ("DAY", "MARKET", "10") and d.srv.pos["AAPL"] == 0
            d.go(kst(23)).daily()
            assert rows(d)[0][3:] == (169.9, "손절")
            d.settled()


def test_order_is_born_while_we_are_cancelling():
    """조회와 삭제 사이에 발동해 매도 주문까지 만들어지면, 토스는 삭제를 받아 주고 그 주문은 남긴다(명세) → 찾아서 함께 거둔다."""
    for depth, sold in ((0, 0), (4, 4), (99, 10)):                      # 만들어진 매도 주문이 하나도/일부/다 체결된 순간
        for near, hit in ((170.5, 169.9), (199.0, 200.0)):              # 손절 쪽 / 익절 쪽
            with Desk(now=kst(23, 0)) as d:
                d.save(stop=170.0, tp=200.0)
                d.srv.tick(kst(23, 0, 1), "AAPL", near)
                d.go(kst(23, 0, 2)).srv.depth["AAPL"] = depth
                c = d.groups()[0]["conditionalOrderId"]
                d.srv.script("DELETE", f"/api/v1/conditional-orders/{c}", lambda s: (d.srv._tick("AAPL", hit), d.srv.handle(s))[1])
                r = d.save(stop=165.0, tp=210.0, ok=False)
                d.srv.depth.clear()
                assert d.srv.pos["AAPL"] == d.exposed() == 10 - sold, (depth, hit, r["protection"])      # 새 조건주문만 남는다
                assert shares_of(d.book()) == 10 - sold and sum(x[2] for x in rows(d)) == sold
                d.go(kst(23)).daily()
                d.settled()


# ================================================================ 10. 첫 실전 연결(docs/토스증권-연결-가이드.md의 순서대로)
def test_first_live_run_follows_the_guide():
    book = [{"ticker": "AAPL", "market": "US", "name": "애플", "shares": 2, "cost": 620.0, "stop": 550.0, "stop_basis": "close"},
            {"ticker": "005930", "market": "KR", "name": "삼성전자", "shares": 100, "cost": 65000, "stop": 60000, "stop_basis": "close"}]
    with Desk(now=kst(22, 20), disk=True, held=(("AAPL", 8, 155.0, 185.0), ("005930", 100, 65000, 72000)), book=book) as d:
        d.w.cfg.state_path.unlink()                                     # 실전 상태 파일이 아직 없다
        with contextlib.redirect_stdout(io.StringIO()) as out:          # 3. 연결 확인
            assert d.app(trader.main, ["broker-check"]) == 0
        assert "보유 종목: 2종목" in out.getvalue() and "미국 장 시간: 2026-12-22" in out.getvalue() and "⚠️" not in out.getvalue()
        assert d.app(S.status)["kill"]["on"] and not d.sell(qty=1)["ok"]                  # 4. 전체 정지로 시작
        assert d.daily()["ok"] and not acts(d)
        assert [(x["key"], x["kind"], x["factor"]) for x in d.app(S.sync_preview)["diffs"]] == [("US:AAPL", "split", 4.0)]
        d.app(S.sync_apply)
        assert (d.book()["shares"], d.book()["stop"]) == (8, 137.5)     # 분할된 종목은 손절가도 같은 비율로
        d.go(kst(22, 23, 40)).srv.hold("MSFT", 0, 0, 40.0, "시험종목")   # 5. 1주로 시험: 앱에서 1주를 산다
        d.srv.app_trade("MSFT", "BUY", 1)
        assert [x["kind"] for x in d.app(S.sync_apply)["applied"]] == ["new"]
        r = d.save("US:MSFT", stop=39.5)
        assert r["protection"]["status"] == "error" and not acts(d)     # 정지 중에는 저장만 된다
        assert d.app(S.set_kill, False)["ok"]                           # 화면의 [정지 해제]: 해제한 뒤 승인된 규칙을 같은 내용으로 다시 저장한다
        p = next(p for p in d.app(S.portfolio)["positions"] if p["key"] == "US:MSFT")
        r = d.app(S.save_bracket, p["key"], **{f: p[f] for f in ("stop", "stop_basis", "take_profit", "tp_basis", "tp_shares", "trail_atr_mult")}, stop_mode="auto", tp_mode="alert")
        assert r["ok"] and not r["armed"] and [spec(g)[2:] for g in d.groups("MSFT")] == [("1", "2027-06-20", "39.50", "37.52")]      # 앱 목록에 같은 가격
        d.save("US:MSFT", stop=39.3)
        assert d.live("MSFT") == [("39.30", "1")]                       # 바꾸면 앱에서도 바뀐다
        d.srv.tick(kst(22, 23, 50), "MSFT", 39.6, 39.3)
        d.go(kst(23, 0, 10)).app(S.run_daily)                           # "지금 점검"
        assert d.book("US:MSFT") is None and rows(d) == [("2026-12-22", "MSFT", 1, 39.3, "손절")] and "시험종목(MSFT) 손절 매도 체결 1주" in d.said()
        d.settled()
        d.srv.app_trade("MSFT", "BUY", 1)                               # 닿지 않은 경우: 지우면 앱에서도 사라진다
        d.app(S.sync_apply), d.save("US:MSFT", stop=38.0), d.app(S.disarm_rule, "US:MSFT")
        assert not d.groups("MSFT") and d.srv.pos == {"AAPL": 8, "005930": 100, "MSFT": 1}


if __name__ == "__main__":
    fast_io()
    run(globals(), "토스증권 + 실제 엔진")
