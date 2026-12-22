"""엔진·연결 — 자동 매도가 정말 돌고 있나.

[지금 점검]은 두 단계다: 먼저 아무것도 바꾸지 않는 미리보기(``run_daily(dry_run=True)``)로 무엇을 할지
보여 주고, 그다음에만 실행한다. 모드를 바꾸는 버튼은 일부러 없다.
"""
from __future__ import annotations

import streamlit as st

from screener.trading import service

from . import common as C
from .common import KIND_KO, esc, md, price, ss

ROOT = C.CSS.resolve().parents[4]
GUIDE = ROOT / "docs" / "토스증권-연결-가이드.md"
PREVIEW_TTL_SEC = 300


# ---------------------------------------------------------------- 지금 점검
# 점검은 시세를 새로 받느라 오래 걸릴 수 있다. 콜백에서 기다리지 않고 뒤에서 돌려야, 도는 중에 누른
# [전체 정지]가 바로 적용되고 엔진이 다음 주문부터 멈춘다.
def _dry() -> None:
    _forget()
    C.start_job("dry", service.run_daily, True)


def _run() -> None:
    d = ss.get("desk.dry")
    if d is None or (d["rep"].get("orders") and service.status().get("mode") == "live" and not ss.get(f"desk.run_ok.{d['at']}")):
        return
    ss.pop("desk.dry")                      # 미리보기 하나로 한 번만 실행한다
    C.start_job("run", service.run_daily)


def _forget() -> None:
    ss.pop("desk.dry", None)
    ss.pop("desk.ran", None)


def _lines(rep: dict) -> None:
    rows = rep.get("holdings") or []
    if rows:
        st.html('<table class="dk-orders"><thead><tr><th>종목</th><th>판정한 종가</th><th>판정</th></tr></thead><tbody>' + "".join(
            f"<tr><td><b>{esc(h['name'] or h['key'])}</b></td><td>{price(h['key'][:2], h['close'])} <span class='dk-mute'>{C.day(h['bar_date'])}</span></td>"
            f"<td>{esc(h['text'])}</td></tr>" for h in rows) + "</tbody></table>")
    for e in rep.get("errors") or []:
        st.error(md(e))


def _order_text(o: dict) -> str:
    px = "시장가" if o["order_type"] == "market" else f"지정가 {price(o['market'], o['limit_price'])}"
    if o["kind"] == "protect":
        legs = [f"{ko} {price(o['market'], o[f])}" for f, ko in (("stop_trigger", "손절"), ("tp_trigger", "익절")) if o.get(f)]
        return f"{o['name'] or o['ticker']} 보호주문 {o['qty']:,}주 · {' / '.join(legs)} · 토스 서버에 등록"
    return f"{o['name'] or o['ticker']} {KIND_KO.get(o['kind'], '')} 매도 {o['qty']:,}주 · {px} · {C.order_when(o)}"


def _check_now(s: dict) -> None:
    st.markdown("#### 지금 점검")
    st.caption("매일 21시 점검과 같은 일을 지금 합니다. 먼저 미리보기로 무엇을 할지 보여 주고, 실행은 그다음에 따로 누릅니다.")
    with st.spinner("점검하는 중…"):
        files, r = C._files(), C.finish_job("dry")
        if r is not None:
            ss["desk.dry"] = {"rep": r, "files": files, "at": C.now().isoformat()}
        r = C.finish_job("run")
        if r is not None:
            ss["desk.ran"] = r
            st.rerun()                      # 띠의 '마지막 점검'까지 새로 그린다
    d, ran = ss.get("desk.dry"), ss.get("desk.ran")
    st.button("점검 미리보기", key="desk.dry_btn", on_click=_dry, type="secondary" if d else "primary")
    if d:
        rep = d["rep"]
        stale = d["files"] != C._files() or (C.now() - C.datetime.fromisoformat(d["at"])).total_seconds() > PREVIEW_TTL_SEC
        with st.container(border=True):
            st.markdown(f"**미리보기** ({C.stamp(d['at'])}) — 아직 아무것도 바꾸지 않았습니다.")
            _lines(rep)
            orders, events = rep.get("orders") or [], rep.get("events") or []
            st.markdown(f"**낼 주문 {len(orders)}건**" + ("" if orders else " — 새로 낼 주문이 없습니다."))
            for o in orders:
                st.markdown(md(f"- {_order_text(o)}"))
            if events:
                with st.expander(f"알림이 갈 사건 {len(events)}건", expanded=not orders):
                    for e in events:
                        st.markdown(md(f"- {e['text']}"))
            ok = rep.get("ok") and not stale
            if stale:
                st.info("미리보기 뒤에 장부가 바뀌었거나 시간이 지났습니다. 다시 미리보기 하세요.")
            if orders and s["mode"] == "live":
                ok = st.checkbox(f"실제 계좌에서 매도 주문 {len(orders)}건이 나가는 것을 확인했습니다", key=f"desk.run_ok.{d['at']}") and ok
            with st.container(horizontal=True):
                st.button({"live": "실제로 실행"}.get(s["mode"], "실행") + (f" (주문 {len(orders)}건)" if orders else ""), key="desk.run_btn", type="primary", disabled=not ok, on_click=_run)
                st.button("닫기", key="desk.dry_close", on_click=_forget)
    if ran:
        if ran.get("ok"):
            st.success(f"점검을 마쳤습니다({C.stamp(ran.get('at'))}). 새 사건 {len(ran.get('events') or [])}건.")
        else:
            st.error("점검이 끝나지 않았습니다." + (" 다른 점검이 실행 중입니다." if ran.get("skipped") else ""))
        _lines(ran)
        for e in ran.get("events") or []:
            st.markdown(md(f"- {e['text']}"))
        st.caption("화면에서 실행한 점검은 텔레그램을 바로 보내지 않고, 다음 21시 점검이 함께 보냅니다.")


