"""test_trading_*.py 공용: 임시 폴더, 가짜 시계·봉·브로커. 네트워크 없음."""
from __future__ import annotations

import json
import sys
import tempfile
import traceback
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

from screener.broker import base as B  # noqa: E402
from screener.broker.paper import PaperBroker, toss_caps  # noqa: E402
from screener.trading import market_hours as mh  # noqa: E402
from screener.trading.bars import StaticBars  # noqa: E402
from screener.trading.config import load_config  # noqa: E402
from screener.trading.engine import Engine  # noqa: E402
from screener.trading.store import Store, read_json  # noqa: E402

KEYS = {"TOSS_CLIENT_ID": "FAKEKEY123456", "TOSS_CLIENT_SECRET": "FAKESECRET123456"}


def utc(*a) -> datetime:
    return datetime(*a, tzinfo=timezone.utc)


class Clock:
    def __init__(self, now: datetime):
        self.now = now

    def __call__(self):
        return self.now

    def sleep(self, sec):
        self.now += timedelta(seconds=sec)


class Quotes:
    """PaperBroker용 시세. prices[key] = 가격."""

    def __init__(self, clock):
        self.clock, self.prices, self.age, self.delayed = clock, {}, 0, True

    def get(self, market, ticker, now):
        p = self.prices.get(f"{market}:{ticker}")
        return None if p is None else B.Quote(market, ticker, p, now - timedelta(seconds=self.age), delayed=self.delayed)


ALL = {"KR": True, "US": True}


