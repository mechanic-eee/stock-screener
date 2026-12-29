"""성과 › 자산 곡선 — 계좌가 얼마가 됐고, 지수보다 나았는지, 얼마나 깊이 빠졌었는지.

계산은 전부 ``screener.equity.report()``가 하고 여기서는 그리기만 한다. 기록은 매일 21시 점검이 쌓고
(``service.record_equity``), 입출금은 증권사가 내역을 주지 않아 사용자가 적는다(화면이 물어봐 돕는다).
설명은 docs/자산-곡선.md.

세션 상태 키는 ``desk.eq.``으로 시작한다. 보기·통화 선택은 ``desk.eq.pref``가 주인이고 위젯 키에는 매 실행마다 그
값을 먼저 써 넣는다(다른 페이지에 다녀와도 남는다). 버튼 콜백은 몇 번을 불러도 결과가 같다: 입출금은 id로 더하고
지우며, 입력칸의 키에는 표 번호(ticket)가 들어 있어 기록이 끝나면 새 칸이 된다. 목록의 버튼 키는 줄 번호가 아니라
입출금 id라서, 기록이 바뀌어도 엉뚱한 줄을 가리키지 않는다.
"""
from __future__ import annotations

import threading
import time
import uuid
from datetime import date
from typing import Optional

import altair as alt
import pandas as pd
import streamlit as st

from screener import equity as E
from screener.trading import service

from . import common as C
from .common import chip, esc, md, money, pct, ss, tone

VIEWS = {"index": "지수화", "amount": "금액"}
CURS = {E.KRW: "원화", E.USD: "달러"}
EMPTY = "오늘부터 매일 밤 9시에 기록합니다. 이틀 이상 쌓이면 곡선이 나옵니다"
BACKFILL_NOTE = ("점선은 예전 기록에서 되살린 구간입니다. 현금이 손으로 적은 값이고 입출금을 알 수 없어 "
                 "수익률 계산에는 넣지 않았습니다.")
FLASH, FLASH_FLOWS = "equity", "equity.flows"
INDEX_WAIT_SEC = 12.0               # 지수 자료를 기다리는 한도. 늦으면 비교 없이 먼저 그린다
INDEX_TTL_SEC = (1800.0, 120.0)     # 다 받았을 때 / 하나라도 못 받았을 때 붙들어 두는 시간
SERIES = ("account", "kospi", "sp500")
SOLID, DASHED = "기록", "되살린 기록"
AXIS_PX = 50                        # 두 그림의 왼쪽 눈금 자리를 같게 잡아 날짜가 위아래로 맞게 한다
# 계열 색은 이름을 따라간다(지수가 빠져도 남은 선의 색이 바뀌지 않는다). 밝은 화면 / 어두운 화면
COLORS = {False: {"account": "#257de0", "kospi": "#f47230", "sp500": "#00b894", "ink": "#666666", "surface": "#ffffff"},
          True: {"account": "#338ced", "kospi": "#e76624", "sp500": "#00a888", "ink": "#9c9c9c", "surface": "#0e1117"}}
STYLE = """<style>
[class*="st-key-desk_eqflow_"] { border-bottom: 1px solid var(--dk-line); padding: .15rem 0 .35rem; }
[class*="st-key-desk_eqflow_"] > [data-testid="stElementContainer"]:has(.dk-eq-flow) { flex: 1 1 14rem; min-width: 0; }
.dk-eq-flow { font-size: .93rem; line-height: 1.5; font-variant-numeric: tabular-nums; }
.dk-eq-flow small { font-size: .8rem; opacity: .72; margin-left: .35rem; }
.dk-eq-key { font-size: .8rem; opacity: .75; margin: -.4rem 0 0; }
.dk-eq-tiles small { display: block; }
</style>"""

INDEX_SOURCE: dict = {}             # 시험·화면 캡처가 지수 자료를 바꿔 끼우는 자리(set_index_source). 비면 시세 캐시에서 읽는다
_index_cache: dict[tuple, tuple[float, dict]] = {}
_index_lock = threading.Lock()


# ---------------------------------------------------------------- 읽기
def set_index_source(source: Optional[dict]) -> None:
    """지수·환율 자료의 출처를 바꾼다: {"kospi": …, "sp500": …, "usdkrw": …} (함수 ``fn(첫날)`` 또는 자료). None이면 원래대로."""
    INDEX_SOURCE.clear()
    INDEX_SOURCE.update(source or {})
    _index_cache.clear()
    _report.clear()


