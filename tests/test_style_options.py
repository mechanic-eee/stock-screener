"""월가 지표 옵션 15개·투자 스타일 회귀 테스트 — 계산식, 한국/미국 연환산, 옛 스냅샷, 스타일과 체크박스 연동.

네트워크 없음(부르면 실패한다). python tests/test_style_options.py
"""
from __future__ import annotations

import datetime as dt
import os
import socket
import sys
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass
TMP = Path(tempfile.mkdtemp())
os.environ.update(SNAPSHOT_URL=str(TMP / "none" / "candidates.parquet"), TRADING_UI="", APP_PASSWORD="", HOSTED="1")

from screener import benchmark, engine, evidence, indicators, scoring, snapshot  # noqa: E402
from screener import fundamentals as F  # noqa: E402
from screener import valuation as V  # noqa: E402
from screener.data import cache, db  # noqa: E402
from screener.filters import base as fbase  # noqa: E402
from screener.models import FundamentalsBundle, TickerData, ValuationBundle  # noqa: E402

fbase.load_all()
NEW = ["roic", "cfo_assets", "interest_cover", "cash_runway", "earnings_yield", "psr", "cfo_yield", "rev_growth",
       "margin_trend", "rule40", "mom_12_1", "trend_template", "updown_vol", "beta", "max_ret"]
_real_connect = socket.create_connection


def _no_network(addr, *a, **k):
    assert addr and addr[0] in ("127.0.0.1", "localhost", "::1"), f"네트워크 호출: {addr}"
    return _real_connect(addr, *a, **k)


socket.create_connection = _no_network


def near(a, b, tol=1e-9):
    assert a is not None and abs(a - b) <= tol * max(1.0, abs(b)), (a, b)


def _px(close, volume=None, start="2024-06-03"):
    idx = pd.bdate_range(start, periods=len(close))
    c = pd.Series(np.asarray(close, float), index=idx)
    return pd.DataFrame({"open": c, "high": c * 1.01, "low": c * .99, "close": c, "volume": 1e6 if volume is None else volume})


# ------------------------------------------------------------------ 가격 지표
def test_price_formulas_by_hand():
    c = pd.Series(np.arange(1.0, 301.0))
    near(indicators.momentum_12_1(c), 279 / 48 - 1)                     # c[T-21]=279, c[T-252]=48
    assert indicators.momentum_12_1(c.iloc[:252]) is None
    x = [100.0] * 30 + [110.0, 99.0, 100.0]
    near(indicators.max_daily_gain(pd.Series(x)), 10.0)
    near(indicators.max_daily_gain(pd.Series([100, 200.0] + [200.0] * 21)), 0.0)          # 22일 전 급등은 창 밖
    close = pd.Series([10.0] + [11.0, 10.0] * 30)
    vol = pd.Series([0.0] + [300.0, 100.0] * 30)
    near(indicators.up_down_volume(close, vol), 3.0)                    # 50일 = 오른 날 25 x 300 / 내린 날 25 x 100
    assert indicators.up_down_volume(pd.Series(np.arange(1.0, 80)), pd.Series([1.0] * 79)) is None   # 내린 날이 없다

    rng = np.random.default_rng(1)
    idx = pd.bdate_range("2025-01-01", periods=300)
    m = rng.normal(0, .01, 299)
    bench = pd.Series(np.r_[100, 100 * np.exp(np.cumsum(m))], index=idx)
    stock = pd.Series(np.r_[50, 50 * np.exp(np.cumsum(1.7 * m))], index=idx)
    near(indicators.beta(stock, bench), 1.7, 1e-9)
    near(indicators.beta(stock.drop(idx[[280, 290]]), bench), 1.7, 1e-9)           # 거래정지일이 빠져도 같은 날짜끼리 맞춘다
    assert indicators.beta(stock.iloc[:150], bench) is None

    up = pd.Series(np.linspace(50, 100, 300), index=idx)
    flat = pd.Series(100.0, index=idx)
    assert indicators.trend_template(up, flat) == (8, 8) and indicators.trend_template(up, None) == (7, 7)
    assert indicators.trend_template(up.iloc[::-1].set_axis(idx), flat)[0] == 0                       # 꾸준한 하락
    near(fbase.get("trend_template").apply(_data(_px(np.linspace(50, 100, 300))), {}).score, 100.0)


