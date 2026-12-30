"""트레이딩 화면 공통: 상단 띠·킬 스위치·표시 형식·시세 캐시·대화상자.

화면은 ``screener.trading.service``만 부른다. 발동 조건과 경고 문구는 여기서 만들지 않는다
(``rules.level_warnings``와 파사드가 돌려준 문구를 그대로 보인다).

세션 상태 키는 전부 ``desk.``으로 시작한다. 입력 위젯의 값은 초안·티켓 dict이 주인이고, 위젯 키에는
매 실행마다 그 값을 먼저 써 넣는다. 그래서 다른 페이지에 다녀와도 입력이 남고, 종목을 바꿔도 앞 종목의
값이 섞이지 않는다.
"""
from __future__ import annotations

import functools
import html
import time
import uuid
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Callable, Optional

import streamlit as st
from streamlit.runtime.scriptrunner import get_script_run_ctx

from screener.trading import market_hours as mh
from screener.trading import service, ticks

ss = st.session_state
esc = html.escape
KST = mh.TZ["KR"]
CSS = Path(__file__).with_name("desk.css")
MARKET_KO = {"US": "미국장", "KR": "국내장"}
KIND_KO = {"stop": "손절", "tp": "익절", "protect": "보호주문"}
BROKER = "토스증권"
PRICE_WAIT_SEC = 8.0            # 화면이 느린 시세를 기다리는 한도(그 뒤는 가격 없이 먼저 그린다)
CONFIRM_TTL_SEC = 60.0          # 이보다 오래된 확인 창의 버튼은 듣지 않는다
BAND_REFRESH_SEC = 30           # 열어 둔 화면이 "감시 실행 중" 같은 옛 상태를 계속 보이지 않게 띠를 다시 읽는 주기
MODE_LINE = {"paper": ("🧪 페이퍼", "가상 체결, 실제 주문 없음", "paper"),
             "mock": ("🧷 모의투자", "모의 서버, 실제 돈이 아닙니다", "mock"),
             "live": ("🔴 실전", "실제 돈으로 주문됩니다", "live")}


# ---------------------------------------------------------------- 형식
def md(text) -> str:
    """st.markdown·st.warning용. ``$``가 둘이면 수식으로 읽히므로 막는다."""
    return str(text).replace("$", "\\$").replace("~", "\\~")


def price(market: str, v) -> str:
    return "—" if v is None else ticks.fmt_price(market, v)


def money(market: str, v, sign: bool = False, cents: Optional[bool] = None) -> str:
    """금액. 달러는 $1,000 미만만 센트까지(``cents``로 강제). 음수는 − 부호."""
    if v is None:
        return "—"
    if market == "KR":
        r, txt = round(v), f"{abs(round(v)):,.0f}원"
    else:
        c = abs(v) < 1000 if cents is None else cents
        r = round(v, 2 if c else 0)
        txt = f"${abs(r):,.{2 if c else 0}f}"
    return ("−" if r < 0 else "+" if sign and r > 0 else "") + txt


def pct(v, sign: bool = True, digits: int = 1) -> str:
    if v is None:
        return "—"
    r = round(v, digits)
    return ("−" if r < 0 else "+" if sign and r > 0 else "") + f"{abs(r):.{digits}f}%"


def tone(v) -> str:
    return "" if not v else "dk-up" if v > 0 else "dk-down"


def day(v) -> str:
    """2026-03-02 → 26-03-02"""
    return str(v)[2:10] if v else ""


def stamp(iso: Optional[str]) -> str:
    """ISO 시각 → 한국시간 12/21 21:00"""
    return f"{datetime.fromisoformat(iso).astimezone(KST):%m/%d %H:%M}" if iso else "—"


def chip(text: str, color: str = "gray", title: str = "") -> str:
    return f'<span class="dk-chip dk-c-{color}"' + (f' title="{esc(title)}"' if title else "") + f">{esc(text)}</span>"


def shares_text(v) -> str:
    """수량. 소수점 보유(미국 주식)도 있다: 40 → 40주, 10.5 → 10.5주"""
    return f"{v:,}주" if isinstance(v, int) else f"{float(v or 0):,.6f}".rstrip("0").rstrip(".") + "주"


def home(path) -> str:
    """화면에 보이는 경로. 사용자 폴더는 ~로 줄인다(PowerShell의 cd도 알아듣는다)."""
    p, h = str(path), str(Path.home())
    return "~" + p[len(h):] if p.lower().startswith(h.lower()) else p


