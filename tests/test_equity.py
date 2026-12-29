"""자산 곡선: 기록·입출금·수익률·낙폭·지수 정렬·되살리기·CLI.  python tests/test_equity.py

네트워크 없음, 임시 폴더만. 금액·종목은 전부 지어낸 것이다. 기대값은 손으로 계산해 주석에 풀이를 적었다.
"""
import contextlib
import io
import json
import math
import subprocess
import sys
import tempfile
import time
from datetime import date
from pathlib import Path

from _trading_helpers import ROOT, B, World, load_config, raises, run, utc

sys.path.insert(0, str(ROOT / "scripts"))
import equity as CLI  # noqa: E402  (scripts/equity.py)
import trader  # noqa: E402
import _perf_samples_equity as SMP  # noqa: E402
from screener import equity as E  # noqa: E402
from screener.trading import service as S  # noqa: E402
from screener.trading.bars import PriceInfraBars  # noqa: E402
from screener.trading.store import StoreError  # noqa: E402

KRW, USD = E.KRW, E.USD


def near(a, b, tol=1e-9):
    return a is not None and abs(a - b) <= tol


def row(day, krw, fx=1400.0, **kw):
    """현금뿐인 계좌의 하루(시험이 필요한 칸만 바꾼다)."""
    return {"v": 1, "date": day, "source": E.RECORD, "fx": fx, "total_krw": krw, "total_usd": krw / fx,
            "cash_krw": krw, "cash_usd": 0.0, "stock_usd": 0.0, "positions": [], "incomplete": [], **kw}


def flow(day, krw=0, usd=0, fid=None):
    return {"id": fid or f"f-{day}-{krw}-{usd}", "date": day, "krw": krw, "usd": usd, "note": ""}


@contextlib.contextmanager
def folder():
    with tempfile.TemporaryDirectory(prefix="equity-test-") as d:
        yield Path(d)


def saved(d: Path, rows, flows=()):
    """기록·입출금 파일을 쓰고 (기록 경로, 입출금 경로)."""
    hist, fl = d / "equity_history.paper.jsonl", d / "equity_flows.paper.json"
    E.save_rows(hist, rows)
    for f in flows:
        assert E.add_flow(fl, f["date"], krw=f["krw"], usd=f["usd"], flow_id=f["id"])["ok"]
    return hist, fl


NO_INDEX = {"kospi": [], "sp500": [], "usdkrw": []}


# ================================================================ 수익률
def test_twr_deposit_is_not_gain():
    # 100만 → 101만(+1%) → 다음 날 +1.5% 오르고 50만 입금: 1,010,000×1.015 + 500,000 = 1,525,150 → +1%: 1,540,401.5
    rows = [row("2026-12-14", 1_000_000), row("2026-12-15", 1_010_000), row("2026-12-16", 1_525_150), row("2026-12-17", 1_540_401.5)]
    steps = E.chain(rows, [flow("2026-12-16", 500_000)], KRW)
    assert [round(s["ret"], 10) for s in steps] == [0.01, 0.015, 0.01], steps
    index = E.index_of(steps)
    assert near(index[-1], 103.54015)                       # 1.01 × 1.015 × 1.01 = 1.0354015
    m = E.metrics(rows, steps, index)
    assert near(m["period_return"]["value"], 0.0354015) and m["period_return"]["days"] == 3
    naive = E.metrics(rows, E.chain(rows, [], KRW), E.index_of(E.chain(rows, [], KRW)))["period_return"]["value"]
    assert near(naive, 0.5404015)                           # 입금을 적지 않으면 입금이 수익으로 보인다
    assert m["best"]["value"] == steps[1]["ret"] and (m["best"]["from"], m["best"]["to"]) == ("2026-12-15", "2026-12-16")
    # 금액가중: −100만(12/14) − 50만(12/16) + 1,540,401.5(12/17). 풀이값을 식에 넣으면 0이어야 한다
    r = m["money_weighted"]["value"]
    assert m["money_weighted"]["annualized"] is False and 0.03 < r < 0.04
    assert abs(-1_000_000 - 500_000 * (1 + r) ** (-2 / 3) + 1_540_401.5 / (1 + r)) < 1e-3
    # 출금: 100만 → +0.8% 오르고 20만 출금 = 808,000
    out = E.chain([row("2026-12-14", 1_000_000), row("2026-12-15", 808_000)], [flow("2026-12-15", -200_000)], KRW)
    assert near(out[0]["ret"], 0.008)
    # 첫 기록 날짜의 입출금은 이미 그 합계에 들어 있다 → 쓰지 않는다
    assert near(E.chain(rows[:2], [flow("2026-12-14", 300_000)], KRW)[0]["ret"], 0.01)


def test_twr_in_both_currencies_and_usd_flow():
    # 1일: 1,400,000원 @1400 = $1,000
    # 2일: +1% 오르고 140,000원(=$100) 입금 → $1,110 = 1,554,000원 @1400
    # 3일: 달러로 +2% 오르고 $100 입금 → $1,232.2, 환율 1500 → 1,848,300원. 달러 입금의 원화 값은 그날 환율로 150,000원
    rows = [row("2026-12-14", 1_400_000), row("2026-12-15", 1_554_000), row("2026-12-16", 1_848_300, fx=1500.0)]
    flows = [flow("2026-12-15", 140_000), flow("2026-12-16", usd=100)]
    usd = E.chain(rows, flows, USD)
    assert near(usd[0]["ret"], 0.01) and near(usd[1]["ret"], 0.02)                  # (1110−100)/1000, (1232.2−100)/1110
    krw = E.chain(rows, flows, KRW)
    assert near(krw[0]["ret"], 0.01) and near(krw[1]["ret"], 1_698_300 / 1_554_000 - 1)   # (1,848,300−150,000)/1,554,000 = +9.2857%
    assert near(krw[1]["flow"], 150_000) and near(usd[0]["flow"], 100)
    # 환율이 없는 날에는 다른 통화의 입출금을 환산하지 않는다(지어내지 않는다)
    bare = E.chain([row("2026-12-14", 1_400_000), dict(row("2026-12-15", 1_554_000), fx=None)], [flow("2026-12-15", usd=100)], KRW)
    assert bare[0]["ret"] is None and "환율" in bare[0]["why"]


def test_incomplete_rows_and_gaps_are_one_interval():
    # 금요일 100만 → 월요일 기록은 가격이 빠져 불완전(40만) → 화요일은 PC가 꺼짐 → 수요일 102만. 월요일에 1만 입금
    # 한 구간: (1,020,000 − 10,000) / 1,000,000 − 1 = +1%
    rows = [row("2026-12-11", 1_000_000), row("2026-12-14", 400_000, incomplete=["가격 없음: 예시"]), row("2026-12-16", 1_020_000)]
    use = E.usable_rows(rows, KRW)
    assert [r["date"] for r in use] == ["2026-12-11", "2026-12-16"]
    steps = E.chain(use, [flow("2026-12-14", 10_000)], KRW)
    assert len(steps) == 1 and near(steps[0]["ret"], 0.01) and (steps[0]["from"], steps[0]["to"]) == ("2026-12-11", "2026-12-16")
    with folder() as d:
        rep = E.report(*saved(d, rows, [flow("2026-12-14", 10_000)]), **NO_INDEX)
        assert rep["ok"] and rep["days"] == {"all": 3, "usable": 2, "incomplete": 1, "backfill": 0, "bad_lines": 0}
        assert near(rep["metrics"][KRW]["period_return"]["value"], 0.01) and near(rep["metrics"][USD]["period_return"]["value"], 0.01)
        assert [p["kind"] for p in rep["points"]] == ["record", "incomplete", "record"]
        notes = " ".join(rep["notes"])
        assert "온전하지 않은 1일(가격 없음)" in notes and "기록이 없는 평일 1일" in notes     # 12/15만: 12/14는 줄이 있다
        assert rep["drawdown"][KRW] == [{"date": "2026-12-11", "dd": 0.0}, {"date": "2026-12-16", "dd": 0.0}]