def test_atr_is_unchanged():
    rng = np.random.default_rng(2)
    f = _px(100 * np.cumprod(1 + rng.normal(0, .03, 400)))
    f.iloc[7, 1] = np.nan                                                # 고가 결측이 섞여도
    h, l, pc = f["high"], f["low"], f["close"].shift(1)
    tr = pd.concat([(h - l).abs(), (h - pc).abs(), (l - pc).abs()], axis=1).max(axis=1)
    old = tr.ewm(alpha=1 / 14, adjust=False).mean()
    assert indicators.atr(f["high"], f["low"], f["close"]).equals(old)   # 예전 식과 비트까지 같다


def _data(prices, market="US", fund=None, val=None, ticker="SYN"):
    benchmark.prime({market: pd.Series(100.0, index=prices.index)})
    return TickerData(ticker=ticker, market=market, name=ticker, prices=prices, fundamentals=fund, valuation=val)


# ------------------------------------------------------------------ 재무 지표
def _q(period, **k):
    row = {"revenue": 100.0, "op_income": 10.0, "net_income": 6.0, "op_cash_flow": 8.0, "interest_expense": 2.0, "cash": 60.0,
           "total_debt": 100.0, "borrowings": 100.0, "total_equity": 300.0, "total_assets": 500.0, "current_assets": 200.0,
           "current_liabilities": 90.0, "retained_earnings": 50.0, "currency": "USD", "lines_at": "2026-12-23"}
    return {**row, "period": period, **k}


US4 = ["2026-09-30", "2026-06-30", "2026-03-31", "2025-12-31", "2025-09-30"]


def test_us_uses_the_last_four_quarters():
    b = F._signals_from_rows([_q(p, op_income=v) for p, v in zip(US4, (10, 20, 30, 40, 5))], "US")
    near(b.interest_cover, 100 / 8)                                       # 영업이익 100 / 이자 2x4
    near(b.roic, 100 / (300 + 100))
    near(b.cfo_assets, 32 / 500)
    near(b.op_margin_chg, 10 / 100 - 5 / 100)                             # 1년 전 같은 분기와 비교
    assert b.runway_months is None
    burn = F._signals_from_rows([_q(p, op_cash_flow=-15.0) for p in US4], "US")
    near(burn.runway_months, 60 / (60 / 12))
    three = F._signals_from_rows([_q(p, op_income=v) for p, v in zip(US4[:3], (10, 20, 30))], "US")
    near(three.interest_cover, 80 / 8)                                    # 3분기 합 60 → 4/3배
    half = F._signals_from_rows([_q("2026-06-30"), _q("2025-12-31"), _q("2025-06-30")], "US")
    assert half.roic is None and half.interest_cover is None              # 반기 보고 회사: 틀린 연환산 대신 비운다
    bank = F._signals_from_rows([_q(p, current_assets=None) for p in US4], "US")
    assert bank.roic is None and bank.interest_cover is None and bank.cfo_assets is not None
    none = F._signals_from_rows([_q(p, interest_expense=None) for p in US4], "US")
    assert none.interest_cover is None and none.roic is not None


def _line(sj, name, thstrm, add=None, id_="-표준계정코드 미사용-"):
    return {"account_id": id_, "account": name, "sj": sj, "thstrm": thstrm, "frmtrm": None, "add": add, "currency": "KRW"}


def _report(scale=1.0):
    k = scale
    return [_line("IS", "매출액", 100 * k, 270 * k), _line("IS", "매출총이익", 40 * k, 111 * k), _line("IS", "영업이익", 10 * k, 24 * k),
            _line("IS", "당기순이익", 6 * k, 15 * k), _line("CF", "영업활동현금흐름", 18 * k), _line("CF", "이자의 지급", 3 * k),
            _line("CF", "이자수취", 9 * k), _line("BS", "자산총계", 500), _line("BS", "부채총계", 260), _line("BS", "자본총계", 240),
            _line("BS", "유동자산", 200), _line("BS", "유동부채", 90), _line("BS", "이익잉여금", 50), _line("BS", "현금및현금성자산", 20,
                                                                                              id_="ifrs-full_CashAndCashEquivalents"),
            _line("BS", "단기금융상품", 16, id_="ifrs-full_ShorttermDepositsNotClassifiedAsCashEquivalents"),
            _line("BS", "차입금 및 사채", 60), _line("BS", "단기차입금", 25), _line("BS", "사채", 35),           # 소계 + 구성 항목
            _line("BS", "사채할인발행차금", 4), _line("BS", "유동 리스부채", 5), _line("BS", "예수부채", 70)]


