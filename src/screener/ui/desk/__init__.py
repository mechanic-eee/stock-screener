"""트레이딩 화면(보유·출구 / 주문 / 성과 / 엔진·연결) — 로컬 전용.

app.py가 ``TRADING_UI=1``일 때만 ``pages()``를 불러 등록한다. 화면 명세는
docs/trading-desk-ux-spec.md, 화면이 부르는 함수는 screener/trading/service.py뿐이다.
"""
from __future__ import annotations

import streamlit as st


def pages() -> list:
    from . import engine_page, holdings, orders, performance

    return [
        st.Page(holdings.page, title="보유·출구", icon="📌", url_path="holdings"),
        st.Page(orders.page, title="주문", icon="🧾", url_path="orders"),
        st.Page(performance.page, title="성과", icon="📈", url_path="performance"),
        st.Page(engine_page.page, title="엔진·연결", icon="⚙️", url_path="engine"),
    ]


def go(url_path: str) -> None:
    """다른 트레이딩 페이지로 이동(콜백이 아니라 스크립트 본문에서 부른다)."""
    st.switch_page(next(p for p in pages() if p.url_path == url_path))