def test_flow_larger_than_account_shows_no_figures():
    rows = [row("2026-12-14", 1_000_000), row("2026-12-15", 1_100_000), row("2026-12-16", 1_111_000)]
    steps = E.chain(rows, [flow("2026-12-15", 2_000_000)], KRW)
    assert steps[0]["ret"] is None and near(steps[1]["ret"], 0.01)
    m = E.metrics(rows, steps, E.index_of(steps))
    assert all(v["value"] is None and "입출금" in v["reason"] for v in m.values()), m
    with folder() as d:
        rep = E.report(*saved(d, rows, [flow("2026-12-15", 2_000_000)]), **NO_INDEX)
        assert rep["ok"] and rep["metrics"][KRW]["period_return"]["value"] is None and any("12/14~12/15" in n for n in rep["notes"])


def test_xirr_known_cases():
    # 100만이 1년(365일) 뒤 110만 = 10%
    one = [(date(2026, 1, 1), -1_000_000), (date(2027, 1, 1), 1_100_000)]
    assert near(E.xirr(one), 0.10) and near(E.xirr_period(one), 0.10)
    m = E.money_weighted(one)
    assert near(m["value"], 0.10) and m["annualized"] is True and m["days"] == 365
    # 2년: 100만, 1년 뒤 110만 더 넣고, 끝에 242만. −100 − 110/1.1 + 242/1.21 = 0 → 연 10%, 기간 21%
    two = [(date(2025, 1, 1), -1_000_000), (date(2026, 1, 1), -1_100_000), (date(2027, 1, 1), 2_420_000)]
    assert near(E.xirr(two), 0.10) and near(E.xirr_period(two), 0.21)
    m = E.money_weighted(two)
    assert near(m["value"], 0.10) and near(m["period"], 0.21) and m["annualized"] is True
    # 1년이 안 되면 연환산하지 않는다: 181일에 +5%는 5%
    half = E.money_weighted([(date(2026, 1, 1), -1_000_000), (date(2026, 7, 1), 1_050_000)])
    assert near(half["value"], 0.05) and half["annualized"] is False and half["days"] == 181
    # 손실, 그리고 풀 수 없는 경우는 None(숫자를 지어내지 않는다)
    assert near(E.xirr_period([(date(2026, 1, 1), -1_000_000), (date(2026, 3, 1), 900_000)]), -0.10)
    assert E.xirr_period([(date(2026, 1, 1), -1_000_000)]) is None
    assert E.xirr_period([(date(2026, 1, 1), -1_000_000), (date(2026, 1, 1), 1_100_000)]) is None      # 같은 날
    assert E.xirr_period([(date(2026, 1, 1), 1_000_000), (date(2026, 6, 1), 1_100_000)]) is None       # 넣은 돈이 없다
    assert E.money_weighted([(date(2026, 1, 1), -1.0)])["value"] is None
    assert E.xirr([(date(2026, 1, 1), -1_000_000), (date(2026, 1, 2), 11_000_000)]) is None            # 하루 11배의 연환산은 수가 아니다


def test_drawdown():
    days = ["d1", "d2", "d3", "d4", "d5"]
    idx = [100, 110, 99, 104.5, 121]                        # 110 → 99 = −10%, 121에서 회복
    assert [round(x, 10) for x in E.drawdowns(idx)] == [0, 0, -0.1, -0.05, 0]
    m = E.max_drawdown(days, idx)
    assert near(m["value"], -0.10) and (m["peak"], m["trough"], m["recovered"]) == ("d2", "d3", "d5")
    assert near(E.current_drawdown(days, idx)["value"], 0.0)
    m = E.max_drawdown(days[:4], [100, 120, 90, 108])       # 120 → 90 = −25%, 아직 회복 전. 지금은 108/120 − 1 = −10%
    assert near(m["value"], -0.25) and m["recovered"] is None
    cur = E.current_drawdown(days[:4], [100, 120, 90, 108])
    assert near(cur["value"], -0.10) and cur["peak"] == "d2"
    up = E.max_drawdown(days[:3], [100, 101, 102])
    assert up["value"] == 0.0 and up["peak"] is None
    assert E.max_drawdown(["d1"], [100])["value"] is None and E.current_drawdown(["d1"], [100])["reason"] == E.NEED_TWO


def test_volatility_needs_twenty_returns():
    few = E.volatility([0.01, -0.01] * 9 + [0.01], 30)
    assert few["value"] is None and "20개" in few["reason"] and "19개" in few["reason"]
    # +1%, −1%가 열 번씩, 20일 동안: 표본 표준편차 0.01×√(20/19) = 0.0102598, 1년에 365번꼴 → ×√365 = 0.196013
    v = E.volatility([0.01, -0.01] * 10, 20)
    assert near(v["value"], 0.196013, 1e-6) and near(v["per_year"], 365.0) and v["steps"] == 20
    # 같은 수익률이 평일에만(28일 동안 20번) 쌓였으면 1년에 260.7번꼴: 0.0102598 × √(20×365/28) = 0.165661
    assert near(E.volatility([0.01, -0.01] * 10, 28)["value"], 0.165661, 1e-6)


def test_metrics_need_two_days():
    one = [row("2026-12-14", 1_000_000)]
    m = E.metrics(one, [], [100.0])
    assert all(v["value"] is None and v["reason"] == E.NEED_TWO for v in m.values())
    with folder() as d:
        rep = E.report(*saved(d, one), **NO_INDEX)
        assert rep["ok"] and rep["days"]["usable"] == 1 and rep["last"]["total_krw"] == 1_000_000
        assert rep["metrics"][KRW]["period_return"]["value"] is None and rep["series"][KRW]["rows"][0]["account"] == 100.0
        empty = E.report(d / "none.jsonl", d / "none.json", **NO_INDEX)
        assert empty["ok"] and empty["days"]["all"] == 0 and empty["last"] is None and empty["points"] == []


# ================================================================ 저장
def test_same_date_replaces_and_file_stays_sorted():
    with folder() as d:
        p = d / "equity_history.paper.jsonl"
        assert E.save_rows(p, [row("2026-12-22", 2_000_000)]) == {"added": 1, "replaced": 0, "kept": 0}
        E.save_rows(p, [row("2026-12-21", 1_000_000)])
        assert E.save_rows(p, [row("2026-12-22", 2_222_000)]) == {"added": 0, "replaced": 1, "kept": 0}
        rows, bad = E.read_history(p)
        assert bad == 0 and [(r["date"], r["total_krw"]) for r in rows] == [("2026-12-21", 1_000_000), ("2026-12-22", 2_222_000)]
        lines = p.read_text(encoding="utf-8").splitlines()
        assert len(lines) == 2 and json.loads(lines[0])["date"] == "2026-12-21"
        assert not list(d.glob("*.tmp"))
        # 되살린 기록은 이미 적힌 날을 덮지 않는다. 되살린 줄끼리는 새것으로 바꾼다
        back = {"date": "2026-12-22", "source": E.BACKFILL, "total_usd": 1.0}
        old = {"date": "2026-12-18", "source": E.BACKFILL, "total_usd": 900.0}
        assert E.save_rows(p, [back, old], overwrite=False) == {"added": 1, "replaced": 0, "kept": 1}
        assert E.save_rows(p, [dict(old, total_usd=950.0)], overwrite=False) == {"added": 0, "replaced": 1, "kept": 0}
        rows, _ = E.read_history(p)
        assert [(r["date"], r["source"], r["total_usd"]) for r in rows][0] == ("2026-12-18", E.BACKFILL, 950.0)
        assert rows[-1]["total_krw"] == 2_222_000
        raises(ValueError, E.save_rows, p, [{"date": "어제", "total_usd": 1}])
        # 같은 날의 온전한 기록은 온전하지 않은 값으로 바뀌지 않는다(반대는 바뀐다)
        bad = row("2026-12-22", 9, incomplete=["가격 없음: 예시"])
        assert E.record_row(p, bad) == (E.read_history(p)[0][-1], False) and E.read_history(p)[0][-1]["total_krw"] == 2_222_000
        assert E.record_row(p, dict(bad, date="2026-12-23")) == (dict(bad, date="2026-12-23"), True)
        good = row("2026-12-23", 2_300_000)
        assert E.record_row(p, good) == (good, True) and E.read_history(p)[0][-1]["incomplete"] == []