def _today() -> date:
    return C.now().astimezone(C.KST).date()


def _index_data(first: date) -> dict:
    """KOSPI·S&P 500·환율 이력. 화면을 그릴 때마다 다시 받지 않게 붙들어 둔다(못 받은 날은 잠깐만)."""
    key = (first.isoformat(), _today().isoformat())
    with _index_lock:
        hit = _index_cache.get(key)
        if hit and time.monotonic() - hit[0] < INDEX_TTL_SEC[0 if all(hit[1][n] for n in E.INDEXES) else 1]:
            return hit[1]
        data = E.load_indices(first, **INDEX_SOURCE, timeout=INDEX_WAIT_SEC)
        _index_cache.clear()
        _index_cache[key] = (time.monotonic(), data)
        return data


@st.cache_data(ttl=300, max_entries=16, show_spinner=False)
def _report(files: tuple, equity_path: str, flows_path: str, mode: str, backfill: bool) -> dict:
    src = {name: (lambda first, name=name: _index_data(first)[name]) for name in ("kospi", "sp500", "usdkrw")}
    return E.report(equity_path, flows_path, mode=mode, include_backfill=backfill, index_timeout=INDEX_WAIT_SEC + 3, **src)


def _files(cfg) -> tuple:
    """기록·입출금 파일이 바뀌거나 날이 바뀌면 달라지는 값(캐시가 저절로 비켜난다)."""
    out: list = [cfg.mode, str(cfg.data_dir), _today().isoformat()]
    for p in (cfg.equity_path, cfg.flows_path):
        try:
            s = p.stat()
            out.append((s.st_mtime_ns, s.st_size))
        except OSError:
            out.append(None)
    return tuple(out)


def _load(cfg, backfill: bool) -> dict:
    args = (_files(cfg), str(cfg.equity_path), str(cfg.flows_path), cfg.mode, backfill)
    rep = C._patiently(_report, *args)
    if not rep["ok"] or not all(rep["indexes"].values()):
        _report.clear(*args)            # 못 읽은 결과를 5분 동안 붙들지 않는다(지수는 _index_data가 잠깐 기억한다)
    return rep


# ---------------------------------------------------------------- 형식
def _md(iso: Optional[str]) -> str:
    return f"{int(iso[5:7])}/{int(iso[8:10])}" if iso else "—"


def _pp(v: Optional[float]) -> str:
    """지수와의 차이: 퍼센트포인트."""
    return "—" if v is None else ("−" if v < 0 else "+" if v > 0 else "") + f"{abs(v) * 100:.1f}%p"


def _p(v: Optional[float], sign: bool = True) -> str:
    return pct(None if v is None else v * 100, sign=sign)


def _amount(cur: str, krw, usd) -> str:
    return money("KR", krw) if cur == E.KRW else money("US", usd, cents=False)


def _dark() -> bool:
    try:
        return st.context.theme.type == "dark"
    except Exception:  # noqa: BLE001 — 테마를 모르면 밝은 쪽 색(어두운 화면에서도 읽힌다)
        return False


def _names(cur: str) -> dict:
    return {"account": "계좌", "kospi": "KOSPI" if cur == E.KRW else "KOSPI(달러 환산)",
            "sp500": "S&P 500(원화 환산)" if cur == E.KRW else "S&P 500"}


# ---------------------------------------------------------------- 요약
def _tile(label: str, value: str, small: str, cls: str = "") -> str:
    return f'<div><span>{esc(label)}</span><b class="{cls}">{esc(value)}</b><small>{esc(small)}</small></div>'


