"""PaperBroker — 결정적 시뮬레이션(난수 없음, 시계는 주입).

상태는 ``paper_broker.json`` 한 파일. 포지션은 장부를 복제하고, 이후 사용자가 장부 수량을 바꾸면
그 **차이만큼** 따라간다. 페이퍼 체결은 이 파일에만 남고 실장부는 바꾸지 않는다.

체결 규칙(매도 기준, 매수는 대칭)
- now 시장가: 현재가 전량 체결. 장이 닫혀 있으면 거부.
- now 지정가 L: 현재가 ≥ L이면 현재가 체결, 아니면 그 세션 동안 대기.
- next_open 시장가: 다음 세션 시가. 대기 지정가: 시가 ≥ L이면 시가, 고가 ≥ L이면 L, 아니면 만료.
profile="toss"(§10.8): 토스증권의 능력표를 흉내 낸다 — 다음 시초 시장가 없음, 시초 지정가·종가 단일가(LOC)는 US만,
서버 보호주문(손절·익절·OCO)은 두 시장 모두. 보호주문도 완료된 일봉으로 판정한다(같은 봉에서 둘 다 닿으면 손절).
장중에 등록한 보호주문은 그날 봉의 고가·저가가 등록 전일 수 있어 **종가만** 본다.
한계: 장중에 낸 대기 지정가는 일봉으로 사후 판정하므로 주문 전의 고가로 체결될 수 있다(가격은 L로 제한).
전량 체결만 있다(부분체결 없음). 수수료·세금·환전은 반영하지 않는다.
"""
from __future__ import annotations

import contextlib
from dataclasses import replace
from datetime import date, datetime
from pathlib import Path
from typing import Callable, Optional

from screener.trading import market_hours as mh
from screener.trading import ticks
from screener.trading.store import StoreError, file_lock, holding_key, norm_qty, read_json, shares_of, write_json

from . import base as B


_US_ONLY = {"KR": False, "US": True}
_BOTH = {m: True for m in B.MARKETS}
_TOSS_CAPS = B.Capabilities(market_order=_BOTH, next_open_market={m: False for m in B.MARKETS}, next_open_limit=_US_ONLY, next_open_immediate=_US_ONLY,
                            close_auction_limit=_US_ONLY, server_protect=_BOTH,
                            protect_stop_market={"KR": True, "US": False}, sellable_qty=True)


def toss_caps() -> B.Capabilities:
    """어댑터가 내보내는 능력표가 정본. 어댑터 파일이 없으면 같은 값의 사본."""
    try:
        from .toss import TOSS_CAPS

        return TOSS_CAPS
    except ImportError:
        return _TOSS_CAPS


