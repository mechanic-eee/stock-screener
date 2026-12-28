"""토스증권 어댑터 — 네트워크 0.  python tests/test_broker_toss.py

requests의 전송 계층만 가짜 서버(FakeToss)로 바꾸고, 실제로 나가려던 요청(PreparedRequest)을 그대로 검사한다.
주문서는 공식 명세(v1.2.32)에서 발췌한 스키마로, 응답은 공식 예시로 만든다. 계좌번호·보유 내역은 모두 공식 예시 값이다.
"""
import contextlib
import copy
import io
import json
import logging
import os
import re
import ssl
import subprocess
import sys
import tempfile
import threading
import time
from collections import namedtuple
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_DOWN, Decimal
from pathlib import Path
from urllib.parse import parse_qsl, unquote, urlsplit

import requests
from requests.adapters import BaseAdapter
from requests.structures import CaseInsensitiveDict
from urllib3 import exceptions as u3

from _trading_helpers import KEYS, ROOT, B, Clock, World, load_config, raises, run, utc
from screener.broker import get_broker, toss as T, toss_http as H
from screener.trading import guards as G
from screener.trading import market_hours as mh

FX = json.loads((Path(__file__).resolve().parent / "fixtures" / "toss" / "openapi-1.2.32.json").read_text(encoding="utf-8"))
CLIENT, SECRET, ACCOUNT_NO = "example-client-id", "example-client-secret", "12345678901"      # 계좌번호는 공식 예시 값
KST = mh.TZ["KR"]
EVENING = utc(2026, 12, 22, 12)         # 화 21:00 KST — 미국 프리마켓, 국내장 마감
US_OPEN, KR_OPEN = utc(2026, 12, 22, 15), utc(2026, 12, 22, 1)
Sent = namedtuple("Sent", "method path query headers body raw timeout at")
x = requests.exceptions
TIMEOUT, RESET = x.ReadTimeout("read"), x.ConnectionError(u3.ProtocolError("Connection aborted.", ConnectionResetError(104, "reset")))
NO_ROUTE = x.ConnectionError(u3.MaxRetryError(None, "/x", u3.NewConnectionError(None, "refused")))


def err(status, code, message="서버 문구", **data):
    return status, {"error": {"requestId": "01HXYZABCDEFG123456789", "code": code, "message": message, **({"data": data} if data else {})}}


def official(group, key):
    """공식 오류 예시 → (HTTP 상태, 본문)."""
    return int(key.split()[0]), FX[group]["errors"][key]


def iso(t):
    return t.astimezone(KST).isoformat(timespec="milliseconds")


def check_schema(body, name="order"):
    """주문서가 공식 스키마를 지키는가(필수·미지의 항목·형식·허용값)."""
    s = FX["schemas"][name]
    assert set(s["required"]) <= set(body) <= set(s["properties"]), (name, body)
    for k, v in body.items():
        p = s["properties"][k]
        if "allOf" in p:
            check_schema(v, "condition")
            continue
        assert isinstance(v, str) and len(v) <= p.get("maxLength", 99), (k, v)
        assert v in p.get("enum", [v]) and re.fullmatch(p.get("pattern", ".*"), v), (k, v)
        if p.get("format") == "date":
            date.fromisoformat(v)


class FakeToss(BaseAdapter):
    """명세대로 행동하는 가짜 토스 서버(상태 보유). 대본(``script``)이 있으면 그것부터 쓴다."""

    def __init__(self, clock):
        super().__init__()
        self.clock, self.sent, self.scripts, self.broken = clock, [], {}, []
        self.issued, self.valid, self.expires_in = [], None, 86400
        self.accounts = FX["accounts"]["ok"]["brokerageAccount"]["result"]
        self.holdings = json.loads(json.dumps(FX["holdings"]["ok"]["withHoldings"]["result"]))
        self.prices = {"005930": ("72000", "KRW"), "AAPL": ("185.70", "USD")}
        self.price_ts = lambda: iso(self.clock())
        self.orders, self.groups, self.keys, self.seq = {}, {}, {}, 0

    # ---- 전송 계층 ----
    def close(self): pass

    def script(self, method, path, *items):
        """그 요청의 다음 응답들: (상태, 본문[, 헤더]) | 예외 | 함수(sent) | "lost"(처리한 뒤 응답만 잃음)."""
        self.scripts.setdefault((method, path), []).extend(items)

    def send(self, request, stream=False, timeout=None, verify=True, cert=None, proxies=None):
        try:
            u = urlsplit(request.url)
            assert (u.scheme, u.netloc) == ("https", "openapi.tossinvest.com") and verify is True and not proxies and not stream
            raw = request.body.encode() if isinstance(request.body, str) else request.body or b""
            js = request.headers.get("Content-Type") == "application/json"
            s = Sent(request.method, unquote(u.path), dict(parse_qsl(u.query)), dict(request.headers),
                     json.loads(raw) if js else dict(parse_qsl(raw.decode())), raw, timeout, self.clock())
            self.sent.append(s)
            queue = self.scripts.get((s.method, s.path)) or self.scripts.get((s.method, "*")) or []
            item = queue.pop(0) if queue else None
            if callable(item):
                item = item(s)
            if isinstance(item, Exception):
                raise item
            assert item is None or item == "lost" or isinstance(item, tuple), item
            out = item if isinstance(item, tuple) else self.handle(s)
            if item == "lost":
                raise TIMEOUT
        except x.RequestException:
            raise
        except Exception as e:      # 어댑터가 '응답 없음'으로 삼키지 않게 따로 남긴다
            self.broken.append(f"{e.__class__.__name__}: {e}")
            raise
        r = requests.Response()
        r.status_code, r.url, r.request = out[0], request.url, request
        r._content = out[1] if isinstance(out[1], bytes) else b"" if out[1] is None else json.dumps(out[1]).encode()
        r.headers = CaseInsensitiveDict(out[2] if len(out) > 2 else {"X-Request-Id": "01HXYZABCDEFG123456789"})
        return r

    def of(self, method, path=None):
        return [s for s in self.sent if s.method == method and (path is None or s.path == path)]

    # ---- 명세대로의 동작 ----
    def handle(self, s):
        if s.path == "/oauth2/token":
            assert s.method == "POST" and "Authorization" not in s.headers
            assert s.headers["Content-Type"] == "application/x-www-form-urlencoded"
            if s.body != {"grant_type": "client_credentials", "client_id": CLIENT, "client_secret": SECRET}:
                return official("token", "401 invalid_client")
            self.valid = f"fake-access-token-{len(self.issued) + 1}"      # 이전 토큰은 즉시 무효
            self.issued.append(self.valid)
            return 200, {"access_token": self.valid, "token_type": "Bearer", "expires_in": self.expires_in}
        tok = s.headers.get("Authorization", "").removeprefix("Bearer ")
        if tok != self.valid:
            return official("order_get", "401 token-revoked" if tok in self.issued else "401 invalid-token")
        if s.path == "/api/v1/accounts":
            return 200, {"result": self.accounts}
        if s.path == "/api/v1/prices":
            assert "X-Tossinvest-Account" not in s.headers
            p = self.prices.get(s.query["symbols"])
            return (200, {"result": [{"symbol": s.query["symbols"], "timestamp": self.price_ts(), "lastPrice": p[0], "currency": p[1]}]}) \
                if p else official("prices", "404 stock-not-found")
        if s.path.startswith("/api/v1/market-calendar/"):
            return 200, {"result": self.calendar(s.path[-2:], date.fromisoformat(s.query["date"]) if "date" in s.query else None)}
        if s.headers.get("X-Tossinvest-Account") != "1":
            return official("order_create", "400 account-header-required")
        if s.path == "/api/v1/holdings":
            return 200, {"result": self.holdings}
        if s.path == "/api/v1/buying-power":
            return 200, FX["buying_power"]["ok"][s.query["currency"].lower()]
        if s.path == "/api/v1/sellable-quantity":
            q = next((i["quantity"] for i in self.holdings["items"] if i["symbol"] == s.query["symbol"]), "0")
            return 200, {"result": {"sellableQuantity": q}}
        if s.path.startswith("/api/v1/orders"):
            return self.order_api(s)
        if s.path.startswith("/api/v1/conditional-orders"):
            return self.group_api(s)
        raise AssertionError(f"명세에 없는 경로 {s.method} {s.path}")

    def once(self, s, make):
        """멱등 규칙: 10분 동안 같은 키 → 첫 결과, 다른 내용이면 충돌. 지나면 새 주문이 된다."""
        key, now = s.body["clientOrderId"], self.clock()
        old = self.keys.get(key)
        if old and now - old[0] < timedelta(minutes=10):
            return old[2] if old[1] == s.raw else official("order_create", "422 idempotency-key-conflict")
        self.keys[key] = (now, s.raw, make())
        return self.keys[key][2]

    def new_order(self, symbol, side, qty, price=None, tif="DAY", at=None, **kw):
        self.seq += 1
        oid = f"order-id-{self.seq}"
        self.orders[oid] = {
            "orderId": oid, "symbol": symbol, "side": side, "orderType": "MARKET" if price is None else "LIMIT", "timeInForce": tif,
            "status": "PENDING", "price": price, "quantity": str(qty), "orderAmount": None,
            "currency": "KRW" if symbol[0].isdigit() else "USD", "orderedAt": iso(at or self.clock()), "canceledAt": None,
            "execution": {"filledQuantity": "0", "averageFilledPrice": None, "filledAmount": None, "commission": None, "tax": None,
                          "filledAt": None, "settlementDate": None}, **kw}
        return oid

    def fill(self, oid, qty, price, at=None):
        o = self.orders[oid]
        o["execution"].update(filledQuantity=str(qty), averageFilledPrice=str(price), filledAt=iso(at or self.clock()))
        o["status"] = "FILLED" if float(qty) >= float(o["quantity"]) else "PARTIAL_FILLED"

    def single(self, o):
        """주문 단건 조회의 실제 모습(2026-12-29 실계좌에서 읽은 12건, 명세에는 없다): 달러 평균 체결가·체결금액은 센트 아래를 버리고,
        결제일은 여기에만 온다. 목록 조회는 버리지 않은 값을 주고 결제일은 비어 있다."""
        ex = dict(o["execution"])
        if o["currency"] == "USD":
            for k in ("averageFilledPrice", "filledAmount"):
                if ex.get(k) is not None:
                    ex[k] = f"{Decimal(str(ex[k])).quantize(Decimal('0.01'), ROUND_DOWN).normalize():f}"
        if ex.get("filledAt"):
            ex["settlementDate"] = (datetime.fromisoformat(ex["filledAt"]).astimezone(KST).date() + timedelta(days=2)).isoformat()
        return {**{k: v for k, v in o.items() if k != "closed"}, "execution": ex}

    def end(self, oid, status="CANCELED", at=None):
        self.orders[oid].update(status=status, canceledAt=iso(at or self.clock()) if status == "CANCELED" else None)

    def order_api(self, s):
        if s.method == "POST" and s.path == "/api/v1/orders":
            check_schema(s.body)
            b = s.body
            assert ("price" in b) == (b["orderType"] == "LIMIT") and "clientOrderId" in b
            assert b.get("timeInForce") != "CLS" or (b["orderType"] == "LIMIT" and not b["symbol"][0].isdigit())
            return self.once(s, lambda: (200, {"result": {"orderId": self.new_order(
                b["symbol"], b["side"], b["quantity"], b.get("price"), b["timeInForce"]), "clientOrderId": b["clientOrderId"]}}))
        if s.path == "/api/v1/orders":
            live = ("PENDING", "PENDING_CANCEL", "PENDING_REPLACE")
            open_ = [o for o in self.orders.values() if o["status"] in live or (o["status"] == "PARTIAL_FILLED" and not o.get("closed"))]
            rows = open_ if s.query["status"] == "OPEN" else [o for o in self.orders.values() if o not in open_]
            if "symbol" in s.query:
                rows = [o for o in rows if o["symbol"] == s.query["symbol"]]
            if "from" in s.query:
                rows = [o for o in rows if o["orderedAt"][:10] >= s.query["from"]]
            i, n = int(s.query.get("cursor", "p0")[1:]), 2 if s.query["status"] == "CLOSED" else 999      # 종료 목록은 2건씩
            more = i + n < len(rows)
            return 200, {"result": {"orders": [{k: v for k, v in o.items() if k != "closed"} for o in rows[i:i + n]],
                                    "nextCursor": f"p{i + n}" if more else None, "hasNext": more}}
        oid = s.path.split("/")[4]
        o = self.orders.get(oid)
        if o is None:
            return official("order_get", "404 order-not-found")
        if s.method == "GET":
            return 200, {"result": self.single(o)}
        assert s.path.endswith("/cancel") and s.method == "POST" and s.body == {}
        ended = {"FILLED": "already-filled", "CANCELED": "already-canceled", "REPLACED": "already-modified", "REJECTED": "already-rejected"}
        if o["status"] in ended:
            return official("order_cancel", f"409 {ended[o['status']]}")
        self.end(oid)
        return 200, {"result": {"orderId": "cancel-request-id"}}         # 원주문과 다른 새 번호(명세)

    def new_group(self, body, at=None):
        self.seq += 1
        cid = f"conditional-id-{self.seq}"
        leg = lambda x: {"type": "STOP", "status": "WATCHING", "orderSide": x["orderSide"], "triggerPrice": x["triggerPrice"],     # noqa: E731
                         "targetProfitRate": None, "orderPrice": x.get("orderPrice"), "triggeredOrderId": None}
        self.groups[cid] = {
            "conditionalOrderId": cid, "type": body["type"], "status": "WATCHING", "symbol": body["symbol"],
            "market": "KR" if body["symbol"][0].isdigit() else "US", "quantity": body["quantity"], "orderType": body["orderType"],
            "expireDate": body["expireDate"], "first": leg(body["first"]), "second": leg(body["second"]) if body.get("second") else None,
            "createdAt": iso(at or self.clock())}
        return cid

    def fire(self, cid, leg="first", status="ORDERED"):
        """감시가 도달 → 토스가 매도 주문을 만든다."""
        g = self.groups[cid]
        oid = self.new_order(g["symbol"], "SELL", g["quantity"], g[leg]["orderPrice"])
        g["status"], other = status, "second" if leg == "first" else "first"
        g[leg].update(status=status, triggeredOrderId=oid)
        if g[other]:
            g[other]["status"] = "CANCELED"
        return oid

    def group_api(self, s):
        if s.method == "POST":
            check_schema(s.body, "conditional")
            b, legs = s.body, [s.body["first"]] + ([s.body["second"]] if "second" in s.body else [])
            assert (len(legs) == 2) == (b["type"] == "OCO") and "clientOrderId" in b
            assert all(("orderPrice" in g) == (b["orderType"] == "LIMIT") and g["orderSide"] == "SELL" for g in legs)
            if b["type"] == "OCO":
                assert b["orderType"] == "LIMIT" and float(b["first"]["triggerPrice"]) > float(b["second"]["triggerPrice"])
                if any(g["symbol"] == b["symbol"] and g["type"] == "OCO" and g["status"] not in ("COMPLETED", "EXPIRED") for g in self.groups.values()):
                    return err(422, "duplicate-conditional-order")
            return self.once(s, lambda: (200, {"result": {"conditionalOrderId": self.new_group(b), "clientOrderId": b["clientOrderId"]}}))
        if s.path == "/api/v1/conditional-orders":
            rows = [g for g in self.groups.values() if (g["status"] in ("COMPLETED", "EXPIRED")) == (s.query["status"] == "CLOSED")]
            i = int(s.query.get("cursor", "p0")[1:])                       # 2건씩
            return 200, {"result": {"conditionalOrders": rows[i:i + 2], "nextCursor": f"p{i + 2}" if i + 2 < len(rows) else None,
                                    "hasNext": i + 2 < len(rows)}}
        cid = s.path.split("/")[4]
        if cid not in self.groups:
            return official("conditional_modify", "404 conditional-order-not-found")
        if s.method == "GET":
            return 200, {"result": self.groups[cid]}
        assert s.method == "DELETE" and not s.raw
        if self.groups[cid]["status"] == "ORDERING":
            return official("conditional_delete", "409 already-processing")
        del self.groups[cid]            # 취소된 조건주문은 조회되지 않는다. 이미 만들어진 주문은 그대로 남는다(명세)
        return 204, None

    def calendar(self, m, day):
        day = day or mh.local_date(m, self.clock())

        def one(d):
            ses = mh.session_for(m, d)
            reg = ses and {"startTime": iso(ses.open), "endTime": iso(ses.close)}
            aft = ses and {"startTime": iso(ses.close), "endTime": iso(datetime(d.year, d.month, d.day, 20 if m == "KR" else 18, tzinfo=mh.TZ[m]))}
            return {"date": d.isoformat(), "integrated": ses and {"preMarket": None, "regularMarket": reg, "afterMarket": aft}} if m == "KR" else \
                {"date": d.isoformat(), "dayMarket": None, "preMarket": None, "regularMarket": reg, "afterMarket": aft}
        step = lambda d, k: next(e for i in range(1, 15) if mh.is_trading_day(m, e := d + timedelta(days=k * i)))      # noqa: E731
        return {"today": one(day), "previousBusinessDay": one(step(day, -1)), "nextBusinessDay": one(step(day, 1))}


