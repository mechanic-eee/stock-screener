"""주문 직전 가드 G1~G11 — 순수 함수. 통과하면 None, 막으면 사유 문자열.

엔진이 값을 모아 넘기고, 여기서는 판단만 한다(네트워크·파일·시계 없음)."""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Optional

from screener.broker import base as B

from . import market_hours as mh
from . import ticks


def g1_config(errors) -> Optional[str]:
    return f"설정 오류: {'; '.join(errors)}" if errors else None


def g2_kill(kill: dict) -> Optional[str]:
    if not isinstance(kill, dict) or kill.get("on") is not False:    # 형식이 깨졌으면 켜진 것으로 본다
        why = kill.get("reason") if isinstance(kill, dict) else ""
        return "킬 스위치가 켜져 있습니다" + (f" ({why})" if why else "")
    return None


def g3_auto_sell_only(side: str, qty: int, book_qty: Optional[int]) -> Optional[str]:
    if side != B.SIDE_SELL:
        return "자동 주문은 매도만 허용됩니다"
    if not book_qty or book_qty <= 0:
        return "장부에 없는 종목입니다"
    if not isinstance(qty, int) or qty <= 0:
        return f"매도 수량이 올바르지 않습니다({qty})"
    if qty > book_qty:
        return f"매도 수량 {qty}주가 장부 수량 {book_qty}주를 넘습니다"
    return None


def g4_duplicate(key: str, existing) -> Optional[str]:
    return "이미 처리한 트리거입니다(같은 멱등 키)" if key in existing else None


def g5_price(req: B.OrderRequest) -> Optional[str]:
    if req.order_type == B.TYPE_LIMIT:
        p = req.limit_price
        if p is None or not (p > 0):
            return "지정가가 양수가 아닙니다"
        if not ticks.is_valid(req.market, p):
            return f"지정가 {ticks.fmt_price(req.market, p)} 가 호가단위에 맞지 않습니다"
    return None


def g5_quote(quote: Optional[B.Quote], now: datetime, max_age: float, delayed_max_age: float) -> Optional[str]:
    if quote is None:
        return "현재가를 조회할 수 없습니다"
    p = quote.price
    if not isinstance(p, (int, float)) or not (p > 0) or p == float("inf"):
        return "현재가가 비정상입니다"
    if quote.ts.tzinfo is None:
        return "시세 시각에 시간대가 없습니다"
    age = (now - quote.ts).total_seconds()
    limit = delayed_max_age if quote.delayed else max_age
    if age > limit:
        return f"시세가 오래됐습니다({age:,.0f}초 전, 허용 {limit:,.0f}초)"
    if age < -120:
        return "시세 시각이 미래입니다(시계 확인)"
    return None


def g6_session(req: B.OrderRequest, now: datetime) -> Optional[str]:
    if req.when == B.WHEN_NOW and not mh.is_open(req.market, now):
        return "정규장이 열려 있지 않습니다"
    return None


def g7_daily_limit(count_today: int, limit: int) -> Optional[str]:
    return f"하루 자동 주문 한도 {limit}건에 도달했습니다" if count_today >= limit else None


def looks_like_app_sale(book_qty: float, broker_qty: float, book_cost: Optional[float], broker_avg: Optional[float]) -> bool:
    """증권사 수량이 장부보다 적은 것이 '앱에서 일부를 팔았다'로 설명되는가(병합·감자가 아니라).

    팔면 평단은 그대로고, 병합이면 수량이 1/k가 될 때 평단이 k배가 된다. 평단을 모르거나 크게 다르면 판단하지 않는다(False)."""
    if not 0 <= broker_qty < book_qty:
        return False
    if broker_qty == 0:
        return True                 # 잔고 응답이 통째로 빈 경우는 부르는 쪽이 거른다
    if not book_cost or not broker_avg or book_cost <= 0 or broker_avg <= 0:
        return False
    return abs(broker_avg / book_cost - 1) <= 0.15


