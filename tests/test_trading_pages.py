"""트레이딩 화면(라우터 + 보유·출구 / 주문 / 엔진·연결) 시험.

    python tests/test_trading_pages.py                 # 여기서 할 수 있는 것 전부
    python tests/test_trading_pages.py --screenshots   # docs/img/desk-*.png도 새로 찍는다
    python tests/test_trading_pages.py --part paper    # 한 조각만: app(AppTest) paper slow live — 나눠서 동시에 돌릴 때

AppTest 부분은 어디서나 돈다: 합성 시세·고정 시각·임시 폴더, 네트워크 없음. 브라우저 부분은 Playwright와
chromium이 있을 때만 돌고, 없으면 건너뛴다. 실제 장부·증권사·텔레그램에는 닿지 않는다.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import json
import os
import socket
import subprocess
import sys
import tempfile
import textwrap
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _desk_world as W  # noqa: E402
from _trading_helpers import ROOT, run  # noqa: E402
from test_app_selection import _make_snapshot  # noqa: E402

from screener.trading import service as S  # noqa: E402
from screener.ui.desk import remote as REMOTE  # noqa: E402

REMOTE._headers = lambda: {"host": "localhost:8501"}      # AppTest에는 접속 헤더가 없다 → 이 PC에서 연 것으로(밖: test_remote_access.py)

TMP = tempfile.TemporaryDirectory(prefix="desk-test-", ignore_cleanup_errors=True)
SNAP = Path(TMP.name) / "candidates.parquet"
_make_snapshot(SNAP)
# .env가 있어도 시험 값이 이긴다(load_dotenv는 이미 있는 변수를 덮지 않는다)
os.environ.update(SNAPSHOT_URL=str(SNAP), TRADING_UI="1", APP_PASSWORD="", HOSTED="", TELEGRAM_BOT_TOKEN="", TELEGRAM_CHAT_ID="",
                  STREAMLIT_GLOBAL_DISABLE_WIDGET_STATE_DUPLICATION_WARNING="true")
A, KR, PH = "US:EXRB", "KR:999010", "US:EXPH"         # 예시로보틱스 / 가상바이오 / 손절 없는 데모파마


# ---------------------------------------------------------------- 도구
class App:
    """AppTest 하나 = 브라우저 탭 하나. ``go``로 페이지를 옮긴다."""

    def __init__(self, page: str = "holdings"):
        from streamlit.testing.v1 import AppTest

        self.at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=90)
        self.go(page)

    def go(self, page: str) -> "App":
        from streamlit.util import calc_hash

        self.at._page_hash = calc_hash(page)
        return self.run()

    def run(self) -> "App":
        self.at.run()
        assert not self.at.exception, [e.value for e in self.at.exception]
        return self

    def moved(self, page: str) -> "App":
        """버튼이 st.switch_page로 옮긴 뒤, 다음 실행도 그 페이지에서 돌게 한다(실행은 하지 않는다)."""
        from streamlit.util import calc_hash

        self.at._page_hash = calc_hash(page)
        return self

    def click(self, key: str) -> "App":
        b = self.at.button(key=key)
        assert not b.disabled, f"{key} 비활성"
        b.click()
        return self.run()

    def set(self, kind: str, key: str, value) -> "App":
        getattr(self.at, kind)(key=key).set_value(value)
        return self.run()

    def has(self, key: str) -> bool:
        return any(b.key == key for b in self.at.button)

    def key(self, prefix: str) -> str:
        """티켓 번호가 붙은 위젯 키 찾기."""
        ks = [w.key for c in ("button", "number_input", "text_input", "selectbox", "radio") for w in getattr(self.at, c)
              if (w.key or "").startswith(prefix)]
        assert ks, prefix
        return ks[0]

    @property
    def ss(self):
        return self.at.session_state

    @property
    def dlg(self) -> dict:
        return self.ss["desk.dlg"]

    @property
    def closed(self) -> bool:
        return "desk.dlg" not in self.ss

    @property
    def yes(self):
        return self.at.button(key=f"desk.yes.{self.dlg['id']}")

    def answer(self, yes: bool, agree=()) -> "App":
        """열린 대화상자의 [확인]/[취소]. ``agree``는 먼저 체크할 동의 이름들."""
        i = self.dlg["id"]
        for name in agree:
            self.set("checkbox", f"desk.{name}.{i}", True)
        return self.click(f"desk.{'yes' if yes else 'no'}.{i}")

    def text(self, *kinds) -> str:
        """화면의 알림·본문 문구(마크다운 이스케이프 제거)."""
        ks = kinds or ("error", "warning", "info", "success", "caption", "markdown")
        return "\n".join(x.value for k in ks for x in getattr(self.at, k)).replace("\\", "")

    def html(self) -> str:
        return "\n".join(e.proto.body for e in self.at.get("html"))


@contextlib.contextmanager
def desk(mode: str = "paper", keys=None, **k):
    import streamlit as st

    with tempfile.TemporaryDirectory(prefix="desk-", dir=TMP.name, ignore_cleanup_errors=True) as d:
        W.write_data(Path(d), mode, keys)
        st.cache_data.clear()
        w = W.install(Path(d), mode, **k)
        try:
            yield w
        finally:
            S.deps.reset()


def book(key: str) -> dict:
    return S.make_engine().store.read_book().find(key)


def pos(key: str) -> dict:
    return next(p for p in S.portfolio()["positions"] if p["key"] == key)


def H_final(key: str) -> tuple:
    from screener.ui.desk import holdings as H

    v = H._final(pos(key))
    return v["tp_shares"], v["trail_atr_mult"]


def armed(key: str, kind: str = "stop") -> bool:
    return pos(key)["armed"][kind]


# ---------------------------------------------------------------- 라우터
_HOSTED = """
import os, sys
sys.path.insert(0, {tests!r})
os.environ.update(SNAPSHOT_URL={snap!r}, TRADING_UI={flag!r}, APP_PASSWORD="", HOSTED="1")
import streamlit as st
from streamlit.testing.v1 import AppTest
from streamlit.util import calc_hash
seen, real = [], st.navigation
st.navigation = lambda pages, **k: (seen.append(([p.title for p in pages], k["position"])), real(pages, **k))[1]
at = AppTest.from_file({app!r}, default_timeout=120)
for h in ("", calc_hash("holdings"), calc_hash("orders")):      # 주소를 직접 쳐도 스크리너만 나온다
    at._page_hash = h
    at.run()
    assert not at.exception, at.exception
    assert any("폭락주 스크리너" in m.value for m in at.markdown) and at.main.dataframe