def slug(key: str) -> str:
    """CSS 클래스로 쓸 이름. BRK.B와 BRK-B가 겹치지 않게 한다."""
    return "".join(c if c.isalnum() else {".": "-d-", "-": "-h-"}.get(c, "_") for c in key)


def now() -> datetime:
    return service.deps.clock()


# ---------------------------------------------------------------- 읽기(짧은 캐시)
def _files() -> tuple:
    """장부·상태·저널이 바뀌면 달라지는 값. 저장·주문·21시 점검 뒤에는 캐시가 저절로 비켜난다."""
    cfg = service.deps.config()
    out: list = [cfg.mode, str(cfg.data_dir), ss.get("desk.nonce", 0)]
    for p in (cfg.book_path, cfg.state_path, cfg.journal_path, cfg.portfolio_path, cfg.account_state_path):
        try:
            s = p.stat()
            out.append((s.st_mtime_ns, s.st_size))
        except OSError:
            out.append(None)
    return tuple(out)


@st.cache_data(ttl=60, max_entries=16, show_spinner=False)
def _portfolio(files: tuple) -> dict:
    return service.portfolio(price_timeout=PRICE_WAIT_SEC)


@st.cache_data(ttl=300, max_entries=32, show_spinner=False)
def _history(where: tuple, market: str, ticker: str, price_date: Optional[str]):
    return service.price_history(market, ticker)


@st.cache_data(ttl=60, max_entries=64, show_spinner=False)
def _lookup(where: tuple, market: str, ticker: str) -> dict:
    return service.lookup(market, ticker)


@st.cache_data(ttl=60, max_entries=8, show_spinner=False)
def _sync(files: tuple) -> dict:
    return service.sync_preview()


_pool = ThreadPoolExecutor(max_workers=6, thread_name_prefix="desk")
_jobs: dict[str, Future] = {}           # 뒤에서 도는 긴 작업. 화면이 중간에 다시 그려져도 결과를 잃지 않는다


def _patiently(fn: Callable, *args):
    return _wait(_pool.submit(fn, *args))


def _wait(job: Future):
    """뒤에서 도는 일을 기다린다. 기다리는 동안 화면에 계속 말을 걸어 두어야 Streamlit이 그 사이의
    클릭([전체 정지])을 바로 처리한다 — 그냥 기다리면 일이 끝날 때까지 정지가 밀린다."""
    slot = None
    while True:
        try:
            return job.result(timeout=0.15)
        except TimeoutError:
            if job.done():
                raise
            slot = slot or st.empty()
            slot.empty()


def start_job(name: str, fn: Callable, *args) -> None:
    """콜백에서 오래 걸리는 일(점검·연결 확인)을 시작한다. 결과는 본문의 finish_job이 받는다."""
    token = uuid.uuid4().hex
    _jobs[token] = _pool.submit(fn, *args)
    ss[f"desk.job.{name}"] = token


def finish_job(name: str):
    """시작한 일이 있으면 끝날 때까지 기다려 결과를 한 번 돌려준다. 없으면 None."""
    token = ss.get(f"desk.job.{name}")
    if token not in _jobs:
        return None
    r = _wait(_jobs[token])
    _jobs.pop(token, None)
    del ss[f"desk.job.{name}"]
    return r


def portfolio(patient: bool = False) -> dict:
    """``patient``는 페이지 본문의 첫 조회에만(콜백에서는 화면에 쓸 수 없다)."""
    files = _files()
    pf = _patiently(_portfolio, files) if patient else _portfolio(files)
    if not pf.get("ok") or any(p["price"] is None for p in pf["positions"]):
        _portfolio.clear(files)         # 불완전한 결과를 1분 동안 붙들고 있지 않는다
    return pf


def history(p: dict):
    """차트용 일봉. 읽지 못했으면 None(차트가 '시세 없음'을 그린다)."""
    df = _history(_files()[:3], p["market"], p["ticker"], p["price_date"])
    return None if df is None or df.empty else df


def lookup(market: str, ticker: str) -> dict:
    where = _files()[:3]
    r = _patiently(_lookup, where, market, ticker)
    if not r.get("ok"):
        _lookup.clear(where, market, ticker)
    return r


def sync(patient: bool = False) -> dict:
    files = _files()
    r = _patiently(_sync, files) if patient else _sync(files)
    if not r.get("ok"):
        _sync.clear(files)
    return r


