"""주문 — 티켓(손절가 → 권장 수량 → 미리보기 → 확인 → 전송)과 나간 주문의 결과.

사고 방지: 티켓마다 ``client_id``가 하나다. 확인 버튼을 두 번 눌러도, rerun이 겹쳐도 주문은 한 건이다.
전송이 끝나면(체결·접수·거부·불명 모두) 티켓을 새로 만든다. 불명이면 다시 보내지 않고 사람이 확인한다.
"""
from __future__ import annotations

import time
from typing import Optional

import streamlit as st

from screener import evidence
from screener.trading import service, ticks
from screener.ui.bracket_chart import bracket_chart

from . import common as C
from . import handoff
from .common import KIND_KO, chip, esc, md, money, pct, price, ss, tone

SIDE_KO = {"buy": "매수", "sell": "매도"}
TYPE_KO = {"limit": "지정가", "market": "시장가"}
ST_KO = {"new": ("대기 중", "blue"), "partial": ("일부 체결", "blue"), "filled": ("체결", "green"), "cancelled": ("취소됨", "gray"),
         "rejected": ("거부됨", "red"), "expired": ("만료(미체결)", "amber"), "unknown": ("결과 불명", "red"), "abandoned": ("확인 후 종결", "gray")}


# ---------------------------------------------------------------- 티켓
def ticket() -> dict:
    return ss.get("desk.ticket") or handoff.new_ticket()


PRICES = ("limit_price", "stop", "take_profit")


def _w(t: dict, field: str) -> str:
    """위젯 키에 티켓 번호를 넣어, 새 티켓에 앞 티켓의 입력이 남지 않게 한다."""
    return f"desk.t.{field}.{t['client_id'][:10]}"


def _load(t: dict) -> Optional[dict]:
    """종목의 현재가·ATR. 처음 보면 지정가와 2.5×ATR 손절 초안을 채운다."""
    if not t["ticker"]:
        return None
    q = C.lookup(t["market"], t["ticker"])
    if t.get("loaded") != (t["market"], t["ticker"]) and q.get("ok"):
        t["loaded"] = (t["market"], t["ticker"])
        t["name"] = q["name"] if not t["name"] or t["name"] == t["ticker"] else t["name"]
        t["limit_price"] = t["limit_price"] or ticks.round_nearest(t["market"], q["price"])
        if t["side"] == "buy" and t["stop"] is None and q["stop_2_5atr"]:
            t["stop"], t["stop_from"] = q["stop_2_5atr"], "2.5×ATR 제안"
    return q


@C.user_change
def _set(field: str) -> None:
    t = ticket()
    v = ss.get(_w(t, field))
    t["errors"] = []
    if field in PRICES and v:
        v = ticks.round_nearest(t["market"], float(v))
    t[field] = v or None if field in PRICES + ("qty",) else v
    if field == "stop":
        t["stop_from"] = ""


@C.user_change
def _set_side() -> None:
    t = ticket()
    side = ss.get(_w(t, "side")) or t["side"]
    if side != t["side"]:
        keep = {k: t[k] for k in ("market", "ticker", "name")} if side == "buy" or _held(t) else {}
        handoff.new_ticket(side=side, **keep)


@C.user_change
def _set_instrument() -> None:
    """시장·티커가 바뀌면 앞 종목의 가격·수량을 남기지 않는다."""
    t = ticket()
    if t["side"] == "sell":
        m, _, tk = str(ss.get(_w(t, "held")) or "").partition(":")
    else:
        m, tk = ss.get(_w(t, "market")) or t["market"], str(ss.get(_w(t, "ticker")) or "").strip().upper()
        hit = service.find_ticker(m, tk)                # 국내 종목은 이름으로도 찾는다
        if not hit["ok"]:                               # 앞 종목이 남은 채 새 이름만 보이면 엉뚱한 종목을 주문한다 → 티켓을 비운다
            handoff.new_ticket(side=t["side"], market=m, errors=hit["errors"])
            return
        tk = hit["ticker"]
    if (m, tk) != (t["market"], t["ticker"]):
        handoff.new_ticket(side=t["side"], market=m or t["market"], ticker=tk)


