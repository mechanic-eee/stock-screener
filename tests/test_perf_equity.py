"""성과 › 자산 곡선 탭 시험(AppTest).

    python tests/test_perf_equity.py                              # AppTest: 어디서나 돈다
    python tests/test_perf_equity.py --browser                    # 진짜 브라우저로도(Playwright·chromium이 있을 때): 휴대폰 폭, 그림, 누르기
    python tests/test_perf_equity.py --browser --screenshots DIR  # 그 화면을 DIR/perf-equity-*.png로 남긴다

가짜 무대(tests/_desk_world.py) 위에 지어낸 기록·지수(tests/_perf_samples_equity.py)를 깔고 tests/_perf_app_equity.py로
탭 하나만 그린다. 네트워크 없음, 임시 폴더만. 실제 장부·증권사에는 닿지 않는다.
"""
from __future__ import annotations

import contextlib
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _desk_world as W  # noqa: E402
import _perf_samples_equity as SMP  # noqa: E402
from _trading_helpers import ROOT, run  # noqa: E402

from screener import equity as E  # noqa: E402
from screener.trading import service as S  # noqa: E402
from screener.ui.desk import perf_equity as P  # noqa: E402

TMP = tempfile.TemporaryDirectory(prefix="perf-test-", ignore_cleanup_errors=True)
APP = str(ROOT / "tests" / "_perf_app_equity.py")
os.environ.pop("DESK_TEST_DIR", None)                # 있으면 틀이 스스로 무대를 깔려고 한다
os.environ.update(STREAMLIT_GLOBAL_DISABLE_WIDGET_STATE_DUPLICATION_WARNING="true")
HINT = f"hint-{SMP.UNRECORDED[0]}-{SMP.UNRECORDED[1]}"


class App:
    """AppTest 하나 = 브라우저 탭 하나."""

    def __init__(self):
        from streamlit.testing.v1 import AppTest

        self.at = AppTest.from_file(APP, default_timeout=90)
        self.run()

    def run(self) -> "App":
        self.at.run()
        assert not self.at.exception, [e.value for e in self.at.exception]
        return self

    def click(self, key: str) -> "App":
        b = self.at.button(key=key)
        assert not b.disabled, f"{key} 비활성"
        b.click()
        return self.run()

    def set(self, kind: str, key: str, value) -> "App":
        getattr(self.at, kind)(key=key).set_value(value)
        return self.run()

    def keys(self, prefix: str = "desk.eq.") -> list[str]:
        return [b.key for b in self.at.button if (b.key or "").startswith(prefix)]

    def text(self, *kinds) -> str:
        ks = kinds or ("error", "warning", "info", "success", "caption", "markdown")
        return "\n".join(x.value for k in ks for x in getattr(self.at, k)).replace("\\", "")

    def html(self) -> str:
        return "\n".join(e.proto.body for e in self.at.get("html"))

    def tiles(self) -> str:
        return next(h for h in (e.proto.body for e in self.at.get("html")) if h.startswith('<div class="dk-tiles'))

    def charts(self) -> list[dict]:
        return [json.loads(c.proto.spec) for c in self.at.get("vega_lite_chart")]

    @property
    def ticket(self) -> str:
        return self.at.session_state["desk.eq.ticket"]


@contextlib.contextmanager
def stage(mode: str = "paper", sample: bool = True, index=..., **k):
    """임시 폴더에 무대를 깐다. ``sample``이면 지어낸 기록도. ``index``: 지수 자료(기본은 지어낸 지수)."""
    import streamlit as st

    with tempfile.TemporaryDirectory(prefix="perf-", dir=TMP.name, ignore_cleanup_errors=True) as d:
        W.write_data(Path(d), mode)
        if sample:
            SMP.write_sample(d, mode, **k)
        st.cache_data.clear()
        P.set_index_source(SMP.index_source() if index is ... else index)
        w = W.install(Path(d), mode)
        w.hist, w.flows = Path(d) / f"equity_history.{mode}.jsonl", Path(d) / f"equity_flows.{mode}.json"
        try:
            yield w
        finally:
            S.deps.reset()
            P.set_index_source(None)