RECHECK_SEC = 120.0         # 열어 둔 화면을 다시 그릴 때 증권사에 주문 상태를 다시 묻는 간격(다른 화면에서 넘어오면 바로 묻는다)
RECHECK_RETRY_SEC = 15.0    # 다른 점검이 도는 중이라 묻지 못했을 때 다시 해 보는 간격
RECHECK_SHOW = 4            # 방금 확인한 내용으로 보여 줄 줄 수


def recheck(url_path: str) -> None:
    """화면을 열 때, 그리고 열어 둔 화면을 RECHECK_SEC 뒤에 다시 그릴 때 걸려 있는 주문의 상태를 증권사에 다시 묻는다.

    증권사 앱에서 멈추거나 바꾼 보호주문과 그 사이의 체결이 21시 점검을 기다리지 않고 보인다. 주문·취소는 하지 않는다.
    확인 창이 떠 있는 동안에는 묻지 않는다(읽고 있는 내용이 그 아래에서 바뀌지 않게). 결과는 show_recheck가 그린다.
    가만히 열어 둔 화면은 스스로 다시 묻지 않는다 — 띠의 주기적 새로고침은 이 함수까지 오지 않는다."""
    last = ss.get("desk.asked") or {}
    age = (now() - last["at"]).total_seconds() if last else -1.0
    if (last.get("page") == url_path and 0 <= age < (RECHECK_RETRY_SEC if last.get("busy") else RECHECK_SEC)) or "desk.dlg" in ss:
        return
    r = _patiently(service.recheck_orders)
    # 20초 안에 다시 열면 service가 묻지 않는다. 이 세션이 바로 그 확인에서 본 것만 이어서 보여 준다(다른 탭이 물은 것은 여기에 없다)
    same = bool(r.get("ok")) and r.get("why") == "recent" and r.get("at") == last.get("asked")
    ss["desk.asked"] = {"page": url_path, "at": now(), "asked": r.get("at"), "busy": r.get("why") == "busy",
                        "events": list((last if same else r).get("events") or []), "files": last.get("files") if same else None,
                        "unsynced": list(r.get("unsynced") or []), "errors": [] if r.get("ok") else list(r.get("errors") or [])}


def show_recheck(names: Optional[dict] = None) -> None:
    """recheck가 찾은 것: 새로 알게 된 일(체결·앱에서 바뀐 보호주문)과, 증권사가 답하지 않은 종목.

    새로 알게 된 일은 그 뒤 장부·상태·주문 기록이 바뀌면(저장, 다시 걸기, 점검) 더 보여 주지 않는다 — 이미 처리한 일을
    '방금 확인'이라고 계속 말하지 않게. 지금의 상태는 아래의 다른 경고들이 말한다."""
    r = ss.get("desk.asked") or {}
    names, events = names or {}, list(r.get("events") or [])
    if events:
        cur = _files()
        if r.get("files") not in (None, cur):
            events = []
        if r.get("files") != cur or not events:
            ss["desk.asked"] = {**r, "events": events, "files": cur if events else None}
    for e in events[:RECHECK_SHOW]:
        (st.warning if e.get("level") in ("error", "trigger") else st.info)(md(f"**증권사에서 방금 확인({stamp(r.get('asked'))})** · {e['text']}"))
    if len(events) > RECHECK_SHOW:
        st.caption(f"방금 확인한 내용이 {len(events) - RECHECK_SHOW}건 더 있습니다. 다음 점검의 텔레그램 알림에 모두 들어갑니다.")
    if r.get("errors") or r.get("unsynced"):
        who = ", ".join(names.get(k) or k.split(":", 1)[-1] for k in r.get("unsynced") or [])
        st.warning(md("**증권사에서 주문 상태를 확인하지 못했습니다.** 아래의 보호주문·주문 상태는 마지막으로 확인한 내용입니다"
                      + (f"({who})" if who else "") + (": " + "; ".join(r["errors"]) if r.get("errors") else ".")))


def refresh() -> None:
    """[시세 새로고침]"""
    service.refresh_prices()
    ss["desk.nonce"] = ss.get("desk.nonce", 0) + 1


def position(key: str) -> Optional[dict]:
    return next((p for p in portfolio().get("positions", []) if p["key"] == key), None)


# ---------------------------------------------------------------- 결과 알림
def flash(kind: str, text: str, where: str = "top") -> None:
    """다음 실행에서 한 번 보인다. kind: success | info | warning | error.
    ``where="detail"``은 누른 버튼 근처(차트 아래)에 보인다 — 화면 맨 위는 스크롤에 가려 안 보일 수 있다."""
    ss.setdefault("desk.flash", []).append((kind, text, where))