def _use_qty(n: int) -> None:
    t = ticket()
    t["qty"], t["errors"] = n, []


def _bookable(s: dict, market: str, order_type: str) -> bool:
    """장이 닫혀 있을 때 다음 개장 예약을 받는 증권사인가."""
    return C.can(s, "next_open_market" if order_type == "market" else "next_open_limit", market)


def _held(t: dict) -> Optional[dict]:
    return C.position(f"{t['market']}:{t['ticker']}") if t["ticker"] else None


def _payload(t: dict, s: dict) -> dict:
    is_open = s["session"][t["market"]]["open"]
    return {"market": t["market"], "ticker": t["ticker"], "name": t["name"], "side": t["side"], "qty": t["qty"], "order_type": t["order_type"],
            "limit_price": t["limit_price"] if t["order_type"] == "limit" else None, "when": "now" if is_open else "next_open",
            "stop": t["stop"] if t["side"] == "buy" else None, "take_profit": t.get("take_profit") if t["side"] == "buy" else None}


def _session(s: dict, market: str) -> tuple:
    x = s["session"][market]
    return x["open"], x["next"]


def _preview() -> None:
    t, s = ticket(), service.status()
    p = _payload(t, s)
    pv = service.preview_order(p)
    t["errors"] = [] if pv.get("ok") else pv.get("errors") or ["미리보기에 실패했습니다"]
    if pv.get("ok"):
        C.open_dialog("order", client_id=t["client_id"], payload=p, pv=pv, session=_session(s, p["market"]))


def action_text(mode: str, payload: dict, notional: Optional[float], full: bool = False) -> str:
    """전송 버튼 문구. 모드가 다르면 버튼도 달라야 한다."""
    book = payload["when"] == "next_open" and not C.day_order(payload["market"])
    if mode == "live":
        tail = f" ({payload['qty']:,}주" + (f", {money(payload['market'], notional, cents=True)}" if notional else "") + ")" if full else ""
        return ("실제 주문 예약 보내기" if book else "실제 주문 보내기") + tail
    return {"paper": "페이퍼로 ", "mock": "모의투자로 "}[mode] + ("시초가 예약" if book else "주문")


# ---- 확인 창
def _order_body(d: dict) -> None:
    p, pv, s = d["payload"], d["pv"], service.status()
    m, live, req = p["market"], s["mode"] == "live", d["pv"]["request"]
    left = C.CONFIRM_TTL_SEC - (time.time() - d["at"])
    st.html(f'<div class="{"dk-real" if live else "dk-h"}">{"🔴 실제 돈으로 주문합니다" if live else esc(" · ".join(C.MODE_LINE[s["mode"]][:2]))}</div>')
    px = TYPE_KO[p["order_type"]] + (f" {price(m, req['limit_price'])}" if req["limit_price"] else "")
    est = pv["est_notional"]
    fx = C.portfolio().get("fx") or service.DEFAULT_FX
    won = f" (약 {round(est * fx, -3):,.0f}원)" if est and m == "US" else ""
    lines = [f"{SIDE_KO[p['side']]} · <b>{esc(p['name'] or p['ticker'])}</b>{'' if p['name'] in ('', p['ticker']) else f"({esc(p['ticker'])})"} · <b>{req['qty']:,}주</b> · {px}",
             f'예상 금액 <b class="big">{money(m, est, cents=True)}</b>{won}']
    if p["side"] == "buy" and p["stop"] and est:
        loss, acct = est - p["stop"] * req["qty"], C.account_in(C.portfolio(), m) if C.portfolio().get("ok") else None
        lines.append(f"손절 {price(m, p['stop'])}에 팔리면 예상 손실 <b>{money(m, -loss, cents=True)}</b>" + (f" (계좌의 {loss / acct * 100:.1f}%)" if acct else ""))
    if p["side"] == "buy" and p.get("take_profit") and est:
        gain = p["take_profit"] * req["qty"] - est
        ratio = f" (손익비 1 : {gain / (est - p['stop'] * req['qty']):.1f})" if p["stop"] and est > p["stop"] * req["qty"] else ""
        lines.append(f"익절 {price(m, p['take_profit'])}에 팔리면 예상 이익 <b>{money(m, gain, sign=True, cents=True)}</b>{ratio}")
    h = _held({"market": m, "ticker": p["ticker"]})
    if p["side"] == "sell" and h and h["cost"] and est:
        pnl = est - h["cost"] * req["qty"]
        lines.append(f"예상 실현손익 <b class='{tone(pnl)}'>{money(m, pnl, sign=True)}</b> (평단 {price(m, h['cost'])} 기준, 수수료·세금 제외) · 남는 수량 {C.shares_text(round(h['shares'] - req['qty'], 6))}")
    lines.append(C.closed_note(s, m) if p["when"] == "next_open" else f"{C.MARKET_KO[m]} 개장 중. 누르면 바로 제출됩니다.")
    st.html('<div class="dk-sheet">' + "<br>".join(lines) + "</div>")
    for w in pv["warnings"]:
        st.warning(md(w))
    ready = True
    for i, w in enumerate(pv["needs_confirm"]):         # 항목마다 따로 확인한다
        st.error(md(w))
        ready &= C.consent(d, "위 내용을 확인했고 그래도 진행합니다", f"need{i}")
    if live:
        ready &= C.consent(d, "종목, 수량, 금액을 확인했습니다")
    if left <= 0 or d.get("expired"):
        st.info("60초가 지나 가격이 달라졌을 수 있습니다. 닫고 [미리보기]부터 다시 하세요.")
        ready = False
    elif _session(s, m) != d["session"]:        # 개장 직전에 연 창으로 누르면 '다음 개장'이 하루 뒤가 된다
        st.info("그 사이 장이 열리거나 닫혔습니다. 닫고 [미리보기]부터 다시 하세요.")
        ready = False
    C.buttons(d, "취소", action_text(s["mode"], p, est, full=True), _send, disabled=not ready)
    st.caption(f"이 창은 {C.CONFIRM_TTL_SEC:.0f}초 동안만 유효합니다.")