def test_unreadable_lines_are_skipped_counted_and_kept():
    with folder() as d:
        p = d / "equity_history.paper.jsonl"
        good = [json.dumps(row("2026-12-21", 1_000_000)), json.dumps(row("2026-12-22", 1_010_000))]
        junk = [b"{broken", b"\xff\xfe\x00garbage", b"[1, 2]", b'{"date": "nope", "total_usd": 1}',
                b'{"date": "2026-12-20", "total_usd": "abc"}']
        p.write_bytes(b"\xef\xbb\xbf" + good[0].encode() + b"\r\n" + b"\n".join(junk[:3]) + b"\n\n" + good[1].encode() + b"\n" + b"\n".join(junk[3:]))
        rows, bad = E.read_history(p)
        assert bad == 5 and [r["date"] for r in rows] == ["2026-12-21", "2026-12-22"]
        rep = E.report(p, d / "f.json", **NO_INDEX)
        assert rep["ok"] and rep["days"]["bad_lines"] == 5 and any("읽을 수 없는 줄 5개" in n for n in rep["notes"])
        assert near(rep["metrics"][KRW]["period_return"]["value"], 0.01)
        E.save_rows(p, [row("2026-12-23", 1_020_100)])                  # 다시 써도 읽지 못한 줄을 버리지 않는다
        text = p.read_text(encoding="utf-8")
        assert "{broken" in text and "[1, 2]" in text and '"nope"' in text
        rows, bad = E.read_history(p)
        assert bad == 5 and len(rows) == 3
        # 파일 자체를 읽을 수 없으면 화면은 오류를 보이고(죽지 않는다) 기록은 그 파일을 덮지 않는다
        (d / "dir.jsonl").mkdir()
        raises(StoreError, E.read_history, d / "dir.jsonl")
        raises(StoreError, E.save_rows, d / "dir.jsonl", [row("2026-12-23", 1)])
        rep = E.report(d / "dir.jsonl", d / "f.json", **NO_INDEX)
        assert rep["ok"] is False and rep["errors"] and rep["points"] == [] and rep["metrics"][KRW]["period_return"]["value"] is None


# ================================================================ 입출금
def test_flows_add_remove_list():
    with folder() as d:
        p, today = d / "equity_flows.paper.json", date(2026, 12, 22)
        a = E.add_flow(p, "2026-12-15", krw=500_000, note="  월급에서  ", flow_id="t1", today=today)
        assert a == {"ok": True, "errors": [], "flow": {"id": "t1", "date": "2026-12-15", "krw": 500000, "note": "월급에서"}, "duplicate": False}
        again = E.add_flow(p, "2026-12-16", krw=999, flow_id="t1", today=today)       # 같은 누름이 두 번 와도 한 건
        assert again["ok"] and again["duplicate"] and again["flow"]["krw"] == 500000
        b = E.add_flow(p, date(2026, 12, 10), usd=-250.5, today=today)
        assert b["ok"] and b["flow"]["usd"] == -250.5 and b["flow"]["krw"] == 0 and len(b["flow"]["id"]) == 12
        assert [(f["date"], f["krw"], f["usd"]) for f in E.list_flows(p)] == [("2026-12-10", 0.0, -250.5), ("2026-12-15", 500000.0, 0.0)]
        for bad, word in (({"day": "2026-12-23", "krw": 1}, "미래"), ({"day": "2026-12-01"}, "금액을 입력"), ({"day": "어제", "krw": 1}, "날짜"),
                          ({"day": "2026-12-01", "krw": "많이"}, "숫자"), ({"day": "2026-12-01", "krw": float("nan")}, "숫자"),
                          ({"day": "2026-12-01", "krw": 1e14}, "너무")):
            r = E.add_flow(p, bad.pop("day"), today=today, **bad)
            assert r["ok"] is False and word in r["errors"][0], r
        assert len(E.list_flows(p)) == 2
        assert E.remove_flow(p, "t1") == {"ok": True, "errors": [], "removed": True}
        assert E.remove_flow(p, "t1")["removed"] is False and [f["id"] for f in E.list_flows(p)] == [b["flow"]["id"]]
        assert E.dismiss_hint(p, "hint-x")["ok"] and E.dismiss_hint(p, "hint-x")["ok"]
        doc = json.loads(p.read_text(encoding="utf-8"))
        assert doc["dismissed"] == ["hint-x"] and len(doc["flows"]) == 1 and not list(d.glob("*.tmp"))
        # 손으로 고친 파일: 모르는 칸은 남기고, 망가진 항목은 건너뛴다
        p.write_text(json.dumps({"_note": "메모", "flows": [{"id": "x", "date": "2026-12-01", "krw": "1,000"}, {"id": "y", "date": "2026-12-02", "krw": 7}, "??"]}), encoding="utf-8")
        assert [f["id"] for f in E.list_flows(p)] == ["y"]
        assert E.add_flow(p, "2026-12-03", krw=1, flow_id="z")["ok"] and json.loads(p.read_text(encoding="utf-8"))["_note"] == "메모"
        # 깨진 파일은 덮지 않는다
        p.write_text("{", encoding="utf-8")
        for r in (E.add_flow(p, "2026-12-03", krw=1), E.remove_flow(p, "y"), E.dismiss_hint(p, "h")):
            assert r["ok"] is False and r["errors"]
        assert p.read_text(encoding="utf-8") == "{"
        raises(StoreError, E.list_flows, p)
        rep = E.report(d / "h.jsonl", p, **NO_INDEX)
        assert rep["ok"] is False and "JSON" in rep["errors"][0]


# ================================================================ 입출금 힌트
POS = [{"key": "KR:999010", "shares": 100, "price": 10_000}, {"key": "US:EXRB", "shares": 10, "price": 50.0}]


def _prev():
    # 현금 1,000,000원 + $100, 국내 100주×10,000원, 미국 10주×$50, 환율 1400 → 1,000,000 + 140,000 + 1,000,000 + 700,000
    return row("2026-12-14", 2_840_000, cash_krw=1_000_000, cash_usd=100.0, positions=[dict(p) for p in POS])


def _next(extra=0, positions=None, cash_usd=100.0, total=None):
    # 다음 날: 환율 1410, 국내 10,100원, 미국 $51 → 어제 계좌를 오늘 값으로 = 1,000,000 + 141,000 + 1,010,000 + 719,100 = 2,870,100
    pos = positions if positions is not None else [dict(POS[0], price=10_100), dict(POS[1], price=51.0)]
    return row("2026-12-15", (2_870_100 if total is None else total) + extra, fx=1410.0, cash_krw=1_000_000 + extra, cash_usd=cash_usd, positions=pos)