class PaperBroker(B.Broker):
    name = "paper"
    mode = "paper"

    def __init__(self, path: Path, quotes, clock: Callable[[], datetime],
                 book_reader: Optional[Callable[[], list]] = None,
                 initial_cash: Optional[dict] = None, lock_timeout: float = 10.0, profile: Optional[str] = None):
        if profile not in (None, "toss"):
            raise B.BrokerError(f"페이퍼가 흉내 낼 수 없는 증권사입니다: {profile!r}", code="CONFIG")
        self.profile = profile
        self.path = Path(path)
        self.quotes = quotes                # .get(market, ticker, now) -> Quote | None
        self.clock = clock
        self.book_reader = book_reader      # () -> holdings 목록
        self.initial_cash = initial_cash or {}
        self.lock_timeout = lock_timeout

    # ---- 상태 파일 ----
    def _load(self) -> dict:
        try:
            st = read_json(self.path, None)
        except StoreError as e:
            raise B.BrokerError(str(e)) from e
        if st is None:
            st = {"version": 1, "cash": {"KRW": float(self.initial_cash.get("KRW") or 0),
                                         "USD": float(self.initial_cash.get("USD") or 0)},
                  "positions": {}, "book_seen": {}, "orders": {}, "fills": [], "seq": 0}
        if self.book_reader is not None:
            self._follow_book(st)
        return st

    def _follow_book(self, st: dict) -> None:
        seen, pos, now_keys = st["book_seen"], st["positions"], set()
        for h in self.book_reader():
            if not isinstance(h, dict):
                continue
            key = holding_key(h)
            qty = shares_of(h)
            try:
                cost = float(h.get("cost") or 0)
            except (TypeError, ValueError):
                continue
            if qty <= 0 or key in now_keys:
                continue
            now_keys.add(key)
            delta = norm_qty(qty - seen.get(key, 0))
            if delta:
                p = pos.setdefault(key, {"qty": 0, "avg": cost, "name": h.get("name", "")})
                p["qty"] = max(0, norm_qty(p["qty"] + delta))
                p["avg"] = cost or p["avg"]
                seen[key] = qty
        for key in [k for k in seen if k not in now_keys]:      # 장부에서 사라짐
            p = pos.get(key)
            if p:
                p["qty"] = max(0, norm_qty(p["qty"] - seen[key]))
            del seen[key]
        for key in [k for k, p in pos.items() if p["qty"] <= 0 and k not in seen]:
            del pos[key]

    @contextlib.contextmanager
    def _tx(self):
        """잠금 안에서 한 트랜잭션. 파일 오류는 '접수되지 않음'이 확실하므로 BrokerError(결과 확정)로 바꾼다."""
        try:
            with file_lock(self.path.with_name(self.path.name + ".lock"), self.lock_timeout):
                yield
        except StoreError as e:
            raise B.BrokerError(str(e)) from e

    def reset_position(self, key: str, qty: float, avg: float) -> None:
        """규칙을 다시 승인할 때: 이전 리허설에서 판 수량을 장부 기준으로 되돌린다."""
        with self._tx():
            st = self._load()
            p = st["positions"].setdefault(key, {"qty": 0, "avg": avg, "name": ""})
            p["qty"], p["avg"] = norm_qty(qty), float(avg or 0)
            write_json(self.path, st)

    # ---- 포트 ----
    def capabilities(self) -> B.Capabilities:
        notes = ("내부 시뮬레이션 — 실제 주문이 나가지 않습니다",)
        slow = {m: False for m in B.MARKETS}
        if self.profile == "toss":
            return replace(toss_caps(), realtime_quote=slow, notes=notes)
        return B.Capabilities(market_order=_BOTH, next_open_market=_BOTH, next_open_limit=_BOTH,
                              realtime_quote=slow, sellable_qty=True, notes=notes)

    def ping(self) -> tuple[bool, str]:
        try:
            self._load()
            return True, "내부 시뮬레이션(실제 주문 없음)"
        except B.BrokerError as e:
            return False, str(e)

    def get_quote(self, market: str, ticker: str) -> B.Quote:
        q = self.quotes.get(market, ticker, self.clock())
        if q is None:
            raise B.BrokerError(f"{market}:{ticker} 시세를 조회할 수 없습니다", retryable=True)
        return q

    @staticmethod
    def _locked(st: dict, key: str) -> int:
        """걸린 매도 주문이 묶은 수량. 보호주문은 발동 전까지 수량을 묶지 않는다."""
        return sum(o["qty"] for o in st["orders"].values()
                   if o["status"] in B.WORKING and o["order_type"] != B.TYPE_PROTECT and o["side"] == B.SIDE_SELL and f"{o['market']}:{o['ticker']}" == key)

    def get_positions(self) -> list[B.BrokerPosition]:
        with self._tx():
            st = self._load()
        out = []
        for key, p in st["positions"].items():
            if p["qty"] > 0:
                m, t = key.split(":", 1)
                out.append(B.BrokerPosition(m, t, p["qty"], p["avg"], max(0, p["qty"] - self._locked(st, key)),
                                            p.get("name", "")))
        return out

    def get_cash(self) -> dict:
        with self._tx():
            return dict(self._load()["cash"])

    def _reject(self, msg: str, reason: str = "") -> B.OrderAck:
        return B.OrderAck(B.ST_REJECTED, message=msg, code="PAPER", reason=reason)

    @staticmethod
    def _validate(req) -> None:
        """base.OrderRequest.validate()는 when="close"를 모른다 — 나머지 항목은 그대로 검사한다."""
        (replace(req, when=B.WHEN_NEXT_OPEN) if req.when == B.WHEN_CLOSE else req).validate()

    def place_order(self, req: B.OrderRequest) -> B.OrderAck:
        try:
            self._validate(req)
        except ValueError as e:
            return self._reject(str(e))
        if req.when != B.WHEN_NOW:
            what = "close_auction_limit" if req.when == B.WHEN_CLOSE else \
                "next_open_market" if req.order_type == B.TYPE_MARKET else "next_open_limit"
            if not self.capabilities().can(what, req.market) or (req.when == B.WHEN_CLOSE and req.order_type != B.TYPE_LIMIT):
                return self._reject("이 시장에서 지원하지 않는 예약 주문", B.REJ_SESSION)
        if req.order_type == B.TYPE_LIMIT and not ticks.is_valid(req.market, req.limit_price):
            return self._reject("호가단위에 맞지 않는 가격")
        now = self.clock()
        quote = None
        if req.when == B.WHEN_NOW:
            ses = mh.current_session(req.market, now)
            if ses is None:
                return self._reject("정규장이 닫혀 있어 즉시 주문을 낼 수 없음")
            quote = self.get_quote(req.market, req.ticker)
        elif req.when == B.WHEN_CLOSE:
            ses = mh.current_session(req.market, now) or mh.next_session(req.market, now)
        else:
            ses = mh.next_session(req.market, now)
        with self._tx():
            st = self._load()
            key = f"{req.market}:{req.ticker}"
            if req.side == B.SIDE_SELL:
                avail = st["positions"].get(key, {}).get("qty", 0) - self._locked(st, key)
                if req.qty > avail:
                    return self._reject(f"매도 가능 수량 {max(0, avail)}주 < 주문 {req.qty}주")
            else:
                px = req.limit_price or (quote.price if quote else self.get_quote(req.market, req.ticker).price)
                if px * req.qty > st["cash"]["KRW" if req.market == "KR" else "USD"]:
                    return self._reject("가상 현금 부족")
            st["seq"] += 1
            oid = f"P{st['seq']:06d}"
            o = {"id": oid, "market": req.market, "ticker": req.ticker, "side": req.side, "qty": req.qty,
                 "order_type": req.order_type, "limit_price": req.limit_price, "when": req.when,
                 "session": ses.date.isoformat(), "status": B.ST_NEW, "filled_qty": 0, "avg_fill_price": None,
                 "submitted_at": now.isoformat(), "updated_at": now.isoformat(), "client_key": req.client_key}
            st["orders"][oid] = o
            if quote is not None and (req.order_type == B.TYPE_MARKET or self._marketable(o, quote.price)):
                self._fill(st, o, quote.price, now, ses.date)
            write_json(self.path, st)
            return B.OrderAck(o["status"], oid, "페이퍼 체결" if o["status"] == B.ST_FILLED else "페이퍼 접수")

    @staticmethod
    def _marketable(o: dict, price: float) -> bool:
        return price >= o["limit_price"] if o["side"] == B.SIDE_SELL else price <= o["limit_price"]

    @staticmethod
    def _fill(st: dict, o: dict, price: float, ts: datetime, trade_date: date) -> None:
        key, cur = f"{o['market']}:{o['ticker']}", "KRW" if o["market"] == "KR" else "USD"
        p = st["positions"].setdefault(key, {"qty": 0, "avg": 0.0, "name": ""})
        qty = o["qty"]
        if o["side"] == B.SIDE_SELL:
            p["qty"] = max(0, norm_qty(p["qty"] - qty))
            st["cash"][cur] += price * qty
        else:
            p["avg"] = (p["avg"] * p["qty"] + price * qty) / (p["qty"] + qty)
            p["qty"] += qty
            st["cash"][cur] -= price * qty
        o.update(status=B.ST_FILLED, filled_qty=qty, avg_fill_price=price, updated_at=ts.isoformat())
        st["fills"].append({"order_id": o["id"], "market": o["market"], "ticker": o["ticker"], "side": o["side"],
                            "qty": qty, "price": price, "ts": ts.isoformat(), "trade_date": trade_date.isoformat()})

    def process(self, series: dict) -> int:
        """완료된 봉({key: BarSeries})으로 대기 주문을 전진시킨다. 바뀐 주문 수를 돌려준다. 멱등."""
        now, n = self.clock(), 0
        with self._tx():
            st = self._load()
            for o in st["orders"].values():
                if o["status"] not in B.WORKING:
                    continue
                if o["order_type"] == B.TYPE_PROTECT:
                    n += self._process_protect(st, o, series.get(f"{o['market']}:{o['ticker']}"), now)
                    continue
                s = series.get(f"{o['market']}:{o['ticker']}")
                d = date.fromisoformat(o["session"])
                if s is None or not s.bars or s.bars[-1].date < d:
                    continue                    # 그 세션 봉이 아직 없다
                bar = s.on(d)
                px = self._bar_fill(o, bar) if bar else None    # 봉이 없으면 그날 거래가 없었다 → 만료
                n += 1
                if px is not None:
                    self._fill(st, o, px, mh.close_time(o["market"], d), d)
                else:
                    o.update(status=B.ST_EXPIRED, updated_at=now.isoformat())
            write_json(self.path, st)
        return n

    @staticmethod
    def _bar_fill(o: dict, bar) -> Optional[float]:
        if o["when"] == B.WHEN_CLOSE:           # LOC: 종가 단일가
            ok = bar.close >= o["limit_price"] if o["side"] == B.SIDE_SELL else bar.close <= o["limit_price"]
            return bar.close if ok else None
        if o["order_type"] == B.TYPE_MARKET:
            return bar.open
        lim, at_open = o["limit_price"], o["when"] == B.WHEN_NEXT_OPEN
        if o["side"] == B.SIDE_SELL:
            return bar.open if at_open and bar.open >= lim else lim if bar.high >= lim else None
        return bar.open if at_open and bar.open <= lim else lim if bar.low <= lim else None

    # ---- 서버 보호주문(토스 조건주문 흉내) ----
    def place_protect(self, req: B.ProtectRequest) -> B.OrderAck:
        caps = self.capabilities()
        if not caps.can("server_protect", req.market):
            raise B.NotSupported("페이퍼: 서버 보호주문을 지원하지 않습니다")
        try:
            req.validate()
        except ValueError as e:
            return self._reject(str(e))
        for p in (req.stop_trigger, req.stop_limit, req.tp_trigger, req.tp_limit):
            if p is not None and not ticks.is_valid(req.market, p):
                return self._reject("호가단위에 맞지 않는 가격")
        if req.stop_trigger is not None and req.stop_limit is None and not caps.can("protect_stop_market", req.market):
            return self._reject("이 시장의 손절 조건주문은 지정가만 가능")
        now = self.clock()
        if req.expires < mh.local_date(req.market, now):
            return self._reject("만료일이 지났음")
        q = self.quotes.get(req.market, req.ticker, now)
        if q is not None and ((req.stop_trigger is not None and q.price <= req.stop_trigger)
                              or (req.tp_trigger is not None and q.price >= req.tp_trigger)):
            return self._reject("이미 감시 가격을 충족함", B.REJ_ALREADY_MET)
        key = f"{req.market}:{req.ticker}"
        with self._tx():
            st = self._load()
            have = st["positions"].get(key, {}).get("qty", 0)
            if req.qty > have:
                return self._reject(f"보유 수량 {have}주 < 주문 {req.qty}주")
            if req.is_oco and any(o["status"] in B.WORKING and o["order_type"] == B.TYPE_PROTECT and o.get("tp_trigger")
                                  and o.get("stop_trigger") and f"{o['market']}:{o['ticker']}" == key
                                  for o in st["orders"].values()):
                return self._reject("이 종목에 이미 OCO 조건주문이 있음", B.REJ_DUPLICATE)
            st["seq"] += 1
            oid = f"P{st['seq']:06d}"
            st["orders"][oid] = {
                "id": oid, "market": req.market, "ticker": req.ticker, "side": B.SIDE_SELL, "qty": req.qty,
                "order_type": B.TYPE_PROTECT, "limit_price": None, "when": "server", "status": B.ST_NEW, "filled_qty": 0,
                "avg_fill_price": None, "submitted_at": now.isoformat(), "updated_at": now.isoformat(),
                "client_key": req.client_key, "expires": req.expires.isoformat(), "stop_trigger": req.stop_trigger,
                "stop_limit": req.stop_limit, "tp_trigger": req.tp_trigger, "tp_limit": req.tp_limit, "leg": "", "last_bar": ""}
            write_json(self.path, st)
        return B.OrderAck(B.ST_NEW, oid, "페이퍼 보호주문 감시 시작")

    @staticmethod
    def _protect_path(o: dict, op: float, hi: float, lo: float) -> tuple[str, Optional[float]]:
        """한 봉에서 (발동한 쪽, 체결가). 체결 못 하면 체결가 None, 발동 안 했으면 ("", None)."""
        s, t = o["stop_trigger"], o["tp_trigger"]
        if o["leg"] == B.LEG_STOP or (s is not None and lo <= s):
            fire = min(op, s)
            lim = o["stop_limit"]
            if lim is None or fire >= lim:
                return B.LEG_STOP, fire
            return B.LEG_STOP, lim if hi >= lim else None
        if t is not None and hi >= t:
            return B.LEG_TP, max(op, t)
        return "", None

    def _settle_protect(self, st: dict, o: dict, leg: str, price: float, ts: datetime, d: date) -> None:
        have = st["positions"].get(f"{o['market']}:{o['ticker']}", {}).get("qty", 0)
        o.update(leg=leg, child_order_id=o["id"] + "-C")
        if have < o["qty"]:         # 그 사이 다른 주문이 팔았다 — 없는 주식은 팔리지 않는다
            o.update(status=B.ST_REJECTED, updated_at=ts.isoformat())
        else:
            self._fill(st, o, price, ts, d)

    def _process_protect(self, st: dict, o: dict, s, now: datetime) -> int:
        if s is None or not s.bars:
            return 0
        placed, mk = datetime.fromisoformat(o["submitted_at"]), o["market"]
        for bar in s.bars:
            end = mh.close_time(mk, bar.date)
            if end <= placed or bar.date.isoformat() <= o["last_bar"]:
                continue
            if bar.date.isoformat() > o["expires"]:
                break
            ses = mh.session_for(mk, bar.date)
            whole = ses is None or ses.open >= placed
            leg, px = self._protect_path(o, bar.open, bar.high, bar.low) if whole or o["leg"] else \
                self._protect_path(o, bar.close, bar.close, bar.close)
            o["last_bar"] = bar.date.isoformat()
            if leg and px is not None:
                self._settle_protect(st, o, leg, px, end, bar.date)
                return 1
            if leg:                 # 발동했지만 지정가에 못 미쳐 그날로 만료
                o.update(status=B.ST_EXPIRED, leg=leg, child_order_id=o["id"] + "-C", updated_at=end.isoformat())
                return 1
        if s.bars[-1].date.isoformat() >= o["expires"]:
            o.update(status=B.ST_EXPIRED, updated_at=now.isoformat())
            return 1
        return 0

    def list_protects(self) -> list[B.OrderState]:
        with self._tx():
            st = self._load()
        return [self._state(o) for o in st["orders"].values()
                if o["status"] in B.WORKING and o["order_type"] == B.TYPE_PROTECT]

    def on_quote(self, q: B.Quote) -> int:
        """감시 중 현재가로 오늘 세션의 대기 지정가를 체결한다(체결가 = 지정가)."""
        now, n = self.clock(), 0
        ses = mh.current_session(q.market, now)
        if ses is None:
            return 0
        with self._tx():
            st = self._load()
            for o in st["orders"].values():
                if (o["status"] in B.WORKING and o["order_type"] == B.TYPE_PROTECT and o["market"] == q.market
                        and o["ticker"] == q.ticker):
                    leg, px = self._protect_path(o, q.price, q.price, q.price)
                    if leg and px is not None:
                        self._settle_protect(st, o, leg, px, now, ses.date)
                        n += 1
                    elif leg and not o["leg"]:
                        o.update(leg=leg, child_order_id=o["id"] + "-C", updated_at=now.isoformat())
                        n += 1
                elif (o["status"] in B.WORKING and o["order_type"] == B.TYPE_LIMIT and o["when"] != B.WHEN_CLOSE and o["market"] == q.market
                        and o["ticker"] == q.ticker and o["session"] == ses.date.isoformat()
                        and self._marketable(o, q.price)):
                    self._fill(st, o, o["limit_price"], now, ses.date)
                    n += 1
            if n:
                write_json(self.path, st)
        return n

    def cancel_order(self, order_id: str) -> B.OrderAck:
        with self._tx():
            st = self._load()
            o = st["orders"].get(order_id)
            if o is None:
                return self._reject("주문을 찾을 수 없음")
            if o["status"] not in B.WORKING:
                return self._reject(f"이미 끝난 주문({o['status']})")
            o.update(status=B.ST_CANCELLED, updated_at=self.clock().isoformat())
            write_json(self.path, st)
        return B.OrderAck(B.ST_CANCELLED, order_id, "페이퍼 취소")

    @staticmethod
    def _state(o: dict) -> B.OrderState:
        return B.OrderState(o["id"], o["market"], o["ticker"], o["side"], o["qty"], o["filled_qty"],
                            o["avg_fill_price"], o["status"], o["order_type"], o["limit_price"],
                            datetime.fromisoformat(o["submitted_at"]), datetime.fromisoformat(o["updated_at"]),
                            leg=o.get("leg", ""), child_order_id=o.get("child_order_id", ""),
                            stop_trigger=o.get("stop_trigger"), tp_trigger=o.get("tp_trigger"))

    def get_order(self, order_id: str) -> Optional[B.OrderState]:
        with self._tx():
            o = self._load()["orders"].get(order_id)
        return self._state(o) if o else None

    def list_open_orders(self) -> list[B.OrderState]:
        with self._tx():
            st = self._load()
        return [self._state(o) for o in st["orders"].values()
                if o["status"] in B.WORKING and o["order_type"] != B.TYPE_PROTECT]

    def list_fills(self, since: date) -> list[B.Fill]:
        with self._tx():
            st = self._load()
        return [B.Fill(f["order_id"], f["market"], f["ticker"], f["side"], f["qty"], f["price"],
                       datetime.fromisoformat(f["ts"]), date.fromisoformat(f["trade_date"]))
                for f in st["fills"] if f["trade_date"] >= since.isoformat()]
