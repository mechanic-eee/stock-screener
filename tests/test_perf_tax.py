"""성과 › 세금 원장 탭(screener/ui/desk/perf_tax.py) 시험 — AppTest, 합성 무대, 임시 폴더. 네트워크 없음.

    python tests/test_perf_tax.py

원장·환율은 tests/_perf_samples_tax.py의 지어낸 값이다. 계산 자체는 tests/test_tax.py가 본다 —
여기서는 화면이 그 결과를 제대로 보여 주는지, 읽기만 하는지, 원장이 비었거나 깨졌을 때를 본다.
"""
from __future__ import annotations

import contextlib
import os
import sys
import tempfile
import time
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _desk_world as W  # noqa: E402
from _perf_samples_tax import RATES, TRADES, write_sample  # noqa: E402
from _trading_helpers import run  # noqa: E402

from screener import fx as FX  # noqa: E402
from screener import tax as T  # noqa: E402
from screener.trading import market_hours as mh  # noqa: E402
from screener.trading import service as S  # noqa: E402
from screener.ui.desk import perf_tax as P  # noqa: E402

# .env가 있어도 시험 값이 이긴다(load_dotenv는 이미 있는 변수를 덮지 않는다)
os.environ.update(TRADING_UI="1", APP_PASSWORD="", HOSTED="", TELEGRAM_BOT_TOKEN="", TELEGRAM_CHAT_ID="",
                  STREAMLIT_GLOBAL_DISABLE_WIDGET_STATE_DUPLICATION_WARNING="true")
TMP = tempfile.TemporaryDirectory(prefix="perf-tax-", ignore_cleanup_errors=True)
TODAY = W.NOW.astimezone(mh.TZ["KR"]).date()        # 무대의 오늘(한국 날짜): 2026-12-22
APP = Path(__file__).with_name("_perf_tax_app.py")
BIG = [{"date": "2026-12-01", "ticker": "EXBG", "name": "큰수익테크", "market": "US", "qty": 100, "buy": 20.0, "sell": 51.0,
        "fee": 5.1, "tax": 0.1, "settle_date": "2026-12-03", "buy_fx": 1400.0, "note": "익절 자동 체결 #b000000001"}]
fetched: list = []


def _no_market_rates(*a, **k):
    fetched.append(a)
    raise AssertionError("시험이 시장 환율을 받으려 했습니다")


FX.market_closes = _no_market_rates


class Tab:
    """AppTest 하나 = 브라우저 탭 하나."""

    def __init__(self):
        from streamlit.testing.v1 import AppTest

        self.at = AppTest.from_file(str(APP), default_timeout=90)
        self.run()

    def run(self) -> "Tab":
        self.at.run()
        assert not self.at.exception, [e.value for e in self.at.exception]
        return self

    def year(self, y: int) -> "Tab":
        self.at.selectbox(key=P.YEAR_KEY).set_value(y)
        return self.run()

    def html(self) -> str:
        return "\n".join(e.proto.body for e in self.at.get("html"))

    def text(self, *kinds) -> str:
        ks = kinds or ("error", "warning", "info", "success", "caption", "markdown")
        return "\n".join(x.value for k in ks for x in getattr(self.at, k)).replace("\\", "")

    @property
    def charts(self) -> int:
        return len(self.at.get("vega_lite_chart"))

    @property
    def rows(self) -> int:
        return self.html().count("<tr><td>")


@contextlib.contextmanager
def desk(trades=TRADES, mode: str = "paper"):
    """합성 무대 + 원장. ``trades=None``이면 원장 파일을 만들지 않는다."""
    import streamlit as st

    with tempfile.TemporaryDirectory(prefix="desk-", dir=TMP.name, ignore_cleanup_errors=True) as d:
        W.write_data(Path(d), mode)
        if trades is not None:
            write_sample(d, trades)
        st.cache_data.clear()
        w = W.install(Path(d), mode)
        try:
            yield w
        finally:
            S.deps.reset()


def expected(year: int, trades=TRADES) -> dict:
    hist = FX.History([], {date.fromisoformat(k): v for k, v in RATES.items()}, asof=TODAY)
    return T.report(trades, year, fx_on=hist.on, fallback_fx=1460.0, today=TODAY)


