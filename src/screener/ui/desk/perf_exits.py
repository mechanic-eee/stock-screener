"""성과 › 출구 규칙 시험 — 손절·익절·트레일링을 과거에 돌려 본 결과(읽기만).

숫자는 ``backtest/exit_rules_backtest.py``가 쓴 ``exports/exit_rules_summary.json``에서 온다. 화면은 그 파일을 옮겨 적을 뿐
다시 계산하지 않는다. 전체 내용과 한계는 ``docs/출구-규칙-백테스트-2026-12-29.md``.
세션 상태 키는 ``desk.exits.``으로 시작한다.
"""
from __future__ import annotations

import json
from typing import Optional

import streamlit as st

from . import common as C
from .common import esc, md, ss

ROOT = C.CSS.resolve().parents[4]
SUMMARY = ROOT / "exports" / "exit_rules_summary.json"
REPORT_URL = "https://github.com/mechanic-eee/stock-screener/blob/main/docs/출구-규칙-백테스트-2026-12-29.md"
SAMPLE_KEY = "desk.exits.sample"
SAMPLES = {"지난 기간 (1년 보유)": "IS", "그 뒤 기간 (반년 보유)": "OOS"}
TITLES = {"E1": "손절 거리", "E2": "익절", "E3": "트레일링", "E4": "손절 판정과 집행"}
MARKETS = (("KR", "한국"), ("US", "미국"))
# 좁은 화면에서는 표 머리가 사라지고 칸이 세로로 쌓인다 → 칸마다 시장 이름을 붙여 준다
CSS = ("<style>.dk-ph { display: none; } .dk-exits { table-layout: fixed; } .dk-exits th:first-child { width: 24%; }"
       ".dk-exits td:first-child { white-space: normal; }"
       "@media (max-width: 640px) { .dk-ph { display: inline; font-weight: 600; margin-right: .35rem; } }</style>")


@st.cache_data(show_spinner=False, max_entries=2)
def _load(path: str, mtime: float) -> dict:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _p(v: Optional[float], sign: bool = True, digits: int = 0) -> str:
    """소수(0.05) → 퍼센트 글자(+5%)."""
    return C.pct(None if v is None else v * 100, sign=sign, digits=digits)


def _cell(d: dict, experiment: str, arm: str, market: str, sample: str) -> Optional[dict]:
    """그 규칙·시장·기간의 주 지평(지난 기간은 250거래일, 그 뒤 기간은 120거래일) 값."""
    horizon = f"h{d['main']['horizon'][sample]}"
    try:
        return d["experiments"][experiment]["variants"][arm][market][sample][horizon]
    except (KeyError, TypeError):
        return None


def _versus(c: dict, labels: dict) -> str:
    """기준 규칙과의 평균 수익 차이. 95% 구간이 0을 벗어나고 날짜 간 t가 2 이상일 때만 '차이가 보임'이라고 적는다
    (날짜가 11개뿐인 한국은 구간이 실제보다 좁게 나온다 — 보고서 §8)."""
    v = c.get("vs_ref")
    if not v or v.get("mean") is None:
        return ""
    ref = labels.get(v.get("ref"), "기준")
    diff = C.pct(v["mean"] * 100, digits=1) + "p"
    if v.get("ci_lo") is None or v.get("ci_hi") is None:
        return f"{esc(ref)} 대비 {diff} · 날짜가 적어 판정하지 않음"
    known = (v["ci_lo"] > 0 or v["ci_hi"] < 0) and abs(v.get("t") or 0.0) >= 2
    return f"{esc(ref)} 대비 {diff} · " + ("이 기간에서는 차이가 보임" if known else "구분 안 됨")


def tiles_html(d: dict) -> str:
    s25 = {m: _cell(d, "E1", "S25", m, "IS") or {} for m, _ in MARKETS}
    h0 = {m: _cell(d, "E1", "H0", m, "IS") or {} for m, _ in MARKETS}
    gap = {g["market"]: g for g in d.get("gap_losses") or []
           if g.get("arm") == "S25" and g.get("sample") == "IS" and g.get("N") == d["main"]["N"]}
    passed = sum(1 for e in TITLES for v in _verdicts(d["experiments"][e].get("verdict")) if v.get("pass"))
    both = lambda f: " · ".join(f"{ko} {f(m)}" for m, ko in MARKETS)       # noqa: E731
    return (
        '<div class="dk-tiles" style="grid-template-columns:repeat(auto-fit,minmax(11rem,1fr))">'
        f'<div><span>결론</span><b>{"기본값 그대로" if not passed else f"바꿀 후보 {passed}건"}</b>'
        f'<small>미리 정한 기준을 넘은 변경 {passed}건</small></div>'
        f'<div><span>지금 손절이 1년 안에 발동한 비율</span><b>{esc(both(lambda m: _p(s25[m].get("trigger_rate"), sign=False)))}</b>'
        '<small>2.5×ATR · 종가 기준</small></div>'
        f'<div><span>가장 나빴던 5%의 손실</span><b>{esc(both(lambda m: _p(s25[m].get("p5"))))}</b>'
        f'<small>손절이 없으면 {esc(both(lambda m: _p(h0[m].get("p5"))))}</small></div>'
        f'<div><span>손절 한 번의 실제 손실</span><b>{esc(both(lambda m: _r(gap.get(m, {}).get("loss_r_mean"))))}</b>'
        '<small>계획은 1R. 판정한 종가가 이미 손절가 아래라 더 큽니다</small></div></div>')


