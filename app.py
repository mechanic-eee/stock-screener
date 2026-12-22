"""Entry point and router.

Run:  streamlit run app.py     (local desktop: run_app.bat)

Only four things happen here, in this order: page config → password gate → page
registration → ``st.navigation``. The screener itself is ``screener_page.py``.

The hosted app (Streamlit Cloud) runs this very file. There, and everywhere else
unless ``TRADING_UI=1``, the only page is the screener and nothing under
``screener.trading`` / ``screener.broker`` is even imported. The router uses no name
from ``src/screener`` for that path on purpose: Streamlit Cloud can serve a fresh
app.py against a stale cached submodule (happened before — see LOG 2026-05-25).
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import streamlit as st

ROOT = Path(__file__).resolve().parent

try:
    from dotenv import load_dotenv

    load_dotenv()
except Exception:
    pass

st.set_page_config(page_title="폭락주 스크리너", page_icon="📉", layout="wide",
                   initial_sidebar_state="auto")

# Global CSS: trim Streamlit's oversized paddings and make the layout usable on
# phones (640px is Streamlit's own column-stacking breakpoint). Only stable
# data-testid selectors — never .st-emotion-cache-* (those churn per release).
st.html("""
<style>
[data-testid="stMainBlockContainer"] { padding-top: 2.6rem; padding-bottom: 3rem; }
@media (max-width: 640px) {
  /* keep top padding >= the fixed header height or the title hides under it */
  [data-testid="stMainBlockContainer"] {
    padding-left: 0.9rem; padding-right: 0.9rem; padding-top: 3.2rem;
  }
  /* metric tiles: tighter on small screens */
  [data-testid="stMetric"] { padding: 0.25rem 0.5rem; }
  [data-testid="stMetricValue"] { font-size: 1.35rem; }
}
</style>
""")


def _secret(key: str, default: str = "") -> str:
    """Read from st.secrets, falling back to env, then default."""
    try:
        if key in st.secrets:
            return str(st.secrets[key])
    except Exception:
        pass
    return os.getenv(key, default)


@st.cache_resource
def _gate_state() -> dict:
    """Process-global login-failure state — session_state would reset on every
    reconnect, so an attacker could bypass a per-session backoff by reopening
    the socket. Global lockout is acceptable fail-closed for a single-user app."""
    return {"fails": 0, "until": 0.0}


def _check_password() -> bool:
    """Gate the app behind a password if APP_PASSWORD secret is set.

    Runs before any page is registered, so it covers every page, including direct
    links. No secret -> open (local dev). Returns True when access is granted.
    """
    import hmac
    import time as _time

    pw = _secret("APP_PASSWORD", "")
    if not pw:
        return True
    if st.session_state.get("_authed"):
        return True
    st.title("🔒 폭락주 스크리너")
    gate = _gate_state()
    if _time.time() < gate["until"]:
        st.error("시도가 너무 많습니다 — 잠시 후 다시 시도하세요.")
        st.stop()
    entered = st.text_input("비밀번호", type="password")
    if entered:
        if hmac.compare_digest(entered, pw):
            gate["fails"], gate["until"] = 0, 0.0
            st.session_state["_authed"] = True
            st.rerun()
        else:
            gate["fails"] += 1
            if gate["fails"] > 8:  # exponential backoff after repeated failures
                gate["until"] = _time.time() + min(2 ** (gate["fails"] - 8), 300)
            st.error("비밀번호가 틀렸습니다.")
    st.stop()


_check_password()


# Screener widgets lose their values while another page is shown (Streamlit drops the
# state of widgets that were not drawn). Writing each value back to itself turns it
# into plain session state, which survives. Buttons and table selections must not be
# written (Streamlit forbids it / a stale row index would come back).
_KEEP_PREFIXES = ("on.", "w.", "grpon.", "disp.", "table.", "chart.", "src.")


def _keep_screener_widgets() -> None:
    params = st.session_state.get("_param_keys", ())    # filled by screener_page.render_param
    for k in list(st.session_state):
        if isinstance(k, str) and (k.startswith(_KEEP_PREFIXES) or k in params):
            st.session_state[k] = st.session_state[k]


# Opt-in, never inferred: guessing "am I hosted?" would expose the pages when wrong.
TRADING_UI = os.getenv("TRADING_UI", "").strip() == "1"

pages = [st.Page(ROOT / "screener_page.py", title="스크리너", icon="📉", default=True)]
locked = False
if TRADING_UI:
    _keep_screener_widgets()
    try:
        if str(ROOT / "src") not in sys.path:
            sys.path.insert(0, str(ROOT / "src"))
        from screener.ui import desk
        from screener.ui.desk import remote

        locked = not remote.allowed()   # phone/VPN visitors only; a browser on this PC is not asked
        pages += desk.pages()           # last: if anything above fails, these pages stay unregistered
    except Exception as e:  # noqa: BLE001 — the screener must still open
        st.error(f"보유·주문 화면을 불러오지 못했습니다({type(e).__name__}: {e}). 스크리너는 그대로 쓸 수 있습니다.")

    # the top menu makes the fixed header taller than the padding set above
    st.html("<style>[data-testid='stMainBlockContainer'] { padding-top: 4.6rem !important; }</style>")

# top: the sidebar belongs to the screener's indicator toggles
page = st.navigation(pages, position="top" if len(pages) > 1 and not locked else "hidden")
if locked:
    remote.ask()        # after st.navigation, so the page that was asked for opens once unlocked
page.run()
