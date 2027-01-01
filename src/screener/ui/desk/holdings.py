"""보유·출구 — 얼마에·언제 샀고, 지금 얼마고, 언제 팔 것인가.

끌기 ≠ 저장 ≠ 자동 매도. 차트와 입력칸은 초안(``desk.draft``)만 바꾸고, [변경 저장]이 장부에 쓰고,
자동 매도는 별도의 승인 창을 거친다. 초안에는 **사용자가 바꾼 항목만** 담는다 — 21시 점검이 손절가를
올려도(트레일링) 손대지 않은 항목은 저장된 값을 그대로 따라간다.
"""
from __future__ import annotations

from datetime import date
from typing import Optional

import streamlit as st

from screener import evidence
from screener.trading import rules as R
from screener.trading import service, ticks
from screener.ui.bracket_chart import bracket_chart

from . import common as C
from . import handoff
from .common import KIND_KO, chip, esc, md, money, pct, price, ss, tone

FIELDS = C.RULE_FIELDS
LEVEL = {"stop": "stop", "tp": "take_profit"}
BASIS = {"close": "종가 기준", "touch": "장중 도달"}
MODES = {"alert": "알림만", "auto": "자동 매도"}
REAL = '<div class="dk-real">🔴 실전 — 실제 계좌에서 팔립니다</div>'
NO_GUARANTEE = "손절가는 매도를 시작하는 가격이며 체결 가격을 보장하지 않습니다. 갭 하락이면 더 낮게 팔립니다."
# 서버 보호주문에는 헐값 매도를 막는 지정가 하한이 있다. 그래서 갭이 크면 '더 낮게'가 아니라 '그날은 안' 팔린다
NO_GUARANTEE_SERVER = ("손절가는 매도를 시작하는 가격이며 체결 가격을 보장하지 않습니다. 하한 지정가(약 5% 아래)를 두는 주문은 "
                       "그보다 크게 떨어져 시작하면 체결되지 않고, 다음 21시 점검이 이어받아 팝니다.")


# ---------------------------------------------------------------- 초안
def _snap(market: str, v) -> Optional[float]:
    return None if v is None else ticks.round_nearest(market, float(v))


def value(p: dict, field: str):
    d = ss.get("desk.draft", {}).get(p["key"], {})
    return d[field] if field in d else p[field]


def _put(p: dict, field: str, v) -> None:
    """초안에 한 항목을 적는다. 저장된 값과 같아지면 초안에서 뺀다."""
    if field in LEVEL.values():
        v = _snap(p["market"], v)
        same = v == _snap(p["market"], p[field])
    else:
        same = v == p[field]
    d = ss.setdefault("desk.draft", {}).setdefault(p["key"], {})
    if same:
        d.pop(field, None)
    else:
        d[field] = v
    if not d:
        ss["desk.draft"].pop(p["key"])
    ss.pop(f"desk.saveerr.{p['key']}", None)


def dirty(p: dict) -> bool:
    return any(f in ss.get("desk.draft", {}).get(p["key"], {}) for f in FIELDS)


def _discard(key: str) -> None:
    """[변경 취소]·저장 성공: 초안을 버리고 차트 선을 저장된 값으로 되돌린다."""
    ss.get("desk.draft", {}).pop(key, None)
    ss.pop(f"desk.saveerr.{key}", None)
    ss.pop(f"desk.tpkind.{key}", None)
    ss[f"desk.rev.{key}"] = ss.get(f"desk.rev.{key}", 0) + 1


def _whole(p: dict) -> int:
    """자동 매도가 팔 수 있는 수량. 소수점 부분은 증권사 앱에서만 팔린다."""
    return int(p["shares"])


def _tp_qty(p: dict, shares: Optional[int]) -> int:
    return _whole(p) if shares is None else min(int(shares), _whole(p))


def _passed(p: dict, kind: str, level) -> bool:
    """현재가가 이미 그 가격을 지났는가(손절가 아래 / 익절가 위). 그 가격에는 더 이상 팔릴 수 없다."""
    return level is not None and p["price"] is not None and (p["price"] <= level if kind == "stop" else p["price"] >= level)


def _outcome(p: dict, kind: str, level, tp_shares) -> Optional[float]:
    """그 규칙대로 팔렸을 때의 손익(평단 기준). 이미 지난 가격이면 지금 가격에 판 것으로 계산한다."""
    if level is None or not p["cost"]:
        return None
    at = p["price"] if _passed(p, kind, level) else level
    return (at - p["cost"]) * (_whole(p) if kind == "stop" else _tp_qty(p, tp_shares))


def _outcome_text(p: dict, kind: str, level, tp_shares) -> str:
    out = _outcome(p, kind, level, tp_shares)
    return "—" if out is None else money(p["market"], out, sign=True) + ("(지금 팔면)" if _passed(p, kind, level) else "")


def _qty_text(p: dict, shares: Optional[int]) -> str:
    return f"{_whole(p):,}주 전량" if _tp_qty(p, shares) >= _whole(p) else f"{int(shares):,}주"


def _changes(p: dict) -> list[tuple[str, str, str]]:
    """[(이름, 전, 후)] — 바뀐 것만."""
    m, new = p["market"], {f: value(p, f) for f in FIELDS}
    out: list[tuple[str, str, str]] = []
    for kind, lf in LEVEL.items():
        ko, bf = KIND_KO[kind], f"{'stop' if kind == 'stop' else 'tp'}_basis"
        a, b = p[lf], new[lf]
        qty_changed = kind == "tp" and _tp_qty(p, p["tp_shares"]) != _tp_qty(p, new["tp_shares"])
        if a != b:
            out.append((ko, "없음" if a is None else price(m, a), "없음" if b is None else price(m, b)))
        if qty_changed:
            out.append(("익절 수량", _qty_text(p, p["tp_shares"]), _qty_text(p, new["tp_shares"])))
        if (a != b or qty_changed) and p["cost"] and b is not None:
            out.append((f"{ko} 시", _outcome_text(p, kind, a, p["tp_shares"]), _outcome_text(p, kind, b, new["tp_shares"])))
        if p[bf] != new[bf]:
            out.append((f"{ko} 발동", BASIS[p[bf]], BASIS[new[bf]]))
    a, b = p["trail_atr_mult"], new["trail_atr_mult"]
    if a != b:
        out.append(("트레일링", f"{a:g}×ATR" if a else "끔", f"{b:g}×ATR" if b else "끔"))
    return out


def _touched(p: dict) -> list[str]:
    """초안이 바꾸는 규칙(재승인 대상 판단). 트레일링 배수는 승인 가격을 바꾸지 않는다."""
    d = ss.get("desk.draft", {}).get(p["key"], {})
    return [k for k, fs in (("stop", ("stop", "stop_basis")), ("tp", ("take_profit", "tp_basis", "tp_shares"))) if any(f in d for f in fs)]


# ---------------------------------------------------------------- 문장
def served(p: dict) -> bool:
    """장중 도달 규칙을 증권사 서버가 지켜 주는가(보호주문). 아니면 로컬 감시·지정가가 맡는다."""
    return bool((p.get("protection") or {}).get("supported"))


def rule_sentence(s: dict, p: dict, kind: str, auto: bool, level=None, basis=None, tp_shares=None) -> str:
    """"언제 팔 것인가" 한 문장. 승인 창·요약이 함께 쓴다."""
    lv, qty = price(p["market"], level), _qty_text(p, tp_shares if kind == "tp" else None)
    side = "이하" if kind == "stop" else "이상"
    if basis == "close":
        when, act = f"종가가 {lv} {side}로 끝나면".replace("이상로", "이상으로"), f"{C.exit_when(s, p['market'])[0]} {qty}을 매도합니다"
    elif kind == "stop":
        when, act = f"가격이 {lv} 이하로 내려오면", f"바로 {qty}을 매도합니다"
    else:
        when, act = f"가격이 {lv}에 닿으면", f"그 가격에 {qty}을 매도합니다"
    if not qty.endswith("전량"):
        act = act.replace("주을", "주를")
    return f"{when} {act if auto else '알림을 보냅니다. 파는 것은 직접 합니다'}"