def show_flash(where: str = "top") -> None:
    box = ss.pop("desk.flash", [])
    for kind, text, place in box:
        if place == where:
            getattr(st, kind)(md(text))
    rest = [x for x in box if x[2] != where]
    if rest:
        ss["desk.flash"] = rest


# ---------------------------------------------------------------- 위젯 콜백
def _partial_run() -> bool:
    return bool(getattr(get_script_run_ctx(), "fragment_ids_this_run", None))


def user_change(fn: Callable) -> Callable:
    """위젯의 on_change에 쓴다. 상단 띠의 주기적 새로고침도 화면의 위젯 값을 모두 싣고 와서, 느린 PC에서는 사람이 방금
    바꾼 값이 그 부분 실행에 먼저 실려 온다(뒤따라온 전체 요청은 이미 아는 값이라 콜백을 부르지 않는다). 그래서 부분 실행에서
    처리했으면 띠가 화면 전체를 다시 그리게 표시한다. 그러지 않으면 누른 것이 화면에 나타나지 않는다(2026-12-23 재현)."""
    @functools.wraps(fn)
    def run(*a, **k):
        fn(*a, **k)
        if _partial_run():
            ss["desk.redraw"] = True
    return run


# ---------------------------------------------------------------- 대화상자
# 열린 창은 세션 상태 한 칸(desk.dlg)이다. 확인 버튼은 콜백에서 take()로 그 칸을 비우며 꺼내므로
# 두 번 눌리거나 rerun이 겹쳐도 처리는 한 번뿐이다.
def asking(**same) -> bool:
    """같은 것을 이미 묻고 있는가. 스크립트가 되돌려 놓은 위젯(승인 전의 방식 라디오)의 옛 값이 한 번 더 도착해
    똑같은 창이 새로 생기면, 눈앞에 보이는 창은 첫 클릭이 먹지 않는다."""
    d = ss.get("desk.dlg")
    return bool(d) and all(d.get(k) == v for k, v in same.items())


def open_dialog(kind: str, **data) -> None:
    ss["desk.dlg"] = {"kind": kind, "id": uuid.uuid4().hex[:10], "at": time.time(), **data}


def close_dialog() -> None:
    ss.pop("desk.dlg", None)


def peek(dlg_id: str) -> Optional[dict]:
    d = ss.get("desk.dlg")
    return d if d and d["id"] == dlg_id else None


def take(dlg_id: str) -> Optional[dict]:
    return ss.pop("desk.dlg") if peek(dlg_id) else None


def show_dialog(table: dict[str, tuple[Callable[[dict], str], Callable[[dict], None]]]) -> None:
    """페이지 끝에서 한 번 부른다. ``table``: 종류 → (제목 함수, 본문 함수)."""
    d = ss.get("desk.dlg")
    if not d:
        return
    spec = {**COMMON_DIALOGS, **table}.get(d["kind"])
    if spec is None:                    # 다른 페이지의 창
        close_dialog()
        return
    title, body = spec

    @st.dialog(md(title(d)), width="medium", on_dismiss=close_dialog)
    def box():
        if peek(d["id"]) is None:       # 콜백이 처리했거나 다음 창으로 넘어갔다
            st.rerun()
        body(ss["desk.dlg"])

    box()


def buttons(d: dict, cancel: str, ok: str, on_ok: Callable, *args, disabled: bool = False, prefer_cancel: bool = False) -> None:
    """[취소] [확인]. ``prefer_cancel``이면 취소가 강조된 기본 선택이다."""
    a, b = st.columns(2)
    a.button(cancel, key=f"desk.no.{d['id']}", width="stretch", type="primary" if prefer_cancel else "secondary", on_click=close_dialog)
    b.button(md(ok), key=f"desk.yes.{d['id']}", width="stretch", type="secondary" if prefer_cancel else "primary",
             disabled=disabled, on_click=on_ok, args=(d["id"], *args))


def consent(d: dict, text: str, name: str = "ok") -> bool:
    """실전에서만 묻는 동의 체크. 콜백은 agreed()로 다시 확인한다."""
    return st.checkbox(md(text), key=f"desk.{name}.{d['id']}")


def agreed(dlg_id: str, name: str = "ok") -> bool:
    return ss.get(f"desk.{name}.{dlg_id}") is True