def _tiles(rep: dict, cur: str) -> None:
    last, m = rep["last"], rep["metrics"][cur]
    if last is None:
        acct = _tile("계좌 평가액", "—", "아직 기록이 없습니다")
    else:
        other = money("US", last["total_usd"], cents=False) if cur == E.KRW else money("KR", last["total_krw"])
        note = "불완전한 기록: " + "; ".join(last["incomplete"]) if last["incomplete"] else \
            f"{other} · {_md(last['date'])} 기록" + (" · 되살린 기록" if last["kind"] == E.BACKFILL else "")
        acct = _tile("계좌 평가액", _amount(cur, last["total_krw"], last["total_usd"]), note, "dk-warn" if last["incomplete"] else "")
    p = m["period_return"]
    ret = _tile("기간 수익률", _p(p["value"]), p["reason"] or f"{_md(p['from'])}~{_md(p['to'])} · 입출금 제외", tone(p["value"]))
    first, second = ("kospi", "sp500") if cur == E.KRW else ("sp500", "kospi")
    none = {"value": None, "reason": p["reason"] or "지수 자료가 없습니다"}
    a, b = m["vs"].get(first) or none, m["vs"].get(second) or none
    name = {"kospi": "KOSPI", "sp500": "S&P 500"}
    vs = _tile(f"지수 대비 ({name[first]})", _pp(a["value"]),
               a["reason"] or (f"{name[second]} 대비 {_pp(b['value'])}" if b["value"] is not None else f"{_md(a['from'])}~{_md(a['to'])}"), tone(a["value"]))
    x, now = m["max_drawdown"], m["current_drawdown"]
    if x["value"] is None:
        dd = _tile("최대 낙폭", "—", x["reason"])
    elif not x["value"]:
        dd = _tile("최대 낙폭", "없음", "고점에서 내려온 적이 없습니다")
    else:
        dd = _tile("최대 낙폭", _p(x["value"]), f"{_md(x['peak'])}→{_md(x['trough'])} · 지금 {_p(now['value'])}", "dk-down")
    st.html(f'<div class="dk-tiles dk-eq-tiles">{acct}{ret}{vs}{dd}</div>')


# ---------------------------------------------------------------- 차트
def _frames(rep: dict, view: str, cur: str) -> tuple[pd.DataFrame, pd.DataFrame, list[str]]:
    """(선을 그릴 긴 표 date·name·value·part, 날짜마다 한 줄인 넓은 표, 그려지는 계열 키). 되살린 구간은 part로 가른다."""
    names = _names(cur)
    if view == "index":
        rows = [{"date": r["date"], "kind": r["kind"], **{k: r[k] for k in SERIES}} for r in rep["series"][cur]["rows"]]
    else:
        rows = [{"date": p["date"], "kind": p["kind"], "account": p[cur], "kospi": None, "sp500": None}
                for p in rep["points"] if p["kind"] != "incomplete" and p[cur] is not None]
    shown = [k for k in SERIES if any(r[k] is not None for r in rows)]
    first = next((i for i, r in enumerate(rows) if r["kind"] != E.BACKFILL), len(rows))       # 여기부터 실제 기록
    long = []
    for i, r in enumerate(rows):
        day = pd.Timestamp(r["date"])
        for k in shown:
            if r[k] is None:
                continue
            dashed = k == "account" and i < first
            long.append({"date": day, "name": names[k], "value": r[k], "part": DASHED if dashed else SOLID})
            if k == "account" and i == first and first > 0:       # 점선이 실선에 이어지게 이음매를 양쪽에 넣는다
                long.append({"date": day, "name": names[k], "value": r[k], "part": DASHED})
    wide = pd.DataFrame([{"date": pd.Timestamp(r["date"]), **{k: r[k] for k in shown}} for r in rows], columns=["date", *shown])
    return pd.DataFrame(long, columns=["date", "name", "value", "part"]), wide, shown


def _flow_marks(rep: dict, cur: str) -> pd.DataFrame:
    """금액 보기에서 입출금이 들어온 날에 찍는 표시(그 돈이 처음 잡힌 기록 위)."""
    pts = [p for p in rep["points"] if p["kind"] == E.RECORD and p[cur] is not None]
    out = []
    for f in rep["flows"]:
        at = next((p for p in pts if p["date"] >= f["date"]), None)
        if at is not None and f["used"]:
            amount = money("KR", f["krw"], sign=True) if f["krw"] else money("US", f["usd"], sign=True, cents=True)
            kind = "입금" if (f["krw"] or f["usd"]) > 0 else "출금"
            out.append({"date": pd.Timestamp(at["date"]), "value": at[cur], "kind": kind, "label": f"{kind} {amount}"})
    return pd.DataFrame(out, columns=["date", "value", "kind", "label"])