# ---------------------------------------------------------------- 상태
def _ping() -> None:
    C.start_job("ping", service.broker_check)


def _pinged(r: dict) -> None:
    """읽기만 한 결과(토큰·계좌·잔고·시세)를 남긴다. 주문은 내지 않는다."""
    mode = service.status().get("mode")
    rep = r.get("report")
    msg = "; ".join(r.get("errors") or []) or (rep if isinstance(rep, str) else "연결됐습니다")
    ss["desk.ping"] = {"mode": mode, "ok": bool(r["ok"]), "message": msg, "report": rep if isinstance(rep, dict) else None,
                       "at": C.stamp(C.now().isoformat())}


def _report(rep: dict) -> None:
    """연결 확인 결과를 항목별로. 값은 어댑터가 비밀을 가리고 준다."""
    text = lambda v: ", ".join(map(str, v)) if isinstance(v, (list, tuple)) else str(v)       # noqa: E731
    rows = "".join(f"<tr><td>{esc(str(k))}</td><td{' class=dk-err' if text(v).startswith('❌') else ''}>{esc(text(v))}</td></tr>"
                   for k, v in rep.items() if k not in ("ok", "errors") and v not in (None, "", [], {}))
    if rows:
        st.html(f'<table class="dk-orders"><tbody>{rows}</tbody></table>')


def _state(s: dict) -> None:
    d, w, late = s["last_daily"], s["watch"], C.daily_late(s)
    if d:
        head = C.stamp(d["at"]) + ("" if d["ok"] else " · 오류")
        sub = f"보유 {d.get('n_holdings', 0)}종목 판정, 사건 {d.get('n_events', 0)}건" + ("" if d["ok"] else f" · {'; '.join(d.get('errors') or [])[:90]}")
    else:
        head, sub = "아직 없음", "아래 점검 미리보기로 지금 해 볼 수 있습니다"
    ses = " · ".join(f"{C.MARKET_KO[m]} {'열림(' + C.stamp(x['closes'])[6:] + ' 마감)' if x['open'] else '닫힘'}" for m, x in s["session"].items())
    nxt = " · ".join(f"{'미국' if m == 'US' else '국내'} {C.stamp(x['next'])}" for m, x in s["session"].items())
    broker, ok = C.broker_line(s)
    about = "내부 시뮬레이션으로만 체결합니다" if s["mode"] == "paper" else str((ss.get("desk.ping") or {}).get("message") or s["broker"]["message"])[:70]
    st.html(
        '<div class="dk-tiles">'
        f'<div><span>마지막 21시 점검</span><b class="{"dk-warn" if late or (d and not d["ok"]) else ""}">{esc(head)}</b><small>{esc(sub)}</small></div>'
        f'<div><span>실시간 감시</span><b>{"실행 중" if w["running"] else "중지"}</b><small>{"마지막 신호 " + C.stamp(w["last_tick"]) if w["last_tick"] else "켠 적 없음"}</small></div>'
        f'<div><span>토스증권</span><b class="{"" if ok else "dk-err"}">{esc(broker.split("(")[0].replace(C.BROKER, "").strip())}</b><small>{esc(about)}</small></div>'
        f'<div><span>장 상태</span><b style="font-size:1.05rem;line-height:1.7">{esc(ses)}</b><small>다음 개장 {esc(nxt)}</small></div></div>')
    for x in s["config_warnings"]:
        st.warning(md(x))


def _rules() -> None:
    with st.spinner("시세를 읽는 중…"):
        pf = C.portfolio(patient=True)
    ps = [p for p in pf.get("positions", []) if p["stop"] is not None or p["take_profit"] is not None]
    auto = [(p, k) for p in ps for k in ("stop", "tp") if p["armed"][k]]
    again = [(p, k) for p in ps for k in ("stop", "tp") if p["rule_state"][k]["status"] in ("unarmed", "suspended", "error")]
    touch = [p["name"] for p, k in auto if k == "stop" and p["stop_basis"] == "touch" and not (p.get("protection") or {}).get("supported")]
    st.markdown(md(f"자동 매도가 켜진 규칙 **{len(auto)}건**" + (": " + ", ".join(f"{p['name']} {KIND_KO[k]}" for p, k in auto) if auto else "")
                   + (f" · 다시 승인해야 하는 규칙 **{len(again)}건**: " + ", ".join(f"{p['name']} {KIND_KO[k]}" for p, k in again) if again else "")))
    if touch and not service.status()["watch"]["running"]:
        st.warning(md(f"{', '.join(touch)}의 장중 손절은 실시간 감시가 켜져 있을 때만 바로 동작합니다. 지금은 꺼져 있어 21시 점검이 사후에 판정합니다."))


