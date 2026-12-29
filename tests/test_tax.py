"""세금 원장(screener/tax.py, screener/fx.py의 환율 이력, scripts/ledger.py, decide.py 청산 → 원장) 시험.

    python tests/test_tax.py

네트워크 없음, 임시 폴더만 쓴다. 종목·수량·금액·환율은 전부 지어낸 값이다(이 저장소는 공개다).
텔레그램은 가짜 전송 함수로만 부른다.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _trading_helpers import ROOT, load_config, raises, run  # noqa: E402

sys.path.insert(0, str(ROOT / "scripts"))
import decide as D  # noqa: E402
import ledger as L  # noqa: E402

from screener import fx as FX  # noqa: E402
from screener import tax as T  # noqa: E402

REAL_CLOSES = FX.market_closes


def _no_network(*a, **k):
    raise AssertionError("시험이 시장 환율을 받으려 했습니다")


def _no_telegram(text):
    raise AssertionError("시험이 진짜 텔레그램으로 보내려 했습니다")


FX.market_closes = _no_network      # 환율 이력은 시험마다 직접 준다
L._send = _no_telegram              # 알림은 가짜 전송 함수로만


def d(s: str) -> date:
    return date.fromisoformat(s)


def us(day="2026-06-15", qty=10, buy=100.0, sell=130.0, **more) -> dict:
    return {"date": day, "ticker": "EXRB", "name": "예시로보틱스", "market": "US", "qty": qty, "buy": buy, "sell": sell, **more}


def kr(day="2026-06-15", qty=10, buy=1000, sell=2000, **more) -> dict:
    return {"date": day, "ticker": "999010", "name": "가상바이오", "market": "KR", "qty": qty, "buy": buy, "sell": sell, **more}


def rates(table: dict):
    """{"2026-06-17": 1500} → fx_on. 표에 없는 날은 환율을 모른다."""
    by = {d(k): v for k, v in table.items()}
    return by.get


def one(trade: dict, **k) -> dict:
    k.setdefault("fallback_fx", 1111.0)
    return T.report([trade], **k)["rows"][0]


# ---------------------------------------------------------------- 결제일
def test_settle_date_estimates():
    est = lambda m, s: T.estimate_settle_date(m, d(s)).isoformat()      # noqa: E731
    assert est("US", "2026-12-28") == "2026-12-30"      # 실제로 확인한 사례: 미국 다음 거래일의 하루 뒤
    assert est("US", "2026-12-18") == "2026-12-22"      # 금요일: 미국 결제가 월요일, 한국은 화요일
    assert est("US", "2026-12-17") == "2026-12-21"      # 목요일: 하루 뒤가 토요일 → 월요일
    assert est("US", "2026-11-25") == "2026-11-30"      # 다음 날이 추수감사절: 미국 결제 금요일 → 토요일 → 월요일
    assert est("US", "2026-12-24") == "2026-12-29"      # 성탄절 휴장과 주말을 건너뛴다
    assert est("US", "2026-09-22") == "2026-09-28"      # 한국 추석 연휴(9/24·25)에는 결제되지 않는다
    assert est("US", "2026-12-29") == "2026-12-31"      # 12/31은 증시만 쉰다 — 결제는 된다
    assert est("US", "2026-12-30") == "2027-01-04"      # 하루 뒤가 1/1 → 다음 영업일
    assert est("US", "2028-12-27") == "2028-12-29"      # 12/31이 일요일인 해의 연말 휴장일(12/29)도 같다
    assert est("KR", "2026-12-28") == "2026-12-30"      # 국내는 거래일로 이틀 뒤
    assert est("KR", "2026-12-29") == "2027-01-04"      # 연말 휴장일과 1/1은 거래일이 아니다
    raises(ValueError, T.estimate_settle_date, "JP", d("2026-12-28"))


def test_a_rows_own_settle_date_wins():
    r = one(us("2026-12-28", settle_date="2026-12-31"), fx_on=rates({"2026-12-31": 1450}))
    assert (r["settle_date"], r["settle_estimated"], r["fx_sell"]) == ("2026-12-31", False, 1450) and "settle_est" not in r["flags"]
    r = one(us("2026-12-28"), fx_on=rates({"2026-12-30": 1440}))
    assert (r["settle_date"], r["settle_estimated"], r["fx_sell"]) == ("2026-12-30", True, 1440) and "settle_est" in r["flags"]


# ---------------------------------------------------------------- 환율·수수료
def test_sale_and_cost_use_their_own_settlement_rates():
    fx_on = rates({"2026-03-11": 1400, "2026-06-17": 1500, "2026-06-18": 1510})
    r = one(us(buy_date="2026-03-09"), fx_on=fx_on)                     # 3/9 매수 → 3/11 결제, 6/15 매도 → 6/17 결제
    assert (r["fx_buy"], r["fx_sell"], r["buy_settle_date"]) == (1400, 1500, "2026-03-11")
    assert r["gain"] == 300 and r["gain_krw"] == 1300 * 1500 - 1000 * 1400 == 550_000     # 환율 하나였다면 450,000
    assert r["flags"] == ["settle_est", "no_fee"]
    r = one(us(buy_date="2026-03-09", settle_date="2026-06-18"), fx_on=fx_on)
    assert r["fx_sell"] == 1510 and r["gain_krw"] == 1300 * 1510 - 1000 * 1400


def test_buy_fx_beats_buy_date():
    fx_on = rates({"2026-03-11": 1400, "2026-06-17": 1500})
    r = one(us(buy_date="2026-03-09", buy_fx=1300), fx_on=fx_on)
    assert r["fx_buy"] == 1300 and r["gain_krw"] == 1300 * 1500 - 1000 * 1300
    r = one(us(buy_fx="1,320.5"), fx_on=fx_on)                          # 사람이 적은 숫자
    assert r["fx_buy"] == 1320.5 and "buy_fx_same" not in r["flags"]
    r = one(us(buy_date="2026-03-09", buy_fx=13), fx_on=fx_on)          # 단위가 틀린 값은 버리고 매수일로 찾는다
    assert r["fx_buy"] == 1400
    r = one(us(buy_date="2026-07-01"), fx_on=fx_on)                     # 매도보다 늦은 매수일은 쓰지 않는다
    assert r["fx_buy"] == 1500 and "buy_fx_same" in r["flags"]


def test_fees_reduce_the_gain():
    fx_on = rates({"2026-03-11": 1400, "2026-06-17": 1500})
    r = one(us(buy_date="2026-03-09", fee=2.5, tax=0.1, buy_fee=1.0), fx_on=fx_on)
    assert abs(r["gain"] - 296.4) < 1e-9 and abs(r["fees"] - 3.6) < 1e-9
    assert abs(r["gain_krw"] - (1300 * 1500 - 1001 * 1400 - 2.6 * 1500)) < 1e-6        # 매도 비용은 매도 환율, 매수 비용은 매수 환율
    assert abs(r["fees_krw"] - (2.6 * 1500 + 1.0 * 1400)) < 1e-6 and "no_fee" not in r["flags"]
    k = one(kr(fee=0.0, tax=36))                                         # 국내: 수수료 0원도 '기록 있음'
    assert k["gain_krw"] == 10_000 - 36 and k["flags"] == ["settle_est"] and k["fx_sell"] is None
    assert "no_fee" in one(kr())["flags"]
    rep = T.report([us(fee=1.5, settle_date="2026-06-17"), us(fee=0.5, tax=0.25, settle_date="2026-06-17")], single_fx=1000)
    assert rep["totals"]["us_fees_usd"] == 2.25 and rep["totals"]["us_total_usd"] == 600 - 2.25
    assert rep["totals"]["us_fees_krw"] == 2250 and rep["totals"]["us_total_krw"] == 597_750


def test_missing_rates_fall_back_and_are_flagged():
    r = one(us(buy_date="2026-03-09"), fx_on=rates({}), fallback_fx=1460)
    assert (r["fx_sell"], r["fx_buy"]) == (1460, 1460) and r["flags"] == ["settle_est", "fx_missing", "buy_fx_missing", "no_fee"]
    r = one(us(), fx_on=rates({"2026-06-17": 1500}))
    assert (r["fx_sell"], r["fx_buy"]) == (1500, 1500) and r["flags"] == ["settle_est", "buy_fx_same", "no_fee"]
    r = one(us(buy_date="2026-03-09"), fx_on=rates({"2026-06-17": 1500}))             # 매수 쪽만 없다 → 매도 환율로
    assert r["fx_buy"] == 1500 and "buy_fx_missing" in r["flags"] and "fx_missing" not in r["flags"]
    r = one(us(), fx_on=lambda day: 0.00068, fallback_fx=1460)                        # 뒤집힌 단위는 환율이 아니다
    assert r["fx_sell"] == 1460 and "fx_missing" in r["flags"]
    assert one(us(), fx_on=None, fallback_fx=1460)["fx_sell"] == 1460
    raises(ValueError, T.report, [us()], fx_on=rates({}), fallback_fx=None)           # 대신 쓸 환율도 없으면 지어내지 않는다
    raises(ValueError, T.report, [us()], single_fx=3)
    r = one(us(buy_date="2026-03-09"), single_fx=1400)                                # 환율 하나 모드: 줄마다 환율 표시는 하지 않는다
    assert (r["fx_sell"], r["fx_buy"], r["gain_krw"], r["flags"]) == (1400, 1400, 420_000, ["settle_est", "no_fee"])
    assert one(us(buy=None), single_fx=1000)["flags"] == ["settle_est", "no_fee", "no_cost"]

    rep = T.report([us(buy_date="2026-03-09"), us("2026-07-01"), us("2026-08-03", fee=1, settle_date="2026-08-05", buy_fx=1390)],
                   fx_on=rates({"2026-06-17": 1500, "2026-08-05": 1480}), fallback_fx=1460)
    assert {a["code"]: a["count"] for a in rep["approx"]} == {"settle_est": 2, "fx_missing": 1, "buy_fx_same": 1, "buy_fx_missing": 1, "no_fee": 2}
    assert rep["totals"]["n_approx"] == 2 and all(a["label"] and a["why"] for a in rep["approx"])
    assert len(rep["notes"]) == 2 and rep["disclaimer"] == T.DISCLAIMER
    assert "환율 하나(1,400원)" in T.report([us()], single_fx=1400)["notes"][0]


# ---------------------------------------------------------------- 귀속 연도·합계
def test_year_is_decided_by_settlement():
    trades = [us("2025-12-31"), us("2026-12-29"), us("2026-12-30"), us("2026-12-28", settle_date="2027-01-04"),
              us("2026-12-31", settle_date="2026-12-31"), kr("2026-12-29")]
    rep = T.report(trades, 2026, single_fx=1000)
    assert [(r["date"], r["settle_date"]) for r in rep["rows"]] == [("2025-12-31", "2026-01-05"), ("2026-12-29", "2026-12-31"), ("2026-12-31", "2026-12-31")]
    nxt = T.report(trades, 2027, single_fx=1000)
    assert [(r["date"], r["market"]) for r in nxt["rows"]] == [("2026-12-28", "US"), ("2026-12-29", "KR"), ("2026-12-30", "US")]
    assert rep["years"] == [2027, 2026] and T.report(trades, single_fx=1000)["year"] == 2027       # 기본은 가장 최근 귀속 연도
    assert T.report([], single_fx=1000, today=d("2026-12-22"))["year"] == 2026
    empty = T.report([], single_fx=1000)
    assert empty["year"] is None and empty["rows"] == [] and empty["deadline"] is None
    bad = T.report([us("언젠가"), {"date": "2026-06-15", "market": "JP"}, "메모", us()], 2026, single_fx=1000)
    assert len(bad["rows"]) == 1 and bad["skipped"] == 3 and "3건" in bad["notes"][-1]
    old = T.report([us("2025-06-16")], single_fx=1000)                  # 휴장일 표(2026~) 밖의 추정은 알린다
    assert any("휴장일 표" in n for n in old["notes"]) and not any("휴장일 표" in n for n in rep["notes"])


def test_exemption_boundary_and_no_carry_over():
    t = lambda *gains: T.report([us(buy=1000, sell=1000 + g / 10, settle_date="2026-06-17") for g in gains], 2026, single_fx=1000)["totals"]     # noqa: E731
    at = t(2500)
    assert (at["us_total_krw"], at["taxable_krw"], at["est_tax_krw"], at["exemption_left_krw"]) == (2_500_000, 0, 0, 0)
    over = t(3000)
    assert over["taxable_krw"] == 500_000 and abs(over["est_tax_krw"] - 110_000) < 1e-6 and over["exemption_left_krw"] == -500_000
    net = t(4000, -3000)                                                # 같은 해의 손실은 이익에서 뺀다
    assert net["us_total_krw"] == 1_000_000 and net["taxable_krw"] == 0 and net["exemption_left_krw"] == 1_500_000
    loss = t(-800)                                                      # 손실이면 그만큼 여유가 늘어난다
    assert loss["taxable_krw"] == 0 and loss["exemption_left_krw"] == 3_300_000
    carried = T.report([us(sell=0, settle_date="2025-06-17"), us(sell=400, settle_date="2026-06-17")], 2026, single_fx=1000)["totals"]
    assert carried["us_total_krw"] == 3_000_000 and carried["taxable_krw"] == 500_000        # 작년 손실은 넘어오지 않는다
    assert "남았습니다" in T.tax_line(at) and "예상 세금 110,000원" in T.tax_line(over)


def test_korean_stocks_are_shown_but_not_taxed():
    rep = T.report([us(sell=110, fee=0), kr(qty=1000, buy=10_000, sell=20_000, fee=0, tax=36_000)], 2026, single_fx=1000)
    t = rep["totals"]
    assert t["kr_total_krw"] == 10_000_000 - 36_000 and t["us_total_krw"] == 100_000 and t["realized_krw"] == 10_064_000
    assert t["taxable_krw"] == 0 and t["exemption_left_krw"] == 2_400_000 and (t["n_us"], t["n_kr"], t["kr_fees_krw"]) == (1, 1, 36_000)
    assert [(s["market"], s["taxable_krw"], s["all_krw"]) for s in rep["series"]] == [("US", 100_000, 100_000), ("KR", 100_000, 10_064_000)]


def test_cumulative_series_follows_settlement_order():
    rep = T.report([us("2026-08-03", sell=90), us("2026-03-02", sell=150), us("2026-05-04", sell=120)], 2026, single_fx=1000)
    assert [(s["date"], s["gain_krw"], s["taxable_krw"]) for s in rep["series"]] == [
        ("2026-03-04", 500_000, 500_000), ("2026-05-06", 200_000, 700_000), ("2026-08-05", -100_000, 600_000)]


def test_old_summary_call_still_works():
    s = L._summary([us("2026-07-21", buy=10, sell=15), us("2026-08-03", buy=20, sell=15), us("2025-12-01", qty=100, buy=1, sell=9),
                    kr("2026-08-05")], fx=1000.0, year=2026)
    assert len(s["rows"]) == 3 and abs(s["us_total_usd"]) < 1e-9 and s["kr_total_krw"] == 10_000
    assert s["taxable_krw"] == 0 and s["exemption_left_krw"] == L.EXEMPTION_KRW == 2_500_000 and L.TAX_RATE == 0.22


# ---------------------------------------------------------------- 연말 마감·알림
def test_year_end_deadline():
    dl = T.year_end_deadline(2026)
    assert (dl["date"], dl["settle_date"]) == ("2026-12-29", "2026-12-31")              # 보도된 증권사 마감(12/30 오전 체결분)과 같다
    assert dl["label"] == "미국 12/29(화) 장" and "12/29(화) 밤 ~ 12/30(수) 아침" in dl["window"]
    assert dl["last_days"] == ["2026-12-22", "2026-12-23", "2026-12-24", "2026-12-28", "2026-12-29"] and dl["days_left"] is None
    left = lambda s: (T.year_end_deadline(2026, d(s))["days_left"], T.year_end_deadline(2026, d(s))["passed"])     # noqa: E731
    assert left("2026-12-22") == (5, False) and left("2026-12-25") == (2, False) and left("2026-12-29") == (1, False)
    assert left("2026-12-30") == (0, True)
    assert T.year_end_deadline(2027)["date"] == "2027-12-29" and T.year_end_deadline(2028)["date"] == "2028-12-27"


def test_notice_window():
    due = [day for day in range(1, 32) if T.notice_due(date(2026, 12, day))]
    assert due == [7, 14, 21, 22, 23, 24, 25, 26, 27, 28, 29], due       # 월요일마다, 마지막 미국 거래일 5일은 매일, 마감 뒤에는 없음
    assert not T.notice_due(d("2026-11-30")) and not T.notice_due(d("2027-01-04"))
    rep = T.report([us(sell=110, fee=1, settle_date="2026-06-17", buy_fx=1380), kr()], 2026, fx_on=rates({"2026-06-17": 1400}), fallback_fx=1460)
    assert T.december_notice(rep, d("2026-12-08")) is None and T.december_notice(rep, d("2026-12-30")) is None
    assert T.december_notice(T.report([us()], 2025, single_fx=1000), d("2026-12-21")) is None      # 올해 보고서가 아니다
    text = T.december_notice(rep, d("2026-12-21"))
    gain = 1100 * 1400 - 1000 * 1380 - 1400
    assert f"올해 실현 손익(해외): +{gain:,}원 (+$99.00, 매도 1건)" in text, text
    assert f"공제 250만원까지 {2_500_000 - gain:,}원 남았습니다" in text and "국내 +10,000원은 세금 계산에서 뺍니다" in text
    assert "올해 귀속 마감(추정): 미국 12/29(화) 장" in text and "남은 미국 거래일 6일" in text
    assert "손실은 내년으로 넘어가지 않습니다" in text and "근사로 계산한 매도 1건" in text and T.DISCLAIMER in text
    last = T.december_notice(T.report([us(sell=400, settle_date="2026-06-17")], 2026, single_fx=1000), d("2026-12-29"))
    assert "오늘 밤 장이 마지막입니다" in last and "넘은 500,000원의 22% = 예상 세금 110,000원" in last and "국내" not in last


class Sender:
    def __init__(self, ok=True):
        self.sent, self.ok = [], ok

    def __call__(self, text):
        self.sent.append(text)
        return self.ok


def _notify(path, day, send, *more):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = L.main(["--notify", "--ledger", str(path), "--fx", "1400", *more], today=d(day), send=send)
    return code, out.getvalue()


def test_notify_goes_out_at_most_once_a_day():
    with tempfile.TemporaryDirectory() as tmp:
        path, send = Path(tmp) / "realized_ledger.json", Sender()
        path.write_text(json.dumps({"trades": [us(sell=110, settle_date="2026-06-17")]}), encoding="utf-8")
        assert _notify(path, "2026-12-08", send)[0] == 0 and send.sent == []            # 보내는 날이 아니다
        code, said = _notify(path, "2026-12-21", send)
        assert code == 0 and len(send.sent) == 1 and "보냈습니다" in said and "+140,000원" in send.sent[0]
        code, said = _notify(path, "2026-12-21", send)
        assert code == 0 and len(send.sent) == 1 and "이미 보냈습니다" in said          # 같은 날 다시 돌아도 한 번
        assert json.loads((Path(tmp) / L.NOTICE_STATE).read_text(encoding="utf-8")) == {"sent": "2026-12-21"}
        assert _notify(path, "2026-12-22", send)[0] == 0 and len(send.sent) == 2         # 다음 날은 다시
        assert sorted(p.name for p in Path(tmp).iterdir()) == [path.name, L.NOTICE_STATE]


def test_notify_never_fails_the_nightly_job():
    with tempfile.TemporaryDirectory() as tmp:
        path, down = Path(tmp) / "realized_ledger.json", Sender(ok=False)
        code, said = _notify(path, "2026-12-22", down)                                   # 원장이 아직 없어도 마감은 알린다
        assert code == 0 and len(down.sent) == 1 and "매도 0건" in down.sent[0] and "보내지 못했습니다" in said
        assert not (Path(tmp) / L.NOTICE_STATE).exists()                                 # 못 보냈으면 '보냄'으로 적지 않는다
        assert _notify(path, "2026-12-22", down)[0] == 0 and len(down.sent) == 2         # → 다음 실행이 다시 보낸다
        path.write_text("{", encoding="utf-8")                                           # 깨진 원장
        send = Sender()
        code, said = _notify(path, "2026-12-22", send)
        assert code == 0 and send.sent == [] and "만들지 못했습니다" in said

        def boom(text):
            raise RuntimeError("https://api.example/botTOKEN-SHOULD-NOT-PRINT")

        path.write_text(json.dumps({"trades": []}), encoding="utf-8")
        code, said = _notify(path, "2026-12-22", boom)
        assert code == 0 and "TOKEN" not in said and "RuntimeError" in said
        assert _notify(path, "2026-12-22", send, "--year", "2025")[0] == 0 and "2026년 귀속" in send.sent[0]       # 알림은 언제나 올해


# ---------------------------------------------------------------- 환율 이력
def test_rate_of_a_day_is_the_last_close_before_it():
    h = FX.History([(d("2026-12-23"), 1438.0), (d("2026-12-24"), 1440.0), (d("2026-12-28"), 1450.0), (d("2026-12-29"), 1455.0),
                    (d("2026-12-22"), 0.00069), (d("2026-12-21"), None)], asof=d("2026-12-29"))
    assert h.on(d("2026-12-24")) == 1438.0          # 그날의 종가는 아직 모른다 → 전날 종가
    assert h.on(d("2026-12-28")) == 1440.0          # 월요일은 지난 거래일 종가(주말·휴일 건너뜀)
    assert h.on(d("2026-12-29")) == 1450.0 and h.latest == 1455.0
    assert h.on(d("2026-12-30")) is None            # 아직 오지 않은 날의 환율은 없다
    assert h.on(d("2026-12-23")) is None            # 단위가 틀리거나 빈 종가는 버린다 → 앞선 종가가 없다
    assert FX.History([(d("2026-12-01"), 1400.0)]).on(d("2026-12-20")) is None           # 너무 오래된 종가는 그날의 환율이 아니다
    assert FX.History().on(d("2026-12-20")) is None and FX.History().latest is None
    typed = FX.History([(d("2026-12-28"), 1450.0)], {d("2026-12-29"): 1449.5, d("2026-12-31"): 1452.0}, asof=d("2026-12-29"))
    assert typed.on(d("2026-12-29")) == 1449.5 and typed.on(d("2026-12-31")) == 1452.0   # 사용자가 적은 고시 환율이 이긴다


def test_rate_file_and_market_data_never_raise():
    with tempfile.TemporaryDirectory() as tmp:
        f = Path(tmp) / FX.FX_FILE
        assert FX.read_overrides(f) == {}
        f.write_text("{", encoding="utf-8")
        assert FX.read_overrides(f) == {}
        f.write_text(json.dumps({"2026-12-30": 1449.5, "2026-12-31": "1452", "12월 29일": 1450, "2026-12-28": 14.5, "2026-12-24": None}), encoding="utf-8")
        assert FX.read_overrides(f) == {d("2026-12-30"): 1449.5, d("2026-12-31"): 1452.0}
        h = FX.history(tmp, closes=[(d("2026-12-28"), 1450.0)], asof=d("2026-12-29"))
        assert h.on(d("2026-12-30")) == 1449.5 and h.on(d("2026-12-29")) == 1450.0
        raises(AssertionError, FX.history, tmp)                                          # closes를 주지 않으면 시장 환율을 읽는다(시험에서는 막아 둠)

    import pandas as pd

    def frame(first, n):
        days = pd.date_range(first, periods=n, freq="B")
        return pd.DataFrame({"close": [1400.0 + i for i in range(n)]}, index=days)

    calls = []

    def get(market, ticker, years=5, max_age_days=1.0, use_cache=True):
        calls.append(use_cache)
        return frame("2024-01-02", 700) if not use_cache else frame("2026-06-01", 100)   # 캐시에는 최근 몇 달뿐

    out = REAL_CLOSES(3, get=get, today=d("2026-12-29"))
    assert calls == [True, False] and out[0] == (d("2024-01-02"), 1400.0) and len(out) == 700       # 모자라면 한 번 전체를 받는다
    calls.clear()
    assert len(REAL_CLOSES(3, get=lambda *a, **k: (calls.append(1), frame("2024-01-02", 700))[1], today=d("2026-12-29"))) == 700 and calls == [1]
    assert REAL_CLOSES(3, get=lambda *a, **k: None) == []

    def broken(*a, **k):
        raise OSError("연결 안 됨")

    assert REAL_CLOSES(3, get=broken) == []
    assert FX.sane(1460) == 1460.0 and FX.sane("1460.5") == 1460.5 and all(FX.sane(v) is None for v in (0, 499, 5000, None, True, "x", float("nan")))


# ---------------------------------------------------------------- decide.py 청산 → 원장
DECISIONS = "\n".join([
    "# D", "", "## 📌 포지션 (보유·청산)", "",
    "| 날짜 | 티커 | 액션 | 진입가 | 손절 | 수량 | 비중% | 논거 (점수) | 상태 | 청산가/수익률 |",
    "|---|---|---|---|---|---|---|---|---|---|",
    "| 2026-08-17 | EXMP | 매수 | 20.00 | 18.00 | 50 | 10% | 실계좌 | 보유 | — |",
    "| 2026-08-18 | EXPP | 매수 | 31.00 | 28.00 | 20 | 5% | 연습 | 보유(페이퍼) | — |",
    "| 2026-07-20 | 999010 | 매수 | 9,720 | 7,900 | 55 | 5% | 국내 | 보유 | — |",
    "| 2026-08-19 | EXNQ | 매수 | 12.00 | 10.50 | 30 | 4% | 장부에 없음 | 보유 | — |",
    "| 2026-08-20 | EXQT | 매수 | 40.00 | 36.00 | 9 | 4% | 1차 | 보유 | — |",
    "| 2026-08-27 | EXQT | 추가매수 | 44.00 | 38.00 | 3 | 2% | 2차 | 보유 | — |",
    "| 2026-08-21 | EXDU | 매수 | 15.00 | 13.00 | 10 | 3% | 엔진이 이미 팖 | 보유 | — |",
    "", "## 🗒 결정 로그 (관망·보류 포함, append-only, 최신 위)", "> note", "", "- [2026-08-01] 옛 기록", ""])
BOOK = {"_note": "예시", "holdings": [
    {"ticker": "EXMP", "market": "US", "name": "예시모터스", "shares": 50, "cost": 19.85, "buy_date": "2026-08-17", "stop": 18.0},
    {"ticker": "999010", "market": "KR", "name": "가상바이오", "shares": 55, "cost": 9700}], "watch": []}


class Journal:
    """임시 폴더의 DECISIONS·장부·원장. decide.py가 실제 일지나 장부를 보지 않게 경로를 바꿔 끼운다."""

    def __enter__(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.cfg = load_config({"TRADING_DATA_DIR": str(self.dir)}, ROOT)
        (self.dir / "DECISIONS.md").write_text(DECISIONS, encoding="utf-8")
        self.cfg.book_path.write_text(json.dumps(BOOK, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        self._old = (D.DECISIONS, D.JSONL, D._trading_cfg, D.ps.PORTFOLIO)
        D.DECISIONS, D.JSONL, D._trading_cfg, D.ps.PORTFOLIO = self.dir / "DECISIONS.md", self.dir / "decisions.jsonl", lambda: self.cfg, self.dir / "portfolio.json"
        return self

    def __exit__(self, *exc):
        D.DECISIONS, D.JSONL, D._trading_cfg, D.ps.PORTFOLIO = self._old
        self._tmp.cleanup()

    def close(self, ticker, px, *more):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = D.main(["--ticker", ticker, "--action", "청산", "--exit", str(px), "--date", "2026-09-10", *more])
        return code, out.getvalue()

    def ledger(self):
        return json.loads(self.cfg.ledger_path.read_text(encoding="utf-8"))["trades"] if self.cfg.ledger_path.exists() else None

    def status(self, ticker):
        return [ln.split("|")[9].strip() for ln in D.DECISIONS.read_text(encoding="utf-8").splitlines() if f"| {ticker} |" in ln]


def test_real_exit_is_written_to_the_ledger():
    with Journal() as j:
        before = j.cfg.book_path.read_bytes()
        code, said = j.close("EXMP", 17.5)
        t, = j.ledger()
        assert code == 0 and j.status("EXMP") == ["청산"] and "실현손익 원장에 기록: EXMP 50주" in said, said
        assert {k: v for k, v in t.items() if k != "note"} == {"date": "2026-09-10", "ticker": "EXMP", "name": "예시모터스", "market": "US",
                                                               "qty": 50, "buy": 19.85, "sell": 17.5, "buy_date": "2026-08-17"}       # 수량·평단은 보유 장부에서
        assert t["note"].startswith("수동 청산 기록 #") and "보유 장부 평단" in said
        assert j.cfg.book_path.read_bytes() == before                                   # 장부는 읽기만 한다
        code, said = j.close("999010", 10_400, "--fee", "37", "--settle-date", "2026-09-14")
        k = j.ledger()[1]
        assert (k["market"], k["qty"], k["buy"], k["sell"], k["fee"], k["settle_date"]) == ("KR", 55, 9700, 10_400, 37, "2026-09-14") and "buy_date" not in k
        rep = T.report(j.ledger(), 2026, single_fx=1400)                                # 적은 줄을 세금 계산이 그대로 읽는다
        assert abs(rep["totals"]["us_total_usd"] - (17.5 - 19.85) * 50) < 1e-9 and rep["totals"]["kr_total_krw"] == 700 * 55 - 37


def test_paper_exit_and_dry_run_never_touch_the_ledger():
    with Journal() as j:
        code, said = j.close("EXPP", 27.0)
        assert code == 0 and j.status("EXPP") == ["청산(페이퍼)"] and j.ledger() is None and "원장" not in said
        text, log = D.DECISIONS.read_text(encoding="utf-8"), D.JSONL.read_text(encoding="utf-8")
        code, said = j.close("EXMP", 17.5, "--dry-run")
        assert code == 0 and j.ledger() is None and D.DECISIONS.read_text(encoding="utf-8") == text and D.JSONL.read_text(encoding="utf-8") == log
        assert "실현손익 원장에 적을 줄: EXMP 50주" in said and "dry-run" in said and j.status("EXMP") == ["보유"]
        assert sorted(p.name for p in j.dir.iterdir()) == ["DECISIONS.md", "decisions.jsonl", "holdings.json"]       # 잠금 파일도 생기지 않는다
        res = D.close_position("EXMP", 17.5, date_str="2026-09-10", only_paper=True)                               # monitor의 자동 청산(페이퍼만)
        assert res is None and j.ledger() is None


def test_unknown_quantity_is_said_not_guessed():
    with Journal() as j:
        code, said = j.close("EXNQ", 11.0, "--dry-run")
        assert "수량을 알 수 없어 적지 않습니다" in said and "--qty" in said
        code, said = j.close("EXNQ", 11.0)                                              # 포지션 표의 30주를 가져다 쓰지 않는다
        assert code == 0 and j.status("EXNQ") == ["청산"] and j.ledger() is None and "수량을 알 수 없어 적지 않았습니다" in said, said
        code, said = j.close("EXQT", 46.0, "--qty", "12")                               # 수량을 알려 주면: 원가는 포지션 표(수량 가중)
        t, = j.ledger()
        assert (t["qty"], t["buy"], t["sell"], t["name"]) == (12, 41.0, 46.0, "EXQT") and "포지션 표 진입가" in said and "buy_date" not in t
        assert j.close("EXMP", 17.5, "--qty", "0")[0] == 1 and j.close("EXMP", 17.5, "--settle-date", "9월 14일")[0] == 1
        assert j.status("EXMP") == ["보유"] and len(j.ledger()) == 1                    # 잘못된 입력이면 아무것도 하지 않는다


def test_exit_already_written_by_the_engine_is_not_written_twice():
    with Journal() as j:
        auto = {"date": "2026-09-09", "ticker": "EXDU", "name": "예시듀얼", "market": "US", "qty": 10, "buy": 15.0, "sell": 12.9,
                "fee": 0.13, "tax": 0.01, "settle_date": "2026-09-11", "note": "손절 자동 체결 #0123456789"}
        j.cfg.ledger_path.write_text(json.dumps({"trades": [auto]}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        code, said = j.close("EXDU", 12.9, "--qty", "10")                               # 한국 날짜로는 다음 날 기록했다
        assert code == 0 and j.ledger() == [auto] and "이미 1건 있어 다시 적지 않았습니다" in said, said
        code, said = j.close("EXMP", 17.5)                                              # 장부에 아직 있는 종목은 그대로 적는다
        assert len(j.ledger()) == 2 and "실현손익 원장에 기록" in said
        res = {"rows": [{"paper": False, "entry": 20.0, "shares": 50}]}
        again = D.ledger_exit("EXMP", 17.5, res, "2026-09-10", cfg=j.cfg)               # 같은 기록은 꼬리표로 걸러진다
        assert "같은 기록이 이미 있어" in again and len(j.ledger()) == 2
        j.cfg.ledger_path.write_text("{", encoding="utf-8")                             # 깨진 원장은 덮어쓰지 않는다
        assert "적지 못했습니다" in D.ledger_exit("EXMP", 18.0, res, "2026-09-11", cfg=j.cfg) and j.cfg.ledger_path.read_text(encoding="utf-8") == "{"


# ---------------------------------------------------------------- ledger.py CLI
SAMPLE = {"trades": [
    us("2026-03-02", sell=150, fee=1.5, tax=0.03, settle_date="2026-03-04", buy_date="2025-11-03"),
    us("2026-05-04", sell=92, fee=0.92, tax=0.02, settle_date="2026-05-06", buy_fx=1395.0),
    us("2026-08-03", sell=121),
    kr("2026-08-05", fee=0, tax=36, settle_date="2026-08-07"),
    us("2025-06-16", sell=140)]}


def _cli(*args):
    env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8", "TELEGRAM_BOT_TOKEN": "", "TELEGRAM_CHAT_ID": ""}
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "ledger.py"), *args], capture_output=True, text=True, encoding="utf-8",
                       env=env, timeout=120)
    return r.returncode, r.stdout + r.stderr


def test_ledger_cli_smoke():
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "realized_ledger.json"
        code, out = _cli("--ledger", str(path), "--fx", "1400")
        assert code == 0 and "원장이 없습니다" in out, out
        path.write_text(json.dumps(SAMPLE, ensure_ascii=False, indent=2), encoding="utf-8")
        code, out = _cli("--ledger", str(path), "--fx", "1400", "--year", "2026")
        usd = 500 - 1.53 - 80 - 0.94 + 210
        assert code == 0 and "2026년 귀속" in out and f"해외(US) 합계: +${usd:,.2f} → +{round(usd * 1400):,}원" in out, out
        assert "국내(KR) 실현: +9,964원" in out and "환율 하나(1,400원)" in out and "결제일 추정 1건" in out and "수수료 기록 없음 1건" in out
        assert "다른 해의 기록: 2025" in out and T.DISCLAIMER in out and "Traceback" not in out
        assert _cli("--ledger", str(path), "--fx", "14")[0] == 1
        path.write_text("{", encoding="utf-8")
        code, out = _cli("--ledger", str(path), "--fx", "1400")
        assert code == 1 and "원장을 읽을 수 없습니다" in out and "Traceback" not in out


def test_ledger_report_with_per_trade_rates():
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "realized_ledger.json"
        path.write_text(json.dumps(SAMPLE, ensure_ascii=False), encoding="utf-8")
        (Path(tmp) / FX.FX_FILE).write_text(json.dumps({"2026-03-04": 1466.0}), encoding="utf-8")        # 사용자가 적은 고시 환율
        hist = FX.history(tmp, closes=[(d("2025-11-04"), 1432.0), (d("2026-03-03"), 1470.0), (d("2026-05-05"), 1380.0)], asof=d("2026-12-22"))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = L.main(["--ledger", str(path)], today=d("2026-12-22"), rates=hist)
        said = out.getvalue()
        assert code == 0 and "1,466.0/1,432.0" in said and "1,380.0/1,395.0" in said, said      # 매도는 결제일 환율, 원가는 매수 결제일 환율(또는 buy_fx)
        assert "환율 없음 1건" in said and "매수 환율 모름 1건" in said and "2026-08-05*" in said        # 8/3 매도: 결제일 추정, 환율 못 구함
        assert "2026년 귀속 마감(추정): 미국 12/29(화) 장" in said and "남은 미국 거래일 5일" in said
        rep = L._report(path, 2026, d("2026-12-22"), hist)
        assert rep["rows"][2]["fx_sell"] == 1380.0 and rep["rows"][2]["flags"] == ["settle_est", "fx_missing", "buy_fx_same", "no_fee"]     # 대신 쓴 환율 = 가장 최근 종가


if __name__ == "__main__":
    run(globals(), "세금 원장")