def test_kr_quarter_uses_year_to_date():
    now, before = F._row_from_report(_report(), 2026, "11014"), F._row_from_report(_report(.8), 2025, "11014")
    assert (now["revenue"], now["revenue_ytd"], now["op_income_ytd"], now["gross_profit_ytd"], now["net_income_ytd"]) == (100, 270, 24, 111, 15)
    assert (now["interest_expense"], now["cash"], now["borrowings"], now["currency"]) == (3, 36, 65, "KRW")  # 소계는 한 번만, 부채총계 아님
    b = F._signals_from_rows([now, before], "KR")
    near(b.interest_cover, 24 / 3)                                        # 누적 ÷ 누적
    near(b.roic, 24 * 12 / 9 / (240 + 65))
    near(b.cfo_assets, 18 * 12 / 9 / 500)
    near(b.op_margin_chg, 0.0)
    near(b.gross_profitability, 111 * 12 / 9 / 500)                        # 기본 점수도 같은 연환산 (tests/test_annual_basis.py)
    fy = F._row_from_report([{**x, "add": None} for x in _report()], 2025, "11011")
    assert fy["revenue_ytd"] == 100 and fy["op_income_ytd"] == 10          # 사업보고서는 당기 금액이 곧 연간
    near(F._signals_from_rows([fy], "KR").roic, 10 / 305)
    blank = F._row_from_report([{**x, "add": None} for x in _report()], 2026, "11012")
    assert blank["op_income_ytd"] is None
    near(F._signals_from_rows([blank], "KR").roic, 10 * 4 / 305)           # 누적 열이 없으면 3개월치 x4
    # 차입금을 '금융부채'에 묶어 적는 회사: 이자가 찾은 차입금의 15%를 넘으면 그 줄을 더하고, 그래도 말이 안 되면 비운다
    hidden = [x for x in _report() if "차입" not in x["account"] and "사채" not in x["account"]]
    assert F._row_from_report([*hidden, _line("BS", "기타 비유동 금융부채", 95)], 2026, "11014")["borrowings"] == 100
    assert F._row_from_report(hidden, 2026, "11014")["borrowings"] is None and F._signals_from_rows([F._row_from_report(hidden, 2026, "11014")], "KR").roic is None
    own = [_line("CIS", "이자비용", 2, 7), *_report()]
    assert F._row_from_report(own, 2026, "11014")["interest_expense"] == 7    # 손익계산서 이자비용이 먼저, 누적 금액으로


class TempDb:
    """운영 DB를 건드리지 않는 임시 DB와 가짜 수집기."""

    def __enter__(self):
        self.path = Path(tempfile.mkdtemp()) / "t.db"
        self.saved = (db.get_connection, F._fetch_us, F._fetch_kr, V._fast_info_market_cap, V._us_valuation_info, F.date, F.time.sleep)
        gc, path, box = self.saved[0], self.path, self
        db.get_connection = lambda *a, **k: gc(path)
        self.calls, self.answer, self.today = [], [], dt.date(2026, 12, 23)

        class Day(dt.date):
            @classmethod
            def today(cls):
                return box.today

        def fetch(ticker):
            self.calls.append(ticker)
            if isinstance(self.answer, Exception):
                raise self.answer
            return self.answer
        F._fetch_us = F._fetch_kr = fetch
        F.date, F.time.sleep = Day, lambda s: None
        V._fast_info_market_cap = lambda t: None
        V._us_valuation_info = lambda t: ValuationBundle(available=False)
        F._primed.clear(), V._primed.clear()
        return self

    def __exit__(self, *e):
        (db.get_connection, F._fetch_us, F._fetch_kr, V._fast_info_market_cap, V._us_valuation_info, F.date, F.time.sleep) = self.saved

    def seed(self, ticker, rows, name="", cap=None, market="US"):
        c = db.get_connection()
        F._save(c, ticker, rows)
        c.execute("INSERT OR REPLACE INTO tickers (ticker, market, name, market_cap) VALUES (?,?,?,?)", (ticker, market, name or ticker, cap))
        c.commit(), c.close()