def _send(dlg_id: str) -> None:
    d, s = C.peek(dlg_id), service.status()
    mode = s.get("mode")
    if d is None or "session" not in s:
        return
    if (mode == "live" and not C.agreed(dlg_id)) or not all(C.agreed(dlg_id, f"need{i}") for i in range(len(d["pv"]["needs_confirm"]))):
        return
    if time.time() - d["at"] > C.CONFIRM_TTL_SEC:
        d["expired"] = True
        return
    if _session(s, d["payload"]["market"]) != d["session"]:
        return
    C.take(dlg_id)                      # 여기서 꺼냈으므로 두 번째 클릭은 아무 일도 하지 않는다
    p, r = d["payload"], service.submit_order(d["payload"], confirm=True, client_id=d["client_id"])
    t = ticket()
    if "order" not in r:                # 전송되지 않았다: 입력과 client_id를 그대로 두고 이유를 보인다
        t["errors"] = r.get("errors") or ["주문을 보내지 못했습니다"]
        return
    if r["status"] == "rejected":       # 접수되지 않은 것이 확실하다: 입력은 남기고 새 client_id로 고쳐서 다시 낼 수 있게 한다
        handoff.new_ticket(**{k: v for k, v in t.items() if k not in ("client_id", "errors")}, errors=[r["message"]])
        return
    handoff.new_ticket(side=p["side"], market=p["market"])
    what = f"{SIDE_KO[p['side']]} {p['name'] or p['ticker']} {p['qty']}주"
    if r["status"] == "unknown":
        C.flash("error", f"**{what} — 주문이 접수됐는지 확인하지 못했습니다. 다시 누르지 마세요.** 증권사 앱에서 확인하세요.")
    elif not r["ok"]:
        C.flash("error", f"{what} — {r['message']}")
    else:
        o = r["order"]
        done = f"체결 {price(o['market'], o['avg_fill_price'])}" if o["status"] == "filled" else f"접수됨({C.order_when(o)})"
        C.flash("success", f"{C.MODE_LINE[mode][0]} {what} {done}. 아래 주문 내역에서 결과를 확인하세요.")


