"""토스증권 Open API 전송 계층 — 토큰·호출 한도·재시도·비밀값 가리기(docs/trading-architecture.md §10.1).

여기서는 HTTP만 다룬다. 주문의 의미(접수·거절·결과 불명)는 ``toss.py``가 정한다.

- 기본 URL은 고정이고 HTTPS 검증을 끄지 않는다. 리다이렉트·프록시·.netrc·쿠키를 쓰지 않는다.
- 접근토큰은 **클라이언트당 1개만 유효**하다(새로 발급하면 이전 것은 즉시 무효). 그래서 앱·일일 점검·감시가 파일
  하나(``cfg.token_path``)를 같이 쓴다. 발급은 파일 잠금 안에서만 하고, 잠금을 얻은 뒤 파일을 다시 읽어 그 사이
  다른 프로세스가 갱신했으면 그 토큰을 쓴다.
- 조회(GET)만 일시 오류에 재시도한다. 쓰기(POST·DELETE)는 한 번 보내고 결과를 ``Reply``로 돌려준다. 예외는 토큰
  401뿐이다 — 인증에서 막힌 요청은 처리되지 않은 것이 확실하므로 새 토큰으로 한 번 더 보낸다.
- 토큰·client_id·client_secret·계좌번호는 이 층 밖으로 나가는 문자열에 남기지 않는다(``Redactor``). requests 예외의
  원문은 싣지 않고 종류만 적는다(원문에는 요청 객체가 딸려 온다).
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import ssl
import threading
import time
from dataclasses import dataclass, field, replace
from http.cookiejar import DefaultCookiePolicy
from pathlib import Path
from typing import Callable, Mapping, Optional

import requests
from requests.adapters import HTTPAdapter
from urllib3 import exceptions as u3

from screener.trading.journal import redact
from screener.trading.store import LockTimeout, StoreError, file_lock, read_json, write_json

from . import base as B

log = logging.getLogger(__name__)

BASE_URL = "https://openapi.tossinvest.com"
TIMEOUT = (5.0, 10.0)               # (연결, 읽기) 초
TOKEN_MARGIN = 600.0                # 만료 10분 전부터 새로 받는다
TOKEN_LOCK_TIMEOUT = 45.0           # 잠금을 쥔 쪽이 발급(최대 약 40초)을 끝낼 때까지 기다린다
GET_WAITS = (0.5, 1.5)              # 조회 재시도 간격(= 최대 3번 시도)
MAX_RETRY_AFTER = 10.0              # 429가 이보다 오래 기다리라고 하면 이번에는 포기한다

# API 그룹별 초당 한도(overview.md "Rate Limits", v1.2.32). ORDER_INFO는 09:00~09:10 피크값(3)에 맞춘다.
RATE = {"AUTH": 5, "ACCOUNT": 1, "ASSET": 5, "MARKET_INFO": 3, "MARKET_DATA": 15, "ORDER": 10, "ORDER_HISTORY": 5,
        "ORDER_INFO": 3, "CONDITIONAL_ORDER": 5, "CONDITIONAL_ORDER_HISTORY": 10}

TOKEN_401 = ("invalid-token", "expired-token", "token-revoked", "")      # 새 토큰으로 풀릴 수 있는 401

IP_HELP = ("허용 IP가 아닙니다 — 토스증권 PC 웹(WTS) 설정 > Open API > 허용 IP 관리에 이 PC의 공인 IP를 "
           "등록하세요(네이버에서 '내 IP' 검색)")

# 오류 코드 → 사람이 읽을 이유(overview.md "에러 응답", 각 엔드포인트 명세). 없는 코드는 서버 문구를 쓴다.
KO = {
    # 인증·계좌
    "ip-not-allowed": IP_HELP, "access_denied": IP_HELP,
    "invalid_client": "client_id 또는 client_secret이 올바르지 않습니다 — WTS 설정 > Open API의 복사 버튼으로 다시 복사해 .env에 넣으세요",
    "invalid_request": "토큰 발급 요청 형식이 잘못됐습니다 — .env의 TOSS_CLIENT_ID·TOSS_CLIENT_SECRET이 비었거나 깨지지 않았는지 확인하세요",
    "invalid-token": "접근토큰이 유효하지 않습니다", "expired-token": "접근토큰이 만료됐습니다",
    "token-revoked": "다른 곳에서 토큰을 새로 발급해 이 토큰이 무효가 됐습니다 — 같은 키를 쓰는 다른 프로그램이 있는지 확인하세요",
    "login-user-not-found": "토큰에 연결된 토스 로그인 정보를 찾을 수 없습니다 — WTS에서 Open API 키를 확인하세요",
    "edge-blocked": "토스 서버 앞단이 요청을 막았습니다 — .env의 키 값에 다른 문자열이 들어가지 않았는지 확인하세요",
    "forbidden": "이 기능을 쓸 권한이 없습니다",
    "account-not-found": "계좌를 찾을 수 없습니다 — .env의 TOSS_ACCOUNT_SEQ를 확인하세요",
    "account-header-required": "계좌 식별 헤더가 빠졌습니다(프로그램 오류)",
    "account-restricted": "계좌 상태가 이 주문을 허용하지 않습니다(매매 제한·계좌 종류를 토스 앱에서 확인하세요)",
    "prerequisite-required": "약관 동의·투자성향 등록·위험 고지가 끝나지 않은 종목입니다 — 토스 앱에서 그 종목의 구매 화면에 들어가 "
                             "안내대로 등록한 뒤 다시 시도하세요",
    "investor-exchange-not-integrated": "계좌의 거래소 설정이 통합(SOR)이 아닙니다 — 토스 앱의 거래소 설정을 '통합'으로 바꾸세요",
    # 주문
    "invalid-request": "요청 내용이 올바르지 않습니다",
    "confirm-high-value-required": "1억 원 이상 주문은 이 도구로 내지 않습니다 — 토스 앱에서 직접 주문하세요",
    "max-order-amount-exceeded": "1회 최대 주문금액(30억 원)을 넘습니다",
    "order-limit-exceeded": "토스에 설정된 주문 한도를 넘습니다",
    "insufficient-buying-power": "주문 가능 금액이 부족합니다(Open API 주문은 자동 환전되지 않습니다)",
    "insufficient-sellable-quantity": "매도 가능 수량이 부족합니다 — 걸려 있는 매도 주문·조건주문이 있는지 확인하세요",
    "opposite-pending-order-exists": "같은 종목에 반대 방향의 미체결 주문이 있습니다 — 취소하거나 체결된 뒤 다시 주문하세요",
    "order-hours-closed": "지금은 이 주문을 받지 않는 시간입니다",
    "order-type-not-allowed": "지금은 쓸 수 없는 주문 유형입니다",
    "amount-order-outside-regular-hours": "금액 주문은 정규장에만 낼 수 있습니다",
    "fractional-quantity-outside-regular-hours": "소수점 수량 주문은 정규장에만 낼 수 있습니다",
    "price-out-of-range": "가격이 상·하한가 범위를 벗어났습니다",
    "stock-restricted": "거래가 제한된 종목입니다",
    "stock-not-found": "토스에서 찾을 수 없는 종목입니다(상장폐지·티커 변경 확인)",
    "market-not-supported-for-stock": "이 종목은 통합(SOR) 주문으로 거래할 수 없습니다",
    "request-in-progress": "같은 주문이 아직 처리 중입니다",
    "idempotency-key-conflict": "같은 주문 키로 내용이 다른 주문이 이미 전송된 적이 있습니다",
    # 조건주문·취소
    "duplicate-conditional-order": "이 종목에 이미 OCO·OTO 조건주문이 있습니다(종목당 1개)",
    "condition-already-met": "현재가가 이미 감시가를 지났습니다",
    "conditional-order-not-found": "조건주문을 찾을 수 없습니다",
    "order-not-found": "주문을 찾을 수 없습니다",
    "already-processing": "주문 상태가 바뀌는 중이라 취소하지 못했습니다",
    "already-filled": "이미 체결된 주문입니다", "already-canceled": "이미 취소된 주문입니다",
    "already-modified": "이미 정정된 주문입니다", "already-rejected": "이미 거부된 주문입니다",
    "cancel-restricted": "취소할 수 없는 주문입니다",
    # 한도·장애
    "rate-limit-exceeded": "토스 호출 한도를 넘었습니다", "edge-rate-limit-exceeded": "토스 호출 한도를 넘었습니다",
    "maintenance": "토스증권 시스템 점검 중입니다", "internal-error": "토스증권 서버의 일시 장애입니다",
}
_SHOW_SERVER_TEXT = ("invalid-request", "invalid_request", "invalid_client")    # 어느 값이 틀렸는지는 서버 문구에 있다


@dataclass(frozen=True)
class Reply:
    """HTTP 응답 한 건, 또는 응답 없음(``http == 0``)."""

    http: int
    body: object = None                 # 해석한 JSON
    code: str = ""                      # error.code(공통 형식) 또는 error(OAuth 형식)
    message: str = ""                   # 서버 문구(비밀값 제거됨)
    data: dict = field(default_factory=dict)
    request_id: str = ""                # 토스에 문의할 때 쓰는 번호
    retry_after: Optional[float] = None
    sent: bool = True                   # False = 연결도 되지 않아 서버에 닿지 않은 것이 확실
    note: str = ""                      # 응답이 없는 이유

    @property
    def ok(self) -> bool:
        return 200 <= self.http < 300 and not self.code

    @property
    def result(self):
        """공통 형식의 ``result``. 형식이 다르면 None."""
        return self.body.get("result") if isinstance(self.body, dict) else None

    @property
    def refused(self) -> bool:
        """서버가 받아서 거절했다(4xx) = 처리되지 않은 것이 확실. 408은 중간 장비가 낼 수 있어 제외한다."""
        return 400 <= self.http < 500 and self.http != 408


class TossError(B.BrokerError):
    """토스가 거절했거나 응답이 없는 요청. ``reply``로 HTTP 상태와 힌트를 볼 수 있다."""

    def __init__(self, message: str, reply: Reply):
        super().__init__(message, code=reply.code or (f"http-{reply.http}" if reply.http else "no-response"),
                         retryable=not reply.refused or reply.http == 429)
        self.reply = replace(reply, body=None)

    @property
    def http(self) -> int:
        return self.reply.http


class Redactor:
    """알고 있는 비밀값을 문자열에서 지운다."""

    def __init__(self):
        self._values: tuple[str, ...] = ()

    def __repr__(self) -> str:
        return f"<Redactor {len(self._values)}>"

    def add(self, *values) -> None:
        new = {s for v in values if v for s in (str(v).strip(), str(v).strip().replace("-", "")) if len(s) >= 4}
        if not new <= set(self._values):
            self._values = tuple(sorted(new | set(self._values), key=len, reverse=True))

    def __call__(self, obj):
        if isinstance(obj, str):
            for s in self._values:
                obj = obj.replace(s, "***")
            return obj
        if isinstance(obj, dict):
            return {str(k): self(v) for k, v in obj.items()}
        if isinstance(obj, (list, tuple)):
            return [self(v) for v in obj]
        return obj


class Pacer:
    """그룹별 최소 간격. 응답 헤더가 더 낮은 한도를 알려 주면(의심 IP는 1회/초) 그쪽을 따른다."""

    def __init__(self, mono: Callable[[], float], sleep: Callable[[float], None]):
        self._mono, self._sleep, self._lock = mono, sleep, threading.Lock()
        self._next: dict[str, float] = {}
        self._limit: dict[str, int] = dict(RATE)

    def wait(self, group: str) -> None:
        with self._lock:
            now = self._mono()
            at = max(now, self._next.get(group, now))
            self._next[group] = at + 1.05 / self._limit[group]
        if at > now:
            self._sleep(at - now)

    def observe(self, group: str, header: Optional[str]) -> None:
        with contextlib.suppress(TypeError, ValueError):
            n = int(header)
            if n > 0:
                self._limit[group] = min(n, RATE[group])


class Stopwatch:
    """처음부터 지난 시간. PC가 잠들면 단조 시계가 멈출 수 있어 벽시계도 함께 보고 **더 긴 쪽**을 믿는다."""

    def __init__(self, mono: Callable[[], float], wall: Callable[[], float]):
        self._mono, self._wall = mono, wall
        self._m0, self._w0 = mono(), wall()

    def __call__(self) -> float:
        return max(self._mono() - self._m0, self._wall() - self._w0)


def never_sent(e: BaseException) -> bool:
    """TCP·TLS 연결이 맺어지지 않아 요청이 나가지 않은 것이 확실한 예외인가. 확실하지 않으면 False."""
    if isinstance(e, requests.exceptions.ConnectTimeout):
        return True
    for _ in range(8):
        if isinstance(e, (u3.NewConnectionError, u3.ConnectTimeoutError, ssl.SSLCertVerificationError)):
            return True
        inner = getattr(e, "reason", None)
        if not isinstance(inner, BaseException):
            inner = next((a for a in getattr(e, "args", ()) if isinstance(a, BaseException)), None)
        if inner is None or inner is e:
            return False
        e = inner
    return False


def _why(e: BaseException) -> str:
    x = requests.exceptions
    for cls, text in ((x.ConnectTimeout, "연결 시간 초과"), (x.ReadTimeout, "응답 시간 초과"), (x.SSLError, "보안 연결(TLS) 오류"),
                      (x.ConnectionError, "연결 실패" if never_sent(e) else "연결 끊김"), (x.ChunkedEncodingError, "응답이 도중에 끊김")):
        if isinstance(e, cls):
            return text
    return e.__class__.__name__


def _seconds(v) -> Optional[float]:
    try:
        f = float(v)
        return f if 0 <= f < 31_536_000 else None
    except (TypeError, ValueError):
        return None


class TokenCache:
    """프로세스들이 함께 쓰는 접근토큰 파일. 토큰·만료 시각·client_id의 해시만 담는다."""

    def __init__(self, path: Path, client_id: str, issue: Callable[[], tuple[str, float]], wall: Callable[[], float],
                 redactor: Redactor):
        self.path, self._issue, self._wall, self._redactor = Path(path), issue, wall, redactor
        self._client = hashlib.sha256(client_id.encode("utf-8")).hexdigest()[:16]

    def _read(self, stale: str) -> str:
        """쓸 수 있는 토큰, 없으면 빈 문자열. ``stale``은 서버가 방금 거부한 토큰."""
        try:
            d = read_json(self.path, None)
        except StoreError:
            return ""                       # 깨진 파일 → 새로 발급해 덮어쓴다
        if not isinstance(d, dict) or d.get("client") != self._client:
            return ""
        tok, exp = d.get("access_token"), d.get("expires_at")
        if not isinstance(tok, str) or not tok or isinstance(exp, bool) or not isinstance(exp, (int, float)):
            return ""
        self._redactor.add(tok)
        return "" if tok == stale or exp - TOKEN_MARGIN <= self._wall() else tok

    def get(self, stale: str = "") -> str:
        tok = self._read(stale)
        if tok:
            return tok
        try:
            if not self.path.parent.exists():
                # Windows의 %LOCALAPPDATA%는 이미 그 사용자만 읽는다. 거기서 0o700을 주면(파이썬 3.12.4+) 소유자 전용 권한이
                # 새로 붙어, 관리자 권한의 예약 작업이 만든 폴더를 일반 권한의 화면이 열지 못할 수 있다.
                self.path.parent.mkdir(mode=0o777 if os.name == "nt" else 0o700, parents=True, exist_ok=True)
            with file_lock(self.path.with_name(self.path.name + ".lock"), TOKEN_LOCK_TIMEOUT):
                tok = self._read(stale)     # 잠금을 기다리는 사이 다른 프로세스가 갱신했을 수 있다
                if not tok:
                    tok, ttl = self._issue()
                    self._write({"client": self._client, "access_token": tok, "expires_at": int(self._wall() + ttl)})
                return tok
        except LockTimeout:
            why = "다른 프로세스가 토스 토큰을 갱신하는 중이라 기다리다 멈췄습니다 — 잠시 후 다시 시도하세요"
        except (StoreError, OSError) as e:  # 공유하지 못하는 토큰은 다른 프로세스를 끊는다 → 쓰지 않고 멈춘다
            why = f"토큰 파일({self.path.name})을 쓸 수 없습니다: {e.__class__.__name__}"
        raise B.BrokerError(why, code="token-file", retryable=True)

    def _write(self, doc: dict) -> None:
        try:
            write_json(self.path, doc)
        except StoreError:                  # 옛 파일이 읽을 수 없게 깨져 있다
            with contextlib.suppress(OSError):
                self.path.unlink()
            write_json(self.path, doc)
        if os.name != "nt":
            os.chmod(self.path, 0o600)


class TossHttp:
    """한 클라이언트(client_id)의 연결. 프로세스 안에서 하나를 같이 쓴다(``shared_http``)."""

    def __init__(self, token_path: Path, client_id: str, client_secret: str, *, transport=None,
                 wall: Callable[[], float] = time.time, mono: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep):
        self.clean = Redactor()
        self.clean.add(client_id, client_secret)
        self.__form = {"grant_type": "client_credentials", "client_id": client_id, "client_secret": client_secret}
        self._wall, self._mono, self._sleep = wall, mono, sleep
        self._pacer = Pacer(mono, sleep)
        self.tokens = TokenCache(token_path, client_id, self._issue, wall, self.clean)
        self.memo: dict = {}                # 어댑터의 프로세스 안 캐시(계좌, 본 적 있는 조건주문, 장 운영 시간)
        s = requests.Session()
        s.trust_env = False
        s.cookies.set_policy(DefaultCookiePolicy(allowed_domains=[]))
        s.mount("https://", transport or HTTPAdapter(max_retries=0))
        self._session = s                   # 만든 뒤 바꾸지 않는다 → 스레드가 같이 써도 된다

    def __repr__(self) -> str:
        return "<TossHttp>"

    def pause(self, seconds: float) -> None:
        self._sleep(seconds)

    def stopwatch(self) -> Stopwatch:
        return Stopwatch(self._mono, self._wall)

    # ---- 한 번 보내기 ----
    def _once(self, method: str, path: str, group: str, *, params=None, data=None, headers=None, timeout=None,
              alive: Optional[Callable[[], bool]] = None) -> Reply:
        self._pacer.wait(group)
        if alive is not None and not alive():       # 순서를 기다리는 사이 보내도 되는 시한이 지났다
            return Reply(0, sent=False, note="전송 시한 초과")
        failed = r = None
        try:
            r = self._session.request(method, BASE_URL + path, params=params, data=data, headers=headers,
                                      timeout=timeout or TIMEOUT, allow_redirects=False)
        except Exception as e:  # noqa: BLE001 — 어떤 오류든 '보냈을 수도 있음'으로 다룬다
            failed = Reply(0, sent=not never_sent(e), note=_why(e))
        if failed is not None:                      # except 밖에서 처리해, 요청 객체가 붙은 원본 예외를 연결하지 않는다
            log.warning("toss %s %s: %s", method, path, failed.note)
            return failed
        self._pacer.observe(group, r.headers.get("X-RateLimit-Limit"))
        rep = self._parse(r)
        if not rep.ok:
            log.info("toss %s %s: HTTP %s %s %s", method, path, rep.http, rep.code, rep.request_id)
        return rep

    def _parse(self, r: requests.Response) -> Reply:
        try:
            doc = json.loads(r.content) if r.content else None
        except ValueError:
            doc = None
        err = doc.get("error") if isinstance(doc, dict) else None
        code = message = rid = ""
        data: dict = {}
        if isinstance(err, dict):
            code, message, rid = (str(err.get(k) or "") for k in ("code", "message", "requestId"))
            data = err["data"] if isinstance(err.get("data"), dict) else {}
        elif isinstance(err, str):                  # OAuth 표준 형식(토큰 발급)
            code, message = err, str(doc.get("error_description") or "")
        for h in ("X-Request-Id", "referenceId", "x-amz-cf-id"):
            rid = rid or r.headers.get(h) or ""
        code, message, rid = (self.clean(v) for v in (code, message, rid))
        retry = _seconds(r.headers.get("Retry-After"))
        return Reply(r.status_code, doc, code[:64], message[:300], self.clean(redact(data)), rid[:80],
                     retry if retry is not None else _seconds(data.get("retryAfterSeconds")))

    # ---- 토큰 ----
    def _issue(self) -> tuple[str, float]:
        """새 토큰 발급(다시 보내도 해가 없다 — 앞선 토큰이 무효가 될 뿐). 잠금 안에서만 불린다."""
        for last in (False, True):
            rep = self._once("POST", "/oauth2/token", "AUTH", data=self.__form, headers={"Accept": "application/json"})
            doc = rep.body if isinstance(rep.body, dict) else {}
            tok = doc.get("access_token")
            if rep.ok and isinstance(tok, str) and tok:
                self.clean.add(tok)
                return tok, _seconds(doc.get("expires_in")) or 3_600.0
            if last or (rep.refused and rep.http != 429):
                break
            self.pause(min(rep.retry_after or 1.0, MAX_RETRY_AFTER))
        raise self.error(rep, "토스증권 토큰 발급 실패")

    # ---- 인증된 호출 ----
    def call(self, method: str, path: str, group: str, *, params=None, body: Optional[dict] = None, account: str = "",
             timeout=None, alive: Optional[Callable[[], bool]] = None) -> Reply:
        """한 번 보낸다. 토큰 401이면 파일을 다시 읽고, 같은 토큰이면 새로 발급해 한 번 더 보낸다.

        토큰을 얻지 못하면 BrokerError — 이때 요청은 나가지 않았거나 401로 막혔다."""
        payload = None if body is None else json.dumps(body, ensure_ascii=False, separators=(",", ":"),
                                                       allow_nan=False).encode("utf-8")
        token = self.tokens.get()
        for last in (False, True):
            headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
            if account:
                headers["X-Tossinvest-Account"] = account
            if payload is not None:
                headers["Content-Type"] = "application/json"
            rep = self._once(method, path, group, params=params, data=payload, headers=headers, timeout=timeout, alive=alive)
            if last or rep.http != 401 or rep.code not in TOKEN_401:
                break
            token = self.tokens.get(stale=token)
        return rep

    def get(self, path: str, group: str, params: Optional[dict] = None, account: str = ""):
        """조회. 일시 오류(응답 없음·5xx·429·형식 이상)는 짧게 재시도하고, 끝내 안 되면 ``TossError``."""
        for wait in (*GET_WAITS, None):
            rep = self.call("GET", path, group, params=params, account=account)
            if rep.ok and rep.result is not None:
                return rep.result
            if rep.http == 429:
                asked = rep.retry_after or 1.0
                wait = None if wait is None or asked > MAX_RETRY_AFTER else max(wait, asked)
            if wait is None or (rep.refused and rep.http != 429):
                break
            self.pause(wait)
        raise self.error(rep)

    # ---- 사람이 읽을 설명 ----
    def error(self, rep: Reply, what: str = "") -> TossError:
        text = self.explain(rep)
        return TossError(f"{what}: {text}" if what else text, rep)

    def explain(self, rep: Reply) -> str:
        if rep.http == 0:
            text = (f"토스증권의 응답을 받지 못했습니다({rep.note})" if rep.sent else
                    f"토스증권 서버에 연결하지 못했습니다({rep.note})")
        elif rep.ok:
            text = "토스증권 응답의 형식이 예상과 다릅니다"
        else:
            text = KO.get(rep.code) or rep.message or ("토스증권 서버 오류" if rep.http >= 500 else "토스증권이 요청을 거절했습니다")
            if rep.code in _SHOW_SERVER_TEXT and rep.message:
                text += f": {rep.message}"
            near = rep.data.get("nearestPrices")
            if isinstance(near, list) and near:
                text += f" (가까운 호가: {', '.join(str(x) for x in near[:4])})"
            elif rep.data.get("field"):
                text += f" (항목: {str(rep.data['field'])[:40]})"
        ref = [x for x in (rep.code or (f"HTTP {rep.http}" if rep.http else ""),
                           f"requestId {rep.request_id}" if rep.request_id else "") if x]
        return self.clean(f"{text} [{', '.join(ref)}]" if ref else text)

    def raw(self, rep: Reply) -> dict:
        """저널에 남길 원본(비밀값 제거). 성공 응답은 ``result``만 담는다."""
        out = {"http": rep.http, "code": rep.code, "message": rep.message, "data": rep.data, "requestId": rep.request_id,
               "note": rep.note, "result": rep.result if rep.ok else None}
        return self.clean({k: v for k, v in out.items() if v not in ("", None, {})})


_shared: dict[str, TossHttp] = {}
_shared_guard = threading.Lock()


def shared_http(cfg, env: Optional[Mapping[str, str]] = None) -> TossHttp:
    """이 프로세스가 같이 쓰는 연결. 화면은 조작마다 어댑터를 새로 만들지만 연결·한도·계좌 캐시는 이어 쓴다."""
    env = os.environ if env is None else env
    cid, secret = ((env.get(k) or "").strip() for k in ("TOSS_CLIENT_ID", "TOSS_CLIENT_SECRET"))
    if not cid or not secret:
        raise B.BrokerError("토스증권 키가 없습니다(TOSS_CLIENT_ID, TOSS_CLIENT_SECRET) — .env를 확인하세요", code="CONFIG")
    path = Path(cfg.token_path)
    key = hashlib.sha256("\0".join((cid, secret, str(path))).encode("utf-8")).hexdigest()
    with _shared_guard:
        if key not in _shared:
            _shared[key] = TossHttp(path, cid, secret)
        return _shared[key]