class Rig:
    """가짜 서버 + 고정 시계 + 임시 토큰 폴더. 끝날 때 대본이 다 쓰였는지, 로그에 비밀값이 없는지도 본다."""

    def __init__(self, now=EVENING, seq=""):
        self.tmp = tempfile.TemporaryDirectory(prefix="toss-test-")
        self.clock, self.sleeps = Clock(now), []
        self.srv = FakeToss(self.clock)
        self.path = Path(self.tmp.name) / "secret" / "toss_token.json"
        self.http = self.connect()
        self.b = self.broker(seq)

    def sleep(self, sec):
        self.sleeps.append(round(sec, 2))
        self.clock.sleep(sec)

    def connect(self, client=CLIENT, secret=SECRET):
        """새 프로세스처럼 새 연결(토큰 파일만 공유)."""
        t = lambda: self.clock().timestamp()       # noqa: E731
        return H.TossHttp(self.path, client, secret, transport=self.srv, wall=t, mono=t, sleep=self.sleep)

    def broker(self, seq="", http=None):
        return T.TossBroker(None, clock=self.clock, http=http or self.http, account_seq=seq)

    def __enter__(self):
        self.log = io.StringIO()
        self.handler = logging.StreamHandler(self.log)
        self.loggers = [logging.getLogger(n) for n in ("screener", "urllib3", "requests")]
        for lg in self.loggers:
            lg.addHandler(self.handler)
            lg.setLevel(logging.DEBUG)
            lg.propagate = False
        return self

    def __exit__(self, et, *_):
        for lg in self.loggers:
            lg.removeHandler(self.handler)
            lg.setLevel(logging.NOTSET)
            lg.propagate = True
        if et is None:
            assert not self.srv.broken, self.srv.broken
            assert not any(self.srv.scripts.values()), {k: v for k, v in self.srv.scripts.items() if v}
            no_secret(self.log.getvalue(), self.srv)
        self.tmp.cleanup()


def no_secret(text, srv):
    for s in (CLIENT, SECRET, ACCOUNT_NO, *srv.issued):
        assert s not in text, f"비밀값 노출: {s[:6]}…"


def order(**kw):
    d = dict(market="US", ticker="AAPL", side="sell", qty=10, order_type="limit", limit_price=180.0, when="next_open", client_key="live:US:AAPL:stop:2026-12-21:a")
    return B.OrderRequest(**{**d, **kw})


def protect(**kw):
    d = dict(market="US", ticker="AAPL", qty=10, expires=date(2027, 6, 20), stop_trigger=170.0, stop_limit=161.5, client_key="live:US:AAPL:protect:x:a#1")
    return B.ProtectRequest(**{**d, **kw})


def posts(r, path="/api/v1/orders"):
    return r.srv.of("POST", path)


# ================================================================ 토큰
def test_token_issue_and_cache_file():
    with Rig() as r:
        assert r.b.get_quote("US", "AAPL").price == 185.7
        doc = json.loads(r.path.read_text(encoding="utf-8"))
        assert set(doc) == {"client", "access_token", "expires_at"} and doc["access_token"] == "fake-access-token-1"
        assert doc["expires_at"] == int(EVENING.timestamp()) + 86400 and CLIENT not in str(doc) and SECRET not in str(doc)
        if os.name != "nt":
            assert r.path.stat().st_mode & 0o777 == 0o600 and r.path.parent.stat().st_mode & 0o777 == 0o700
        other = r.broker(http=r.connect())          # 다른 프로세스(감시·화면)
        other.get_quote("KR", "005930")
        assert len(r.srv.issued) == 1               # 파일을 공유하므로 발급은 한 번
        assert {s.headers["Authorization"] for s in r.srv.of("GET")} == {"Bearer fake-access-token-1"}


def test_token_refreshed_ten_minutes_before_expiry():
    with Rig() as r:
        r.b.get_quote("US", "AAPL")
        r.clock.now = EVENING + timedelta(seconds=86400 - 601)
        r.b.get_quote("US", "AAPL")
        assert len(r.srv.issued) == 1
        r.clock.now = EVENING + timedelta(seconds=86400 - 600)
        r.b.get_quote("US", "AAPL")
        assert len(r.srv.issued) == 2


def test_revoked_token_recovers():
    with Rig() as r:
        r.b.get_quote("US", "AAPL")
        r.srv.valid = "issued-by-another-program"            # 같은 키로 다른 프로그램이 새로 발급했다
        assert r.b.get_quote("US", "AAPL").price == 185.7
        assert len(r.srv.issued) == 2 and [s.headers["Authorization"][-1] for s in r.srv.of("GET")] == ["1", "1", "2"]

        def refreshed_elsewhere(s):                          # 401을 받는 사이 다른 프로세스가 파일을 갱신해 둔 경우
            r.srv.handle(r.srv.of("POST", "/oauth2/token")[-1])
            doc = json.loads(r.path.read_text(encoding="utf-8"))
            r.path.write_text(json.dumps({**doc, "access_token": r.srv.valid}), encoding="utf-8")
            return official("order_get", "401 token-revoked")
        r.srv.script("GET", "/api/v1/prices", refreshed_elsewhere)
        n = len(r.srv.of("POST", "/oauth2/token"))
        assert r.b.get_quote("US", "AAPL").price == 185.7
        assert len(r.srv.of("POST", "/oauth2/token")) == n and r.srv.sent[-1].headers["Authorization"].endswith("-3")


def test_token_401_retried_once_only():
    for code in ("expired-token", "invalid-token", "token-revoked"):
        with Rig() as r:
            r.srv.script("GET", "/api/v1/prices", *[official("order_get", f"401 {code}")] * 2)
            e = raises(B.BrokerError, r.b.get_quote, "US", "AAPL")
            assert e.code == code and len(r.srv.of("GET")) == 2 and len(r.srv.issued) == 2
    with Rig() as r:                                         # 로그인 정보 없음은 새 토큰으로 풀리지 않는다
        r.srv.script("GET", "/api/v1/prices", official("order_get", "401 login-user-not-found"))
        assert raises(B.BrokerError, r.b.get_quote, "US", "AAPL").code == "login-user-not-found" and len(r.srv.issued) == 1


def test_token_file_of_other_client_or_broken():
    with Rig() as r:
        r.b.get_quote("US", "AAPL")
        r.path.write_text(json.dumps({**json.loads(r.path.read_text(encoding="utf-8")), "client": "0" * 16}), encoding="utf-8")
        r.b.get_quote("US", "AAPL")                          # client_id가 바뀌었으면 옛 토큰을 쓰지 않는다
        assert len(r.srv.issued) == 2
        for bad in (b"{", b"\xff\xfe\x00", b"[]", b'{"access_token": 1}', json.dumps({**json.loads(r.path.read_text(encoding="utf-8")), "expires_at": "x"}).encode()):
            n = len(r.srv.issued)
            r.path.write_bytes(bad)
            r.b.get_quote("US", "AAPL")
            assert len(r.srv.issued) == n + 1 and json.loads(r.path.read_text(encoding="utf-8"))["access_token"] == r.srv.valid, bad


def test_token_concurrent_threads_issue_once():
    with Rig() as r:
        slow, plain = threading.Event(), r.srv.handle

        def handle(s):
            if s.path == "/oauth2/token":
                slow.wait(0.15)                              # 발급이 느린 동안 나머지가 몰린다
            return plain(s)
        r.srv.handle = handle
        got, conns = [], [r.connect() for _ in range(8)]
        ts = [threading.Thread(target=lambda c=c: got.append(c.tokens.get())) for c in conns]
        [t.start() for t in ts], [t.join() for t in ts]
        assert got == ["fake-access-token-1"] * 8 and len(r.srv.issued) == 1


def _child(folder):
    """동시 갱신 시험용 자식 프로세스: 발급할 때마다 파일에 한 줄 남긴다."""
    clock = Clock(EVENING)
    srv = FakeToss(clock)

    def issue(s):
        with open(Path(folder) / "issued.txt", "a", encoding="utf-8") as f:
            f.write(f"{os.getpid()}\n")
        time.sleep(0.3)
        return 200, {"access_token": f"fake-access-token-{os.getpid()}", "token_type": "Bearer", "expires_in": 86400}
    srv.script("POST", "/oauth2/token", issue)
    t = lambda: clock().timestamp()     # noqa: E731
    http = H.TossHttp(Path(folder) / "toss_token.json", CLIENT, SECRET, transport=srv, wall=t, mono=t, sleep=clock.sleep)
    print("ready", flush=True)
    sys.stdin.readline()
    print(http.tokens.get(), flush=True)


def test_token_concurrent_processes_issue_once():
    with tempfile.TemporaryDirectory() as t:
        ps = [subprocess.Popen([sys.executable, __file__, "--child", t], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) for _ in range(3)]
        try:
            assert [p.stdout.readline().strip() for p in ps] == ["ready"] * 3
            for p in ps:
                p.stdin.write("go\n")
                p.stdin.flush()
            got = {p.stdout.readline().strip() for p in ps}
        finally:
            for p in ps:
                p.communicate(timeout=20)
        assert len(got) == 1 and len((Path(t) / "issued.txt").read_text(encoding="utf-8").split()) == 1


def test_token_errors_explained():
    for key, words in (("403 access_denied", ("허용 IP", "WTS", "내 IP")), ("401 invalid_client", ("client_secret", "복사")),
                       ("400 invalid_request", ("TOSS_CLIENT_ID", "OAuth 2.0 Parameter"))):
        with Rig() as r:
            r.srv.script("POST", "/oauth2/token", official("token", key))
            ok, msg = r.b.ping()
            assert not ok and all(w in msg for w in words), msg
            assert len(r.srv.sent) == 1                      # 거절된 발급을 반복하지 않는다
    with Rig() as r:
        r.srv.script("POST", "/oauth2/token", TIMEOUT)       # 응답을 잃으면 한 번 더(발급은 다시 해도 해가 없다)
        assert r.b.ping()[0] and len(r.srv.of("POST")) == 2
    with Rig() as r:
        r.srv.script("POST", "/oauth2/token", (*official("token", "429 rate-limit-exceeded"), {"Retry-After": "2"}))
        assert r.b.ping()[0] and 2.0 in r.sleeps
    with Rig() as r:                                         # 등록 IP가 바뀐 뒤의 일반 호출
        r.srv.script("GET", "/api/v1/accounts", err(403, "ip-not-allowed"))
        ok, msg = r.b.ping()
        assert not ok and "허용 IP" in msg and "requestId 01HXYZABCDEFG123456789" in msg


# ================================================================ HTTP
def test_request_basics():
    with Rig() as r:
        os.environ["HTTPS_PROXY"] = "http://127.0.0.1:9"      # 환경변수 프록시로 새지 않는다(FakeToss가 확인)
        try:
            r.b.get_cash()
        finally:
            del os.environ["HTTPS_PROXY"]
        s = r.srv.sent[-1]
        assert (s.method, s.path, s.query) == ("GET", "/api/v1/buying-power", {"currency": "USD"})
        assert s.headers["X-Tossinvest-Account"] == "1" and s.timeout == (5.0, 10.0)
        r.srv.script("GET", "/api/v1/prices", *[(302, None, {"Location": "https://evil.example/"})] * 3)
        assert "HTTP 302" in str(raises(B.BrokerError, r.b.get_quote, "US", "AAPL"))      # 따라가지 않는다


def test_get_retries_only_transient_errors():
    with Rig() as r:
        r.srv.script("GET", "/api/v1/prices", TIMEOUT, official("prices", "500 internal-error"))
        assert r.b.get_quote("US", "AAPL").price == 185.7 and [s for s in r.sleeps if s >= .5] == [.5, 1.5]
    with Rig() as r:
        r.srv.script("GET", "/api/v1/prices", *[RESET] * 3)
        e = raises(B.BrokerError, r.b.get_quote, "US", "AAPL")
        assert e.retryable and not e.unknown_outcome and "연결 끊김" in str(e) and len(r.srv.of("GET")) == 3
        assert e.__cause__ is None and e.__context__ is None      # 요청 객체(인증 헤더)가 딸린 원본 예외를 붙이지 않는다
    with Rig() as r:
        e = raises(B.BrokerError, r.b.get_quote, "US", "NOPE")
        assert e.code == "stock-not-found" and not e.retryable and len(r.srv.of("GET")) == 1
        r.srv.script("GET", "/api/v1/prices", *[(200, b"<html>")] * 3)
        assert "형식" in str(raises(B.BrokerError, r.b.get_quote, "US", "AAPL"))