assert all(s == (["스크리너"], "hidden") for s in seen), seen
assert any("로컬 PC 전용" in c.value for c in at.caption) and not any("주문 준비" in b.label for b in at.button)
bad = [m for m in sys.modules if m.startswith(("screener.trading", "screener.broker", "screener.ui"))]
assert not bad, bad
print("hosted ok")
"""


def test_without_flag_only_screener_and_no_trading_import():
    """깨끗한 프로세스에서: TRADING_UI가 정확히 1이 아니면 페이지도 모듈도 없다."""
    for flag in ("", "true"):
        code = _HOSTED.format(tests=str(ROOT / "tests"), snap=str(SNAP), app=str(ROOT / "app.py"), flag=flag)
        r = subprocess.run([sys.executable, "-c", textwrap.dedent(code)], capture_output=True, text=True, encoding="utf-8", errors="replace",
                           env={**os.environ, "PYTHONUTF8": "1", "PYTHONPATH": str(ROOT / "src")}, timeout=240)
        assert r.returncode == 0 and "hosted ok" in r.stdout, r.stdout[-1500:] + r.stderr[-3000:]


def test_password_covers_every_page():
    with desk():
        os.environ["APP_PASSWORD"] = "open-sesame"
        try:
            for page in ("", "holdings", "orders", "engine"):
                a = App(page)
                assert [t.label for t in a.at.text_input] == ["비밀번호"] and not a.at.button and "dk-band" not in a.html(), page
            a.at.text_input[0].set_value("wrong")
            a.run()
            assert "틀렸습니다" in a.text("error") and "dk-band" not in a.html()
            a.at.text_input[0].set_value("open-sesame")
            a.run()
            assert "dk-band" in a.html() and "dk-band" in a.go("orders").html()      # 로그인은 세션 동안 유지된다
        finally:
            os.environ["APP_PASSWORD"] = ""


def test_screener_values_survive_other_pages():
    with desk():
        a = App("")
        sl = lambda: next(x for x in a.at.sidebar.slider if "최소 하락률" in x.label)       # noqa: E731
        sl().set_value(56)
        a.run().set("checkbox", "on.rsi", True).set("text_input", "table.q", "TST0")
        a.at.multiselect(key="disp.markets").set_value(["US"])
        a.run().go("engine").go("holdings").go("")
        assert sl().value == 56 and a.at.checkbox(key="on.rsi").value and a.at.text_input(key="table.q").value == "TST0"
        assert a.at.multiselect(key="disp.markets").value == ["US"]
        # 유지된 값이 새 후보의 선택지 밖이면(국내만 다시 스캔한 경우) 예외 없이 전체로 돌아간다
        a.ss["candidates"] = [c for c in a.ss["candidates"] if c.market == "KR"]
        a.go("engine").go("")
        assert a.at.multiselect(key="disp.markets").value == ["KR"]


def test_screener_hands_a_ticket_to_orders():
    with desk():
        a = App("").click("desk.prepare")
        t = a.ss["desk.ticket"]
        assert t["side"] == "buy" and t["ticker"].startswith("TST") and t["limit_price"] > 0 and t["client_id"]
        assert a.key("desk.t.ticker") and "dk-band" in a.html()     # 주문 페이지로 넘어왔다
        a.go("").set("checkbox", "on.atr_risk", True).click("desk.prepare")
        t2 = a.ss["desk.ticket"]
        assert 0 < t2["stop"] < t2["limit_price"] and t2["client_id"] != t["client_id"]


# ---------------------------------------------------------------- 렌더·상태
def test_pages_render_in_paper():
    with desk():
        for page, word in (("holdings", "언제 팔 것인가"), ("orders", "종목을 고르면"), ("engine", "마지막 21시 점검")):
            a = App(page)
            assert word in a.html() and "🧪 페이퍼" in a.html() and "실제 주문 없음" in a.html(), page
            assert "첫 점검 내일 21시" in a.html() and "멈춰" not in a.text() and "한투" not in a.html() + a.text()
            assert ("첫 점검은 내일 21시에 돕니다" in a.text("info")) == (page == "engine")      # 다른 화면은 띠에만(차트 자리)
        h = App().html()
        assert h.index("데모파마") < h.index("모의에너지") < h.index("예시로보틱스")        # 손절 미설정 → 손절까지 가까운 순
        for x in ("$31.20", "26-03-09", "$52.40", "+67.9%", "$46.50", "매수일 미입력", "재승인 필요"):
            assert x in h, x



def test_first_check_guide_and_stopped_check_warning():
    with desk() as w:
        S.run_daily()
        a = App("engine")
        assert "첫 점검" not in a.text() and "멈춰" not in a.text() and "마지막 점검 12/22 21:05" in a.html()
        w.clock_offset = 86400 + 1800                               # 다음 날 21:35인데 점검이 돌지 않았다
        assert "점검이 멈춰 있습니다" in a.run().text("warning")
    from screener.ui.desk import common as C
    say = lambda *t: C.first_daily(dt.datetime(*t, tzinfo=dt.timezone.utc))      # noqa: E731
    assert "오늘 21시" in say(2026, 12, 22, 3) and "내일 21시" in say(2026, 12, 22, 12, 5) and "12/28(월) 21시" in say(2026, 12, 25, 13)


def test_price_already_below_the_stop():
    """가장 급한 상태: 맨 위, 빨간 칩, 할 일 두 가지. 닿을 수 없는 가격의 손익은 보이지 않는다."""
    with desk():
        with S.make_engine().store.edit_book() as b:
            b.find(A)["stop"] = 52.45                               # 현재가 52.40
        a = App()
        h = a.html()
        assert h.index("예시로보틱스") < h.index("데모파마") and "손절가 아래 — 다시 정하세요" in h
        assert "더 이상 보호해 주지 못합니다" in a.text("error") and "지금 팔면 <b class='dk-up'>+$848.00</b>" in h and "+$850.00" not in h
        new = S.suggest_bracket(A)["stop_2_5atr"]
        assert f"${new:.2f}" in a.at.button(key=f"desk.newstop.{A}").label
        a.click(f"desk.newstop.{A}")
        assert a.ss["desk.draft"][A]["stop"] == new and book(A)["stop"] == 52.45        # 제안은 초안일 뿐
        assert "+$848.00(지금 팔면)" in a.text("warning")
        a.click(f"desk.save.{A}")
        assert book(A)["stop"] == new and "손절가 아래" not in a.html() and not a.has(f"desk.newstop.{A}")


def test_order_already_out_wins_over_the_below_stop_notice():
    with desk() as w:
        S.arm_rule(A, "stop")
        _breach(w)
        a = App()
        assert "손절가 아래 · 점검 대기" in a.html() and "다음 점검이 판정해 매도합니다" in a.text("error")
        S.run_daily()
        a.run()
        assert "손절 주문 나감" in a.html() and "손절가 아래" not in a.html() and not a.has(f"desk.sellnow.stop.{A}")


def test_price_already_above_the_target():
    with desk():
        with S.make_engine().store.edit_book() as b:
            b.find(A).update(take_profit=50.0, tp_shares=10)
        a = App().click(f"desk.pick.{A}")
        assert "익절가 도달" in a.html() and "지금 가격이 익절가보다 높습니다" in a.text("warning")
        assert "지금 팔면 <b class='dk-up'>+$212.00</b>" in a.html()     # (52.40 − 31.20) × 10주
        a.click(f"desk.sellnow.tp.{A}")
        assert a.ss["desk.ticket"]["qty"] == 10 and a.ss["desk.ticket"]["side"] == "sell"


def test_empty_book_and_broken_book():
    with desk(keys=()) as w:
        a = App()
        assert "아직 보유 종목이 없습니다" in a.text("info") and a.has("desk.add")
        (w.dir / "holdings.json").write_text("{", encoding="utf-8")
        for page in ("orders", "engine", "holdings"):
            a.go(page)
        assert "읽을 수 없습니다" in a.text("error")


def test_missing_prices_do_not_block_the_page():
    with desk():
        S.deps.bars.rows.pop(A)
        a = App().click(f"desk.pick.{A}")
        assert a.at.radio(key=f"desk.mode.stop.{A}").disabled and "시세가 없어" in a.text("caption")
        a.set("number_input", f"desk.in.stop.{A}", 45.0).click(f"desk.save.{A}")
        assert book(A)["stop"] == 45.0                              # 알림만 규칙은 시세 없이도 저장된다


def test_odd_book_values_do_not_crash_the_page():
    """사람이 파일을 직접 고친 장부: 보유보다 큰 익절 수량, 범위 밖 배수, 잘못된 날짜, 같은 종목 두 번."""
    with desk() as w:
        p = w.dir / "holdings.json"
        d = json.loads(p.read_text(encoding="utf-8"))
        h = next(x for x in d["holdings"] if x["ticker"] == "EXRB")
        h.update(take_profit=60, tp_shares=500, trail_atr_mult=0.1, buy_date="2031-01-01", name="A&B <i>$1</i> $2")
        d["holdings"] += [dict(h), {"ticker": "BRK.B", "market": "US", "name": "점", "shares": 1, "cost": 1, "buy_date": "2001-02-03"},
                          {"ticker": "BRK-B", "market": "US", "name": "줄", "shares": 0.4, "cost": "x", "buy_date": "어제"}]
        p.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
        a = App()
        assert "같은 종목이 두 번" in a.text("error")
        assert H_final(A) == (None, 0.5)                            # 화면에 보이는 대로 저장된다: 전량, 0.5배
        for k in (A, "US:BRK.B", "US:BRK-B"):
            a.click(f"desk.pick.{k}").click(f"desk.edit.{k}").answer(False)
        assert "<i>$1</i>" not in a.html() and "매수일 미입력" in a.html()


def test_history_failure_still_draws_the_page():
    with desk():
        real, S.price_history = S.price_history, lambda *a, **k: W.pd.DataFrame()
        try:
            assert "언제 팔 것인가" in App().html()
        finally:
            S.price_history = real


def test_config_error_never_looks_like_paper():
    with desk("live", ack=False):
        a = App()
        assert "⚠️ 설정 오류 (🔴 실전)" in a.html() and "🧪" not in a.html() and "가상 체결" not in a.html()
        assert "TRADING_LIVE_ACK" in a.text("error")
        assert a.at.button(key=f"desk.sell.{PH}").disabled and a.at.radio(key=f"desk.mode.stop.{PH}").disabled
        a.click(f"desk.pick.{A}").set("number_input", f"desk.in.stop.{A}", 45.0).click(f"desk.save.{A}")
        assert book(A)["stop"] == 45.0                              # 알림만 규칙 저장은 계속 된다
        a.go("orders").set("text_input", a.key("desk.t.ticker"), "ZZNEW")
        a.set("number_input", a.key("desk.t.qty"), 3)
        assert a.at.button(key=a.key("desk.t.preview")).disabled and "주문할 수 없습니다" in a.text("warning")


def test_kill_switch():
    with desk():
        S.arm_rule(A, "stop")
        a = App().click("desk.kill")                                # 확인을 묻지 않고 바로
        assert S.status()["kill"]["on"] and a.closed and "전체 정지 중" in a.html() and not a.has("desk.kill")
        at = S.status()["kill"]["at"]
        a.set("text_input", "desk.kill_reason", "시세가 이상함")
        assert S.status()["kill"] == {"on": True, "reason": "시세가 이상함", "at": at}
        assert a.at.button(key=f"desk.sell.{PH}").disabled and "보호주문" not in a.html()
        a.go("orders")
        assert "전체 정지 중" in a.html()
        a.click("desk.unkill")
        assert "자동 매도 **1건**이 다시 동작합니다: 예시로보틱스" in a.text("markdown")
        a.answer(False)
        assert S.status()["kill"]["on"] and a.closed
        a.click("desk.unkill").answer(True)
        assert not S.status()["kill"]["on"] and a.has("desk.kill") and "해제했습니다" in a.text("success")


# ---------------------------------------------------------------- 규칙 저장·승인
def test_draft_then_save_keeps_other_fields():
    with desk() as w:
        p = w.dir / "holdings.json"
        d = json.loads(p.read_text(encoding="utf-8"))
        d["holdings"][0]["exit_rules"] = "사용자 메모"
        p.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
        a = App().click(f"desk.pick.{A}")
        assert a.at.button(key=f"desk.save.{A}").disabled
        a.set("number_input", f"desk.in.stop.{A}", 44.0)
        assert book(A)["stop"] == 46.5 and "저장 안 됨" in a.html()
        assert "손절을 낮추면 손실이 커집니다: 손절 시 +$612.00 → +$512.00" in a.text("warning")
        a.click(f"desk.pick.{KR}").go("orders").go("holdings")      # 종목·페이지를 옮겨도 초안은 남는다
        assert "저장 안 됨" in a.html() and book(A)["stop"] == 46.5
        a.click(f"desk.pick.{A}")
        assert a.at.number_input(key=f"desk.in.stop.{A}").value == 44.0
        a.set("number_input", f"desk.in.take_profit.{A}", 60.0).set("radio", f"desk.in.tpkind.{A}", "절반").click(f"desk.save.{A}")
        h = book(A)
        assert (h["stop"], h["take_profit"], h["tp_shares"], h["exit_rules"], h["shares"]) == (44.0, 60.0, 20, "사용자 메모", 40)
        assert h.get("stop_mode", "alert") == "alert" and not armed(A) and "저장 안 됨" not in a.html() and a.closed
        a.set("number_input", f"desk.in.stop.{A}", 40.0).click(f"desk.cancel.{A}")
        assert a.at.number_input(key=f"desk.in.stop.{A}").value == 44.0 and book(A)["stop"] == 44.0


def test_help_texts_carry_the_2027_01_findings():
    """손절가·익절 수량·트레일링·계좌 히트, 매수 티켓의 손절가 옆 설명은 2027-01 검증 결과다(screener.evidence). 위젯 키는 그대로다."""
    from screener import evidence as E

    with desk():
        a = App().click(f"desk.pick.{KR}")
        assert a.at.number_input(key=f"desk.in.stop.{KR}").help == E.STOP_NOTE
        assert not a.at.number_input(key=f"desk.in.take_profit.{KR}").help
        assert a.at.radio(key=f"desk.in.tpkind.{KR}").help == E.HALF_TP_NOTE
        assert a.at.checkbox(key=f"desk.in.trail_on.{KR}").help == E.TRAIL_NOTE
        assert f'title="{E.HEAT_NOTE}"' in a.html()
        a = fill_ticket(App("orders"), qty=1)
        assert a.at.number_input(key=a.key("desk.t.stop")).help.endswith(E.STOP_NOTE)


def test_untouched_fields_follow_the_engine():
    """초안에는 바꾼 항목만 있다: 편집하는 동안 점검이 손절가를 올려도 옛값으로 덮어쓰지 않는다."""
    with desk():
        a = App().click(f"desk.pick.{A}").set("number_input", f"desk.in.take_profit.{A}", 60.0)
        with S.make_engine().store.edit_book() as b:
            b.find(A)["stop"] = 48.25                               # 트레일링이 올린 상황
        a.run().click(f"desk.save.{A}")
        assert (book(A)["stop"], book(A)["take_profit"]) == (48.25, 60.0)


def test_immediate_trigger_needs_its_own_confirmation():
    with desk():
        a = App().click(f"desk.pick.{A}").set("number_input", f"desk.in.stop.{A}", 52.45)
        assert "가 현재가 $52.40 이상 — 자동 매도를 켜면 다음 점검에서 바로 매도됩니다" in a.text("warning")      # rules 원문
        a.click(f"desk.save.{A}")
        assert a.dlg["kind"] == "now" and book(A)["stop"] == 46.5
        a.answer(False)                                             # [가격 고치기]
        assert a.closed and book(A)["stop"] == 46.5 and a.at.number_input(key=f"desk.in.stop.{A}").value == 52.45
        a.set("radio", f"desk.mode.stop.{A}", "auto")
        assert a.dlg["kind"] == "arm"
        a.answer(True)
        assert a.dlg["kind"] == "now" and book(A)["stop"] == 46.5 and not armed(A)
        assert "바로 매도됩니다" in a.text("markdown") and a.yes.label == "지금 매도되어도 켜기"
        a.answer(True)
        assert book(A)["stop"] == 52.45 and armed(A) and a.closed


def test_confirmed_content_is_what_gets_saved():
    """승인 창을 열어 둔 사이 점검이 손절가를 올렸거나 수량이 바뀌었으면, 본 적 없는 내용을 승인하지 않고 다시 묻는다."""
    with desk():
        a = App().click(f"desk.pick.{A}").set("radio", f"desk.mode.stop.{A}", "auto")
        with S.make_engine().store.edit_book() as b:
            b.find(A)["stop"] = 48.25
        a.answer(True)
        assert not armed(A) and a.dlg["kind"] == "arm" and "다시 확인하세요" in a.text("warning") and "$48.25" in a.text("markdown")
        a.answer(True)
        assert armed(A) and book(A)["stop"] == 48.25 and a.closed


def test_arm_lock_reprice_disarm():
    with desk():
        a = App().click(f"desk.pick.{A}").set("radio", f"desk.mode.stop.{A}", "auto")
        assert a.dlg["kind"] == "arm" and not armed(A)              # 고르는 것만으로는 켜지지 않는다
        a.answer(False)
        assert not armed(A) and a.at.radio(key=f"desk.mode.stop.{A}").value == "alert"
        a.set("radio", f"desk.mode.stop.{A}", "auto").answer(True)
        assert armed(A) and "손절 자동 켜짐" in a.html() and "켰습니다" in a.text("success")
        assert a.at.number_input(key=f"desk.in.stop.{A}").disabled and not a.has(f"desk.save.{A}")
        # 가격 바꾸기: 승인할 때까지 옛 규칙이 그대로 동작한다
        a.click(f"desk.unlockbtn.{A}").set("number_input", f"desk.in.stop.{A}", 47.0)
        assert "계속 동작합니다" in a.text("info") and book(A)["stop"] == 46.5 and armed(A)
        a.click(f"desk.save.{A}")
        assert a.dlg["kind"] == "arm" and a.dlg["again"] and book(A)["stop"] == 46.5
        a.answer(True)
        assert book(A)["stop"] == 47.0 and armed(A) and a.at.number_input(key=f"desk.in.stop.{A}").disabled
        a.set("radio", f"desk.mode.stop.{A}", "alert")
        assert a.dlg["kind"] == "disarm" and armed(A)
        a.answer(True)
        assert not armed(A) and book(A)["stop"] == 47.0 and book(A)["stop_mode"] == "alert"


def test_repricing_one_armed_rule_and_arming_the_other_asks_for_both():
    with desk():
        S.arm_rule(KR, "stop")
        a = App().click(f"desk.pick.{KR}").click(f"desk.unlockbtn.{KR}").set("number_input", f"desk.in.stop.{KR}", 17000.0)
        a.set("radio", f"desk.mode.tp.{KR}", "auto")
        assert sorted(a.dlg["kinds"]) == ["stop", "tp"]             # 새 손절가가 조용히 승인되지 않는다
        a.answer(True)
        assert book(KR)["stop"] == 17000 and armed(KR) and armed(KR, "tp")


def test_band_refresh_does_not_reopen_the_dialog():
    """띠의 주기적 새로고침도 위젯 값을 싣고 온다. 되돌리기 전의 옛 값이면 새 확인 창을 만들지 않고(눈앞의 창이 먹통이 된다),
    방금 바꾼 값이면 처리한 뒤 화면 전체를 다시 그린다(그러지 않으면 누른 것이 나타나지 않는다)."""
    from screener.ui.desk import common as C, holdings as H, orders as O

    with desk():
        a = App().click(f"desk.pick.{A}").set("radio", f"desk.mode.stop.{A}", "auto")
        first = a.dlg["id"]
        a.set("radio", f"desk.mode.stop.{A}", "auto")                # 같은 값이 다시 도착했다
        assert a.dlg["id"] == first
        a.answer(True)
        assert armed(A) and a.closed
        partial = C._partial_run
        C._partial_run = lambda: True                                # 방금 누른 값이 부분 실행에 먼저 실려 왔다
        try:
            a.set("radio", f"desk.mode.stop.{A}", "alert")
        finally:
            C._partial_run = partial
        assert a.dlg["kind"] == "disarm" and "desk.redraw" not in a.ss      # 띠가 표시를 거두고 전체를 다시 그렸다
        a.answer(True)
        assert not armed(A)
    guarded = [H._on_mode, H._from_input, H._from_trail, H._from_qty, O._set, O._set_side, O._set_instrument, C._kill_reason]
    assert all(hasattr(f, "__wrapped__") for f in guarded)


def test_arming_failure_is_not_reported_as_success():
    with desk():
        a = App().click(f"desk.pick.{A}").set("radio", f"desk.mode.stop.{A}", "auto")
        real = S.Engine.arm
        S.Engine.arm = lambda self, *x, **k: {}                     # 저장은 됐는데 승인이 남지 않은 상황
        try:
            a.answer(True)
        finally:
            S.Engine.arm = real
        assert not armed(A) and "켜지지 않았습니다" in a.text("error") and "켰습니다" not in a.text("success")


def test_removing_the_stop_is_confirmed():
    with desk():
        a = App().click(f"desk.pick.{A}").set("number_input", f"desk.in.stop.{A}", None).click(f"desk.save.{A}")
        assert a.dlg["kind"] == "nostop" and book(A)["stop"] == 46.5 and "손절 없이 보유하게 됩니다" in a.text("markdown")
        a.answer(True)
        assert book(A)["stop"] is None and "손절을 정하세요" in a.html()


def test_live_needs_checkbox():
    with desk("live"):
        a = App().click(f"desk.pick.{A}")
        assert "🔴 실전" in a.html() and "실제 돈으로 주문됩니다" in a.html()
        a.set("radio", f"desk.mode.stop.{A}", "auto")
        assert a.yes.disabled
        a.yes.click()                                               # 버튼을 억지로 눌러도 콜백이 거절한다
        a.run()
        assert not armed(A) and not a.closed
        a.answer(True, agree=["ok"])
        assert armed(A) and a.closed


# ---------------------------------------------------------------- 서버 보호주문
def _touch_auto(a: App, key: str) -> App:
    return a.click(f"desk.pick.{key}").set("radio", f"desk.in.stop_basis.{key}", "touch").set("radio", f"desk.mode.stop.{key}", "auto")


def test_server_protection_is_shown_per_order():
    with desk():
        a = App().click(f"desk.pick.{KR}")
        a.set("radio", f"desk.in.stop_basis.{KR}", "touch")
        assert "PC가 꺼져 있어도 됩니다" in a.html() and "국내는 정규장만" in a.html() and "페이퍼라" in a.html()
        a.set("radio", f"desk.mode.stop.{KR}", "auto").answer(True)
        a.set("radio", f"desk.mode.tp.{KR}", "auto").answer(True)
        g = pos(KR)["protection"]
        assert g["status"] == "watching" and len(g["orders"]) == 1
        h = a.html()
        assert "손절·익절 자동 켜짐 · 토스 서버(가상) 감시" in h             # 페이퍼를 진짜 서버라고 부르지 않는다
        assert "dk-guard" in h and "150주" in h and "16,900원" in h and "22,500원" in h and "만료 27-06" in h
        t = a.go("orders").text("markdown")
        assert "미체결 0건" in t and "서버 감시 1건" in t


def test_saved_but_not_registered_is_said_loudly():
    with desk("live") as w:
        w.broker.protect_next = [("reject", "auth", "허용 IP가 아닙니다")] * 5
        a = _touch_auto(App(), KR).answer(True, agree=["ok"])
        assert pos(KR)["protection"]["status"] == "error" and book(KR)["stop_basis"] == "touch"
        assert "가격은 저장됐지만 서버에 걸리지 않았습니다" in a.text("error") and "켰습니다" not in a.text("success")
        assert "서버에 안 걸림" in a.html() and "지금 걸기" in [b.label for b in a.at.button]
        w.broker.protect_next = []
        a.click("desk.guard_now")
        assert pos(KR)["protection"]["status"] == "watching" and "보호주문을 걸었습니다" in a.text("success")
        assert "자동 켜짐 · 토스 서버 감시" in a.html() and len(w.broker.live_protects()) == 1


def test_guard_that_differs_from_the_screen_is_named():
    """'안 걸림'(무방비)과 '걸려 있지만 다름'은 할 일이 다르다. 앱에서 멈춘 것은 지켜 주지 않는다."""
    import streamlit as st
    from dataclasses import replace

    with desk("live") as w:
        _touch_auto(App(), KR).answer(True, agree=["ok"])
        real, patch = w.broker.get_order, {}
        w.broker.get_order = lambda oid: replace(real(oid), **patch)
        for change, words in (({"paused": True}, ("앱에서 일시중지 · 안 지켜짐", "앱에서 일시중지")), ({"stop_trigger": 15500.0}, ("앱에서 바뀐 값으로 감시", "앱에서 바꾼 값: 손절 15,500원"))):
            patch.clear(); patch.update(change)
            w.clock_offset += 60
            S.run_daily(); st.cache_data.clear()
            a = App().click(f"desk.pick.{KR}")
            assert all(x in a.html() for x in words), (change, a.html())
            assert "가상바이오 서버 보호주문이 이 화면과 다릅니다" in a.text("error") and "걸려 있지 않은 규칙이 있습니다" not in a.text("error")
        w.broker.get_order = real
        a.click(f"desk.reguard.{KR}")
        assert "이 화면과 다릅니다" not in a.text("error") and pos(KR)["protection"]["status"] == "watching"


def test_opening_a_screen_shows_what_changed_at_the_broker():
    """21시 점검을 기다리지 않는다: 보유·출구·주문 화면을 열면 걸려 있는 주문의 상태를 증권사에 다시 묻는다. 묻기만 한다."""
    from dataclasses import replace

    from screener.broker import base as B

    with desk("live") as w:
        a = _touch_auto(App(), KR).answer(True, agree=["ok"])
        assert "이 화면과 다릅니다" not in a.text("error") and "증권사에서 방금 확인" not in a.text()
        real, patch, asked = w.broker.get_order, {}, []
        w.broker.get_order = lambda oid: asked.append(oid) or replace(real(oid), **patch)
        sent = len(w.broker.sent)
        patch["paused"] = True                      # 그 사이 증권사 앱에서 멈췄다. 점검은 돌지 않았다
        w.clock_offset += 60
        a = App()                                   # 화면을 새로 연다
        assert asked and "가상바이오 서버 보호주문이 이 화면과 다릅니다" in a.text("error"), a.text()
        assert "증권사에서 방금 확인" in a.text("warning") and "일시중지됐습니다" in a.text("warning"), a.text("warning")
        assert "앱에서 일시중지 · 안 지켜짐" in a.html()
        n = len(asked)
        a.click(f"desk.pick.{A}")                   # 같은 화면에서 다시 그려도 또 묻지 않고, 방금 본 것은 남아 있다
        assert len(asked) == n and "증권사에서 방금 확인" in a.text("warning")
        S.run_daily()                               # 그 뒤 점검이 돌아 기록이 바뀌었다 → 지난 일을 '방금 확인'이라고 계속 말하지 않는다
        a.run()
        assert "증권사에서 방금 확인" not in a.text() and "이 화면과 다릅니다" in a.text("error")
        w.clock_offset += 60
        n = len(asked)
        a.go("orders")                              # 다른 화면으로 넘어가면 다시 묻는다(새로 알게 된 것은 없다)
        assert len(asked) > n and "증권사에서 방금 확인" not in a.text()
        n = len(asked)
        b = App()                                   # 곧바로 다른 탭을 열면 다시 묻지 않는다. 그 탭에 남의 '방금 확인'은 없고 지금 상태는 보인다
        assert len(asked) == n and "증권사에서 방금 확인" not in b.text() and "이 화면과 다릅니다" in b.text("error")
        assert len(w.broker.sent) == sent and not w.broker.cancels and pos(KR)["protection"]["status"] == "error"

        def down(oid):
            raise B.BrokerError("연결 끊김")
        w.broker.get_order = down                   # 증권사가 답하지 않는다 → 화면의 상태가 마지막 확인 기준임을 말한다
        w.clock_offset += 60
        a = App()
        assert "증권사에서 주문 상태를 확인하지 못했습니다" in a.text("warning") and "가상바이오" in a.text("warning"), a.text("warning")
    with desk("live") as w:                         # 걸린 주문이 없으면 묻지 않는다
        w.broker.get_order = lambda oid: 1 / 0
        a = App()
        assert "확인하지 못했습니다" not in a.text() and "증권사에서 방금 확인" not in a.text()


def test_fill_seen_while_saving_is_not_overwritten():
    with desk() as w:
        a = App().click(f"desk.pick.{A}").set("number_input", f"desk.in.stop.{A}", 45.0)
        real = S.save_bracket
        S.save_bracket = lambda *x, **k: {"ok": False, "changed": True, "errors": ["방금 이 종목의 체결이 확인되어 저장하지 않았습니다"], "warnings": []}
        try:
            a.click(f"desk.save.{A}")
        finally:
            S.save_bracket = real
        assert "방금 체결이 확인됐습니다" in a.text("warning") and "저장했습니다" not in a.text("success") and a.ss["desk.draft"][A]["stop"] == 45.0


def test_empty_balance_is_never_ticked_for_the_user():
    import streamlit as st

    with desk("live") as w:
        w.broker.positions = {}
        st.cache_data.clear()
        a = App().click("desk.sync_open")
        assert "빈 잔고" in a.text("error")
        i = a.dlg["id"]
        assert not any(a.at.checkbox(key=f"desk.sync.{x['key']}.{i}").value for x in a.dlg["diffs"]) and a.yes.disabled
        a.answer(False)
        assert len(S.portfolio()["positions"]) >= 4                     # 아무것도 지워지지 않았다


def test_order_made_in_the_broker_app_is_warned_not_touched():
    with desk("live") as w:
        w.broker.app_protect(KR, 150, 16000)
        a = _touch_auto(App(), KR).answer(True, agree=["ok"])
        assert "둘 다 발동하면 두 번 팔릴 수 있습니다" in a.text("warning") and "앱 조건주문과 겹침" in a.html()


def test_stop_already_passed_says_it_sells_at_once():
    with desk("live") as w:
        a = App().click(f"desk.pick.{A}").set("number_input", f"desk.in.stop.{A}", 52.45)
        a.set("radio", f"desk.in.stop_basis.{A}", "touch").set("radio", f"desk.mode.stop.{A}", "auto").answer(True, agree=["ok"])
        assert a.dlg["kind"] == "now" and "켜는 즉시 매도 주문이 나갑니다" in a.text("markdown") and a.yes.disabled and not w.broker.sent


def test_protect_fill_is_compared_with_the_leg_that_fired():
    with desk("live") as w:
        a = _touch_auto(App(), KR).answer(True, agree=["ok"])
        a.set("radio", f"desk.mode.tp.{KR}", "auto").answer(True, agree=["ok"])
        oid = next(i for i, o in w.broker.orders.items() if o["status"] == "new")
        w.broker.fire(oid, "tp", price=22600)
        S.run_daily()
        assert "익절가보다 +0.4%" in a.go("orders").html() and "손절가보다" not in a.html()


def test_kill_keeps_server_orders_until_asked():
    with desk("live") as w:
        a = _touch_auto(App(), KR).answer(True, agree=["ok"]).click("desk.kill")
        assert "보호주문 1건은 그대로 남아 손절을 계속 지킵니다" in a.html() and len(w.broker.live_protects()) == 1
        a.click("desk.unprotect")
        assert "다시 승인해야 합니다" in a.text("warning") and len(w.broker.live_protects()) == 1
        a.answer(False)
        assert len(w.broker.live_protects()) == 1
        a.click("desk.unprotect").answer(True)
        assert not w.broker.live_protects() and "재승인 필요" in a.html() and not a.has("desk.unprotect")
        a.click("desk.unkill").answer(True)
        assert not w.broker.live_protects() and not armed(KR)       # 정지를 풀어도 저절로 다시 걸리지 않는다


def test_first_live_run_explains_what_to_check():
    with desk("live", kill=True) as w:
        a = App()
        assert "전체 정지 중" in a.html() and all(x in a.html() for x in ("잔고 맞추기", "규칙 확인", "정지 해제"))
        # 정지 중에도 규칙은 승인해 둘 수 있다. 서버에는 해제할 때 걸린다(가이드 §5의 순서)
        _touch_auto(a, KR)
        assert "해제할 때까지" in a.text("warning")
        a.answer(True, agree=["ok"])
        assert armed(KR) and not w.broker.sent and "아직 서버에 걸지 않았습니다" in a.text("warning") and "안 걸림" in a.html()
        a.click("desk.unkill")
        assert "해제하는 즉시 서버에 보호주문을 겁니다: 가상바이오" in a.text("markdown")
        a.answer(True)
        assert not S.status()["kill"]["on"] and len(w.broker.live_protects()) == 1 and "잔고 맞추기" not in a.html()
        assert "보호주문을 서버에 걸었습니다: 가상바이오" in a.text("success") and "토스 서버 감시" in a.html()


def test_release_does_not_sell_a_breached_stop_on_the_spot():
    with desk("live", kill=True) as w:
        with S.make_engine().store.edit_book() as b:
            b.find(KR)["stop_basis"] = "touch"
        assert S.arm_rule(KR, "stop", confirm_live=True)["ok"]
        with S.make_engine().store.edit_book() as b, S.make_engine().store.edit_state() as st:       # 승인 뒤 가격이 손절가 아래로
            b.find(KR)["stop"] = st["rules"][KR]["stop"]["level"] = 19000
        a = App().click("desk.unkill")
        assert "지금 손절가 아래에 있는 종목: **가상바이오**" in a.text("warning")
        a.answer(True)
        assert not w.broker.sent and "다음 점검에서 판정합니다" in a.text("error")


# ---------------------------------------------------------------- 보유 입력·동기화
def test_add_edit_delete_holding():
    with desk():
        a = App().click("desk.add")
        i = a.dlg["id"]
        a.set("text_input", f"desk.f.ticker.{i}", "zznew")
        assert "$48.20" in a.text("success")                        # 시세가 잡히는지 먼저 확인해 준다
        a.answer(True)
        assert not a.closed and "수량" in a.text("error")            # 빈 칸 → 창과 입력이 남는다
        a.set("number_input", f"desk.f.shares.{i}", 10.5).set("number_input", f"desk.f.cost.{i}", 50.0).answer(True)
        k = "US:ZZNEW"
        h = book(k)
        assert (h["shares"], h["cost"], h["stop"], h.get("buy_date")) == (10.5, 50.0, None, None) and a.closed
        assert a.ss["desk.sel"] == k and "손절을 먼저 정하세요" in a.text("info")
        assert 0 < a.ss["desk.draft"][k]["stop"] < 48.2             # 2.5×ATR은 제안(초안)일 뿐 저장하지 않는다
        assert "10.5주" in a.html() and "소수점 0.5주는 자동 매도되지 않습니다" in a.text("warning")
        assert "소수점" not in a.click(f"desk.pick.{A}").text("warning")       # 해당 종목에만
        a.click(f"desk.pick.{k}").click(f"desk.edit.{k}")
        a.set("date_input", f"desk.f.date.{a.dlg['id']}", dt.date(2026, 12, 1)).answer(True)
        assert book(k)["buy_date"] == "2026-12-01" and "26-12-01" in a.html() and book(k)["shares"] == 10.5
        a.click(f"desk.edit.{k}").click(f"desk.del.{a.dlg['id']}")
        assert a.dlg["kind"] == "remove" and book(k)
        a.answer(True)
        assert book(k) is None and a.closed and f"desk.pick.{k}" not in [b.key for b in a.at.button]


def test_sync_with_broker():
    import streamlit as st

    with desk("live") as w:
        assert "잔고와 다름" not in App().text("warning")
        w.broker.positions = {**w.broker.positions, A: 37, "US:ZZNEW": 5}
        w.broker.positions.pop(PH)
        st.cache_data.clear()
        a = App()
        assert "예시로보틱스 장부 40주, 증권사 37주" in a.text("warning") and "잔고 불일치" in a.html()
        a.click("desk.sync_open")
        i = a.dlg["id"]
        on = {x["key"]: a.at.checkbox(key=f"desk.sync.{x['key']}.{i}").value for x in a.dlg["diffs"]}
        assert on == {A: True, "US:ZZNEW": True, PH: False}         # 장부에서 제거는 기본 해제
        a.answer(True)
        assert book(A)["shares"] == 37 and book("US:ZZNEW")["shares"] == 5 and book(PH) and "규칙 확인" in a.html()


def test_sync_split():
    import streamlit as st

    with desk("live") as w:
        assert S.arm_rule(A, "stop", confirm_live=True)["ok"]
        w.broker.positions[A], w.broker.avg[A] = 320, 31.20 / 8
        st.cache_data.clear()
        a = App().click("desk.sync_open")
        assert "8:1 분할로 보입니다" in a.text("info") and "같은 비율로" in a.text("info") and "다시 승인" in a.text("info")
        a.answer(True)
        h = book(A)
        assert (h["shares"], h["cost"]) == (320, 3.9) and abs(h["stop"] - 46.5 / 8) < 0.01 and not armed(A)


# ---------------------------------------------------------------- 주문
def fill_ticket(a: App, ticker="ZZNEW", qty=12) -> App:
    a.go("orders").set("text_input", a.key("desk.t.ticker"), ticker)
    return a.set("number_input", a.key("desk.t.qty"), qty)


def test_ticket_sizing_and_preview():
    with desk():
        a = fill_ticket(App("orders"), qty=30)
        t = a.ss["desk.ticket"]
        assert t["limit_price"] == 48.2 and 0 < t["stop"] < 48.2 and t["stop_from"] == "2.5×ATR 제안"
        assert "권장 수량 <b>27주</b> = 계좌 1% ($110.00)" in a.html() and "권장 27주보다 많습니다" in a.html()
        assert "미국장 마감. 지금 접수됩니다. 프리마켓에서 먼저 체결될 수 있고, 안 되면 정규장(12/22 23:30)까지 이어집니다" in a.html()
        a.click(a.key("desk.t.use"))
        assert a.ss["desk.ticket"]["qty"] == 27
        # 시장가로 바꾸면 적어 둔 지정가가 아니라 현재가로 계산한다
        a.set("number_input", a.key("desk.t.limit_price"), 100.0).set("radio", a.key("desk.t.order_type"), "market")
        assert "권장 수량 <b>27주</b>" in a.html() and "토스증권은 미국장 시장가 예약을 받지 않습니다" in a.text("warning")
        a.set("radio", a.key("desk.t.order_type"), "limit").set("number_input", a.key("desk.t.limit_price"), 48.2)
        a.set("number_input", a.key("desk.t.stop"), None)
        assert "손절가를 정하면 권장 수량" in a.html()
        a.set("number_input", a.key("desk.t.qty"), 100).click(a.key("desk.t.preview"))
        assert a.closed and "한도" in a.text("error") and a.ss["desk.ticket"]["qty"] == 100     # 오류여도 입력은 남는다
        # 토스는 국내 주식 예약을 받지 않는다 → 장이 닫혀 있으면 미리보기부터 막고 이유를 말한다
        a.go("holdings").click(f"desk.pick.{KR}").click(f"desk.sell.{KR}")
        assert a.at.button(key=a.key("desk.t.preview")).disabled and "예약을 받지 않습니다" in a.text("warning")


def test_korean_name_picks_one_instrument_or_none():
    """국내 종목은 이름으로도 찾는다. 여러 개가 맞거나 없으면 티켓을 비운다(앞 종목이 남으면 엉뚱한 주문이 된다)."""
    from screener.trading import service

    names = [("999010", "가상바이오"), ("999011", "가상바이오우"), ("999020", "샘플전자")]
    real = service._search_kr_names
    service._search_kr_names = lambda text, limit=8: [r for r in names if text.replace(" ", "") in r[1]]
    try:
        assert service.find_ticker("KR", "샘플")["ticker"] == "999020"
        assert service.find_ticker("KR", "가상 바이오")["ticker"] == "999010"          # 정확히 같은 이름이 하나면 그것
        assert service.find_ticker("KR", "가상")["ok"] is False and len(service.find_ticker("KR", "가상")["matches"]) == 2
        assert service.find_ticker("KR", "한국항공우주")["ok"] is False                 # 한글 6글자를 코드로 오인하지 않는다
        assert service.find_ticker("KR", "0101n0")["ticker"] == "0101N0" and service.find_ticker("US", "aapl")["ticker"] == "AAPL"
        with desk():
            a = App("orders")
            a.set("selectbox", a.key("desk.t.market"), "KR").set("text_input", a.key("desk.t.ticker"), "샘플")
            assert (a.ss["desk.ticket"]["market"], a.ss["desk.ticket"]["ticker"]) == ("KR", "999020")
            a.set("text_input", a.key("desk.t.ticker"), "가상")
            t = a.ss["desk.ticket"]
            assert t["ticker"] == "" and t["limit_price"] is None and t["market"] == "KR", t
            assert "여러 개" in a.text("warning") and "999010" in a.text("warning")
    finally:
        service._search_kr_names = real


def test_double_submit_is_one_order():
    with desk("live") as w:
        a = fill_ticket(App("orders"))
        cid = a.ss["desk.ticket"]["client_id"]
        a.click(a.key("desk.t.preview"))
        assert not w.broker.sent and a.dlg["kind"] == "order" and a.yes.disabled
        assert "실제 주문 보내기 (12주, $578.40)" in a.yes.label.replace("\\", "") and "실제 돈으로 주문합니다" in a.html()
        assert "지금 접수됩니다. 프리마켓에서 먼저 체결될 수 있고" in a.html()     # 토스에는 예약주문이 없다
        old = dict(a.dlg)
        a.answer(True, agree=["ok"])
        assert len(w.broker.sent) == 1 and a.closed and "접수됨" in a.text("success")
        assert a.ss["desk.ticket"]["client_id"] != cid              # 전송이 끝나면 새 티켓
        # 첫 처리와 겹쳐 두 번째 클릭이 들어온 상황: 같은 창이 되살아나도 주문은 한 건
        a.ss["desk.dlg"] = old
        a.run().answer(True, agree=["ok"])
        assert len(w.broker.sent) == 1 and [o["key"] for o in S.orders()] == [f"manual:{cid}"]
        assert "미체결 1건" in a.text("markdown")


def test_unknown_result_says_do_not_resend():
    with desk("live") as w:
        a = fill_ticket(App("orders"))
        cid = a.ss["desk.ticket"]["client_id"]
        a.click(a.key("desk.t.preview"))
        w.broker.next = "timeout"
        a.answer(True, agree=["ok"])
        assert "다시 누르지 마세요" in a.text("error") and a.ss["desk.ticket"]["client_id"] != cid and "결과 불명" in a.html()
        assert "다시 보내지 마세요" in a.run().text("error")               # 다음 실행에서도 남는다
        assert "확인하지 못했습니다" in a.go("holdings").text("error")


def test_rejected_order_keeps_the_inputs():
    with desk("live") as w:
        a = fill_ticket(App("orders"))
        cid = a.ss["desk.ticket"]["client_id"]
        a.click(a.key("desk.t.preview"))
        w.broker.next = "reject"
        a.answer(True, agree=["ok"])
        t = a.ss["desk.ticket"]
        assert "증거금 부족" in a.text("error") and (t["ticker"], t["qty"], t["limit_price"]) == ("ZZNEW", 12, 48.2) and t["client_id"] != cid
        a.click(a.key("desk.t.preview")).answer(True, agree=["ok"])
        assert len(w.broker.sent) == 2 and "접수됨" in a.text("success")      # 고쳐서 다시 낸 주문은 새 주문이다


def test_confirmation_expires_after_60s():
    with desk():
        a = fill_ticket(App("orders"))
        a.click(a.key("desk.t.preview"))
        a.ss["desk.dlg"] = {**a.dlg, "at": time.time() - 61}
        a.yes.click()
        a.run()
        assert not S.orders() and "60초가 지나" in a.text("info") and a.yes.disabled


def test_confirmation_does_not_cross_the_opening_bell():
    """개장 직전에 연 확인 창을 개장 뒤에 누르면 다음 날 주문이 된다 → 미리보기부터 다시."""
    with desk() as w:
        w.clock_offset = 2 * 3600 + 24 * 60 + 40                    # 23:29:40 KST
        a = fill_ticket(App("orders"))
        a.click(a.key("desk.t.preview"))
        w.clock_offset += 40                                        # 23:30:20 — 미국장이 열렸다
        a.yes.click()
        a.run()
        assert not S.orders() and "장이 열리거나 닫혔습니다" in a.text("info") and a.yes.disabled


def test_blocked_entry_is_confirmed_separately():
    with desk() as w:
        (w.dir / "account_state.json").write_text('{"cap_pct": 6, "block_new": true, "reasons": ["히트 8.0% > 6%"]}', encoding="utf-8")
        a = fill_ticket(App("orders"))
        a.click(a.key("desk.t.preview"))
        assert "신규 진입 차단" in a.text("error") and a.yes.disabled
        a.answer(True, agree=["need0"])
        assert len(S.orders()) == 1


def test_sell_ticket_from_holding_and_cancel():
    with desk("live") as w:
        a = App().click(f"desk.pick.{A}").click(f"desk.sell.{A}").moved("orders")
        t = a.ss["desk.ticket"]
        assert (t["side"], t["ticker"], t["qty"], t["limit_price"]) == ("sell", "EXRB", 40, 52.4)
        a.click(a.key("desk.t.half"))
        a.click(a.key("desk.t.preview"))
        assert "예상 실현손익" in a.html() and "남는 수량 20주" in a.html()
        a.answer(True, agree=["ok"])
        k = S.orders()[0]["key"]
        assert w.broker.sent[-1].side == "sell" and w.broker.sent[-1].qty == 20
        a.click(f"desk.cancel_order.{k}")
        assert a.dlg["kind"] == "cancel" and S.orders()[0]["open"]
        a.answer(True)
        assert S.orders()[0]["status"] == "cancelled" and "취소했습니다" in a.text("success")


def test_buy_fill_offers_to_save_the_stop():
    with desk("live") as w:
        with S.make_engine().store.edit_book() as b:
            b.find(A)["stop"] = None
        a = fill_ticket(App("orders"), "EXRB", 2)
        a.set("number_input", a.key("desk.t.stop"), 47.0).click(a.key("desk.t.preview")).answer(True, agree=["ok"])
        w.broker.fill(next(iter(w.broker.orders)), price=52.0)
        S.run_daily()
        a.go("orders")
        assert "매수가 체결됐습니다. 손절 $47.00를 이 종목에 저장할까요?" in a.text("info") and book(A)["stop"] is None
        a.click(a.key("desk.stopsave."))
        assert book(A)["stop"] == 47.0 and book(A)["shares"] == 42 and "저장할까요" not in a.text("info")


def test_ticket_plans_the_exit_too():
    """살 때 정한 손절·익절이 확인 창에 금액으로 보이고, 체결된 뒤 한 번에 저장된다. 켜 둔 자동 매도의 가격은 바꾸지 않는다."""
    with desk("live") as w:
        with S.make_engine().store.edit_book() as b:
            b.find(A).update(stop=None, take_profit=None)
        a = fill_ticket(App("orders"), "EXRB", 2)
        a.set("number_input", a.key("desk.t.stop"), 47.0).set("number_input", a.key("desk.t.take_profit"), 63.2).click(a.key("desk.t.preview"))
        assert "익절 $63.20에 팔리면 예상 이익 <b>+$21.60</b> (손익비 1 : 2.0)" in a.html() and "예상 손실 <b>−$10.80</b>" in a.html()
        a.answer(True, agree=["ok"])
        w.broker.fill(next(iter(w.broker.orders)), price=52.0)
        S.run_daily()
        a.go("orders")
        assert "손절 $47.00, 익절 $63.20를 이 종목에 저장할까요?" in a.text("info") and book(A)["take_profit"] is None
        a.click(a.key("desk.stopsave."))
        assert (book(A)["stop"], book(A)["take_profit"]) == (47.0, 63.2) and "저장할까요" not in a.text("info") and not armed(A)


# ---------------------------------------------------------------- 엔진
def _breach(w) -> None:
    """다음 날 21:05로 옮기고, 예시로보틱스가 손절가 아래에서 마감한 봉을 더한다."""
    w.clock_offset = 86400
    S.deps.bars.rows[A].append((dt.date(2026, 12, 22), 47.0, 47.5, 45.0, 45.5))


def test_check_now_previews_before_running():
    with desk() as w:
        S.arm_rule(A, "stop")
        _breach(w)
        a = App("engine").click("desk.dry_btn")
        assert "미리보기" in a.text("markdown") and "낼 주문 1건" in a.text("markdown") and "예시로보틱스" in a.html()
        assert not S.orders() and S.status()["last_daily"] is None  # 미리보기는 아무것도 바꾸지 않는다
        a.click("desk.run_btn")
        assert len(S.orders()) == 1 and "점검을 마쳤습니다" in a.text("success") and not a.has("desk.run_btn")
        a.go("holdings")
        assert "손절 주문 나감" in a.html() and "매도 예정입니다" in a.text("warning")
        assert "예시로보틱스" in a.go("orders").html() and "미체결 1건" in a.text("markdown")


def test_alert_only_breach_offers_a_sell_ticket():
    with desk() as w:
        S.run_daily()
        _breach(w)
        S.run_daily()
        a = App()
        assert "손절가 아래 — 다시 정하세요" in a.html() and "새로 정하거나 매도하세요" in a.text("error") and not S.orders()
        a.click(f"desk.sellnow.stop.{A}")
        assert a.ss["desk.ticket"]["side"] == "sell" and a.ss["desk.ticket"]["qty"] == 40 and a.key("desk.t.preview")


def test_stale_preview_cannot_run():
    with desk():
        a = App("engine").click("desk.dry_btn")
        S.save_holding({"market": "US", "ticker": "EXRB", "cost": 30.0}, create=False)
        a.run()
        assert a.at.button(key="desk.run_btn").disabled and "다시 미리보기" in a.text("info")


def test_connection_check_is_read_only():
    with desk("live") as w:
        w.broker.connection_report = lambda: {"ok": False, "token": "정상", "errors": ["허용 IP가 아닙니다"], "holdings": 5}
        a = App("engine").click("desk.ping_btn")
        assert "허용 IP가 아닙니다" in a.text("error") and "정상" in a.html() and "토스증권 연결 실패" in a.html() and not w.broker.sent
        del w.broker.connection_report
        assert "연결됨" in a.click("desk.ping_btn").html()
        assert "client_id" in a.text("markdown")                    # 연결 가이드를 화면에서 읽을 수 있다


def test_daily_due_calendar():
    from screener.ui.desk import common as C

    due = lambda *t: C.daily_due(dt.datetime(*t, tzinfo=dt.timezone.utc)).strftime("%m-%d")      # noqa: E731
    assert due(2026, 12, 22, 12, 5) == "12-21"                      # 21:05 — 오늘 점검은 아직 도는 중일 수 있다
    assert due(2026, 12, 22, 12, 31) == "12-22" and due(2026, 12, 26, 3) == "12-25" and due(2026, 12, 28, 3) == "12-25"


def test_formats():
    from screener.ui.desk import common as C

    assert C.money("US", -12.3) == "−$12.30" and C.money("US", 1234.5, sign=True) == "+$1,234" and C.money("KR", -300000) == "−300,000원"
    assert C.money("US", 1446, cents=True) == "$1,446.00" and C.pct(-0.04) == "0.0%" and C.pct(3.21) == "+3.2%"
    assert C.shares_text(40) == "40주" and C.shares_text(10.5) == "10.5주" and C.shares_text(1234.25) == "1,234.25주"
    assert C.md("$1 → $2") == "\\$1 → \\$2"                          # 두 $ 사이가 수식으로 읽히지 않게
    from screener.ui.desk import holdings as H
    assert H._ratio(8.0) == "8:1 분할" and H._ratio(0.1) == "1:10 병합" and H._ratio(1.5) == "1.5:1 분할"


# ---------------------------------------------------------------- 브라우저(있을 때만)
IMG = ROOT / "docs/img"


def _start(folder: Path, mode: str, env: dict) -> tuple[subprocess.Popen, str]:
    """운영체제가 준 빈 포트로 띄운다(여러 시험을 동시에 돌려도 서로의 서버를 보지 않게). 뺏기면 다시 받는다."""
    log = folder / "server.log"
    for _ in range(3):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        with open(log, "w", encoding="utf-8") as out:
            proc = subprocess.Popen(
                [sys.executable, "-m", "streamlit", "run", str(ROOT / "tests/_desk_app.py"), "--server.port", str(port),
                 "--server.address", "127.0.0.1", "--server.headless", "true", "--server.fileWatcherType", "none"],
                cwd=ROOT, env={**os.environ, "PYTHONUTF8": "1", "DESK_TEST_DIR": str(folder), "DESK_TEST_MODE": mode, **env}, stdout=out, stderr=out)
        url = f"http://127.0.0.1:{port}"
        for _ in range(160):
            if proc.poll() is not None:
                break
            try:
                urllib.request.urlopen(url + "/_stcore/health", timeout=1).read()
                time.sleep(0.5)
                if proc.poll() is None:
                    return proc, url
            except OSError:
                time.sleep(0.5)
        if proc.poll() is None:
            proc.terminate()
    raise AssertionError("streamlit을 띄우지 못함: " + log.read_text(encoding="utf-8", errors="replace")[-800:])


@contextlib.contextmanager
def _serve(folder: Path, mode: str = "paper", **env):
    proc, url = _start(folder, mode, env)
    try:
        yield url
    finally:
        proc.terminate()                    # 이 시험이 띄운 자식만
        proc.wait(timeout=15)


class Tab:
    """Playwright 페이지 + 자주 쓰는 동작."""

    def __init__(self, browser, url: str, w: int = 1280, h: int = 960, **k):
        self.p, self.url, self.errors = browser.new_context(viewport={"width": w, "height": h}, **k).new_page(), url, []
        self.p.on("pageerror", lambda e: self.errors.append(str(e)))

    def open(self, page: str = "holdings") -> "Tab":
        self.p.goto(f"{self.url}/{page}")
        self.p.locator(".dk-band").first.wait_for(timeout=60_000)
        return self.idle(500)

    def idle(self, ms: int = 250) -> "Tab":
        self.p.wait_for_timeout(300)
        self.p.locator("[data-testid=stApp][data-test-script-state=notRunning]").wait_for(timeout=60_000)
        self.p.wait_for_timeout(ms)
        return self

    def button(self, name: str):
        return self.p.get_by_role("button", name=name)

    def click(self, name: str) -> "Tab":
        self.button(name).first.click()
        return self.idle()

    def radio(self, key: str, text: str) -> "Tab":
        self.p.locator(f".st-key-{key}").get_by_text(text, exact=True).click()
        return self.idle(400)

    def chart(self):
        fr = self.p.frame_locator("iframe[title*='bracket_chart']")
        fr.locator(".handle.stop .pill").wait_for()
        return fr

    def stop_line(self) -> float:
        return float(self.chart().locator(".handle.stop").get_attribute("aria-valuenow"))

    def drag_stop(self, dy: float) -> "Tab":
        pill = self.chart().locator(".handle.stop .pill")
        pill.scroll_into_view_if_needed()
        self.p.wait_for_timeout(300)
        b = pill.bounding_box()
        x, y = b["x"] + b["width"] / 2, b["y"] + b["height"] / 2
        self.p.mouse.move(x, y); self.p.mouse.down(); self.p.mouse.move(x, y + dy, steps=8); self.p.mouse.up()
        return self.idle(500)

    def top(self) -> "Tab":
        self.p.evaluate("document.querySelector('[data-testid=stMain]').scrollTo(0, 0)")
        self.p.wait_for_timeout(200)
        return self

    def fits(self) -> None:
        """가로로 넘치거나 잘린 곳이 없는가."""
        over = self.p.evaluate("""() => { const m = document.querySelector('[data-testid=stMain]');
            const bad = [...document.querySelectorAll('.dk-row, .dk-plan > div, .dk-tiles > div, .dk-change, .dk-guard, .dk-orders, .st-key-desk_band')]
              .filter((e) => e.scrollWidth > e.clientWidth + 1).map((e) => e.className + ': ' + e.textContent.slice(0, 60));
            return [m.scrollWidth - m.clientWidth, bad]; }""")
        assert over[0] <= 1 and not over[1], (self.p.viewport_size, self.p.url, over)

    def shot(self, name: str, h: int = 0) -> None:
        self.top()
        if h:
            self.p.set_viewport_size({"width": self.p.viewport_size["width"], "height": h})
            self.p.wait_for_timeout(800)
        self.p.screenshot(path=IMG / name)


def _paper_flow(browser, folder: Path) -> None:
    """끌기 → 저장 → 새로고침 → 자동 매도 승인 → 칩. 그리고 두 번 누른 주문."""
    W.write_data(folder)
    disk = lambda key: next(h for h in json.loads((folder / "holdings.json").read_text(encoding="utf-8"))["holdings"]          # noqa: E731
                            if f"{h['market']}:{h['ticker']}" == key)
    with _serve(folder, DESK_TEST_REFRESH="2") as url:
        t = Tab(browser, url).open().click("예시로보틱스 선택")
        before = t.stop_line()
        t.drag_stop(30)
        new = t.stop_line()
        assert before == 46.5 and new < before and disk(A)["stop"] == 46.5, "놓은 것만으로 저장되면 안 된다"
        stop_box = t.p.get_by_label("손절가($)", exact=True)       # exact: 도움말 버튼("Help for 손절가($)")과 구분한다
        assert float(stop_box.input_value()) == new and t.p.locator(".dk-dirty").count() == 1
        t.click("변경 저장")
        assert disk(A)["stop"] == new and t.p.locator(".dk-dirty").count() == 0
        t.open().click("예시로보틱스 선택")
        assert t.stop_line() == new and float(t.p.get_by_label("손절가($)", exact=True).input_value()) == new
        print(f"  ok  차트에서 손절선 드래그 {before} → {new}, 변경 저장, 새로고침 후에도 유지")

        t.radio("desk-mode-stop-US-EXRB", "자동 매도")
        dlg = t.p.get_by_role("dialog")
        assert dlg.is_visible() and "자동 매도를 켭니다" in dlg.inner_text() and disk(A).get("stop_mode", "alert") == "alert"
        t.click("자동 매도 켜기")
        row = t.p.locator(".st-key-desk_row_US_EXRB")
        assert "손절 자동 켜짐" in row.inner_text() and disk(A)["stop_mode"] == "auto" and not dlg.is_visible()
        t.drag_stop(-40)
        assert t.stop_line() == new and t.chart().locator("#lock").is_visible() and t.button("가격 바꾸기").is_visible()
        print("  ok  자동 매도 승인 → 칩 '자동 켜짐', 차트 잠김(끌어도 그대로)")

        t.click("가상바이오 선택").radio("desk-in-stop_basis-KR-999010", "장중 도달").radio("desk-mode-stop-KR-999010", "자동 매도").click("자동 매도 켜기")
        assert "토스 서버(가상) 감시" in t.p.locator(".st-key-desk_row_KR_999010").inner_text() and "만료" in t.p.locator(".dk-guard").inner_text()
        t.fits()
        print("  ok  장중 도달 + 자동 → 서버 보호주문이 걸리고 한 줄로 보인다")

        t.open("orders")
        t.p.get_by_label("티커").fill("ZZNEW"); t.p.get_by_label("티커").press("Enter"); t.idle()
        t.p.get_by_label("수량(주)").fill("12"); t.p.get_by_label("수량(주)").press("Enter"); t.idle()
        fr = t.p.frame_locator("iframe[title*='bracket_chart']")
        fr.locator("canvas").wait_for()
        box, y = fr.locator("canvas").bounding_box(), fr.locator("body").evaluate("() => yOf(A.last)")
        x, sized = box["x"] + box["width"] * .6, t.p.locator(".dk-size").inner_text()
        for label, dy in (("손절가($)", 45), ("익절가($)", -45)):
            cell = t.p.get_by_role("spinbutton", name=label)
            old = cell.input_value()
            t.p.mouse.move(x, box["y"] + y + dy / 3); t.p.mouse.down(); t.p.mouse.move(x, box["y"] + y + dy, steps=6); t.p.mouse.up(); t.idle(400)
            now = cell.input_value()
            assert now != old and (float(now) < 48.2) == (dy > 0), (label, old, now)
        assert t.p.locator(".dk-size").inner_text() != sized and t.p.get_by_label("수량(주)").input_value() == "12"
        print("  ok  주문 화면: 차트를 눌러 끌면 손절가·익절가 칸과 권장 수량이 따라 바뀐다")
        t.click("미리보기")
        assert dlg.is_visible()
        t.p.keyboard.press("Escape"); t.idle()
        t.click("권장 수량 넣기")
        assert not dlg.is_visible(), "닫은 확인 창이 다시 열리면 안 된다"
        t.click("미리보기")
        t.button("페이퍼로 주문").dblclick()
        dlg.wait_for(state="hidden", timeout=20_000)
        t.p.get_by_text("미체결 1건").wait_for(timeout=20_000)
        t.idle(600)
        sent = [json.loads(x) for x in (folder / "orders.paper.jsonl").read_text(encoding="utf-8").splitlines()]
        assert sum(e["event"] == "intent" and e["key"].startswith("manual:") for e in sent) == 1, "두 번 눌러도 주문은 한 건"
        assert not dlg.is_visible() and "미체결 1건" in t.p.locator("[data-testid=stMain]").inner_text()
        t.fits()
        print("  ok  확인 버튼 더블클릭 → 주문 1건, Esc로 닫은 창은 다시 열리지 않음")

        W.install(folder)
        S.set_kill(True, "밖에서 정지")
        t.p.locator(".dk-kill").wait_for(timeout=15_000)
        assert "밖에서 정지" in t.p.locator(".dk-kill").inner_text() and t.button("미리보기").count() + 1
        t.idle().click("정지 해제").p.get_by_role("dialog").get_by_role("button", name="해제", exact=True).click()
        t.idle(500)
        assert not S.status()["kill"]["on"] and t.button("전체 정지").is_visible()
        S.deps.reset()
        print("  ok  밖에서 켠 전체 정지가 열린 화면에 저절로 나타나고, 해제는 확인을 거친다")

        # 다른 페이지에 다녀와도 스크리너 설정이 남는다(상단 메뉴 = 같은 세션)
        t.p.get_by_role("link", name="스크리너").click(); t.idle(800)
        t.p.locator(".st-key-table-q input").fill("TST0"); t.p.locator(".st-key-table-q input").press("Enter"); t.idle()
        t.p.get_by_role("link", name="엔진·연결").click(); t.idle(600)
        t.fits()
        t.p.get_by_role("link", name="스크리너").click(); t.idle(800)
        assert t.p.locator(".st-key-table-q input").input_value() == "TST0"
        t.click("주문 준비")
        assert t.p.url.endswith("/orders") and t.p.get_by_label("티커").input_value().startswith("TST")
        print("  ok  상단 메뉴로 오가도 스크리너 값 유지, [주문 준비]가 티켓을 넘긴다")
        assert not t.errors, t.errors

        m = Tab(browser, url, 390, 844, device_scale_factor=2)
        for page in ("holdings", "orders", "engine"):
            m.open(page).fits()
        m.open()
        save, card = m.button("가격 바꾸기").or_(m.button("변경 저장")).first, m.p.locator(".st-key-desk_change")
        assert save.bounding_box()["width"] > card.bounding_box()["width"] * 0.85, "좁은 화면의 저장 버튼은 전체 폭"
        m.p.evaluate("document.querySelector('[data-testid=stMain]').scrollTo(0, 1500)"); m.p.wait_for_timeout(300)
        assert 0 < m.p.locator(".st-key-desk_band").bounding_box()["y"] < 120 and m.button("전체 정지").is_visible()
        print("  ok  390px: 가로 넘침 없음, 저장 버튼 전체 폭, 띠와 전체 정지 고정")


def _slow_prices(browser, folder: Path) -> None:
    """시세가 느린 날에도 띠는 먼저 뜨고, [전체 정지]는 조회를 기다리지 않는다."""
    W.write_data(folder)
    with _serve(folder, DESK_TEST_SLOW="6") as url:
        t = Tab(browser, url)
        t.p.goto(url + "/holdings")
        stop = t.button("전체 정지")
        stop.wait_for(timeout=30_000)
        t0 = time.monotonic()
        stop.click()
        state = folder / "trading_state.paper.json"
        while not (state.exists() and json.loads(state.read_text(encoding="utf-8"))["kill"]["on"]):
            assert time.monotonic() - t0 < 3, "정지가 시세 조회를 기다렸다"
            time.sleep(0.05)
        print(f"  ok  시세 조회(6초) 중에 누른 전체 정지가 {time.monotonic() - t0:.1f}초 만에 적용")
        t.p.locator(".dk-kill").wait_for(timeout=30_000)
        t.p.locator(".st-key-desk_list").wait_for(timeout=60_000)

        # 점검이 도는 중에도 마찬가지. 점검은 뒤에서 끝까지 돌고 결과는 화면에 남는다
        W.install(folder)
        S.set_kill(False)
        S.deps.reset()
        t.open("engine").button("점검 미리보기").click()
        t.p.wait_for_timeout(1200)
        t0 = time.monotonic()
        t.button("전체 정지").click()
        while not json.loads(state.read_text(encoding="utf-8"))["kill"]["on"]:
            assert time.monotonic() - t0 < 3, "정지가 점검을 기다렸다"
            time.sleep(0.05)
        t.p.get_by_text("아직 아무것도 바꾸지 않았습니다").wait_for(timeout=90_000)
        print("  ok  점검이 도는 중에 누른 전체 정지도 바로 적용되고, 점검 결과는 화면에 남는다")


def _live_flow(browser, folder: Path) -> None:
    """실전(가짜 증권사): 빨간 띠 고정, 체크박스 없이는 눌리지 않음."""
    W.write_data(folder, "live")
    with _serve(folder, "live") as url:
        t = Tab(browser, url).open().click("예시로보틱스 선택")
        band = t.p.locator(".st-key-desk_band")
        assert "실전" in band.inner_text() and band.evaluate("e => getComputedStyle(e).backgroundColor") == "rgb(179, 19, 15)"
        head = t.p.locator("[data-testid=stHeader]").bounding_box()
        assert t.top().p.locator(".st-key-desk_band").bounding_box()["y"] >= head["height"] - 1, "상단 메뉴가 띠를 가리면 안 된다"
        t.radio("desk-mode-stop-US-EXRB", "자동 매도")
        dlg, ok = t.p.get_by_role("dialog"), t.button("자동 매도 켜기")
        assert "실제 계좌에서 팔립니다" in dlg.inner_text() and ok.is_disabled()
        dlg.get_by_text("실제 계좌에서 자동으로 매도되는 것에 동의합니다").click(); t.idle()
        assert ok.is_enabled() and ok.evaluate("e => getComputedStyle(e).backgroundColor") == "rgb(179, 19, 15)"
        t.click("자동 매도 켜기")
        assert "손절 자동 켜짐" in t.p.locator(".st-key-desk_row_US_EXRB").inner_text()
        t.p.evaluate("document.querySelector('[data-testid=stMain]').scrollTo(0, 900)"); t.p.wait_for_timeout(300)
        assert 0 < band.bounding_box()["y"] < 90 and band.is_visible()
        t.fits()
        assert not t.errors, t.errors
        print("  ok  실전: 빨간 띠가 스크롤해도 남고, 동의 체크 전에는 승인 버튼이 눌리지 않는다")


def _screenshots(browser, folder: Path) -> None:
    W.showcase(folder)
    with _serve(folder) as url:
        t = Tab(browser, url, 1280, 960, color_scheme="light")
        t.open().click("가상바이오 선택").click("가격 바꾸기").drag_stop(-22).shot("desk-holdings.png", 2040)
        t.open("orders")
        t.p.get_by_label("티커").fill("ZZNEW"); t.p.get_by_label("티커").press("Enter"); t.idle()
        t.click("권장 수량 넣기").shot("desk-orders.png", 940)
        t.open("engine").click("점검 미리보기").shot("desk-engine.png", 830)       # 아래쪽에는 이 PC의 폴더 경로가 보인다
        m = Tab(browser, url, 390, 844, device_scale_factor=2, color_scheme="light")
        m.open().shot("desk-mobile.png", 1240)
    print("  docs/img/desk-*.png 저장")


def browser_tests(shots: bool, only: str = "") -> bool:
    try:
        from playwright.sync_api import Error, sync_playwright
    except ImportError:
        print("  브라우저 시험 건너뜀: playwright 없음")
        return False
    with sync_playwright() as p:
        try:
            browser = p.chromium.launch()
        except Error as e:
            print("  브라우저 시험 건너뜀: chromium 없음 (" + str(e).splitlines()[0][:80] + ")")
            return False
        try:
            parts = {"paper": _paper_flow, "slow": _slow_prices, "live": _live_flow, **({"shots": _screenshots} if shots else {})}
            for i, part in enumerate(f for name, f in parts.items() if only in ("", name)):
                d = Path(TMP.name) / f"browser{i}"
                d.mkdir()
                part(browser, d)
        finally:
            browser.close()
    return True


if __name__ == "__main__":
    only = sys.argv[sys.argv.index("--part") + 1] if "--part" in sys.argv else ""
    if only in ("", "app"):
        run(globals(), "트레이딩 화면(AppTest)")
    done = only != "app" and browser_tests("--screenshots" in sys.argv, only)
    print("✅ 트레이딩 화면 시험 통과" + ("" if done else " (브라우저 부분 건너뜀)"))