def curve_chart(rep: dict, view: str, cur: str, dark: bool = False) -> Optional[alt.LayerChart]:
    """계좌(와 지수)의 선. ``view``: index(첫 비교일 = 100) | amount(금액). 그릴 점이 둘 미만이면 None."""
    long, wide, shown = _frames(rep, view, cur)
    if len(wide) < 2:
        return None
    c, names = COLORS[dark], _names(cur)
    hover = alt.selection_point(name="eq_hover", fields=["date"], nearest=True, on="pointerover", clear="pointerout", empty=False)
    x = alt.X("date:T", title=None, axis=alt.Axis(format="%m/%d", labelAngle=0, tickCount=6, grid=False, labelOverlap=True))
    if view == "index":
        axis, fmt = alt.Axis(tickCount=5, format=".0f", minExtent=AXIS_PX), ".1f"
    elif cur == E.KRW:
        axis, fmt = alt.Axis(tickCount=5, minExtent=AXIS_PX, labelExpr="format(datum.value / 10000, ',.0f') + '만'"), ",.0f"
    else:
        axis, fmt = alt.Axis(tickCount=5, minExtent=AXIS_PX, labelExpr="'$' + format(datum.value, ',.0f')"), ",.0f"
    color = alt.Color("name:N", scale=alt.Scale(domain=[names[k] for k in shown], range=[c[k] for k in shown]),
                      legend=alt.Legend(orient="top", title=None, symbolType="stroke", symbolStrokeWidth=2) if len(shown) > 1 else None)
    lines = alt.Chart(long).mark_line(strokeWidth=2, strokeCap="round", strokeJoin="round").encode(
        x=x, y=alt.Y("value:Q", title=None, scale=alt.Scale(zero=False), axis=axis), color=color,
        strokeDash=alt.StrokeDash("part:N", scale=alt.Scale(domain=[SOLID, DASHED], range=[[1, 0], [5, 4]]), legend=None))
    tips = [alt.Tooltip("date:T", title="날짜", format="%Y-%m-%d")] + [alt.Tooltip(f"{k}:Q", title=names[k], format=fmt) for k in shown]
    rule = alt.Chart(wide).mark_rule(strokeWidth=1, color=c["ink"]).encode(
        x="date:T", opacity=alt.condition(hover, alt.value(0.9), alt.value(0)), tooltip=tips).add_params(hover)
    dots = alt.Chart(long).mark_point(size=64, filled=True, opacity=1, stroke=c["surface"], strokeWidth=2).encode(
        x="date:T", y="value:Q", color=color).transform_filter(hover)
    layers = [lines, rule, dots]
    marks = _flow_marks(rep, cur) if view == "amount" else pd.DataFrame()
    if not marks.empty:
        layers.append(alt.Chart(marks).mark_point(size=90, filled=True, opacity=1, color=c["ink"], stroke=c["surface"], strokeWidth=2).encode(
            x="date:T", y="value:Q", tooltip=[alt.Tooltip("date:T", title="날짜", format="%Y-%m-%d"), alt.Tooltip("label:N", title="입출금")],
            shape=alt.Shape("kind:N", scale=alt.Scale(domain=["입금", "출금"], range=["triangle-up", "triangle-down"]), legend=None)))
    return alt.layer(*layers).properties(height=300)


def drawdown_chart(rep: dict, cur: str, dark: bool = False, span: Optional[tuple] = None) -> Optional[alt.LayerChart]:
    """고점에서 얼마나 내려와 있었나(입출금을 뺀 계좌 지수 기준, %). ``span``: 위 그림과 맞출 날짜 범위(첫날, 끝날)."""
    rows = rep["drawdown"][cur]
    if len(rows) < 2:
        return None
    c = COLORS[dark]
    scale = alt.Scale(domain=[str(span[0])[:10], str(span[1])[:10]]) if span else alt.Undefined
    df = pd.DataFrame({"date": [pd.Timestamp(r["date"]) for r in rows], "dd": [r["dd"] * 100 for r in rows]})
    hover = alt.selection_point(name="dd_hover", fields=["date"], nearest=True, on="pointerover", clear="pointerout", empty=False)
    x = alt.X("date:T", title=None, scale=scale, axis=alt.Axis(format="%m/%d", labelAngle=0, tickCount=6, grid=False, labelOverlap=True))
    y = alt.Y("dd:Q", title=None, scale=alt.Scale(domainMax=0), axis=alt.Axis(tickCount=4, minExtent=AXIS_PX, labelExpr="format(datum.value, '.0f') + '%'"))
    area = alt.Chart(df).mark_area(color=c["account"], fillOpacity=0.1, line={"color": c["account"], "strokeWidth": 2}).encode(x=x, y=y)
    rule = alt.Chart(df).mark_rule(strokeWidth=1, color=c["ink"]).encode(
        x="date:T", opacity=alt.condition(hover, alt.value(0.9), alt.value(0)),
        tooltip=[alt.Tooltip("date:T", title="날짜", format="%Y-%m-%d"), alt.Tooltip("dd:Q", title="낙폭(%)", format=".1f")]).add_params(hover)
    dot = alt.Chart(df).mark_point(size=64, filled=True, opacity=1, color=c["account"], stroke=c["surface"], strokeWidth=2).encode(
        x="date:T", y="dd:Q").transform_filter(hover)
    return alt.layer(area, rule, dot).properties(height=150)