def _need(s: dict, p: dict, kind: str, basis: str, auto: bool) -> tuple[str, str]:
    """(무엇을 하나, 그러려면 무엇이 돌고 있어야 하나)."""
    m, watching = p["market"], "지금은 켜져 있습니다" if s["watch"]["running"] else "지금은 꺼져 있습니다"
    word = "손절가 이하" if kind == "stop" else "익절가 이상"
    if basis == "close":
        when, need_watch = C.exit_when(s, m)
        act, req = f"종가가 {word}{'로' if kind == 'stop' else '으로'} 끝나면 {when + ' 매도합니다' if auto else '알립니다'}.", "매일 21시 점검이 돌아야 합니다."
        if auto and need_watch:
            req += f" 토스증권은 {'국내' if m == 'KR' else '미국'} 주식 예약 매도를 받지 않아, 장이 열릴 때 실시간 감시가 켜져 있어야 주문이 나갑니다({watching}). '장중 도달'을 권합니다."
        return act, req
    if served(p):
        if kind == "tp" and auto and p["armed"]["stop"] and _basis(p, "stop") == "touch":
            return "", f"손절과 함께 {C.server(s)}가 감시해 닿으면 그 가격에 팝니다."
        guard = f"{C.server(s)}가 감시해 닿으면 팝니다. PC가 꺼져 있어도 됩니다. 미국주식은 프리·애프터·데이마켓 체결에도 반응합니다(국내는 정규장만)."
        if s["mode"] == "paper":
            guard += " 지금은 페이퍼라 21시 점검이 일봉으로 흉내만 냅니다."
        return ("", guard) if auto else ("지금은 알림만 옵니다.", f"자동 매도를 켜면 {guard}")
    if not auto:
        return "가격이 닿으면 알립니다.", f"장중에 바로 알려면 실시간 감시가 켜져 있어야 하고({watching}), 아니면 21시 점검이 사후에 알립니다."
    if kind == "stop":
        return "가격이 닿는 즉시 매도합니다.", f"실시간 감시가 켜져 있을 때만 동작합니다. {watching}."
    return "익절가에 지정가 주문을 걸어 둡니다.", "매일 21시 점검이 돌아야 주문이 걸립니다."


def _no_guarantee(p: dict, basis: str) -> str:
    return NO_GUARANTEE_SERVER if served(p) and basis == "touch" else NO_GUARANTEE


# ---------------------------------------------------------------- 상태 칩
FOREIGN = "토스 앱에서 건 조건주문이 있습니다 — 둘 다 발동하면 두 번 팔릴 수 있습니다"


def _basis(p: dict, kind: str) -> str:
    return p["stop_basis" if kind == "stop" else "tp_basis"]


def rule_chip(s: dict, p: dict, kind: str) -> Optional[tuple[str, str, str]]:
    """(문구, 색, 설명). '재승인 필요'나 '서버에 안 걸림'을 자동으로 보이게 하지 않는다."""
    r, guard = p["rule_state"][kind], p.get("protection") or {}
    code, why = r["status"], r["detail"]
    if code == "none":
        return None
    if code == "error":
        return "오류", "red", why
    if code == "working":
        return "주문 나감", "blue", why
    if guard.get("status") == "fired" and any(o.get("leg") == kind for o in guard["orders"]):
        return "발동 · 미체결", "blue", guard["detail"]
    if code == "triggered":
        return "발동 · 보류", "red", why
    if code == "done":
        return "매도 완료", "gray", why
    if _passed(p, kind, p[LEVEL[kind]]):        # 가장 급한 상태: 정해 둔 가격이 더 이상 아무것도 해 주지 못한다
        name, color = ("손절가 아래", "red") if kind == "stop" else ("익절가 도달", "amber")
        if p["armed"][kind]:
            return f"{name} · 점검 대기", color, "자동 매도가 켜져 있어 다음 점검이 판정합니다"
        return (f"{name} — 다시 정하세요" if kind == "stop" else name), color, "알림만이라 팔리지 않았습니다"
    if served(p) and p["armed"][kind] and _basis(p, kind) == "touch":
        odd = {"paused": ("앱에서 일시중지 · 안 지켜짐", "red"), "app": ("앱에서 바뀐 값으로 감시", "amber"), "old": ("서버 확인 필요", "amber")}.get(C.guard_trouble(p))
        if odd:
            return (*odd, guard["detail"])
        return {"watching": (f"자동 켜짐 · {C.server(s)} 감시", "green", guard["detail"]),
                "fired": (f"자동 켜짐 · {C.server(s)} 감시", "green", guard["detail"]),
                "error": ("정지 중 · 안 걸림", "amber", guard["detail"]) if s["kill"]["on"] else ("서버에 안 걸림", "red", guard["detail"]),
                "foreign": ("앱 조건주문과 겹침", "amber", FOREIGN)}.get(
            guard["status"], ("서버에 아직 안 걸림", "amber", "승인됐지만 서버 보호주문이 없습니다"))
    if code == "resting":
        return "지정가 걸림", "blue", why
    if p["armed"][kind]:
        return "자동 켜짐", "green", why
    if code in ("unarmed", "suspended"):
        return "재승인 필요", "amber", why
    if r.get("breached"):
        return "기준 넘음", "red", "알림만 모드라 매도하지 않았습니다"
    return "알림만", "gray", why


def _chips(s: dict, p: dict, mismatch: dict) -> str:
    out: list[str] = []
    by: dict[tuple, list[str]] = {}
    for k in LEVEL:                         # 손절·익절의 상태가 같으면 한 칩으로 묶는다
        c = rule_chip(s, p, k)
        if c:
            by.setdefault(c, []).append(KIND_KO[k])
    out += [chip(c[0] if c[0].startswith(("손절가", "익절가")) else f"{'·'.join(kinds)} {c[0]}", c[1], c[2]) for c, kinds in by.items()]
    if p["key"] in mismatch:
        out.insert(0, chip("잔고 불일치", "red", mismatch[p["key"]]))
    if p["stop"] is None:
        out.append(chip("손절을 정하세요", "amber"))
    if any("시세 범위 밖" in w for w in p["warnings"]):
        out.insert(0, chip("분할·병합 확인", "red", "손절가·익절가가 최근 2년 시세 범위 밖입니다"))
    if p["key"] in ss.get("desk.recheck", set()):
        out.append(chip("수량 바뀜 · 규칙 확인", "amber"))
    if dirty(p):
        out.append(chip("저장 안 됨", "line", "이 종목에 저장하지 않은 변경이 있습니다"))
    return "".join(out)


def _urgency(p: dict, mismatch: dict) -> tuple:
    """손을 봐야 하는 순서: 이미 손절가 아래 → 오류·불일치·익절가 도달 → 손절 미설정 → 손절까지 가까운 순."""
    bad = {p["rule_state"][k]["status"] for k in ("stop", "tp")} & {"error", "suspended", "triggered", "working"}
    guard = (p.get("protection") or {}).get("status") in ("error", "foreign", "fired")
    trouble = bool(bad) or guard or p["key"] in mismatch or p["price"] is None or any("시세 범위 밖" in w for w in p["warnings"])
    over = {k for k in LEVEL if _passed(p, k, p[LEVEL[k]]) and p["rule_state"][k]["status"] not in ("working", "done")}
    d = p["stop_dist_pct"]
    return (0 if "stop" in over else 1 if trouble or over else 2 if p["stop"] is None else 3, 1e9 if d is None else d, p["name"])


# ---------------------------------------------------------------- 목록
def _tiles(pf: dict) -> None:
    t, fx = pf["totals"], pf["fx"]
    pnl_pct = t["pnl_usd"] / t["cost_usd"] * 100 if t["cost_usd"] else None
    heat, cap = t["heat_pct"], t["heat_cap_pct"]
    over = heat is not None and heat > cap
    cash = [money("US", t["cash_usd"])] + ([money("KR", t["cash_krw"])] if t["cash_krw"] else [])
    st.html(
        '<div class="dk-tiles">'
        f'<div><span>총자산</span><b>{money("US", t["account_usd"])}</b><small>약 {t["account_usd"] * fx / 1e4:,.0f}만원 · 환율 {fx:,.0f}</small></div>'
        f'<div><span>평가손익</span><b class="{tone(t["pnl_usd"])}">{money("US", t["pnl_usd"], sign=True)} ({pct(pnl_pct)})</b>'
        f'<small>보유 평가액 {money("US", t["value_usd"])}</small></div>'
        f'<div title="{esc(evidence.HEAT_NOTE)}"><span>계좌 히트 (한도 {cap:g}%)</span><b class="{"dk-err" if over else ""}">{pct(heat, sign=False)}{" ⚠" if over else ""}</b>'
        f'<small>잃을 수 있는 돈 {money("US", t["open_risk_usd"])}</small></div>'
        f'<div><span>현금</span><b>{money("US", t["cash_usd"] + t["cash_krw"] / fx)}</b><small>{" + ".join(cash)}</small></div>'
        "</div>")


def _level_text(p: dict, kind: str) -> str:
    lv, ko = p[LEVEL[kind]], KIND_KO[kind]
    if lv is None:
        return "<span class='dk-warn'>⚠ 손절 없음</span>" if kind == "stop" else "<span class='dk-mute'>익절 없음</span>"
    far = (lv / p["price"] - 1) * 100 if p["price"] else None
    tint = "dk-err" if _passed(p, kind, lv) else "dk-warn" if kind == "stop" and far is not None and far > -3 else ""
    qty = f" · {p['tp_shares']}주" if kind == "tp" and p["tp_shares"] and p["tp_shares"] < p["shares"] else ""
    return f"<span class='{tint}'>{ko} {price(p['market'], lv)}" + (f" ({pct(far)})" if far is not None else "") + f"{qty}</span>"


