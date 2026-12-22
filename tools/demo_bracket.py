"""Demo page for the draggable bracket chart (synthetic prices, nothing is saved).

    streamlit run tools/demo_bracket.py --server.port 8611

Shows the recommended wiring: chart and number inputs share one draft, "저장" makes it
the stored value, "변경 취소" goes back. tests/test_bracket_chart.py drives this page.
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd
import streamlit as st

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from screener.trading import ticks  # noqa: E402
from screener.trading.rules import level_warnings  # noqa: E402
from screener.ui.bracket_chart import bracket_chart  # noqa: E402

st.set_page_config(page_title="브래킷 차트 데모", layout="wide")


@st.cache_data
def synth(seed: int, start: float, end: float, n: int = 300) -> pd.DataFrame:
    """A random walk pinned to both ends, with plausible daily ranges."""
    rng = np.random.default_rng(seed)
    walk = np.cumsum(rng.normal(0, 0.022, n))
    walk -= np.linspace(walk[0], walk[-1], n)
    close = np.exp(np.linspace(np.log(start), np.log(end), n) + walk)
    open_ = np.r_[close[0], close[:-1]] * (1 + rng.normal(0, 0.006, n))
    high = np.maximum(open_, close) * (1 + np.abs(rng.normal(0, 0.011, n)))
    low = np.minimum(open_, close) * (1 - np.abs(rng.normal(0, 0.011, n)))
    return pd.DataFrame({"open": open_, "high": high, "low": low, "close": close},
                        index=pd.bdate_range(end="2026-12-21", periods=n))


CASES = {
    "US": dict(title="유니티 (합성 시세)", ohlc=synth(5, 21.0, 44.10), entry=21.36, entry_date="2026-03-02",
               last=44.10, shares=40, atr=1.83, account_value=20000.0,
               saved={"stop": 36.58, "take_profit": None}),
    "KR": dict(title="국내 종목 (합성 시세)", ohlc=synth(11, 96000, 81400), entry=77900, entry_date="2026-10-14",
               last=81400, shares=120, atr=2650, account_value=62_000_000,
               saved={"stop": 74700, "take_profit": 90500}),
}


def one(market: str, c: dict) -> None:
    ss, key = st.session_state, f"bracket_{market}"
    saved = ss.setdefault(f"saved_{market}", dict(c["saved"]))
    k_stop, k_tp = f"num_stop_{market}", f"num_tp_{market}"
    ss.setdefault(k_stop, saved["stop"])
    ss.setdefault(k_tp, saved["take_profit"])

    def from_chart() -> None:          # runs before the script: the inputs already see it
        r = ss.get(key)
        if r:
            ss[k_stop], ss[k_tp] = r["stop"], r["take_profit"]

    def cancel() -> None:
        ss[k_stop], ss[k_tp] = saved["stop"], saved["take_profit"]
        ss[f"rev_{market}"] = ss.get(f"rev_{market}", 0) + 1

    def save() -> None:
        ss[f"saved_{market}"] = {"stop": ss[k_stop], "take_profit": ss[k_tp]}

    st.subheader(f"{c['title']} · {ticks.fmt_price(market, c['last'])}")
    locked = st.toggle("자동 매도 켜짐 (잠금)", key=f"lock_{market}")
    result = bracket_chart(
        c["ohlc"], entry=c["entry"], entry_date=c["entry_date"], stop=ss[k_stop], take_profit=ss[k_tp],
        last=c["last"], market=market, shares=c["shares"], atr=c["atr"], account_value=c["account_value"],
        saved=saved, locked=locked, locked_reason="자동 매도가 켜져 있습니다. 가격을 바꾸려면 먼저 끄세요.",
        revision=ss.get(f"rev_{market}", 0), on_change=from_chart, key=key)

    a, b = st.columns(2)
    fmt, inc = ("%.0f", 100.0) if market == "KR" else ("%.2f", 0.01)
    # float inputs need float state
    for k in (k_stop, k_tp):
        ss[k] = None if ss[k] is None else float(ss[k])
    a.number_input("손절가", min_value=0.0, step=inc, format=fmt, key=k_stop, disabled=locked)
    b.number_input("익절가", min_value=0.0, step=inc, format=fmt, key=k_tp, disabled=locked)
    for w in level_warnings(market, c["last"], ss[k_stop], ss[k_tp], c["atr"]):
        st.warning(w)
    dirty = (ss[k_stop], ss[k_tp]) != (saved["stop"], saved["take_profit"])
    x, y, _ = st.columns([1, 1, 4])
    x.button("변경 저장", type="primary", disabled=not dirty, on_click=save, key=f"save_{market}")
    y.button("변경 취소", disabled=not dirty, on_click=cancel, key=f"cancel_{market}")
    st.code(f"{market} result = {result}", language=None)


ss_runs = st.session_state["runs"] = st.session_state.get("runs", 0) + 1
st.title("브래킷 차트 데모")
st.caption(f"실행 횟수 runs={ss_runs}")
for mk, case in CASES.items():
    one(mk, case)