def page() -> None:
    s = C.begin("엔진·연결", "engine")
    with st.spinner("토스증권에 연결을 확인하는 중…"):
        r = C.finish_job("ping")
        if r is not None:
            _pinged(r)
            st.rerun()                      # 띠의 연결 상태까지 새로 그린다
    _state(s)
    _rules()
    _check_now(s)

    a, b = st.columns(2, gap="large")
    with a:
        st.markdown("#### 실시간 감시")
        if s["broker"].get("server_protect"):
            need = [C.MARKET_KO[m] for m in ("KR", "US") if C.exit_when(s, m)[1]]
            st.markdown("장중 도달 규칙은 토스 서버가 지켜보므로 이 프로그램이 없어도 됩니다. "
                        + (f"{'·'.join(need)} 종가 규칙은 예약 매도가 안 되어, 장이 열릴 때 켜져 있어야 주문이 나갑니다. " if need else "")
                        + "켜 두는 동안 PC가 절전에 들어가지 않고, 장이 닫히면 스스로 끝납니다.")
        else:
            st.markdown("장중 도달 손절만 이 프로그램이 필요합니다. 종가 손절과 익절 지정가는 매일 21시 점검만 돌면 됩니다. "
                        "켜 두는 동안 PC가 절전에 들어가지 않고, 장이 닫히면 스스로 끝납니다.")
        st.caption("켜기 — PowerShell에서 실행하고 창을 열어 두세요. 끄기 — 그 창에서 Ctrl+C.")
        st.code(f'cd "{C.home(ROOT)}"\n.venv\\Scripts\\python.exe scripts\\trader.py watch --telegram', language="powershell")
        st.markdown("#### 매일 21시 점검")
        st.markdown("이 PC의 예약 작업이 평일 21시에 돕니다. 그 시각에 PC가 꺼져 있으면 돌지 않고, 다음에 켜질 때 밀린 날을 이어서 판정합니다.")
        st.code("Get-ScheduledTaskInfo -TaskName StockScreener-DailyReview", language="powershell")
    with b:
        st.markdown("#### 토스증권 연결")
        ping = ss.get("desk.ping")
        if ping:
            (st.success if ping["ok"] else st.error)(md(f"{ping['at']} 확인: {ping['message']}"))
            if ping.get("report"):
                _report(ping["report"])
        elif s["mode"] == "paper":
            st.caption("페이퍼는 토스증권에 연결하지 않습니다. 점검하면 내부 시뮬레이션 상태만 봅니다.")
        st.button("연결 점검", key="desk.ping_btn", on_click=_ping, help="토큰·계좌·잔고·시세를 읽기만 합니다. 주문은 내지 않습니다.")
        for note in (s["broker"].get("caps") or {}).get("notes") or [] if s["mode"] != "paper" else []:
            st.caption(f"· {note}")
        if GUIDE.exists():
            with st.expander("키 발급부터 1주 시험까지 — 토스증권 연결 가이드"):
                st.caption("`docs/토스증권-연결-가이드.md`")
                st.markdown(GUIDE.read_text(encoding="utf-8").split("\n", 1)[1].replace("\n## ", "\n##### "))     # 문서 제목은 위 제목과 겹친다
        st.markdown("#### 모드 바꾸기")
        st.markdown(md(f"지금은 **{s['mode_label']}**입니다. 화면에는 전환 버튼이 없습니다. 모드는 `.env`에서 바꾸고 앱을 다시 시작합니다."))
        st.html('<table class="dk-orders"><thead><tr><th>모드</th><th>.env</th><th>무엇이 일어나나</th></tr></thead><tbody>'
                "<tr><td>🧪 페이퍼</td><td><code>TRADING_MODE=paper</code></td><td>가상으로만 체결됩니다. 장부 수량은 바뀌지 않습니다.</td></tr>"
                "<tr><td>🧷 모의투자</td><td><code>TRADING_MODE=mock</code></td><td>토스증권에는 모의 서버가 없어 쓸 수 없습니다. 페이퍼로 연습하세요.</td></tr>"
                "<tr><td>🔴 실전</td><td><code>TRADING_MODE=live</code><br><code>TRADING_LIVE_ACK=REAL-MONEY</code></td><td>실제 돈으로 주문됩니다. 규칙마다 자동 매도를 다시 승인해야 합니다.</td></tr>"
                "</tbody></table>")
        lim = s["limits"]
        st.caption(md(f"한도: 자동 주문 하루 {lim['max_auto_orders_per_day']}건 · 수동 매수 1건 {price('KR', lim['max_order_krw'])} / {price('US', lim['max_order_usd'])}"))
        st.caption(md(f"장부: {C.home(s['book_path'])}"))
    C.show_dialog({})