# ---------------------------------------------------------------- 상단 띠
def daily_due(at: datetime) -> datetime:
    """지금까지 돌았어야 하는 가장 최근 평일 21시 점검(시작 뒤 30분은 기다려 준다)."""
    due = at.astimezone(KST).replace(hour=21, minute=0, second=0, microsecond=0)
    if at < due + timedelta(minutes=30):
        due -= timedelta(days=1)
    while due.weekday() >= 5:
        due -= timedelta(days=1)
    return due


def daily_late(s: dict) -> bool:
    """돌던 점검이 멈췄는가. 한 번도 돈 적이 없으면 멈춘 것이 아니다(first_daily가 안내한다)."""
    d = s["last_daily"]
    return bool(d) and datetime.fromisoformat(d["at"]) < daily_due(now())


def first_daily(at: datetime) -> str:
    """아직 한 번도 돌지 않았을 때: 첫 점검이 언제인가(평일 21시)."""
    kst = at.astimezone(KST)
    d = kst.replace(hour=21, minute=0, second=0, microsecond=0)
    while d <= kst or d.weekday() >= 5:
        d += timedelta(days=1)
    when = {0: "오늘", 1: "내일"}.get((d.date() - kst.date()).days, f"{d:%m/%d}({'월화수목금토일'[d.weekday()]})")
    return f"{when} 21시"


def broker_line(s: dict) -> tuple[str, bool]:
    """(문구, 정상 여부). 연결 확인은 엔진 페이지에서 누를 때만 한다."""
    if s["mode"] == "paper":
        return f"{BROKER} 미연결", True
    ping = ss.get("desk.ping")
    if s["config_errors"]:
        return f"{BROKER} 미연결", False
    if ping and ping["mode"] == s["mode"]:
        return (f"{BROKER} 연결됨({ping['at']} 확인)", True) if ping["ok"] else (f"{BROKER} 연결 실패", False)
    return f"{BROKER} 설정됨(연결 점검 전)", True


def server(s: dict) -> str:
    """보호주문을 지키는 곳. 페이퍼는 흉내일 뿐이라 진짜 서버에 걸린 것처럼 부르지 않는다."""
    return "토스 서버" if s["mode"] == "live" else "토스 서버(가상)"


def can(s: dict, what: str, market: str) -> bool:
    """증권사 능력표(status의 caps)에 그 기능이 있는가."""
    return bool(((s["broker"].get("caps") or {}).get(what) or {}).get(market))


def exit_when(s: dict, market: str) -> tuple[str, bool]:
    """종가로 판정한 매도가 언제 나가는가 → (문구, 장 시작 때 감시가 켜져 있어야 하나)."""
    if s["broker"].get("caps") is None:
        return "다음 거래일에", False
    if can(s, "next_open_market", market):
        return "다음 거래일 시초에", False
    if can(s, "close_auction_limit", market):
        return "다음 거래일 종가에", False
    return ("다음 거래일 장 시작에", False) if can(s, "next_open_limit", market) else ("다음 장이 열릴 때", True)


def _kill_on() -> None:
    r = service.set_kill(True)
    if not r["ok"]:
        flash("error", "정지하지 못했습니다: " + "; ".join(r["errors"]))


@user_change
def _kill_reason() -> None:
    r = service.set_kill(True, ss.get("desk.kill_reason", ""))
    if not r["ok"]:
        flash("error", "사유를 적지 못했습니다: " + "; ".join(r["errors"]))


def _band(s: dict) -> None:
    with st.container(key="desk_band", horizontal=True, vertical_alignment="center"):
        _band_line(s)
        # 이 버튼은 fragment 밖에 둔다: fragment 안의 클릭은 진행 중인 실행(시세 조회)이 끝나야 처리된다
        if not s["kill"]["on"]:
            with st.container(key="desk_stop", width="content"):
                st.button("⛔ 전체 정지", key="desk.kill", on_click=_kill_on,
                          help="누르면 바로 멈춥니다(확인 없음). 자동 매도와 새 주문이 나가지 않고, 이미 나간 주문은 그대로입니다.")


def _band_line(s: dict) -> None:
    """띠의 글은 주기적으로 다시 읽는다. 정지·감시·점검 상태가 밖에서(CLI, 21시 점검) 바뀌었으면 화면 전체를 새로
    그린다. 확인 창이 열려 있는 동안에는 주기를 멈춰 창과 섞이지 않게 한다."""
    mark = lambda x: (x["kill"], x["watch"]["running"], x["last_daily"], x["config_errors"])       # noqa: E731
    first = [s]

    @st.fragment(run_every=None if "desk.dlg" in ss else BAND_REFRESH_SEC)
    def line():
        if ss.pop("desk.redraw", False):
            st.rerun()
        cur = first.pop() if first else service.status()
        if "mode" in cur:
            if mark(cur) != mark(s) and "desk.dlg" not in ss:
                st.rerun()
            st.html(_band_html(cur))

    line()