def _row(s: dict, p: dict, selected: bool, mismatch: dict) -> str:
    """목록 한 칸: 이름·손익 / 언제·얼마에 → 지금 / 손절·익절 / 상태. 나머지는 오른쪽 상세에 있다."""
    m, note = p["market"], p["price_note"]
    bought = f"{C.day(p['buy_date'])} · " if C.held_days(p["buy_date"]) is not None else ""
    if note.startswith("장중"):                 # 평소 상태라 경고색을 쓰지 않는다
        when = f'<small title="{esc(note)}">장중</small>'
    else:
        when = f'<small class="dk-warn" title="{esc(note)}">{esc(note[:26])}</small>' if note else ""
    gain, amount = ((f"<b class='{tone(p['pnl'])}'>{pct(p['pnl_pct'])}</b>", f"<span class='{tone(p['pnl'])}'>{money(m, p['pnl'], sign=True)}</span>")
                    if p["pnl"] is not None else ("—", ""))
    return (f'<div class="dk-row{" dk-sel" if selected else ""}">'
            f'<div class="c-name"><b>{esc(p["name"])}</b> <small>{esc(p["ticker"])} · {C.shares_text(p["shares"])}</small></div><div class="c-pnl">{gain}</div>'
            f'<div class="c-now">{bought}{price(m, p["cost"])} → <b>{price(m, p["price"])}</b> {when}</div><div class="c-pnl">{amount}</div>'
            f'<div class="c-lv">{_level_text(p, "stop")} · {_level_text(p, "tp")}</div>'
            f'<div class="c-state">{_chips(s, p, mismatch)}</div></div>')


def _select(key: str) -> None:
    ss["desk.sel"] = ss["desk.reveal"] = key


def _list(s: dict, rows: list[dict], sel: str, mismatch: dict) -> None:
    # 줄마다 종목 키를 가진 버튼이라, 목록이 바뀌어도 엉뚱한 줄이 선택되지 않는다(표의 위치 선택을 쓰지 않는 이유)
    with st.container(key="desk_list", gap=None):
        for p in rows:
            with st.container(key=f"desk_row_{C.slug(p['key'])}", gap=None):
                st.html(_row(s, p, p["key"] == sel, mismatch))
                st.button(f"{p['name']} 선택", key=f"desk.pick.{p['key']}", on_click=_select, args=(p["key"],))


# ---------------------------------------------------------------- 맨 위 알림
def _alerts(s: dict, pf: dict, sync: dict) -> None:
    names = {p["key"]: p["name"] for p in pf["positions"]}
    for o in service.orders(open_only=True):
        nm = o["name"] or names.get(f"{o['market']}:{o['ticker']}") or o["ticker"]
        if o["status"] == "unknown":
            st.error(md(f"**{nm} 주문이 접수됐는지 확인하지 못했습니다.** 다시 보내지 말고 증권사 앱에서 확인하세요. "
                        f"({C.stamp(o['at'])} {'매도' if o['side'] == 'sell' else '매수'} {o['qty']}주)"))
        elif o["auto"] and o["kind"] in LEVEL and not o["resting"]:      # 보호주문·익절 지정가는 평소 상태라 알림이 아니다
            st.warning(md(f"**{nm}** {o['reason'] or KIND_KO.get(o['kind'], '') + ' 발동'}. {o['qty']}주 매도 예정입니다({C.order_when(o)}). 주문 페이지에서 확인하거나 취소할 수 있습니다."))
    idle, odd = [], []                      # 승인됐지만 서버에 걸려 있지 않은 종목 / 걸려 있지만 이 화면과 다른 종목
    for p in pf["positions"]:
        for k in ("stop", "tp"):
            r = p["rule_state"][k]
            if r["status"] == "triggered":
                st.error(md(f"**{p['name']}** {r['reason'] or KIND_KO[k] + ' 발동'} — 아직 주문이 나가지 않았습니다: {r['detail']}"))
            elif r["status"] == "error":
                st.error(md(f"**{p['name']} {KIND_KO[k]} 자동 매도가 멈췄습니다:** {r['detail']}"))
        guard = p.get("protection") or {}
        if guard.get("status") == "fired":
            st.warning(md(f"**{p['name']}** {guard['detail']}입니다. 체결되지 않으면 다음 점검이 취소하고 다시 팝니다."))
        elif guard.get("status") == "foreign":
            st.warning(md(f"**{p['name']}** {FOREIGN}. 토스 앱에서 그 주문을 취소하거나 이 종목의 자동 매도를 끄세요."))
        elif C.unguarded(p):
            idle.append(p)
        elif C.guard_trouble(p):
            odd.append(p)
    for p in odd:
        with st.container(horizontal=True, vertical_alignment="center"):
            st.error(md(f"**{p['name']} 서버 보호주문이 이 화면과 다릅니다:** {p['protection']['detail']}"))
            st.button("이 화면대로 다시 걸기", key=f"desk.reguard.{p['key']}", on_click=_guard_now, args=([p["key"]],))
    if idle:
        _idle_guards(s, idle)
    diffs = sync.get("diffs") or []
    if diffs:
        txt = ", ".join(_diff_text(d, names) for d in diffs[:4]) + (f" 외 {len(diffs) - 4}건" if len(diffs) > 4 else "")
        with st.container(horizontal=True, vertical_alignment="center"):
            st.warning(md(f"증권사 잔고와 다름: {txt}"))
            st.button("비교하고 맞추기", key="desk.sync_open", on_click=C.open_dialog, args=("sync",))
    elif not sync.get("ok") and not s["config_errors"]:
        st.warning(md("증권사 잔고를 확인하지 못했습니다: " + "; ".join(sync.get("errors") or [])))
    for w in pf["warnings"]:
        st.warning(md(w))


def _idle_guards(s: dict, ps: list[dict]) -> None:
    if s["kill"]["on"]:
        st.warning(md(f"정지 중이라 {C.server(s)}에 걸지 않은 규칙: **{', '.join(p['name'] for p in ps)}**. 정지를 해제하면 바로 겁니다."))
        return
    rows = "\n".join(f"- **{p['name']}**: {_guard_reason(p)}" for p in ps)
    with st.container(horizontal=True, vertical_alignment="center"):
        st.error(md(f"**승인했지만 {C.server(s)}에 걸려 있지 않은 규칙이 있습니다. 지금은 장중에 자동으로 팔리지 않습니다.**\n{rows}"))
        st.button("지금 걸기", key="desk.guard_now", on_click=_guard_now, args=([p["key"] for p in ps],))


def _guard_reason(p: dict) -> str:
    """정지를 푼 뒤에는 '킬 스위치가 켜져 있습니다'라는 옛 사유가 남아 있다."""
    d = p["protection"]["detail"]
    return "정지를 푼 뒤 아직 걸지 않았습니다" if "킬 스위치" in d else d


def _guard_now(keys: list[str]) -> None:
    done, bad = C.register_guards([p for key in keys if (p := C.position(key))])
    if done:
        C.flash("success", f"보호주문을 걸었습니다: {', '.join(done)}")
    if bad:
        C.flash("error", f"걸지 못했습니다: {', '.join(bad)}")


def _sell_ticket(key: str, kind: Optional[str] = None) -> None:
    p = C.position(key)
    if p:
        qty = _tp_qty(p, p["tp_shares"]) if kind == "tp" else _whole(p)
        handoff.new_ticket(side="sell", market=p["market"], ticker=p["ticker"], name=p["name"], qty=qty)
        C.goto("orders")


# ---------------------------------------------------------------- 저장
def _modes(p: dict, arming=()) -> dict:
    """저장할 방식. 실제로 승인돼 있거나 지금 승인하는 규칙만 auto다."""
    return {k: "auto" if (k in arming or p["armed"][k]) and value(p, LEVEL[k]) is not None else "alert" for k in LEVEL}


def _final(p: dict) -> dict:
    """저장할 규칙 값. 손으로 고친 장부의 범위 밖 값은 화면에 보이는 대로 정리한다(익절 수량 ≥ 보유 = 전량)."""
    v = {f: value(p, f) for f in FIELDS}
    if v["tp_shares"] is not None and int(v["tp_shares"]) >= _whole(p):
        v["tp_shares"] = None
    if v["trail_atr_mult"] is not None:
        v["trail_atr_mult"] = _mult(v["trail_atr_mult"])
    return v


def _mult(v) -> float:
    return min(20.0, max(0.5, float(v)))


def _shown(p: dict) -> dict:
    """확인 창이 보여 준 내용. 누르는 순간의 내용과 다르면(점검이 손절가를 올렸거나 수량이 바뀌었으면) 다시 묻는다."""
    return {**_final(p), "shares": p["shares"], "armed": dict(p["armed"])}