def _r(v: Optional[float]) -> str:
    return "—" if v is None else f"{abs(v):.1f}R"


def _verdicts(v) -> list[dict]:
    """판정 기록 안에서 '기준 통과 여부(pass)'가 적힌 항목만."""
    if not isinstance(v, dict):
        return []
    return [v] if "pass" in v else [x for sub in v.values() for x in _verdicts(sub)]


def table_html(d: dict, experiment: str, sample: str) -> str:
    variants = d["experiments"][experiment]["variants"]
    labels = {arm: v.get("label", arm) for arm, v in variants.items()}
    body = []
    for arm, v in variants.items():
        cells = []
        for m, ko in MARKETS:
            c = _cell(d, experiment, arm, m, sample)
            if not c:
                cells.append(f'<td><span class="dk-ph">{ko}</span><span class="dk-mute">자료 없음</span></td>')
                continue
            out = c.get("out_rate")
            parts = [f"가장 나쁜 5% {_p(c.get('p5'))}"]
            if out:
                parts.append(f"손절로 끝남 {_p(out, sign=False)}")
            if c.get("held") is not None:
                parts.append(f"평균 {c['held']:.0f}일 보유")
            versus = _versus(c, labels)
            cells.append(f'<td><span class="dk-ph">{ko}</span><b class="{C.tone(round(c.get("mean") or 0, 3))}">평균 {_p(c.get("mean"), digits=1)}</b>'
                         f'<small>{esc(" · ".join(parts))}</small>' + (f"<small>{versus}</small>" if versus else "") + "</td>")
        body.append(f"<tr><td><b>{esc(labels[arm])}</b></td>{''.join(cells)}</tr>")
    head = "".join(f"<th>{ko}</th>" for _, ko in MARKETS)
    return f'<table class="dk-orders dk-exits"><thead><tr><th>규칙</th>{head}</tr></thead><tbody>{"".join(body)}</tbody></table>'


def _dates(d: dict, sample: str) -> str:
    n = {c["market"]: c for c in d.get("coverage") or [] if c.get("sample") == sample and c.get("N") == d["main"]["N"]}
    return " · ".join(f"{ko} {n[m]['dates_used']}개 날짜({n[m]['first_date'][:7]} ~ {n[m]['last_date'][:7]})" for m, ko in MARKETS if m in n)


def render() -> None:
    st.html(CSS)
    if not SUMMARY.exists():
        st.info("아직 시험 결과 파일이 없습니다. `python backtest/exit_rules_backtest.py`를 돌리면 `exports/exit_rules_summary.json`이 생깁니다.")
        return
    try:
        d = _load(str(SUMMARY), SUMMARY.stat().st_mtime)
        top = tiles_html(d)
    except Exception as e:  # noqa: BLE001 — 파일이 깨졌거나 형식이 바뀌었다
        st.error(md(f"시험 결과 파일을 읽지 못했습니다({type(e).__name__}: {e})."))
        return
    n = d["main"]["N"]
    st.markdown("#### 손절·익절 규칙을 과거에 돌려 본 결과")
    st.caption(md(f"과거 분기 말마다 점수 상위 {n}종목을 다음 날 시가에 샀다고 치고, 출구 규칙만 바꿔 가며 일봉으로 다시 돌렸습니다. "
                  "규칙이 언제 발동하는지는 자동 매도 엔진과 같은 코드로 판정했습니다. 내 계좌의 성적이 아니라 규칙끼리의 비교입니다."))
    st.html(top)

    names = list(SAMPLES)
    if ss.get(SAMPLE_KEY) not in names:
        ss[SAMPLE_KEY] = names[0]
    picked = st.segmented_control("기간", names, key=SAMPLE_KEY, label_visibility="collapsed") or names[0]
    sample = SAMPLES[picked]
    note = "점수 가중치를 정할 때 쓴 기간입니다." if sample == "IS" else "점수 가중치를 정한 뒤의 기간입니다. 날짜가 적어 차이를 판정하지 않습니다."
    st.caption(md(f"{_dates(d, sample)} · {d['main']['horizon'][sample]}거래일 보유 · {note}"))

    for e, title in TITLES.items():
        x = d["experiments"].get(e)
        if not x:
            continue
        st.markdown(f"##### {title}")
        st.markdown(md(f"**{x.get('takeaway', '')}**"))
        if x.get("detail"):
            st.caption(md(x["detail"]))
        st.html(table_html(d, e, sample))

    st.markdown("##### 이 숫자를 읽을 때")
    lines = ["'구분 안 됨'은 차이가 없다는 뜻이 아니라 이 자료로는 가리지 못했다는 뜻입니다. 진입 날짜가 적어 작은 차이는 잡히지 않습니다.",
             "R은 처음 건 위험입니다: 진입가에서 손절가(2.5×ATR)까지의 거리. 보통 주가의 10% 안팎입니다.",
             *(d.get("caveats") or [])]
    st.markdown(md("\n".join(f"- {t}" for t in lines)))
    st.caption(md(f"전체 표와 방법: [출구 규칙 백테스트 보고서]({REPORT_URL}) (`docs/출구-규칙-백테스트-2026-12-29.md`)"))