@C.user_change
def _pick(name: str) -> None:
    v = ss.get(f"desk.eq.{name}")
    if v is not None:
        ss["desk.eq.pref"][name] = v


@C.user_change
def _touch() -> None:
    """값만 바뀌는 위젯용. 그 값이 띠의 부분 실행에 먼저 실려 와도 화면 전체가 다시 그려지게 한다(common.user_change)."""


def _controls(pref: dict, can_index: bool) -> None:
    """맨 위 한 줄: 무엇을 볼지(지수화·금액)와 어느 통화로. 아래의 숫자와 그림 전부에 같이 적용된다."""
    with st.container(key="desk_eq_controls", horizontal=True, vertical_alignment="center"):
        if can_index:
            ss["desk.eq.view"] = pref["view"]
            st.segmented_control("보기", list(VIEWS), format_func=VIEWS.get, key="desk.eq.view", required=True,
                                 label_visibility="collapsed", on_change=_pick, args=("view",))
        ss["desk.eq.cur"] = pref["cur"]
        st.segmented_control("통화", list(CURS), format_func=CURS.get, key="desk.eq.cur", required=True,
                             label_visibility="collapsed", on_change=_pick, args=("cur",))


def _charts(rep: dict, view: str, cur: str) -> None:
    dark, base, names = _dark(), rep["series"][cur]["base"], _names(cur)
    chart = curve_chart(rep, view, cur, dark)
    if chart is None:
        return
    drawn, wide, shown = _frames(rep, view, cur)
    if view == "index":
        st.caption(f"{_md(base)}을 100으로 놓고 견줍니다. 계좌는 입출금을 뺀 값입니다.")
    else:
        st.caption(f"계좌 평가액({CURS[cur]})." + (" ▲ 입금 ▼ 출금." if not _flow_marks(rep, cur).empty else "") + " 넣고 뺀 돈도 그대로 보입니다.")
    st.altair_chart(chart, width="stretch")
    if (drawn["part"] == DASHED).any():
        st.caption(BACKFILL_NOTE if not rep["include_backfill"] else "점선은 예전 기록에서 되살린 구간입니다(정확하지 않습니다).")
    dd = drawdown_chart(rep, cur, dark, (wide["date"].min(), wide["date"].max()))
    if dd is not None:
        st.html('<p class="dk-eq-key">낙폭: 그때까지의 가장 높은 곳에서 얼마나 내려와 있었나</p>')
        st.altair_chart(dd, width="stretch")
    with st.expander("표로 보기"):
        fall = {r["date"]: round(r["dd"] * 100, 1) for r in rep["drawdown"][cur]}
        table = pd.DataFrame({"날짜": wide["date"].dt.strftime("%Y-%m-%d"), **{names[k]: wide[k] for k in shown}})
        table["낙폭(%)"] = [fall.get(d) for d in table["날짜"]]
        digits = "%.1f" if view == "index" else "%.0f" if cur == E.KRW else "%.2f"
        st.dataframe(table.iloc[::-1], hide_index=True, width="stretch",
                     column_config={names[k]: st.column_config.NumberColumn(format=digits) for k in shown})