def _ask(kind: str, p: dict, **data) -> None:
    C.open_dialog(kind, key=p["key"], shown=_shown(p), **data)


def _confirmed(dlg_id: str) -> Optional[tuple[dict, dict]]:
    """확인 버튼을 처리해도 되면 (창, 종목)을 한 번만 돌려준다. 실전은 동의 체크가 있어야 한다."""
    d = C.peek(dlg_id)
    if d is None or (d.get("ask_live", True) and service.status().get("mode") == "live" and not C.agreed(dlg_id)):
        return None
    C.take(dlg_id)
    p = C.position(d["key"])
    if p is None:
        C.flash("error", "장부에서 종목을 찾을 수 없습니다. 그 사이 삭제됐는지 확인하세요.")
        return None
    if _shown(p) != d["shown"]:
        C.open_dialog(**{k: v for k, v in d.items() if k not in ("id", "at")} | {"shown": _shown(p), "moved": True})
        return None
    return d, p


def _moved_note(d: dict) -> None:
    if d.get("moved"):
        st.warning("그 사이 장부가 바뀌어 내용을 새로 고쳤습니다. 다시 확인하세요.")


def _commit(p: dict, arming=(), immediate: bool = False, live: bool = False) -> None:
    """장부에 쓴다. 확인이 더 필요하면 그 창을 열고, 실패하면 초안을 남긴다."""
    key, modes = p["key"], _modes(p, arming)
    r = service.save_bracket(key, **_final(p), stop_mode=modes["stop"], tp_mode=modes["tp"], confirm_immediate=immediate, confirm_live=live)
    if r.get("needs_confirm"):
        _ask("now", p, arming=list(arming), live=live, warnings=r["warnings"])
        return
    if r.get("changed"):                    # 저장하려는 사이 체결됐다: 사용자가 본 수량이 아니므로 승인하지 않는다(초안은 남는다)
        C.flash("warning", "### 방금 체결이 확인됐습니다. 아직 저장하지 않았습니다\n" + "; ".join(r["errors"]), "detail")
        return
    if not r["ok"]:
        ss[f"desk.saveerr.{key}"] = r["errors"]
        return
    _discard(key)
    ss.get("desk.recheck", set()).discard(key)
    ss.pop(f"desk.unlock.{key}", None)
    guard = r.get("protection") or {}
    if guard.get("status") == "error" and service.status()["kill"]["on"]:
        C.flash("warning", f"{p['name']} 규칙을 저장했습니다. **전체 정지 중이라 아직 서버에 걸지 않았습니다.** 정지를 해제하면 바로 겁니다.", "detail")
        return
    if guard.get("status") == "error" and guard.get("orders"):         # 이전 조건이 남아 있다: 무방비는 아니지만 새 가격도 아니다
        C.flash("error", f"### 가격은 저장됐지만 서버에는 반영되지 않았습니다\n{guard['detail']}", "detail")
        return
    if guard.get("status") == "error":      # 저장됐다는 말로 끝내면 보호받는다고 오해한다
        C.flash("error", f"### 가격은 저장됐지만 서버에 걸리지 않았습니다: {guard['detail']}\n지금은 이 종목이 장중에 자동으로 팔리지 않습니다.", "detail")
        return
    if guard.get("status") == "foreign":
        C.flash("warning", FOREIGN, "detail")
    if not arming:
        C.flash("success", f"{p['name']} 규칙을 저장했습니다. " + ("" if any(p["armed"].values()) else "지금은 알림만 옵니다. 자동으로 팔려면 방식에서 자동 매도를 고르세요."), "detail")
        return
    fresh = C.position(key)             # 정말 켜졌는지 다시 읽어 확인한 뒤에만 성공이라고 말한다
    off = [k for k in arming if not (fresh and fresh["armed"][k])]
    if off:
        why = "; ".join(fresh["rule_state"][k]["detail"] for k in off) if fresh else "보유를 다시 읽지 못했습니다"
        C.flash("error", f"{p['name']} 가격은 저장했지만 {'·'.join(KIND_KO[k] for k in off)} 자동 매도가 켜지지 않았습니다: {why}", "detail")
    else:
        C.flash("success", f"{p['name']} {'·'.join(KIND_KO[k] for k in arming)} 자동 매도를 켰습니다. " + " ".join(r.get("notes") or []), "detail")
        if C.unguarded(fresh):
            C.flash("error", f"승인은 됐지만 서버에 아직 걸리지 않았습니다: {fresh['protection']['detail']}", "detail")


def _on_save(key: str) -> None:
    p = C.position(key)
    if p is None or not dirty(p):
        return
    if p["stop"] is not None and value(p, "stop") is None:
        _ask("nostop", p, ask_live=False)
        return
    again = [k for k in _touched(p) if p["armed"][k] and value(p, LEVEL[k]) is not None]
    if again:
        _ask("arm", p, kinds=again, again=True)
        return
    _commit(p)


@C.user_change
def _on_mode(key: str, kind: str) -> None:
    """방식을 바꾸는 순간 저장되지 않는다. 켜기는 승인 창, 끄기는 확인 창을 거친다."""
    p, want = C.position(key), ss.get(f"desk.mode.{kind}.{key}")
    if p is None or C.asking(kind="arm" if want == "auto" else "disarm", key=key, rule=kind):
        return
    if want == "auto" and not p["armed"][kind]:
        if value(p, LEVEL[kind]) is None:
            ss[f"desk.saveerr.{key}"] = [f"{KIND_KO[kind]}가를 먼저 정하세요."]
        else:       # 이미 켜진 다른 규칙의 가격도 고치던 중이면 그것도 함께 승인받는다
            also = [k for k in _touched(p) if k != kind and p["armed"][k] and value(p, LEVEL[k]) is not None]
            _ask("arm", p, kinds=[kind] + also, again=False, rule=kind)
    elif want == "alert" and p["armed"][kind]:
        C.open_dialog("disarm", key=key, rule=kind)


# ---- 자동 매도 승인
def _arm_ok(dlg_id: str) -> None:
    got = _confirmed(dlg_id)
    if got:
        _commit(got[1], arming=got[0]["kinds"], live=C.agreed(dlg_id))


def _arm_body(d: dict) -> None:
    p, s = C.position(d["key"]), service.status()
    if p is None:
        st.error("장부에서 종목을 찾을 수 없습니다.")
        return
    live = s["mode"] == "live"
    if live:
        st.html(REAL)
    _moved_note(d)
    v = _final(p)
    for k in d["kinds"]:
        basis = v["stop_basis" if k == "stop" else "tp_basis"]
        st.markdown(md(f"**{KIND_KO[k]}** — {rule_sentence(s, p, k, True, v[LEVEL[k]], basis, v['tp_shares'])}."))
        out = _outcome(p, k, v[LEVEL[k]], v["tp_shares"])
        head = "지금 팔면" if _passed(p, k, v[LEVEL[k]]) else "그 가격에 팔리면"
        st.caption(md((f"{head} {money(p['market'], out, sign=True)}. " if out is not None else "") + _need(s, p, k, basis, True)[1]))
    if "stop" in d["kinds"]:
        st.caption(_no_guarantee(p, v["stop_basis"]))
    st.markdown("이후에는 묻지 않고 주문합니다. 가격을 바꾸면 다시 승인해야 합니다.")
    rest = [f"{n} {a} → {b}" for n, a, b in _changes(p)]
    if rest:
        st.info(md("함께 저장되는 변경: " + " · ".join(rest)))
    if d.get("again"):
        st.caption("승인할 때까지는 이전 가격의 규칙이 계속 동작합니다.")
    if s["kill"]["on"]:
        st.warning("전체 정지 중입니다. 승인은 저장되지만 정지를 해제할 때까지 주문도 보호주문도 나가지 않습니다.")
    _lower_note(p)
    ok = C.consent(d, "실제 계좌에서 자동으로 매도되는 것에 동의합니다") if live else True
    C.buttons(d, "취소", "새 가격으로 자동 매도 켜기" if d.get("again") else "자동 매도 켜기", _arm_ok, disabled=not ok)


def _lower_note(p: dict) -> None:
    """손절을 내리면 손실이 커진다는 한 줄. 막지는 않는다."""
    a, b = p["stop"], value(p, "stop")
    if a is not None and b is not None and b < a and p["cost"]:
        st.warning(md(f"손절을 낮추면 손실이 커집니다: 손절 시 {_outcome_text(p, 'stop', a, None)} → {_outcome_text(p, 'stop', b, None)}"))


# ---- 즉시 발동 경고
def _now_ok(dlg_id: str) -> None:
    got = _confirmed(dlg_id)
    if got:
        _commit(got[1], arming=got[0]["arming"], immediate=True, live=got[0]["live"])


