"""토스증권 Open API 어댑터 — ``Broker`` 포트 구현(docs/trading-architecture.md §10, 공식 명세 v1.2.32).

설계 판단(명세로 확인한 사실 위에서 고른 것)

**한 번만 나간다.** 모든 주문에 ``clientOrderId``(저널 키의 sha256)를 붙인다. 응답을 못 받으면 같은 키·같은 본문으로
최대 3번, 60초 안에서 다시 물어 결과를 확정한다 — 토스가 10분 동안 첫 결과를 그대로 돌려주는 공식 규칙이라 재전송이
아니라 조회에 가깝다. 끝내 모르면 ``ST_UNKNOWN``. 첫 전송 후 9분이 지나면 어떤 경우에도 다시 묻지 않는다(10분 뒤에는
새 주문이 된다). 응답을 잃은 뒤의 재확인이 '수량 부족'·'중복 조건주문'으로 거절되면 앞선 요청이 접수돼 그 수량을 잡고
있다는 뜻일 수 있어, 거절로 단정하지 않고 결과 불명으로 돌린다.

**매도 가능 수량**은 보유 수량에서 미체결 매도 주문의 남은 수량을 뺀 값이다(잔고 1회 + 미체결 1회 조회). 공식 값
(``/sellable-quantity``)은 종목마다 한 번씩 불러야 하고 한도가 초당 3~6회라 목록에는 쓰지 않는다. 조건주문이 수량을
잠그는지는 문서에 없다 — 잠근다면 이 값이 더 크게 나오지만, 넘치는 매도는 토스가 거절하므로 두 번 팔리지는 않는다.
``connection_report()``가 공식 값과 비교해 보여 준다.

**장 마감 자동취소와 사용자 취소를 구분한다.** 토스는 둘 다 ``CANCELED``로 준다. 엔진은 사용자 취소면 자동 매도를 멈추고
만료면 다음 기회에 다시 내므로, 취소 시각이 그 주문의 유효 시간이 끝난 뒤면 ``ST_EXPIRED``로 바꾼다. 구분할 수 없으면
취소로 본다(주문을 다시 내지 않는 쪽).

**조건주문**의 발동한 쪽은 ``triggeredOrderId``가 붙은 다리로만 판단한다. 단일(SINGLE)에는 방향 필드가 없다.
- 손절인지 익절인지: 우리가 건 것이면 **보낼 때의 요청**(엔진의 주문 저널을 읽기만 한다)대로 읽는다. 앱에서 만든 것이면 주문가가
  감시가보다 낮거나 시장가일 때 손절로 읽는다(앱에서 우리 손절의 주문가를 감시가와 같게 고치면 이 추측은 틀린다).
- 현재가가 이미 감시가를 지났으면 보내지 않는다 — 방향이 뒤집혀 "그 가격까지 오르면 매도"가 될 수 있다. 확인과 등록 사이에
  가격이 지난 경우까지 막으려고 등록 직후 한 번 더 본다(``_right_way``).

**사라진 조건주문**(404)은 대개 취소된 것이지만, 발동해 매도 주문을 만든 뒤 지워졌을 수도 있다(앱에서 지워도 그 주문은 남는다).
그래서 취소로 읽기 전에 그 조건주문이 만들었을 매도 주문을 주문 목록에서 찾는다(``_trace``). 찾으면 그 주문의 결과가 답이다.

**미국 '다음 정규장' 지정가**는 예약이 아니라 당일(DAY) 주문이다: 접수 즉시 유효해 데이마켓·프리마켓에서 먼저 체결될 수
있고 애프터마켓이 끝나면 사라진다. 그래서 다음 정규장까지 살아 있는 시간대(그 거래일의 데이마켓 개시 이후)에만 받는다.
"""
from __future__ import annotations

import hashlib
import logging
import math
import os
import re
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from typing import Callable, Optional
from urllib.parse import quote as url_quote

from screener.trading import market_hours as mh
from screener.trading import ticks
from screener.trading.journal import Journal, OrderRecord
from screener.trading.store import StoreError, canon_key

from . import base as B
from .toss_http import MAX_RETRY_AFTER, TIMEOUT, TOKEN_401, Reply, TossError, TossHttp, shared_http

log = logging.getLogger(__name__)

_BOTH, _NONE = {"KR": True, "US": True}, {"KR": False, "US": False}
_US_ONLY, _KR_ONLY = {"KR": False, "US": True}, {"KR": True, "US": False}

TOSS_CAPS = B.Capabilities(
    market_order=_BOTH, next_open_market=_NONE, next_open_limit=_US_ONLY, next_open_immediate=_US_ONLY, realtime_quote=_BOTH,
    close_auction_limit=_US_ONLY, server_protect=_BOTH, protect_stop_market=_KR_ONLY, sellable_qty=True,
    notes=("미국 '다음 정규장' 지정가는 토스에서 당일 주문이라 데이마켓·프리마켓에서 먼저 체결될 수 있습니다",
           "미국 조건주문은 데이마켓·프리·정규·애프터마켓 어디서든 발동합니다(고를 수 없음). 국내는 KRX 정규장에서만 발동합니다",
           "국내는 다음 정규장 예약이 없습니다"))

ORDER, PROTECT = "o:", "c:"             # 주문번호 접두사: 일반 주문 / 조건주문
MAX_ASKS, ASK_WAITS = 3, (1.0, 3.0, 8.0)
ASK_WINDOW = 60.0                       # 첫 전송부터 이 시간 안에서만 다시 묻는다
NEVER_AFTER = 540.0                     # 멱등 키는 10분 유효 — 9분이 지나면 절대 보내지 않는다
MAX_PAGES = 50
FREE_WAITS = (1.0, 2.0, 4.0)            # 방금 우리가 취소한 주문의 수량이 아직 안 풀려 거절됐을 때 기다렸다 다시 내는 간격
JUST_NOW = timedelta(minutes=2)         # 등록한 지 이만큼 안 됐으면 '조회되지 않음'을 취소로 읽지 않는다(목록 반영이 늦을 수 있다)
FILL_LOOKBACK = timedelta(days=7)       # 체결일보다 먼저 접수된 주문(앱의 예약 주문)까지 훑는 여유
FINE_PRICE_MEMO = 200                   # 목록에서 찾아 둔 정밀 체결가를 기억하는 주문 수
NEVER = datetime(1970, 1, 1, tzinfo=timezone.utc)      # 시각을 모르는 시세 = 언제나 오래된 시세

_SYMBOL = re.compile(r"[A-Za-z0-9.\-]{1,20}")
_CURRENCY = {"KR": "KRW", "US": "USD"}
_REASON = {
    **dict.fromkeys(("order-hours-closed", "order-type-not-allowed", "amount-order-outside-regular-hours",
                     "fractional-quantity-outside-regular-hours"), B.REJ_SESSION),
    **dict.fromkeys(("prerequisite-required", "account-restricted", "investor-exchange-not-integrated", "account-not-found",
                     "account-header-required", "invalid_client", "invalid_request", *filter(None, TOKEN_401)), B.REJ_AUTH),
    "condition-already-met": B.REJ_ALREADY_MET,
    "insufficient-sellable-quantity": B.REJ_QTY,
    "duplicate-conditional-order": B.REJ_DUPLICATE,
}
# 앞선 요청이 접수됐을 때(수량·현금을 잡았거나 이미 발동했을 때) 생길 수 있는 거절 — 응답을 잃은 뒤에는 '접수 안 됨'의 증거가 아니다
_SELF_INFLICTED = ("insufficient-sellable-quantity", "insufficient-buying-power", "duplicate-conditional-order", "condition-already-met")
# 주문 내용이 아니라 지금 상황 때문인 거절 — 풀리면 들어간다. 엔진이 '실패 횟수'로 세면 손절이 스스로 꺼진다
_FOR_NOW = ("opposite-pending-order-exists", "insufficient-sellable-quantity", "stock-restricted")
_ALREADY_ENDED = ("already-filled", "already-canceled", "already-modified", "already-rejected")
_GROUP_LIVE = ("WATCHING", "PAUSED", "ORDERING", "ORDERED")
_ORDER_LIVE = ("PENDING", "PENDING_CANCEL", "PENDING_REPLACE", "PARTIAL_FILLED")       # 미체결 목록에 있을 수 있는 주문 상태


# ---------------------------------------------------------------- 값 변환
def client_order_id(client_key: str) -> str:
    """저널 키 → 토스 멱등 키. 같은 키는 언제나 같은 값(영숫자 32자)."""
    return hashlib.sha256(client_key.encode("utf-8")).hexdigest()[:32]


def price_text(market: str, price: float) -> str:
    """주문서에 쓰는 가격: 국내 정수, 미국 1달러 이상 소수 2자리·미만 4자리. 부동소수 찌꺼기를 남기지 않는다."""
    unit = Decimal(1).scaleb(-ticks.decimals(market, price))
    return f"{Decimal(str(price)).quantize(unit, ROUND_HALF_UP):f}"


def trade_date(market: str, at: datetime) -> date:
    """그 시각이 속한 거래일. 토스의 미국 거래일은 뉴욕 시각 전일 20:00 ~ 당일 20:00이다(공식 FAQ)."""
    local = at.astimezone(mh.TZ[market])
    return (local + timedelta(hours=4)).date() if market == "US" else local.date()