# ---------------------------------------------------------------- 숫자 자세히
def _figures(rep: dict, cur: str) -> None:
    m, d = rep["metrics"][cur], rep["days"]

    def line(label: str, x: dict, value: str, note: str) -> str:
        ok = x["value"] is not None
        return f"<tr><td>{esc(label)}</td><td><b>{esc(value if ok else '—')}</b></td><td>{esc(note if ok else x['reason'])}</td></tr>"

    p, w, x, now, vol = m["period_return"], m["money_weighted"], m["max_drawdown"], m["current_drawdown"], m["volatility"]
    rows = [line("기간 수익률", p, _p(p["value"]), f"{_md(p.get('from'))}~{_md(p.get('to'))} · 입출금을 뺀 운용 성과(시간가중)"),
            line("금액가중 수익률", w, _p(w["value"]), "넣고 뺀 돈의 크기와 때까지 반영 · " + ("연환산" if w.get("annualized") else "기간 전체(1년이 안 돼 연환산하지 않음)"))]
    for key, name in (("kospi", "KOSPI"), ("sp500", "S&P 500")):
        v = m["vs"].get(key)
        if v:
            rows.append(line(f"{name} 대비", v, _pp(v["value"]), f"계좌 {_p(v.get('account'))} · {name} {_p(v.get('index'))} ({_md(v.get('from'))}~{_md(v.get('to'))})"))
    back = f"{_md(x.get('recovered'))} 회복" if x.get("recovered") else "아직 회복 전"
    rows += [line("최대 낙폭", x, _p(x["value"]) if x["value"] else "없음", f"{_md(x.get('peak'))} 고점 → {_md(x.get('trough'))} 저점 · {back}" if x["value"] else "고점에서 내려온 적이 없습니다"),
             line("현재 낙폭", now, _p(now["value"]) if now["value"] else "0%", f"고점 {_md(now.get('peak'))}"),
             line("가장 좋았던 구간", m["best"], _p(m["best"]["value"]), f"{_md(m['best'].get('from'))}~{_md(m['best'].get('to'))}"),
             line("가장 나빴던 구간", m["worst"], _p(m["worst"]["value"]), f"{_md(m['worst'].get('from'))}~{_md(m['worst'].get('to'))}"),
             line("연환산 변동성", vol, _p(vol["value"], sign=False), f"수익률 {vol.get('steps')}개로 계산"),
             f"<tr><td>기록 일수</td><td><b>{d['all']}일</b></td><td>계산에 쓴 날 {d['usable']} · 불완전 {d['incomplete']} · 되살린 기록 {d['backfill']}</td></tr>"]
    with st.expander("숫자 자세히"):
        st.html('<table class="dk-orders"><tbody>' + "".join(rows) + "</tbody></table>")
        if d["backfill"]:
            ss["desk.eq.back"] = ss["desk.eq.pref"]["back"]
            st.checkbox("예전 기록(점선)도 수익률 계산에 넣기 — 입출금을 몰라 정확하지 않습니다", key="desk.eq.back", on_change=_pick, args=("back",))


# ---------------------------------------------------------------- 지금 기록
@C.user_change
def _record() -> None:
    if ss.get("desk.job.eq.record") not in C._jobs:         # 도는 중에 또 눌려도 한 번만
        C.start_job("eq.record", service.record_equity)


def _recorded() -> None:
    """뒤에서 돈 [지금 기록]의 결과를 받아 알린다."""
    with st.spinner("계좌를 읽어 기록하는 중…"):
        r = C.finish_job("eq.record")
    if r is None:
        return
    if not r.get("ok"):
        C.flash("error", "기록하지 못했습니다: " + "; ".join(r.get("errors") or ["알 수 없는 오류"]), FLASH)
        return
    row = r["row"]
    if r.get("written") is False:           # 온전하지 않은 값으로 오늘의 온전한 기록을 덮지 않았다
        C.flash("warning", "; ".join(r.get("warnings") or ["앞서 적은 오늘 기록을 그대로 두었습니다"]) + ".", FLASH)
        return
    C.flash("success", f"{_md(row['date'])} 기록했습니다: {money('KR', row['total_krw'])} ({money('US', row['total_usd'], cents=False)}).", FLASH)
    if row["incomplete"]:
        C.flash("warning", "합계가 온전하지 않아 수익률 계산에서는 건너뜁니다: " + "; ".join(row["incomplete"]), FLASH)


def _record_button(primary: bool) -> None:
    with st.container(horizontal=True, vertical_alignment="center"):
        st.button("지금 기록", key="desk.eq.record", type="primary" if primary else "secondary", on_click=_record,
                  help="지금의 계좌 평가액을 오늘 날짜로 적습니다. 오늘 이미 적었으면 그 줄을 바꿉니다.")
        st.caption("밤 9시 점검이 오늘 줄을 다시 적습니다. PC가 꺼져 있던 날은 기록이 없습니다.")


# ---------------------------------------------------------------- 입출금
def _flow_text(f: dict) -> str:
    return money("KR", f["krw"], sign=True) if f["krw"] else money("US", f["usd"], sign=True, cents=True)