def g7_protect_limit(count_today: int, limit: int) -> Optional[str]:
    return f"하루 보호주문 등록 한도 {limit}건에 도달했습니다" if count_today >= limit else None


def g8_qty_match(book_qty: float, broker_qty: Optional[float]) -> Optional[str]:
    """원래 수량끼리 소수 6자리까지 비교한다(10.5주와 10주는 다르다)."""
    b = 0 if broker_qty is None else broker_qty
    if round(float(book_qty), 6) != round(float(b), 6):
        return f"수량 불일치: 장부 {book_qty:g}주 / 증권사 {b:g}주"
    return None


def g9_buy(notional: float, limit: float, cash: Optional[float], account_state: Optional[dict],
           market: str) -> tuple[list[str], list[str]]:
    """수동 매수 → (거부 사유, 명시적 재확인이 필요한 사유)."""
    errors, confirm = [], []
    if not (notional > 0):
        errors.append("예상 금액을 계산할 수 없습니다")
    elif notional > limit:
        errors.append(f"예상 금액 {ticks.fmt_price(market, notional)} 이 1회 한도 {ticks.fmt_price(market, limit)} 를 넘습니다")
    if cash is None:
        errors.append("주문 가능 현금을 확인할 수 없습니다")
    elif notional > cash:
        errors.append(f"현금 부족: 필요 {ticks.fmt_price(market, notional)} / 가능 {ticks.fmt_price(market, cash)}")
    if account_state and account_state.get("block_new"):
        why = ", ".join(str(r) for r in account_state.get("reasons") or [])
        confirm.append(f"⛔ 계좌 규율상 신규 진입 차단 중입니다({why or '히트·보유수 한도'}) — 그래도 매수하려면 재확인하세요")
    return errors, confirm


def g10_armed(rule_mode: str, level: Optional[float], state: dict, basis: str = "", qty: Optional[int] = None) -> Optional[str]:
    """§1 승인: auto 모드 + 이 모드의 승인 기록 + 승인한 가격·기준·수량 = 장부의 값."""
    if rule_mode != "auto":
        return "알림 모드"
    if not state.get("armed_at") or state.get("level") is None:
        return "현재 모드에서 승인되지 않음"
    if level is None or abs(float(state["level"]) - level) > 1e-9:
        return f"승인가 {state['level']:g} ≠ 장부가 {level if level is not None else '없음'} — 재승인 필요"
    if basis and state.get("basis") and state["basis"] != basis:
        ko = {"close": "종가", "touch": "장중"}
        return f"승인한 기준({ko.get(state['basis'])}) ≠ 장부({ko.get(basis)}) — 재승인 필요"
    if "qty" in state and state["qty"] != qty:
        show = lambda v: "전량" if v is None else f"{v}주"      # noqa: E731
        return f"승인한 수량({show(state['qty'])}) ≠ 장부({show(qty)}) — 재승인 필요"
    return None


def g11_corporate_action(state: dict, detected: Optional[str]) -> Optional[str]:
    if detected:
        return f"기업행위 감지({detected})"
    if state.get("status") == "suspended":
        return state.get("detail") or "자동 실행 중지됨"
    return None


def bars_stale(market: str, last_bar, now: datetime, max_behind: int) -> Optional[str]:
    """마지막 완료 봉이 시장의 마지막 완료 세션보다 max_behind 거래일 넘게 뒤지면 판정 불가."""
    if last_bar is None:
        return "완료된 봉이 없습니다"
    ref = mh.last_completed_session(market, now).date
    n = mh.sessions_behind(market, last_bar, ref)
    if n > max_behind:
        return f"시세 정지 {n}거래일(마지막 봉 {last_bar.isoformat()}, 시장 기준일 {ref.isoformat()})"
    return None


def kst_day(dt: datetime):
    """G7의 '하루' 경계 — 한국시간 오전 7시. 미국장 한 세션(밤~새벽)이 두 날로 쪼개지지 않게 한다."""
    return (dt.astimezone(mh.TZ["KR"]) - timedelta(hours=7)).date()