def _num(v) -> Optional[float]:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _qty(v) -> Optional[float]:
    """수량: 정수면 int, 소수점 주문이면 float(10.5주를 10주로 오인하지 않게)."""
    f = _num(v)
    return None if f is None else int(f) if f == int(f) else round(f, 6)


def _dt(v) -> Optional[datetime]:
    try:
        t = datetime.fromisoformat(str(v))
    except ValueError:
        return None
    return (t if t.tzinfo else t.replace(tzinfo=mh.TZ["KR"])).astimezone(timezone.utc)


def _places(v) -> int:
    """숫자 문자열의 소수 자리 수(끝의 0은 세지 않는다)."""
    whole, _, frac = str(v).partition(".")
    return len(frac.rstrip("0"))


def _day(v) -> Optional[date]:
    try:
        return date.fromisoformat(str(v)[:10])
    except ValueError:
        return None


def _dict(v) -> dict:
    return v if isinstance(v, dict) else {}


def _market(o: dict) -> str:
    for m in (o.get("market"), o.get("marketCountry")):
        if m in B.MARKETS:
            return m
    cur = o.get("currency")
    if cur in _CURRENCY.values():
        return "KR" if cur == "KRW" else "US"
    return "KR" if re.fullmatch(r"\d[0-9A-Z]{5}", str(o.get("symbol") or "")) else "US"


def _kst(t: datetime) -> str:
    return f"{t.astimezone(mh.TZ['KR']):%m/%d %H:%M}"