def test_price_based_ratios():
    with TempDb() as t:
        rows = [_q(p, op_income=v, shares=10.0) for p, v in zip(US4, (10, 20, 30, 40, 5))]
        t.seed("USD", rows, "Plain Inc. - Common Stock")
        v = V.get_valuation("US", "USD", last_price=20.0)                  # 시총 200
        near(v.earnings_yield, 100 / (200 + 100)), near(v.psr, 200 / 400), near(v.cfo_yield, 32 / 200), near(v.per, 200 / 24)
        t.seed("LATE", [{**rows[0], "shares": None}, *rows[1:]])
        near(V.get_valuation("US", "LATE", last_price=20.0).psr, .5)      # 최신 분기 주식수가 아직 없으면 직전 분기
        t.seed("SPL", rows)                                                # 9월 말 재무 뒤에 8:1 분할 → 주가는 새 단위, 주식수는 옛 단위
        cache.save_splits("SPL", pd.Series([0.0, 10.0, 8.0, 1.02], index=pd.to_datetime(["2026-10-01", "2025-01-02", "2026-11-20", "2026-12-01"])))
        v = V.get_valuation("US", "SPL", last_price=2.5)
        assert v.per is v.pbr is v.psr is None and v.roe is not None      # 여덟 배 싸 보이는 배수 대신 다음 보고서까지 비운다
        t.seed("OLDSPL", rows)
        cache.save_splits("OLDSPL", pd.Series([10.0, 1.02], index=pd.to_datetime(["2025-01-02", "2026-12-01"])))
        near(V.get_valuation("US", "OLDSPL", last_price=20.0).psr, .5)    # 보고서 이전 분할과 스핀오프 가격 조정(1.02)은 무관
        t.seed("SPL", [{**rows[0], "shares": 80.0}, *rows[1:]])
        near(V.get_valuation("US", "SPL", last_price=2.5).psr, .5)        # 보고서가 이미 새 주식수를 적었으면 그대로 쓴다
        t.seed("DKK", [{**r, "currency": "DKK"} for r in rows], "Foreign A/S Common Stock")
        t.seed("ADS8", rows, "Far Ltd American Depositary Shares each representing eight Ordinary share")
        for k in ("DKK", "ADS8"):                                          # 통화·주식 단위가 달라 배수는 비우고 ROE만 남긴다
            v = V.get_valuation("US", k, last_price=20.0)
            assert v.available and v.per is v.pbr is v.psr is v.earnings_yield is v.cfo_yield is None and v.roe is not None, (k, v)
        t.seed("ADS1", rows, "Near Ltd - American Depositary Shares, each representing one Class A Ordinary Share")
        near(V.get_valuation("US", "ADS1", last_price=20.0).psr, .5)
        t.seed("OLD", [{**r, "currency": None, "lines_at": None} for r in rows])
        t.today = next(d for d in (t.today + dt.timedelta(i) for i in range(9)) if not F._lines_due([{}], "OLD", d))
        v = V.get_valuation("US", "OLD", last_price=20.0)
        assert v.per is not None and v.psr is None and not t.calls         # 통화를 모르면 새 배수는 내지 않는다

        kr = F._row_from_report(_report(), 2026, "11014")
        for code in ("005930", "005935"):
            t.seed(code, [kr], cap=1000.0, market="KR")
        v = V.get_valuation("KR", "005930")
        near(v.earnings_yield, 32 / 1065), near(v.psr, 1000 / 360), near(v.cfo_yield, 24 / 1000)
        near(v.per, 1000 / 20), near(v.roe, 20 / 240)                      # 순이익도 누적 15 x 12/9 (3개월치 6이 아니라)
        v = V.get_valuation("KR", "005935")
        assert v.per is None and v.psr is None                             # 우선주 시총은 회사 시총이 아니다


def test_old_rows_are_refreshed_once():
    with TempDb() as t:
        old = [{**_q(p), "lines_at": None, "interest_expense": None, "currency": None} for p in US4]
        names = [f"TK{i:02d}" for i in range(30)]
        for tk in names:
            t.seed(tk, old)
        t.answer = [_q(p, interest_expense=None) for p in US4]             # 이자 항목이 없는 회사
        for i in range(8):                                                 # 여드레를 매일 돌려도
            t.today = dt.date(2026, 12, 23) + dt.timedelta(i)
            n = len(t.calls)
            for tk in names:
                assert F.get_fundamentals("US", tk).available
            assert (5 <= len(t.calls) - n <= 16) == (i < F.LINES_SPREAD_DAYS)      # 사흘에 고르게 나눠 받고 끝
        assert sorted(t.calls) == names                                    # 종목당 딱 한 번. 없는 항목을 매일 다시 묻지 않는다
        t.calls.clear()
        t.seed("GGG", old)
        t.answer = OSError("일시 장애")
        days = 0
        for i in range(6):
            t.today = dt.date(2026, 12, 23) + dt.timedelta(i)
            n = len(t.calls)
            b = F.get_fundamentals("US", "GGG")
            assert b.available and b.revenue_yoy is not None               # 실패해도 있던 재무는 그대로
            days += len(t.calls) > n
        assert days == 2                                                   # 매일이 아니라 사흘에 한 번만 다시 묻는다
        F.set_offline(True)
        try:
            t.calls.clear()
            for i in range(3):
                t.today = dt.date(2026, 12, 23) + dt.timedelta(i)
                assert F.get_fundamentals("US", "GGG").available
            assert not t.calls
        finally:
            F.set_offline(False)