def test_rate_limits():
    with Rig() as r:                                         # 429: Retry-After만큼 기다려 재시도, 너무 길면 포기
        r.srv.script("GET", "/api/v1/prices", (*official("prices", "429 rate-limit-exceeded"), {"Retry-After": "3"}))
        assert r.b.get_quote("US", "AAPL").price == 185.7 and 3.0 in r.sleeps
        r.srv.script("GET", "/api/v1/prices", (*official("prices", "429 rate-limit-exceeded"), {"Retry-After": "60"}))
        assert raises(B.BrokerError, r.b.get_quote, "US", "AAPL").code == "rate-limit-exceeded"
    with Rig() as r:                                         # 그룹 간격: ORDER_INFO 초당 3회, 헤더가 더 낮으면 그쪽
        r.b.get_cash(), r.b.get_cash()
        at = [s.at for s in r.srv.of("GET", "/api/v1/buying-power")]
        assert all((b - a).total_seconds() >= 1 / 3 for a, b in zip(at, at[1:]))
        r.srv.script("GET", "/api/v1/prices", lambda s: (*r.srv.handle(s), {"X-RateLimit-Limit": "1"}))
        [r.b.get_quote("US", "AAPL") for _ in range(3)]
        at = [s.at for s in r.srv.of("GET", "/api/v1/prices")]
        assert (at[2] - at[1]).total_seconds() >= 1


def test_never_sent_classification():
    cert = u3.SSLError(ssl.SSLCertVerificationError(1, "certificate verify failed"))
    for e, never in ((x.ConnectTimeout("t"), True), (NO_ROUTE, True), (x.SSLError(u3.MaxRetryError(None, "/", cert)), True),
                     (TIMEOUT, False), (RESET, False), (x.ConnectionError("?"), False), (x.ChunkedEncodingError("?"), False), (ValueError("?"), False)):
        assert H.never_sent(e) is never, e


# ================================================================ 계좌
def test_account_selection():
    two = [{"accountNo": ACCOUNT_NO, "accountSeq": 1, "accountType": "BROKERAGE"}, {"accountNo": "example-acct-0002", "accountSeq": 2, "accountType": "BROKERAGE"},
           {"accountNo": "example-acct-0003", "accountSeq": 3, "accountType": "PENSION_SAVINGS"}]
    with Rig() as r:
        r.b.get_cash(), r.b.get_positions(), r.broker().get_cash()
        assert len(r.srv.of("GET", "/api/v1/accounts")) == 1                # 프로세스 안에서 한 번만 묻는다
        assert r.b.ping() == (True, "토스증권 연결됨 · 계좌 ****8901")
    with Rig() as r:
        r.srv.accounts = two
        e = raises(B.BrokerError, r.b.get_cash)
        assert e.code == "CONFIG" and "2개" in str(e) and "1(****8901), 2(****0002)" in str(e) and ACCOUNT_NO not in str(e)
        assert r.broker("1").get_cash()["USD"] == 3500.5
        assert "쓸 수 있는 값" in str(raises(B.BrokerError, r.broker("3").get_cash))      # 종합매매가 아닌 계좌
        ack = r.b.place_order(order())
        assert ack.status == B.ST_REJECTED and "TOSS_ACCOUNT_SEQ" in ack.message and not posts(r)
    with Rig() as r:
        r.srv.accounts = FX["accounts"]["ok"]["emptyAccounts"]["result"]
        assert "계좌가 없습니다" in r.b.ping()[1]


# ================================================================ 주문서
def test_order_bodies():
    with Rig() as r:
        ack = r.b.place_order(order())                                      # 21시, 미국 다음 정규장 → 당일 지정가
        b = posts(r)[-1].body
        assert (ack.status, ack.order_id) == (B.ST_NEW, "o:order-id-1") and ack.raw["result"]["orderId"] == "order-id-1"
        assert b == {"clientOrderId": T.client_order_id(order().client_key), "symbol": "AAPL", "side": "SELL", "orderType": "LIMIT",
                     "timeInForce": "DAY", "quantity": "10", "price": "180.00"}
        r.b.place_order(order(when="close", client_key="b", limit_price=33.949999999999996))
        b = posts(r)[-1].body
        assert (b["orderType"], b["timeInForce"], b["price"]) == ("LIMIT", "CLS", "33.95")       # LOC, 부동소수 찌꺼기 없음
        assert set(b) - {"clientOrderId"} == set(FX["order_create"]["request"]["usLocBuy"])
        r.b.place_order(order(client_key="c", limit_price=0.1234, side="buy"))
        assert posts(r)[-1].body["price"] == "0.1234" and posts(r)[-1].body["side"] == "BUY"
        assert posts(r)[-1].headers["Content-Type"] == "application/json"
    with Rig(US_OPEN) as r:
        r.b.place_order(order(when="now", order_type="market", limit_price=None))
        b = posts(r)[-1].body
        assert (b["orderType"], b["timeInForce"]) == ("MARKET", "DAY") and "price" not in b
    with Rig(KR_OPEN) as r:
        r.b.place_order(order(market="KR", ticker="005930", when="now", limit_price=70000.0, qty=3))
        b = posts(r)[-1].body
        assert (b["price"], b["quantity"], b["symbol"]) == ("70000", "3", "005930")
        assert set(FX["order_create"]["request"]["krLimitBuy"]) <= set(b)
        assert not any("confirmHighValueOrder" in s.body for s in posts(r))


def test_client_order_id():
    a, b = T.client_order_id("live:US:AAPL:stop:2026-12-21:a"), T.client_order_id("live:US:AAPL:stop:2026-12-21#2:a")
    assert a != b and a == T.client_order_id("live:US:AAPL:stop:2026-12-21:a") and re.fullmatch(r"[a-zA-Z0-9]{32}", a)


def test_orders_refused_without_sending():
    with Rig() as r:
        for bad, words, reason in (
                (order(client_key=""), "주문 키", ""), (order(limit_price=180.005), "호가단위", ""), (order(ticker="AA PL"), "종목코드", ""),
                (order(qty=0), "qty", ""), (order(when="now"), "정규장", B.REJ_SESSION)):
            ack = r.b.place_order(bad)
            assert (ack.status, ack.reason) == (B.ST_REJECTED, reason) and words in ack.message and "전송하지 않음" in ack.message, ack
        for bad in (dict(market="KR", ticker="005930", limit_price=70000.0), dict(market="KR", ticker="005930", limit_price=70000.0, when="close"),
                    dict(order_type="market", limit_price=None), dict(order_type="market", limit_price=None, when="close")):
            raises(B.NotSupported, r.b.place_order, order(**bad))
        assert not r.srv.sent                                               # 토큰조차 요청하지 않았다


def test_next_open_only_when_day_order_survives_until_then():
    """토스의 미국 '예약'은 당일 주문이다. 다음 정규장 전에 사라질 시각이면 내지 않는다. LOC도 같다(그날 종가가 아직 오지 않은 거래일에만)."""
    for now, ok in ((utc(2026, 12, 22, 1), True),       # 화 10:00 KST = 월 20:00 NY, 화요일 거래일 시작
                    (utc(2026, 12, 22, 0, 59), False),  # 월요일 애프터마켓이 끝난 뒤
                    (utc(2026, 12, 22, 21, 30), False), # 화요일 애프터마켓: 다음 정규장은 수요일
                    (US_OPEN, False), (utc(2026, 12, 25, 12), False), (utc(2026, 12, 28, 12), True)):
        with Rig(now) as r:
            ack = r.b.place_order(order())
            assert (ack.status == B.ST_NEW) == ok and (ok or ack.reason == B.REJ_SESSION), now
            n, loc = len(posts(r)), ok or now == US_OPEN
            ack = r.b.place_order(order(when="close", client_key="loc"))
            assert (ack.status == B.ST_NEW) == loc and (loc or ack.reason == B.REJ_SESSION) and len(posts(r)) == n + loc, now


# ================================================================ 응답 유실과 멱등
def test_lost_reply_is_confirmed_with_same_key():
    for lost in ("lost", TIMEOUT, RESET, official("order_create", "500 internal-error"), (200, b"<html>"), (502, b""), (200, {"result": {}}),
                 (200, {"result": {"orderId": "someone-elses", "clientOrderId": "another-key"}})):
        with Rig() as r:
            r.srv.script("POST", "/api/v1/orders", lost)
            ack = r.b.place_order(order())
            sent = posts(r)
            assert ack.status == B.ST_NEW and len(sent) == 2 and sent[0].raw == sent[1].raw, lost      # 같은 키·같은 본문
            assert len(r.srv.orders) == 1 and ack.order_id == "o:order-id-1" and len(ack.raw["tries"]) == 2


def test_lost_reply_never_resolved_is_unknown():
    with Rig() as r:
        r.srv.script("POST", "/api/v1/orders", "lost", *[TIMEOUT] * 3)
        ack = r.b.place_order(order())
        assert ack.status == B.ST_UNKNOWN and not ack.order_id and len(posts(r)) == 4             # 처음 1번 + 재확인 3번
        assert "토스 앱에서 확인" in ack.message and ack.raw["clientOrderId"] == posts(r)[0].body["clientOrderId"]
        assert (posts(r)[-1].at - posts(r)[0].at).total_seconds() < 60


def test_lost_reply_window_is_sixty_seconds():
    with Rig() as r:
        def hang(s):
            r.clock.sleep(sum(s.timeout))                    # 매번 제한 시간을 다 쓴다
            return TIMEOUT
        r.srv.script("POST", "/api/v1/orders", *[hang] * 4)
        t0 = r.clock()
        assert r.b.place_order(order()).status == B.ST_UNKNOWN
        assert (r.clock() - t0).total_seconds() <= 60.5 and len(posts(r)) == 4      # 마지막 재확인은 남은 시간만큼만 기다린다
        assert posts(r)[0].timeout == (5.0, 10.0)


def test_no_requery_after_sleep_past_nine_minutes():
    """재확인을 기다리는 사이 PC가 잠들었다 깨어나면 다시 묻지 않는다 — 10분 뒤에는 새 주문이 된다."""
    with Rig() as r:
        def suspend(sec):
            r.clock.now += timedelta(minutes=11)
        r.http._sleep = suspend
        r.srv.script("POST", "/api/v1/orders", "lost")
        assert r.b.place_order(order()).status == B.ST_UNKNOWN and len(posts(r)) == 1 and len(r.srv.orders) == 1
    with Rig() as r:                                         # 9분 전이라도 60초 창을 넘겼으면 그만 묻는다
        r.http._sleep = lambda s: setattr(r.clock, "now", r.clock.now + timedelta(minutes=3))
        r.srv.script("POST", "/api/v1/orders", "lost")
        assert r.b.place_order(order()).status == B.ST_UNKNOWN and len(posts(r)) == 1
    with Rig() as r:                                         # 단조 시계가 멈춰 있어도(절전) 벽시계로 알아챈다
        r.http._mono = lambda: 0.0
        r.http._sleep = lambda s: setattr(r.clock, "now", r.clock.now + timedelta(minutes=11))
        r.srv.script("POST", "/api/v1/orders", "lost")
        assert r.b.place_order(order()).status == B.ST_UNKNOWN and len(r.srv.orders) == 1
    with Rig() as r:                                         # 전송 직전(호출 순서를 기다리는 사이)에 시한이 지나도 보내지 않는다
        rep = r.http.call("POST", "/api/v1/orders", "ORDER", body={}, account="1", alive=lambda: False)
        assert rep.http == 0 and not rep.sent and not posts(r)


def test_rejection_after_lost_reply():
    with Rig() as r:                                         # 처음 요청이 닿지 않았고 재확인이 거절됐다 → 확정된 거절
        r.srv.script("POST", "/api/v1/orders", TIMEOUT, official("order_create", "422 price-out-of-range"))
        assert r.b.place_order(order()).status == B.ST_REJECTED
    for code in ("insufficient-sellable-quantity", "insufficient-buying-power"):
        with Rig() as r:                                     # 앞선 요청이 접수돼 수량·현금을 잡고 있을 수 있다 → 결과 불명
            r.srv.script("POST", "/api/v1/orders", TIMEOUT, err(422, code))
            ack = r.b.place_order(order())
            assert ack.status == B.ST_UNKNOWN and ack.code == code
            r.srv.script("POST", "/api/v1/orders", err(422, code))
            assert r.b.place_order(order(client_key="z")).status == B.ST_REJECTED      # 처음부터 거절이면 확정
    with Rig() as r:                                         # 재확인 도중 IP가 막혔다 → 처음 결과는 여전히 모른다
        r.srv.script("POST", "/api/v1/orders", TIMEOUT, err(403, "ip-not-allowed"))
        assert r.b.place_order(order()).status == B.ST_UNKNOWN


def test_maintenance_is_a_definite_refusal():
    """'점검 중'은 처리하지 않았다는 답이다 → 결과 불명으로 만들어 규칙을 멈추게 하지 않는다. 앞선 시도가 모호했으면 그대로 불명이다."""
    down = err(500, "maintenance", retryAfterSeconds=2)
    for call, path in ((lambda r: r.b.place_order(order()), "/api/v1/orders"), (lambda r: r.b.place_protect(protect()), "/api/v1/conditional-orders")):
        with Rig() as r:
            r.srv.script("POST", path, *[down] * 4)
            ack = call(r)
            assert (ack.status, ack.code, ack.transient) == (B.ST_REJECTED, "maintenance", True) and "점검 중" in ack.message and len(posts(r, path)) == 4
        with Rig() as r:
            r.srv.script("POST", path, down)                 # 곧 풀리면 같은 키로 들어간다
            assert call(r).status == B.ST_NEW and len({s.raw for s in posts(r, path)}) == 1 and 2.0 in r.sleeps
        with Rig() as r:
            r.srv.script("POST", path, "lost", *[down] * 3)
            assert call(r).status == B.ST_UNKNOWN


def test_in_progress_and_key_conflict():
    with Rig() as r:
        r.srv.script("POST", "/api/v1/orders", "lost", official("order_create", "409 request-in-progress"))
        ack = r.b.place_order(order())
        assert ack.order_id == "o:order-id-1" and len(posts(r)) == 3 and len(r.srv.orders) == 1
    with Rig() as r:
        r.srv.script("POST", "/api/v1/orders", *[official("order_create", "409 request-in-progress")] * 4)
        assert r.b.place_order(order()).status == B.ST_UNKNOWN
    with Rig() as r:
        r.b.place_order(order())
        ack = r.b.place_order(order(qty=5))                  # 같은 키로 다른 내용
        assert (ack.status, ack.code) == (B.ST_UNKNOWN, "idempotency-key-conflict") and len(posts(r)) == 2


def test_not_connected_is_definite():
    with Rig() as r:
        r.b.ping()
        r.srv.script("POST", "/api/v1/orders", *[NO_ROUTE] * 4)
        ack = r.b.place_order(order())
        assert (ack.status, ack.code) == (B.ST_REJECTED, "not-sent") and "연결하지 못했습니다" in ack.message
        r.srv.script("POST", "/api/v1/orders", NO_ROUTE)
        assert r.b.place_order(order(client_key="b")).status == B.ST_NEW
        r.srv.script("POST", "/api/v1/orders", TIMEOUT, *[NO_ROUTE] * 3)     # 한 번이라도 나갔으면 모르는 것이다
        assert r.b.place_order(order(client_key="c")).status == B.ST_UNKNOWN