class TossBroker(B.Broker):
    name = "toss"
    mode = "live"

    def __init__(self, cfg, *, clock: Optional[Callable[[], datetime]] = None, http: Optional[TossHttp] = None,
                 account_seq: Optional[str] = None):
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.http = http or shared_http(cfg)
        self._want_seq = (os.environ.get("TOSS_ACCOUNT_SEQ") or "" if account_seq is None else account_seq).strip()
        self._seen: dict[str, dict] = self.http.memo.setdefault("conditionals", {})     # 번호 → 마지막으로 본 조건주문
        self._deleted: set[str] = self.http.memo.setdefault("deleted", set())           # 우리가 취소를 확인한 조건주문
        self._asked_off: set[str] = self.http.memo.setdefault("asked_off", set())       # 우리가 삭제를 요청한 조건주문(결과를 몰라도)
        self._sent: dict[str, dict] = self.http.memo.setdefault("sent", {})             # 번호 → 이 프로세스가 보낸 조건주문 요청
        self._freed: dict[str, datetime] = self.http.memo.setdefault("freed", {})       # 심볼 → 우리가 매도(조건)주문을 거둔 마지막 시각
        self._fine: dict[tuple, dict] = self.http.memo.setdefault("fine", {})           # (주문번호, 체결수량) → 목록이 준 정밀 체결가·금액
        self._journal = Journal(cfg.journal_path, self.clock) if cfg is not None else None
        self._records: tuple[Optional[int], dict[str, OrderRecord]] = (None, {})        # (저널 크기, 번호 → 기록)

    def capabilities(self) -> B.Capabilities:
        return TOSS_CAPS

    # ================================================================ 우리가 보냈던 요청
    def _ours(self) -> dict[str, OrderRecord]:
        """엔진의 주문 저널 {주문번호: 기록}. 읽기만 하고, 파일이 자랐을 때만 다시 읽는다. 읽을 수 없으면 빈 dict."""
        if self._journal is None:
            return {}
        try:
            size: Optional[int] = self._journal.path.stat().st_size
        except OSError:
            size = None
        if size is None or size != self._records[0]:
            try:
                self._records = (size, {r.order_id: r for r in self._journal.orders().values() if r.order_id})
            except StoreError as e:
                log.warning("journal unavailable: %s", e)
        return self._records[1]

    def _request(self, cid: str) -> Optional[dict]:
        """그 조건주문을 등록할 때 우리가 보낸 요청(+ 보낸 시각 ``at``). 우리 것이 아니면 None."""
        if cid not in self._sent:
            r = self._ours().get(PROTECT + cid)
            if r is None:
                return None
            self._sent[cid] = {**r.request, "at": r.intent_at}
        return self._sent[cid]

    # ================================================================ 조회 공통
    def _account(self, refresh: bool = False) -> dict:
        """쓸 종합매매 계좌 {"seq", "label"}. 프로세스 안에서 한 번만 조회한다."""
        key = ("account", self._want_seq)
        if not refresh and key in self.http.memo:
            return self.http.memo[key]
        rows = self.http.get("/api/v1/accounts", "ACCOUNT")
        if not isinstance(rows, list):
            raise self._malformed("계좌 목록")
        mine = {}
        for r in map(_dict, rows):
            no, seq = str(r.get("accountNo") or ""), r.get("accountSeq")
            self.http.clean.add(no)
            if r.get("accountType") == "BROKERAGE" and isinstance(seq, int):
                mine[str(seq)] = {"seq": str(seq), "label": f"****{no[-4:]}" if len(no) >= 8 else "****"}
        options = ", ".join(f"{a['seq']}({a['label']})" for a in mine.values())
        if not mine:
            raise B.BrokerError("쓸 수 있는 종합매매 계좌가 없습니다 — 토스증권 계좌 상태를 확인하세요", code="CONFIG")
        if self._want_seq and self._want_seq not in mine:
            raise B.BrokerError(f"TOSS_ACCOUNT_SEQ에 적은 계좌가 없습니다 — 쓸 수 있는 값: {options}", code="CONFIG")
        if not self._want_seq and len(mine) > 1:
            raise B.BrokerError(f"종합매매 계좌가 {len(mine)}개입니다 — 쓸 계좌를 .env의 TOSS_ACCOUNT_SEQ에 적으세요: {options}",
                                code="CONFIG")
        self.http.memo[key] = mine[self._want_seq] if self._want_seq else next(iter(mine.values()))
        return self.http.memo[key]

    def _get(self, path: str, group: str, params: Optional[dict] = None):
        return self.http.get(path, group, params, self._account()["seq"])

    def _malformed(self, what: str) -> B.BrokerError:
        return B.BrokerError(f"토스증권 {what} 응답의 형식이 예상과 다릅니다", code="malformed", retryable=True)

    def _pages(self, path: str, group: str, params: dict, key: str) -> list[dict]:
        """커서 끝까지. 일부만 읽고 '없다'고 판단하면 위험하므로, 끝을 확인하지 못하면 오류로 처리한다."""
        out: list[dict] = []
        cursor, used = None, set()
        for _ in range(MAX_PAGES):
            d = self._get(path, group, {**params, **({"cursor": cursor} if cursor else {})})
            rows = _dict(d).get(key)
            if not isinstance(rows, list):
                raise self._malformed("목록")
            out += [r for r in rows if isinstance(r, dict)]
            if not d.get("hasNext"):
                return out
            cursor = d.get("nextCursor")
            if not cursor or cursor in used:
                break
            used.add(cursor)
        raise B.BrokerError("토스증권 목록을 끝까지 읽지 못했습니다", code="malformed", retryable=True)

    def _orders(self, status: str, **params) -> list[dict]:
        if status == "CLOSED":
            params["limit"] = 100
        return self._pages("/api/v1/orders", "ORDER_HISTORY", {"status": status, **params}, "orders")

    def _conditionals(self) -> list[dict]:
        """진행 중인 조건주문 전부(앱에서 만든 것 포함)."""
        rows = self._pages("/api/v1/conditional-orders", "CONDITIONAL_ORDER_HISTORY", {"status": "OPEN", "limit": 100},
                           "conditionalOrders")
        for c in rows:
            self._remember(c)
        return rows

    # ================================================================ 연결 확인
    def ping(self) -> tuple[bool, str]:
        try:
            return True, f"토스증권 연결됨 · 계좌 {self._account(refresh=True)['label']}"
        except B.BrokerError as e:
            return False, str(e)
        except Exception as e:  # noqa: BLE001 — 화면이 죽지 않게
            return False, f"토스증권 연결 확인 중 예상 밖 오류({e.__class__.__name__})"

    def connection_report(self) -> dict:
        """읽기만 해서 연결을 점검한다. {"ok", "errors": [...], "항목": "설명", ...} — ``service.broker_check()``가 받는 모양."""
        rows: dict[str, str] = {}
        errors: list[str] = []
        pos: list[B.BrokerPosition] = []

        def step(name: str, fn: Callable[[], str]) -> bool:
            try:
                rows[name] = fn()
                return True
            except B.BrokerError as e:
                why = str(e)
            except Exception as e:  # noqa: BLE001 — 한 항목의 오류로 나머지 점검을 멈추지 않는다
                why = f"예상 밖 오류({e.__class__.__name__})"
            rows[name] = f"❌ {why}"
            errors.append(f"{name}: {why}")
            return False

        def holdings() -> str:
            pos.extend(self.get_positions())
            return f"{len(pos)}종목(국내 {sum(p.market == 'KR' for p in pos)}, 미국 {sum(p.market == 'US' for p in pos)})"

        def cash() -> str:
            c = self.get_cash()
            return f"{ticks.fmt_price('KR', c['KRW'])} · {ticks.fmt_price('US', c['USD'])}"

        def quote() -> str:
            m, t = (pos[0].market, pos[0].ticker) if pos else ("KR", "005930")
            q = self.get_quote(m, t)
            return f"{t} {ticks.fmt_price(m, q.price)} ({'체결 시각 없음' if q.ts == NEVER else _kst(q.ts) + ' 체결'})"

        def protects() -> str:
            live = self.list_protects()
            watch = {(s.market, s.ticker) for s in live}
            odd = [f"{ko} {n}" for ko, n in (("발동", sum(bool(s.leg) for s in live)), ("일시중지", sum("일시중지" in s.message for s in live))) if n]
            out = [f"매도 조건주문 {len(live)}건" + (f"({', '.join(odd)})" if odd else "")]
            for p in ([p for p in pos if (p.market, p.ticker) in watch] or pos)[:3]:    # 조건주문이 수량을 잠그는지 보인다
                got = self.sellable_quantity(p.ticker)
                out.append(f"{p.ticker} 보유 {p.qty:g}주·토스의 매도 가능 {got:g}주"
                           + ("" if p.sellable_qty in (None, got) else f"(이 도구의 계산 {p.sellable_qty:g}주와 다름)"))
            return " · ".join(out)

        if step("토큰", lambda: "정상" if self.http.tokens.get() else "") and \
                step("계좌", lambda: self._account(refresh=True)["label"]):
            for name, fn in (("보유 종목", holdings), ("현금", cash), ("시세", quote), ("조건주문", protects),
                             ("미국 장 시간", lambda: self._calendar_note("US")), ("국내 장 시간", lambda: self._calendar_note("KR"))):
                step(name, fn)
        return {"ok": not errors, "errors": errors, **rows}

    def _calendar(self, market: str, day: Optional[date] = None) -> dict:
        return _dict(self.http.get(f"/api/v1/market-calendar/{market}", "MARKET_INFO", {"date": day.isoformat()} if day else None))

    @staticmethod
    def _sessions(market: str, day: dict) -> dict:
        """하루치 장 운영 정보에서 세션들. 휴장이면 빈 dict."""
        return _dict(day.get("integrated")) if market == "KR" else day

    def _calendar_note(self, market: str) -> str:
        """토스의 정규장 시간과 내장 달력(market_hours)을 대조한다. 다르면 경고(달력이 틀리면 판정·주문 시각이 어긋난다)."""
        d = self._calendar(market)
        days = [_dict(d.get(k)) for k in ("previousBusinessDay", "today", "nextBusinessDay")]
        diffs, dates = [], [date.fromisoformat(str(x.get("date"))) for x in days]
        fmt = lambda s, e: f"{_kst(s)}~{e.astimezone(mh.TZ['KR']):%H:%M}"       # noqa: E731
        shown = ""
        for x, day in zip(days, dates):
            reg = _dict(self._sessions(market, x).get("regularMarket"))
            theirs = (_dt(reg.get("startTime")), _dt(reg.get("endTime"))) if reg else None
            ses = mh.session_for(market, day)
            ours = (ses.open, ses.close) if ses else None
            if theirs != ours:
                diffs.append(f"{day.isoformat()} 토스 {fmt(*theirs) if theirs and all(theirs) else '휴장'} / 내장 달력 {fmt(*ours) if ours else '휴장'}")
            if day == dates[1]:
                shown = f"{day.isoformat()} {fmt(*theirs) if theirs and all(theirs) else '휴장'}"
        gap = dates[0] + timedelta(days=1)
        while gap < dates[2]:                   # 토스의 영업일 사이에 낀 날을 우리 달력이 거래일로 알고 있으면 임시 휴장이다
            if gap != dates[1] and mh.is_trading_day(market, gap):
                diffs.append(f"{gap.isoformat()} 토스 휴장 / 내장 달력 거래일")
            gap += timedelta(days=1)
        return f"⚠️ 내장 달력과 다릅니다: {'; '.join(diffs)}" if diffs else f"{shown} · 내장 달력과 일치"

    # ================================================================ 시세·잔고
    def get_quote(self, market: str, ticker: str) -> B.Quote:
        if market not in B.MARKETS or not _SYMBOL.fullmatch(ticker):
            raise B.BrokerError(f"종목코드 형식이 올바르지 않습니다: {market}:{ticker}", code="bad-symbol")
        rows = self.http.get("/api/v1/prices", "MARKET_DATA", {"symbols": ticker})
        row = next((r for r in rows if isinstance(r, dict) and str(r.get("symbol")).upper() == ticker.upper()), None) \
            if isinstance(rows, list) else None
        price = _num(row.get("lastPrice")) if row else None
        if price is None or price <= 0:
            raise B.BrokerError(f"{ticker} 현재가를 토스에서 받지 못했습니다", code="no-quote", retryable=True)
        if row.get("currency") != _CURRENCY[market]:
            raise B.BrokerError(f"{ticker} 시세의 통화({row.get('currency')})가 {market} 시장과 맞지 않습니다", code="bad-symbol")
        # 체결 시각이 없으면(null) 언제 가격인지 모른다 → 오래된 시세로 취급되게 한다
        return B.Quote(market, ticker, price, _dt(row.get("timestamp")) or NEVER, source="toss")

    def get_positions(self) -> list[B.BrokerPosition]:
        """보유 종목. ``sellable_qty`` = 보유 − 미체결 매도의 남은 수량(미체결을 조회하지 못하면 None)."""
        items = _dict(self._get("/api/v1/holdings", "ASSET")).get("items")
        if not isinstance(items, list):
            raise self._malformed("보유 주식")
        held: dict[tuple[str, str], tuple[float, float, str]] = {}
        for x in items:
            x = _dict(x)
            qty, avg = _num(x.get("quantity")), _num(x.get("averagePurchasePrice"))
            if x.get("marketCountry") not in B.MARKETS and x.get("marketCountry"):
                continue                        # 이 도구가 다루지 않는 시장
            if qty is None or not x.get("symbol"):
                raise self._malformed("보유 주식")
            key = (_market(x), str(x["symbol"]))
            q0, a0, _ = held.get(key, (0.0, 0.0, ""))
            if q0 + qty > 0:                    # 같은 종목이 나뉘어 오면 합친다
                held[key] = (round(q0 + qty, 6), (q0 * a0 + qty * (avg or 0.0)) / (q0 + qty), str(x.get("name") or ""))
        locked: Optional[dict] = {}
        try:
            for o in self._orders("OPEN") if held else []:
                if o.get("side") == "SELL":
                    rest = (_num(o.get("quantity")) or 0.0) - (_num(_dict(o.get("execution")).get("filledQuantity")) or 0.0)
                    key = (_market(o), str(o.get("symbol")))
                    locked[key] = locked.get(key, 0.0) + max(0.0, rest)
        except B.BrokerError as e:
            log.warning("open orders unavailable, sellable quantity unknown: %s", e.code)
            locked = None
        return [B.BrokerPosition(m, t, q, a, None if locked is None else max(0.0, round(q - locked.get((m, t), 0.0), 6)), n)
                for (m, t), (q, a, n) in held.items()]

    def sellable_quantity(self, ticker: str) -> float:
        """토스가 계산한 매도 가능 수량(종목 하나). 목록에는 쓰지 않는다 — 모듈 설명 참고."""
        q = _num(_dict(self._get("/api/v1/sellable-quantity", "ORDER_INFO", {"symbol": ticker})).get("sellableQuantity"))
        if q is None:
            raise self._malformed("매도 가능 수량")
        return q

    def get_cash(self) -> dict:
        out = {}
        for cur in ("KRW", "USD"):
            v = _num(_dict(self._get("/api/v1/buying-power", "ORDER_INFO", {"currency": cur})).get("cashBuyingPower"))
            if v is None:
                raise self._malformed("매수 가능 금액")
            out[cur] = v
        return out

    # ================================================================ 주문 전송
    def _refuse(self, why: str, reason: str = "", code: str = "not-sent") -> B.OrderAck:
        """토스에 보내지 않고 여기서 거부한다(접수되지 않은 것이 확실)."""
        return B.OrderAck(B.ST_REJECTED, message=self.http.clean(f"{why} (전송하지 않음)"), code=code, reason=reason)

    def _reason(self, code: str, http: int = 0) -> str:
        return _REASON.get(code) or (B.REJ_AUTH if http in (401, 403) else "")

    def _not_sent(self, what: str, e: B.BrokerError) -> B.OrderAck:
        """주문을 보내기 전 단계(토큰·계좌·시세)에서 실패했다."""
        return replace(self._refuse(f"{what}을 내지 못했습니다: {e}", self._reason(e.code, getattr(e, "http", 0))), code=e.code or "not-sent",
                       transient=True)

    def _bad_request(self, market: str, ticker: str, client_key: str, *prices) -> str:
        if not client_key:
            return "주문 키가 없습니다 — 같은 주문이 두 번 나가는 것을 막을 수 없어 보내지 않습니다"
        if not _SYMBOL.fullmatch(ticker):
            return f"종목코드 형식이 올바르지 않습니다: {ticker!r}"
        bad = [p for p in prices if p is not None and not ticks.is_valid(market, p)]
        return f"호가단위에 맞지 않는 가격입니다: {', '.join(f'{p:g}' for p in bad)}" if bad else ""

    def _time_in_force(self, req: B.OrderRequest) -> tuple[str, str]:
        """(timeInForce, 지금 내면 안 되는 이유). 토스에 없는 주문이면 NotSupported."""
        m, now, limit = req.market, self.clock(), req.order_type == B.TYPE_LIMIT
        if req.when == B.WHEN_NOW:
            return "DAY", "" if mh.is_open(m, now) else "정규장이 열려 있지 않습니다"
        # 토스에는 예약주문이 없다: 당일 주문도 LOC도 낸 거래일이 끝나면 사라진다 → 그 거래일의 데이마켓이 열린 뒤에만 낸다
        early = "" if trade_date(m, now) == (mh.current_session(m, now) or mh.next_session(m, now)).date else \
            "토스에는 예약주문이 없어 지금 내면 다음 정규장 전에 사라집니다 — 다음 거래일의 데이마켓이 열린 뒤부터 낼 수 있습니다"
        if req.when == B.WHEN_CLOSE and limit and TOSS_CAPS.can("close_auction_limit", m):
            return "CLS", early                 # LOC: 그날 종가 단일가에서만 체결된다
        if req.when == B.WHEN_NEXT_OPEN and limit and TOSS_CAPS.can("next_open_limit", m):
            return "DAY", early or ("" if trade_date(m, now) == mh.next_session(m, now).date else "정규장이 이미 열려 있습니다 — 지금 내는 주문을 쓰세요")
        raise B.NotSupported(f"토스증권은 {'국내' if m == 'KR' else '미국'} 주식의 이 주문을 지원하지 않습니다"
                             f"({req.order_type}, {req.when})", code="not-supported")

    def place_order(self, req: B.OrderRequest) -> B.OrderAck:
        try:
            req.validate()
        except ValueError as e:
            return self._refuse(f"주문 내용이 올바르지 않습니다: {e}")
        tif, closed = self._time_in_force(req)
        limit = req.limit_price if req.order_type == B.TYPE_LIMIT else None
        why = self._bad_request(req.market, req.ticker, req.client_key, limit)
        if why or closed:
            return self._refuse(why or closed, "" if why else B.REJ_SESSION)
        body = {"clientOrderId": client_order_id(req.client_key), "symbol": req.ticker,
                "side": "SELL" if req.side == B.SIDE_SELL else "BUY", "orderType": "MARKET" if limit is None else "LIMIT",
                "timeInForce": tif, "quantity": str(req.qty)}
        if limit is not None:
            body["price"] = price_text(req.market, limit)
        return self._send(req.client_key, "/api/v1/orders", "ORDER", body, "orderId", ORDER, "주문")

    def _send(self, client_key: str, path: str, group: str, body: dict, *how) -> B.OrderAck:
        """``_submit``. 우리 자신의 뒤처리 때문에 거절됐으면 그것을 풀고 다시 낸다.

        - 방금 이 종목의 매도를 거뒀는데 '수량 부족': 잠긴 수량이 아직 안 풀린 것일 수 있다 → 기다렸다 다시(최대 3번).
        - '중복 조건주문': 할 일을 끝낸 우리 OCO가 목록에 남아 막는 것일 수 있다 → 지우고 한 번 더.
        거절은 접수되지 않은 것이 확실한 결과라 두 번 나가지 않는다. 같은 키면 첫 거절을 그대로 되돌려받을 수 있어 새 키를 쓴다."""
        ack, symbol = self._submit(path, group, body, *how), body["symbol"]
        for n, wait in enumerate(FREE_WAITS, 2):
            freed = self._freed.get(symbol)
            if ack.status == B.ST_REJECTED and ack.reason == B.REJ_QTY and freed is not None and self.clock() - freed < JUST_NOW:
                self.http.pause(wait)
            elif not (ack.status == B.ST_REJECTED and ack.reason == B.REJ_DUPLICATE and n == 2 and self._sweep(symbol)):
                break
            ack = self._submit(path, group, {**body, "clientOrderId": client_order_id(f"{client_key}~{n}")}, *how)
        return ack

    def _sweep(self, symbol: str) -> bool:
        """이 종목의 **우리** 조건주문 가운데, 만든 주문이 이미 끝났는데 진행 중 목록에 남아 있는 것을 지운다. 지운 것이 있으면 True."""
        gone = False
        try:
            for c in self._conditionals():
                cid = str(c.get("conditionalOrderId") or "")
                if c.get("symbol") == symbol and c.get("status") == "ORDERED" and self._request(cid) is not None \
                        and self._protect_state(c).status in B.TERMINAL:
                    gone |= self._delete(cid).ok
        except B.BrokerError as e:
            log.warning("could not clear finished conditional orders: %s", e.code)
        return gone

    def _submit(self, path: str, group: str, body: dict, id_key: str, prefix: str, what: str) -> B.OrderAck:
        """보내고 결과를 확정한다. 응답을 잃으면 같은 키·같은 본문으로 다시 묻는다(모듈 설명의 멱등 규칙)."""
        coid, tries = body["clientOrderId"], []
        try:
            account = self._account()["seq"]
        except B.BrokerError as e:
            return self._not_sent(what, e)
        since = self.http.stopwatch()
        maybe = throttled = False               # maybe: 접수됐을 수도 있는 시도가 하나라도 있었다
        asks = 0
        while True:
            left = max(1.0, ASK_WINDOW - since())     # 마지막 재확인도 창 안에서 끝나게 제한 시간을 줄인다
            connect = min(TIMEOUT[0], left / 3)
            try:
                rep = self.http.call("POST", path, group, body=body, account=account,
                                     timeout=(connect, min(TIMEOUT[1], left - connect)), alive=lambda: since() < NEVER_AFTER)
            except B.BrokerError as e:          # 토큰을 얻지 못했다 — 이 시도는 처리되지 않았다
                if not maybe:
                    return self._not_sent(what, e)
                return self._unknown(what, Reply(0, sent=False, note=str(e)), coid, tries)
            tries.append({k: v for k, v in (("http", rep.http), ("code", rep.code), ("note", rep.note),
                                            ("requestId", rep.request_id)) if v})
            wait = 0.0
            if rep.ok:
                got = _dict(rep.result)
                oid, echo = got.get(id_key), got.get("clientOrderId")
                if isinstance(oid, str) and oid and echo in (None, coid):
                    return B.OrderAck(B.ST_NEW, prefix + oid, f"토스증권 {what} 접수", raw=self._raw(rep, coid, tries))
                maybe = True                    # 접수된 듯한데 주문번호를 읽을 수 없다
            elif rep.http == 429:               # 접수되지 않은 것이 확실하다 → 기다렸다 한 번만 더
                wait = rep.retry_after or 1.0
                if not maybe and (throttled or wait > MAX_RETRY_AFTER):
                    return self._refused(rep, coid, tries)
                throttled = True
            elif rep.code == "maintenance":     # 점검 중이라 처리하지 않았다는 답(명세의 오류 코드) — 앞선 시도가 모호했을 때만 결과 불명이다
                wait = rep.retry_after or 0.0
            elif rep.code == "request-in-progress":
                maybe, wait = True, rep.retry_after or 0.0
            elif rep.code == "idempotency-key-conflict":
                maybe = True                    # 같은 키의 다른 주문이 이미 있다 — 다시 물어도 달라지지 않는다
                break
            elif rep.refused:
                if maybe and (rep.code in _SELF_INFLICTED or rep.http in (401, 403)):
                    break
                return self._refused(rep, coid, tries)
            elif rep.sent:
                maybe = True                    # 응답 없음·5xx·해석할 수 없는 응답
            if asks >= MAX_ASKS:
                break
            wait = max(wait, ASK_WAITS[asks])
            if since() + wait >= ASK_WINDOW:
                break
            self.http.pause(wait)
            if since() >= ASK_WINDOW:           # 기다리는 사이 PC가 잠들었다 깨어났다
                break
            asks += 1
        return self._unknown(what, rep, coid, tries) if maybe else self._refused(rep, coid, tries)

    def _raw(self, rep: Reply, coid: str, tries: list) -> dict:
        return {"clientOrderId": coid, **self.http.raw(rep), **({"tries": tries} if len(tries) > 1 else {})}

    def _refused(self, rep: Reply, coid: str = "", tries: Optional[list] = None) -> B.OrderAck:
        """접수되지 않은 것이 확실한 결과(토스의 거절, 또는 한 번도 연결되지 않음)."""
        return B.OrderAck(B.ST_REJECTED, message=self.http.explain(rep), code=rep.code or (f"http-{rep.http}" if rep.http else "not-sent"),
                          raw=self._raw(rep, coid, tries or []), reason=self._reason(rep.code, rep.http),
                          transient=rep.http in (0, 408, 429) or rep.http >= 500 or rep.code in _FOR_NOW)

    def _unknown(self, what: str, rep: Reply, coid: str, tries: list) -> B.OrderAck:
        return B.OrderAck(B.ST_UNKNOWN, code=rep.code or "unknown-outcome", raw=self._raw(rep, coid, tries), message=self.http.clean(
            f"{what}이 접수됐는지 확인하지 못했습니다 — 다시 보내지 말고 토스 앱에서 확인하세요. 마지막 응답: {self.http.explain(rep)}"))

    # ================================================================ 주문 조회
    def _order_json(self, oid: str) -> Optional[dict]:
        try:
            o = self._get(f"/api/v1/orders/{url_quote(oid, safe='')}", "ORDER_HISTORY")
        except TossError as e:
            if e.http == 404 and e.code == "order-not-found":
                return None
            raise
        if not isinstance(o, dict):
            raise self._malformed("주문")
        return o

    def _fetch_order(self, oid: str) -> Optional[B.OrderState]:
        o = self._order_json(oid)
        if o is None:
            return None
        over = False
        if o.get("status") == "PARTIAL_FILLED" and self._could_be_over(o):
            # '일부 체결 후 진행 중'과 '일부 체결로 끝남'이 같은 상태값이다(명세) → 미체결 목록에 있는지로 가른다
            if not any(x.get("orderId") == oid for x in self._orders("OPEN", symbol=o.get("symbol"))):
                o, over = self._order_json(oid) or o, True      # 그 사이 전량 체결됐을 수 있어 다시 읽는다
        return self._order_state(self._fine_price(o), over=over)

    def _fine_price(self, o: dict) -> dict:
        """단건 조회는 달러 평균 체결가·체결금액의 센트 아래를 버린다(2026-12 실계좌 조회로 확인: 목록은 넷째 자리 아래까지, 단건은 둘째 자리까지) → 같은 주문의 목록 값으로 바꾼다.

        체결 판정을 이 조회에 걸지 않는다: 목록을 못 읽거나 같은 체결이 아니면 단건 값 그대로 돌려주고, 다음에 물을 때 다시 찾는다."""
        ex, oid = _dict(o.get("execution")), o.get("orderId")
        qty, coarse = _num(ex.get("filledQuantity")), _num(ex.get("averageFilledPrice"))
        if not qty or qty <= 0 or not oid:
            return o
        key = (str(oid), qty)
        if key not in self._fine:
            at = _dt(o.get("orderedAt"))
            try:
                rows = self._orders("OPEN", symbol=o.get("symbol")) if o.get("status") in _ORDER_LIVE else []
                if not any(x.get("orderId") == oid for x in rows):
                    since = mh.local_date("KR", at or self.clock()) - timedelta(days=1)      # 접수일은 한국 날짜다
                    rows = self._orders("CLOSED", symbol=o.get("symbol"), **{"from": since.isoformat()})
            except B.BrokerError as e:
                log.warning("fine fill price unavailable: %s", e.code)
                return o
            ex2 = _dict(next((x.get("execution") for x in rows if x.get("orderId") == oid), None))
            fine = _num(ex2.get("averageFilledPrice"))
            if fine is None or _num(ex2.get("filledQuantity")) != qty:
                return o                            # 목록에 아직 없거나 다른 순간의 체결이다 — 다음에 다시 찾는다
            # 같은 체결을 **더 자세히** 적은 값일 때만 쓴다: 소수 자리가 더 많고, 단건 값과의 차이가 버림 한 단위(달러 1센트·원화 1원) 안.
            # 원화 주문은 어느 쪽이 자세한지 확인하지 못했다 — 자리 수로 가리므로 덜 자세한 값으로 바뀌는 일은 없다
            finer = coarse is None or (_places(ex2.get("averageFilledPrice")) > _places(ex.get("averageFilledPrice"))
                                       and abs(fine - coarse) <= (1.0 if _market(o) == "KR" else 0.01) + 1e-9)
            while len(self._fine) >= FINE_PRICE_MEMO:
                self._fine.pop(next(iter(self._fine)), None)
            self._fine[key] = {k: ex2.get(k) for k in ("averageFilledPrice", "filledAmount") if ex2.get(k) is not None} if finer else {}
        return {**o, "execution": {**ex, **self._fine[key]}}

    def _could_be_over(self, o: dict) -> bool:
        at = _dt(o.get("orderedAt"))
        if o.get("canceledAt") or at is None:
            return True
        ses = mh.session_for(_market(o), trade_date(_market(o), at))
        return self.clock() >= (ses.close if ses else at + timedelta(days=1))

    def _order_state(self, o: dict, *, live: bool = False, over: bool = False) -> B.OrderState:
        """토스 주문 → 공통 상태. ``live``: 미체결 목록에서 온 주문, ``over``: 끝난 것이 확인된 부분체결."""
        ex, market, raw = _dict(o.get("execution")), _market(o), str(o.get("status") or "")
        qty, filled = _qty(o.get("quantity")), _qty(ex.get("filledQuantity") or 0)
        if qty is None or filled is None or not o.get("orderId"):
            raise self._malformed("주문")
        note = {"PENDING_CANCEL": "취소 처리 중", "PENDING_REPLACE": "정정 처리 중"}.get(raw, "")
        if live or note or raw == "PENDING" or (raw == "PARTIAL_FILLED" and not over):
            status = B.ST_PARTIAL if filled > 0 else B.ST_NEW
        elif raw == "FILLED":
            status = B.ST_FILLED if filled > 0 and (filled >= qty or o.get("orderAmount")) else B.ST_UNKNOWN
            note = "" if status == B.ST_FILLED else f"토스가 체결 완료라고 하지만 체결 수량이 {filled}/{qty}주입니다"
        elif raw in ("CANCELED", "CANCELLED", "PARTIAL_FILLED", "REJECTED", "REPLACED"):
            if filled >= qty > 0:
                status = B.ST_FILLED
            elif raw == "REJECTED":
                status, note = B.ST_REJECTED, "접수된 뒤 거부됐습니다(거래소·증권사)"
            elif raw == "REPLACED":
                status, note = B.ST_CANCELLED, "토스 앱에서 정정되어 다른 주문으로 바뀌었습니다 — 앱에서 확인하세요"
            else:
                status, note = self._how_ended(o, market)
        else:
            status, note = B.ST_UNKNOWN, f"모르는 주문 상태({raw[:40]}) — 토스 앱에서 확인하세요"
        paid = {"fee": _num(ex.get("commission")), "tax": _num(ex.get("tax")), "settle_date": _day(ex.get("settlementDate"))} if filled > 0 else {}
        return B.OrderState(
            ORDER + str(o["orderId"]), market, str(o.get("symbol") or ""), B.SIDE_SELL if o.get("side") == "SELL" else B.SIDE_BUY,
            qty, filled, _num(ex.get("averageFilledPrice")), status,
            B.TYPE_MARKET if o.get("orderType") == "MARKET" else B.TYPE_LIMIT, _num(o.get("price")), _dt(o.get("orderedAt")),
            _dt(ex.get("filledAt")) or _dt(o.get("canceledAt")), note, **paid)

    def _how_ended(self, o: dict, market: str) -> tuple[str, str]:
        """체결되지 않은 수량이 왜 사라졌나: 장 마감 자동취소(만료)인가, 누가 취소했나."""
        at, ordered = _dt(o.get("canceledAt")), _dt(o.get("orderedAt"))
        if at is None:
            if o.get("status") == "PARTIAL_FILLED":     # 취소된 적이 없는데 끝났다
                return B.ST_EXPIRED, "일부만 체결된 채 장이 끝났습니다"
            return B.ST_CANCELLED, "취소됨(취소 시각이 없어 장 마감 자동취소인지 알 수 없습니다)"
        if ordered is not None and self._past_life(market, trade_date(market, ordered), at, o.get("timeInForce")):
            return B.ST_EXPIRED, "체결되지 않고 장이 끝나 자동 취소됐습니다"
        return B.ST_CANCELLED, "취소됨"

    def _past_life(self, market: str, day: date, at: datetime, tif) -> bool:
        """``at``이 그 거래일 주문의 유효 시간이 끝난 뒤인가."""
        ses = mh.session_for(market, day)
        if ses is None or at < ses.close:
            return False
        if tif == "CLS":
            return True
        # 국내 정규장 주문은 체결 시장에 따라 정규장 종료 직후 취소되기도 한다(명세). 그 뒤 애프터마켓 중의 취소는 사람이 한 것이다.
        if market == "KR" and at < ses.close + timedelta(minutes=10):
            return True
        return at >= self._after_market_end(market, day, ses.close) - timedelta(minutes=1)

    def _after_market_end(self, market: str, day: date, close: datetime) -> datetime:
        """그 거래일 애프터마켓 종료 시각(토스 장 운영 정보). 조회하지 못하면 문서 예시의 시각을 쓴다."""
        key = ("after", market, day)
        if key not in self.http.memo:
            try:
                today = _dict(self._calendar(market, day).get("today"))
                ses = self._sessions(market, today)
                if today.get("date") != day.isoformat() or not _dict(ses.get("regularMarket")):
                    raise self._malformed("장 운영 정보")
                self.http.memo[key] = _dt(_dict(ses.get("afterMarket")).get("endTime")) or close
            except B.BrokerError as e:
                log.warning("market calendar unavailable: %s", e.code)
                end = datetime(day.year, day.month, day.day, 20 if market == "KR" else 18, tzinfo=mh.TZ[market])
                return end.astimezone(timezone.utc)
        return self.http.memo[key]

    def get_order(self, order_id: str) -> Optional[B.OrderState]:
        if order_id.startswith(PROTECT):
            return self._fetch_protect(order_id[len(PROTECT):])
        if order_id.startswith(ORDER):
            return self._fetch_order(order_id[len(ORDER):])
        raise B.BrokerError(f"토스증권 주문번호가 아닙니다: {order_id[:40]!r}", code="bad-order-id")

    def list_open_orders(self) -> list[B.OrderState]:
        return [self._order_state(o, live=True) for o in self._orders("OPEN")]

    def list_fills(self, since: date) -> list[B.Fill]:
        """``since``(현지 거래일) 이후의 체결. 토스는 건별 체결을 주지 않아 **주문당 1건**(평균가·마지막 체결 시각)으로 합산된다."""
        rows = {}
        # 미체결 → 종료 순서로 읽어야 두 조회 사이에 끝난 주문이 빠지지 않는다. 같은 주문이면 나중(종료) 것을 쓴다.
        for o in self._orders("OPEN") + self._orders("CLOSED", **{"from": (since - FILL_LOOKBACK).isoformat()}):
            if o.get("status") not in ("CANCEL_REJECTED", "REPLACE_REJECTED"):      # 취소·정정 요청의 기록일 뿐 주문이 아니다
                rows[o.get("orderId")] = o
        out = []
        for o in rows.values():
            ex, market = _dict(o.get("execution")), _market(o)
            qty, price, at = _qty(ex.get("filledQuantity") or 0), _num(ex.get("averageFilledPrice")), _dt(ex.get("filledAt"))
            if not qty or qty < 0:
                continue
            if price is None:
                price = (_num(ex.get("filledAmount")) or 0.0) / qty
            day = trade_date(market, at) if at else None
            if day is None or day >= since:
                out.append(B.Fill(ORDER + str(o.get("orderId")), market, str(o.get("symbol") or ""),
                                  B.SIDE_SELL if o.get("side") == "SELL" else B.SIDE_BUY, qty, price, at, day))
        return out

    # ================================================================ 취소
    def _mutate(self, method: str, path: str, group: str, body: Optional[dict] = None) -> Reply:
        """취소 요청 한 번. 다시 보내지 않는다 — 429만 접수되지 않은 것이 확실하므로 기다렸다 한 번 더."""
        account = self._account()["seq"]
        rep = self.http.call(method, path, group, body=body, account=account)
        if rep.http == 429 and (rep.retry_after or 1.0) <= MAX_RETRY_AFTER:
            self.http.pause(rep.retry_after or 1.0)
            rep = self.http.call(method, path, group, body=body, account=account)
        return rep

    def cancel_order(self, order_id: str) -> B.OrderAck:
        """취소하고 확인한다. 이미 끝난 주문이면 그 최종 상태를 돌려준다.

        ``ST_CANCELLED`` = 확인됨, ``ST_NEW``/``ST_PARTIAL`` = 접수됐지만 아직 처리 중, ``ST_UNKNOWN`` = 확인 안 됨(다시 조회할 것)."""
        if order_id.startswith(PROTECT):
            return self._cancel_protect(order_id[len(PROTECT):])
        if order_id.startswith(ORDER):
            return self._cancel_plain(order_id[len(ORDER):])
        return self._refuse(f"토스증권 주문번호가 아닙니다: {order_id[:40]!r}")

    def _cancel_plain(self, oid: str) -> B.OrderAck:
        ref = ORDER + oid
        rep = self._mutate("POST", f"/api/v1/orders/{url_quote(oid, safe='')}/cancel", "ORDER", {})
        if rep.code == "already-processing":
            return B.OrderAck(B.ST_UNKNOWN, ref, self.http.explain(rep), rep.code)
        if rep.refused and rep.code not in _ALREADY_ENDED:
            return replace(self._refused(rep), order_id=ref)
        # 접수됐거나(200) 이미 끝났거나(409) 응답을 잃었다 → 원래 주문을 조회해 확정한다. 200은 '접수'일 뿐 취소 완료가 아니다.
        try:
            st = self._fetch_order(oid)
        except B.BrokerError as e:
            return B.OrderAck(B.ST_UNKNOWN, ref, f"취소를 확인하지 못했습니다: {e}", e.code)
        if st is not None and st.status in B.TERMINAL:
            self._freed[st.ticker] = self.clock()
            return B.OrderAck(st.status, ref, st.message or ("이미 전량 체결된 주문입니다" if st.status == B.ST_FILLED else "취소됨"))
        if st is not None and st.status in B.WORKING and rep.ok:
            return B.OrderAck(st.status, ref, "취소가 접수됐지만 아직 처리 중입니다")
        return B.OrderAck(B.ST_UNKNOWN, ref, f"취소를 확인하지 못했습니다: {st.message if st and st.message else self.http.explain(rep)}", rep.code)

    # ================================================================ 조건주문(서버 보호주문)
    def place_protect(self, req: B.ProtectRequest) -> B.OrderAck:
        m = req.market
        try:
            req.validate()
        except ValueError as e:
            return self._refuse(f"조건주문 내용이 올바르지 않습니다: {e}")
        if req.stop_trigger is not None and req.stop_limit is None and not TOSS_CAPS.can("protect_stop_market", m):
            raise B.NotSupported("미국 손절 조건주문은 지정가만 씁니다 — 얇은 시간대의 튀는 체결에 헐값으로 팔리지 않게", code="not-supported")
        today = mh.local_date("KR", self.clock())
        year = date(today.year + 1, today.month, 28 if (today.month, today.day) == (2, 29) else today.day)
        why = self._bad_request(m, req.ticker, req.client_key, req.stop_trigger, req.stop_limit, req.tp_trigger, req.tp_limit)
        if not why and not today <= req.expires <= year:
            why = f"만료일 {req.expires.isoformat()} 은(는) 오늘부터 1년 안이어야 합니다"
        if not why and not req.is_oco and ((req.stop_limit is not None and req.stop_limit >= req.stop_trigger)
                                           or (req.tp_trigger is not None and req.tp_limit < req.tp_trigger)):
            why = "손절은 주문가가 감시가보다 낮아야 하고, 익절은 주문가가 감시가 이상이어야 합니다(발동한 쪽을 구분할 수 없습니다)"
        if why:
            return self._refuse(why)
        try:
            price = self.get_quote(m, req.ticker).price
        except B.BrokerError as e:
            return self._not_sent("조건주문", e)
        for trig, met, ko in ((req.stop_trigger, price <= (req.stop_trigger or 0), "손절"),
                              (req.tp_trigger, price >= (req.tp_trigger or math.inf), "익절")):
            if trig is not None and met:
                return self._refuse(f"현재가 {ticks.fmt_price(m, price)} 가 이미 {ko} 감시가 {ticks.fmt_price(m, trig)} 를 지났습니다",
                                    B.REJ_ALREADY_MET, "condition-already-met")

        def leg(trigger: float, limit: Optional[float]) -> dict:
            return {"orderSide": "SELL", "triggerPrice": price_text(m, trigger),
                    **({} if limit is None else {"orderPrice": price_text(m, limit)})}

        stop = None if req.stop_trigger is None else leg(req.stop_trigger, req.stop_limit)
        tp = None if req.tp_trigger is None else leg(req.tp_trigger, req.tp_limit)
        body = {"clientOrderId": client_order_id(req.client_key), "symbol": req.ticker, "type": "OCO" if req.is_oco else "SINGLE",
                "quantity": str(req.qty), "orderType": "MARKET" if stop and "orderPrice" not in stop else "LIMIT",
                "expireDate": req.expires.isoformat(), "first": tp or stop}     # OCO는 first 감시가 > 현재가 > second 감시가
        if req.is_oco:
            body["second"] = stop
        ack = self._send(req.client_key, "/api/v1/conditional-orders", "CONDITIONAL_ORDER", body, "conditionalOrderId", PROTECT, "조건주문")
        if ack.status != B.ST_NEW:
            return ack
        cid = ack.order_id[len(PROTECT):]
        self._sent[cid] = {**req.to_dict(), "at": self.clock().isoformat()}
        return ack if req.is_oco or req.stop_trigger is None else self._right_way(req, cid, ack)

    def _right_way(self, req: B.ProtectRequest, cid: str, ack: B.OrderAck) -> B.OrderAck:
        """현재가를 확인하고 등록하는 사이에 가격이 손절가를 지났으면 '오르면 매도'로 걸렸을 수 있다. 발동하지 않고 있으면 거두고
        '이미 지남'으로 답한다 — 엔진이 그 자리에서 손절한다. 확인하지 못하면 등록된 것으로 둔다(다음 점검이 봉으로 판정한다)."""
        try:
            if self.get_quote(req.market, req.ticker).price > req.stop_trigger:
                return ack
            st = self._fetch_protect(cid)
            if st.leg or st.status != B.ST_NEW or not self._delete(cid).ok or self._born_late(cid):
                return ack                      # 제대로 발동했거나 발동하는 중이다
        except B.BrokerError as e:
            log.warning("could not verify the new stop: %s", e.code)
            return ack
        return B.OrderAck(B.ST_REJECTED, message="등록하는 사이 가격이 손절가를 지나 조건주문을 거뒀습니다", code="condition-already-met",
                          raw=ack.raw, reason=B.REJ_ALREADY_MET)

    def _remember(self, c: dict) -> None:
        cid = str(c.get("conditionalOrderId") or "")
        if cid:
            self._seen.pop(cid, None)
            self._seen[cid] = c
            while len(self._seen) > 500:
                self._seen.pop(next(iter(self._seen)), None)

    def _fetch_protect(self, cid: str) -> B.OrderState:
        try:
            c = self._get(f"/api/v1/conditional-orders/{url_quote(cid, safe='')}", "CONDITIONAL_ORDER_HISTORY")
        except TossError as e:
            if e.http == 404 and e.code == "conditional-order-not-found":
                return self._gone(cid)
            raise
        if not isinstance(c, dict):
            raise self._malformed("조건주문")
        self._remember(c)
        return self._protect_state(c)

    def _gone(self, cid: str) -> B.OrderState:
        """조회되지 않는 조건주문. 토스는 취소된 조건주문을 상세·목록에서 지운다(앱에서 수정하면 새 번호로 바뀐다)."""
        seen, r = self._seen.get(cid) or self._rebuilt(cid), self._request(cid)
        if cid not in self._deleted and not self._fired(seen):
            # 막 등록해 상세 조회가 늦는 것일 수 있다 → 진행 중 목록으로 확인. 거기에도 없으면 그 사이 만든 매도 주문이 있는지 본다
            live = next((c for c in self._conditionals() if c.get("conditionalOrderId") == cid), None)
            if live is not None:
                return self._protect_state(live)
            seen = self._trace(cid) or seen
            at = _dt(r["at"]) if r else None
            if not self._fired(seen) and cid not in self._asked_off and at is not None and self.clock() - at < JUST_NOW:
                return replace(self._protect_state({**seen, "status": "WATCHING"}), status=B.ST_UNKNOWN,
                               message="방금 등록한 조건주문이 토스에서 아직 조회되지 않습니다 — 토스 앱에서 확인하세요")
        s = self._protect_state({**seen, "status": "CANCELED"})
        if s.child_order_id:                    # 지워지기 전에 발동했다 → 만들어진 매도 주문을 끝까지 따라간 결과다
            return s
        return replace(s, message="취소됨" if cid in self._deleted else "앱에서 취소·수정됐거나 만료된 조건주문입니다")

    def _rebuilt(self, cid: str, leg: str = "", child: str = "", symbol: str = "") -> dict:
        """우리 요청으로 다시 만든 조건주문(토스가 더는 보여 주지 않을 때). ``child``는 그 다리가 만든 주문번호."""
        r = self._request(cid) or {}

        def make(name: str) -> Optional[dict]:
            return None if r.get(f"{name}_trigger") is None else {
                "orderSide": "SELL", "triggerPrice": r[f"{name}_trigger"], "orderPrice": r.get(f"{name}_limit"), "triggeredOrderId": child if name == leg else None}
        legs = [x for x in (make(B.LEG_TP), make(B.LEG_STOP)) if x]
        return {"conditionalOrderId": cid, "symbol": symbol or r.get("ticker"), "market": r.get("market"), "quantity": r.get("qty"), "createdAt": r.get("at"),
                **dict(zip(("first", "second"), legs))}

    def _trace(self, cid: str, since: Optional[datetime] = None) -> Optional[dict]:
        """사라진 우리 조건주문이 만들어 둔 매도 주문을 찾아, 발동한 조건주문의 모양으로 돌려준다. 없으면 None.

        저널이 이미 그 주문번호를 알면 그것을 쓴다. 모르면 등록한 뒤(``since``를 주면 그 뒤)에 나온 매도 가운데 종목·수량·주문가가 같고
        우리가 모르는 주문이다. 하나도 체결되지 않은 익절가 매도는 사용자가 조건주문을 지우고 직접 낸 것과 구분되지 않아 뺀다."""
        r, ours = self._request(cid), self._ours()
        if r is None:
            return None
        mine = ours.get(PROTECT + cid)
        if mine is not None and mine.child_order_id:
            return self._keep(self._rebuilt(cid, mine.leg, mine.child_order_id[len(ORDER):]))
        known = {i for x in ours.values() for i in (x.order_id, *x.children)}
        known |= {ORDER + str(x["triggeredOrderId"]) for c in self._seen.values() for _, x in self._fired(c)}
        start, key = since or (_dt(r["at"]) or self.clock()) - JUST_NOW, canon_key(f"{r['market']}:{r['ticker']}")
        hits = []
        for o in self._orders("OPEN") + self._orders("CLOSED", **{"from": mh.local_date("KR", start).isoformat()}):
            at, price = _dt(o.get("orderedAt")), None if o.get("orderType") == "MARKET" else _num(o.get("price"))
            if o.get("side") == "SELL" and ORDER + str(o.get("orderId")) not in known and at is not None and at >= start \
                    and canon_key(f"{_market(o)}:{o.get('symbol')}") == key and _qty(o.get("quantity")) == r["qty"]:
                filled = _num(_dict(o.get("execution")).get("filledQuantity")) or 0.0
                hits += [(filled, n, o) for n in (B.LEG_STOP, B.LEG_TP) if r.get(f"{n}_trigger") is not None and r.get(f"{n}_limit") == price
                         and (filled or since or n == B.LEG_STOP)]
        if not hits:
            return None
        _, leg, o = max(hits, key=lambda h: h[0])
        return self._keep(self._rebuilt(cid, leg, str(o["orderId"]), str(o.get("symbol"))))

    def _keep(self, c: dict) -> dict:
        self._remember(c)
        return c

    def _legs(self, c: dict) -> list[tuple[str, dict]]:
        """[(손절·익절 구분, 다리)]. 매수 다리와 구분할 수 없는 다리는 빈 문자열."""
        legs = [x for x in (c.get("first"), c.get("second")) if isinstance(x, dict)]
        trig = [_num(x.get("triggerPrice")) for x in legs]
        rate = [_num(x.get("targetProfitRate")) for x in legs]
        if len(legs) == 2:                      # OCO: 감시가가 높은 쪽이 익절. 값이 없으면 명세의 순서(first가 위)
            a, b = trig if None not in trig else rate if None not in rate else (1.0, 0.0)
            names = [B.LEG_TP, B.LEG_STOP] if a >= b else [B.LEG_STOP, B.LEG_TP]
        elif legs and (sent := self._request(str(c.get("conditionalOrderId") or ""))):      # 우리가 건 단일 조건주문
            names = [B.LEG_TP if sent.get("stop_trigger") is None else B.LEG_STOP]
        else:
            names = []
            for x, t, r in zip(legs, trig, rate):
                p = _num(x.get("orderPrice"))
                if r is not None:
                    names.append(B.LEG_TP if r >= 0 else B.LEG_STOP)
                elif c.get("orderType") == "MARKET" or (p is not None and t is not None and p < t):
                    names.append(B.LEG_STOP)
                else:
                    names.append(B.LEG_TP if t is not None else "")
        return [(n if x.get("orderSide") == "SELL" else "", x) for n, x in zip(names, legs)]

    def _fired(self, c: dict) -> list[tuple[str, dict]]:
        return [(n, x) for n, x in self._legs(c) if x.get("triggeredOrderId")]

    def _protect_state(self, c: dict, follow: bool = True) -> B.OrderState:
        """토스 조건주문 → 공통 상태. ``follow=False``(목록)면 발동해 만들어진 주문까지 조회하지 않는다."""
        legs, fired, raw = self._legs(c), self._fired(c), str(c.get("status") or "")
        trig = {n: _num(x.get("triggerPrice")) for n, x in legs if n}
        price = _num(legs[0][1].get("orderPrice")) if len(legs) == 1 else None
        note = " · ".join([f"수익률 조건 {x['targetProfitRate']}%" for _, x in legs if x.get("targetProfitRate") is not None]
                          + (["첫 매수 뒤 매도(OTO)"] if c.get("type") == "OTO" else []))
        s = B.OrderState(
            PROTECT + str(c.get("conditionalOrderId") or ""), _market(c), str(c.get("symbol") or ""),
            B.SIDE_SELL if not legs or any(x.get("orderSide") == "SELL" for _, x in legs) else B.SIDE_BUY,
            _qty(c.get("quantity")) or 0, 0, None, B.ST_NEW, B.TYPE_PROTECT, price, _dt(c.get("createdAt")), None, note,
            stop_trigger=trig.get(B.LEG_STOP), tp_trigger=trig.get(B.LEG_TP), paused=raw == "PAUSED" and not fired)
        unsure = lambda why, **k: replace(s, status=B.ST_UNKNOWN, message=f"{why} — 토스 앱에서 확인하세요", **k)     # noqa: E731
        if len(fired) == 1:
            leg, x = fired[0]
            s = replace(s, leg=leg, child_order_id=ORDER + str(x["triggeredOrderId"]), limit_price=_num(x.get("orderPrice")))
        elif not fired and raw in ("ORDERING", "ORDERED", "COMPLETED"):     # 번호가 아직 없다: 다리 상태로 어느 쪽인지만 적는다
            hot = [n for n, x in legs if x.get("status") in ("ORDERING", "ORDERED", "COMPLETED")]
            s = replace(s, leg=hot[0] if len(hot) == 1 else "")
        if not follow:
            return replace(s, message=" · ".join(x for x in (note, {"PAUSED": "일시중지됨"}.get(raw) or ("발동함" if s.leg else "")) if x))
        if len(fired) > 1:
            return unsure("두 조건 모두에 주문이 만들어졌습니다")
        if fired:
            return self._follow(s, raw, unsure)
        if raw in ("WATCHING", "PAUSED", "ORDERING"):
            return replace(s, message={"PAUSED": "일시중지됨 — 토스 앱에서 다시 켜기 전에는 발동하지 않습니다",
                                       "ORDERING": "발동 — 주문을 만드는 중"}.get(raw, note))
        if raw == "EXPIRED":
            return replace(s, status=B.ST_EXPIRED, message="만료일까지 감시가에 닿지 않았습니다")
        if raw in ("CANCELED", "CANCELLED"):
            return replace(s, status=B.ST_CANCELLED, message="취소됨")
        if raw in ("ORDERED", "COMPLETED"):
            return unsure("발동했다고 하지만 만들어진 주문번호가 없습니다")
        return unsure(f"모르는 조건주문 상태({raw[:40]})")

    def _follow(self, s: B.OrderState, raw: str, unsure: Callable) -> B.OrderState:
        """발동해 토스가 만든 매도 주문의 상태를 따라간다."""
        child = self._fetch_order(s.child_order_id[len(ORDER):])
        if child is None:
            return unsure("발동해 만든 주문을 조회할 수 없습니다")
        if raw in ("WATCHING", "PAUSED"):       # 주문 처리에 실패하면 감시로 돌아간다(공식 문서)
            if child.status in B.TERMINAL and not child.filled_qty:
                return replace(s, leg="", child_order_id="", message="앞서 발동한 주문이 체결 없이 끝나 다시 감시 중입니다")
            return unsure("감시 중인데 이미 만들어진 주문이 있습니다", filled_qty=child.filled_qty, avg_fill_price=child.avg_fill_price,
                          fee=child.fee, tax=child.tax, settle_date=child.settle_date)
        return replace(s, status=child.status, filled_qty=child.filled_qty, avg_fill_price=child.avg_fill_price,
                       fee=child.fee, tax=child.tax, settle_date=child.settle_date,
                       limit_price=child.limit_price, updated_at=child.updated_at, message=child.message)

    def list_protects(self) -> list[B.OrderState]:
        """진행 중인 매도 조건주문 전부 — 토스 앱에서 만든 것도 들어 있다. 매수만 하는 것은 뺀다(수량이 겹쳐 두 번 팔릴 일이 없다).
        체결 수량은 ``get_order``로만 알 수 있다."""
        return [s for s in (self._protect_state(c, follow=False) for c in self._conditionals()) if s.side == B.SIDE_SELL]

    def _delete(self, cid: str) -> Reply:
        self._asked_off.add(cid)
        rep = self._mutate("DELETE", f"/api/v1/conditional-orders/{url_quote(cid, safe='')}", "CONDITIONAL_ORDER")
        if rep.ok:
            self._deleted.add(cid)
            self._freed[str(self._seen.get(cid, {}).get("symbol") or "")] = self.clock()
        return rep

    def _cancel_protect(self, cid: str) -> B.OrderAck:
        """조건주문 취소. 발동한 뒤라면 토스가 만든 매도 주문을 취소한다.

        조건주문을 지워도 이미 접수된 매도 주문은 남고(공식 문서), 지우면 기록이 사라져 그 주문을 찾을 길이 없다.
        그래서 **먼저 조회**해 발동 여부를 확인한 뒤에만 지운다. 조회와 삭제 사이의 찰나에 발동하면 토스가 409로 알리거나,
        이미 주문까지 만들어졌으면 지워진다 → 가격이 감시가 근처일 때는 지운 뒤 그 주문이 있는지 찾아본다."""
        ref = PROTECT + cid
        for wait in (1.0, 1.0, None):
            st, raw = self._fetch_protect(cid), str(self._seen.get(cid, {}).get("status") or "")
            if raw != "ORDERING" or st.child_order_id or wait is None:
                break
            self.http.pause(wait)               # 주문이 만들어지는 중 — 번호가 나올 때까지 잠깐 기다린다
        if st.status in B.TERMINAL:
            return B.OrderAck(st.status, ref, st.message or "이미 끝난 조건주문입니다")
        if st.child_order_id:
            return self._cancel_fired(cid, st)
        if raw in ("ORDERING", "ORDERED", "COMPLETED"):
            return B.OrderAck(B.ST_UNKNOWN, ref, "발동했지만 만들어진 주문번호를 아직 알 수 없어 취소하지 않았습니다 — 잠시 후 다시 확인하세요")
        rep = self._delete(cid)
        if rep.ok:
            try:
                late = self._born_late(cid) if self._close_call(st) else None
            except B.BrokerError as e:          # 삭제는 이미 보냈다 — 예외로 나가면 호출자가 '취소 실패'로 읽는다
                return B.OrderAck(B.ST_UNKNOWN, ref, f"조건주문은 지웠지만 그 직전에 발동했는지 확인하지 못했습니다: {e}", e.code)
            return self._cancel_fired(cid, self._protect_state({**late, "status": "CANCELED"})) if late else \
                B.OrderAck(B.ST_CANCELLED, ref, "조건주문을 취소했습니다")
        if rep.code == "already-processing":
            return B.OrderAck(B.ST_UNKNOWN, ref, f"취소를 확인하지 못했습니다: {self.http.explain(rep)}", rep.code)
        if rep.refused and rep.http != 404:
            return replace(self._refused(rep), order_id=ref)
        try:                                    # 응답을 잃었거나 방금 사라졌다 → 다시 보내지 않고 조회로 확인한다
            st = self._fetch_protect(cid)
        except B.BrokerError as e:
            return B.OrderAck(B.ST_UNKNOWN, ref, f"취소를 확인하지 못했습니다: {e}", e.code)
        if st.status in B.TERMINAL:
            return B.OrderAck(st.status, ref, st.message)
        return B.OrderAck(B.ST_UNKNOWN, ref, f"취소를 확인하지 못했습니다: {self.http.explain(rep)}", rep.code)

    def _born_late(self, cid: str) -> Optional[dict]:
        """방금 지운 조건주문이 그 직전에 발동해 만든 매도 주문(``_trace``). 확인하지 못하면 예외를 던지고, 다음 조회가 다시 찾게 한다."""
        try:
            return self._trace(cid, self.clock() - JUST_NOW)
        except B.BrokerError:
            self._deleted.discard(cid)
            raise

    def _close_call(self, st: B.OrderState) -> bool:
        """방금 발동했을 수 있을 만큼 가격이 감시가에 가까운가(1% 안이거나 이미 지남). 모르면 그렇다고 본다."""
        try:
            price = self.get_quote(st.market, st.ticker).price
        except B.BrokerError:
            return True
        return (st.stop_trigger is not None and price <= st.stop_trigger * 1.01) or (st.tp_trigger is not None and price >= st.tp_trigger * 0.99)

    def _cancel_fired(self, cid: str, st: B.OrderState) -> B.OrderAck:
        ack = replace(self._cancel_plain(st.child_order_id[len(ORDER):]), order_id=PROTECT + cid)
        ended = ack.status in B.TERMINAL and not (ack.status == B.ST_REJECTED and ack.code)     # 코드가 있으면 '취소 요청'의 거절
        ack = replace(ack, message=f"발동해 만든 주문: {ack.message}")
        if not ended:
            return ack
        # 매도 주문은 끝났다. 조건주문이 아직 진행 중으로 남아 있으면 다시 발동하거나 새 OCO 등록을 막지 않게 지운다.
        # 취소를 이미 보냈으므로 여기서부터는 예외를 던지지 않는다(호출자가 '취소 실패'로 오해한다).
        try:
            raw = (self._group_json(cid) or {}).get("status")
            if raw not in _GROUP_LIVE or (raw == "ORDERED" and ack.status == B.ST_FILLED):
                return ack
            rep = self._delete(cid)
            if rep.ok or rep.http == 404 or raw == "ORDERED":
                return ack
            why = self.http.explain(rep)
        except B.BrokerError as e:
            why = str(e)
        return B.OrderAck(B.ST_UNKNOWN, PROTECT + cid, f"매도 주문은 취소됐지만 조건주문이 남아 있는지 확인하지 못했습니다: {why}")

    def _group_json(self, cid: str) -> Optional[dict]:
        try:
            c = self._get(f"/api/v1/conditional-orders/{url_quote(cid, safe='')}", "CONDITIONAL_ORDER_HISTORY")
        except TossError as e:
            if e.http == 404:
                return None
            raise
        if isinstance(c, dict):
            self._remember(c)
        return _dict(c)