# ---------------------------------------------------------------- 티켓 화면
def _sizing_line(t: dict, entry: Optional[float]) -> None:
    m, stop, qty = t["market"], t["stop"], t["qty"]
    with st.container(horizontal=True, vertical_alignment="center"):
        if not stop:
            st.html('<div class="dk-size">손절가를 정하면 권장 수량을 계산합니다.</div>')
            return
        z = service.sizing(m, entry, stop) if entry else {"ok": False, "errors": ["가격을 먼저 정하세요"]}
        if not z["ok"]:
            st.html(f'<div class="dk-size dk-warn">권장 수량을 계산할 수 없습니다: {esc("; ".join(z["errors"]))}</div>')
            return
        budget, rps, n = z["account"] * z["risk_pct"] / 100, z["risk_per_share"], z["shares"]
        raw = int(budget / rps)
        txt = f"권장 수량 <b>{n:,}주</b> = 계좌 {z['risk_pct']:g}% ({money(m, budget)}) ÷ 주당 위험 {price(m, rps)}"
        if z["capped_by_max_position"]:
            txt += f"<br><span class='dk-warn'>위험만 보면 {raw:,}주지만, 한 종목 최대 비중 {z['max_pos_pct']:g}% 상한 때문에 {n:,}주로 줄였습니다.</span>"
        if qty and qty > n:
            txt += f"<br><span class='dk-err'><b>권장 {n:,}주보다 많습니다. 손절 시 계좌의 {qty * rps / z['account'] * 100:.1f}%를 잃습니다.</b></span>"
        st.html(f'<div class="dk-size">{txt}</div>')
        st.button("권장 수량 넣기", key=_w(t, "use"), on_click=_use_qty, args=(n,), disabled=n < 1 or qty == n)


def _ticket_panel(s: dict, held: list[dict]) -> None:
    t, usable = ticket(), C.can_trade(s)
    with st.container(border=True, key="desk_ticket"):
        a, b, c = st.columns([1.2, 2, 2.6], vertical_alignment="bottom")
        ss[_w(t, "side")] = t["side"]
        a.segmented_control("구분", ["buy", "sell"], key=_w(t, "side"), format_func=SIDE_KO.get, on_change=_set_side, label_visibility="collapsed")
        if t["side"] == "sell":
            keys = [p["key"] for p in held]
            names = {p["key"]: f"{p['name']} ({p['ticker']}) · {C.shares_text(p['shares'])}" for p in held}
            cur = f"{t['market']}:{t['ticker']}"
            ss[_w(t, "held")] = cur if cur in keys else None
            b.selectbox("보유 종목", keys, index=None, key=_w(t, "held"), format_func=lambda k: names.get(k, k), placeholder="팔 종목을 고르세요", on_change=_set_instrument)
        else:
            m_, k_ = b.columns([1.1, 2], vertical_alignment="bottom")
            ss[_w(t, "market")], ss[_w(t, "ticker")] = t["market"], t["ticker"]
            m_.selectbox("시장", ["US", "KR"], key=_w(t, "market"), format_func={"US": "미국", "KR": "국내"}.get, on_change=_set_instrument)
            k_.text_input("티커", key=_w(t, "ticker"), placeholder="AAPL / 005930 / 삼성전자", on_change=_set_instrument)
        with st.spinner("시세를 읽는 중…"):
            q = _load(t)
        if q and q.get("ok"):
            note = q["price_note"] or f"{C.day(q['price_date'])} 종가"
            c.html(f'<div class="dk-inst"><b>{price(t["market"], q["price"])}</b> {esc(q["name"])}<br><span class="{"dk-warn" if q["price_note"] else "dk-mute"}">{esc(note)}</span></div>')
        elif q:
            c.html(f'<div class="dk-inst dk-warn">시세를 찾지 못했습니다: {esc("; ".join(q["errors"]))}</div>')
        else:
            c.html('<div class="dk-inst dk-mute">종목을 고르면 현재가와 손절 제안이 채워집니다.</div>')
        if not t["ticker"]:
            for e in t["errors"]:
                st.warning(md(e))
            return

        px = t["limit_price"] if t["order_type"] == "limit" else (q or {}).get("price")        # 시장가면 현재가로 어림한다
        left, right = st.columns([1, 1.75], gap="medium")
        with left:
            bookable = _ticket_form(t, q, px, s, usable)
        with right:
            _ticket_chart(t, q, px)
        if not usable:
            st.warning(md(C.why_not(s)))
        elif not bookable:
            other = " 지정가는 예약할 수 있습니다." if t["order_type"] == "market" and _bookable(s, t["market"], "limit") else ""
            st.warning(f"{C.MARKET_KO[t['market']]}이 닫혀 있고, 토스증권은 {C.MARKET_KO[t['market']]} {TYPE_KO[t['order_type']]} 예약을 받지 않습니다. 장이 열린 뒤에 주문하세요.{other}")
        for e in t["errors"]:
            st.error(md(e))


