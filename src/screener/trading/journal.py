"""주문 저널(append-only JSONL) + 멱등 키.

이벤트를 키별로 접으면 주문의 현재 상태가 된다. 순서가 곧 안전장치다:

    intent (fsync) → broker.place_order → submit → state* → book_begin → (장부 쓰기) → book_done

- intent만 있고 submit이 없으면 "보냈는지 모름"(status=unknown). 엔진은 증권사와 대조할 뿐 다시 보내지 않는다.
- book_begin만 있으면 장부 반영 도중 죽은 것 — 장부 수량을 from/to와 비교해 이어서 처리한다.
- 마지막 줄이 잘려 있어도(정전) 안전하다: 잘린 intent는 아직 전송 전, 잘린 submit은 '결과 불명'이 된다.
- 계좌번호·키는 쓰지 않는다. 어댑터가 가린 raw를 여기서 한 번 더 거른다.
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Optional

from screener.broker import base as B

from .config import BROKER_ENV
from .store import StoreError, file_lock

ST_ABANDONED = "abandoned"     # 결과 불명 주문을 사용자가 확인하고 종결한 상태(저널 전용)
CLOSED = tuple(B.TERMINAL) + (ST_ABANDONED,)

_SECRET_KEYS = re.compile(r"(cano|acnt|account|appkey|app_key|appsecret|app_secret|secret|token|authorization)", re.I)


def redact(obj, by_name: bool = True):
    """알려진 비밀값(환경변수의 증권사 키·계좌)과, ``by_name``이면 비밀스러운 키 이름의 값도 가린다."""
    if isinstance(obj, dict):
        return {str(k): ("***" if by_name and _SECRET_KEYS.search(str(k)) and v else redact(v, by_name)) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [redact(v, by_name) for v in obj]
    if isinstance(obj, str):
        for names in BROKER_ENV.values():
            for name in names.values():
                v = (os.environ.get(name) or "").strip()
                for s in {v, v.replace("-", ""), v.split("-")[0]}:
                    if len(s) >= 6:
                        obj = obj.replace(s, "***")
        return obj
    return obj


def make_key(mode: str, market: str, ticker: str, kind: str, trigger_id: str, armed_stamp: str) -> str:
    return f"{mode}:{market}:{ticker}:{kind}:{trigger_id}:{armed_stamp}"


@dataclass
class OrderRecord:
    key: str
    intent_at: str = ""
    market: str = ""
    ticker: str = ""
    kind: str = ""              # stop | tp | manual
    auto: bool = False
    resting: bool = False       # 익절 지정가 유지 주문
    request: dict = field(default_factory=dict)
    session: str = ""           # 이 주문이 유효한 세션 날짜
    reason: str = ""
    meta: dict = field(default_factory=dict)
    submitted: bool = False
    status: str = B.ST_UNKNOWN
    order_id: str = ""
    message: str = ""
    filled_qty: int = 0
    avg_fill_price: Optional[float] = None
    applied_qty: int = 0        # 장부에 반영한 누적 체결 수량
    applied_notional: float = 0.0
    fee: Optional[float] = None         # 증권사가 알려 준 누적 수수료·세금·결제일(알려 주지 않으면 None)
    tax: Optional[float] = None
    settle_date: str = ""
    applied_fee: float = 0.0            # 그 가운데 원장에 적은 몫
    applied_tax: float = 0.0
    pending_book: Optional[dict] = None
    cancel_by: str = ""         # "" | engine | user
    doubt: bool = False         # 취소를 요청했지만 결과를 확인하지 못했다 — 살아 있다고도 없다고도 말할 수 없다
    cancel_note: Optional[dict] = None  # 취소가 확인되면 보낼 알림 {"text","level","send"}
    reject_reason: str = ""     # broker.base.REJ_*
    transient: bool = False     # 거절 사유가 주문 내용이 아니라 시간대·장애·연결이다(재시도 횟수로 세지 않는다)
    settled: bool = False       # 끝난 결과를 규칙·알림에 반영했다
    frozen: bool = False        # 동기화가 이미 장부를 맞췄다 — 나중에 확인되는 체결을 장부에서 또 빼지 않는다
    price_due: Optional[dict] = None    # 체결가를 아직 모르는 수량(원장에 못 적은 것)
    server: Optional[dict] = None       # 앱에서 바뀐 보호주문의 현재 내용 {"stop","tp","qty","paused"}
    server_at: str = ""                 # 그 상태를 처음 본 시각(내용이 또 바뀌어도 그대로) — 원래대로 돌아오면 비운다
    children: tuple = ()        # 이 보호주문이 만든 매도 주문들(발동했다 다시 감시로 돌아가도 남긴다)
    leg: str = ""               # 보호주문: 발동한 쪽(stop | tp)
    child_order_id: str = ""    # 보호주문: 발동해 증권사가 만든 매도 주문
    fill_date: str = ""         # 체결된 거래일(알 수 있을 때)
    updated_at: str = ""

    @property
    def is_protect(self) -> bool:
        return self.kind == "protect"

    @property
    def kinds(self) -> tuple[str, ...]:
        """이 주문이 대신하는 규칙들. 보호주문(OCO)은 둘일 수 있다."""
        return tuple(self.meta.get("kinds") or ()) if self.is_protect else (self.kind,)

    @property
    def rule_kind(self) -> str:
        """체결이 귀속되는 규칙. 보호주문은 발동한 쪽."""
        return self.leg if self.is_protect else self.kind

    @property
    def is_open(self) -> bool:
        return self.status not in CLOSED

    @property
    def holding_key(self) -> str:
        return f"{self.market}:{self.ticker}"

    @property
    def qty(self) -> int:
        return int(self.request.get("qty") or 0)

    @property
    def side(self) -> str:
        return str(self.request.get("side") or "")

    @property
    def remaining(self) -> int:
        return max(0, self.qty - self.filled_qty)

    def to_dict(self) -> dict:
        r = self.request
        return {"key": self.key, "at": self.intent_at, "updated_at": self.updated_at, "market": self.market,
                "ticker": self.ticker, "kind": self.kind, "auto": self.auto, "resting": self.resting,
                "side": self.side, "qty": self.qty, "order_type": r.get("order_type"),
                "limit_price": r.get("limit_price"), "when": r.get("when"), "session": self.session,
                "status": self.status, "order_id": self.order_id, "filled_qty": self.filled_qty,
                "avg_fill_price": self.avg_fill_price, "open": self.is_open, "reason": self.reason,
                "message": self.message, "name": self.meta.get("name", ""),
                **({f: r.get(f) for f in ("stop_trigger", "stop_limit", "tp_trigger", "tp_limit", "expires")}
                   | {"leg": self.leg, "child_order_id": self.child_order_id} if self.is_protect else {})}


class Journal:
    def __init__(self, path: Path, clock, lock_timeout: float = 10.0):
        self.path = Path(path)
        self.clock = clock
        self.lock_timeout = lock_timeout
        self.bad_lines = 0

    def _lock(self):
        return file_lock(self.path.with_name(self.path.name + ".lock"), self.lock_timeout)

    def _append_unlocked(self, event: str, key: str, fields: dict) -> None:
        now: datetime = self.clock()
        rec = {"ts": now.isoformat(timespec="seconds"), "event": event, "key": key, **redact(fields)}
        line = json.dumps(rec, ensure_ascii=False, default=str) + "\n"
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.path, "ab+") as f:
                f.seek(0, os.SEEK_END)
                if f.tell() > 0:
                    f.seek(-1, os.SEEK_END)
                    if f.read(1) != b"\n":      # 지난번에 잘린 줄 → 새 줄에서 시작
                        line = "\n" + line
                f.write(line.encode("utf-8"))
                f.flush()
                os.fsync(f.fileno())
        except OSError as e:
            raise StoreError(f"주문 저널을 쓸 수 없습니다: {self.path.name} ({e.__class__.__name__})") from e

    def append(self, event: str, key: str, **fields) -> None:
        with self._lock():
            self._append_unlocked(event, key, fields)

    def begin(self, key: str, **fields) -> bool:
        """intent 기록. 같은 키가 이미 있으면 False(G4) — 확인과 기록이 한 잠금 안에서 일어난다."""
        with self._lock():
            if key in self.orders():
                return False
            self._append_unlocked("intent", key, fields)
            return True

    def events(self) -> list[dict]:
        self.bad_lines = 0
        try:
            raw = self.path.read_bytes()
        except FileNotFoundError:
            return []
        except OSError as e:
            raise StoreError(f"주문 저널을 읽을 수 없습니다: {self.path.name} ({e.__class__.__name__})") from e
        out = []
        for line in raw.split(b"\n"):
            if not line.strip():
                continue
            try:
                rec = json.loads(line.decode("utf-8"))
                if not isinstance(rec, dict):
                    raise ValueError
                out.append(rec)
            except ValueError:
                self.bad_lines += 1
        return out

    def orders(self) -> dict[str, OrderRecord]:
        """키 → 현재 상태(기록 순서)."""
        out: dict[str, OrderRecord] = {}
        for e in self.events():
            key, ev = e.get("key", ""), e.get("event")
            if ev == "intent":
                out[key] = OrderRecord(
                    key=key, intent_at=e.get("ts", ""), market=e.get("market", ""), ticker=e.get("ticker", ""),
                    kind=e.get("kind", ""), auto=bool(e.get("auto")), resting=bool(e.get("resting")),
                    request=e.get("request") or {}, session=e.get("session") or "", reason=e.get("reason", ""),
                    meta=e.get("meta") or {}, updated_at=e.get("ts", ""))
                continue
            r = out.get(key)
            if r is None:
                continue
            r.updated_at = e.get("ts", r.updated_at)
            if ev == "submit":
                r.submitted = True
                r.status = e.get("status") or B.ST_UNKNOWN
                r.order_id = e.get("order_id") or r.order_id
                r.message = e.get("message") or r.message
                r.reject_reason = e.get("reject_reason") or ""
                r.transient = bool(e.get("transient"))
            elif ev == "state":
                r.status = e.get("status") or r.status
                r.order_id = e.get("order_id") or r.order_id
                if e.get("filled_qty") is not None:
                    r.filled_qty = max(r.filled_qty, int(e["filled_qty"]))
                if e.get("avg_fill_price") is not None:
                    r.avg_fill_price = float(e["avg_fill_price"])
                if e.get("fee") is not None:
                    r.fee = float(e["fee"])
                if e.get("tax") is not None:
                    r.tax = float(e["tax"])
                r.settle_date = e.get("settle_date") or r.settle_date
                if "leg" in e:                      # 빈 값도 뜻이 있다: 발동했다가 다시 감시로 돌아갔다
                    r.leg, r.child_order_id = e.get("leg") or "", e.get("child_order_id") or ""
                    if r.child_order_id and r.child_order_id not in r.children:
                        r.children += (r.child_order_id,)
                r.fill_date = e.get("fill_date") or r.fill_date
                r.message = e.get("message") or r.message
            elif ev == "cancel_request":
                r.cancel_by, r.cancel_note = e.get("by") or "user", e.get("note") or None
                r.doubt = True
            elif ev == "seen":          # 취소 요청 뒤에도 증권사에서 살아 있는 것을 확인했다
                r.doubt = False
            elif ev == "relink":
                r.meta = {**r.meta, "stamps": e.get("stamps") or {}}
            elif ev == "cancel_failed":
                r.cancel_by, r.cancel_note, r.doubt = "", None, False
            elif ev == "book_begin":
                r.pending_book = e
            elif ev == "book_done":
                r.pending_book = None
                r.applied_qty = int(e.get("upto_qty") or 0)
                r.applied_notional = float(e.get("upto_notional") or 0.0)
                r.applied_fee, r.applied_tax = float(e.get("upto_fee") or r.applied_fee), float(e.get("upto_tax") or r.applied_tax)
                if e.get("price_due"):
                    r.price_due = {**e["price_due"], "qty": e["price_due"]["qty"] + (r.price_due or {}).get("qty", 0)}
            elif ev == "priced":
                r.price_due, r.applied_notional = None, float(e.get("upto_notional") or 0.0)
                r.applied_fee, r.applied_tax = float(e.get("upto_fee") or r.applied_fee), float(e.get("upto_tax") or r.applied_tax)
            elif ev == "settled":
                r.settled = True
            elif ev == "server":
                r.server = e.get("terms") or None
                r.server_at = (r.server_at or e.get("ts", "")) if r.server else ""
            elif ev == "freeze":
                r.frozen = r.is_open and r.status == B.ST_UNKNOWN
                r.applied_qty = max(r.applied_qty, r.filled_qty)
        return out

    def known_ids(self) -> set[str]:
        """우리가 아는 모든 증권사 주문번호(보호주문이 만든 자식 주문 포함)."""
        return {i for r in self.orders().values() for i in (r.order_id, *r.children) if i}

    def open_orders(self) -> list[OrderRecord]:
        return [r for r in self.orders().values() if r.is_open]

    def auto_count_on(self, day_of, day, protect: bool = False) -> int:
        """그날(``day_of(datetime)`` 기준) 기록된 자동 주문 의도 수 — G7. 보호주문은 따로 센다(§10.4-7)."""
        n = 0
        for r in self.orders().values():
            # 받아 주지 않은 주문은 '낸 주문'이 아니다(장애 중 재시도가 손절의 몫을 써 버리지 않게)
            if r.auto and r.intent_at and r.is_protect == protect and (protect or r.status != B.ST_REJECTED):
                try:
                    n += day_of(datetime.fromisoformat(r.intent_at)) == day
                except ValueError:
                    pass
        return n
