"""성과 페이지(screener/ui/desk/performance.py) — 보기 셋을 오가는 틀. AppTest, 합성 무대, 네트워크 없음.

    python tests/test_perf_page.py

보기 각각의 내용은 test_perf_equity · test_perf_tax · test_perf_exits가 본다. 여기서는 페이지가 등록돼 있는지,
고른 보기만 그리는지, 보기 하나가 터져도 나머지가 열리는지를 본다.
"""
from __future__ import annotations

import contextlib
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _desk_world as W  # noqa: E402
import _perf_samples_equity as EQ  # noqa: E402
import _perf_samples_tax as TX  # noqa: E402
from _trading_helpers import ROOT, run  # noqa: E402

from screener import fx as FX  # noqa: E402
from screener.trading import service as S  # noqa: E402
from screener.ui import desk  # noqa: E402
from screener.ui.desk import perf_equity, perf_exits, perf_tax, performance  # noqa: E402

os.environ.pop("DESK_TEST_DIR", None)
os.environ.update(TRADING_UI="1", APP_PASSWORD="", HOSTED="", TELEGRAM_BOT_TOKEN="", TELEGRAM_CHAT_ID="",
                  STREAMLIT_GLOBAL_DISABLE_WIDGET_STATE_DUPLICATION_WARNING="true")
TMP = tempfile.TemporaryDirectory(prefix="perf-page-", ignore_cleanup_errors=True)
APP = str(ROOT / "tests" / "_perf_page_app.py")
EQUITY, TAX, EXITS = (name for name, _ in performance.VIEWS)


def _no_market_rates(*a, **k):
    raise AssertionError("시험이 시장 환율을 받으려 했습니다")


FX.market_closes = _no_market_rates


class App:
    def __init__(self):
        from streamlit.testing.v1 import AppTest

        self.at = AppTest.from_file(APP, default_timeout=90)
        self.run()

    def run(self) -> "App":
        self.at.run()
        assert not self.at.exception, [e.value for e in self.at.exception]
        return self

    def pick(self, view: str) -> "App":
        self.at.session_state[performance.KEY] = view
        return self.run()

    def text(self) -> str:
        return "\n".join(x.value for k in ("error", "warning", "info", "caption", "markdown") for x in getattr(self.at, k)).replace("\\", "")

    def html(self) -> str:
        return "\n".join(e.proto.body for e in self.at.get("html"))


@contextlib.contextmanager
def stage(mode: str = "paper"):
    import streamlit as st

    with tempfile.TemporaryDirectory(prefix="perf-", dir=TMP.name, ignore_cleanup_errors=True) as d:
        W.write_data(Path(d), mode)
        TX.write_sample(d)
        EQ.write_sample(d, mode)
        st.cache_data.clear()
        perf_equity.set_index_source(EQ.index_source())
        try:
            yield W.install(Path(d), mode)
        finally:
            perf_equity.set_index_source(None)
            S.deps.reset()


def test_page_is_registered_between_orders_and_engine():
    import streamlit as st

    seen, real = [], st.Page
    st.Page = lambda fn, **k: seen.append((fn, k))          # 실행 중인 앱 밖에서는 st.Page가 만들어지다 만다 → 넘긴 값만 본다
    try:
        desk.pages()
    finally:
        st.Page = real
    assert [k["url_path"] for _, k in seen] == ["holdings", "orders", "performance", "engine"]
    assert seen[2][0] is performance.page and seen[2][1]["title"] == "성과"


def test_opens_on_the_equity_curve_and_draws_only_the_picked_view():
    with stage():
        a = App()
        assert a.at.session_state[performance.KEY] == EQUITY
        assert "계좌 평가액" in a.html() and "입출금 기록" in a.text()
        assert "귀속 연도" not in [s.label for s in a.at.selectbox] and "돌려 본 결과" not in a.text()
        a.pick(TAX)
        assert "귀속 마감" in a.html() and "계좌 평가액" not in a.html()
        a.pick(EXITS)
        assert "손절·익절 규칙을 과거에 돌려 본 결과" in a.text() and "기본값 그대로" in a.html() and "귀속 마감" not in a.html()
        assert "페이퍼" in a.html()                                   # 어느 보기에서나 띠(모드·전체 정지)가 맨 위에 있다


def test_a_forgotten_view_name_falls_back_to_the_first():
    with stage():
        a = App()
        a.at.session_state[performance.KEY] = "없어진 보기"
        a.run()
        assert a.at.session_state[performance.KEY] == EQUITY and "계좌 평가액" in a.html()


def test_one_broken_view_does_not_take_the_page_down():
    def boom():
        raise RuntimeError("원장을 읽다가 터짐")

    real = perf_tax.render
    perf_tax.render = boom
    try:
        with stage():
            a = App().pick(TAX)
            errors = "\n".join(e.value for e in a.at.error)
            assert "세금 원장" in errors and "RuntimeError" in errors and "다른 보기는 그대로" in errors
            assert "계좌 평가액" in a.pick(EQUITY).html()
            assert "기본값 그대로" in a.pick(EXITS).html()
    finally:
        perf_tax.render = real


def test_exits_view_without_its_result_file_says_how_to_make_it():
    real = perf_exits.SUMMARY
    perf_exits.SUMMARY = Path(TMP.name) / "없는-파일.json"
    try:
        with stage():
            assert "아직 시험 결과 파일이 없습니다" in App().pick(EXITS).text()
    finally:
        perf_exits.SUMMARY = real


if __name__ == "__main__":
    run(globals(), "성과 페이지")