class FakeBroker(B.Broker):
    """증권사 흉내. 체결은 테스트가 fill()로 만든다."""
    name = "fake"

    def __init__(self, clock, mode="live"):
        self.clock, self.mode = clock, mode
        self.caps = B.Capabilities(market_order=ALL, next_open_market={}, next_open_limit=ALL, realtime_quote=ALL, sellable_qty=True)
        self.orders, self.fills, self.positions, self.quotes = {}, [], {}, {}
        self.cash = {"KRW": 1e7, "USD": 1e5}
        self.sent, self.cancels = [], []
        self.avg = {}               # 증권사 평단(World가 장부 평단으로 채운다)
        self.next = None            # 다음 place_order의 동작: "timeout" | "timeout_accepted" | "reject" | Exception
        self.cancel_mode = "ok"     # ok | fail | stuck | filled
        self.positions_error = False
        self.protect_next = []      # place_protect의 다음 동작들: ("reject", 사유) | "timeout" | "timeout_accepted"

    def capabilities(self): return self.caps
    def ping(self): return True, "fake"

    def get_quote(self, m, t):
        p = self.quotes.get(f"{m}:{t}")
        if p is None:
            raise B.BrokerError("시세 없음")
        return p if isinstance(p, B.Quote) else B.Quote(m, t, p, self.clock())

    def _locked(self, key):
        return sum(o["qty"] - o["filled"] for o in self.orders.values()
                   if o["status"] in B.WORKING and o["req"].side == "sell" and o["req"].order_type != B.TYPE_PROTECT and f"{o['req'].market}:{o['req'].ticker}" == key)

    def get_positions(self):
        if self.positions_error:
            raise B.BrokerError("잔고 조회 실패")
        return [B.BrokerPosition(*k.split(":"), q, self.avg.get(k, 10.0), max(0, q - self._locked(k))) for k, q in self.positions.items() if q]

    def get_cash(self): return dict(self.cash)

    def _accept(self, req):
        oid = f"F{len(self.orders) + 1}"
        self.orders[oid] = {"req": req, "qty": req.qty, "filled": 0, "avg": None, "status": B.ST_NEW, "at": self.clock()}
        return oid

    def place_order(self, req):
        self.sent.append(req)
        mode, self.next = self.next, None
        if isinstance(mode, Exception):
            raise mode
        if mode == "timeout":
            return B.OrderAck(B.ST_UNKNOWN, message="타임아웃")
        if mode == "timeout_accepted":
            self._accept(req)
            raise B.BrokerError("타임아웃", unknown_outcome=True)
        if mode == "reject":
            return B.OrderAck(B.ST_REJECTED, message="증거금 부족")
        return B.OrderAck(B.ST_NEW, self._accept(req))

    def fill(self, oid, qty=None, price=10.0):
        o = self.orders[oid]
        q = qty or o["qty"] - o["filled"]
        o["avg"] = ((o["avg"] or 0) * o["filled"] + price * q) / (o["filled"] + q)
        o["filled"] += q
        o["filled_at"] = self.clock()
        o["status"] = B.ST_FILLED if o["filled"] == o["qty"] else B.ST_PARTIAL
        k = f"{o['req'].market}:{o['req'].ticker}"
        self.positions[k] = self.positions.get(k, 0) + (q if o["req"].side == "buy" else -q)
        self.fills.append(B.Fill(oid, o["req"].market, o["req"].ticker, o["req"].side, q, price, self.clock(),
                                 mh.local_date(o["req"].market, self.clock())))

    def expire(self, oid): self.orders[oid]["status"] = B.ST_EXPIRED

    def cancel_order(self, oid):
        self.cancels.append(oid)
        if self.cancel_mode == "fail":
            raise B.BrokerError("취소 실패")
        if self.cancel_mode == "stuck":
            return B.OrderAck(B.ST_NEW, oid)
        if self.cancel_mode == "filled":
            self.fill(oid)
            return B.OrderAck(B.ST_REJECTED, oid, "이미 체결")
        self.orders[oid]["status"] = B.ST_CANCELLED
        return B.OrderAck(B.ST_CANCELLED, oid)

    # ---- 서버 보호주문 ----
    @property
    def protects_sent(self): return [r for r in self.sent if r.order_type == B.TYPE_PROTECT]

    @property
    def sells_sent(self): return [r for r in self.sent if r.order_type != B.TYPE_PROTECT]

    def place_protect(self, req):
        req.validate()
        self.sent.append(req)
        mode = self.protect_next.pop(0) if self.protect_next else None
        if isinstance(mode, tuple):
            return B.OrderAck(B.ST_REJECTED, message=mode[2] if len(mode) > 2 else mode[1], reason=mode[1])
        if mode == "timeout":
            raise B.BrokerError("타임아웃", unknown_outcome=True)
        oid = self._accept(req)
        if mode == "timeout_accepted":
            raise B.BrokerError("타임아웃", unknown_outcome=True)
        return B.OrderAck(B.ST_NEW, oid)

    def app_protect(self, key, qty, stop):
        """사용자가 증권사 앱에서 직접 건 조건주문."""
        m, t = key.split(":")
        return self._accept(B.ProtectRequest(m, t, qty, date(2027, 6, 1), stop, stop))

    def fire(self, oid, leg, qty=None, price=10.0, end=None):
        """감시 가격 도달 → 자식 매도 주문. qty만큼 체결하고, end면 그 상태로 끝낸다."""
        self.orders[oid]["leg"] = leg
        if qty != 0:
            self.fill(oid, qty, price)
        if end:
            self.orders[oid]["status"] = end

    def live_protects(self): return [self.orders[s.order_id]["req"] for s in self.list_protects()]

    def list_protects(self):
        return [self._state(i) for i, o in self.orders.items() if o["status"] in B.WORKING and o["req"].order_type == B.TYPE_PROTECT]

    def _state(self, oid):
        o, r = self.orders[oid], self.orders[oid]["req"]
        return B.OrderState(oid, r.market, r.ticker, r.side, o["qty"], o["filled"], o["avg"], o["status"], r.order_type,
                            r.limit_price, o["at"], o.get("filled_at"), leg=o.get("leg", ""),
                            child_order_id=f"{oid}-C" if o.get("leg") else "",
                            stop_trigger=getattr(r, "stop_trigger", None), tp_trigger=getattr(r, "tp_trigger", None))

    def get_order(self, oid): return self._state(oid) if oid in self.orders else None

    def list_open_orders(self):
        return [self._state(i) for i, o in self.orders.items() if o["status"] in B.WORKING and o["req"].order_type != B.TYPE_PROTECT]

    def list_fills(self, since): return [f for f in self.fills if f.trade_date >= since]


def trading_days(market, start: date, n: int) -> list[date]:
    out, d = [], start
    while len(out) < n:
        if mh.is_trading_day(market, d):
            out.append(d)
        d += timedelta(days=1)
    return out