def color_names(spec: dict) -> list[str]:
    return spec["layer"][0]["encoding"]["color"]["scale"]["domain"]


# ---------------------------------------------------------------- 빈 상태 · 지금 기록
def test_empty_state_and_record_now():
    with stage(sample=False) as w:
        a = App()
        assert P.EMPTY in a.text("info") and "아직 기록이 없습니다" in a.tiles() and a.charts() == []
        assert a.keys() == ["desk.eq.record", f"desk.eq.add.{a.ticket}"] and not w.hist.exists()
        assert not any(c.key == "desk.eq.view" for c in a.at.segmented_control)
        a.click("desk.eq.record")
        rows, _ = E.read_history(w.hist)
        want = SMP.sample_rows("paper")[-1]                     # 무대의 장부·시세 그대로: 예시 기록의 마지막 날과 같아야 한다
        assert [r["date"] for r in rows] == ["2026-12-22"] and rows[0]["total_krw"] == want["total_krw"] and rows[0]["positions"] == want["positions"]
        assert "12/22 기록했습니다: 15,371,772원 ($10,529)" in a.text("success")
        assert "(지금 1일)" in a.text("info") and "15,371,772원" in a.tiles() and "기록이 이틀 이상 쌓여야 합니다" in a.tiles()
        assert a.charts() == []                                 # 점 하나로는 선을 그리지 않는다
        a.click("desk.eq.record")                               # 같은 날 다시: 줄이 늘지 않는다
        assert len(E.read_history(w.hist)[0]) == 1 and len(w.hist.read_text(encoding="utf-8").splitlines()) == 1
        a.run()
        assert a.text("success") == ""                          # 알림은 한 번만


def test_record_now_failure_is_shown_not_raised():
    with stage(sample=False) as w:
        a = App()
        (w.dir / "holdings.json").write_text("{", encoding="utf-8")
        a.click("desk.eq.record")                               # 예외로 죽지 않고 이유를 보여 준다
        assert "기록하지 못했습니다" in a.text("error") and not w.hist.exists() and P.EMPTY in a.text("info")


# ---------------------------------------------------------------- 곡선 · 요약
def test_curve_tiles_and_view_switches():
    with stage():
        a = App()
        t = a.tiles()
        for word in ("계좌 평가액", "15,371,772원", "$10,529 · 12/22 기록", "기간 수익률", "−0.4%", "9/2~12/22 · 입출금 제외",
                     "지수 대비 (KOSPI)", "+8.7%p", "S&amp;P 500 대비 −1.5%p", "최대 낙폭", "−17.3%", "9/30→10/30"):
            assert word in t, (word, t)
        assert P.EMPTY not in a.text("info")
        curve, fall = a.charts()
        assert color_names(curve) == ["계좌", "KOSPI", "S&P 500(원화 환산)"] and len(curve["layer"]) == 3 and curve["height"] == 300
        assert curve["layer"][0]["encoding"]["strokeDash"]["scale"]["domain"] == [P.SOLID, P.DASHED] and len(fall["layer"]) == 3
        assert fall["layer"][0]["encoding"]["x"]["scale"]["domain"] == ["2026-08-12", "2026-12-22"]         # 위 그림과 같은 날짜 범위
        assert "9/2을 100으로 놓고" in a.text("caption") and P.BACKFILL_NOTE in a.text("caption")
        assert [(c.key, c.value) for c in a.at.segmented_control] == [("desk.eq.view", "index"), ("desk.eq.cur", "krw")]
        table = a.at.dataframe[0].value
        assert list(table.columns) == ["날짜", "계좌", "KOSPI", "S&P 500(원화 환산)", "낙폭(%)"] and len(table) == 92 and table.iloc[0]["날짜"] == "2026-12-22"
        # 금액으로: 계좌 한 줄 + 입출금 표시
        a.set("segmented_control", "desk.eq.view", "amount")
        curve = a.charts()[0]
        assert color_names(curve) == ["계좌"] and curve["layer"][0]["encoding"]["color"]["legend"] is None and len(curve["layer"]) == 4
        assert "계좌 평가액(원화). ▲ 입금 ▼ 출금." in a.text("caption") and a.at.session_state["desk.eq.pref"]["view"] == "amount"
        # 달러로: 숫자와 그림이 함께 바뀐다
        a.set("segmented_control", "desk.eq.cur", "usd")
        t = a.tiles()
        assert "<b class=\"\">$10,529</b><small>15,371,772원 · 12/22 기록" in t and "지수 대비 (S&amp;P 500)" in t and "+1.3%" in t
        assert "'$' + format(datum.value" in json.dumps(a.charts()[0]) and "계좌 평가액(달러)" in a.text("caption")
        a.set("segmented_control", "desk.eq.view", "index")
        assert color_names(a.charts()[0]) == ["계좌", "KOSPI(달러 환산)", "S&P 500"]
        a.at.session_state["desk.eq.view"] = "amount"           # 다른 화면에 다녀오면 위젯 값은 사라진다: 고른 것은 pref가 기억한다
        a.run()
        assert a.at.session_state["desk.eq.pref"] == {"view": "index", "cur": "usd", "back": False} and len(color_names(a.charts()[0])) == 3
        # 숫자 자세히, 그리고 되살린 기록을 계산에 넣는 선택
        detail = a.html()
        for word in ("금액가중 수익률", "기간 전체(1년이 안 돼 연환산하지 않음)", "연환산 변동성", "가장 나빴던 구간", "기록 일수", "계산에 쓴 날 77 · 불완전 1 · 되살린 기록 15"):
            assert word in detail, word
        assert "8/12" not in a.tiles()
        a.set("checkbox", "desk.eq.back", True)
        assert "8/12~12/22" in a.tiles() and "정확하지 않습니다" in a.text("caption") and a.at.session_state["desk.eq.pref"]["back"] is True