def _band_html(s: dict) -> str:
    name, sub, cls = MODE_LINE.get(s["mode"], MODE_LINE["paper"])
    if s["config_errors"]:
        name, sub, cls = f"⚠️ 설정 오류 ({name})", "주문이 나가지 않습니다", "cfg"
    d, (broker, broker_ok) = s["last_daily"], broker_line(s)
    facts = [("마지막 점검 " + stamp(d["at"]) + ("" if d["ok"] else " (오류)") if d else f"첫 점검 {first_daily(now())}", daily_late(s) or bool(d and not d["ok"])),
             ("감시 실행 중" if s["watch"]["running"] else "감시 중지", False), (broker, not broker_ok)]
    return (f'<div class="dk-band dk-{cls}"><b>{esc(name)}</b><span class="dk-sub">{esc(sub)}</span><span class="dk-facts">'
            + "".join(f'<span{" class=dk-warn" if bad else ""}>{esc(t)}</span>' for t, bad in facts) + "</span></div>")


# 실전을 처음 켜면 엔진이 정지 상태로 시작한다. 무엇을 확인하고 풀면 되는지 순서를 알려 준다
_FIRST_LIVE = ('<ol class="dk-steps"><li><b>잔고 맞추기</b> — 보유·출구에서 [증권사에서 가져오기]로 장부와 실제 잔고를 같게 합니다. '
               "분할된 종목은 손절·익절가도 함께 바뀝니다.</li>"
               "<li><b>규칙 확인</b> — 종목마다 손절·익절 가격을 보고 저장합니다. 자동 매도는 페이퍼에서 켰더라도 실전에서 다시 승인해야 합니다.</li>"
               "<li><b>정지 해제</b> — 여기까지 맞으면 [정지 해제]를 누릅니다. 처음에는 1주로 시험해 보세요.</li></ol>")


def _killed(s: dict) -> None:
    k, live = s["kill"], service.orders(open_only=True)
    guard = sum(o["kind"] == "protect" for o in live)
    left, first = len(live) - guard, s["mode"] == "live" and str(k.get("reason") or "").startswith("실전 첫 연결")
    head = ", ".join(([stamp(k["at"])] if k.get("at") else []) + ["사유: " + esc(k.get("reason") or "적지 않음")])
    with st.container(key="desk_kill"):
        st.html(f'<div class="dk-kill" role="alert"><b>⛔ 전체 정지 중</b> ({head}). '
                "자동 매도와 새 주문이 나가지 않습니다. 알림은 계속 옵니다."
                + (f"<br>나가 있는 주문 {left}건은 그대로입니다." if left else "")
                + (f"<br>{server(s)}에 걸린 보호주문 {guard}건은 그대로 남아 손절을 계속 지킵니다." if guard else "")
                + (_FIRST_LIVE if first else "") + "</div>")
        with st.container(horizontal=True, vertical_alignment="bottom"):
            ss["desk.kill_reason"] = k.get("reason") or ""
            st.text_input("정지 사유(선택)", key="desk.kill_reason", on_change=_kill_reason, placeholder="예: 시세가 이상함")
            if left:
                st.button("주문 보기", key="desk.kill_orders", on_click=goto, args=("orders",))
            if guard:
                st.button("서버 보호주문도 취소", key="desk.unprotect", on_click=open_dialog, args=("unprotect",), kwargs={"n": guard})
            st.button("정지 해제", key="desk.unkill", on_click=open_dialog, args=("kill_off",))


RULE_FIELDS = ("stop", "stop_basis", "take_profit", "tp_basis", "tp_shares", "trail_atr_mult")


def guard_trouble(p: dict) -> str:
    """걸려 있기는 하지만 이 화면의 내용과 다른 서버 보호주문. "" 없음 · paused 앱에서 멈춤(지켜 주지 않는다) ·
    app 앱에서 바꾼 값으로 감시 · old 새 가격이 반영되지 않았거나 확인되지 않음."""
    g = p.get("protection") or {}
    rows = g.get("orders") or []
    if g.get("status") != "error" or not rows:
        return ""
    srv = [o["server"] for o in rows if o.get("server")]
    return "paused" if any(x.get("paused") for x in srv) else "app" if srv else "old"