def _now_body(d: dict) -> None:
    p, arming = C.position(d["key"]), d["arming"]
    if p is None:
        st.error("장부에서 종목을 찾을 수 없습니다.")
        return
    auto = bool(arming) or any(p["armed"][k] for k in _touched(p))
    at_once = served(p) and any(value(p, f"{k}_basis") == "touch" for k in arming)
    if auto and service.status().get("mode") == "live":
        st.html(REAL)
    _moved_note(d)
    for w in d["warnings"]:
        st.warning(md(w))
    st.markdown("**기준을 이미 넘은 상태라 켜는 즉시 매도 주문이 나갑니다.** 장이 닫혀 있으면 다음 장에 나갑니다." if at_once else
                "**기준을 이미 넘은 상태라 다음 점검에서 바로 매도됩니다.**" if auto else
                "기준을 이미 넘은 상태입니다. 알림만 모드라 매도하지 않고, 다음 점검에서 알림이 옵니다.")
    ok = True
    if service.status().get("mode") == "live":
        ok = C.consent(d, "바로 매도될 수 있음을 확인했습니다" if auto else "두 가격을 확인했습니다")
    C.buttons(d, "가격 고치기", "지금 매도되어도 켜기" if auto else "그래도 저장", _now_ok, disabled=not ok, prefer_cancel=True)


# ---- 손절 삭제 / 자동 끄기
def _nostop_ok(dlg_id: str) -> None:
    got = _confirmed(dlg_id)
    if got:
        p = got[1]
        again = [k for k in _touched(p) if k == "tp" and p["armed"]["tp"] and value(p, "take_profit") is not None]
        if again:
            _ask("arm", p, kinds=again, again=True)
        else:
            _commit(p)


def _nostop_body(d: dict) -> None:
    p = C.position(d["key"])
    _moved_note(d)
    st.markdown(md(f"**{p['name']}**은(는) 손절 없이 보유하게 됩니다. 계좌 히트에는 평가액 전부가 위험으로 잡힙니다." if p else ""))
    if p and p["armed"]["stop"]:
        st.warning("지금 켜져 있는 자동 손절도 함께 꺼집니다.")
    C.buttons(d, "손절 유지", "손절 없이 보유", _nostop_ok, prefer_cancel=True)


def _disarm_ok(dlg_id: str) -> None:
    d = C.take(dlg_id)
    if d:
        r = service.disarm_rule(d["key"], d["rule"])
        ko = KIND_KO[d["rule"]]
        C.flash(*(("info", f"자동 {ko}을 껐습니다. 이제 기준을 넘으면 알림만 옵니다.") if r["ok"] else ("error", "; ".join(r["errors"]))), "detail")
        if r["ok"] and (r.get("protection") or {}).get("status") == "error":
            C.flash("error", f"자동 매도는 껐지만 서버의 보호주문을 확인하지 못했습니다: {r['protection']['detail']} 토스 앱에서 조건주문이 남아 있는지 보세요.", "detail")


def _disarm_body(d: dict) -> None:
    p, ko = C.position(d["key"]), KIND_KO[d["rule"]]
    st.markdown(md(f"끄면 {p['name'] if p else ''}이(가) 기준을 넘어도 **알림만** 옵니다. 파는 것은 직접 해야 합니다. "
                   "걸려 있던 자동 주문은 취소합니다."))
    C.buttons(d, "계속 켜 두기", f"자동 {ko} 끄기", _disarm_ok, prefer_cancel=True)


# ---------------------------------------------------------------- 보유 입력·수정
def _form(d: dict, p: Optional[dict]) -> None:
    """직접 입력(p=None)과 수정이 함께 쓰는 칸."""
    i, create = d["id"], p is None
    k = lambda n: f"desk.f.{n}.{i}"          # noqa: E731
    if create:
        a, b = st.columns([1, 2])
        market = a.radio("시장", ["US", "KR"], key=k("market"), horizontal=True, format_func={"US": "미국", "KR": "국내"}.get)
        typed = b.text_input("티커(국내는 종목명도 됩니다)", key=k("ticker"), placeholder="예: AAPL / 005930 / 삼성전자") or ""
        hit = service.find_ticker(market, typed)
        ticker = hit["ticker"] if hit["ok"] else ""
        if typed.strip() and not hit["ok"]:
            st.warning(md("; ".join(hit["errors"])))
        found = C.lookup(market, ticker) if ticker else None
        if found and found.get("ok"):
            if ss.get(k("seen")) != found["key"]:           # 종목이 바뀌면 이름을 새로 채운다
                ss[k("seen")], ss[k("name")] = found["key"], found["name"]
            st.success(md(f"{found['name']} · 현재가 {price(market, found['price'])} ({C.day(found['price_date'])})"))
        elif found:
            st.warning(md(f"시세를 찾지 못했습니다({'; '.join(found['errors'])}). 시장과 티커를 확인하세요. 저장은 할 수 있지만 손절이 동작하지 않습니다."))
    else:
        market = p["market"]
        if k("shares") not in ss:
            ss[k("shares")], ss[k("cost")] = p["shares"], float(p["cost"]) if p["cost"] else None
            ss[k("name")], ss[k("thesis")] = p["name"], p["thesis"] or ""
            ss[k("date")] = date.fromisoformat(p["buy_date"]) if C.held_days(p["buy_date"]) is not None else None
    writable = create or service.status().get("book_writable_shares", False)
    a, b, c = st.columns(3)
    kr, note = market == "KR", None if writable else "실전·모의는 [증권사에서 가져오기]로 수량을 맞춥니다"
    if kr:
        if ss.get(k("shares")) is not None:
            ss[k("shares")] = int(ss[k("shares")])
        a.number_input("수량", min_value=0, step=1, value=None, key=k("shares"), disabled=not writable, help=note)
    else:                           # 미국 주식은 소수점 보유가 있다
        if ss.get(k("shares")) is not None:
            ss[k("shares")] = float(ss[k("shares")])
        a.number_input("수량(소수점 가능)", min_value=0.0, step=1.0, value=None, format="%.6g", key=k("shares"), disabled=not writable, help=note)
    b.number_input("평단" + ("(원)" if kr else "($)"), min_value=0.0, value=None, step=100.0 if kr else 0.01, format="%.0f" if kr else "%.4f", key=k("cost"))
    c.date_input("매수일(모르면 비움)", value=None, key=k("date"), format="YYYY-MM-DD", min_value=date(1990, 1, 1), max_value=C.now().astimezone(C.KST).date())
    st.text_input("종목명", key=k("name"))
    st.text_input("메모 — 왜 샀나(선택)", key=k("thesis"))
    for e in d.get("errors") or []:
        st.error(md(e))


def _form_ok(dlg_id: str) -> None:
    d = C.peek(dlg_id)
    if d is None:
        return
    g = lambda n: ss.get(f"desk.f.{n}.{dlg_id}")          # noqa: E731
    create = d["kind"] == "add"
    if create:
        hit = service.find_ticker(g("market"), g("ticker") or "")
        if not hit["ok"]:
            d["errors"] = hit["errors"]
            return
        market, ticker = g("market"), hit["ticker"]
    else:
        market, ticker = d["key"].split(":", 1)
    payload = {"market": market, "ticker": ticker, "cost": g("cost"), "buy_date": g("date"), "name": g("name"), "thesis": g("thesis")}
    if create or service.status().get("book_writable_shares"):
        payload["shares"] = g("shares")
    r = service.save_holding(payload, create=create)
    if not r["ok"]:
        d["errors"] = r["errors"]           # 창을 닫지 않고 입력을 남긴다
        return
    C.close_dialog()
    for w in r.get("warnings") or []:
        C.flash("warning", w)
    if not create:
        C.flash("success", "보유 정보를 고쳤습니다.")
        return
    ss["desk.sel"] = r["key"]
    p, sug = C.position(r["key"]), service.suggest_bracket(r["key"])
    if p and sug.get("stop_2_5atr"):        # 제안일 뿐이다: 초안에만 넣고 저장하지 않는다
        _put(p, "stop", sug["stop_2_5atr"])
        C.flash("info", f"{p['name']}을(를) 추가했습니다. **손절을 먼저 정하세요.** 2.5×ATR인 {price(market, sug['stop_2_5atr'])}을 제안해 두었습니다(아직 저장 안 됨).")
    else:
        C.flash("info", "추가했습니다. **손절을 먼저 정하세요.**")


def _add_body(d: dict) -> None:
    _form(d, None)
    C.buttons(d, "취소", "저장", _form_ok)


def _edit_body(d: dict) -> None:
    p = C.position(d["key"])
    if p is None:
        st.error("장부에서 종목을 찾을 수 없습니다.")
        return
    _form(d, p)
    C.buttons(d, "취소", "저장", _form_ok)
    st.button("장부에서 삭제…", key=f"desk.del.{d['id']}", type="tertiary", on_click=C.open_dialog, args=("remove",), kwargs={"key": d["key"]})