def test_chart_builders():
    with tempfile.TemporaryDirectory(prefix="perf-", dir=TMP.name) as d:
        info = SMP.write_sample(d, "paper")
        rep = E.report(info["history"], info["flows"], **SMP.index_source())
        for view in P.VIEWS:
            for cur in P.CURS:
                for dark in (False, True):
                    spec = P.curve_chart(rep, view, cur, dark).to_dict()          # to_dict가 스키마를 검사한다
                    assert spec["layer"][0]["mark"]["strokeWidth"] == 2 and (len(spec["layer"]) == 4) == (view == "amount")
        long, wide, shown = P._frames(rep, "index", "krw")
        assert shown == ["account", "kospi", "sp500"] and len(wide) == 92 and list(wide.columns) == ["date", "account", "kospi", "sp500"]
        dashed = long[long["part"] == P.DASHED]
        assert len(dashed) == 16 and set(dashed["name"]) == {"계좌"}                # 되살린 15일 + 실선과 만나는 이음매
        assert str(dashed["date"].max())[:10] == "2026-09-02" and float(dashed["value"].iloc[-1]) == 100.0
        marks = P._flow_marks(rep, "krw")
        assert list(marks["kind"]) == ["입금", "출금"] and list(marks["label"]) == ["입금 +600,000원", "출금 −$300.00"]
        assert P.drawdown_chart(rep, "usd").to_dict()["height"] == 150
        one = E.report(Path(d) / "none.jsonl", Path(d) / "none.json", kospi=[], sp500=[], usdkrw=[])
        assert P.curve_chart(one, "index", "krw") is None and P.curve_chart(one, "amount", "usd") is None and P.drawdown_chart(one, "krw") is None


def test_backfill_only_is_drawn_dashed_without_returns():
    with stage(sample=False) as w:
        E.save_rows(w.hist, SMP.sample_rows("paper")[:15], overwrite=False)
        a = App()
        assert P.EMPTY in a.text("info") and "되살린 기록" in a.tiles() and "기록이 이틀 이상 쌓여야 합니다" in a.tiles()
        assert [c.key for c in a.at.segmented_control] == ["desk.eq.cur"]        # 지수화할 수익률이 없다 → 금액만
        (curve,) = a.charts()
        assert color_names(curve) == ["계좌"] and P.BACKFILL_NOTE in a.text("caption") and "desk.eq.record" in a.keys()
        long, wide, _ = P._frames(E.report(w.hist, w.flows, **SMP.index_source()), "amount", "krw")
        assert len(wide) == 15 and set(long["part"]) == {P.DASHED}
        # 환율 이력이 없으면 되살린 날의 원화 값을 모른다 → 달러로만 그린다
        P.set_index_source({"kospi": [], "sp500": [], "usdkrw": []})
        a = App()
        assert a.charts() == [] and "다른 통화를 고르세요" in a.text("caption")
        a.set("segmented_control", "desk.eq.cur", "usd")
        assert len(a.charts()) == 1