def unguarded(p: dict) -> bool:
    """장중 도달 자동 매도가 승인됐는데 서버 보호주문이 하나도 없는가."""
    g = p.get("protection") or {}
    return bool(g.get("supported")) and g["status"] in ("none", "error") and not guard_trouble(p) and any(
        p["armed"][k] and p[f"{k}_basis"] == "touch" and p["rule_state"][k]["status"] in ("armed", "resting") for k in ("stop", "tp"))


def register_guards(ps: list[dict]) -> tuple[list[str], list[str]]:
    """이미 승인된 규칙을 같은 내용으로 다시 저장한다 → 파사드가 보호주문만 맞춘다(새 승인은 생기지 않는다).

    가격이 이미 기준을 넘은 종목은 즉시 발동 확인에 걸려 여기서 팔리지 않는다. 다음 점검이 판정한다.
    (걸린 종목, 못 건 종목과 이유)를 돌려준다."""
    done, bad = [], []
    for p in ps:
        r = service.save_bracket(p["key"], **{f: p[f] for f in RULE_FIELDS}, **{f"{k}_mode": "auto" if p["armed"][k] else "alert" for k in ("stop", "tp")})
        g = r.get("protection") or {}
        if r["ok"] and g.get("status") == "watching":
            done.append(p["name"])
        else:
            why = "이미 기준을 넘어 다음 점검에서 판정합니다" if r.get("needs_confirm") else "; ".join(r["errors"]) or g.get("detail") or "알 수 없는 이유"
            bad.append(f"{p['name']}({why})")
    return done, bad


def _kill_off(dlg_id: str) -> None:
    if take(dlg_id):
        r = service.set_kill(False)
        done, bad = register_guards([p for p in portfolio().get("positions", []) if unguarded(p)]) if r["ok"] else ([], [])
        if bad:
            flash("error", f"서버에 걸지 못한 보호주문이 있습니다: {', '.join(bad)}")
        flash(*(("success", "전체 정지를 해제했습니다." + (f" 보호주문을 서버에 걸었습니다: {', '.join(done)}." if done else "")) if r["ok"] else ("error", "해제하지 못했습니다: " + "; ".join(r["errors"]))))


def _kill_off_body(d: dict) -> None:
    ps = [p for p in portfolio().get("positions", []) if p["armed"]["stop"] or p["armed"]["tp"]]
    n = sum(p["armed"]["stop"] + p["armed"]["tp"] for p in ps)
    if service.status().get("mode") == "live":
        st.html('<div class="dk-real">🔴 실전 — 해제하면 실제 주문이 다시 나갑니다</div>')
    if n:
        st.markdown(md(f"정지를 해제하면 자동 매도 **{n}건**이 다시 동작합니다: {', '.join(p['name'] for p in ps)}. "
                       "정지 중에 기준을 넘은 종목은 다음 점검에서 매도될 수 있습니다."))
        wait, over = [p["name"] for p in ps if unguarded(p)], [p["name"] for p in ps if p["armed"]["stop"] and p["price"] is not None and p["price"] <= p["stop"]]
        if wait:
            st.markdown(md(f"해제하는 즉시 서버에 보호주문을 겁니다: {', '.join(wait)}."))
        if over:
            st.warning(md(f"지금 손절가 아래에 있는 종목: **{', '.join(over)}**. 해제하면 다음 점검에서 팔립니다."))
    else:
        st.markdown("자동 매도가 켜진 종목은 없습니다. 해제하면 새 주문을 낼 수 있습니다.")
    buttons(d, "계속 정지", "해제", _kill_off, prefer_cancel=True)


def _unprotect(dlg_id: str) -> None:
    if take(dlg_id):
        r = service.cancel_protection()
        flash(*(("success", f"보호주문을 취소했습니다({len(r['cancelled'])}종목). 다시 걸려면 규칙마다 자동 매도를 승인하세요.") if r["ok"]
                else ("error", "취소하지 못한 보호주문이 있습니다: " + "; ".join(r["errors"]))))


def _unprotect_body(d: dict) -> None:
    st.markdown(f"토스 서버에 걸린 보호주문 **{d['n']}건**을 모두 취소합니다. 그 종목들은 **손절 보호가 없는 상태**가 됩니다.")
    st.warning("취소하면 정지를 풀어도 저절로 다시 걸리지 않습니다. 규칙마다 자동 매도를 다시 승인해야 합니다.")
    buttons(d, "그대로 두기", "서버 보호주문도 취소", _unprotect, prefer_cancel=True)


