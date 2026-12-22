"""서버 보호주문의 '원하는 상태' — 순수 함수(I/O·시계 없음). 계약: docs/trading-architecture.md §10.3.

증권사 서버가 감시하는 조건부 매도(손절·익절·OCO)를 규칙에서 계산하고, 이미 걸린 주문과 비교한다.
언제 취소하고 다시 거는지는 엔진이 정한다(§10.4)."""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, replace
from datetime import date, timedelta
from typing import Optional

from screener.broker.base import ProtectRequest

from . import ticks

RENEW_DAYS = 30         # 만료까지 이보다 적게 남으면 다시 건다


@dataclass(frozen=True)
class Spec:
    """보호주문 하나의 내용(만료일·키 제외 — 같은 내용인지는 이것으로만 판단한다)."""

    qty: int
    stop_trigger: Optional[float] = None
    stop_limit: Optional[float] = None      # None + stop_trigger = 시장가
    tp_trigger: Optional[float] = None
    tp_limit: Optional[float] = None

    @property
    def kinds(self) -> tuple[str, ...]:
        return (("stop",) if self.stop_trigger is not None else ()) + (("tp",) if self.tp_trigger is not None else ())

    @property
    def digest(self) -> str:
        parts = (self.qty, self.stop_trigger, self.stop_limit, self.tp_trigger, self.tp_limit)
        text = "|".join("-" if v is None else f"{float(v):.4f}" for v in parts)
        return hashlib.sha1(text.encode("ascii")).hexdigest()[:10]

    def request(self, market: str, ticker: str, expires: date, client_key: str = "") -> ProtectRequest:
        return ProtectRequest(market, ticker, self.qty, expires, self.stop_trigger, self.stop_limit,
                              self.tp_trigger, self.tp_limit, client_key)


def spec_of(request: dict) -> Spec:
    """저널에 적힌 요청(dict) → Spec."""
    f = lambda k: None if request.get(k) is None else float(request[k])     # noqa: E731
    return Spec(int(request.get("qty") or 0), f("stop_trigger"), f("stop_limit"), f("tp_trigger"), f("tp_limit"))


def desired(market: str, qty: float, stop: Optional[float], take_profit: Optional[float], tp_qty: Optional[float] = None,
            *, stop_market: bool = False, limit_pct: float = 5.0) -> list[Spec]:
    """서버에 걸려 있어야 할 보호주문들(OCO가 있으면 먼저).

    ``stop``/``take_profit``은 서버 보호 **대상인 규칙만** 넘긴다(아니면 None). 수량은 정수로 내린다.
    ``stop_market``: 단일 손절을 시장가로 낼 수 있는 시장인가(OCO는 항상 지정가)."""
    n = int(qty) if qty and qty > 0 else 0
    if n <= 0:
        return []
    k = 0 if take_profit is None else n if tp_qty is None else max(0, min(n, int(tp_qty)))
    s = None if stop is None else ticks.round_down(market, stop)
    t = None if k == 0 else ticks.round_up(market, take_profit)     # 목표가 아래로는 팔지 않는다
    if s is not None and t is not None and s >= t:
        t, k = None, 0                                              # 모순된 가격 → 손절이 우선
    # 부동소수 찌꺼기로 한 호가 더 내려가지 않게 정리한 뒤 내림
    low = None if s is None else ticks.round_down(market, round(s * (1 - limit_pct / 100), 8))
    if s is None:
        return [] if t is None else [Spec(k, None, None, t, t)]
    single = Spec(n - k, s, None if stop_market else low)
    if t is None:
        return [single]
    return [Spec(k, s, low, t, t)] + ([single] if n > k else [])


def shrink(live: list[Spec], room: int, stop_market: bool = False) -> list[Spec]:
    """걸려 있는 보호주문들을 **같은 가격으로** 합계 ``room``주까지 줄인다(늘리지 않는다). 익절은 min(승인 수량, 남은 수량)."""
    out, left = [], max(0, min(int(room), sum(s.qty for s in live)))
    for s in [x for x in live if x.tp_trigger is not None]:
        q = min(s.qty, left)
        if q > 0:
            out.append(replace(s, qty=q))
            left -= q
    stop = next((x for x in live if x.stop_trigger is not None and x.tp_trigger is None), None)
    if left > 0 and stop is not None:
        out.append(replace(stop, qty=left, stop_limit=None if stop_market else stop.stop_limit))
    return out


def expiring(expires, today: date, days: int = 180) -> bool:
    """만료가 임박해 다시 걸어야 하는가. 전체 기간이 짧게 설정돼 있으면 그 절반을 기준으로 한다."""
    d = expires if isinstance(expires, date) else date.fromisoformat(str(expires)[:10])
    return d - today < timedelta(days=min(RENEW_DAYS, max(1, days // 2)))