def test_missing_index_only_removes_comparison():
    def boom(first):
        raise RuntimeError("지수 서버 장애")

    with stage(index={"kospi": boom, "sp500": [], "usdkrw": []}):
        a = App()
        assert "지수 자료가 없습니다" in a.tiles() and "−0.4%" in a.tiles()
        assert "KOSPI 자료를 읽지 못해" in a.text("caption") and "S&P 500 자료를 읽지 못해" in a.text("caption")
        curve = a.charts()[0]
        assert color_names(curve) == ["계좌"] and len(a.charts()) == 2
        assert sum(r["part"] == P.DASHED for r in P._frames(E.report(*_paths(), kospi=[], sp500=[], usdkrw=[]), "index", "krw")[0].to_dict("records")) == 0


def _paths():
    cfg = S.deps.config()
    return cfg.equity_path, cfg.flows_path


# ---------------------------------------------------------------- 입출금
def test_hint_one_click_and_dismiss():
    with stage() as w:
        a = App()
        assert "입출금이었나요?" in a.text("markdown") and "+400,000원" in a.text("markdown")
        assert a.at.button(key=f"desk.eq.take.{HINT}").label == "입금으로 기록"
        assert a.keys() == [f"desk.eq.take.{HINT}", f"desk.eq.skip.{HINT}", "desk.eq.del.sample-out", "desk.eq.del.sample-in", f"desk.eq.add.{a.ticket}", "desk.eq.record"]
        a.click(f"desk.eq.take.{HINT}")
        got = {f["id"]: f for f in E.list_flows(w.flows)}
        assert got[HINT]["date"] == "2026-12-08" and got[HINT]["krw"] == 400_000 and len(got) == 3
        assert "2026-12-08 입금 +400,000원을 적었습니다" in a.text("success") and "입출금이었나요?" not in a.text("markdown")
        assert a.keys()[:3] == [f"desk.eq.del.{HINT}", "desk.eq.del.sample-out", "desk.eq.del.sample-in"]      # 새것이 위
        assert "+2.6%" not in a.html()                          # 적지 않은 입금이 '가장 좋았던 구간'으로 보이던 것이 사라진다
    with stage() as w:
        a = App().click(f"desk.eq.skip.{HINT}")
        assert json.loads(w.flows.read_text(encoding="utf-8"))["dismissed"] == [HINT] and len(E.list_flows(w.flows)) == 2
        assert "입출금이었나요?" not in a.text("markdown") and not [k for k in a.keys() if "take" in k or "skip" in k]
    with stage(backfill=0) as w:                                # 출금 힌트: 버튼의 말이 바뀐다
        rows = [dict(r, total_krw=r["total_krw"] - 300_000, total_usd=round(r["total_usd"] - 300_000 / r["fx"], 2), cash_krw=r["cash_krw"] - 300_000)
                if r["date"] >= "2026-12-15" else r for r in E.read_history(w.hist)[0]]
        E.save_rows(w.hist, rows)
        a = App()
        assert a.at.button(key="desk.eq.take.hint-2026-12-15--300000").label == "출금으로 기록" and "-300,000원" in a.text("markdown")
        a.click("desk.eq.take.hint-2026-12-15--300000")
        assert {f["id"]: f["krw"] for f in E.list_flows(w.flows)}["hint-2026-12-15--300000"] == -300_000