# ------------------------------------------------------------------ 자료 없음·가중치·근거
def test_missing_data_is_neutral_and_weights_stay_zero():
    young = _data(_px(np.linspace(100, 40, 120)), fund=FundamentalsBundle(available=False), val=ValuationBundle(available=False))
    bare = _data(_px(np.linspace(100, 40, 120)))
    for k in NEW:
        assert fbase.get(k).weight == 0.0, k
        for d in (young, bare):
            if k in ("max_ret", "updown_vol") and d is young:
                continue
            out = fbase.get(k).apply(d, {"min_score": 99})
            assert (out.passed and not out.available and out.value is None) or k in ("max_ret", "updown_vol"), (k, out)
    full = _data(_px(np.r_[np.linspace(300, 90, 200), np.linspace(90, 110, 200)]),
                 fund=FundamentalsBundle(available=True, revenue_yoy=.1, op_margin=.2, roic=.2, cfo_assets=-.1, runway_months=6.0,
                                         interest_cover=5.0, op_margin_chg=.02),
                 val=ValuationBundle(available=True, earnings_yield=.1, psr=1.0, cfo_yield=.05))
    want = {"roic": 90, "cfo_assets": 0, "interest_cover": 72, "cash_runway": 15, "earnings_yield": 80, "psr": 75, "cfo_yield": 50,
            "rev_growth": 60, "margin_trend": 60, "rule40": 67.5}
    for k, s in want.items():
        near(fbase.get(k).apply(full, {}).score, s, 1e-6)
    roe_only = _data(_px(np.linspace(100, 40, 120)), val=ValuationBundle(available=True, roe=.5))
    assert not fbase.get("valuation").apply(roe_only, {}).available        # 외화 재무라 PER·PBR이 없는데 ROE만으로 '싸다'고 하지 않는다
    def odd(key, **fund):
        return fbase.get(key).apply(_data(_px(np.linspace(100, 40, 120)), fund=FundamentalsBundle(available=True, **fund)), {})
    assert not odd("rev_growth", revenue_yoy=-2.1).available                # 매출이 음수면(-100% 아래) 성장률이라는 것이 없다
    assert not odd("rule40", revenue_yoy=-2.1, op_margin=.5).available and odd("rev_growth", revenue_yoy=-.9).available
    for key, text, kw in (("margin_trend", "+100.0%p 이상", {"op_margin_chg": 660.0}), ("rule40", "-200 이하", {"revenue_yoy": .1, "op_margin": -900.0}),
                          ("interest_cover", "999배 이상", {"interest_cover": 7000.0}), ("cash_runway", "10년 넘게", {"cfo_assets": -.01, "runway_months": 5000.0})):
        assert text in odd(key, **kw).detail, (key, odd(key, **kw).detail)      # 매출·이자가 거의 없어 생기는 숫자는 그대로 보여 주지 않는다
    base = {"years": 5, "min_drop_pct": 50}
    a = engine.apply_filters([full], base, {"atr_risk": {}}, fetch_news=False)[0]
    b = engine.apply_filters([full], base, {"atr_risk": {}, **{k: {} for k in NEW}}, fetch_news=False)[0]
    assert a["점수"] == b["점수"]                                          # 스크립트 기본값(가중치 0)으로는 점수가 그대로
    c = engine.apply_filters([full], base, {"atr_risk": {}, "roic": {}}, weights={"roic": evidence.suggested_weight(fbase.get("roic"))},
                             fetch_news=False)[0]
    assert c["점수"] != a["점수"]                                          # 화면 권장 가중치로는 바뀐다