def _remove_ok(dlg_id: str) -> None:
    d = C.take(dlg_id)
    if d:
        r = service.delete_holding(d["key"])
        if r["ok"]:
            _discard(d["key"])
        C.flash(*(("success", "장부에서 삭제했습니다.") if r["ok"] else ("error", "삭제하지 못했습니다: " + "; ".join(r["errors"]))))


def _remove_body(d: dict) -> None:
    p = C.position(d["key"])
    st.markdown(md(f"**{p['name']} {C.shares_text(p['shares'])}**를 장부에서 지웁니다. 손절·익절 규칙도 함께 사라집니다. 주식을 파는 것이 아니라 기록만 지웁니다." if p else ""))
    C.buttons(d, "취소", "장부에서 삭제", _remove_ok, prefer_cancel=True)


# ---------------------------------------------------------------- 증권사 동기화
def _ratio(factor: Optional[float]) -> str:
    """1주가 factor주가 됐다 → '8:1 분할' / '1:10 병합'"""
    if not factor:
        return "분할·병합"
    n = lambda v: f"{round(v)}" if abs(v / round(v) - 1) < 0.02 else f"{v:.3g}"          # noqa: E731
    return f"{n(factor)}:1 분할" if factor > 1 else f"1:{n(1 / factor)} 병합"


def _diff_text(d: dict, names: dict) -> str:
    b, r = d["book"] or {}, d["broker"] or {}
    nm = b.get("name") or r.get("name") or names.get(d["key"]) or d["key"].split(":", 1)[1]
    m = d["key"][:2]
    return {"new": f"{nm} 장부에 없음, 증권사 {r.get('shares')}주", "closed": f"{nm} 장부 {b.get('shares')}주, 증권사에 없음",
            "qty": f"{nm} 장부 {b.get('shares')}주, 증권사 {r.get('shares')}주",
            "split": f"{nm} {_ratio(d.get('factor'))} 장부 {b.get('shares')}주, 증권사 {r.get('shares')}주",
            "cost": f"{nm} 평단 {price(m, b.get('cost'))} → {price(m, r.get('cost'))}"}[d["kind"]]


def _sync_ok(dlg_id: str) -> None:
    d = C.take(dlg_id)
    if not d:
        return
    keys = [x["key"] for x in d.get("diffs", []) if ss.get(f"desk.sync.{x['key']}.{dlg_id}")]      # 사용자가 고른 것만
    r = service.sync_apply(keys)
    done = r.get("applied") or []
    ss.setdefault("desk.recheck", set()).update(x["key"] for x in done if x["kind"] in ("qty", "new", "split") or x.get("doubt"))
    if done:
        C.flash("success", f"증권사 잔고 {len(done)}건을 장부에 반영했습니다. 수량이 바뀐 종목은 손절·익절 규칙을 다시 확인하세요.")
    if not r["ok"]:
        C.flash("error", ("일부만 반영했습니다: " if done else "반영하지 못했습니다: ") + "; ".join(r["errors"]))


def _sync_body(d: dict) -> None:
    r = C.sync()
    if not r.get("ok"):
        st.error(md("; ".join(r["errors"])))
    d["diffs"] = r.get("diffs") or []
    for w in r.get("warnings") or []:           # 잔고가 통째로 비어 온 경우 등: 가장 크게
        st.error(md(w))
    if r.get("ok") and not d["diffs"]:
        st.success("장부와 증권사 잔고가 같습니다.")
    n = 0
    act = {"new": "추가", "qty": "수량 변경", "closed": "장부에서 제거", "cost": "평단 변경", "split": "분할 반영"}
    for x in d["diffs"]:
        sure = x["kind"] != "closed" and not x.get("doubt") and not r.get("empty_balance")
        n += st.checkbox(md(f"**{act[x['kind']]}** · {_diff_text(x, {})}"), value=sure, key=f"desk.sync.{x['key']}.{d['id']}")
    if any(x["kind"] == "closed" for x in d["diffs"]):
        st.caption("장부에서 제거하면 그 종목의 손절·익절 규칙도 사라집니다. 증권사 앱에서 정말 팔렸는지 확인하고 고르세요.")
    for x in d["diffs"]:
        if x.get("doubt"):
            nm = (x["book"] or {}).get("name") or x["key"]
            st.warning(md(f"**{nm}** — 평균단가가 크게 달라 분할·병합일 수 있습니다. 증권사 앱에서 확인한 뒤 고르세요. 반영하면 자동 매도를 끄고, 손절·익절 가격을 다시 확인한 뒤 승인받습니다."))
        if x["kind"] == "split":
            nm = (x["book"] or {}).get("name") or x["key"]
            st.info(md(f"**{nm}** — {_ratio(x.get('factor'))}로 보입니다. 수량·평단은 증권사 값으로, 손절·익절가는 같은 비율로 바꿉니다. 자동 매도는 다시 승인해야 합니다."))
    C.buttons(d, "닫기", f"선택한 {n}건 반영", _sync_ok, disabled=n == 0)


# ---------------------------------------------------------------- 상세
def _head(p: dict, s: dict) -> None:
    """얼마에·언제 샀고 지금 얼마인가. 차트가 첫 화면에 들어오도록 낮게 둔다."""
    key, m, days = p["key"], p["market"], C.held_days(p["buy_date"])
    with st.container(horizontal=True, vertical_alignment="center"):
        st.html(f'<p class="dk-h">{esc(p["name"])}<small>{esc(p["ticker"])} · {C.MARKET_KO[m]}</small></p>')
        st.button("매도 주문", key=f"desk.sell.{key}", on_click=_sell_ticket, args=(key,), disabled=not C.can_trade(s))
        st.button("정보 수정" if p["buy_date"] else "매수일 입력", key=f"desk.edit.{key}", on_click=C.open_dialog, args=("edit",), kwargs={"key": key})
    bought = f"{C.day(p['buy_date'])} · {days:,}일째" if days is not None else "매수일 미입력"
    when = p["price_note"] or (f"{C.day(p['price_date'])} 종가" if p["price_date"] else "")
    st.html('<div class="dk-now">'
            f'<div><span>산 가격</span> <b>{price(m, p["cost"])}</b><small>{C.shares_text(p["shares"])} · {money(m, (p["cost"] or 0) * p["shares"])} · {bought}</small></div>'
            f'<div><span>지금</span> <b>{price(m, p["price"])}</b><small class="{"dk-warn" if p["price_note"] and not p["price_note"].startswith("장중") else ""}">{esc(when)}</small></div>'
            f'<div><span>손익</span> <b class="{tone(p["pnl"])}">{pct(p["pnl_pct"])}</b><small>{money(m, p["pnl"], sign=True)} · 평가액 {money(m, p["value"])}</small></div></div>')


def _plan(p: dict, s: dict) -> None:
    """언제 팔 것인가: 저장된 규칙이 실제로 하는 일을 문장으로."""
    m, rules = p["market"], []
    for k in LEVEL:
        lv = p[LEVEL[k]]
        if lv is None:
            txt = "<p class='dk-warn'><b>정하지 않았습니다.</b> 차트에서 현재가 아래를 눌러 끌어 보세요.</p>" if k == "stop" else "<p class='dk-mute'>정하지 않았습니다.</p>"
        else:
            far, out = (lv / p["price"] - 1) * 100 if p["price"] else None, _outcome(p, k, lv, p["tp_shares"])
            c = rule_chip(s, p, k)
            txt = (f"<p><b>{price(m, lv)}</b>" + (f" <span class='dk-mute'>지금보다 {pct(far)}</span>" if far is not None else "")
                   + (f" · {'지금 팔면' if _passed(p, k, lv) else '팔리면'} <b class='{tone(out)}'>{money(m, out, sign=True)}</b>" if out is not None else "") + f" {chip(*c)}</p>"
                   f"<p>{esc(rule_sentence(s, p, k, p['armed'][k], lv, p['stop_basis' if k == 'stop' else 'tp_basis'], p['tp_shares']))}.</p>")
        rules.append(f'<div class="dk-rule"><b>{KIND_KO[k]}</b><div>{txt}</div></div>')
    if p["trail_atr_mult"]:
        rules.append(f'<div class="dk-rule"><b>추적</b><div><p>매일 21시 점검이 손절가를 종가 − {p["trail_atr_mult"]:g}×ATR까지 올립니다(내리지 않음).</p></div></div>')
    st.html(f'<div class="dk-plan"><h4>언제 팔 것인가 (저장된 규칙)</h4>{"".join(rules)}</div>')


def _suggest_stop(key: str, level: float) -> None:
    """[새 손절가] — 초안에만 넣는다. 저장(또는 승인)은 그다음에 따로 한다."""
    p = C.position(key)
    if p is not None:
        ss[f"desk.unlock.{key}"] = True
        _put(p, "stop", level)


