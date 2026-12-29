"""성과 › 세금 원장 — 올해 실현 손익, 공제까지 남은 금액, 귀속 마감(참고용).

읽기만 한다. 계산은 ``screener.tax``가 하고, 여기서는 원장(``cfg.ledger_path``)과 환율을 읽어 넘긴다.
성과 페이지가 탭 안에서 ``render()``를 부른다(페이지 첫머리의 ``C.begin``은 페이지의 몫이다).
세션 상태 키는 ``desk.tax.``으로 시작한다.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import date

import streamlit as st

from screener import fx as fxmod
from screener import tax
from screener.trading import service
from screener.trading.bars import PriceInfraBars
from screener.trading.store import StoreError, read_json

from . import common as C
from .common import chip, esc, md, ss, tone

YEAR_KEY = "desk.tax.year"
FX_WAIT_SEC = 6.0           # 화면이 환율 이력을 기다리는 한도(그 뒤는 '환율 없음'으로 표시하고 먼저 그린다)
# 누적선은 앱의 첫 번째 차트 색 하나(.streamlit/config.toml). 빨강·파랑은 이 화면에서 이익·손실의 뜻이라 쓰지 않는다
LINE = "#10b981"
INK = {"light": ("#191919", "#666666", "#ffffff"), "dark": ("#efefef", "#9c9c9c", "#0e1117")}     # 글자, 보조선, 바탕
# 요약 3칸: 넓으면 한 줄, 휴대폰에서는 첫 칸을 한 줄로 쓰고 나머지 둘을 나란히
TILE_CSS = "<style>@media (max-width: 640px) { .dk-tax-tiles > div:first-child { grid-column: 1 / -1; } }</style>"


# ---------------------------------------------------------------- 읽기
def _trades(path) -> list:
    data = read_json(path, {"trades": []})
    trades = data.get("trades", []) if isinstance(data, dict) else None
    if not isinstance(trades, list):
        raise StoreError(f"{path.name} 구조가 예상과 다릅니다(trades 목록이 없음)")
    return trades


@st.cache_data(ttl=1800, max_entries=2, show_spinner=False)
def _market_closes(day: str) -> list:
    return fxmod.market_closes(today=date.fromisoformat(day))


def _closes(today: date) -> list:
    """시장 환율 종가. 시세를 주입한 시험·캡처에서는 읽지 않는다(service._fx와 같은 규칙)."""
    if service.deps.bars is not None and not isinstance(service.deps.bars, PriceInfraBars):
        return []
    ex = ThreadPoolExecutor(max_workers=1)
    try:
        out = ex.submit(_market_closes, today.isoformat()).result(timeout=FX_WAIT_SEC)
    except Exception:  # noqa: BLE001 — 늦거나 실패하면 환율 없이 그린다(줄마다 표시된다)
        out = []
    finally:
        ex.shutdown(wait=False, cancel_futures=True)
    if not out:
        _market_closes.clear()          # 빈 결과를 30분 동안 붙들고 있지 않는다
    return out


def _report(cfg, trades: list, year: int, today: date) -> dict:
    hist = fxmod.History(_closes(today), fxmod.read_overrides(cfg.ledger_path.parent / fxmod.FX_FILE), asof=today)
    fallback = hist.latest
    if fallback is None:                # 시장 환율을 못 읽었다 → 장부에 적힌 값 → 기본값
        try:
            fallback = fxmod.sane((read_json(cfg.book_path, {}) or {}).get("usdkrw"))
        except (StoreError, AttributeError):
            fallback = None
    return tax.report(trades, year, fx_on=hist.on, fallback_fx=fallback or service.DEFAULT_FX, today=today)


# ---------------------------------------------------------------- 그리기
def tiles_html(rep: dict, today: date) -> str:
    t, dl, year = rep["totals"], rep["deadline"], rep["year"]
    this = "올해" if year == today.year else f"{year}년"
    split = f"해외 {tax.won(t['us_total_krw'], sign=True)}({tax.usd(t['us_total_usd'], sign=True)})"
    split += f" · 국내 {tax.won(t['kr_total_krw'], sign=True)}(비과세)" if t["n_kr"] else f" · 매도 {t['n_us']}건"
    if t["exemption_left_krw"] >= 0:
        duty = ("공제까지 남은 금액", "", tax.won(t["exemption_left_krw"]), f"해외에서 이만큼 더 벌어도 세금 0원(연 {tax.EXEMPTION_KRW // 10_000}만원 공제)")
    else:
        duty = ("예상 세금", "dk-warn", tax.won(t["est_tax_krw"]), f"공제 {tax.EXEMPTION_KRW // 10_000}만원을 넘은 {tax.won(t['taxable_krw'])}의 {tax.TAX_RATE * 100:.0f}%")
    if year != today.year:
        left = dl["window"]
    elif dl["passed"]:
        left = "지났습니다. 지금 파는 것은 내년 귀속입니다"
    else:
        left = f"{dl['window']} · 남은 미국 거래일 {dl['days_left']}일"
    return (
        '<div class="dk-tiles dk-tax-tiles" style="grid-template-columns:repeat(auto-fit,minmax(9.5rem,1fr))">'       # 3칸 · 좁으면 2칸
        f'<div><span>{this} 실현 손익</span><b class="{tone(round(t["realized_krw"]))}">{tax.won(t["realized_krw"], sign=True)}</b><small>{esc(split)}</small></div>'
        f'<div><span>{duty[0]}</span><b class="{duty[1]}">{duty[2]}</b><small>{esc(duty[3])}</small></div>'
        f'<div><span>{this} 귀속 마감(추정)</span><b>{esc(dl["label"])}</b><small>{esc(left)}</small></div></div>')


def _theme() -> str:
    try:
        return "dark" if st.context.theme.type == "dark" else "light"
    except Exception:  # noqa: BLE001
        return "light"


def cumulative_chart(rep: dict, today: date, mode: str = "light"):
    """해외(과세 대상) 누적 실현 손익: 결제일마다 오르내리는 계단선 + 기본공제 기준선. 해외 매도가 없으면 None."""
    pts = [s for s in rep["series"] if s["market"] == "US"]
    if not pts:
        return None
    import altair as alt
    import pandas as pd

    year, (ink, soft, paper) = rep["year"], INK[mode]
    end = min(today, date(year, 12, 31)) if year == today.year else date(year, 12, 31)
    end = max(end, date.fromisoformat(pts[-1]["date"]))
    path = pd.DataFrame([{"결제일": f"{year}-01-01", "누적": 0.0}] + [{"결제일": s["date"], "누적": s["taxable_krw"]} for s in pts]
                        + [{"결제일": end.isoformat(), "누적": pts[-1]["taxable_krw"]}])
    dots = pd.DataFrame([{"결제일": s["date"], "누적": s["taxable_krw"], "종목": s["name"], "이번 손익": s["gain_krw"]} for s in pts])
    x = alt.X("결제일:T", title=None, scale=alt.Scale(domain=[f"{year}-01-01", f"{year}-12-31"]),
              axis=alt.Axis(format="%-m월", tickCount="month", grid=False, labelOverlap=True))
    levels = [0.0, float(tax.EXEMPTION_KRW)] + [s["taxable_krw"] for s in pts]
    lo, hi, now = min(levels), max(levels), pts[-1]["taxable_krw"]
    room = (hi - lo) * 0.12              # 끝 값의 글과 기준선 이름이 그림 밖으로 나가지 않게 위아래 여유
    y = alt.Y("누적:Q", title=None, scale=alt.Scale(domain=[lo - (room if lo < 0 else 0), hi + room], nice=False),
              axis=alt.Axis(labelExpr="datum.value == 0 ? '0' : format(datum.value / 10000, ',') + '만'", tickCount=5))
    tip = [alt.Tooltip("결제일:T", format="%Y-%m-%d"), "종목:N", alt.Tooltip("이번 손익:Q", format="+,.0f"), alt.Tooltip("누적:Q", format="+,.0f")]
    line = alt.Chart(path).mark_line(interpolate="step-after", strokeWidth=2, color=LINE).encode(x=x, y=y)
    mark = alt.Chart(dots).mark_point(filled=True, size=64, opacity=1, color=LINE).encode(x=x, y=y)
    hit = alt.Chart(dots).mark_point(filled=True, size=600, opacity=0).encode(x=x, y=y, tooltip=tip)      # 손가락으로도 짚이게 넓은 자리
    # 끝 값의 글: 선의 끝이 왼쪽에 있으면 오른쪽으로 적고, 마지막에 내려왔으면(바로 위에 앞 계단이 있다) 선 아래에 적는다
    late, fell = end.month > 6, len(pts) > 1 and now < pts[-2]["taxable_krw"] and now - lo > room
    put = dict(align="right" if late else "left", dx=-6 if late else 6, dy=15 if fell else -9, fontWeight=600)
    last = alt.Chart(pd.DataFrame([{"결제일": end.isoformat(), "누적": now, "글": tax.won(now, sign=True)}])).encode(x=x, y=y, text="글:N")
    last = last.mark_text(**put, stroke=paper, strokeWidth=4, strokeJoin="round") + last.mark_text(**put, color=ink)     # 선과 겹쳐도 읽히게 바탕색 테두리
    limit = pd.DataFrame([{"결제일": f"{year}-01-01", "누적": float(tax.EXEMPTION_KRW), "글": f"기본공제 {tax.EXEMPTION_KRW // 10_000}만원"}])
    rule = alt.Chart(limit).mark_rule(strokeDash=[6, 4], strokeWidth=1.5, color=soft).encode(y=y)
    name = alt.Chart(limit).mark_text(align="left", dx=4, dy=11, color=soft).encode(x=x, y=y, text="글:N")
    return (rule + name + line + mark + last + hit).properties(height=250)


def _row(r: dict) -> str:
    us = r["market"] == "US"
    money = (lambda v, sign=False: tax.usd(v, sign)) if us else (lambda v, sign=False: tax.won(v, sign))
    when = f"<b>{C.day(r['settle_date'])}</b>{' <span class=dk-mute>추정</span>' if r['settle_estimated'] else ''}<small>체결 {C.day(r['date'])}</small>"
    qty = C.shares_text(r["qty"])
    gain = f"<span class='{tone(r['gain'])}'>{money(r['gain'], True)}</span>" + (f" <span class='dk-mute'>({C.pct(r['pct'])})</span>" if r["pct"] is not None else "")
    fees = f"<small>수수료·세금 {money(r['fees'])}</small>" if r["fees"] else ""
    rate = f"매도 {r['fx_sell']:,.1f}<small>원가 {r['fx_buy']:,.1f}</small>" if us else "<span class='dk-mute'>원화 거래</span>"
    flags = "".join(chip(tax.FLAGS[f][0], "amber" if f in ("fx_missing", "no_cost") else "gray", tax.FLAGS[f][1]) for f in r["flags"])
    return (f"<tr><td>{when}</td><td><b>{esc(r['name'])}</b><small>{esc(r['ticker'])} · {qty}</small></td><td>{gain}{fees}</td>"
            f"<td>{rate}</td><td><b class='{tone(round(r['gain_krw']))}'>{tax.won(r['gain_krw'], sign=True)}</b></td>"
            f"<td>{'' if us else chip('비과세', 'blue', '국내 상장주식(소액주주)은 세금 계산에서 뺍니다')}{flags}</td></tr>")


def table_html(rep: dict) -> str:
    """건별 표(최근 결제일부터). 좁은 화면에서는 desk.css가 한 건을 한 묶음으로 쌓는다."""
    return ('<table class="dk-orders"><thead><tr><th>결제일</th><th>종목</th><th>손익</th><th>환율</th><th>손익(원)</th><th>표시</th></tr></thead><tbody>'
            + "".join(_row(r) for r in reversed(rep["rows"])) + "</tbody></table>")


def _notes(rep: dict) -> None:
    lines = [f"- **{a['label']} {a['count']}건** — {a['why']}" for a in rep["approx"]] + [f"- {n}" for n in rep["notes"]]
    st.markdown(md("##### 근사로 계산한 부분\n" + "\n".join(lines)))
    st.caption(md(f"{rep['disclaimer']} 세율 22%(지방세 포함)·연 250만원 공제·손실은 다음 해로 넘어가지 않음 — 계산 방법은 docs/세금-원장.md"))


def render() -> None:
    cfg, today = service.deps.config(), C.now().astimezone(C.KST).date()
    try:
        trades = _trades(cfg.ledger_path)
        rep = _report(cfg, trades, today.year, today)
    except StoreError as e:
        st.error(md(f"실현손익 원장을 읽을 수 없습니다: {e}"))
        return
    if not rep["years"]:
        dl = rep["deadline"]
        st.info(md("아직 실현한 매도가 없습니다. 자동 매도가 체결되면 여기에 쌓이고, 직접 판 것은 `decide.py --action 청산`으로 기록하면 들어옵니다."))
        st.caption(md(f"{today.year}년 귀속 마감(추정): {dl['label']}, {dl['window']}. 증권사마다 다릅니다. {rep['disclaimer']}"))
        return
    years = sorted({today.year, *rep["years"]}, reverse=True)
    if ss.get(YEAR_KEY) not in years:
        ss[YEAR_KEY] = today.year
    year = st.selectbox("귀속 연도", years, key=YEAR_KEY, format_func=lambda v: f"{v}년", width=160,
                        help="결제일이 속한 해입니다. 연말에 판 것은 다음 해로 넘어갈 수 있습니다.")
    if year != today.year:
        rep = _report(cfg, trades, year, today)
    st.html(TILE_CSS)
    st.html(tiles_html(rep, today))
    if not rep["rows"]:
        st.info(f"{year}년에 귀속되는 매도가 없습니다.")
    else:
        chart = cumulative_chart(rep, today, _theme())
        if chart is not None:
            st.markdown("##### 누적 실현 손익 (해외, 원)")
            st.altair_chart(chart, width="stretch")
            st.caption("결제일 기준입니다. 점선을 넘은 금액에 세금이 붙습니다. 국내주식은 넣지 않았습니다.")
        st.markdown(f"##### 매도 {len(rep['rows'])}건")
        st.html(table_html(rep))
    _notes(rep)