def test_order_throttled():
    limit = (*official("order_create", "429 rate-limit-exceeded"), {"Retry-After": "2"})
    with Rig() as r:
        r.srv.script("POST", "/api/v1/orders", limit)
        assert r.b.place_order(order()).status == B.ST_NEW and 2.0 in r.sleeps and len({s.raw for s in posts(r)}) == 1
        r.srv.script("POST", "/api/v1/orders", limit, limit)
        ack = r.b.place_order(order(client_key="b"))
        assert (ack.status, ack.code) == (B.ST_REJECTED, "rate-limit-exceeded") and len(posts(r)) == 4
        r.srv.script("POST", "/api/v1/orders", (limit[0], limit[1], {"Retry-After": "120"}))
        assert r.b.place_order(order(client_key="c")).status == B.ST_REJECTED and len(posts(r)) == 5


def test_token_trouble_around_order():
    with Rig() as r:                                         # 전송 중 401 → 새 토큰으로 같은 주문서
        r.b.ping()
        r.srv.valid = "issued-by-another-program"
        assert r.b.place_order(order()).status == B.ST_NEW and len(posts(r)) == 2 and len(r.srv.orders) == 1
    with Rig() as r:                                         # 토큰을 못 받으면 주문은 나가지 않는다
        r.srv.script("POST", "/oauth2/token", official("token", "403 access_denied"))
        ack = r.b.place_order(order())
        assert (ack.status, ack.reason, ack.code) == (B.ST_REJECTED, B.REJ_AUTH, "access_denied") and "허용 IP" in ack.message and not posts(r)
    with Rig() as r:                                         # 응답을 잃은 뒤 토큰까지 막히면 결과 불명
        r.b.ping()
        r.srv.script("POST", "/api/v1/orders", "lost", official("order_get", "401 expired-token"))
        r.srv.script("POST", "/oauth2/token", official("token", "403 access_denied"))
        assert r.b.place_order(order()).status == B.ST_UNKNOWN and len(r.srv.orders) == 1


def test_every_documented_rejection():
    """명세의 모든 4xx 예시: 접수되지 않은 것이 확정된 거절이고, 사유 분류와 한국어 설명이 붙는다."""
    reason = {"order-hours-closed": B.REJ_SESSION, "order-type-not-allowed": B.REJ_SESSION, "amount-order-outside-regular-hours": B.REJ_SESSION,
              "fractional-quantity-outside-regular-hours": B.REJ_SESSION, "prerequisite-required": B.REJ_AUTH, "account-restricted": B.REJ_AUTH,
              "investor-exchange-not-integrated": B.REJ_AUTH, "invalid-token": B.REJ_AUTH, "expired-token": B.REJ_AUTH, "token-revoked": B.REJ_AUTH,
              "login-user-not-found": B.REJ_AUTH, "account-header-required": B.REJ_AUTH}
    seen = 0
    for key in FX["order_create"]["errors"]:
        status, code = key.split()
        if status in ("429", "500") or code in ("request-in-progress", "idempotency-key-conflict"):
            continue
        with Rig() as r:
            r.srv.script("POST", "/api/v1/orders", *[official("order_create", key)] * (2 if code in ("invalid-token", "expired-token", "token-revoked") else 1))
            ack = r.b.place_order(order())
            assert (ack.status, ack.code, ack.reason) == (B.ST_REJECTED, code, reason.get(code, "")), (key, ack)
            assert re.search("[가-힣]", ack.message) and "requestId 01HXYZABCDEFG123456789" in ack.message and ack.raw["requestId"]
            assert ack.transient == (code in ("opposite-pending-order-exists", "stock-restricted")), key      # 풀리면 들어가는 거절은 실패로 세지 않게
            assert len(posts(r)) == (2 if ack.reason == B.REJ_AUTH and "token" in code else 1)
            seen += 1
    assert seen >= 18
    with Rig() as r:                                         # 자주 볼 것들의 문구와 호가 힌트
        for resp, words in ((err(422, "insufficient-sellable-quantity"), "매도 가능 수량"), (err(409, "opposite-pending-order-exists"), "반대 방향"),
                            (err(422, "prerequisite-required"), "투자성향"), (err(422, "investor-exchange-not-integrated"), "통합"),
                            (err(400, "confirm-high-value-required"), "1억"), (err(400, "invalid-request", "호가 오류", nearestPrices=["50100", "50200"]), "50100"),
                            (err(422, "brand-new-code", "새 사유"), "새 사유"), ((400, b"<html>"), "HTTP 400")):
            r.srv.script("POST", "/api/v1/orders", resp)
            ack = r.b.place_order(order(client_key=words))
            assert ack.status == B.ST_REJECTED and words in ack.message and ack.transient == (words in ("매도 가능 수량", "반대 방향")), ack


# ================================================================ 주문 상태
def test_official_order_examples():
    with Rig() as r:
        ex = FX["order_get"]["ok"]
        for name, want in (("krLimitFilled", ("KR", "005930", "buy", 10, 10, 70000.0, "filled", "limit", 70000.0)),
                           ("usMarketPartialFilled", ("US", "AAPL", "buy", 5, 3, 185.25, "expired", "market", None)),       # 3월 주문 — 미체결 목록에 없다
                           ("rejected", ("US", "AAPL", "buy", 0.5, 0, None, "rejected", "market", None))):
            o = ex[name]["result"]
            r.srv.orders[o["orderId"]] = {**json.loads(json.dumps(o)), "closed": True}
            s = r.b.get_order("o:" + o["orderId"])
            assert (s.market, s.ticker, s.side, s.qty, s.filled_qty, s.avg_fill_price, s.status, s.order_type, s.limit_price) == want, name
        s = r.b.get_order("o:" + ex["krLimitFilled"]["result"]["orderId"])
        assert s.updated_at == utc(2026, 3, 28, 0, 31, 15) and s.submitted_at == utc(2026, 3, 28, 0, 30)      # 체결 시각이 updated_at
        assert r.b.get_order("o:none") is None
        r.srv.script("GET", "/api/v1/orders/none", err(404, "edge-blocked"))
        raises(B.BrokerError, r.b.get_order, "o:none")       # 다른 404를 '주문 없음'으로 읽지 않는다
        raises(B.BrokerError, r.b.get_order, "P000001")


def test_order_status_mapping():
    with Rig(US_OPEN) as r:
        for raw, filled, want in (("PENDING", 0, "new"), ("PENDING", 4, "partial"), ("PENDING_CANCEL", 0, "new"), ("PENDING_REPLACE", 4, "partial"),
                                  ("PARTIAL_FILLED", 4, "partial"), ("FILLED", 10, "filled"), ("FILLED", 0, "unknown"), ("FILLED", 4, "unknown"),
                                  ("CANCELED", 0, "cancelled"), ("CANCELED", 10, "filled"), ("REJECTED", 0, "rejected"), ("REPLACED", 4, "cancelled"),
                                  ("CANCEL_REJECTED", 0, "unknown"), ("REPLACE_REJECTED", 0, "unknown"), ("BRAND_NEW", 0, "unknown")):
            oid = r.srv.new_order("AAPL", "SELL", 10, "180")
            r.srv.orders[oid]["status"] = raw
            r.srv.orders[oid]["execution"].update(filledQuantity=str(filled), averageFilledPrice="180.5" if filled else None)
            if raw == "CANCELED":
                r.srv.orders[oid]["canceledAt"] = iso(r.clock())
            s = r.b.get_order("o:" + oid)
            assert (s.status, s.filled_qty) == (want, filled), (raw, filled, s)
        assert set(FX["order_status"]) <= {"PENDING", "PENDING_CANCEL", "PENDING_REPLACE", "PARTIAL_FILLED", "FILLED", "CANCELED", "REJECTED",
                                           "CANCEL_REJECTED", "REPLACE_REJECTED", "REPLACED"}      # 명세의 상태를 빠짐없이 시험했다


def test_fill_price_is_read_where_toss_keeps_the_sub_cents():
    """단건 조회는 달러 평균 체결가의 센트 아래를 버린다(실측) → 같은 주문의 목록 값을 쓴다. 수수료·세금·결제일도 체결 기록에서 읽는다."""
    with Rig(US_OPEN) as r:
        oid = r.srv.new_order("AAPL", "SELL", 7, "171")
        r.srv.fill(oid, 7, "180.1248")
        r.srv.orders[oid]["execution"].update(filledAmount="1260.8736", commission="1.26", tax="0.03")
        assert r.srv.single(r.srv.orders[oid])["execution"]["averageFilledPrice"] == "180.12"       # 가짜 서버도 실제처럼 버린다
        s = r.b.get_order("o:" + oid)
        assert (s.status, s.avg_fill_price, s.fee, s.tax, s.settle_date) == ("filled", 180.1248, 1.26, 0.03, date(2026, 12, 25)), s
        n = len(r.srv.of("GET", "/api/v1/orders"))
        assert r.b.get_order("o:" + oid).avg_fill_price == 180.1248 and len(r.srv.of("GET", "/api/v1/orders")) == n      # 같은 체결은 한 번만 찾는다
        assert r.srv.of("GET", "/api/v1/orders")[-1].query == {"status": "CLOSED", "limit": "100", "symbol": "AAPL", "from": "2026-12-22"}
        lost = r.srv.new_order("AAPL", "SELL", 3, "171")
        r.srv.fill(lost, 3, "180.1051")
        r.srv.script("GET", "/api/v1/orders", err(400, "invalid-request"))      # 목록을 못 읽어도 체결 판정은 한다(가격은 센트까지)
        s = r.b.get_order("o:" + lost)
        assert (s.status, s.filled_qty, s.avg_fill_price) == ("filled", 3, 180.1), s
        assert r.b.get_order("o:" + lost).avg_fill_price == 180.1051              # 다음에 물으면 다시 찾는다
        part = r.srv.new_order("AAPL", "SELL", 10, "171")                      # 일부만 체결돼 살아 있는 주문은 미체결 목록에 있다
        r.srv.fill(part, 4, "180.0033")
        s = r.b.get_order("o:" + part)
        assert (s.status, s.avg_fill_price) == ("partial", 180.0033), s
        r.srv.fill(part, 10, "180.0077")                                          # 체결이 늘면 새 값을 찾는다
        assert r.b.get_order("o:" + part).avg_fill_price == 180.0077
        odd = r.srv.new_order("AAPL", "SELL", 5, "171")                        # 목록의 값이 같은 체결로 보이지 않으면 쓰지 않는다
        r.srv.fill(odd, 5, "180.05")
        r.srv.script("GET", "/api/v1/orders", lambda s: (200, {"result": {"orders": [
            {**r.srv.orders[odd], "execution": {**r.srv.orders[odd]["execution"], "averageFilledPrice": "180.5"}}], "nextCursor": None, "hasNext": False}}))
        assert r.b.get_order("o:" + odd).avg_fill_price == 180.05
        n = len(r.srv.of("GET", "/api/v1/orders"))
        assert r.b.get_order("o:" + odd).avg_fill_price == 180.05 and len(r.srv.of("GET", "/api/v1/orders")) == n      # 쓰지 않기로 한 것도 다시 묻지 않는다
        won = r.srv.new_order("005930", "SELL", 10, "72000", at=KR_OPEN)        # 원화: 단건 값이 더 자세하면 목록 값으로 바꾸지 않는다
        r.srv.fill(won, 10, "72100.5", at=KR_OPEN)
        r.srv.script("GET", "/api/v1/orders", lambda s: (200, {"result": {"orders": [
            {**r.srv.orders[won], "execution": {**r.srv.orders[won]["execution"], "averageFilledPrice": "72100"}}], "nextCursor": None, "hasNext": False}}))
        assert r.b.get_order("o:" + won).avg_fill_price == 72100.5
        none = r.srv.new_order("AAPL", "SELL", 5, "171")                       # 체결이 없으면 찾을 것도, 비용도 없다
        n = len(r.srv.of("GET", "/api/v1/orders"))
        s = r.b.get_order("o:" + none)
        assert (s.fee, s.tax, s.settle_date, len(r.srv.of("GET", "/api/v1/orders"))) == (None, None, None, n), s


def test_unfilled_day_end_is_expiry_not_user_cancel():
    """토스는 장 마감 자동취소도 CANCELED로 준다. 만료로 바꿔야 엔진이 다음 기회에 다시 낸다."""
    ny = lambda *a: datetime(2026, 12, *a, tzinfo=mh.TZ["US"])      # noqa: E731
    kst = lambda *a: datetime(2026, 12, *a, tzinfo=KST)             # noqa: E731
    for sym, tif, ordered, ended, want in (
            ("AAPL", "CLS", kst(22, 21), ny(22, 16, 0, 5), "expired"),        # LOC가 종가에 못 미침
            ("AAPL", "CLS", kst(22, 21), ny(22, 11), "cancelled"),
            ("AAPL", "DAY", kst(22, 21), ny(22, 18, 0, 2), "expired"),        # 애프터마켓 종료
            ("AAPL", "DAY", kst(22, 21), ny(22, 17), "cancelled"),            # 애프터마켓 도중 = 사람이 취소
            ("005930", "DAY", kst(22, 10), kst(22, 15, 31), "expired"),
            ("005930", "DAY", kst(22, 10), kst(22, 17), "cancelled"),
            ("005930", "DAY", kst(22, 10), kst(22, 20), "expired"),
            ("005930", "DAY", kst(22, 10), kst(22, 14), "cancelled")):
        for calendar_ok in (True, False):                    # 장 운영 정보를 못 받아도 같은 결론
            with Rig(utc(2026, 12, 23, 12)) as r:
                r.b.ping()
                oid = r.srv.new_order(sym, "SELL", 10, "180", tif, at=ordered)
                r.srv.end(oid, at=ended)
                if not calendar_ok:
                    r.srv.scripts[("GET", f"/api/v1/market-calendar/{'KR' if sym[0].isdigit() else 'US'}")] = q = [err(500, "maintenance")] * 3
                assert r.b.get_order("o:" + oid).status == want, (sym, tif, ended)
                if not calendar_ok:
                    q.clear()
    with Rig(utc(2026, 12, 23, 12)) as r:                    # 취소 시각이 없으면 만료라고 지어내지 않는다
        oid = r.srv.new_order("AAPL", "SELL", 10, "180", at=EVENING)
        r.srv.orders[oid]["status"] = "CANCELED"
        s = r.b.get_order("o:" + oid)
        assert s.status == "cancelled" and "알 수 없습니다" in s.message