# ---------------------------------------------------------------- 화면
def test_this_year_tiles_chart_table_and_notes():
    with desk():
        tab, rep = Tab(), expected(2026)
        html, t = tab.html(), rep["totals"]
        assert TODAY == date(2026, 12, 22) and t["n_rows"] == 6 and t["exemption_left_krw"] > 0
        for must in ("올해 실현 손익", T.won(t["realized_krw"], sign=True), f"해외 {T.won(t['us_total_krw'], sign=True)}", "(비과세)",
                     "공제까지 남은 금액", T.won(t["exemption_left_krw"]), "올해 귀속 마감(추정)", "미국 12/29(화) 장", "남은 미국 거래일 5일"):
            assert must in html, must
        assert "예상 세금</span>" not in html
        assert tab.rows == 6 and tab.charts == 1
        assert "+325,494원" in html                     # 2/10 매도: 672×1452.5 − 468×1388.0 − 0.69×1452.5 (매도·매수 환율을 따로)
        assert html.index("샘플모터스") < html.index("데모파마")                        # 최근 결제일부터
        for must in ("매도 1,452.5", "원가 1,388.0", "결제일 추정", "매수 환율 모름", "수수료 기록 없음", "비과세", "원화 거래", "−$168.93"):
            assert must in html, must
        assert "환율 없음" not in html                  # 환율 파일(fx_rates.json)에 적힌 값으로 다 바꿨다
        said = tab.text()
        assert "근사로 계산한 부분" in said and "결제일 추정 2건" in said and "시장 종가" in said and "평균 매수가" in said
        assert T.DISCLAIMER in tab.text("caption") and "매도 6건" in said
        box = tab.at.selectbox(key=P.YEAR_KEY)
        assert list(box.options) == ["2026년", "2025년"] and box.value == 2026
        assert fetched == []                            # 무대(시세를 주입한 환경)에서는 시장 환율을 받지 않는다


def test_year_picker_shows_another_year():
    with desk() as w:
        tab = Tab().year(2025)
        html, rep = tab.html(), expected(2025)
        assert "2025년 실현 손익" in html and T.won(rep["totals"]["realized_krw"], sign=True) in html and "2025년 귀속 마감(추정)" in html
        assert tab.rows == 1 and "옛날소프트" in html and "예시로보틱스" not in html and "남은 미국 거래일" not in html
        assert "휴장일 표" in tab.text("markdown")       # 표(2026~) 밖의 결제일 추정은 알린다
        tab.year(2026)
        assert tab.rows == 6 and "올해 실현 손익" in tab.html()
        tab.year(2025)
        write_sample(w.dir, [t for t in TRADES if t["date"] > "2026"])               # 고른 해의 기록이 사라지면 올해로 돌아온다
        box = tab.run().at.selectbox(key=P.YEAR_KEY)
        assert box.value == 2026 and list(box.options) == ["2026년"] and tab.rows == 6
    nxt = {**TRADES[-1], "ticker": "EXNY", "name": "내년결제", "settle_date": "2027-01-04", "note": "익절 자동 체결 #a000000008"}
    with desk(TRADES + [nxt]):                          # 내년에 결제되는 줄이 있어도 처음 여는 해는 올해다
        tab = Tab()
        box = tab.at.selectbox(key=P.YEAR_KEY)
        assert box.value == 2026 and list(box.options) == ["2027년", "2026년", "2025년"] and tab.rows == 6 and "내년결제" not in tab.html()
        assert tab.year(2027).rows == 1 and "내년결제" in tab.html() and "2027년 실현 손익" in tab.html()


def test_past_the_exemption_the_tile_is_the_estimated_tax():
    with desk(BIG):
        tab, t = Tab(), expected(2026, BIG)["totals"]
        html = tab.html()
        assert t["taxable_krw"] > 0 and "예상 세금</span>" in html and T.won(t["est_tax_krw"]) in html
        assert f"넘은 {T.won(t['taxable_krw'])}의 22%" in html and "공제까지 남은 금액" not in html
        assert "환율 없음" in html and "환율 없음 1건" in tab.text("markdown")       # 12/3 환율은 파일에 없다 → 장부의 환율로 바꾸고 표시


def test_a_year_with_no_sales_and_an_empty_ledger():
    old = [t for t in TRADES if t["date"] < "2026"]
    with desk(old):                                     # 올해는 아직 판 것이 없다
        tab = Tab()
        assert "올해 실현 손익" in tab.html() and "0원" in tab.html() and "2026년에 귀속되는 매도가 없습니다" in tab.text("info")
        assert tab.rows == 0 and tab.charts == 0 and list(tab.at.selectbox(key=P.YEAR_KEY).options) == ["2026년", "2025년"]
    for trades in (None, []):                           # 원장 파일이 없거나 비어 있다
        with desk(trades):
            tab = Tab()
            assert "아직 실현한 매도가 없습니다" in tab.text("info") and "미국 12/29(화) 장" in tab.text("caption")
            assert len(tab.at.selectbox) == 0 and tab.rows == 0 and tab.charts == 0 and 'class="dk-tiles' not in tab.html()