def test_flow_hint_thresholds_and_recorded_flows():
    a = _prev()
    assert E.flow_hints([a, _next()], []) == []                                        # 시세와 환율만 움직였다
    h = E.flow_hints([a, _next(300_000)], [])
    assert len(h) == 1 and h[0]["krw"] == 300_000 and h[0]["kind"] == "deposit" and h[0]["id"] == "hint-2026-12-15-300000"
    assert (h[0]["from"], h[0]["to"]) == ("2026-12-14", "2026-12-15") and near(h[0]["share"], 300_000 / 2_840_000)
    assert "12/14~12/15" in h[0]["text"] and "+300,000원" in h[0]["text"] and "배당·수수료" in h[0]["text"]
    out = E.flow_hints([a, _next(-300_000)], [])
    assert out[0]["krw"] == -300_000 and out[0]["kind"] == "withdrawal" and "출금" in out[0]["text"]
    assert E.flow_hints([a, _next(49_999)], []) == [] and len(E.flow_hints([a, _next(50_000)], [])) == 1     # 5만원부터
    # 이미 적은 입출금은 빼고 본다
    assert E.flow_hints([a, _next(300_000)], [flow("2026-12-15", 300_000)]) == []
    assert E.flow_hints([a, _next(300_000)], [flow("2026-12-15", 290_000)]) == []
    part = E.flow_hints([a, _next(300_000)], [flow("2026-12-15", 100_000)])
    assert part[0]["krw"] == 200_000 and part[0]["known"] == 100_000
    assert "적어 둔 입출금 +100,000원을 빼고도 +200,000원이 남습니다" in part[0]["text"] and "날짜와 금액" in part[0]["text"]
    assert E.flow_hints([a, _next(300_000)], [flow("2026-12-14", 300_000)])[0]["krw"] == 300_000       # 앞 구간의 입금은 이 구간을 설명하지 못한다
    assert len(E.flow_hints([a, _next(300_000)], [flow("2026-12-15", usd=100)])) == 1                   # $100 = 141,000원 → 159,000원이 남는다
    assert E.flow_hints([a, _next(141_000)], [flow("2026-12-15", usd=100)]) == []
    # 사용자가 입출금이 아니라고 한 힌트는 다시 묻지 않는다
    assert E.flow_hints([a, _next(300_000)], [], ["hint-2026-12-15-300000"]) == []
    # 계좌의 0.5%가 5만원보다 크면 그쪽이 기준: 2천만원 계좌는 10만원부터
    big = row("2026-12-14", 20_000_000)
    assert E.flow_hints([big, row("2026-12-15", 20_099_000)], []) == []
    assert E.flow_hints([big, row("2026-12-15", 20_100_000)], [])[0]["krw"] == 100_000


def test_flow_hint_sold_position_uses_previous_price():
    a = _prev()
    # 미국 종목을 어제 값 $50에 다 팔았다: 현금 $600. 오늘 합계 = 1,000,000 + 600×1410 + 1,010,000 = 2,856,000
    sold = _next(positions=[dict(POS[0], price=10_100)], cash_usd=600.0, total=2_856_000)
    assert near(E._unexplained(a, sold), 0.0, 1e-6) and E.flow_hints([a, sold], []) == []
    # 판 값이 어제 종가와 다르면 그 차이가 남는다(여기서는 $2씩 10주 = 28,200원: 기준 아래)
    better = _next(positions=[dict(POS[0], price=10_100)], cash_usd=620.0, total=2_884_200)
    assert near(E._unexplained(a, better), 28_200.0, 1e-6) and E.flow_hints([a, better], []) == []
    # 현금이나 환율을 모르는 날은 묻지 않는다
    assert E._unexplained(dict(a, cash_usd=None), _next(300_000)) is None
    assert E._unexplained(a, dict(_next(300_000), fx=None)) is None


def test_report_hints_and_flow_notes():
    with folder() as d:
        rows = [_prev(), _next(300_000), dict(_next(300_000), date="2026-12-16")]
        hist, fl = saved(d, rows, [flow("2026-12-10", 50_000, fid="early"), flow("2026-12-20", 70_000, fid="late")])
        rep = E.report(hist, fl, **NO_INDEX)
        assert [h["id"] for h in rep["hints"]] == ["hint-2026-12-15-300000"]
        by = {f["id"]: f for f in rep["flows"]}
        assert by["early"]["used"] is False and "앞" in by["early"]["why"] and by["late"]["used"] is False and "다음 기록" in by["late"]["why"]
        assert E.add_flow(fl, "2026-12-15", krw=300_000, flow_id=rep["hints"][0]["id"])["ok"]
        rep = E.report(hist, fl, **NO_INDEX)
        assert rep["hints"] == [] and {f["id"]: f["used"] for f in rep["flows"]}["hint-2026-12-15-300000"] is True
        # 입금을 적고 나면 그 구간의 수익률은 시세만의 것이다: (3,170,100 − 300,000) / 2,840,000 − 1
        assert near(rep["metrics"][KRW]["best"]["value"], 2_870_100 / 2_840_000 - 1)
        assert E.dismiss_hint(fl, "hint-2026-12-15-300000")["ok"] and E.remove_flow(fl, "hint-2026-12-15-300000")["removed"]
        assert E.report(hist, fl, **NO_INDEX)["hints"] == []


# ================================================================ 지수 정렬
KOSPI = [(date(2026, 12, 17), 1990.0), (date(2026, 12, 18), 2000.0), (date(2026, 12, 21), 2020.0), (date(2026, 12, 22), 2040.2), (date(2026, 12, 23), 2060.0)]
SP500 = [(date(2026, 12, 17), 5000.0), (date(2026, 12, 18), 5000.0), (date(2026, 12, 21), 5050.0), (date(2026, 12, 22), 5100.5), (date(2026, 12, 23), 9999.0)]


def test_index_alignment_us_session_lag():
    # 화요일(12/22) 밤 9시: KOSPI는 그날 종가, S&P 500은 월요일 종가(화요일 미국장은 아직 열리지 않았다)
    assert E.index_values(date(2026, 12, 22), KOSPI, SP500) == (2040.2, 5050.0)
    assert E.index_values(date(2026, 12, 21), KOSPI, SP500) == (2020.0, 5000.0)        # 월요일 → 금요일 미국 종가
    assert E.index_values(date(2026, 12, 20), KOSPI, SP500) == (2000.0, 5000.0)        # 일요일 → 둘 다 금요일
    # 아직 받지 못한 오늘 종가를 어제 것으로 대신하지 않는다
    assert E.index_values(date(2026, 12, 22), KOSPI[:3], SP500[:2]) == (None, None)
    assert E.index_values(date(2026, 12, 22), KOSPI[:3], SP500[:3]) == (None, 5050.0)
    # 휴장일(12/25 성탄절, 한국·미국 모두)과 주말에는 마지막 거래일 종가
    k = KOSPI + [(date(2026, 12, 24), 2070.0)]
    s = SP500 + [(date(2026, 12, 24), 5200.0)]
    assert E.index_values(date(2026, 12, 25), k, s) == (2070.0, 5200.0) and E.index_values(date(2026, 12, 26), k, s) == (2070.0, 5200.0)
    assert E.index_values(date(2026, 12, 22), [], []) == (None, None) and E.close_on(KOSPI, "KR", date(2026, 12, 1)) is None
    # 공급자가 준 여러 모양을 같은 꼴로
    import pandas as pd

    frame = pd.DataFrame({"close": [1.0, float("nan"), 3.0]}, index=pd.to_datetime(["2026-12-21", "2026-12-22", "2026-12-23"]))
    want = [(date(2026, 12, 21), 1.0), (date(2026, 12, 23), 3.0)]
    assert E.closes(frame) == want and E.closes(frame["close"]) == want and E.closes(dict(want)) == want and E.closes(None) == []
    assert E.closes({"2026-12-21": 1, "bad": 2, "2026-12-23": -3}) == [(date(2026, 12, 21), 1.0)]