def test_evidence_tables_are_consistent():
    keys = [f.key for f in fbase.optional_filters()]
    listed = [f.key for _t, fs in evidence.look_groups() for f in fs]
    assert sorted(listed) == sorted(keys) and not any(t == "기타" for t, _ in evidence.look_groups())
    assert set(keys) - set(evidence.EVIDENCE) == {"news", "catalyst"}
    for f in fbase.optional_filters():
        assert (" ⭐ " in evidence.label(f)) == (f.key in evidence.CORE) and evidence.label(f).endswith(f.label)
        assert "한국" in evidence.explain(f) and "미국" in evidence.explain(f)
        w = evidence.suggested_weight(f)
        assert w == f.weight or (f.weight == 0 and w == 0.10), f.key
    useless = next(fs for t, fs in evidence.look_groups() if t == evidence.USELESS_GROUP)
    for f in useless:                                                      # 두 시장 모두 효과 없음인 것만, 0은 0으로
        assert all(evidence.GRADES[r[0]][1] == "효과 없음" for r in evidence.EVIDENCE[f.key]) and evidence.suggested_weight(f) == f.weight
    for f in fbase.optional_filters():
        if f not in useless and f.key in evidence.EVIDENCE:
            assert any(evidence.GRADES[r[0]][1] != "효과 없음" for r in evidence.EVIDENCE[f.key]), f.key
    d = evidence.STYLES[0]
    assert d.name == evidence.DEFAULT and d.weights == {k: fbase.get(k).weight for k in evidence.CORE}   # 알림·추천과 같은 가중치
    assert fbase.base_filters()[0].weight == evidence.BASE_WEIGHT
    for s in evidence.STYLES[1:]:
        near(sum(s.weights.values()), 1.0)
        line = evidence.style_line(s)
        assert "한국" in line and "미국" in line and ("KR" in s.record or "시험 못 함" in line) and "-0.00" not in line
        for short, whole in zip(evidence.style_line(s, full=False).split("  \n"), line.split("  \n")):
            assert whole.startswith(short) and short.index("2024년까지") < short.index("2025년 이후")   # 숫자는 그 기간 바로 옆에
        assert evidence.match_style(s.weights) == s.name
    assert evidence.match_style(d.weights) == evidence.DEFAULT and evidence.match_style({**d.weights, "roic": .1}) == evidence.CUSTOM
    assert evidence.match_style(d.weights, 0.3) == evidence.CUSTOM and evidence.match_style({}) == evidence.CUSTOM
    half = {"roic": .5, "earnings_yield": .5}                              # 반반짜리에서 하나가 비면 순위 밖
    assert evidence.thin_data({"_missing": [fbase.get("roic").label]}, half) and not evidence.thin_data({"_missing": []}, half)
    assert not evidence.thin_data({"_missing": [fbase.get("altman_z").label]}, d.weights) and not evidence.thin_data({"_missing": []}, {})
    tiers = fbase.label_tiers()                                            # 점수 분해의 색·핵심기여가 쓰는 등급은 그대로
    assert {tiers[fbase.get(k).label][1] for k in evidence.CORE} == {"핵심"} and tiers[fbase.get("roic").label][1] == "참고"
    assert {f.key for f in fbase.display_groups()[0][1]} == set(evidence.CORE)


# ------------------------------------------------------------------ 스냅샷과 화면
def _snapshot(folder: Path, with_new: bool, n: int = 14):
    """종목 n개 + ETF 1개. 재무 순위는 번호순(00이 가장 튼튼), ROIC·이익수익률은 거꾸로. 마지막 회사는 재무가 비어 있다."""
    folder.mkdir(parents=True)
    rng, cands = np.random.default_rng(3), []
    for i in range(n + 1):
        end = 45 - i * .3
        close = np.linspace(100, end, 420) * (1 + rng.normal(0, .004, 420))
        cands.append(TickerData(ticker=f"T{i:02d}", market="KR" if i % 2 else "US", name=f"회사{i:02d}", prices=_px(close, start="2025-05-01"),
                                security_type="etf" if i == n else "common"))
    snapshot.export_candidates(cands, folder / "candidates.parquet")
    pd.concat([pd.DataFrame({"market": m, "date": cands[0].prices.index, "close": np.linspace(100, 110, 420)})
               for m in ("KR", "US")]).to_parquet(folder / "benchmarks.parquet", index=False)
    fund, val = {}, {}
    for i in range(n):
        good = 1 - i / n
        ok = i < n - 1
        fund[f"T{i:02d}"] = FundamentalsBundle(
            available=ok, revenue_yoy=good * .2 if ok else None, op_margin=good * .15 if ok else None, debt_to_equity=1.5 if ok else None,
            f_score=int(9 * good) if ok else None, altman_z=2.6 * good + .5 if ok else None, gross_profitability=.3 * good if ok else None,
            roic=.25 * (1 - good) if ok else None, cfo_assets=.05 if ok else None, interest_cover=4.0 if ok else None,
            op_margin_chg=.01 if ok else None, periods=5, period="2026-09-30")
        val[f"T{i:02d}"] = ValuationBundle(available=ok, per=10.0, pbr=1.0, roe=.1, earnings_yield=.2 * (1 - good) if ok else None, psr=1.0, cfo_yield=.1)
    F._primed.clear(), V._primed.clear()
    F.prime(fund), V.prime(val)
    F.set_offline(True), V.set_offline(True)
    try:
        snapshot.export_fundamentals(cands, folder / "fundamentals.parquet", max_workers=1)
        snapshot.export_valuations(cands, folder / "valuations.parquet", max_workers=1)
    finally:
        F.set_offline(False), V.set_offline(False)
        F._primed.clear(), V._primed.clear()
    if not with_new:                                                       # 어제 스캔이 만든 스냅샷: 새 열이 없다
        for name, cols in (("fundamentals", snapshot._FUND_EXTRA), ("valuations", snapshot._VAL_EXTRA)):
            fp = folder / f"{name}.parquet"
            pd.read_parquet(fp).drop(columns=list(cols)).to_parquet(fp, index=False)
    return folder / "candidates.parquet"