def test_a_broken_ledger_is_an_error_not_a_crash():
    with desk() as w:
        (w.dir / "realized_ledger.json").write_text("{", encoding="utf-8")
        tab = Tab()
        assert "실현손익 원장을 읽을 수 없습니다" in tab.text("error") and tab.rows == 0
        (w.dir / "realized_ledger.json").write_text('{"trades": "없음"}', encoding="utf-8")
        assert "trades 목록이 없음" in tab.run().text("error")
        write_sample(w.dir)
        (w.dir / "fx_rates.json").write_text("{", encoding="utf-8")                 # 깨진 환율 파일은 없는 것으로 본다
        tab.run()
        assert tab.rows == 6 and "환율 없음" in tab.html() and not tab.text("error")


def test_the_tab_only_reads():
    snap = lambda folder: {p.name: p.read_bytes() for p in sorted(folder.iterdir()) if p.is_file()}       # noqa: E731
    for mode in ("paper", "live"):
        with desk(mode=mode) as w:
            tab = Tab()                                 # 첫 실행이 만드는 파일(엔진 상태 등)은 탭과 상관없다
            before = snap(w.dir)
            tab.run().year(2025).year(2026)
            assert snap(w.dir) == before, mode
            assert tab.rows == 6 and "realized_ledger.json" in before and "fx_rates.json" in before
            assert ("🔴 실전" in tab.html()) == (mode == "live")


# ---------------------------------------------------------------- 조각
def test_market_rates_are_read_with_a_time_limit():
    """실제 환경(시세를 주입하지 않음)에서만 시장 환율을 읽는다. 늦으면 기다리지 않고 '환율 없음'으로 그린다."""
    import streamlit as st

    calls, old_wait = [], P.FX_WAIT_SEC
    try:
        S.deps.reset()                                  # bars = None: 실제 환경과 같다
        st.cache_data.clear()
        FX.market_closes = lambda *a, **k: (calls.append(k.get("today")), [(date(2026, 12, 21), 1470.0)])[1]
        assert P._closes(TODAY) == [(date(2026, 12, 21), 1470.0)] and calls == [TODAY]
        assert P._closes(TODAY) and len(calls) == 1      # 30분 동안은 다시 받지 않는다
        st.cache_data.clear()
        FX.market_closes = lambda *a, **k: (calls.append("empty"), [])[1]
        assert P._closes(TODAY) == [] and P._closes(TODAY) == [] and calls[-2:] == ["empty", "empty"]      # 빈 결과는 붙들지 않는다
        st.cache_data.clear()
        P.FX_WAIT_SEC = 0.2
        FX.market_closes = lambda *a, **k: (time.sleep(1.5), [(date(2026, 12, 21), 1470.0)])[1]
        t0 = time.monotonic()
        assert P._closes(TODAY) == [] and time.monotonic() - t0 < 1.2
    finally:
        P.FX_WAIT_SEC, FX.market_closes = old_wait, _no_market_rates
        time.sleep(1.6)                                 # 뒤에서 돌던 조회가 끝난 뒤 캐시를 비운다
        st.cache_data.clear()
        S.deps.reset()


def test_chart_and_tiles_from_a_report():
    rep = expected(2026)
    spec = P.cumulative_chart(rep, TODAY).to_dict()
    data = [rows for rows in spec["datasets"].values() if any("종목" in r for r in rows)][0]
    assert [r["종목"] for r in data] == ["예시로보틱스", "데모파마", "모의에너지", "예시로보틱스", "샘플모터스"]       # 해외만, 결제일 순서
    assert abs(data[-1]["누적"] - rep["totals"]["us_total_krw"]) < 1e-6
    assert any(layer["mark"].get("strokeDash") for layer in spec["layer"] if isinstance(layer.get("mark"), dict))           # 기본공제 기준선
    kr_only = T.report([t for t in TRADES if t["market"] == "KR"], 2026, single_fx=1400, today=TODAY)
    assert P.cumulative_chart(kr_only, TODAY) is None and "해외 0원($0.00) · 국내 +96,463원(비과세)" in P.tiles_html(kr_only, TODAY)
    late = P.tiles_html(T.report(TRADES, 2026, single_fx=1400, today=date(2026, 12, 30)), date(2026, 12, 30))
    assert "지났습니다" in late and "남은 미국 거래일" not in late
    loss = T.report([{**TRADES[1], "sell": 20.0}], 2026, single_fx=1400, today=TODAY)
    assert "dk-down" in P.tiles_html(loss, TODAY) and "공제까지 남은 금액" in P.tiles_html(loss, TODAY)
    evil = T.report([{**TRADES[1], "name": "<script>alert(1)</script>", "ticker": "<b>X"}], 2026, single_fx=1400, today=TODAY)
    assert "<script>" not in P.table_html(evil) and "&lt;script&gt;" in P.table_html(evil) and "<b>X" not in P.table_html(evil)


if __name__ == "__main__":
    run(globals(), "성과 › 세금 원장 탭")