def test_partial_fill_that_ended():
    """'일부 체결 후 진행 중'과 '일부 체결로 끝남'은 상태값이 같다 — 미체결 목록으로 구분한다."""
    with Rig(US_OPEN) as r:
        oid = r.srv.new_order("AAPL", "SELL", 10, "180", at=EVENING)
        r.srv.fill(oid, 4, 180)
        assert r.b.get_order("o:" + oid).status == "partial"
        # 장중에는 진행 중인지 목록에 묻지 않는다 — 목록을 읽는 것은 체결가를 센트 아래까지 알려고 한 번뿐이다
        assert [(s.query["status"], s.query.get("symbol")) for s in r.srv.of("GET", "/api/v1/orders")] == [("OPEN", "AAPL")]
        r.clock.now = utc(2026, 12, 23, 12)
        assert r.b.get_order("o:" + oid).status == "partial"             # 장이 끝났어도 미체결 목록에 있으면 진행 중
        r.srv.orders[oid]["closed"] = True
        s = r.b.get_order("o:" + oid)
        assert (s.status, s.filled_qty) == ("expired", 4)
        r.srv.orders[oid]["canceledAt"] = iso(US_OPEN)
        assert r.b.get_order("o:" + oid).status == "cancelled"


# ================================================================ 조건주문 등록
def test_protect_bodies():
    with Rig() as r:
        put = lambda **k: (r.b.place_protect(protect(**k)), posts(r, "/api/v1/conditional-orders")[-1].body)      # noqa: E731
        ack, b = put()
        assert (ack.status, ack.order_id) == (B.ST_NEW, "c:conditional-id-1")
        assert b == {"clientOrderId": T.client_order_id(protect().client_key), "symbol": "AAPL", "type": "SINGLE", "quantity": "10", "orderType": "LIMIT",
                     "expireDate": "2027-06-20", "first": {"orderSide": "SELL", "triggerPrice": "170.00", "orderPrice": "161.50"}}
        _, b = put(stop_trigger=None, stop_limit=None, tp_trigger=200.0, tp_limit=200.0, client_key="b")
        assert b["type"] == "SINGLE" and b["first"] == {"orderSide": "SELL", "triggerPrice": "200.00", "orderPrice": "200.00"}
        _, b = put(tp_trigger=200.0, tp_limit=200.0, client_key="c")          # OCO: first = 익절, second = 손절
        assert b["type"] == "OCO" and (b["first"]["triggerPrice"], b["second"]["triggerPrice"], b["second"]["orderPrice"]) == ("200.00", "170.00", "161.50")
        assert set(b) == set(FX["conditional_create"]["request"]["oco"]) and "confirmHighValueOrder" not in b
        _, b = put(market="KR", ticker="005930", stop_trigger=68000.0, stop_limit=None, client_key="d")
        assert b["orderType"] == "MARKET" and b["first"] == {"orderSide": "SELL", "triggerPrice": "68000"}
        assert set(b) == set(FX["conditional_create"]["request"]["singleMarket"])


def test_protect_refused_without_sending():
    kr = dict(market="KR", ticker="005930")
    with Rig() as r:
        raises(B.NotSupported, r.b.place_protect, protect(stop_limit=None))               # 미국 손절은 지정가만
        for bad, words, reason in (
                (protect(client_key=""), "주문 키", ""), (protect(expires=date(2026, 12, 21)), "1년 안", ""), (protect(expires=date(2027, 12, 23)), "1년 안", ""),
                (protect(stop_limit=170.0), "낮아야", ""), (protect(stop_trigger=None, stop_limit=None, tp_trigger=200.0, tp_limit=199.0), "이상이어야", ""),
                (protect(**kr, stop_trigger=68050.0, stop_limit=None), "호가단위", ""), (protect(qty=0), "qty", ""),
                # SINGLE에는 방향이 없다: 이미 손절가 아래인데 걸면 '올라오면 매도'가 되어 손절이 아니게 된다
                (protect(stop_trigger=190.0, stop_limit=180.5), "이미 손절", B.REJ_ALREADY_MET), (protect(stop_trigger=185.7, stop_limit=176.0), "이미 손절", B.REJ_ALREADY_MET),
                (protect(stop_trigger=None, stop_limit=None, tp_trigger=185.0, tp_limit=185.0), "이미 익절", B.REJ_ALREADY_MET),
                (protect(tp_trigger=180.0, tp_limit=180.0), "이미 익절", B.REJ_ALREADY_MET)):
            ack = r.b.place_protect(bad)
            assert (ack.status, ack.reason) == (B.ST_REJECTED, reason) and words in ack.message, ack
        r.srv.script("GET", "/api/v1/prices", *[TIMEOUT] * 3)                             # 현재가를 모르면 방향을 보장할 수 없다
        assert r.b.place_protect(protect()).status == B.ST_REJECTED
        assert not posts(r, "/api/v1/conditional-orders")
        assert r.b.place_protect(protect(expires=date(2027, 12, 22))).status == B.ST_NEW  # 정확히 1년은 된다


def test_protect_rejections_and_lost_reply():
    path = "/api/v1/conditional-orders"
    with Rig() as r:
        for resp, reason in ((err(422, "condition-already-met"), B.REJ_ALREADY_MET), (err(422, "duplicate-conditional-order"), B.REJ_DUPLICATE),
                             (err(422, "prerequisite-required"), B.REJ_AUTH), (err(403, "ip-not-allowed"), B.REJ_AUTH), (official("conditional_create", "404 stock-not-found"), "")):
            r.srv.script("POST", path, resp)
            ack = r.b.place_protect(protect())
            assert (ack.status, ack.reason) == (B.ST_REJECTED, reason), ack
        r.srv.script("POST", path, "lost", TIMEOUT)
        ack = r.b.place_protect(protect())
        assert ack.status == B.ST_NEW and len(r.srv.groups) == 1                          # 유실 → 같은 키로 확인, 한 건뿐
        for code in ("duplicate-conditional-order", "condition-already-met"):              # 앞선 등록이 살아 있거나 이미 발동했을 수 있다
            r.srv.script("POST", path, TIMEOUT, err(422, code))
            assert r.b.place_protect(protect(client_key=code)).status == B.ST_UNKNOWN


# ================================================================ 조건주문 상태
def test_refusals_caused_by_our_own_cleanup():
    no_qty = err(422, "insufficient-sellable-quantity")
    with Rig() as r:                                         # 방금 조건주문을 지웠는데 잠긴 수량이 아직 안 풀렸다 → 기다렸다 새 키로
        assert r.b.cancel_order("c:" + put(r)).status == B.ST_CANCELLED
        r.srv.script("POST", "/api/v1/orders", no_qty, no_qty)
        ack = r.b.place_order(order())
        keys = [s.body["clientOrderId"] for s in posts(r)]
        assert ack.status == B.ST_NEW and len(set(keys)) == 3 and [s for s in r.sleeps if s >= 1][-2:] == [1.0, 2.0] and len(r.srv.orders) == 1
        r.srv.script("POST", "/api/v1/orders", *[no_qty] * 4)
        ack = r.b.place_order(order(client_key="b"))
        assert (ack.status, ack.reason) == (B.ST_REJECTED, B.REJ_QTY) and len(posts(r)) == 7      # 끝내 모자라면 그대로 알린다
        r.srv.script("POST", "/api/v1/orders", no_qty, "lost", *[TIMEOUT] * 3)
        assert r.b.place_order(order(client_key="c")).status == B.ST_UNKNOWN                      # 다시 낸 것의 답을 잃으면 결과 불명
        r.clock.sleep(121)
        n = len(posts(r))
        r.srv.script("POST", "/api/v1/orders", no_qty)
        assert r.b.place_order(order(client_key="d")).status == B.ST_REJECTED and len(posts(r)) == n + 1
    with Rig() as r:                                         # 거둔 것이 없으면 기다리지 않는다
        r.srv.script("POST", "/api/v1/orders", no_qty)
        assert r.b.place_order(order()).reason == B.REJ_QTY and len(posts(r)) == 1
    for mine, ended in ((True, True), (True, False), (False, True)):
        with Rig(US_OPEN) as r:                              # 만든 주문이 끝났는데 목록에 남은 OCO가 새 OCO를 막는다 → 우리 것일 때만 지운다
            cid = put(r, **OCO) if mine else r.srv.new_group({**posts_body(OCO), "quantity": "10"})
            oid = r.srv.fire(cid)
            if ended:
                r.srv.end(oid)
            ack = r.b.place_protect(protect(**OCO, client_key="again"))
            assert (ack.status == B.ST_NEW) == (cid not in r.srv.groups) == (mine and ended), (mine, ended)
            assert ack.status == B.ST_NEW or ack.reason == B.REJ_DUPLICATE


def posts_body(k):
    q = protect(**k)
    leg = lambda t, p: {"orderSide": "SELL", "triggerPrice": f"{t:.2f}", "orderPrice": f"{p:.2f}"}        # noqa: E731
    return {"symbol": q.ticker, "type": "OCO", "orderType": "LIMIT", "expireDate": q.expires.isoformat(), "first": leg(q.tp_trigger, q.tp_limit), "second": leg(q.stop_trigger, q.stop_limit)}


def put(r, **k):
    ack = r.b.place_protect(protect(**k))
    assert ack.status == B.ST_NEW, ack
    return ack.order_id[2:]


OCO = dict(tp_trigger=200.0, tp_limit=200.0)


def test_official_conditional_example():
    with Rig() as r:
        g = FX["conditional_get"]["ok"]["example"]["result"]
        r.srv.groups[g["conditionalOrderId"]] = g
        s = r.b.get_order("c:" + g["conditionalOrderId"])
        assert (s.status, s.market, s.ticker, s.side, s.qty, s.order_type) == ("new", "KR", "005930", "sell", 100, "protect")
        assert (s.stop_trigger, s.tp_trigger, s.leg, s.child_order_id, s.submitted_at) == (295.0, 305.0, "", "", utc(2026, 6, 12))


def test_protect_watching_states():
    with Rig() as r:
        a, b = put(r), put(r, stop_trigger=None, stop_limit=None, **OCO, client_key="b")
        assert (r.b.get_order("c:" + a).stop_trigger, r.b.get_order("c:" + a).tp_trigger) == (170.0, None)     # 단일은 가격으로 방향을 읽는다
        assert (r.b.get_order("c:" + b).stop_trigger, r.b.get_order("c:" + b).tp_trigger) == (None, 200.0)
        k = put(r, market="KR", ticker="005930", stop_trigger=68000.0, stop_limit=None, client_key="k")
        assert r.b.get_order("c:" + k).stop_trigger == 68000.0                                                # 시장가 = 손절
        for raw, want, words in (("PAUSED", "new", "일시중지"), ("ORDERING", "new", "만드는 중"), ("EXPIRED", "expired", "만료일"),
                                 ("ORDERED", "unknown", "주문번호가 없습니다"), ("COMPLETED", "unknown", "주문번호가 없습니다"),
                                 ("CANCELED", "cancelled", "취소"), ("BRAND_NEW", "unknown", "모르는")):
            r.srv.groups[a]["status"] = raw
            s = r.b.get_order("c:" + a)
            assert s.status == want and words in s.message and s.filled_qty == 0, (raw, s)
        assert set(FX["conditional_status"]) == {"WATCHING", "PAUSED", "ORDERING", "ORDERED", "COMPLETED", "EXPIRED"}


def test_protect_fired_follows_child():
    for leg, name, px in (("first", B.LEG_TP, 200.0), ("second", B.LEG_STOP, 161.5)):
        for group_status in ("ORDERED", "COMPLETED"):
            with Rig(US_OPEN) as r:
                cid = put(r, **OCO)
                oid = r.srv.fire(cid, leg, group_status)
                s = r.b.get_order("c:" + cid)
                assert (s.status, s.leg, s.child_order_id, s.limit_price, s.order_id) == ("new", name, "o:" + oid, px, "c:" + cid)
                r.srv.fill(oid, 4, px)
                s = r.b.get_order("c:" + cid)
                assert (s.status, s.filled_qty, s.avg_fill_price, s.qty) == ("partial", 4, px, 10)
                at = utc(2026, 12, 22, 19, 30)
                r.srv.fill(oid, 10, px + 0.25, at)
                s = r.b.get_order("c:" + cid)
                assert (s.status, s.filled_qty, s.avg_fill_price, s.updated_at) == ("filled", 10, px + 0.25, at)
                f = r.b.list_fills(date(2026, 12, 22))
                assert [(y.order_id, y.qty) for y in f] == [("o:" + oid, 10)] and s.child_order_id == f[0].order_id      # 엔진이 대조하는 번호


def test_protect_child_ended_or_ambiguous():
    with Rig(US_OPEN) as r:
        cid = put(r)
        oid = r.srv.fire(cid)
        r.clock.now = utc(2026, 12, 23, 12)
        r.srv.end(oid, at=datetime(2026, 12, 22, 18, 0, 3, tzinfo=mh.TZ["US"]))
        s = r.b.get_order("c:" + cid)
        assert (s.status, s.leg, s.child_order_id) == ("expired", B.LEG_STOP, "o:" + oid)       # 발동했지만 지정가에 못 팔고 장 종료
        r.srv.end(oid, "REJECTED")
        assert r.b.get_order("c:" + cid).status == "rejected"
        g = r.srv.groups[cid]
        g["status"] = "WATCHING"                                                              # 주문 처리 실패 → 감시로 복귀(공식 문서)
        s = r.b.get_order("c:" + cid)
        assert (s.status, s.leg) == ("new", "") and "다시 감시" in s.message
        r.srv.fill(oid, 3, 161.5)
        s = r.b.get_order("c:" + cid)
        assert s.status == "unknown" and "앱에서 확인" in s.message
        g["status"] = "ORDERED"
        del r.srv.orders[oid]
        s = r.b.get_order("c:" + cid)
        assert (s.status, s.leg) == ("unknown", B.LEG_STOP)
    with Rig(US_OPEN) as r:                                                                   # 어느 쪽인지 모르면 지어내지 않는다
        cid = put(r, **OCO)
        r.srv.fire(cid, "first"), r.srv.fire(cid, "second")
        s = r.b.get_order("c:" + cid)
        assert (s.status, s.leg) == ("unknown", "") and "두 조건 모두" in s.message


def test_protect_gone():
    with Rig() as r:
        cid = put(r)
        r.b.get_order("c:" + cid)
        del r.srv.groups[cid]                                # 사용자가 토스 앱에서 취소
        s = r.b.get_order("c:" + cid)                        # 등록한 지 2분이 안 됐다 → 목록 반영이 늦는 것일 수 있어 취소로 단정하지 않는다
        assert (s.status, s.ticker, s.qty) == ("unknown", "AAPL", 10) and "아직 조회되지 않습니다" in s.message
        r.clock.sleep(121)
        s = r.b.get_order("c:" + cid)
        assert (s.status, s.ticker, s.qty, s.filled_qty) == ("cancelled", "AAPL", 10, 0) and "앱에서 취소" in s.message
        s = r.broker(http=r.connect()).get_order("c:" + cid)      # 다른 프로세스: 종목 정보는 모르지만 상태는 같다
        assert (s.status, s.ticker) == ("cancelled", "")
        r.srv.script("GET", f"/api/v1/conditional-orders/{cid}", err(404, "edge-blocked"))
        raises(B.BrokerError, r.b.get_order, "c:" + cid)
    with Rig() as r:                                         # 막 등록해 상세 조회가 늦는 것뿐이면 취소로 읽지 않는다
        cid = put(r)
        r.srv.script("GET", f"/api/v1/conditional-orders/{cid}", official("conditional_modify", "404 conditional-order-not-found"))
        assert r.b.get_order("c:" + cid).status == "new"
        oid = r.srv.fire(cid)                                # 발동한 것을 본 뒤 사용자가 앱에서 조건주문만 지웠다
        r.b.get_order("c:" + cid)
        del r.srv.groups[cid]
        s = r.b.get_order("c:" + cid)
        assert (s.status, s.leg, s.child_order_id) == ("new", B.LEG_STOP, "o:" + oid)      # 매도 주문은 살아 있다