def test_report_series_rebased_and_compared():
    # 계좌: 14,000,000 → 14,280,000(+2%) → 14,422,800(+1%). 환율 1400 → 1414 → 1414
    rows = [row("2026-12-21", 14_000_000), row("2026-12-22", 14_280_000, fx=1414.0), row("2026-12-23", 14_422_800, fx=1414.0),
            {"date": "2026-12-18", "source": E.BACKFILL, "total_usd": 9_900.0}]           # 되살린 날: 달러 합계뿐
    with folder() as d:
        hist, fl = saved(d, rows[:3])
        E.save_rows(hist, rows[3:], overwrite=False)
        rep = E.report(hist, fl, kospi=lambda first: dict(KOSPI), sp500=SP500, usdkrw={date(2026, 12, 18): 1390.0})
        assert rep["ok"] and rep["days"] == {"all": 4, "usable": 3, "incomplete": 0, "backfill": 1, "bad_lines": 0}
        s = rep["series"][KRW]
        assert s["base"] == "2026-12-21" and [r["kind"] for r in s["rows"]] == ["backfill", "record", "record", "record"]
        b, r0, r1, r2 = s["rows"]
        assert (r0["account"], r0["kospi"], r0["sp500"]) == (100.0, 100.0, 100.0)
        assert near(r1["account"], 102.0) and near(r1["kospi"], 101.0)                  # 2040.2 / 2020
        assert near(r1["sp500"], 102.01)                                               # (5050×1414) / (5000×1400): 월요일 미국 종가 × 그날 환율
        assert near(r2["account"], 103.02) and near(r2["kospi"], 2060 / 2020 * 100) and near(r2["sp500"], 5100.5 * 1414 / (5000 * 1400) * 100)
        # 되살린 날은 금액 비율로 뒤에서 이어 그린다: $9,900 × 1390(환율 이력) = 13,761,000원 → 98.2929
        assert near(b["account"], 13_761_000 / 14_000_000 * 100) and near(b["kospi"], 2000 / 2020 * 100)
        assert near(b["sp500"], 5000 * 1390 / (5000 * 1400) * 100)                      # 12/18 밤에는 12/17 미국 종가
        assert rep["points"][0] == {"date": "2026-12-18", "krw": 13_761_000.0, "usd": 9_900.0, "kind": "backfill", "why": []}
        u = rep["series"][USD]["rows"]
        assert near(u[0]["account"], 99.0) and near(u[2]["sp500"], 101.0) and near(u[2]["kospi"], 100.0)   # KOSPI +1%, 원화 −1%
        vs = rep["metrics"][KRW]["vs"]
        assert near(vs["kospi"]["index"], 2060 / 2020 - 1) and near(vs["kospi"]["account"], 0.0302) and near(vs["kospi"]["value"], 0.0302 - (2060 / 2020 - 1))
        assert (vs["sp500"]["from"], vs["sp500"]["to"]) == ("2026-12-21", "2026-12-23")
        # 되살린 날은 수익률에 넣지 않는다(기본). 넣으라고 하면 넣고, 그렇게 했다고 적는다
        assert near(rep["metrics"][KRW]["period_return"]["value"], 0.0302) and rep["metrics"][KRW]["period_return"]["from"] == "2026-12-21"
        assert any("되살린 1일" in n and "뺐습니다" in n for n in rep["notes"])
        full = E.report(hist, fl, include_backfill=True, kospi=KOSPI, sp500=SP500, usdkrw={date(2026, 12, 18): 1390.0})
        assert full["metrics"][KRW]["period_return"]["from"] == "2026-12-18" and near(full["metrics"][KRW]["period_return"]["value"], 14_422_800 / 13_761_000 - 1)
        assert full["series"][KRW]["base"] == "2026-12-18" and any("정확하지 않습니다" in n for n in full["notes"])
        # 오늘 지수가 아직 없으면 있는 날까지만 견준다. 지수가 통째로 없으면 비교를 빼고 그렇게 적는다
        late = E.report(hist, fl, kospi=KOSPI[:4], sp500=[], usdkrw=[])
        assert late["series"][KRW]["rows"][-1]["kospi"] is None and late["metrics"][KRW]["vs"]["kospi"]["to"] == "2026-12-22"
        assert late["metrics"][KRW]["vs"]["sp500"]["value"] is None and any("S&P 500 자료를 읽지 못해" in n for n in late["notes"])
        assert late["points"][0]["krw"] is None and late["series"][KRW]["rows"][0]["kind"] == "record"     # 환율 이력이 없으면 되살린 날의 원화 값도 없다


def test_index_providers_never_raise():
    rows = [row("2026-12-21", 14_000_000), row("2026-12-22", 14_280_000)]

    def boom(first):
        raise RuntimeError("지수 서버 장애")

    with folder() as d:
        hist, fl = saved(d, rows)
        t0 = time.monotonic()
        rep = E.report(hist, fl, kospi=boom, sp500=lambda first: time.sleep(1.5), usdkrw=lambda first: "뭔가 이상한 값", index_timeout=0.3)
        assert time.monotonic() - t0 < 1.4 and rep["ok"]                               # 늦는 공급자를 기다리지 않는다
        assert near(rep["metrics"][KRW]["period_return"]["value"], 0.02)
        assert rep["metrics"][KRW]["vs"]["kospi"]["value"] is None and rep["series"][KRW]["rows"][1]["kospi"] is None
        assert sum("자료를 읽지 못해" in n for n in rep["notes"]) == 2
        got = E.load_indices(date(2026, 12, 1), kospi=object(), sp500=boom, usdkrw=[], timeout=0.3)
        assert got == {"kospi": [], "sp500": [], "usdkrw": []}


# ================================================================ git 이력에서 되살리기
def _git(repo: Path, *args):
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=test", "-c", "user.email=nobody", "-c", "commit.gpgsign=false", *args],
                   check=True, capture_output=True)


def _repo(d: Path) -> Path:
    """밤마다 덮어쓴 account_state.json의 이력을 가진 임시 저장소."""
    repo = d / "journal"
    (repo / "data").mkdir(parents=True)
    _git(repo, "init", "-q")
    f = repo / "data" / "account_state.json"
    for i, body in enumerate(['{"date": "2026-12-01", "total_usd": 10000, "heat_pct": 4.2}',
                              '{"date": "2026-12-01", "total_usd": 10050, "heat_pct": 4.1}',      # 같은 날 다시 돈 점검: 나중 것이 남는다
                              '{"date": "2026-12-02", "total_usd": 10100, "skipped": []}',
                              '{"date": "2026-12-03", "total_usd": ',                              # 쓰다 만 파일
                              '{"date": "2026-12-04", "total_usd": 9400, "skipped": ["EXPH"]}',    # 가격 없는 종목이 빠진 합계
                              '{"date": "2026-12-05", "total_usd": null}',
                              '{"date": "2026-12-07", "total_usd": 10300}']):
        f.write_text(body, encoding="utf-8")
        (repo / "other.txt").write_text(str(i), encoding="utf-8")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", f"daily {i}")
    f.unlink()
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "moved")
    return repo