@C.user_change
def _add(ticket: str) -> None:
    if ss.get("desk.eq.ticket") != ticket:      # 이미 처리한 입력이 한 번 더 도착했다
        return
    usd = bool(ss.get("desk.eq.usd"))
    amount = ss.get(f"desk.eq.amt.{ticket}.{'usd' if usd else 'krw'}")
    if not amount or amount <= 0:
        C.flash("error", "금액을 입력하세요.", FLASH_FLOWS)
        return
    signed = -amount if ss.get(f"desk.eq.kind.{ticket}") == "출금" else amount
    cfg = service.deps.config()
    r = E.add_flow(cfg.flows_path, ss.get(f"desk.eq.day.{ticket}"), krw=0 if usd else signed, usd=signed if usd else 0,
                   note=ss.get(f"desk.eq.note.{ticket}") or "", flow_id=ticket, today=_today(), lock_timeout=cfg.lock_timeout_sec)
    if not r["ok"]:
        C.flash("error", "적지 못했습니다: " + "; ".join(r["errors"]), FLASH_FLOWS)
        return
    ss["desk.eq.ticket"] = uuid.uuid4().hex[:12]        # 다음 입력은 새 칸에서
    f = {"usd": 0, **r["flow"]}
    C.flash("success", f"{f['date']} {'출금' if signed < 0 else '입금'} {_flow_text(f)}을 적었습니다.", FLASH_FLOWS)


@C.user_change
def _delete(flow_id: str) -> None:
    cfg = service.deps.config()
    r = E.remove_flow(cfg.flows_path, flow_id, lock_timeout=cfg.lock_timeout_sec)
    if not r["ok"]:
        C.flash("error", "지우지 못했습니다: " + "; ".join(r["errors"]), FLASH_FLOWS)
    elif r["removed"]:
        C.flash("info", "입출금 기록 한 건을 지웠습니다.", FLASH_FLOWS)


@C.user_change
def _take(hint_id: str, day: str, krw: int) -> None:
    """힌트를 그 금액 그대로 입출금으로 적는다. 힌트의 id가 곧 입출금의 id라 두 번 눌려도 한 건이다."""
    cfg = service.deps.config()
    r = E.add_flow(cfg.flows_path, day, krw=krw, note="화면이 찾아낸 금액", flow_id=hint_id, lock_timeout=cfg.lock_timeout_sec)
    if not r["ok"]:
        C.flash("error", "적지 못했습니다: " + "; ".join(r["errors"]), FLASH_FLOWS)
    elif not r["duplicate"]:
        C.flash("success", f"{day} {'입금' if krw > 0 else '출금'} {money('KR', krw, sign=True)}을 적었습니다. 금액이 다르면 지우고 직접 적으세요.", FLASH_FLOWS)


@C.user_change
def _skip(hint_id: str) -> None:
    cfg = service.deps.config()
    r = E.dismiss_hint(cfg.flows_path, hint_id, lock_timeout=cfg.lock_timeout_sec)
    if not r["ok"]:
        C.flash("error", "처리하지 못했습니다: " + "; ".join(r["errors"]), FLASH_FLOWS)


def _hints(rep: dict) -> None:
    for h in rep["hints"][:3]:
        with st.container(key=f"desk_eqhint_{C.slug(h['id'])}", border=True):
            st.markdown(md("**입출금이었나요?** " + h["text"]))
            with st.container(horizontal=True):
                st.button("입금으로 기록" if h["krw"] > 0 else "출금으로 기록", key=f"desk.eq.take.{h['id']}", type="primary",
                          on_click=_take, args=(h["id"], h["to"], h["krw"]))
                st.button("입출금 아님", key=f"desk.eq.skip.{h['id']}", on_click=_skip, args=(h["id"],),
                          help="배당·수수료·매매 차이였다면 누르세요. 다시 묻지 않습니다.")
    if len(rep["hints"]) > 3:
        st.caption(f"확인할 것이 {len(rep['hints']) - 3}건 더 있습니다. 위에서부터 정리하면 이어서 보입니다.")