def test_sidecars_round_trip_and_old_format():
    new, old = _snapshot(TMP / "rt_new", True), _snapshot(TMP / "rt_old", False)
    f, v = snapshot.load_fundamentals(new), snapshot.load_valuations(new)
    near(f["T01"].roic, .25 / 14), near(v["T01"].earnings_yield, .2 / 14)
    assert f["T13"].roic is None and evidence.filled(f, v)["roic"] > .9
    f, v = snapshot.load_fundamentals(old), snapshot.load_valuations(old)
    assert f["T01"].available and f["T01"].revenue_yoy is not None and f["T01"].roic is None and v["T01"].psr is None
    share = evidence.filled(f, v)
    assert set(share.values()) == {0.0} and "rev_growth" not in share      # 매출 성장률·40의 법칙은 옛 스냅샷으로도 된다


class Page:
    def __init__(self, snap: Path):
        from streamlit.testing.v1 import AppTest

        os.environ["SNAPSHOT_URL"] = str(snap)
        self.at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=120)
        self.run()

    def run(self):
        self.at.run()
        assert not self.at.exception, [e.value for e in self.at.exception]
        return self

    def box(self, key, value):
        self.at.checkbox(key=key).set_value(value)
        return self.run()

    def pick(self, name):
        self.at.segmented_control(key="src.style").set_value(name)
        return self.run()

    @property
    def style(self):
        return self.at.segmented_control(key="src.style").value

    @property
    def on(self):
        return {k: round(self.at.session_state[f"w.{k}"], 2) for k in evidence.EVIDENCE if f"on.{k}" in self.at.session_state
                and self.at.session_state[f"on.{k}"]}

    @property
    def table(self):
        return self.at.main.dataframe[0].value

    def text(self, kind, where="main"):
        return " ".join(str(x.value) for x in getattr(getattr(self.at, where), kind))


def test_first_visit_shows_the_validated_ranking():
    def boom(*a, **k):
        raise AssertionError("첫 화면에서 종목별 실시간 조회를 했다")
    snap, saved = _snapshot(TMP / "first", True), (F.get_fundamentals, V.get_valuation)
    F.get_fundamentals = V.get_valuation = boom
    try:
        p = Page(snap)
    finally:
        F.get_fundamentals, V.get_valuation = saved
    default = dict(evidence.STYLES[0].weights)
    assert p.style == evidence.DEFAULT and p.on == default
    t = p.table
    assert list(t["ticker"])[:3] == ["T00", "T01", "T02"] and t["점수"].iloc[:13].is_monotonic_decreasing
    assert t["ticker"].iloc[-1] == "T13" and pd.isna(t["점수"].iloc[-1]) and pd.isna(t["순위"].iloc[-1])   # 재무가 빈 회사는 맨 아래, 점수 없음
    assert "T14" not in set(t["ticker"]) and p.at.multiselect(key="disp.types").value == ["보통주"]           # ETF는 골라야 보인다
    assert "순위 없이 맨 아래" in p.text("caption") and "예측력" in p.text("caption")        # 성적은 결과 표 바로 위에 보인다
    # 스크립트와 같은 순위인가: 같은 후보를 같은 기본값으로 점수 매긴 결과와 비교
    c = snapshot.load_candidates(TMP / "first" / "candidates.parquet")
    snapshot.prime_fundamentals(TMP / "first" / "candidates.parquet")
    c = [x for x in c if x.security_type == "common"]
    sel = {k: {} for k in ("fundamental", "valuation", "altman_z", "piotroski", "gross_profit", "atr_risk")}
    F.set_offline(True), V.set_offline(True)
    try:
        rows, _ = engine.drop_fund4_missing(engine.apply_filters(c, {"years": 5, "min_drop_pct": 50}, sel, fetch_news=False), sel)
    finally:
        F.set_offline(False), V.set_offline(False)
        F._primed.clear()
    assert [(r["ticker"], r["점수"]) for r in rows] == list(zip(t["ticker"], t["점수"]))[:13]