def test_flow_form_add_and_delete():
    with stage() as w:
        a = App()
        t = a.ticket
        assert a.at.date_input(key=f"desk.eq.day.{t}").value.isoformat() == "2026-12-22"
        a.click(f"desk.eq.add.{t}")                             # 금액 없이
        assert "금액을 입력하세요" in a.text("error") and len(E.list_flows(w.flows)) == 2 and a.ticket == t
        a.at.number_input(key=f"desk.eq.amt.{t}.krw").set_value(250_000)
        a.at.radio(key=f"desk.eq.kind.{t}").set_value("출금")
        a.at.text_input(key=f"desk.eq.note.{t}").set_value("생활비")
        a.click(f"desk.eq.add.{t}")
        new = {f["id"]: f for f in E.list_flows(w.flows)}[t]
        assert (new["date"], new["krw"], new["usd"], new["note"]) == ("2026-12-22", -250_000.0, 0.0, "생활비")
        assert "2026-12-22 출금 −250,000원을 적었습니다" in a.text("success") and "−250,000원" in a.html() and "생활비" in a.html()
        assert a.ticket != t and a.at.number_input(key=f"desk.eq.amt.{a.ticket}.krw").value is None      # 다음 입력은 새 칸
        # 계좌에는 그 출금이 보이지 않는다 → 날짜·금액을 확인하라고 알린다
        assert "적어 둔 입출금 -250,000원을 빼고도 +250,000원이 남습니다" in a.text("markdown")
        # 달러
        t2 = a.ticket
        a.set("checkbox", "desk.eq.usd", True)
        a.at.number_input(key=f"desk.eq.amt.{t2}.usd").set_value(120.5)
        a.at.date_input(key=f"desk.eq.day.{t2}").set_value(E._day("2026-12-01"))
        a.click(f"desk.eq.add.{t2}")
        usd = {f["id"]: f for f in E.list_flows(w.flows)}[t2]
        assert (usd["date"], usd["krw"], usd["usd"]) == ("2026-12-01", 0.0, 120.5) and "입금 +$120.50" in a.text("success") and "약 " in a.html()
        # 삭제
        a.click("desk.eq.del.sample-in")
        assert "sample-in" not in [f["id"] for f in E.list_flows(w.flows)] and "한 건을 지웠습니다" in a.text("info") and "desk.eq.del.sample-in" not in a.keys()
        assert len(E.list_flows(w.flows)) == 3


def test_callbacks_are_idempotent_and_keys_follow_the_data():
    with stage() as w:
        a = App()
        # 이미 처리한 입력표의 [기록]이 한 번 더 도착해도 아무것도 적지 않는다
        t = a.ticket
        a.at.number_input(key=f"desk.eq.amt.{t}.krw").set_value(70_000)
        a.at.session_state["desk.eq.ticket"] = "used-ticket"
        a.click(f"desk.eq.add.{t}")
        assert len(E.list_flows(w.flows)) == 2 and a.text("success", "error") == ""
        # 화면이 그려진 뒤 밖에서(CLI·다른 탭) 지워진 줄의 [삭제]: 오류도 알림도 없이 사라진다
        assert E.remove_flow(w.flows, "sample-out")["removed"]
        a.click("desk.eq.del.sample-out")
        assert a.text("error", "info", "success") == "" and [k for k in a.keys() if ".del." in k] == ["desk.eq.del.sample-in"]
        assert any(k.startswith("desk.eq.take.hint-2026-11-10--") for k in a.keys())      # 지워진 출금만큼 계좌가 설명되지 않는다 → 다시 묻는다
        # 힌트를 누르기 전에 같은 금액이 이미 적혔다(같은 누름이 두 번 도착한 것과 같다) → 한 건뿐, 알림도 한 번
        assert E.add_flow(w.flows, "2026-12-08", krw=400_000, flow_id=HINT)["ok"]
        a.click(f"desk.eq.take.{HINT}")
        assert [f["id"] for f in E.list_flows(w.flows)] == ["sample-in", HINT] and a.text("success") == ""
        # 기록 파일이 통째로 바뀌어도(줄 수가 달라져도) 화면은 새 내용으로 그린다
        SMP.write_sample(w.dir, "paper", days=10, backfill=0)
        a.run()
        assert a.keys() == ["desk.eq.del.sample-out", "desk.eq.del.sample-in", f"desk.eq.add.{a.ticket}", "desk.eq.record"]
        assert len(a.at.dataframe[0].value) == 10 and "첫 기록보다 앞이라" in a.html()