def test_backfill_from_git_history():
    with folder() as d:
        repo = _repo(d)
        got = E.backfill_from_git(repo)
        assert got["ok"] and got["commits"] == 8 and got["skipped"] == 3, got       # 지워진 커밋, 쓰다 만 파일, 합계 없는 날
        rows = got["rows"]
        assert [(r["date"], r["total_usd"]) for r in rows] == [("2026-12-01", 10050.0), ("2026-12-02", 10100.0), ("2026-12-04", 9400.0), ("2026-12-07", 10300.0)]
        assert all(r["source"] == E.BACKFILL and "positions" not in r and len(r["commit"]) == 12 for r in rows)
        assert rows[2]["incomplete"] == ["가격 없는 종목이 합계에서 빠짐: EXPH"] and rows[0]["incomplete"] == []
        assert E.backfill_from_git(repo, "data\\account_state.json")["rows"] == rows
        none = E.backfill_from_git(repo, "data/nothing.json")
        assert none["ok"] and none["rows"] == [] and none["commits"] == 0
        bad = E.backfill_from_git(d / "no-such-repo")
        assert bad["ok"] is False and bad["errors"] and bad["rows"] == []
        # 기록 파일에 넣기: 이미 적힌 날은 그대로, 수익률에서는 빠지고 곡선에는 남는다
        hist = d / "equity_history.live.jsonl"
        E.save_rows(hist, [row("2026-12-07", 14_420_000), row("2026-12-08", 14_564_200)])
        assert E.save_rows(hist, rows, overwrite=False) == {"added": 3, "replaced": 0, "kept": 1}
        rep = E.report(hist, d / "f.json", kospi=[], sp500=[], usdkrw={date(2026, 12, n): 1400.0 for n in range(1, 9)})
        assert rep["days"] == {"all": 5, "usable": 2, "incomplete": 0, "backfill": 3, "bad_lines": 0}
        assert near(rep["metrics"][KRW]["period_return"]["value"], 0.01) and rep["metrics"][KRW]["period_return"]["from"] == "2026-12-07"
        assert [(p["date"], p["kind"]) for p in rep["points"]] == [("2026-12-01", "backfill"), ("2026-12-02", "backfill"), ("2026-12-04", "incomplete"),
                                                                 ("2026-12-07", "record"), ("2026-12-08", "record")]
        s = rep["series"][USD]["rows"]                                                 # 불완전한 되살린 날은 그리지 않는다
        assert [r["date"] for r in s] == ["2026-12-01", "2026-12-02", "2026-12-07", "2026-12-08"]
        assert near(s[0]["account"], 10050 / 10300 * 100) and near(s[1]["account"], 10100 / 10300 * 100) and s[2]["account"] == 100.0


# ================================================================ 기록(service.record_equity)
@contextlib.contextmanager
def world(mode="live", h=None, closes=(45.0,) * 20, **kw):
    w = World(mode, holdings=[World.h(**{"stop_mode": "alert", **(h or {})})] if h is not False else [], **kw)
    w.set_bars(closes=list(closes))
    S.deps.reset()
    S.deps.config, S.deps.broker, S.deps.bars = (lambda: w.cfg), (lambda cfg: w.broker), w.bars
    S.deps.clock, S.deps.sleep = w.clock, w.clock.sleep
    try:
        yield w
    finally:
        S.deps.reset()


def test_record_equity_with_fake_broker():
    with world() as w:                                      # 실전 설정 + 가짜 증권사: 40주 × $45, 현금 1천만원 + $100,000, 환율 1460
        w.broker.cash = {"KRW": 10_000_000.0, "USD": 100_000.0}
        r = S.record_equity()
        assert r["ok"] and r["errors"] == [] and r["warnings"] == [] and r["written"] is True and r["path"] == str(w.cfg.equity_path)
        got = r["row"]
        total = 1800 + 100_000 + 10_000_000 / 1460
        assert got["date"] == "2026-12-22" and got["mode"] == "live" and got["source"] == "record" and got["fx"] == 1460.0
        assert (got["cash_krw"], got["cash_usd"], got["stock_usd"]) == (10_000_000.0, 100_000.0, 1800.0)
        assert got["total_usd"] == round(total, 2) and got["total_krw"] == round(total * 1460) and got["incomplete"] == []
        assert got["positions"] == [{"key": "US:U", "shares": 40, "price": 45.0, "value": 1800.0, "price_date": "2026-12-21"}]
        json.dumps(r)
        assert w.cfg.equity_path.name == "equity_history.live.jsonl" and not (w.dir / "equity_history.paper.jsonl").exists()
        rows, bad = E.read_history(w.cfg.equity_path)
        assert bad == 0 and len(rows) == 1 and rows[0]["total_krw"] == got["total_krw"]
        # 같은 날 다시 적으면 그 줄을 바꾼다
        w.broker.cash["USD"] = 100_500.0
        assert S.record_equity()["row"]["cash_usd"] == 100_500.0
        assert len(E.read_history(w.cfg.equity_path)[0]) == 1 and len(w.cfg.equity_path.read_text(encoding="utf-8").splitlines()) == 1
        # 다음 날 밤(한국 날짜가 기준이다: 12/23 00:30 KST는 UTC로 아직 12/22)
        w.clock.now = utc(2026, 12, 22, 15, 30)
        assert S.record_equity()["row"]["date"] == "2026-12-23"
        assert [x["date"] for x in E.read_history(w.cfg.equity_path)[0]] == ["2026-12-22", "2026-12-23"]
        assert not list(w.dir.glob("*.tmp"))


def test_record_equity_marks_incomplete_days():
    with world() as w:
        def no_cash():
            raise B.BrokerError("잔고 조회 실패")

        w.broker.get_cash = no_cash                         # 현금을 증권사에서 못 읽으면 적어 둔 값으로 떨어진다 → 불완전
        (w.dir / "portfolio.json").write_text('{"cash_krw": 1000000, "cash_usd": 50}', encoding="utf-8")
        assert any(E.CASH_FALLBACK_MARK in x for x in S.portfolio()["warnings"])      # service의 문구가 바뀌면 여기서 걸린다
        r = S.record_equity()
        assert r["ok"] and r["row"]["incomplete"] == ["현금을 증권사에서 읽지 못함(예전에 적어 둔 값)"] and r["warnings"] == r["row"]["incomplete"]
        assert r["row"]["cash_krw"] == 1_000_000.0
    with world(h={"ticker": "NOPX"}) as w:                  # 시세가 없는 종목 → 합계에서 빠진다 → 불완전
        w.bars.rows.clear()
        r = S.record_equity()
        assert r["ok"] and r["row"]["incomplete"] == ["가격 없음: 유니티"] and r["row"]["positions"][0]["price"] is None
        assert r["row"]["stock_usd"] == 0.0
    with world() as w:                                      # 시장이 잘못 적힌 장부 항목
        w.write_book([World.h(), {"ticker": "7203", "market": "JP", "shares": 10, "cost": 1}])
        assert any(E.BAD_ENTRY_MARK in x for x in S.portfolio()["warnings"])
        assert S.record_equity()["row"]["incomplete"] == ["장부에 읽을 수 없는 항목이 있음"]
    with world() as w:                                      # 실전인데 증권사 설정이 빠졌다: portfolio()는 말없이 적어 둔 현금을 쓴다
        S.deps.config = lambda: load_config({"TRADING_MODE": "live", "TRADING_DATA_DIR": str(w.dir)}, ROOT)
        S.deps.broker = None
        r = S.record_equity()
        assert r["ok"] and r["row"]["incomplete"] == ["증권사에 연결되지 않아 현금을 확인하지 못함"]
    with folder() as d:                                     # 불완전한 날은 수익률에서 건너뛴다(불완전한 줄도 파일에는 남는다)
        hist, fl = saved(d, [row("2026-12-21", 1_000_000), row("2026-12-22", 300_000, incomplete=["현금을 증권사에서 읽지 못함(예전에 적어 둔 값)"])])
        rep = E.report(hist, fl, **NO_INDEX)
        assert rep["days"]["usable"] == 1 and rep["last"]["incomplete"] and rep["metrics"][KRW]["period_return"]["value"] is None