def _passed_note(p: dict, s: dict) -> None:
    """가격이 이미 손절가 아래(익절가 위)일 때 할 일. 주문이 나갔거나 끝난 규칙은 그 표시가 우선이다."""
    key = p["key"]
    fired = (p.get("protection") or {}).get("status") == "fired"
    for k in LEVEL:
        if not _passed(p, k, p[LEVEL[k]]) or fired or p["rule_state"][k]["status"] in ("working", "triggered", "done"):
            continue
        if k == "stop":
            say, text = st.error, "**지금 가격이 손절가보다 낮습니다.** " + (
                "자동 매도가 켜져 있어 다음 점검이 판정해 매도합니다. 계속 보유하려면 새 손절가를 정하세요." if p["armed"][k] else
                "이 손절가는 더 이상 보호해 주지 못합니다. 아래 차트에서 새로 정하거나 매도하세요.")
        else:
            say, text = st.warning, "**지금 가격이 익절가보다 높습니다.** " + (
                "자동 매도가 켜져 있어 다음 점검이 판정합니다." if p["armed"][k] else "알림만이라 팔리지 않았습니다. 매도하거나 익절가를 올리세요.")
        with st.container(horizontal=True, vertical_alignment="center", key=f"desk_passed_{k}"):
            say(text)
            st.button("매도 주문", key=f"desk.sellnow.{k}.{key}", type="primary", on_click=_sell_ticket, args=(key, k), disabled=not C.can_trade(s))
            if k == "stop":
                new = service.suggest_bracket(key).get("stop_2_5atr")
                st.button(md(f"손절 {price(p['market'], new)} 제안 받기") if new else "새 손절가 제안 없음(변동폭을 모름)", key=f"desk.newstop.{key}",
                          disabled=not new or value(p, "stop") == new, on_click=_suggest_stop, args=(key, new))


def _from_chart(key: str) -> None:
    """차트에서 손을 뗐을 때. 실제로 움직인 선만 초안에 적는다(다른 선의 호가 맞춤이 변경으로 잡히지 않게)."""
    r, p = ss.get(f"desk.chart.{key}"), C.position(key)
    if not r or p is None:
        return
    for f in ("stop", "take_profit"):
        if r[f] != _snap(p["market"], value(p, f)):
            _put(p, f, r[f])


@C.user_change
def _from_input(key: str, field: str) -> None:
    p = C.position(key)
    if p is not None:
        v = ss.get(f"desk.in.{field}.{key}")
        _put(p, field, v or None)


@C.user_change
def _from_trail(key: str) -> None:
    p = C.position(key)
    if p is not None:
        on = ss.get(f"desk.in.trail_on.{key}")
        _put(p, "trail_atr_mult", float(ss.get(f"desk.in.trail.{key}") or p["trail_atr_mult"] or 2.5) if on else None)