def test_unreadable_files_show_an_error_not_a_crash():
    with stage() as w:
        w.flows.write_text("{", encoding="utf-8")
        a = App()
        assert "자산 기록을 읽을 수 없습니다" in a.text("error") and "JSON" in a.text("error") and a.charts() == [] and a.keys() == []
        w.flows.write_text('{"flows": []}', encoding="utf-8")
        with open(w.hist, "ab") as f:
            f.write(b"{half a line\n\xff\xfe\n")
        a.run()
        assert a.text("error") == "" and "읽을 수 없는 줄 2개" in a.text("caption") and len(a.charts()) == 2 and "15,371,772원" in a.tiles()


def test_live_mode_keeps_its_own_record():
    with stage("live") as w:
        a = App()
        assert w.hist.name == "equity_history.live.jsonl" and "15,371,772원" in a.tiles() and "dk-live" in a.html()
        before = len(E.read_history(w.hist)[0])
        a.click("desk.eq.record")                               # 가짜 증권사의 현금·잔고로 오늘 줄을 바꿔 쓴다
        rows, _ = E.read_history(w.hist)
        assert len(rows) == before and rows[-1]["mode"] == "live" and rows[-1]["incomplete"] == [] and rows[-1]["total_krw"] == 15_371_772
        assert not (w.dir / "equity_history.paper.jsonl").exists() and not (w.dir / "equity_flows.paper.json").exists()
        w.broker.get_cash = lambda: (_ for _ in ()).throw(RuntimeError("잔고 조회 실패"))
        a.click("desk.eq.record")                               # 현금을 못 읽은 값으로 오늘의 온전한 기록을 덮지 않는다
        assert "오늘은 이미 온전한 기록이 있어" in a.text("warning") and "현금을 증권사에서 읽지 못함" in a.text("warning") and a.text("success") == ""
        assert E.read_history(w.hist)[0][-1]["incomplete"] == [] and "불완전한 기록" not in a.tiles()
    with stage("live", sample=False) as w:                      # 그날의 첫 기록이면 이유와 함께 적고, 화면도 그렇게 보인다
        w.broker.get_cash = lambda: (_ for _ in ()).throw(RuntimeError("잔고 조회 실패"))
        a = App().click("desk.eq.record")
        assert "합계가 온전하지 않아 수익률 계산에서는 건너뜁니다" in a.text("warning") and "불완전한 기록" in a.tiles() and P.EMPTY in a.text("info")
        assert E.read_history(w.hist)[0][-1]["incomplete"] == ["현금을 증권사에서 읽지 못함(예전에 적어 둔 값)"]


