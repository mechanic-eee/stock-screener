"""Exit-rule semantics — pure functions, no I/O, no clock.

This file is the single definition of "when does a stop / take-profit fire".
The engine feeds it already-filtered inputs (only bars that completed AFTER the
rule was armed; only a live price that passed the freshness/debounce guards)
and turns the returned ``Trigger`` into orders. Keeping the semantics here, with
no network and no time, is what makes them testable line by line.

A holding (one entry of holdings.json) carries its exit settings as flat fields:

    stop            float | None   손절가 (<=0 / missing = 미설정)
    stop_basis      "close" | "touch"       default "close"  (종가 기준 / 장중 도달)
    stop_mode       "alert" | "auto"        default "alert"  (알림만 / 자동 매도)
    take_profit     float | None   익절가
    tp_basis        "touch" | "close"       default "touch"
    tp_mode         "alert" | "auto"        default "alert"
    tp_shares       int | None     익절 수량 (None = 전량)
    trail_atr_mult  float | None   트레일링: 종가 − k×ATR 로 손절가를 상향만

Semantics (matches scripts/review.py, which flags a breach at price <= stop):

    stop / close   a completed daily bar closes at or below the stop
                   -> sell ALL shares at the next opportunity (next regular open)
    stop / touch   live price at or below the stop -> sell now; or, catching up
                   after the watcher was off, a completed bar's LOW at or below
                   the stop -> sell at the next opportunity (late, but a stop is
                   risk control: late beats never)
    tp / touch     normally a broker-side resting limit sell handles this. A live
                   price at or above the level fires a sell at the level. A
                   completed bar whose HIGH reached the level while nothing was
                   resting is reported as a LATE trigger: alert only, never an
                   after-the-fact market sale below the target.
    tp / close     a completed daily bar closes at or above the level -> sell
                   tp_shares at the next opportunity

    An ARMED stop outranks take-profit (the engine evaluates each kind on its own
    when the stop is alert-only, so a breached alert never hides a take-profit). Inside one bar where both levels were touched the
    order of events is unknowable, so the conservative reading (stop) wins.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Optional, Sequence

KIND_STOP = "stop"
KIND_TP = "tp"

BASIS_CLOSE = "close"
BASIS_TOUCH = "touch"

MODE_ALERT = "alert"
MODE_AUTO = "auto"


@dataclass(frozen=True)
class Bar:
    """One COMPLETED regular-session daily bar (raw prices, instrument currency)."""

    date: date
    open: float
    high: float
    low: float
    close: float


@dataclass(frozen=True)
class ExitRules:
    """Normalized exit settings of one holding."""

    ticker: str
    market: str
    shares: int
    stop: Optional[float] = None
    stop_basis: str = BASIS_CLOSE
    stop_mode: str = MODE_ALERT
    take_profit: Optional[float] = None
    tp_basis: str = BASIS_TOUCH
    tp_mode: str = MODE_ALERT
    tp_shares: Optional[int] = None
    trail_atr_mult: Optional[float] = None
    invalid: tuple[tuple[str, str], ...] = ()   # (kind, 사유): 읽을 수 없는 값이 있어 자동 실행을 끈 규칙

    def invalid_reason(self, kind: str) -> str:
        return next((why for k, why in self.invalid if k == kind), "")

    @property
    def tp_qty(self) -> int:
        """Shares the take-profit sells (clamped to the position)."""
        if self.tp_shares is None:
            return self.shares
        return max(0, min(self.shares, self.tp_shares))

    def has(self, kind: str) -> bool:
        return (self.stop if kind == KIND_STOP else self.take_profit) is not None

    def mode(self, kind: str) -> str:
        return self.stop_mode if kind == KIND_STOP else self.tp_mode

    def basis(self, kind: str) -> str:
        return self.stop_basis if kind == KIND_STOP else self.tp_basis

    def level(self, kind: str) -> Optional[float]:
        return self.stop if kind == KIND_STOP else self.take_profit


@dataclass(frozen=True)
class Trigger:
    kind: str                 # KIND_STOP | KIND_TP
    basis: str                # BASIS_CLOSE | BASIS_TOUCH
    level: float              # the rule's price
    ref_price: float          # the price that proved it (bar close/low/high or live)
    qty: int                  # shares to sell
    bar_date: Optional[date]  # the bar that fired (None = live price)
    live: bool                # fired by the live price
    late: bool = False        # tp/touch seen only in a completed bar -> alert only
    reason: str = ""


def _pos_float(v) -> Optional[float]:
    """float(v) if it is a real positive number, else None. bool is rejected —
    json 'true' must not become a 1.0 stop."""
    if v is None or isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    if f != f or f in (float("inf"), float("-inf")) or f <= 0:
        return None
    return f


def _pos_int(v) -> Optional[int]:
    f = _pos_float(v)
    if f is None:
        return None
    i = int(f)
    return i if i > 0 else None


def rules_from_holding(h: dict) -> ExitRules:
    """Tolerant normalization of a holdings.json entry.

    Unknown / malformed values fall back to the SAFE default: no level, basis
    close/touch defaults, mode "alert". A typo can therefore disable an
    automatic sale but can never invent one. A value that is present but
    unreadable switches that rule to alert-only and is listed in ``invalid`` —
    "10주" as a take-profit quantity must not silently become the whole position."""
    shares = _pos_int(h.get("shares")) or 0
    stop_basis = h.get("stop_basis") if h.get("stop_basis") in (BASIS_CLOSE, BASIS_TOUCH) else BASIS_CLOSE
    tp_basis = h.get("tp_basis") if h.get("tp_basis") in (BASIS_CLOSE, BASIS_TOUCH) else BASIS_TOUCH
    stop_mode = MODE_AUTO if h.get("stop_mode") == MODE_AUTO else MODE_ALERT
    tp_mode = MODE_AUTO if h.get("tp_mode") == MODE_AUTO else MODE_ALERT
    bad: list[tuple[str, str]] = []

    def given(name: str) -> bool:
        return h.get(name) is not None and h.get(name) != ""

    def number(name: str) -> Optional[float]:
        try:
            f = None if isinstance(h[name], bool) else float(h[name])
        except (TypeError, ValueError):
            return None
        return f if f is not None and f == f and abs(f) != float("inf") else None

    for kind, level, basis, mode, ko in ((KIND_STOP, "stop", "stop_basis", "stop_mode", "손절"),
                                         (KIND_TP, "take_profit", "tp_basis", "tp_mode", "익절")):
        if given(level) and number(level) is None:          # 0 이하는 '미설정'이라는 기존 의미를 유지한다
            bad.append((kind, f"장부의 {ko}가를 읽을 수 없습니다({h[level]!r})"))
        if given(basis) and h[basis] not in (BASIS_CLOSE, BASIS_TOUCH):
            bad.append((kind, f"장부의 {ko} 기준을 읽을 수 없습니다({h[basis]!r})"))
        if given(mode) and h[mode] not in (MODE_ALERT, MODE_AUTO):
            bad.append((kind, f"장부의 {ko} 방식을 읽을 수 없습니다({h[mode]!r})"))
    if given("tp_shares"):
        q = number("tp_shares")
        if q is None or q <= 0 or q != int(q):
            bad.append((KIND_TP, f"장부의 익절 수량을 읽을 수 없습니다({h['tp_shares']!r})"))
    if any(k == KIND_STOP for k, _ in bad):
        stop_mode = MODE_ALERT
    if any(k == KIND_TP for k, _ in bad):
        tp_mode = MODE_ALERT
    return ExitRules(
        ticker=str(h.get("ticker", "")).strip(),
        market=str(h.get("market", "")).strip().upper(),
        shares=shares,
        stop=_pos_float(h.get("stop")),
        stop_basis=stop_basis,
        stop_mode=stop_mode,
        take_profit=_pos_float(h.get("take_profit")),
        tp_basis=tp_basis,
        tp_mode=tp_mode,
        tp_shares=_pos_int(h.get("tp_shares")),
        trail_atr_mult=_pos_float(h.get("trail_atr_mult")),
        invalid=tuple(bad),
    )


def _fmt(market: str, v: float) -> str:
    return f"{v:,.0f}원" if market == "KR" else (f"${v:,.2f}" if v >= 1 else f"${v:,.4f}")


def evaluate(rules: ExitRules, bars: Sequence[Bar] = (), live_price: Optional[float] = None,
             kinds: Sequence[str] = (KIND_STOP, KIND_TP)) -> Optional[Trigger]:
    """First trigger for this holding, or None.

    ``bars``  completed bars to judge, oldest first — the caller passes only bars
              that completed after the rule was (re)armed and were not judged yet.
    ``live_price``  a current price that already passed the engine's freshness
              and debounce guards, or None when there is no trustworthy quote.
    ``kinds`` which rules are still armed (a take-profit that already sold its
              shares is dropped by the caller).

    Completed bars are judged before the live price: an older breach is the
    earlier event. Inside one bar, stop outranks take-profit."""
    if rules.shares <= 0:
        return None
    want_stop = KIND_STOP in kinds and rules.stop is not None
    want_tp = KIND_TP in kinds and rules.take_profit is not None and rules.tp_qty > 0
    m = rules.market

    for b in bars:
        if want_stop:
            px = b.close if rules.stop_basis == BASIS_CLOSE else b.low
            if px <= rules.stop:
                what = "종가" if rules.stop_basis == BASIS_CLOSE else "장중 저가"
                return Trigger(KIND_STOP, rules.stop_basis, rules.stop, px, rules.shares, b.date, False,
                               reason=f"손절 발동: {b.date.isoformat()} {what} {_fmt(m, px)} ≤ 손절가 {_fmt(m, rules.stop)}")
        if want_tp:
            if rules.tp_basis == BASIS_CLOSE:
                if b.close >= rules.take_profit:
                    return Trigger(KIND_TP, BASIS_CLOSE, rules.take_profit, b.close, rules.tp_qty, b.date, False,
                                   reason=f"익절 발동: {b.date.isoformat()} 종가 {_fmt(m, b.close)} ≥ 익절가 {_fmt(m, rules.take_profit)}")
            elif b.high >= rules.take_profit:
                return Trigger(KIND_TP, BASIS_TOUCH, rules.take_profit, b.high, rules.tp_qty, b.date, False, late=True,
                               reason=(f"익절가 도달(사후 확인): {b.date.isoformat()} 장중 고가 {_fmt(m, b.high)} ≥ "
                                       f"익절가 {_fmt(m, rules.take_profit)} — 걸려 있던 주문 없음"))

    if live_price is not None and live_price > 0:
        if want_stop and rules.stop_basis == BASIS_TOUCH and live_price <= rules.stop:
            return Trigger(KIND_STOP, BASIS_TOUCH, rules.stop, live_price, rules.shares, None, True,
                           reason=f"손절 발동: 현재가 {_fmt(m, live_price)} ≤ 손절가 {_fmt(m, rules.stop)}")
        if want_tp and rules.tp_basis == BASIS_TOUCH and live_price >= rules.take_profit:
            return Trigger(KIND_TP, BASIS_TOUCH, rules.take_profit, live_price, rules.tp_qty, None, True,
                           reason=f"익절 발동: 현재가 {_fmt(m, live_price)} ≥ 익절가 {_fmt(m, rules.take_profit)}")
    return None


def trailed_stop(current_stop: Optional[float], last_close: float, atr: Optional[float],
                 mult: Optional[float]) -> Optional[float]:
    """New (higher) stop from the trailing rule, or None when nothing changes.

    candidate = last_close − mult × ATR. The stop only ever ratchets UP; it never
    loosens, and it is never set at/above the last close (that would be an
    instant exit, not a trail). The caller tick-rounds the result DOWN."""
    if mult is None or mult <= 0 or atr is None or not (atr > 0):
        return None
    if last_close is None or not (last_close > 0):
        return None
    cand = last_close - mult * atr
    if cand <= 0 or cand >= last_close:
        return None
    if current_stop is not None and cand <= current_stop:
        return None
    return cand


def level_warnings(market: str, price: Optional[float], stop: Optional[float],
                   take_profit: Optional[float], atr: Optional[float] = None,
                   stop_basis: str = BASIS_CLOSE) -> list[str]:
    """Human warnings for a proposed bracket (UI and arming both show these).

    A warning whose text starts with "⛔" means "this fires immediately" — the
    caller must get an explicit confirmation before arming it in auto mode."""
    out: list[str] = []
    if stop is not None and take_profit is not None and stop >= take_profit:
        out.append("⛔ 손절가가 익절가 이상입니다 — 두 가격을 확인하세요.")
    if price is not None and price > 0:
        if stop is not None and stop >= price:
            out.append(f"⛔ 손절가 {_fmt(market, stop)} 가 현재가 {_fmt(market, price)} 이상 — "
                       "자동 매도를 켜면 다음 점검에서 바로 매도됩니다.")
        if take_profit is not None and take_profit <= price:
            out.append(f"⛔ 익절가 {_fmt(market, take_profit)} 가 현재가 {_fmt(market, price)} 이하 — "
                       "자동 매도를 켜면 바로 매도됩니다.")
        if stop is not None and stop < price and atr is not None and atr > 0:
            dist = (price - stop) / atr
            if dist < 1.0:
                out.append(f"⚠️ 손절가가 현재가에서 {dist:.1f}×ATR — 하루 변동폭 안쪽이라 "
                           "정상적인 흔들림에도 발동할 수 있습니다(휩쏘).")
            elif stop_basis == BASIS_TOUCH and dist < 1.5:
                out.append(f"⚠️ 장중 도달 기준 + {dist:.1f}×ATR 거리 — 종가 기준보다 휩쏘에 취약합니다.")
    return out


def risk_reward(entry: Optional[float], stop: Optional[float], take_profit: Optional[float]) -> Optional[float]:
    """Reward:risk multiple (익절까지 거리 ÷ 손절까지 거리) from ``entry``; None if undefined."""
    if entry is None or stop is None or take_profit is None:
        return None
    risk = entry - stop
    reward = take_profit - entry
    if risk <= 0 or reward <= 0:
        return None
    return reward / risk