def journaled(r, cid, req, **state):
    """엔진 저널에 적힌 우리 조건주문 + 그 저널을 읽는 새 프로세스의 어댑터."""
    w = World(now=r.clock.now, holdings=[])
    w.clock = r.clock
    j = w.eng().journal
    j.begin(req.client_key, market=req.market, ticker=req.ticker, kind="protect", auto=True, resting=True, request=req.to_dict())
    j.append("submit", req.client_key, status="new", order_id="c:" + cid)
    if state:
        j.append("state", req.client_key, **state)
    return w, T.TossBroker(w.cfg, clock=r.clock, http=r.connect(), account_seq="")


def test_single_stop_is_read_by_our_own_request():
    """앱에서 우리 손절의 주문가를 감시가와 같게 고치면 응답만으로는 익절과 구분되지 않는다."""
    with Rig() as r:
        cid = put(r)
        w, other = journaled(r, cid, protect())
        r.srv.groups[cid]["first"].update(triggerPrice="176.00", orderPrice="176.00")
        for b in (r.b, other):
            s = b.get_order("c:" + cid)
            assert (s.stop_trigger, s.tp_trigger) == (176.0, None) and b.list_protects()[0].stop_trigger == 176.0
        oid = r.srv.fire(cid)
        assert other.get_order("c:" + cid).leg == r.b.get_order("c:" + cid).leg == B.LEG_STOP
        assert r.broker(http=r.connect()).get_order("c:" + cid).leg == B.LEG_TP     # 저널이 없으면(앱에서 만든 것) 추측뿐이다
        later = put(r, client_key="later")                   # 감시처럼 오래 떠 있는 프로세스: 그 뒤 화면이 건 것도 저널에서 찾는다
        j = w.eng().journal
        j.begin("later", market="US", ticker="AAPL", kind="protect", request=protect(client_key="later").to_dict())
        j.append("submit", "later", status="new", order_id="c:" + later)
        r.srv.groups[later]["first"]["orderPrice"] = "170.00"
        assert other.get_order("c:" + later).stop_trigger == 170.0
        for broken in (lambda f: f.write_bytes(b"\xff" * 10), lambda f: (f.unlink(), f.mkdir())):      # 저널을 읽을 수 없어도 조회는 된다
            broken(w.cfg.journal_path)
            assert T.TossBroker(w.cfg, clock=r.clock, http=r.connect(), account_seq="").get_order("c:" + cid).child_order_id == "o:" + oid


def test_vanished_conditional_is_traced_to_its_order():
    """발동해 매도 주문을 만든 뒤 사라진 조건주문을 '취소됨'으로 읽으면 체결을 잃는다. 다른 프로세스는 저널로 그것이 무엇이었는지 안다."""
    def case(req, make, now=US_OPEN, **state):
        with Rig(now) as r:
            cid = put(r, **{k: getattr(req, k) for k in ("stop_trigger", "stop_limit", "tp_trigger", "tp_limit")})
            _, b = journaled(r, cid, req, **state)
            r.clock.sleep(300)
            oid = make(r)
            r.srv.groups.pop(cid)
            s = b.get_order("c:" + cid)
            assert state or s.child_order_id in ("", f"o:{oid}")
            return s.status, s.leg, s.filled_qty, bool(s.child_order_id)
    stop, oco = protect(), protect(**OCO)
    sell = lambda price, filled=0, qty=10, **k: lambda r: (oid := r.srv.new_order("AAPL", "SELL", qty, price, **k), filled and r.srv.fill(oid, filled, 165))[0]    # noqa: E731
    assert case(stop, lambda r: None) == ("cancelled", "", 0, False)
    assert case(stop, sell("161.50")) == ("new", "stop", 0, True)                        # 살아 있는 매도 주문
    assert case(stop, sell("161.50", 10)) == ("filled", "stop", 10, True)
    assert case(stop, lambda r: (oid := sell("161.50", 4)(r), r.srv.end(oid, at=utc(2026, 12, 22, 23)))[0]) == ("expired", "stop", 4, True)
    assert case(oco, sell("200.00", 10)) == ("filled", "tp", 10, True)
    assert case(oco, sell("200.00")) == ("cancelled", "", 0, False)                      # 직접 낸 익절가 매도와 구분되지 않는다
    msft = lambda r: r.srv.fill(r.srv.new_order("MSFT", "SELL", 10, "161.50"), 10, 165)       # noqa: E731
    for other in (sell("161.50", 10, qty=9), sell("160.00", 10), sell("161.50", 10, at=utc(2026, 12, 22, 14)), msft):      # 수량·가격·종목이 다르거나 먼저 낸 주문
        assert case(stop, other)[0] == "cancelled"
    assert case(stop, sell("161.50", 10), status="new", leg="stop", child_order_id="o:order-id-9")[0] == "unknown"      # 저널이 아는 번호를 먼저 쓴다
    with Rig(US_OPEN) as r:                                  # 우리가 따로 낸 매도는 그 조건주문의 것이 아니다
        cid = put(r)
        w, b = journaled(r, cid, protect())
        j = w.eng().journal
        j.begin("manual:x", market="US", ticker="AAPL", kind="manual", request=order(client_key="manual:x").to_dict())
        r.clock.sleep(300)
        j.append("submit", "manual:x", status="new", order_id="o:" + r.srv.new_order("AAPL", "SELL", 10, "161.50"))
        r.srv.groups.pop(cid)
        assert b.get_order("c:" + cid).status == "cancelled"


def test_stop_registered_on_the_wrong_side():
    """현재가 확인과 등록 사이에 가격이 손절가를 지나면 '오르면 매도'로 걸린다(단일에는 방향 항목이 없다)."""
    path = "/api/v1/conditional-orders"

    def drop(r, then=lambda cid: None):
        def reply(s):
            out = r.srv.handle(s)
            r.srv.prices["AAPL"] = ("169.90", "USD")
            then(next(iter(r.srv.groups)))
            return out
        r.srv.script("POST", path, reply)
    with Rig(US_OPEN) as r:
        drop(r)
        ack = r.b.place_protect(protect())
        assert (ack.status, ack.reason) == (B.ST_REJECTED, B.REJ_ALREADY_MET) and not r.srv.groups       # 거두고, 엔진이 바로 팔게 한다
    with Rig(US_OPEN) as r:                                  # 제대로 발동했으면 그대로 둔다
        drop(r, r.srv.fire)
        assert r.b.place_protect(protect()).status == B.ST_NEW and r.srv.groups
    with Rig(US_OPEN) as r:                                  # 지우는 순간 발동해 주문이 남았으면 그 주문을 따라간다
        drop(r)
        cid = "conditional-id-1"
        r.srv.script("DELETE", f"{path}/{cid}", lambda s: (r.srv.fill(r.srv.fire(cid), 10, 169.8), r.srv.handle(s))[1])
        ack = r.b.place_protect(protect())
        s = r.b.get_order(ack.order_id)
        assert ack.status == B.ST_NEW and not r.srv.groups and (s.status, s.leg, s.filled_qty) == ("filled", B.LEG_STOP, 10)
    with Rig(US_OPEN) as r:                                  # 확인하지 못하면 등록된 것으로 둔다
        drop(r)
        r.srv.script("GET", f"{path}/conditional-id-1", *[TIMEOUT] * 3)
        assert r.b.place_protect(protect()).status == B.ST_NEW and r.srv.groups


def test_list_protects_includes_app_made():
    leg = lambda **k: {"type": "STOP", "status": "WATCHING", "orderSide": "SELL", "triggerPrice": None, "targetProfitRate": None,     # noqa: E731
                       "orderPrice": None, "triggeredOrderId": None, **k}
    with Rig(US_OPEN) as r:
        put(r, **OCO)
        base = dict(status="WATCHING", symbol="AAPL", market="US", quantity="5", orderType="LIMIT", expireDate="2027-01-10", createdAt="2026-12-01T09:00:00+09:00")
        r.srv.groups["app-rate"] = {**base, "conditionalOrderId": "app-rate", "type": "OCO", "first": leg(type="PROFIT_RATE", targetProfitRate="10.5", orderPrice="205"),
                                    "second": leg(type="PROFIT_RATE", targetProfitRate="-5", orderPrice="160")}
        r.srv.groups["app-oto"] = {**base, "conditionalOrderId": "app-oto", "type": "OTO", "first": leg(orderSide="BUY", triggerPrice="150", orderPrice="150"),
                                   "second": leg(status="HOLDING", triggerPrice="170", orderPrice="170")}
        r.srv.groups["app-buy"] = {**base, "conditionalOrderId": "app-buy", "type": "SINGLE", "second": None, "first": leg(orderSide="BUY", triggerPrice="150", orderPrice="150")}
        r.srv.groups["app-stop"] = {**base, "conditionalOrderId": "app-stop", "type": "SINGLE", "second": None, "first": leg(triggerPrice="160", orderPrice="159")}
        r.srv.groups["app-tp"] = {**base, "conditionalOrderId": "app-tp", "type": "SINGLE", "second": None, "first": leg(triggerPrice="210", orderPrice="210")}
        fired = put(r, client_key="f")
        oid = r.srv.fire(fired)
        rows = {s.order_id: s for s in r.b.list_protects()}           # 2건씩 3쪽을 끝까지 읽는다. 매수만 하는 것은 '두 번 팔릴' 일이 없어 뺀다
        assert len(rows) == 6 and "c:app-buy" not in rows and all(s.status == "new" and s.order_type == "protect" for s in rows.values())
        s = rows["c:app-rate"]
        assert (s.stop_trigger, s.tp_trigger, s.side) == (None, None, "sell") and "10.5%" in s.message
        s = rows["c:app-oto"]
        assert (s.side, s.stop_trigger, s.tp_trigger) == ("sell", None, 170.0) and "OTO" in s.message
        assert [(rows[f"c:app-{x}"].stop_trigger, rows[f"c:app-{x}"].tp_trigger) for x in ("stop", "tp")] == [(160.0, None), (None, 210.0)]      # 우리 것이 아니면 가격으로 추측
        s = r.b.get_order("c:app-buy")
        assert s.side == "buy" and s.stop_trigger is None
        assert (rows["c:" + fired].leg, rows["c:" + fired].child_order_id) == (B.LEG_STOP, "o:" + oid)
        assert not [s for s in r.srv.of("GET") if s.path == f"/api/v1/orders/{oid}"]      # 목록은 자식 주문까지 조회하지 않는다


# ================================================================ 취소
def test_cancel_order():
    with Rig() as r:
        oid = r.b.place_order(order()).order_id
        ack = r.b.cancel_order(oid)
        assert (ack.status, ack.order_id) == (B.ST_CANCELLED, oid) and r.srv.of("POST", f"/api/v1/orders/{oid[2:]}/cancel")[0].body == {}
        ack = r.b.cancel_order(oid)                          # 이미 취소됨 → 조회로 확인한 최종 상태
        assert ack.status == B.ST_CANCELLED
        oid = r.b.place_order(order(client_key="b")).order_id
        r.srv.fill(oid[2:], 10, 181)
        assert r.b.cancel_order(oid).status == B.ST_FILLED
        assert r.b.cancel_order("o:none").code == "order-not-found"
    with Rig() as r:
        oid = r.b.place_order(order()).order_id
        path = f"/api/v1/orders/{oid[2:]}/cancel"

        def pending(s):                                      # 200은 '접수'일 뿐이다
            r.srv.orders[oid[2:]]["status"] = "PENDING_CANCEL"
            return 200, {"result": {"orderId": "cancel-request-id"}}
        r.srv.script("POST", path, pending)
        ack = r.b.cancel_order(oid)
        assert ack.status == B.ST_NEW and "처리 중" in ack.message
        for resp, want, reason in ((official("order_cancel", "409 already-processing"), B.ST_UNKNOWN, ""), (official("order_cancel", "422 cancel-restricted"), B.ST_REJECTED, ""),
                                   (official("order_cancel", "422 order-hours-closed"), B.ST_REJECTED, B.REJ_SESSION), (TIMEOUT, B.ST_UNKNOWN, "")):
            n = len(r.srv.of("POST", path))
            r.srv.script("POST", path, resp)
            ack = r.b.cancel_order(oid)
            assert (ack.status, ack.reason) == (want, reason) and len(r.srv.of("POST", path)) == n + 1, ack      # 취소는 다시 보내지 않는다
        r.srv.script("POST", path, "lost")                   # 응답은 잃었지만 취소됨 → 조회로 확인
        assert r.b.cancel_order(oid).status == B.ST_CANCELLED


def test_cancel_protect_watching():
    with Rig() as r:
        cid = put(r)
        assert r.b.cancel_order("c:" + cid).status == B.ST_CANCELLED and not r.srv.groups
        n = len(r.srv.sent)
        assert r.b.get_order("c:" + cid).status == "cancelled" and len(r.srv.sent) == n + 1      # 우리가 지운 것은 목록까지 다시 뒤지지 않는다
        assert r.b.cancel_order("c:" + cid).status == B.ST_CANCELLED                            # 두 번 취소해도 안전
        cid = put(r, client_key="b")
        path = f"/api/v1/conditional-orders/{cid}"
        r.srv.script("DELETE", path, official("conditional_delete", "409 already-processing"))
        ack = r.b.cancel_order("c:" + cid)
        assert (ack.status, ack.code) == (B.ST_UNKNOWN, "already-processing") and cid in r.srv.groups
        r.srv.script("DELETE", path, TIMEOUT)
        assert r.b.cancel_order("c:" + cid).status == B.ST_UNKNOWN and len(r.srv.of("DELETE", path)) == 2
        r.srv.script("DELETE", path, "lost")
        assert r.b.cancel_order("c:" + cid).status == B.ST_CANCELLED
        cid = put(r, client_key="c")
        r.srv.groups[cid]["status"] = "EXPIRED"
        assert r.b.cancel_order("c:" + cid).status == B.ST_EXPIRED and cid in r.srv.groups


