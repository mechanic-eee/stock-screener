"""밖(휴대폰 등)에서 들어온 접속의 비밀번호 관문.

매매 화면의 서버는 이 PC(127.0.0.1)에서만 듣는다. 밖에서는 Tailscale(내 기기끼리의 VPN)이 이 PC로 넘겨줄 때만
들어올 수 있다(scripts/remote-access.ps1). 이 PC에서 연 화면은 묻지 않고, 넘어온 접속은 REMOTE_PASSWORD를 묻는다.
비밀번호가 없거나 짧으면 밖에서는 열지 않는다 — 주문까지 낼 수 있는 화면이라 VPN 하나에만 맡기지 않는다.
"""
from __future__ import annotations

import hmac
import os
import time
from pathlib import Path
from typing import Mapping, Optional

import streamlit as st

ENV_FILE = Path(__file__).resolve().parents[4] / ".env"
MIN_LEN = 8
MAX_FAILS = 5
LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1")
_FORWARDED = ("x-forwarded-", "tailscale-", "x-real-ip", "forwarded")    # 프록시가 붙이는 헤더. tailscale serve는 앞의 둘


def is_remote(headers: Optional[Mapping[str, str]]) -> bool:
    """이 PC의 브라우저로 확인되지 않으면 전부 밖이다. 접속이 막 끊겨 헤더를 알 수 없을 때도 그렇다."""
    h = {str(k).lower(): str(v) for k, v in dict(headers or {}).items()}
    if any(k.startswith(_FORWARDED) for k in h):
        return True
    host = h.get("host", "").strip().lower()
    name = host[1:].split("]", 1)[0] if host.startswith("[") else host.rsplit(":", 1)[0]
    return name not in LOCAL_HOSTS


def _headers() -> Mapping[str, str]:
    try:
        return dict(st.context.headers)
    except Exception:  # noqa: BLE001 — 모르면 밖으로 본다
        return {}


def _password() -> str:
    """환경변수 → .env. 매번 다시 읽어, 비밀번호를 바꾸면 앱을 다시 켜지 않아도 적용된다."""
    pw = os.getenv("REMOTE_PASSWORD")
    if pw is None:
        try:
            from dotenv import dotenv_values

            pw = dotenv_values(ENV_FILE, interpolate=False).get("REMOTE_PASSWORD")
        except Exception:  # noqa: BLE001 — 읽지 못하면 없는 것 = 열지 않는다
            pw = None
    return (pw or "").strip()


@st.cache_resource
def _failures() -> dict:
    """실패 횟수는 프로세스 전체가 공유한다 — 새로 접속해 횟수를 지우지 못하게."""
    return {"fails": 0, "until": 0.0}


def allowed() -> bool:
    """이 접속에 화면을 보여도 되는가. 이 PC에서 열었거나, 밖에서 비밀번호를 맞힌 접속."""
    return bool(st.session_state.get("_remote_ok")) or not is_remote(_headers())


def ask() -> None:
    """비밀번호를 묻고 여기서 멈춘다(st.stop). 맞으면 다시 그려 열려던 화면으로 간다."""
    st.title("🔒 보유·주문 화면")
    pw = _password()
    if len(pw) < MIN_LEN:
        st.error("밖에서 열려면 비밀번호가 필요합니다. PC에서 scripts\\remote-access.ps1 on 을 실행해 비밀번호를 정하세요.")
        st.stop()
    f = _failures()
    if time.time() < f["until"]:
        st.error("시도가 너무 많습니다. 잠시 후 화면을 새로 고치세요.")
        st.stop()
    typed = st.text_input("비밀번호", type="password", key="_remote_pw", autocomplete="current-password")
    if typed:
        if hmac.compare_digest(typed.encode("utf-8"), pw.encode("utf-8")):
            f["fails"], f["until"] = 0, 0.0
            st.session_state["_remote_ok"] = True
            st.rerun()
        f["fails"] += 1
        if f["fails"] >= MAX_FAILS:
            f["until"] = time.time() + min(30 * 2 ** (f["fails"] - MAX_FAILS), 1800)
        st.error("비밀번호가 틀렸습니다.")
    st.stop()