def _form() -> None:
    ticket = ss.setdefault("desk.eq.ticket", uuid.uuid4().hex[:12])
    today = _today()
    with st.container(key="desk_eq_form", border=True):
        st.markdown("**직접 적기**")
        usd = st.checkbox("달러로 넣고 뺀 돈", key="desk.eq.usd", on_change=_touch, help="달러 금액은 그 돈이 처음 잡힌 기록의 환율로 원화에 맞춥니다.")
        with st.form(f"desk.eq.form.{ticket}", border=False):         # 좁은 화면에서는 종류 → 날짜 → 금액 → 메모 순으로 쌓인다
            st.radio("종류", ["입금", "출금"], horizontal=True, key=f"desk.eq.kind.{ticket}")
            a, b = st.columns(2)
            a.date_input("날짜", value=today, max_value=today, key=f"desk.eq.day.{ticket}", format="YYYY-MM-DD")
            if usd:
                b.number_input("금액(달러)", min_value=0.0, value=None, step=10.0, format="%.2f", key=f"desk.eq.amt.{ticket}.usd", placeholder="예: 700")
            else:
                b.number_input("금액(원)", min_value=0.0, value=None, step=10000.0, format="%.0f", key=f"desk.eq.amt.{ticket}.krw", placeholder="예: 1000000")
            st.text_input("메모(선택)", key=f"desk.eq.note.{ticket}", max_chars=60)
            st.form_submit_button("기록", key=f"desk.eq.add.{ticket}", type="primary", on_click=_add, args=(ticket,))
        st.caption("밤 9시 기록 뒤에 넣은 돈은 다음 날 날짜로 적으세요.")


def _flows(rep: dict) -> None:
    st.markdown("#### 입출금 기록")
    st.caption("증권사가 입출금 내역을 주지 않아 직접 적어야 합니다. 적지 않으면 넣은 돈이 수익으로 보입니다.")
    C.show_flash(FLASH_FLOWS)
    _hints(rep)
    for f in reversed(rep["flows"]):
        kind = "출금" if (f["krw"] or f["usd"]) < 0 else "입금"
        about = f" <small>약 {money('KR', abs(f['amount_krw']))}</small>" if f["usd"] and f["amount_krw"] else ""
        with st.container(key=f"desk_eqflow_{C.slug(f['id'])}", horizontal=True, vertical_alignment="center"):
            st.html(f'<div class="dk-eq-flow"><b>{esc(f["date"])}</b> {chip(kind)} <b>{esc(_flow_text(f))}</b>{about}'
                    + (f"<small>{esc(f['note'])}</small>" if f["note"] else "") + (f'<small class="dk-warn">{esc(f["why"])}</small>' if f["why"] else "") + "</div>")
            st.button("삭제", key=f"desk.eq.del.{f['id']}", on_click=_delete, args=(f["id"],))
    if not rep["flows"]:
        st.caption("아직 적은 입출금이 없습니다.")
    _form()


# ---------------------------------------------------------------- 탭
def render() -> None:
    """성과 페이지의 '자산 곡선' 탭. 페이지가 ``C.begin()``으로 띠와 스타일을 깐 뒤에 부른다."""
    cfg = service.deps.config()
    pref = ss.setdefault("desk.eq.pref", {"view": "index", "cur": E.KRW, "back": False})
    st.html(STYLE)
    _recorded()
    C.show_flash(FLASH)
    with st.spinner("기록을 읽는 중…"):
        rep = _load(cfg, bool(pref["back"]))
    if not rep["ok"]:
        st.error(md("자산 기록을 읽을 수 없습니다: " + "; ".join(rep["errors"])))
        return
    cur, usable = pref["cur"], rep["days"]["usable"]
    can_index = len(rep["series"][cur]["rows"]) >= 2
    drawable = {c: sum(p["kind"] != "incomplete" and p[c] is not None for p in rep["points"]) for c in CURS}
    if max(drawable.values()) >= 2:
        _controls(pref, can_index)
    _tiles(rep, cur)
    if usable < 2:
        st.info(EMPTY + (f" (지금 {usable}일)" if usable else "") + ".")
        _record_button(primary=True)
    if drawable[cur] >= 2:
        _charts(rep, pref["view"] if can_index else "amount", cur)
    elif max(drawable.values()) >= 2:       # 되살린 기록뿐인데 그때의 환율을 모르는 경우
        st.caption("이 통화로 바꿔 그릴 환율 기록이 없습니다. 다른 통화를 고르세요.")
    if usable >= 2:
        _figures(rep, cur)
    _flows(rep)
    if usable >= 2:
        _record_button(primary=False)
    for note in rep["notes"]:
        st.caption(md("· " + note))
    st.caption("수익률은 입출금을 뺀 값입니다. 지수는 기록한 날 밤 9시에 맞춥니다(국내는 그날 종가, 미국은 전날 종가). 설명: docs/자산-곡선.md")