def test_cancel_protect_after_fire_cancels_child():
    with Rig(US_OPEN) as r:
        cid = put(r, **OCO)
        oid = r.srv.fire(cid, "second")
        r.srv.fill(oid, 4, 161.5)
        ack = r.b.cancel_order("c:" + cid)
        assert ack.status == B.ST_CANCELLED and r.srv.orders[oid]["status"] == "CANCELED" and not r.srv.groups
        seq = [(s.method, s.path) for s in r.srv.sent if s.method != "GET"][-2:]      # 자식 주문부터 — 조건주문을 먼저 지우면 번호를 잃는다
        assert seq == [("POST", f"/api/v1/orders/{oid}/cancel"), ("DELETE", f"/api/v1/conditional-orders/{cid}")]
        s = r.b.get_order("c:" + cid)                        # 기록이 지워진 뒤에도 일부 체결분을 잃지 않는다
        assert (s.status, s.filled_qty, s.leg, s.child_order_id) == ("cancelled", 4, B.LEG_STOP, "o:" + oid)
        assert put(r, **OCO, client_key="again")             # 새 OCO를 다시 걸 수 있다(종목당 1개)
    with Rig(US_OPEN) as r:                                  # 취소하는 사이 전량 체결
        cid = put(r)
        oid = r.srv.fire(cid)
        r.srv.fill(oid, 10, 169)
        assert r.b.cancel_order("c:" + cid).status == B.ST_FILLED and not r.srv.of("DELETE")
        r.srv.groups[cid]["status"] = "WATCHING"             # 체결됐는데 아직 감시 중이면 다시 발동하지 않게 지운다
        assert r.b.cancel_order("c:" + cid).status == B.ST_FILLED and not r.srv.groups and r.b.get_order("c:" + cid).status == "filled"
    with Rig(US_OPEN) as r:                                  # 자식 주문 취소가 확인되지 않으면 확인됐다고 하지 않는다
        cid = put(r)
        oid = r.srv.fire(cid)
        r.srv.script("POST", f"/api/v1/orders/{oid}/cancel", official("order_cancel", "409 already-processing"))
        assert r.b.cancel_order("c:" + cid).status == B.ST_UNKNOWN and cid in r.srv.groups
        r.srv.script("GET", f"/api/v1/conditional-orders/{cid}", lambda s: r.srv.handle(s), *[TIMEOUT] * 3)
        assert r.b.cancel_order("c:" + cid).status == B.ST_UNKNOWN      # 취소를 보낸 뒤의 조회 실패는 예외가 아니라 '확인 안 됨'
        assert r.b.get_order("c:" + cid).status == "cancelled"


def test_cancel_protect_when_the_check_after_deletion_fails():
    """가격이 감시가 근처일 때 지운 뒤의 확인이 실패하면 '취소됨'이라 하지 않는다. 예외도 아니다(호출자가 사용자의 취소로 읽는다)."""
    with Rig(US_OPEN) as r:
        cid = put(r)
        r.srv.prices["AAPL"] = ("170.50", "USD")
        r.srv.script("GET", "/api/v1/orders", *[TIMEOUT] * 3)
        ack = r.b.cancel_order("c:" + cid)
        assert ack.status == B.ST_UNKNOWN and cid not in r.srv.groups
        oid = r.srv.new_order("AAPL", "SELL", 10, "161.50")
        s = r.b.get_order("c:" + cid)                        # 다음 조회가 다시 찾는다
        assert (s.status, s.child_order_id) == ("new", "o:" + oid)
    with Rig(US_OPEN) as r:                                  # 멀면 다시 뒤지지 않는다
        cid = put(r)
        assert r.b.cancel_order("c:" + cid).status == B.ST_CANCELLED and not r.srv.of("GET", "/api/v1/orders")


def test_cancel_protect_while_order_is_being_made():
    with Rig(US_OPEN) as r:
        cid = put(r)
        r.srv.groups[cid].update(status="ORDERING")
        ack = r.b.cancel_order("c:" + cid)
        assert ack.status == B.ST_UNKNOWN and not r.srv.of("DELETE")      # 번호를 모르는 채로 지우면 매도 주문만 남는다
        r.srv.script("GET", f"/api/v1/conditional-orders/{cid}", lambda s: r.srv.handle(s), lambda s: (r.srv.fire(cid), r.srv.handle(s))[1])
        assert r.b.cancel_order("c:" + cid).status == B.ST_CANCELLED and {o["status"] for o in r.srv.orders.values()} == {"CANCELED"}
        r.srv.groups[cid := put(r, client_key="b")].update(status="ORDERED")
        assert r.b.cancel_order("c:" + cid).status == B.ST_UNKNOWN and cid in r.srv.groups


# ================================================================ 잔고·시세·체결
def test_positions_and_sellable():
    with Rig() as r:
        r.srv.holdings["items"][1]["quantity"] = "10.523456"
        r.srv.new_order("AAPL", "SELL", 4, "190"), r.srv.new_order("AAPL", "BUY", 3, "150")
        oid = r.srv.new_order("005930", "SELL", 30, "73000")
        r.srv.fill(oid, 10, 73000)
        k, u = r.b.get_positions()
        assert (k.market, k.ticker, k.qty, k.avg_price, k.sellable_qty, k.name) == ("KR", "005930", 100.0, 65000.0, 80.0, "삼성전자")
        assert (u.market, u.ticker, u.qty, u.avg_price, u.sellable_qty) == ("US", "AAPL", 10.523456, 155.3, 6.523456)
        assert G.g8_qty_match(10.523456, u.qty) is None
        n = len(r.srv.sent)
        r.b.get_positions()
        assert len(r.srv.sent) == n + 2 and not r.srv.of("GET", "/api/v1/sellable-quantity")      # 종목 수와 무관하게 2회
        r.srv.script("GET", "/api/v1/orders", *[TIMEOUT] * 3)
        assert [p.sellable_qty for p in r.b.get_positions()] == [None, None]                      # 모르면 모른다고 한다
        r.srv.holdings = FX["holdings"]["ok"]["emptyHoldings"]["result"]
        assert r.b.get_positions() == []
        r.srv.holdings = {"items": [{"symbol": "AAPL", "marketCountry": "US", "quantity": "?", "averagePurchasePrice": "1"}]}
        raises(B.BrokerError, r.b.get_positions)                                                  # 못 읽은 수량을 0으로 두지 않는다


def test_quote_and_cash():
    with Rig() as r:
        q = r.b.get_quote("KR", "005930")
        assert (q.price, q.ts, q.delayed, q.source) == (72000.0, EVENING, False, "toss") and G.g5_quote(q, r.clock(), 60, 1800) is None
        r.srv.price_ts = lambda: None                        # 체결 시각 없음 → 오래된 시세로 걸러진다
        assert "오래됐습니다" in G.g5_quote(r.b.get_quote("KR", "005930"), r.clock(), 60, 1800)
        r.srv.prices["AAPL"] = ("0", "USD")
        raises(B.BrokerError, r.b.get_quote, "US", "AAPL")
        r.srv.prices["AAPL"] = ("185.7", "KRW")
        assert "통화" in str(raises(B.BrokerError, r.b.get_quote, "US", "AAPL"))
        n = len(r.srv.sent)
        raises(B.BrokerError, r.b.get_quote, "US", "AAPL,MSFT")
        assert len(r.srv.sent) == n and r.b.get_cash() == {"KRW": 5000000.0, "USD": 3500.5}


def test_open_orders():
    with Rig() as r:
        for o in FX["order_list"]["ok"]["pendingMixed"]["result"]["orders"]:
            r.srv.orders[o["orderId"]] = json.loads(json.dumps(o))
        a, b = r.b.list_open_orders()
        assert (a.market, a.side, a.qty, a.filled_qty, a.status, a.limit_price) == ("KR", "buy", 10, 0, "new", 70000.0)
        assert (b.market, b.side, b.qty, b.filled_qty, b.status, b.avg_fill_price) == ("US", "sell", 5, 2, "partial", 185.25)
        assert a.order_id.startswith("o:") and r.b.get_order(a.order_id).ticker == "005930"
        r.srv.orders[r.srv.new_order("AAPL", "SELL", "10.5", None)]["status"] = "PENDING"
        assert r.b.list_open_orders()[-1].qty == 10.5        # 앱의 소수점 주문을 10주짜리로 오인하지 않는다


def test_fills_aggregated_per_order():
    with Rig(utc(2026, 12, 23, 3)) as r:
        ids = []
        for i in range(5):                                   # 종료 목록 3쪽
            ids.append(r.srv.new_order("AAPL", "SELL", 10, "180", at=EVENING))
            r.srv.fill(ids[-1], 10, 180 + i, at=US_OPEN)
        part = r.srv.new_order("005930", "SELL", 10, "72000", at=KR_OPEN)
        r.srv.fill(part, 3, 72100, at=KR_OPEN)
        old = r.srv.new_order("AAPL", "SELL", 1, "180", at=utc(2026, 12, 21, 12))
        r.srv.fill(old, 1, 179, at=utc(2026, 12, 21, 15))
        r.srv.orders[r.srv.new_order("AAPL", "SELL", 10, "180")].update(status="CANCEL_REJECTED", execution=r.srv.orders[ids[0]]["execution"])
        fs = r.b.list_fills(date(2026, 12, 22))
        assert sorted(f.order_id for f in fs) == sorted("o:" + i for i in ids + [part])
        f = next(f for f in fs if f.order_id == "o:" + part)
        assert (f.market, f.side, f.qty, f.price, f.trade_date) == ("KR", "sell", 3, 72100.0, date(2026, 12, 22))
        assert {s.query.get("from") for s in r.srv.of("GET", "/api/v1/orders") if s.query["status"] == "CLOSED"} == {"2026-12-15"}
        assert "o:" + old in [f.order_id for f in r.b.list_fills(date(2026, 12, 21))]
        r.srv.script("GET", "/api/v1/orders", (200, FX["order_list"]["ok"]["empty"]), *[(200, FX["order_list"]["ok"]["completedWithNextPage"])] * 2)
        assert "끝까지" in str(raises(B.BrokerError, r.b.list_fills, date(2026, 3, 1)))      # 같은 커서가 반복되면 일부만 보고 끝내지 않는다
    with Rig(US_OPEN) as r:                                  # 두 목록을 읽는 사이에 체결된 주문을 놓치지 않는다
        oid = r.srv.new_order("AAPL", "SELL", 10, "180")
        r.srv.script("GET", "/api/v1/orders", lambda s: (copy.deepcopy(r.srv.handle(s)), r.srv.fill(oid, 10, 181))[0])
        assert [(f.order_id, f.qty) for f in r.b.list_fills(date(2026, 12, 22))] == [("o:" + oid, 10)]


def test_trade_date():
    for m, at, want in (("US", utc(2026, 12, 22, 21), "2026-12-22"), ("US", utc(2026, 12, 23, 0, 59), "2026-12-22"), ("US", utc(2026, 12, 23, 1), "2026-12-23"),
                        ("US", utc(2026, 7, 1, 0), "2026-07-01"), ("KR", utc(2026, 12, 22, 15, 1), "2026-12-23")):
        assert T.trade_date(m, at).isoformat() == want, at


# ================================================================ 연결 점검·능력표
def test_connection_report():
    with Rig() as r:
        put(r)
        rep = r.b.connection_report()
        assert rep["ok"] and rep["errors"] == [] and all(isinstance(v, str) for k, v in rep.items() if k not in ("ok", "errors"))
        assert rep["계좌"] == "****8901" and rep["보유 종목"] == "2종목(국내 1, 미국 1)" and rep["현금"] == "5,000,000원 · $3,500.50"
        assert "72,000원" in rep["시세"] and "매도 조건주문 1건" in rep["조건주문"] and "AAPL 보유 10주·토스의 매도 가능 10주" in rep["조건주문"]
        assert "2026-12-22 12/22 23:30~06:00 · 내장 달력과 일치" == rep["미국 장 시간"] and "일치" in rep["국내 장 시간"]
        r.srv.script("GET", "/api/v1/sellable-quantity", (200, {"result": {"sellableQuantity": "0"}}))
        assert "계산 10주와 다름" in r.b.connection_report()["조건주문"]              # 조건주문이 수량을 잠그면 여기서 드러난다
        paused, fired = put(r, client_key="p"), put(r, client_key="f")
        r.srv.groups[paused]["status"] = "PAUSED"
        r.srv.orders.pop(r.srv.fire(fired))
        assert r.b.connection_report()["조건주문"].startswith("매도 조건주문 3건(발동 1, 일시중지 1)")
        del r.srv.groups[paused], r.srv.groups[fired]
        assert not [s for s in r.srv.sent if s.method != "GET" and s.path not in ("/oauth2/token", "/api/v1/conditional-orders")]
        cal = r.srv.calendar("KR", date(2026, 12, 22))
        cal["nextBusinessDay"] = {"date": "2026-12-24", "integrated": cal["today"]["integrated"]}      # 토스: 12/23 임시 휴장
        r.srv.script("GET", "/api/v1/market-calendar/KR", (200, {"result": cal}))
        rep = r.b.connection_report()
        assert rep["ok"] and rep["국내 장 시간"].startswith("⚠️") and "2026-12-23 토스 휴장" in rep["국내 장 시간"]
    with Rig() as r:
        r.srv.script("POST", "/oauth2/token", official("token", "403 access_denied"))
        rep = r.b.connection_report()
        assert not rep["ok"] and "허용 IP" in rep["errors"][0] and set(rep) == {"ok", "errors", "토큰"}
        r.srv.script("GET", "/api/v1/holdings", *[err(500, "maintenance")] * 3)
        rep = r.b.connection_report()                        # 한 항목이 실패해도 나머지는 본다
        assert not rep["ok"] and len(rep["errors"]) == 1 and "점검" in rep["보유 종목"] and rep["현금"].startswith("5,000,000원")


def test_report_reaches_cli_and_screen():
    """``service.broker_check()`` → CLI·화면이 읽는 모양 그대로인가."""
    from screener.trading import service as S
    sys.path.insert(0, str(ROOT / "scripts"))
    import trader

    def cli():
        with contextlib.redirect_stdout(io.StringIO()) as f:
            return trader.main(["broker-check"]), f.getvalue()
    with Rig() as r:
        w = live_world(r)
        S.deps.config, S.deps.broker = lambda: w.cfg, lambda cfg: r.b
        try:
            rep = S.broker_check()
            assert rep["ok"] and rep["report"]["계좌"] == "****8901" and json.dumps(rep, ensure_ascii=False)
            code, out = cli()
            assert code == 0 and "보유 종목: 1종목(국내 0, 미국 1)" in out and "연결 확인됨" in out
            assert S.status(ping=True)["broker"]["message"] == "토스증권 연결됨 · 계좌 ****8901"
            r.srv.script("GET", "/api/v1/accounts", *[err(403, "ip-not-allowed")] * 2)
            assert not S.broker_check()["ok"]
            code, out = cli()
            assert code == 1 and "허용 IP" in out and "연결 확인됨" not in out
        finally:
            S.deps.reset()