COMMON_DIALOGS: dict = {"kill_off": (lambda d: "정지를 해제할까요?", _kill_off_body),
                        "unprotect": (lambda d: "서버 보호주문도 취소할까요?", _unprotect_body)}


def goto(url_path: str) -> None:
    """콜백용 이동 예약. 다음 실행의 begin()이 실제로 옮긴다."""
    ss["desk.goto"] = url_path


def begin(title: str, url_path: str) -> dict:
    """페이지 첫머리: 스타일 → 띠 → 정지·설정 오류·점검 멈춤 → 결과 알림. ``service.status()``를 돌려준다."""
    to = ss.pop("desk.goto", None)
    if to and to != url_path:
        from . import go

        go(to)
    s = service.status()
    st.set_page_config(page_title=("🔴 실전 · " if s.get("mode") == "live" else "") + f"{title} · 폭락주 스크리너")
    st.html(CSS)
    if "mode" not in s:
        st.error(md("상태를 읽을 수 없습니다: " + "; ".join(s.get("errors") or ["알 수 없는 오류"])))
        st.stop()
    _band(s)
    if s["kill"]["on"]:
        _killed(s)
    if s["config_errors"]:
        st.error(md("**설정 오류 — 고칠 때까지 주문도 자동 매도도 나가지 않습니다.**\n\n"
                    + "\n".join(f"- {e}" for e in s["config_errors"])
                    + "\n\n모드는 `.env`에서 바꾸고 앱을 다시 시작합니다."))
    if s["last_daily"] is None and url_path == "engine":        # 다른 화면은 띠에 시각만 보인다(차트 자리를 뺏지 않게)
        st.info(f"첫 점검은 {first_daily(now())}에 돕니다. 지금 해 보려면 아래 **점검 미리보기**를 누르세요.")
    elif daily_late(s):
        st.warning(f"점검이 멈춰 있습니다. 자동 손절이 동작하지 않을 수 있습니다. "
                   f"(예정 {daily_due(now()):%m/%d} 21:00, 마지막 {stamp(s['last_daily']['at'])})")
    show_flash()
    return s


def can_trade(s: dict) -> bool:
    return not s["config_errors"] and not s["kill"]["on"]


def why_not(s: dict) -> str:
    if s["config_errors"]:
        return f"토스증권에 연결되지 않아 주문할 수 없습니다: {s['broker']['message']}"
    return "전체 정지 중에는 주문이 나가지 않습니다." if s["kill"]["on"] else ""


def next_open(s: dict, market: str) -> str:
    return stamp(s["session"][market]["next"])


def day_order(market: str) -> bool:
    """토스에는 예약주문이 없다. 미국의 '다음 정규장' 지정가는 접수하자마자 유효한 당일 주문이고, 국내는 장중에만 낸다."""
    return market == "US"


def closed_note(s: dict, market: str) -> str:
    """장이 닫혀 있을 때 낸 주문이 언제 움직이는가."""
    head = f"{MARKET_KO[market]} 마감. "
    if day_order(market):
        return (head + f"지금 접수됩니다. 프리마켓에서 먼저 체결될 수 있고, 안 되면 정규장({next_open(s, market)})까지 이어집니다. 애프터마켓이 끝나면 사라집니다."
                + (" 페이퍼는 정규장 일봉으로만 체결을 흉내 냅니다." if s["mode"] == "paper" else ""))
    return head + f"다음 개장 {next_open(s, market)}에 제출됩니다."


def order_when(o: dict) -> str:
    """이미 낸(또는 낼) 주문이 언제 움직이는가. 목록·알림·점검 미리보기가 함께 쓴다."""
    d = str(o["session"])[5:].replace("-", "/")
    if o["kind"] == "protect":
        return f"만료 {day(o.get('expires'))}"
    if o["when"] == "next_open":
        return f"{d} 당일 주문, 프리마켓부터 유효" if day_order(o["market"]) else f"{d} 개장에 제출"
    return f"{d} 정규장 종가에 매도" if o["when"] == "close" else "바로 제출"


def account_in(pf: dict, market: str) -> Optional[float]:
    """계좌 총자산을 그 종목의 통화로."""
    v = pf["totals"].get("account_usd")
    return None if not v else v * pf["fx"] if market == "KR" else v


def held_days(buy_date: Optional[str]) -> Optional[int]:
    """며칠째 보유 중인가. 날짜가 없거나 잘못됐으면(미래 포함) None."""
    try:
        n = (now().astimezone(KST).date() - date.fromisoformat(str(buy_date))).days
        return n if n >= 0 else None
    except ValueError:
        return None
