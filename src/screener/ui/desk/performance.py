"""성과 — 자산 곡선 / 세금 원장 / 출구 규칙 시험.

보기 하나만 그린다(고른 것만 계산한다). 보기마다 모듈이 따로 있고(perf_equity · perf_tax · perf_exits),
하나가 실패해도 화면과 나머지 보기는 그대로 열린다.
"""
from __future__ import annotations

import importlib

import streamlit as st

from . import common as C
from .common import md, ss

VIEWS = (("자산 곡선", "perf_equity"), ("세금 원장", "perf_tax"), ("출구 규칙 시험", "perf_exits"))
KEY = "desk.perf.view"


def _draw(title: str, module: str) -> None:
    try:
        importlib.import_module(f"{__package__}.{module}").render()
    except Exception as e:  # noqa: BLE001 — 보기 하나의 오류가 화면 전체를 막지 않게
        st.error(md(f"**{title}**을(를) 그리지 못했습니다({type(e).__name__}: {e}). 다른 보기는 그대로 쓸 수 있습니다."))


def page() -> None:
    C.begin("성과", "performance")
    names = [t for t, _ in VIEWS]
    if ss.get(KEY) not in names:            # 처음이거나, 다른 화면에 다녀와 값이 사라졌을 때
        ss[KEY] = names[0]
    picked = st.segmented_control("보기", names, key=KEY, label_visibility="collapsed") or names[0]
    _draw(picked, dict(VIEWS)[picked])
    C.show_dialog({})