def test_official_calendar_examples():
    for m, day in (("KR", date(2026, 3, 25)), ("US", date(2026, 3, 25)), ("KR", date(2026, 5, 5))):
        name = "holidayToday" if day.month == 5 else "businessDay"
        with Rig(datetime(2026, day.month, day.day, 3, tzinfo=timezone.utc)) as r:
            r.srv.script("GET", f"/api/v1/market-calendar/{m}", (200, FX[f"calendar_{m}"]["ok"][name]))
            assert "일치" in r.b._calendar_note(m), (m, day)
    with Rig() as r:                                         # 명세 예시의 애프터마켓 종료(07:00 KST)를 읽는다
        r.srv.script("GET", "/api/v1/market-calendar/US", (200, FX["calendar_US"]["ok"]["businessDay"]))
        assert r.b._after_market_end("US", date(2026, 3, 25), utc(2026, 3, 25, 20)) == utc(2026, 3, 25, 22)


def test_class_share_spelling():
    """장부 BRK-B ↔ 토스 BRK.B(어느 쪽인지 명세에 없다). 표기는 잔고에서 배우고, 보유하지 않으면 시세가 나오는 표기를 찾는다."""
    from screener.broker.alias import AliasBroker

    def alias(r, *book):
        return AliasBroker(r.b, lambda: list(book))
    with Rig(US_OPEN) as r:
        r.srv.holdings["items"][1]["symbol"], r.srv.prices["BRK.B"] = "BRK.B", ("480", "USD")
        r.srv.script("GET", "/api/v1/holdings", *[TIMEOUT] * 3)
        b, sell = alias(r, "US:BRK-B"), order(ticker="BRK-B", limit_price=470.0, when="now")
        raises(B.BrokerError, b.place_order, sell)           # 표기를 못 배웠으면 내지 않는다('없는 종목'으로 확정 거절되면 실패로 센다)
        assert not posts(r)
        assert b.place_order(sell).status == B.ST_NEW and posts(r)[-1].body["symbol"] == "BRK.B" and len(r.srv.of("GET", "/api/v1/holdings")) == 4      # 다시 물어 배운다
        assert [p.ticker for p in b.get_positions()] == ["005930", "BRK-B"] and b.list_open_orders()[0].ticker == "BRK-B"
    with Rig(US_OPEN) as r:                                  # 보유하지 않은 종목
        r.srv.prices["BRK.B"] = ("480", "USD")
        b = alias(r)
        assert b.place_order(order(ticker="BRK-B", side="buy", qty=1, limit_price=481.0, when="now")).status == B.ST_NEW
        assert posts(r)[-1].body["symbol"] == "BRK.B" and b.get_quote("US", "BRK/B").ticker == "BRK/B"
        assert raises(B.BrokerError, b.get_quote, "US", "ZZZ-A").code == "stock-not-found"
        r.srv.script("GET", "/api/v1/prices", *[TIMEOUT] * 3)
        raises(B.BrokerError, alias(r).place_order, order(ticker="BF-B", side="buy", limit_price=50.0, when="now"))
        assert len(posts(r)) == 1
        n = len(r.srv.sent)
        assert alias(r).get_quote("US", "AAPL").price == 185.7 and len(r.srv.sent) == n + 1      # 구분 기호가 없으면 아무것도 더 묻지 않는다


def test_capabilities_match_contract():
    c, both = T.TOSS_CAPS, {"KR": True, "US": True}
    assert T.TossBroker(None, http=object.__new__(_NoHttp)).capabilities() is c and T.TossBroker.name == "toss" and T.TossBroker.mode == "live"
    assert c.market_order == c.server_protect == both and c.sellable_qty and c.markets == ("KR", "US")
    assert not any(c.next_open_market.values()) and c.next_open_limit == c.close_auction_limit == {"KR": False, "US": True}
    assert c.protect_stop_market == {"KR": True, "US": False} and any("프리마켓" in n for n in c.notes)


class _NoHttp:
    memo: dict = {}


# ================================================================ 비밀값
def test_no_secret_leaks_anywhere():
    """서버가 비밀값을 되돌려 줘도 예외·메시지·raw·로그·repr 어디에도 남지 않는다(로그는 Rig가 확인)."""
    with Rig() as r:
        r.b.ping()
        leak = f"token {r.srv.valid} id {CLIENT} secret {SECRET} account {ACCOUNT_NO}"
        out = [repr(r.b), repr(r.http), repr(r.http.clean), repr(vars(r.http)["clean"])]
        r.srv.script("POST", "/api/v1/orders", err(422, "brand-new-code", leak, accountNo=ACCOUNT_NO, hint=leak))
        r.srv.script("POST", "/api/v1/conditional-orders", (422, {"error": {"requestId": SECRET, "code": CLIENT, "message": "", "data": {"field": leak}}}))
        r.srv.script("GET", "/api/v1/prices", *[x.ConnectionError(leak)] * 3)
        out += [repr(r.b.place_order(order())), repr(r.b.place_protect(protect()))]
        out.append(repr(r.b.place_protect(protect())))
        r.srv.script("GET", "/api/v1/holdings", err(400, "brand-new-code", leak, hint=leak, accountNo="example-acct-9999"))
        for fn in (r.b.get_positions, lambda: r.broker(http=r.connect(secret="wrong-" + SECRET)).get_order("o:x")):
            r.path.unlink(missing_ok=True)
            r.srv.valid = None
            e = raises(B.BrokerError, fn)
            out += [str(e), repr(e), repr(e.args), repr(getattr(e, "reply", None)), repr(e.__context__), repr(e.__cause__)]
        r.srv.script("POST", "/api/v1/orders", *[x.ReadTimeout(leak)] * 4)
        out += [repr(r.b.place_order(order(client_key="b"))), json.dumps(r.b.connection_report(), ensure_ascii=False)]
        text = "\n".join(out)
        no_secret(text, r.srv)
        assert "***" in text and "requestId" in text and "wrong-" not in text and "example-acct-9999" not in text


# ================================================================ 설정·팩토리
LIVE = {"TRADING_MODE": "live", "TRADING_LIVE_ACK": "REAL-MONEY", **KEYS}


def test_config():
    c = load_config({}, ROOT)
    assert (c.mode, c.broker_name, c.broker_profile, c.ok) == ("paper", "paper", "toss", True) and c.broker_env == {}
    assert (c.protect_limit_pct, c.loc_limit_pct, c.protect_days, c.max_protect_orders_per_day) == (5.0, 15.0, 180, 40)
    c = load_config(LIVE, ROOT)
    assert c.ok and c.broker_name == "toss" and set(c.broker_env.values()) == {"TOSS_CLIENT_ID", "TOSS_CLIENT_SECRET", "TOSS_ACCOUNT_SEQ"}
    c = load_config({**LIVE, "TRADING_MODE": "mock"}, ROOT)
    assert c.errors == ("토스증권은 모의투자 서버가 없습니다 — 페이퍼로 연습하고 실전은 소액으로 시작하세요",)
    for miss in KEYS:
        c = load_config({k: v for k, v in LIVE.items() if k != miss}, ROOT)
        assert not c.ok and miss in c.errors[0]
    assert load_config({**LIVE, "TOSS_ACCOUNT_SEQ": "2"}, ROOT).ok
    c = load_config({**LIVE, "TOSS_ACCOUNT_SEQ": "123-45"}, ROOT)
    assert not c.ok and "123-45" not in str(c)                                # 계좌번호를 적었을 수도 있으니 되비추지 않는다
    for mode in ("paper", "live"):
        c = load_config({**LIVE, "TRADING_MODE": mode, "TRADING_BROKER": "kis"}, ROOT)
        assert not c.ok and "TRADING_BROKER" in c.errors[0]
    c = load_config({"TRADING_PROTECT_LIMIT_PCT": "0", "TRADING_LOC_LIMIT_PCT": "x", "TRADING_PROTECT_DAYS": "400", "TRADING_MAX_PROTECT_ORDERS_PER_DAY": "7"}, ROOT)
    assert (c.protect_limit_pct, c.loc_limit_pct, c.protect_days, c.max_protect_orders_per_day, len(c.warnings)) == (5.0, 15.0, 180, 7, 3)
    d = c.describe()
    assert d["limits"]["protect_days"] == 180 and d["broker_profile"] == "toss"


def test_token_path_outside_repositories():
    with tempfile.TemporaryDirectory() as t:
        c = load_config({**LIVE, "TRADING_SECRET_DIR": t}, ROOT)
        assert c.token_path == Path(t) / "toss_token.json"
        c = load_config({**LIVE, "LOCALAPPDATA": t, "TRADING_DATA_DIR": str(ROOT / "data")}, ROOT)
        assert c.token_path.name == "toss_token.json" and c.token_path.parent.name == "stock-desk"
        assert ROOT not in c.token_path.parents and c.data_dir not in c.token_path.parents
        if os.name == "nt":
            assert c.token_path == Path(t) / "stock-desk" / "toss_token.json"
        assert replace(c, data_dir=Path(t)).token_path == c.token_path         # 점검만(dry-run)도 같은 토큰을 쓴다


def test_get_broker():
    with tempfile.TemporaryDirectory() as t:
        cfg = load_config({**LIVE, "TRADING_SECRET_DIR": t, "TRADING_DATA_DIR": t}, ROOT)
        e = raises(B.BrokerError, get_broker, cfg)           # 키는 환경변수에서만 읽는다 — cfg에는 값이 없다
        assert e.code == "CONFIG" and "TOSS_CLIENT_ID" in str(e)
        os.environ.update(KEYS, TOSS_ACCOUNT_SEQ=" 2 ")
        try:
            a, b = get_broker(cfg), get_broker(cfg)
            assert isinstance(a, T.TossBroker) and a.http is b.http and a._want_seq == "2"      # 프로세스 안에서 연결을 같이 쓴다
            assert not list(Path(t).iterdir())               # 만드는 것만으로는 네트워크도 파일도 건드리지 않는다
        finally:
            for k in (*KEYS, "TOSS_ACCOUNT_SEQ"):
                os.environ.pop(k, None)
        paper = get_broker(load_config({"TRADING_DATA_DIR": t}, ROOT))
        assert paper.name == "paper" and paper.capabilities().server_protect == {"KR": True, "US": True}      # 토스 리허설


# ================================================================ 엔진과 함께
def live_world(r, **h):
    """실전 모드 엔진 + 실제 어댑터 + 가짜 토스 서버. 보유는 공식 예시(AAPL 10주)와 같다."""
    w = World(now=r.clock.now, holdings=[World.h("AAPL", name="Apple Inc.", shares=10, cost=155.3, **h)])
    w.clock, w.broker = r.clock, r.b
    r.srv.holdings["items"] = r.srv.holdings["items"][1:]
    w.set_bars("US:AAPL", [185.0] * 20)
    return w


def test_engine_registers_and_books_server_stop():
    with Rig() as r:
        w = live_world(r, stop=170.0, stop_basis="touch")
        w.arm(key="US:AAPL")
        w.daily()
        b = posts(r, "/api/v1/conditional-orders")[-1].body
        assert (b["type"], b["first"]["triggerPrice"], b["first"]["orderPrice"], b["quantity"]) == ("SINGLE", "170.00", "161.50", "10")
        assert w.rule(key="US:AAPL")["status"] == "resting"
        w.daily()
        assert len(posts(r, "/api/v1/conditional-orders")) == 1                 # 이미 걸려 있으면 그대로 둔다
        oid = r.srv.fire(next(iter(r.srv.groups)))
        r.srv.fill(oid, 10, 169.4, at=utc(2026, 12, 22, 20, 30))                # 23일 05:30 KST = 22일 뉴욕
        r.srv.holdings["items"] = []
        w.add_bar(date(2026, 12, 22), 180, 180, 168, 169, key="US:AAPL")
        r.clock.now = utc(2026, 12, 23, 12)
        w.daily()
        assert w.book("US:AAPL") is None and [(t["date"], t["qty"], t["sell"]) for t in w.ledger()] == [("2026-12-22", 10, 169.4)]


def test_engine_close_stop_uses_loc_and_retries_after_expiry():
    with Rig(utc(2026, 12, 22, 12)) as r:
        w = live_world(r, stop=184.0)
        w.arm(key="US:AAPL")
        w.add_bar(date(2026, 12, 22), 185, 185, 180, 182, key="US:AAPL")
        r.clock.now = utc(2026, 12, 23, 12)
        w.daily()
        b = posts(r)[-1].body
        assert (b["timeInForce"], b["orderType"], b["price"], b["quantity"]) == ("CLS", "LIMIT", "154.70", "10")     # 182 × 0.85
        r.srv.end("order-id-1", at=datetime(2026, 12, 23, 16, 0, 1, tzinfo=mh.TZ["US"]))         # 종가가 지정가에 못 미쳐 자동취소
        w.add_bar(date(2026, 12, 23), 182, 182, 150, 151, key="US:AAPL")
        r.clock.now = utc(2026, 12, 24, 12)
        w.daily()
        assert len(posts(r)) == 2 and posts(r)[-1].body["clientOrderId"] != b["clientOrderId"]   # 만료 → 새 키로 다시 낸다


def test_engine_falls_back_when_loc_refused_and_stops_on_user_cancel():
    with Rig() as r:
        w = live_world(r, stop=184.0)
        w.arm(key="US:AAPL")
        w.add_bar(date(2026, 12, 22), 185, 185, 180, 182, key="US:AAPL")
        r.clock.now = utc(2026, 12, 23, 12)
        r.srv.script("POST", "/api/v1/orders", official("order_create", "422 order-hours-closed"))
        w.daily()
        assert [s.body["timeInForce"] for s in posts(r)] == ["CLS", "DAY"]                        # LOC 거절은 확정 → 당일 지정가로
        r.srv.end("order-id-1", at=utc(2026, 12, 23, 15))                                         # 사용자가 토스 앱에서 취소
        r.clock.now = utc(2026, 12, 24, 12)
        w.add_bar(date(2026, 12, 23), 182, 182, 180, 181, key="US:AAPL")
        w.daily()
        assert w.rule(key="US:AAPL")["status"] == "suspended" and len(posts(r)) == 2


def test_engine_lost_reply_places_one_order():
    with Rig() as r:
        w = live_world(r, stop=184.0)
        w.arm(key="US:AAPL")
        w.add_bar(date(2026, 12, 22), 185, 185, 180, 182, key="US:AAPL")
        r.clock.now = utc(2026, 12, 23, 12)
        r.srv.script("POST", "/api/v1/orders", "lost", *[TIMEOUT] * 3)
        w.daily()
        o = [o for o in w.orders() if o.kind == "stop"][0]
        assert len(r.srv.orders) == 1 and (o.status, o.order_id) == ("new", "o:order-id-1")       # 끝내 못 물었지만 미체결 목록에서 찾아 채택
        no_secret("".join(p.read_text(encoding="utf-8", errors="ignore") for p in w.dir.rglob("*") if p.is_file()) + "".join(w.msgs), r.srv)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--child"]:
        with contextlib.suppress(BrokenPipeError):
            _child(sys.argv[2])
    else:
        run(globals(), "토스증권 어댑터")