# ---------------------------------------------------------------- 브라우저(--browser를 줄 때만)
@contextlib.contextmanager
def _serve(folder: Path, mode: str = "paper"):
    """탭만 그리는 틀을 빈 포트에 띄운다(가짜 무대, 이 PC 안에서만 열린다). 끝나면 이 시험이 띄운 것만 끈다."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    with open(folder / "server.log", "w", encoding="utf-8") as out:
        proc = subprocess.Popen(
            [sys.executable, "-m", "streamlit", "run", APP, "--server.port", str(port), "--server.address", "127.0.0.1",
             "--server.headless", "true", "--server.fileWatcherType", "none", "--browser.gatherUsageStats", "false"],
            cwd=ROOT, env={**os.environ, "PYTHONUTF8": "1", "DESK_TEST_DIR": str(folder), "DESK_TEST_MODE": mode}, stdout=out, stderr=out)
    url = f"http://127.0.0.1:{port}"
    try:
        for _ in range(160):
            assert proc.poll() is None, (folder / "server.log").read_text(encoding="utf-8", errors="replace")[-800:]
            try:
                urllib.request.urlopen(url + "/_stcore/health", timeout=1).read()
                break
            except OSError:
                time.sleep(0.5)
        yield url
    finally:
        proc.terminate()
        proc.wait(timeout=15)


def _open(browser, url: str, w: int, h: int, scheme: str = "light"):
    page = browser.new_context(viewport={"width": w, "height": h}, device_scale_factor=2, color_scheme=scheme).new_page()
    page.goto(url)
    page.wait_for_selector(".dk-tiles", timeout=60_000)
    page.wait_for_function("document.querySelectorAll('[data-testid=stVegaLiteChart] svg').length >= 2", timeout=60_000)
    page.wait_for_timeout(800)
    return page


def _shot(page, path: Path) -> None:
    """화면 전체를 한 장에: Streamlit은 안쪽 틀이 스크롤되므로 창을 내용만큼 키워서 찍는다."""
    size = page.viewport_size
    tall = page.evaluate("document.querySelector('[data-testid=stMain]').scrollHeight")
    page.set_viewport_size({"width": size["width"], "height": int(tall) + 40})
    page.wait_for_timeout(1200)
    page.screenshot(path=path)
    page.set_viewport_size(size)
    page.wait_for_timeout(600)


def _overflow(page) -> list:
    """가로로 넘치는 곳: [화면 전체가 넘친 폭, 넘친 조각들]"""
    return page.evaluate("""() => { const m = document.querySelector('[data-testid=stMain]');
        const bad = [...document.querySelectorAll('.dk-tiles > div, .dk-eq-flow, [data-testid=stVegaLiteChart], [class*=st-key-desk_eqhint_], .st-key-desk_eq_form, .dk-orders')]
          .filter((e) => e.scrollWidth > e.clientWidth + 1 || e.getBoundingClientRect().right > window.innerWidth + 1)
          .map((e) => (e.className || e.dataset.testid) + ': ' + e.textContent.slice(0, 40));
        return [m.scrollWidth - m.clientWidth, bad]; }""")


def browser_check(shots: Path | None) -> bool:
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
        folder = Path(TMP.name) / "browser"
        folder.mkdir()
        try:
            with _serve(folder) as url:
                wide = _open(browser, url, 1280, 960)
                assert _overflow(wide) == [0, []], _overflow(wide)
                assert wide.locator(".dk-tiles > div").count() == 4 and "15,371,772원" in wide.locator(".dk-tiles").inner_text()
                if shots:
                    _shot(wide, shots / "perf-equity-desktop.png")
                print("  ok  1280px: 타일 넷, 그림 둘, 가로 넘침 없음")
                phone = _open(browser, url, 390, 844)
                assert _overflow(phone) == [0, []], _overflow(phone)
                box = phone.locator("[data-testid=stVegaLiteChart]").first.bounding_box()
                assert box["width"] >= 300 and box["x"] + box["width"] <= 391, box          # 그림이 화면 폭을 다 쓰고 넘치지 않는다
                cols = phone.evaluate("getComputedStyle(document.querySelector('.dk-tiles')).gridTemplateColumns.split(' ').length")
                assert cols == 2, cols                                                      # 타일은 두 줄로 접힌다
                if shots:
                    _shot(phone, shots / "perf-equity-mobile.png")
                phone.get_by_text("금액", exact=True).click()
                phone.wait_for_selector("text=계좌 평가액(원화)", timeout=20_000)
                phone.wait_for_timeout(800)
                assert _overflow(phone) == [0, []], _overflow(phone)
                if shots:
                    _shot(phone, shots / "perf-equity-mobile-amount.png")
                phone.get_by_role("button", name="입금으로 기록").click()
                phone.wait_for_selector("text=입금 +400,000원을 적었습니다", timeout=20_000)
                assert HINT in [f["id"] for f in E.list_flows(folder / "equity_flows.paper.json")]
                assert phone.get_by_role("button", name="입금으로 기록").count() == 0 and _overflow(phone) == [0, []]
                print("  ok  390px: 가로 넘침 없음, 타일 두 줄, 금액 보기 전환, 힌트를 눌러 입금 기록")
                if shots:
                    dark = _open(browser, url, 390, 844, "dark")
                    _shot(dark, shots / "perf-equity-mobile-dark.png")
                    print(f"  {shots}/perf-equity-*.png 저장")
        finally:
            browser.close()
    return True


if __name__ == "__main__":
    run(globals(), "성과 › 자산 곡선")
    if "--browser" in sys.argv:
        shots = Path(sys.argv[sys.argv.index("--screenshots") + 1]) if "--screenshots" in sys.argv else None
        if shots:
            shots.mkdir(parents=True, exist_ok=True)
        print("✅ 브라우저 확인 통과" if browser_check(shots) else "브라우저 확인은 건너뜀")
