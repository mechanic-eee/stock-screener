"""Draggable stop / take-profit chart — a build-free Streamlit v1 component.

    result = bracket_chart(ohlc, entry=21.36, stop=36.58, last=44.10, market="US",
                           shares=43, atr=1.83, key="bracket_U")

The browser only reports a change when the user *finishes* it (drag released, key
pause, button). The chart proposes prices; it never saves or orders anything.

Keeping Python and the chart in sync
------------------------------------
Feed the result back as ``stop`` / ``take_profit`` on the next run. The clean way is
``on_change``: it runs before the script body, so the same run already sees it.

    def _apply():
        r = st.session_state["bracket_U"]
        if r:
            st.session_state["draft_U"] = {"stop": r["stop"], "take_profit": r["take_profit"]}

    d = st.session_state["draft_U"]
    bracket_chart(..., stop=d["stop"], take_profit=d["take_profit"],
                  saved=book_values, on_change=_apply, key="bracket_U")

The returned dict persists across reruns (like any widget value); compare ``seq``,
or use ``on_change``, to tell a new action from an old one.
"""
from __future__ import annotations

import math
from pathlib import Path
from typing import Any, Callable, Optional

import streamlit as st
import streamlit.components.v1 as components

from screener.trading import ticks

__all__ = ["bracket_chart"]

_component = components.declare_component(
    "bracket_chart", path=str(Path(__file__).resolve().parent / "frontend"))

MAX_BARS = 1300  # ~5 years of daily bars; older ones are dropped, not resampled


def _num(v) -> Optional[float]:
    """float(v) if it is a finite positive number, else None."""
    if v is None or isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) and f > 0 else None


def _level(market: str, v) -> Optional[float]:
    f = _num(v)
    return None if f is None else ticks.round_nearest(market, f)


def _date(v) -> Optional[str]:
    if v is None or v != v:  # None / NaT / NaN
        return None
    return str(v)[:10] or None


def _bars(ohlc) -> list[list]:
    """DataFrame or list[dict] -> [[date, o, h, l, c], ...], oldest first.
    Rows with a missing or non-positive price are dropped."""
    if ohlc is None:
        return []
    if hasattr(ohlc, "columns"):
        df = ohlc.rename(columns=lambda c: str(c).lower())
        dates = df["date"] if "date" in df.columns else df.index
        rows = zip(dates, df["open"], df["high"], df["low"], df["close"])
    else:
        rows = ((r.get("date"), r.get("open"), r.get("high"), r.get("low"), r.get("close"))
                for r in ohlc)
    out = []
    for d, *px in rows:
        d, px = _date(d), [_num(p) for p in px]
        if d and None not in px:
            out.append([d, *px])
    out.sort(key=lambda r: r[0])
    return out[-MAX_BARS:]


def _ack(key: Optional[str]) -> Optional[int]:
    """Last action number this session has seen from this chart. Sent back so the
    browser can ignore a run that started before the user's latest action, and so
    numbering continues when the chart is unmounted and shown again."""
    if key is None:
        return None
    store = f"_bracket_seq:{key}"
    seen = int(st.session_state.get(store, 0))
    prev = st.session_state.get(key)
    if isinstance(prev, dict):
        seen = max(seen, int(prev.get("seq") or 0))
    st.session_state[store] = seen
    return seen


def bracket_chart(
    ohlc,
    *,
    entry=None,
    entry_date=None,
    stop=None,
    take_profit=None,
    last=None,
    market: str = "US",
    shares=None,
    atr=None,
    account_value=None,
    locked: bool = False,
    height: int = 440,
    key: Optional[str] = None,
    # --- optional extras ---
    tp_shares=None,
    saved: Optional[dict] = None,
    locked_reason: Optional[str] = None,
    revision: int = 0,
    reveal: bool = False,
    entry_label: str = "평단",
    on_change: Optional[Callable[[], Any]] = None,
) -> Optional[dict]:
    """Candles with draggable stop / take-profit lines.

    Returns None until the first action, then
    ``{"stop", "take_profit", "event", "seq"}`` — prices snapped to valid ticks, None
    for a missing line. ``event`` is one of drag_end (mouse, touch or keyboard),
    preset, add_stop, add_tp, clear_stop, clear_tp, reset.

    height        height of the chart area in px; the toolbar and the two number
                  cards below it are added on top (the frame resizes itself)
    account_value must be in the instrument's currency
    tp_shares     shares the take-profit sells (None = all), for its P/L
    saved         {"stop", "take_profit"} currently stored: drawn as ghost lines,
                  shown as "변경 전", and the target of 되돌리기. Default: the values
                  the chart was first given
    locked_reason text shown while ``locked``
    revision      bump to force the lines to ``stop``/``take_profit`` even if those
                  arguments did not change (e.g. a "변경 취소" button on the page)
    entry_label   what ``entry`` is; a buy ticket passes "살 가격"
    reveal        True on the run where the user just picked this instrument: if the
                  chart is out of sight (phones: the list is above it), scroll to it
    on_change     callback run before the script when the user acts
    """
    if market not in ("US", "KR"):
        raise ValueError(f"unknown market: {market!r}")
    bars = _bars(ohlc)
    base = None
    if saved is not None:
        base = {"stop": _level(market, saved.get("stop")),
                "take_profit": _level(market, saved.get("take_profit"))}
    return _component(
        bars=bars,
        entry=_num(entry), entry_date=_date(entry_date),
        stop=_level(market, stop), take_profit=_level(market, take_profit),
        last=_num(last) or (bars[-1][4] if bars else None),
        market=market, shares=_num(shares), tp_shares=_num(tp_shares), atr=_num(atr),
        account_value=_num(account_value), locked=bool(locked),
        locked_reason=locked_reason, saved=base, revision=int(revision),
        height=max(220, int(height)), ack=_ack(key), reveal=bool(reveal),
        entry_label=entry_label,
        key=key, default=None, on_change=on_change,
    )