@C.user_change
def _from_qty(key: str) -> None:
    p = C.position(key)
    if p is None:
        return
    kind = ss.get(f"desk.in.tpkind.{key}")
    ss[f"desk.tpkind.{key}"] = kind
    half = max(1, _whole(p) // 2)
    _put(p, "tp_shares", {"전량": None, "절반": half}.get(kind, ss.get(f"desk.in.tpqty.{key}") or value(p, "tp_shares") or half))


def _unlock(key: str) -> None:
    ss[f"desk.unlock.{key}"] = True


def _relock(key: str) -> None:
    _discard(key)
    ss.pop(f"desk.unlock.{key}", None)


def _change_bar(p: dict, locked: bool, auto: bool) -> None:
    """차트 바로 아래: 전 → 후와 저장. 높이가 변하지 않게 바뀐 것이 없어도 자리를 지킨다."""
    key, ch = p["key"], _changes(p)
    with st.container(key="desk_change"):
        a, b, c = st.columns([4.3, 2.1, 1.2], vertical_alignment="center")
        if ch:
            a.html('<div class="dk-change dk-dirty"><b>변경</b> · ' + "".join(f"<span>{esc(n)} <s>{esc(x)}</s> → <b>{esc(y)}</b></span>" for n, x, y in ch) + "</div>")
        elif locked:
            a.html('<div class="dk-change dk-mute">가격을 바꾸면 다시 승인해야 합니다. 승인할 때까지는 지금 규칙이 계속 동작합니다.</div>')
        else:
            a.html('<div class="dk-change dk-mute">바뀐 것이 없습니다. 차트를 누르고 끌거나 아래에 숫자를 넣으세요. 저장하기 전에는 아무것도 바뀌지 않습니다.</div>')
        if locked:
            b.button("가격 바꾸기", key=f"desk.unlockbtn.{key}", width="stretch", on_click=_unlock, args=(key,))
        else:
            again = any(p["armed"][k] for k in _touched(p))
            b.button("변경 저장 · 다시 승인" if again else "변경 저장", key=f"desk.save.{key}", type="primary", width="stretch", disabled=not ch, on_click=_on_save, args=(key,))
            if auto:
                c.button("그만두기", key=f"desk.relock.{key}", width="stretch", on_click=_relock, args=(key,))
            else:
                c.button("변경 취소", key=f"desk.cancel.{key}", width="stretch", disabled=not ch, on_click=_discard, args=(key,))
    if auto and not locked:
        rules = " · ".join(f"{KIND_KO[k]} {price(p['market'], p[LEVEL[k]])}" for k in LEVEL if p["armed"][k])
        st.info(md(f"새 가격을 승인할 때까지 지금 규칙({rules})이 계속 동작합니다."))
    C.show_flash("detail")
    for e in ss.get(f"desk.saveerr.{key}") or []:
        st.error(md(e))


def _guard_lines(p: dict, s: dict) -> None:
    """서버에 걸려 있는 보호주문을 한 줄씩: 수량 · 손절 · 익절 · 만료일."""
    g, m = p.get("protection") or {}, p["market"]
    if not g.get("orders"):
        return
    rows = ""
    for o in g["orders"]:
        legs = []
        if o.get("stop"):
            legs.append(f"손절 <b>{price(m, o['stop'])}</b>" + (f" (하한 지정가 {price(m, o['stop_limit'])})" if o.get("stop_limit") else " (시장가)"))
        if o.get("tp"):
            legs.append(f"익절 <b>{price(m, o['tp'])}</b>")
        filled = f" · 체결 {o['filled_qty']:,}주" if o.get("filled_qty") else ""
        srv = o.get("server") or {}
        if srv and not srv.get("paused"):
            now = [f"{ko} {price(m, srv[f])}" for f, ko in (("stop", "손절"), ("tp", "익절")) if srv.get(f)] + ([f"{srv['qty']:g}주"] if srv.get("qty") else [])
            filled += f" · <b class='dk-warn'>앱에서 바꾼 값: {', '.join(now)}</b>"
        state = (chip("앱에서 일시중지", "red", "다시 켜기 전에는 발동하지 않습니다") if srv.get("paused") else chip("앱에서 바뀜", "amber") if srv else
                 chip(f"{KIND_KO.get(o['leg'], '')} 발동 · 미체결", "blue") if o.get("leg") else chip(f"{C.server(s)} 감시", "green"))
        rows += f"<div>{state} <b>{o['qty']:,}주</b> · {' / '.join(legs)} · 만료 {C.day(o['expires'])}{filled}</div>"
    st.html(f'<div class="dk-guard">{rows}</div>')


def _inputs(p: dict, s: dict, locked: bool) -> None:
    key, m = p["key"], p["market"]
    kr, ref = m == "KR", p["price"] or p["cost"] or 1.0
    fmt, step = ("%.0f", ticks.tick_size("KR", ref)) if kr else ("%.2f", 0.01) if ref >= 1 else ("%.4f", 0.0001)
    for k, lf in LEVEL.items():
        ko, bf, auto = KIND_KO[k], "stop_basis" if k == "stop" else "tp_basis", p["armed"][k]
        a, b, c = st.columns([1.1, 1.7, 1.7], vertical_alignment="top")
        w = f"desk.in.{lf}.{key}"
        ss[w] = None if value(p, lf) is None else float(value(p, lf))
        a.number_input(f"{ko}가" + ("(원)" if kr else "($)"), min_value=0.0, step=step, format=fmt, value=None, key=w, disabled=locked,
                       placeholder="없음", on_change=_from_input, args=(key, lf), help=evidence.STOP_NOTE if k == "stop" else None)
        w = f"desk.in.{bf}.{key}"
        ss[w] = value(p, bf)
        b.radio(f"{ko} 발동", ["close", "touch"] if k == "stop" else ["touch", "close"], key=w, format_func=BASIS.get, horizontal=True,
                disabled=locked, on_change=_from_input, args=(key, bf))
        w = f"desk.mode.{k}.{key}"
        ss[w] = "auto" if auto else "alert"
        c.radio(f"{ko} 방식", ["alert", "auto"], key=w, format_func=MODES.get, horizontal=True, on_change=_on_mode, args=(key, k),
                disabled=not auto and (bool(s["config_errors"]) or p["price"] is None),
                help="자동 매도를 고르면 승인 창이 열립니다. 고르는 것만으로는 켜지지 않습니다.")
        if k == "tp" and value(p, "take_profit") is not None:
            half, cur = max(1, _whole(p) // 2), value(p, "tp_shares")
            kind = ss.get(f"desk.tpkind.{key}") or ("전량" if cur is None else "절반" if cur == half else "직접")
            q, r, _ = st.columns([1.7, 1.1, 1.7], vertical_alignment="bottom")
            ss[f"desk.in.tpkind.{key}"] = kind
            q.radio("익절 수량", ["전량", "절반", "직접"], key=f"desk.in.tpkind.{key}", horizontal=True, disabled=locked, on_change=_from_qty, args=(key,),
                    help=evidence.HALF_TP_NOTE)
            if kind == "직접":
                ss[f"desk.in.tpqty.{key}"] = min(int(cur or half), max(1, _whole(p)))      # 수량이 줄어 장부 값이 보유를 넘을 수 있다
                r.number_input("몇 주", min_value=1, max_value=max(1, _whole(p)), step=1, key=f"desk.in.tpqty.{key}", disabled=locked, on_change=_from_qty, args=(key,))
        st.html(f'<div class="dk-need">{esc(" ".join(_need(s, p, k, value(p, bf), auto)).strip())}{" " + _no_guarantee(p, value(p, bf)) if k == "stop" and auto else ""}</div>')
    cur = value(p, "trail_atr_mult")
    a, b = st.columns([3.4, 1.1], vertical_alignment="bottom")
    ss[f"desk.in.trail_on.{key}"] = bool(cur)
    a.checkbox("트레일링: 종가 − 배수×ATR까지 손절가를 올리기만 함(매일 21시 점검)", key=f"desk.in.trail_on.{key}", disabled=locked, on_change=_from_trail, args=(key,),
               help=evidence.TRAIL_NOTE)
    if cur:
        ss[f"desk.in.trail.{key}"] = _mult(cur)
        b.number_input("배수", min_value=0.5, max_value=20.0, step=0.5, format="%.1f", key=f"desk.in.trail.{key}", disabled=locked, on_change=_from_trail, args=(key,))
    if s["config_errors"]:
        st.caption(md(C.why_not(s) + " 알림만 규칙은 계속 저장할 수 있습니다."))
    elif p["price"] is None:
        st.caption(md(f"시세가 없어 자동 매도를 새로 켤 수 없습니다({p['price_note']})."))


def _detail(p: dict, pf: dict, s: dict) -> None:
    key = p["key"]
    _head(p, s)
    if key in ss.get("desk.recheck", set()):
        with st.container(horizontal=True, vertical_alignment="center"):
            st.warning(f"증권사 잔고를 반영해 수량이 {C.shares_text(p['shares'])}로 바뀌었습니다. 손절·익절 가격과 수량이 그대로 맞는지 보세요.")
            st.button("규칙 확인함", key=f"desk.rechecked.{key}", on_click=lambda: ss["desk.recheck"].discard(key))
    _passed_note(p, s)
    armed = [k for k in LEVEL if p["armed"][k]]
    out_now = [k for k in armed if p["rule_state"][k]["status"] == "working"]
    locked = bool(armed) and not ss.get(f"desk.unlock.{key}")
    df = C.history(p) if p["price"] is not None else None
    bracket_chart(
        df, entry=p["cost"], entry_date=p["buy_date"], stop=value(p, "stop"), take_profit=value(p, "take_profit"), last=p["price"],
        market=p["market"], shares=p["shares"], tp_shares=value(p, "tp_shares"), atr=p["atr"], account_value=C.account_in(pf, p["market"]),
        saved={"stop": p["stop"], "take_profit": p["take_profit"]}, locked=locked, height=380,
        locked_reason="매도 주문이 나가 있습니다. 취소는 주문 페이지에서 합니다." if out_now else
        "자동 매도가 켜져 있습니다. 바꾸려면 아래 [가격 바꾸기]를 누르세요.",
        revision=ss.get(f"desk.rev.{key}", 0), reveal=ss.pop("desk.reveal", None) == key, on_change=lambda: _from_chart(key), key=f"desk.chart.{key}")
    _guard_lines(p, s)
    _change_bar(p, locked, bool(armed))
    if dirty(p):
        _lower_note(p)
    for w in R.level_warnings(p["market"], p["price"], value(p, "stop"), value(p, "take_profit"), p["atr"], value(p, "stop_basis")):
        st.warning(md(w))
    # 저장된 가격에 대한 경고는 위에서 초안 기준으로 이미 보였다. 나머지(승인·단위·소수점)만 더한다
    seen = R.level_warnings(p["market"], p["price"], p["stop"], p["take_profit"], p["atr"], p["stop_basis"])
    for w in p["warnings"]:
        if w not in seen and "손절선 미설정" not in w:
            st.warning(md(w))
    _inputs(p, s, locked)
    _plan(p, s)
    if p["thesis"]:
        st.caption(md(f"메모: {p['thesis']}"))


# ---------------------------------------------------------------- 페이지
DIALOGS = {
    "arm": (lambda d: f"{(C.position(d['key']) or {'name': ''})['name']} 자동 매도를 켭니다 ({C.MODE_LINE[service.status()['mode']][0]})", _arm_body),
    "now": (lambda d: "지금 바로 발동합니다", _now_body),
    "nostop": (lambda d: "손절을 없앨까요?", _nostop_body),
    "disarm": (lambda d: f"자동 {KIND_KO[d['rule']]}을 끌까요?", _disarm_body),
    "add": (lambda d: "보유 종목 직접 입력", _add_body),
    "edit": (lambda d: f"{(C.position(d['key']) or {'name': ''})['name']} 정보 수정", _edit_body),
    "remove": (lambda d: "장부에서 삭제할까요?", _remove_body),
    "sync": (lambda d: "증권사 잔고와 비교", _sync_body),
}


def _actions(sync: dict) -> None:
    with st.container(horizontal=True, vertical_alignment="center"):
        st.button("＋ 직접 입력", key="desk.add", on_click=C.open_dialog, args=("add",))
        if sync.get("supported"):
            st.button("증권사에서 가져오기", key="desk.sync", on_click=C.open_dialog, args=("sync",))
        st.button("시세 새로고침", key="desk.refresh", on_click=C.refresh)
        if sync.get("supported") is False:
            st.caption("증권사에서 가져오기는 모의투자·실전에서만 됩니다(페이퍼에는 증권사 잔고가 없습니다).")


def page() -> None:
    s = C.begin("보유·출구", "holdings")
    with st.spinner("시세를 읽는 중…"):
        C.recheck("holdings")           # 걸려 있는 주문의 지금 상태부터 — 아래의 장부·보호 상태가 그 결과를 담는다
        pf, sync = C.portfolio(patient=True), C.sync(patient=True)
    if not pf.get("ok"):
        st.error(md("보유 장부를 읽을 수 없습니다: " + "; ".join(pf["errors"])))
        C.show_dialog(DIALOGS)
        return
    C.show_recheck({p["key"]: p["name"] for p in pf["positions"]})
    mismatch = {d["key"]: _diff_text(d, {}) for d in sync.get("diffs") or [] if d["kind"] in ("qty", "closed", "split")}
    _alerts(s, pf, sync)
    if not pf["positions"]:
        st.info("아직 보유 종목이 없습니다. 직접 입력하거나 증권사에서 가져오세요.")
        _actions(sync)
        C.show_dialog(DIALOGS)
        return
    _tiles(pf)
    seen: set[str] = set()
    twice = {p["key"] for p in pf["positions"] if p["key"] in seen or seen.add(p["key"])}
    if twice:
        st.error(md(f"장부에 같은 종목이 두 번 있습니다: {', '.join(sorted(twice))}. 자동 매도가 멈춥니다. 하나로 합친 뒤 다시 여세요(첫 항목만 보입니다)."))
        pf = {**pf, "positions": list({p["key"]: p for p in reversed(pf["positions"])}.values())}
    rows = sorted(pf["positions"], key=lambda p: _urgency(p, mismatch))
    sel = next((p for p in rows if p["key"] == ss.get("desk.sel")), rows[0])
    with st.container(key="desk_main"):         # 왼쪽 목록 · 오른쪽 차트: 고르면 바로 끌 수 있게
        left, right = st.columns([1, 2.2], gap="medium")
        with left:
            _list(s, rows, sel["key"], mismatch)
            _actions(sync)
        with right:
            _detail(sel, pf, s)
    C.show_dialog(DIALOGS)