class _Infra(PriceInfraBars):
    """실제 시세 경로인 척하는 가짜(네트워크 없음): service._fx가 환율을 '조회'하는 분기를 타게 한다."""

    def __init__(self, static):
        super().__init__(use_db=False)
        self.static = static

    def get(self, market, ticker, now):
        return self.static.get(market, ticker, now)


def test_record_equity_flags_fixed_exchange_rate():
    import screener.fx as FX

    real = FX.usdkrw
    try:
        with world("paper") as w:
            S.deps.bars = _Infra(w.bars)
            FX.usdkrw = lambda fallback=1460.0: 1478.25     # 환율을 받아 왔다
            r = S.record_equity()
            assert r["ok"] and r["row"]["fx"] == 1478.25 and r["row"]["incomplete"] == []
            FX.usdkrw = lambda fallback=1460.0: fallback    # 조회 실패: 장부에 적힌 값이 그대로 돌아온다(마지막 기록 1478.25와 1.2% 차이)
            r = S.record_equity()                           # 같은 날: 온전한 기록을 온전하지 않은 값으로 덮지 않는다
            assert r["ok"] and r["written"] is False and r["row"]["fx"] == 1478.25 and r["row"]["incomplete"] == []
            assert "바꾸지 않았습니다(환율을 읽지 못해 장부에 적힌 값을 씀)" in r["warnings"][0]
            assert [x["fx"] for x in E.read_history(w.cfg.equity_path)[0]] == [1478.25]
            code, out, _ = _cli(trader.main, "equity")      # CLI도 남아 있는 기록과 그 이유를 한 줄로
            assert code == 0 and "2,660,850원" in out and "바꾸지 않았습니다" in out and out.count("\n") == 1, out     # $1,800 × 1478.25
            w.clock.now = utc(2026, 12, 23, 12, 0)          # 다음 날: 그날의 첫 기록이므로 이유와 함께 적는다
            r = S.record_equity()
            assert r["ok"] and r["written"] and r["row"]["fx"] == 1460.0 and r["row"]["incomplete"] == ["환율을 읽지 못해 장부에 적힌 값을 씀"]
            # 장부의 값이 최근의 온전한 기록과 1% 안이면(누가 장부를 맞춰 두고 있다) 그 값으로 적는다. 불완전했던 오늘 줄을 바꾼다
            book = json.loads(w.cfg.book_path.read_text(encoding="utf-8"))
            w.cfg.book_path.write_text(json.dumps({**book, "usdkrw": 1470}, ensure_ascii=False), encoding="utf-8")
            r = S.record_equity()
            assert r["ok"] and r["written"] and r["row"]["fx"] == 1470.0 and r["row"]["incomplete"] == []
            assert [(x["date"], x["fx"]) for x in E.read_history(w.cfg.equity_path)[0]] == [("2026-12-22", 1478.25), ("2026-12-23", 1470.0)]
        with world("paper") as w:                           # 견줄 기록이 아직 없는 첫날: 장부 값과 같으면 믿지 않는다
            S.deps.bars = _Infra(w.bars)
            r = S.record_equity()
            assert r["ok"] and r["row"]["incomplete"] == ["환율을 읽지 못해 장부에 적힌 값을 씀"]
        with folder() as d:
            p = d / "h.jsonl"
            assert E.rate_looks_fixed(p, 1460.0) and E.rate_looks_fixed(d, 1460.0)             # 기록 없음 / 읽을 수 없음
            E.save_rows(p, [row("2026-12-21", 1_000_000, fx=1478.25), row("2026-12-22", 1_000_000, fx=1300.0, incomplete=["x"])])
            assert E.rate_looks_fixed(p, 1460.0) and not E.rate_looks_fixed(p, 1470.0)          # 불완전한 날의 환율과는 견주지 않는다
    finally:
        FX.usdkrw = real


def test_record_equity_never_raises():
    with world() as w:
        old = S.portfolio
        try:
            S.portfolio = lambda *a, **k: 1 / 0
            r = S.record_equity()
            assert r["ok"] is False and "ZeroDivisionError" in r["errors"][0]
            S.portfolio = lambda *a, **k: {"ok": False, "errors": ["장부를 읽을 수 없습니다"]}
            assert S.record_equity() == {"ok": False, "errors": ["장부를 읽을 수 없습니다"]}
        finally:
            S.portfolio = old
        assert not w.cfg.equity_path.exists()
        w.cfg.equity_path.mkdir()                           # 기록 파일을 쓸 수 없다
        r = S.record_equity()
        assert r["ok"] is False and r["errors"]
        w.cfg.equity_path.rmdir()
        w.cfg.book_path.write_text("{", encoding="utf-8")   # 장부가 깨졌다
        assert S.record_equity()["ok"] is False and not w.cfg.equity_path.exists()


def test_paper_and_live_records_never_mix():
    with world() as w:                                      # 같은 폴더를 두 모드가 쓴다
        live, paper = w.cfg, load_config({"TRADING_DATA_DIR": str(w.dir), "TRADING_MODE": "paper"}, ROOT)
        assert (live.equity_path.name, live.flows_path.name) == ("equity_history.live.jsonl", "equity_flows.live.json")
        assert (paper.equity_path.name, paper.flows_path.name) == ("equity_history.paper.jsonl", "equity_flows.paper.json")
        assert live.equity_path.parent == paper.equity_path.parent == w.dir
        assert S.record_equity()["ok"] and E.add_flow(live.flows_path, "2026-12-22", krw=1_000, flow_id="live-1")["ok"]
        before = live.equity_path.read_bytes()
        S.deps.config, S.deps.broker = (lambda: paper), None
        r = S.record_equity()                               # 페이퍼: 가상 증권사, 현금은 portfolio.json(없으면 0)
        assert r["ok"] and r["row"]["mode"] == "paper" and r["path"] == str(paper.equity_path) and r["row"]["cash_usd"] == 0.0
        assert live.equity_path.read_bytes() == before and not paper.flows_path.exists()
        assert [x["mode"] for x in E.read_history(paper.equity_path)[0]] == ["paper"]
        assert [x["mode"] for x in E.read_history(live.equity_path)[0]] == ["live"]
        assert E.report(paper.equity_path, paper.flows_path, **NO_INDEX)["flows"] == []
        assert [f["id"] for f in E.report(live.equity_path, live.flows_path, **NO_INDEX)["flows"]] == ["live-1"]


# ================================================================ CLI
def _cli(fn, *a):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = fn(list(a))
    return code, out.getvalue(), err.getvalue()


def _breach(w):
    """손절가 아래로 닫은 다음 날: 점검이 사건과 주문을 낸다(출력에 내용이 있게)."""
    S.arm_rule("US:U", "stop")
    w.add_bar(date(2026, 12, 22), 40, 40, 38, 39)
    w.next_day(date(2026, 12, 23))


def _broken_book(w):
    w.cfg.book_path.write_text("{", encoding="utf-8")


def _no_keys(w):
    S.deps.config = lambda: load_config({"TRADING_MODE": "live", "TRADING_DATA_DIR": str(w.dir)}, ROOT)
    S.deps.broker = None


