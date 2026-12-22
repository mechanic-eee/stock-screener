"""주문 티켓 만들기 — 스크리너·보유 화면이 종목을 주문 페이지로 넘길 때 쓴다."""
from __future__ import annotations

import uuid
from typing import Optional

import streamlit as st

from screener.trading import ticks


def new_ticket(**fields) -> dict:
    """새 주문 티켓. ``client_id``는 여기서 한 번만 만들고, 전송이 끝나면(성공·불명 모두) 티켓째 새로 만든다.

    같은 client_id로는 몇 번을 보내도 주문이 한 건이다(service.submit_order의 멱등 키)."""
    t = {"client_id": uuid.uuid4().hex, "side": "buy", "market": "US", "ticker": "", "name": "", "order_type": "limit",
         "limit_price": None, "stop": None, "take_profit": None, "qty": None, "errors": [], **fields}
    st.session_state["desk.ticket"] = t
    return t


def order_button(market: str, ticker: str, name: str, close: float, stop: Optional[float]) -> None:
    """스크리너 점수 분해 패널의 [주문 준비]. 현재가와 손절 초안(없으면 주문 화면이 2.5×ATR을 제안)을 넘긴다."""
    a, b = st.columns([1.3, 5], vertical_alignment="center")
    if a.button("🧾 주문 준비", key="desk.prepare", width="stretch", help="이 종목으로 매수 티켓을 엽니다. 주문은 미리보기와 확인을 거친 뒤에만 나갑니다."):
        ok = stop is not None and stop > 0
        new_ticket(side="buy", market=market, ticker=ticker, name=name, limit_price=ticks.round_nearest(market, close),
                   stop=ticks.round_down(market, stop) if ok else None, stop_from="스크리너 ATR 초안" if ok else "")
        from . import go

        go("orders")
    b.caption("손절가를 먼저 정하면 권장 수량을 계산해 줍니다. 지금 모드는 주문 화면 맨 위 띠에서 확인하세요.")