def test_style_and_checkboxes_follow_each_other():
    p = Page(_snapshot(TMP / "sync", True))
    before = list(p.table["ticker"])
    p.box("on.roic", True)
    assert p.style == evidence.CUSTOM and p.on["roic"] == .10 and list(p.table["점수"]) and list(p.table["ticker"]) != before[::-1]
    assert not np.allclose(p.table["점수"].iloc[:13], Page(TMP / "sync" / "candidates.parquet").table["점수"].iloc[:13])   # 켜면 점수가 바뀐다
    p.box("on.roic", False)
    assert p.style == evidence.DEFAULT                                     # 되돌리면 다시 기본 모델
    p.pick("마법공식형")
    assert p.on == {"earnings_yield": .5, "roic": .5} and list(p.table["ticker"])[0] == "T12"        # 거꾸로 만든 자료라 순서가 뒤집힌다
    magic = evidence.style("마법공식형")                                  # 과거 성적이 고른 자리(짧게)와 표 위(자세히)에 함께 나온다
    assert all(x in p.text("caption") for x in evidence.style_line(magic).split("  \n")) and "마법공식형" in p.text("caption", "sidebar")
    p.at.slider(key="w.roic").set_value(.4)
    assert p.run().style == evidence.CUSTOM and p.on == {"earnings_yield": .5, "roic": .4}
    p.pick(evidence.DEFAULT)
    assert p.on == dict(evidence.STYLES[0].weights) and list(p.table["ticker"]) == before
    p.at.slider(key="w.base").set_value(.5)
    assert p.run().style == evidence.CUSTOM
    p.pick(evidence.DEFAULT)
    assert p.at.slider(key="w.base").value == evidence.BASE_WEIGHT
    p.box("on.updown_vol", True)                                           # 효과 없음으로 확인된 지표는 0에서 시작한다고 알려 준다
    assert p.on["updown_vol"] == 0 and "순위는 그대로" in p.text("caption", "sidebar") and list(p.table["ticker"]) == before
    p.pick(evidence.CUSTOM)
    assert p.on["updown_vol"] == 0 and len(p.on) == 6                      # 직접 고르기는 켜 둔 것을 지우지 않는다
    gi = next(i for i, (t, _f) in enumerate(evidence.look_groups()) if "성장" in t)
    p.box(f"grpon.{gi}", True)
    assert {"rev_growth", "margin_trend", "rule40"} <= set(p.on) and p.style == evidence.CUSTOM


def test_old_snapshot_says_not_ready():
    p = Page(_snapshot(TMP / "old", False))
    assert p.style == evidence.DEFAULT and list(p.table["ticker"])[0] == "T00"        # 기본 모델은 옛 스냅샷으로도 그대로
    labels = {c.key: c.label for c in p.at.sidebar.checkbox}
    assert "데이터 준비 중" in labels["on.roic"] and "데이터 준비 중" in labels["on.psr"] and "준비 중" not in labels["on.rev_growth"]
    p.box("on.interest_cover", True)
    assert "데이터 준비 중" in p.text("info") and p.table["점수"].iloc[0] > 0
    p.pick("마법공식형")
    assert "아직 스냅샷에 없습니다" in p.text("info") and p.table["점수"].isna().all()


def test_snapshot_without_sidecars_opens_as_before():
    snap = _snapshot(TMP / "bare", True)
    for n in ("fundamentals", "valuations", "benchmarks"):
        (snap.parent / f"{n}.parquet").unlink()
    p = Page(snap)
    assert p.style == evidence.CUSTOM and p.on == {} and "기본 모델" in p.text("info")


if __name__ == "__main__":
    tests = [v for k, v in list(globals().items()) if k.startswith("test_")]
    for t in tests:
        t()
        print(f"  {t.__name__} OK", flush=True)
    print(f"✅ 월가 지표 옵션·투자 스타일 테스트 통과 ({len(tests)})")