def _daily(setup, record, *args):
    """새 무대에서 trader daily를 한 번. ``record``: None이면 자산 기록 단계를 뺀다(기능이 생기기 전과 같다)."""
    hook, rec = trader._record_equity_quietly, S.record_equity
    with world("paper") as w:
        if setup:
            setup(w)
        try:
            if record is None:
                trader._record_equity_quietly = lambda: None
            elif record != "real":
                S.record_equity = record
            code, out, err = _cli(trader.main, "daily", *args)
        finally:
            trader._record_equity_quietly, S.record_equity = hook, rec
        return code, out, err, E.read_history(S.deps.config().equity_path)[0]


def _raise():
    raise RuntimeError("기록하다 죽음")


def test_daily_unchanged_when_recording_fails():
    for setup, want in ((None, 0), (_breach, 0), (_broken_book, 1), (_no_keys, 2)):
        code, out, err, rows = _daily(setup, None)
        assert code == want and err == "" and rows == [], (setup, code, out, err)
        for bad in (_raise, lambda: {"ok": False, "errors": ["디스크가 가득 참"]}, lambda: None, lambda: {"ok": True}):
            c2, o2, e2, rows = _daily(setup, bad)
            assert (c2, o2) == (code, out), (setup, bad, c2, o2)        # 종료 코드와 표준출력이 한 글자도 다르지 않다
            assert e2.startswith("자산 기록 실패(점검 결과와 무관)") and e2.count("\n") == 1 and rows == []
        c3, o3, e3, rows = _daily(setup, "real")
        if setup is _broken_book:                           # 장부를 못 읽으면 기록도 못 한다: 표준오류 한 줄뿐
            assert (c3, o3) == (code, out) and "자산 기록 실패" in e3 and rows == []
        else:                                               # 잘 되면 점검 출력 뒤에 정확히 한 줄
            assert c3 == code and o3.startswith(out) and e3 == "", (setup, o3, e3)
            extra = o3[len(out):]
            assert extra.startswith("자산 기록 ") and extra.count("\n") == 1 and len(rows) == 1 and rows[0]["date"] in extra
    assert "냈을 주문 1건" in _daily(_breach, "real", "--dry-run")[1]
    code, out, err, rows = _daily(_breach, _raise, "--dry-run")
    assert code == 0 and err == "" and rows == []           # 점검만 할 때는 기록도 하지 않는다
    assert _daily(_no_keys, "real")[3][0]["incomplete"] == ["증권사에 연결되지 않아 현금을 확인하지 못함"]


def test_cli_record_flows_report_and_backfill():
    with world("paper") as w, folder() as d:
        code, out, _ = _cli(trader.main, "equity")
        assert code == 0 and out.startswith("✅ 자산 기록 2026-12-22 🧪[페이퍼] 2,628,000원 ($1,800)"), out     # 40주 × $45 × 1460
        code, out, _ = _cli(CLI.main, "report", "--no-index")
        assert code == 0 and "자산 곡선 🧪[페이퍼]" in out and "기록 1일" in out and "기간 수익률        — (기록이 이틀 이상 쌓여야 합니다)" in out
        w.set_bars(closes=[45.0] * 19 + [45.9], end=date(2026, 12, 22))
        w.next_day(date(2026, 12, 23))
        assert _cli(trader.main, "equity")[0] == 0
        assert _cli(CLI.main, "flow", "add", "--date", "2026-12-24", "--krw", "100000")[0] == 1                 # 미래
        code, out, _ = _cli(CLI.main, "flow", "add", "--date", "2026-12-23", "--krw", "-20000", "--note", "용돈")
        assert code == 0 and "-20,000원" in out
        fid = E.list_flows(w.cfg.flows_path)[0]["id"]
        code, out, _ = _cli(CLI.main, "flow", "list")
        assert code == 0 and "2026-12-23  -20,000원  용돈" in out and fid in out
        code, out, _ = _cli(CLI.main, "report", "--no-index")
        # 2,628,000 → 2,680,560(40주 × $45.9 × 1460), 2만원 출금: (2,680,560 + 20,000) / 2,628,000 − 1 = +2.8%
        assert code == 0 and "기간 수익률        +2.8% (12/22~12/23, 1일, 입출금 제외)" in out and "입출금 1건" in out, out
        assert "$1,836" in out and "KOSPI 대비" in out and "지수 자료가 없습니다" in out
        assert "[달러 기준]" in _cli(CLI.main, "report", "--no-index", "--usd")[1]
        assert _cli(CLI.main, "flow", "remove", "--id", fid)[0] == 0 and _cli(CLI.main, "flow", "remove", "--id", fid)[0] == 1
        assert "입출금 기록 없음" in _cli(CLI.main, "flow", "list")[1]
        repo = _repo(d)
        before = w.cfg.equity_path.read_bytes()
        code, out, _ = _cli(CLI.main, "backfill", "--repo", str(repo), "--dry-run")
        assert code == 0 and "4일을 찾았습니다: 2026-12-01 ~ 2026-12-07" in out and "2026-12-04  $9,400  불완전" in out and "적지 않았습니다" in out
        assert w.cfg.equity_path.read_bytes() == before
        code, out, _ = _cli(CLI.main, "backfill", "--repo", str(repo))
        assert code == 0 and "equity_history.paper.jsonl: 새로 4일" in out and "점선" in out
        assert _cli(CLI.main, "backfill", "--repo", str(repo))[1].count("고쳐 쓴 되살린 기록 4일") == 1           # 다시 돌려도 늘지 않는다
        assert [x["source"] for x in E.read_history(w.cfg.equity_path)[0]] == ["backfill"] * 4 + ["record"] * 2
        code, out, _ = _cli(CLI.main, "report", "--no-index")
        assert "되살린 기록 4" in out and "기간 수익률        +2.0% (12/22~12/23" in out and "되살린 4일" in out      # 출금을 지웠으니 2,680,560 / 2,628,000
        assert _cli(CLI.main, "backfill", "--repo", str(d / "nope"))[0] == 1
        w.cfg.book_path.write_text("{", encoding="utf-8")
        code, out, _ = _cli(trader.main, "equity")
        assert code == 1 and "❌" in out


# ================================================================ 예시 기록(화면 시험·캡처용)
def test_sample_history_is_consistent():
    with folder() as d:
        info = SMP.write_sample(d, "paper")
        rep = E.report(info["history"], info["flows"], mode="paper", **SMP.index_source())
        assert rep["ok"] and rep["days"]["backfill"] == 15 and rep["days"]["incomplete"] == 1 and 70 <= rep["days"]["usable"] <= 80
        m = rep["metrics"][KRW]
        assert all(m[k]["value"] is not None for k in ("period_return", "money_weighted", "max_drawdown", "current_drawdown", "best", "worst", "volatility"))
        assert m["max_drawdown"]["value"] < -0.10 and all(v["value"] is not None for v in m["vs"].values())
        # 적지 않은 입금 한 건만 묻는다: 나머지 날은 시세·환율·적어 둔 입출금으로 다 설명된다
        assert [(h["to"], h["krw"]) for h in rep["hints"]] == [SMP.UNRECORDED]
        assert rep["last"]["date"] == "2026-12-22" and len(rep["flows"]) == 2 and all(f["used"] for f in rep["flows"])
        assert rep["series"][KRW]["rows"][0]["kind"] == "backfill" and sum(r["kind"] == "backfill" for r in rep["series"][KRW]["rows"]) == 15
        assert math.isclose(rep["series"][KRW]["rows"][15]["account"], 100.0)
        assert SMP.write_sample(d, "live", days=30, backfill=0)["rows"] == 28            # 평일 30일 − PC가 꺼진 이틀
        assert (d / "equity_history.live.jsonl").exists() and info["history"].name == "equity_history.paper.jsonl"


if __name__ == "__main__":
    run(globals(), "자산 곡선")