class World:
    """한 시나리오의 무대. now 기본 = 2026-12-22 21:00 KST(미국장 개장 전, 12/21 봉까지 완료)."""

    def __init__(self, mode="live", now=utc(2026, 12, 22, 12, 0), holdings=None, toss=False, **env):
        self.tmp = tempfile.TemporaryDirectory(prefix="trading-test-")
        self.dir = Path(self.tmp.name)
        self.clock = Clock(now)
        e = {"TRADING_DATA_DIR": str(self.dir), "TRADING_SECRET_DIR": str(self.dir / "secret"), "TRADING_MODE": mode,
             "TRADING_LIVE_ACK": "REAL-MONEY", **KEYS, **env}
        self.cfg = load_config(e, ROOT)
        if mode == "mock":      # 토스는 모의 서버가 없어 mock이 설정 오류다 — 장부 분리 로직만 시험하려고 오류를 걷어낸다
            self.cfg = replace(self.cfg, errors=())
        assert self.cfg.ok, self.cfg.errors
        self.bars = StaticBars()
        self.msgs = []
        self.store = Store(self.cfg)
        if holdings is None:
            holdings = [self.h()]
        self.write_book(holdings)
        if mode == "live":       # 실전 첫 실행은 킬 스위치가 켜진 채 시작한다(전용 테스트가 확인) — 여기서는 해제된 상태에서 출발
            with self.store.edit_state() as st:
                st["kill"] = {"on": False, "reason": "", "at": None}
        if mode == "paper":
            self.quotes = Quotes(self.clock)
            self.broker = PaperBroker(self.cfg.paper_broker_path, self.quotes, self.clock,
                                      lambda: self.store.read_book().holdings, {"KRW": 1e7, "USD": 1e5},
                                      profile="toss" if toss else None)
        else:
            self.broker = FakeBroker(self.clock, mode)
            if toss:
                self.broker.caps = toss_caps()
            self.broker.positions = {f"{h['market']}:{h['ticker']}": h["shares"] for h in holdings}
            self.broker.avg = {f"{h['market']}:{h['ticker']}": h.get("cost") or 10.0 for h in holdings}

    @staticmethod
    def h(ticker="U", market="US", **kw):
        return {"ticker": ticker, "market": market, "name": kw.pop("name", "유니티"), "shares": 40, "cost": 20.0,
                "stop": 39.5, "stop_basis": "close", "stop_mode": "auto", **kw}

    def write_book(self, holdings):
        self.cfg.book_path.write_text(json.dumps({"_note": "메모", "holdings": holdings, "watch": [{"ticker": "NVO"}]},
                                                 ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    def set_bars(self, key="US:U", closes=None, end=date(2026, 12, 21), rows=None):
        """closes = 끝 날짜까지의 종가 목록(고저 ±1%). rows면 그대로."""
        if rows is None:
            m = key[:2]
            days = [d for d in trading_days(m, end - timedelta(days=len(closes) * 2 + 20), len(closes) * 2 + 20) if d <= end][-len(closes):]
            rows = [(d, c, c * 1.01, c * 0.99, c) for d, c in zip(days, closes)]
        self.bars.rows[key] = rows

    def add_bar(self, d, o, h, lo, c, key="US:U"):
        self.bars.rows[key].append((d, o, h, lo, c))

    def eng(self, broker=None, notifier=True):
        return Engine(self.cfg, broker or self.broker, bars=self.bars, clock=self.clock,
                      notifier=(lambda t: self.msgs.append(t) or True) if notifier else None, sleep=self.clock.sleep)

    def daily(self, **k):
        r = self.eng().run_daily(**k)
        assert r["ok"], r["errors"]
        return r

    def arm(self, kind="stop", key="US:U", **k):
        return self.eng().arm(key, kind, **k)

    def rule(self, kind="stop", key="US:U"):
        return self.store.rule(key, kind)

    def book(self, key="US:U"):
        return self.store.read_book().find(key)

    def ledger(self):
        return (read_json(self.cfg.ledger_path, {"trades": []}))["trades"]

    def orders(self):
        return list(self.eng().journal.orders().values())

    def next_day(self, d, hour=12):
        """그 날짜 21:00 KST로 이동."""
        self.clock.now = utc(d.year, d.month, d.day, hour)


def run(ns: dict, title: str) -> None:
    """모듈의 test_* 함수를 전부 실행하고, 하나라도 실패하면 종료 코드 1."""
    tests = [(k, v) for k, v in ns.items() if k.startswith("test_") and callable(v)]
    bad = 0
    for name, fn in tests:
        try:
            fn()
        except Exception:
            bad += 1
            print(f"❌ {name}")
            traceback.print_exc()
    if bad:
        print(f"❌ {title}: {bad}/{len(tests)}건 실패")
        sys.exit(1)
    print(f"✅ {title} 통과 ({len(tests)})")


def raises(exc, fn, *a, **k):
    try:
        fn(*a, **k)
    except exc as e:
        return e
    raise AssertionError(f"{exc.__name__} 예상")