def _ticket_form(t: dict, q: Optional[dict], px: Optional[float], s: dict, usable: bool) -> bool:
    """왼쪽 입력칸. 돌려주는 값은 지금 접수(또는 예약)할 수 있는 주문인가."""
    m, buy, ref = t["market"], t["side"] == "buy", (q or {}).get("price")
    fmt, step = ("%.0f", ticks.tick_size("KR", ref or 10_000)) if m == "KR" else ("%.4f", 0.0001) if ref and ref < 1 else ("%.2f", 0.01)
    unit = "(원)" if m == "KR" else "($)"
    ss[_w(t, "order_type")] = t["order_type"]
    for field in PRICES:
        ss[_w(t, field)] = None if t.get(field) is None else float(t[field])
    ss[_w(t, "qty")] = t["qty"]
    number = lambda box, label, field, **k: box.number_input(label + unit, min_value=0.0, step=step, format=fmt, value=None, key=_w(t, field),       # noqa: E731
                                                             on_change=_set, args=(field,), **k)
    st.radio("주문", ["limit", "market"], key=_w(t, "order_type"), format_func=TYPE_KO.get, horizontal=True, on_change=_set, args=("order_type",))
    a, b = st.columns(2)
    number(a, "지정가", "limit_price", disabled=t["order_type"] == "market")
    b.number_input("수량(주)", min_value=0, step=1, value=None, key=_w(t, "qty"), on_change=_set, args=("qty",))
    if buy:
        a, b = st.columns(2)
        number(a, "손절가", "stop", help="먼저 정하세요. 비우면 권장 수량을 계산하지 않습니다. 오른쪽 차트에서 끌어도 됩니다.\n\n" + evidence.STOP_NOTE)
        number(b, "익절가", "take_profit", placeholder="없음", help="비워 둬도 됩니다. 오른쪽 차트에서 현재가 위를 눌러 끌어도 됩니다.")
        if t.get("stop_from") and t["stop"]:
            st.caption(md(f"손절가 {price(m, t['stop'])}는 {t['stop_from']}입니다. 필요하면 고치세요."))
        _sizing_line(t, px)
    elif p := _held(t):
        whole = int(p["shares"])                # 소수점 부분은 증권사 앱에서만 팔린다
        half = max(1, whole // 2)
        with st.container(horizontal=True, vertical_alignment="center"):
            st.html(f'<div class="dk-size">보유 {C.shares_text(p["shares"])} · 평단 {price(m, p["cost"])} · 지금 손익 <b class="{tone(p["pnl"])}">{pct(p["pnl_pct"])}</b></div>')
            st.button("전량", key=_w(t, "all"), on_click=_use_qty, args=(whole,), disabled=whole < 1 or t["qty"] == whole)
            st.button("절반", key=_w(t, "half"), on_click=_use_qty, args=(half,), disabled=t["qty"] == half)

    est = px * t["qty"] if px and t["qty"] else None
    pf = C.portfolio()
    acct = C.account_in(pf, m) if pf.get("ok") else None
    is_open = s["session"][m]["open"]
    bookable = is_open or _bookable(s, m, t["order_type"])
    st.html('<div class="dk-order">예상 금액 <b>' + (money(m, est, cents=True) if est else "—") + "</b>"
            + (f" · 계좌 비중 {est / acct * 100:.1f}%" if est and acct else "")
            + "<small>" + (f"{C.MARKET_KO[m]} 개장 중. 바로 제출됩니다." if is_open else C.closed_note(s, m) if bookable
                           else f"{C.MARKET_KO[m]} 마감. 다음 개장 {C.next_open(s, m)}.") + " 미리보기에서는 주문이 나가지 않습니다.</small></div>")
    st.button("미리보기", key=_w(t, "preview"), type="primary", width="stretch", on_click=_preview,
              disabled=not usable or not t["qty"] or not bookable or (t["order_type"] == "limit" and not t["limit_price"]))
    return bookable


def _from_chart() -> None:
    """차트에서 손을 뗐을 때: 움직인 선만 티켓에 적는다. 수량과 지정가는 건드리지 않는다."""
    t = ticket()
    r = ss.get(_w(t, "chart"))
    if not r:
        return
    t["errors"] = []
    for f in ("stop", "take_profit"):
        if r[f] != t.get(f):
            t[f] = r[f]
            if f == "stop":
                t["stop_from"] = ""


def _ticket_chart(t: dict, q: Optional[dict], px: Optional[float]) -> None:
    """살 때는 손절·익절을 끌어 정한다. 팔 때는 보유 종목의 선을 보여 주기만 한다."""
    if not q or not q.get("ok"):
        return
    pf, m, buy, p = C.portfolio(), t["market"], t["side"] == "buy", _held(t)
    own = p if not buy and p else {}
    bracket_chart(
        C.history(q), entry=px if buy else own.get("cost"), entry_label="살 가격" if buy else "평단", entry_date=own.get("buy_date"),
        stop=t["stop"] if buy else own.get("stop"), take_profit=t.get("take_profit") if buy else own.get("take_profit"), last=q["price"],
        market=m, shares=t["qty"] or (None if buy else own.get("shares")), atr=q["atr"], account_value=C.account_in(pf, m) if pf.get("ok") else None,
        locked=not buy, locked_reason="파는 주문입니다. 손절·익절 가격은 보유·출구에서 바꿉니다.", height=330, on_change=_from_chart, key=_w(t, "chart"))


# ---------------------------------------------------------------- 주문 내역
def _what(o: dict) -> str:
    if o["kind"] == "protect":          # 증권사 서버에 걸린 조건부 매도(손절·익절·둘 중 먼저)
        legs = [f"{ko} {price(o['market'], o[f])}" for f, ko in (("stop_trigger", "손절"), ("tp_trigger", "익절")) if o.get(f)]
        return f"{esc(o['name'] or o['ticker'])} {o['qty']:,}주 · 보호주문 {' / '.join(legs)}"
    kind = "익절 예약" if o["resting"] else KIND_KO.get(o["kind"], "수동")
    px = "시장가" if o["order_type"] == "market" else price(o["market"], o["limit_price"])
    return f"{esc(o['name'] or o['ticker'])} {px} {o['qty']:,}주 · {kind}"


def _result(o: dict, mode: str) -> str:
    """체결 결과 한 줄: 체결가, 규칙 가격과의 차이, 실현손익. 체결이 없으면 증권사·엔진이 준 이유."""
    m, f, out = o["market"], o["avg_fill_price"], []
    if o["filled_qty"] and f:
        out.append(f"체결 {price(m, f)}" + (f" ({o['filled_qty']}/{o['qty']}주)" if o["filled_qty"] < o["qty"] else ""))
        side = o.get("leg") if o["kind"] == "protect" else o["kind"]         # 보호주문은 발동한 쪽의 가격과 비교한다
        level = o.get(f"{side}_trigger") if o["kind"] == "protect" else o["level"]
        if level and side in ("stop", "tp"):
            out.append(f"{KIND_KO[side]}가보다 {pct((f / level - 1) * 100)}")
        if o["side"] == "sell" and o["cost"]:
            pnl = (f - o["cost"]) * o["filled_qty"]
            out.append(f"실현손익 <b class='{tone(pnl)}'>{money(m, pnl, sign=True)}</b>")
        if mode == "paper":
            out.append("가상 체결이라 장부 수량은 그대로입니다")
    elif o["message"] and o["status"] in ("rejected", "expired", "unknown"):
        out.append(esc(o["message"]))
    if o["reason"] and not o["resting"]:
        out.append(esc(o["reason"]))
    return " · ".join(out)


def _open_orders(rows: list[dict], s: dict) -> None:
    """미체결과 서버 감시(보호주문)를 따로 묶는다. 보호주문은 닿기 전까지 아무 일도 하지 않는 주문이다."""
    guard = [o for o in rows if o["kind"] == "protect"]
    rows = [o for o in rows if o["kind"] != "protect"]
    st.markdown(f"##### 미체결 {len(rows)}건")
    if not rows:
        st.caption("나가 있는 주문이 없습니다.")
    _open_rows(rows)
    if guard:
        st.markdown(f"##### 서버 감시 {len(guard)}건")
        st.caption(f"{C.server(s)}가 가격을 지켜보다가 닿으면 매도하는 보호주문입니다. 가격은 보유·출구에서 바꿉니다.")
        _open_rows(guard)


def _open_rows(rows: list[dict]) -> None:
    for o in rows:
        label, color = ST_KO.get(o["status"], (o["status"], "gray"))
        if o["kind"] == "protect" and o["status"] == "new":
            label, color = ("발동 · 미체결", "blue") if o.get("leg") else ("서버 감시", "green")
        with st.container(key=f"desk_open_{C.slug(o['key'])}", horizontal=True, vertical_alignment="center"):
            st.html(f'<div class="dk-order">{chip(SIDE_KO.get(o["side"], ""), "line")} <b>{_what(o)}</b> {chip(label, color)}'
                    f'<small>{esc(C.order_when(o))} · {C.stamp(o["at"])} 접수{" · " + r if (r := _result(o, "")) else ""}</small></div>')
            if o["status"] == "unknown":
                st.caption("증권사 앱에서 확인하세요")
            else:
                st.button("취소", key=f"desk.cancel_order.{o['key']}", on_click=C.open_dialog, args=("cancel",), kwargs={"order": o})


def _history(rows: list[dict], mode: str) -> None:
    st.markdown("##### 최근 14일")
    # 가격을 고칠 때마다 보호주문은 취소되고 새로 걸린다. 체결 없이 바뀐 것은 결과가 아니므로 접는다
    swapped = [o for o in rows if o["kind"] == "protect" and o["status"] in ("cancelled", "expired") and not o["filled_qty"]]
    rows = [o for o in rows if o not in swapped]
    if swapped:
        st.caption(f"가격·수량이 바뀌어 새로 건 보호주문 {len(swapped)}건은 접었습니다.")
    if not rows:
        st.caption("끝난 주문이 없습니다.")
        return
    body = "".join(
        f"<tr><td>{C.stamp(o['at'])}</td><td>{chip(SIDE_KO.get(o['side'], ''), 'line')} <b>{_what(o)}</b><small>{_result(o, mode)}</small></td>"
        f"<td>{chip(*ST_KO.get(o['status'], (o['status'], 'gray')))}</td></tr>" for o in rows)
    st.html(f'<table class="dk-orders"><thead><tr><th>낸 시각</th><th>주문</th><th>결과</th></tr></thead><tbody>{body}</tbody></table>')


def _cancel_ok(dlg_id: str) -> None:
    d = C.take(dlg_id)
    if d:
        r = service.cancel_order(d["order"]["key"])
        C.flash(*(("success", "주문을 취소했습니다.") if r["ok"] else ("error", "취소하지 못했습니다: " + "; ".join(r["errors"]))))


def _cancel_body(d: dict) -> None:
    o = d["order"]
    st.markdown(f"{SIDE_KO.get(o['side'], '')} **{md(_what(o))}**")
    if o["auto"]:
        what = "이 종목은 **손절 보호가 없는 상태**가 되고 자동 매도가 멈춥니다" if o["kind"] == "protect" else f"이 종목의 자동 {KIND_KO.get(o['kind'], '')}도 멈춥니다"
        st.warning(f"자동 매도가 낸 주문입니다. 취소하면 {what}. 다시 켜려면 보유·출구에서 승인해야 합니다.")
    C.buttons(d, "그대로 두기", "주문 취소", _cancel_ok, prefer_cancel=True)


# ---- 매수가 체결된 뒤: 티켓에 적은 손절가·익절가를 장부에 남길까
def _plan_left(o: dict, p: dict) -> dict:
    """주문에 적어 둔 가격 중 아직 이 종목에 저장되지 않은 것. 자동 매도가 켜진 규칙은 여기서 바꾸지 않는다."""
    want = {"stop": o["stop"], "take_profit": o.get("take_profit")}
    return {f: v for f, v in want.items() if v and v != p[f] and not p["armed"]["stop" if f == "stop" else "tp"]}


def _save_plan(key: str, order_key: str, plan: dict) -> None:
    p = C.position(key)
    if p is None:
        return
    r = service.save_bracket(key, **{"stop": p["stop"], "take_profit": p["take_profit"], **plan}, stop_basis=p["stop_basis"], tp_basis=p["tp_basis"],
                             stop_mode="auto" if p["armed"]["stop"] else "alert", tp_mode="auto" if p["armed"]["tp"] else "alert",
                             tp_shares=p["tp_shares"], trail_atr_mult=p["trail_atr_mult"])
    if r["ok"]:
        _skip_plan(order_key)
    C.flash(*(("success", f"{p['name']} {_plan_text(p['market'], plan)}를 저장했습니다(알림만). 자동 매도는 보유·출구에서 켭니다.") if r["ok"]
              else ("error", "; ".join(r["errors"] + r.get("warnings", [])))))


def _skip_plan(order_key: str) -> None:
    ss.setdefault("desk.stop_asked", set()).add(order_key)


def _plan_text(market: str, plan: dict) -> str:
    return ", ".join(f"{'손절' if f == 'stop' else '익절'} {price(market, v)}" for f, v in plan.items())


def _ask_plan(rows: list[dict]) -> None:
    for o in rows:
        if o["side"] != "buy" or o["status"] != "filled" or o["key"] in ss.get("desk.stop_asked", set()):
            continue
        p = C.position(f"{o['market']}:{o['ticker']}")
        plan = _plan_left(o, p) if p else {}
        if not plan:
            continue
        with st.container(horizontal=True, vertical_alignment="center"):
            st.info(md(f"{p['name']} 매수가 체결됐습니다. {_plan_text(o['market'], plan)}를 이 종목에 저장할까요?"
                       + (f" (지금 저장된 손절 {price(o['market'], p['stop'])})" if p["stop"] and "stop" in plan else "")))
            st.button("저장", key=f"desk.stopsave.{o['key']}", on_click=_save_plan, args=(p["key"], o["key"], plan))
            st.button("아니요", key=f"desk.stopskip.{o['key']}", on_click=_skip_plan, args=(o["key"],))


# ---------------------------------------------------------------- 페이지
def _order_title(d: dict) -> str:
    return f"{SIDE_KO[d['payload']['side']]} 주문 확인"


DIALOGS = {"order": (_order_title, _order_body), "cancel": (lambda d: "주문을 취소할까요?", _cancel_body)}


def page() -> None:
    s = C.begin("주문", "orders")
    with st.spinner("시세를 읽는 중…"):
        C.recheck("orders")             # 걸려 있는 주문의 지금 상태부터(조회만) — 아래 목록이 그 결과를 담는다
        pf = C.portfolio(patient=True)
    if not pf.get("ok"):
        st.error(md("보유 장부를 읽을 수 없습니다: " + "; ".join(pf["errors"])))
    C.show_recheck({p["key"]: p["name"] for p in pf.get("positions", [])})
    rows = service.orders()
    lost = [o for o in rows if o["status"] == "unknown"]
    if lost:
        st.error(md(f"**접수됐는지 확인하지 못한 주문이 {len(lost)}건 있습니다. 다시 보내지 마세요.** 증권사 앱에서 확인하세요."))
    _ask_plan(rows)
    _ticket_panel(s, [p for p in pf.get("positions", []) if p["shares"] > 0])
    _open_orders([o for o in rows if o["open"]], s)
    _history([o for o in rows if not o["open"]], s["mode"])
    C.show_dialog(DIALOGS)
