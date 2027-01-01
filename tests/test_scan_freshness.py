"""일일 스캔이 낡은 가격을 새것이라고 하지 않는지, 거절당한 종목을 다시 받는지. 네트워크 없음.

2026-12-23 스캔: Yahoo가 22일 봉을 종가만 비워 보냈다. 그 줄이 버려져 미국 1,253종목 중 1,247종목이 21일
종가로 순위가 매겨졌는데, 6종목이 22일이라 점검은 "미국 22일, 지연 0일"로 통과했다. 비교 기준인 지수도 전날
캐시였다. 같은 날 ZM 등 4종목은 Yahoo의 요청 거절로 목록에서 빠졌다. 고친 뒤의 스캔에서는 지수 자체가 하루
늦게 왔고(^GSPC만), 거절이 기업가치를 받는 몇 초와 겹쳐 미국 100종목의 PER·PBR이 비었다.

  python tests/test_scan_freshness.py
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
import types
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "scripts"), str(ROOT / "tests")]
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

import daily_scan  # noqa: E402
import track  # noqa: E402
from screener import benchmark, engine, snapshot, valuation  # noqa: E402
from screener.data import cache, db, prices  # noqa: E402
from screener.models import TickerData  # noqa: E402

NY = "America/New_York"
# 2026-12-22 밤에 실제로 받은 답 (SPSC): 고가·저가·거래량은 있고 종가만 없다. 머리말에는 16:00 마감가가 있다
SPSC = {"Open": [76.99, 76.06], "High": [77.31, 76.97], "Low": [75.21, 75.52], "Close": [75.69, np.nan],
        "Adj Close": [75.69, np.nan], "Volume": [401325, 294059], "Dividends": [0.0, 0.0], "Stock Splits": [0.0, 0.0]}
HEADER = {"regularMarketPrice": 76.15, "regularMarketTime": 1797973200}          # 2026-12-22 16:00 뉴욕


@contextlib.contextmanager
def swap(*changes):
    """(객체, 이름, 값)들을 잠시 바꾼다."""
    old = [(o, n, getattr(o, n)) for o, n, _ in changes]
    for o, n, v in changes:
        setattr(o, n, v)
    try:
        yield
    finally:
        for o, n, v in reversed(old):
            setattr(o, n, v)


@contextlib.contextmanager
def swap_env(**env):
    old = {k: os.environ.get(k) for k in env}
    os.environ.update(env)
    try:
        yield
    finally:
        for k, v in old.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)


def _answer(**over):
    return pd.DataFrame({**SPSC, **over}, index=pd.DatetimeIndex(["2026-12-21", "2026-12-22"], tz=NY))


# ------------------------------------------------------------------ 빈 종가
def test_missing_close_comes_from_the_same_answer():
    got = prices.fill_last_close(_answer(), HEADER)
    assert got["Close"].tolist() == [75.69, 76.15] and got["Adj Close"].tolist() == [75.69, 76.15]
    assert got[["Open", "High", "Low", "Volume"]].equals(_answer()[["Open", "High", "Low", "Volume"]])
    stamp = {**HEADER, "regularMarketTime": pd.Timestamp("2026-12-22 16:00", tz=NY)}        # yfinance 1.9가 주는 꼴
    assert prices.fill_last_close(_answer(), stamp)["Close"].iloc[-1] == 76.15


def test_close_is_left_alone_when_the_header_is_not_that_close():
    same = lambda raw, header: prices.fill_last_close(raw, header).equals(raw)              # noqa: E731
    assert same(_answer(Close=[75.69, 76.40]), HEADER)                                      # 종가가 왔으면 그 값이 맞다
    assert same(_answer(), {**HEADER, "regularMarketTime": 1797973200 - 86400})             # 머리말이 전날 것
    assert same(_answer(), {**HEADER, "regularMarketTime": 1797973200 + 86400})             # 머리말이 다음 날 장중
    assert same(_answer(), {**HEADER, "regularMarketPrice": 81.0})                          # 그날 범위(75.52~76.97) 밖
    assert same(_answer(High=[77.31, np.nan]), HEADER)                                      # 범위를 모른다
    for empty in ({}, {"regularMarketPrice": 76.15}, {"regularMarketTime": 1797973200}, {**HEADER, "regularMarketPrice": None}):
        assert same(_answer(), empty), empty
    assert prices.fill_last_close(_answer().iloc[:0], HEADER).empty


def _yahoo(header):
    ticker = types.SimpleNamespace(history=lambda **k: _answer())
    if header is not None:
        ticker._price_history = types.SimpleNamespace(_history_metadata=header)
    return types.SimpleNamespace(Ticker=lambda t: ticker)


def test_download_keeps_the_newest_day():
    """수집 경로 전체: 채운 날이 마지막 봉으로 남는다. 머리말이 없거나 이상하면 예전처럼 그 줄만 버린다."""
    kept = sys.modules.get("yfinance")
    with swap((cache, "save_prices", lambda *a: None), (cache, "save_splits", lambda *a: None)):
        try:
            for header, day, close in ((HEADER, "2026-12-22", 76.15), (None, "2026-12-21", 75.69), ({}, "2026-12-21", 75.69),
                                       ({**HEADER, "regularMarketTime": "??"}, "2026-12-21", 75.69)):
                sys.modules["yfinance"] = _yahoo(header)
                got = prices.get_prices("US", "SPSC", use_cache=False)
                assert str(got.index[-1].date()) == day and got["close"].iloc[-1] == close, header
        finally:
            sys.modules.pop("yfinance")
            if kept is not None:
                sys.modules["yfinance"] = kept


def test_saved_prices_cover_the_same_period_as_a_download():
    """저장소에는 몇 달 전에 받은 더 오래된 봉이 남아 있다. 같은 날 다시 돌린 스캔이 그 봉까지 '5년 고가'에 넣어
    한국 37종목의 점수가 바뀌었고, 새로 받으면 −48%라 걸러질 종목이 목록에 들어왔다(2026-12-23)."""
    idx = pd.bdate_range(end=pd.Timestamp.now().normalize(), periods=1400)                   # 약 5년 4개월
    c = pd.Series(np.r_[np.full(60, 300.0), np.full(1339, 100.0), 52.0], index=idx)
    full = pd.DataFrame({"Open": c, "High": c, "Low": c, "Close": c, "Volume": 1000})
    kept, connect, init = sys.modules.get("FinanceDataReader"), db.get_connection, db.init_db
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
        path = Path(d) / "t.db"
        with swap((db, "get_connection", lambda *a, **k: connect(path)), (db, "init_db", lambda *a, **k: init(path))):
            try:
                sys.modules["FinanceDataReader"] = types.SimpleNamespace(DataReader=lambda t, start: full.copy())
                prices.get_prices("KR", "AAA", use_cache=False)                               # 예전에 받아 둔 긴 기간
                sys.modules["FinanceDataReader"] = types.SimpleNamespace(DataReader=lambda t, start: full[full.index >= start])
                fresh = prices.get_prices("KR", "AAA", use_cache=False)
                saved = prices.get_prices("KR", "AAA")
                assert len(prices.cache.load_prices("KR", "AAA")) == 1400                     # 저장소에는 그대로 남는다
                assert fresh["close"].max() == 100.0 and len(fresh) < 1340
                assert list(saved.index) == list(fresh.index) and list(saved["close"]) == list(fresh["close"]), (len(saved), len(fresh))
            finally:
                sys.modules.pop("FinanceDataReader")
                if kept is not None:
                    sys.modules["FinanceDataReader"] = kept


# ------------------------------------------------------------------ 한국 시세 페이지
@contextlib.contextmanager
def _modules(**mods):
    """sys.modules의 이름을 잠시 바꾼다(함수 안에서 import하는 모듈을 가짜로)."""
    old = {k: sys.modules.get(k) for k in mods}
    sys.modules.update(mods)
    try:
        yield
    finally:
        for k, v in old.items():
            sys.modules.pop(k, None) if v is None else sys.modules.__setitem__(k, v)


class _KrPage:
    """네이버 일봉 페이지 흉내: 평일마다 봉 하나, 달라는 개수만큼 최신 봉을 준다. 3,000봉 넘게 달라고 하면
    403이다(2026-12-31부터 실제로 그렇다). status를 주면 무엇을 묻든 그 답이다."""

    def __init__(self, years: int = 40, status: int | None = None, empty: bool = False):
        self.days = pd.bdate_range(end=pd.Timestamp.now().normalize(), periods=years * 261)
        self.status, self.empty, self.asked = status, empty, []

    def get(self, url, params=None, timeout=None, **kw):
        self.asked.append(dict(params or {}))
        n = int(params["count"])
        status = self.status or (403 if n > 3000 else 200)
        items = [] if (status != 200 or self.empty) else [
            f'<item data="{d:%Y%m%d}|{100 + i}|{102 + i}|{99 + i}|{101 + i}|{1000 + i}" />'
            for i, d in list(enumerate(self.days))[-n:]]
        text = ('<?xml version="1.0" encoding="EUC-KR" ?>\n<protocol>\n<chartdata symbol="005930" count="%d">\n%s\n'
                '</chartdata>\n</protocol>' % (n, "\n".join(items)))

        def raise_for_status():
            if status >= 400:
                raise RuntimeError(f"HTTP {status}")
        return types.SimpleNamespace(status_code=status, text=text, raise_for_status=raise_for_status)


_OLD_LIBRARY = types.SimpleNamespace(DataReader=lambda *a, **k: pd.DataFrame())   # 6,000봉을 묻고 거절당해 빈 표를 준다


def test_korean_prices_ask_for_no_more_bars_than_the_page_gives():
    """2026-12-31: 네이버 일봉 페이지가 3,000봉 넘는 요청을 403으로 거절하기 시작했다. FinanceDataReader는
    언제나 6,000봉을 달라고 했고 거절을 '자료 없음'으로 바꿔 돌려줬다. 그날 밤 점검은 한국 보유 종목 전부를
    '가격조회 실패'라고 알렸다. 이제 필요한 만큼만 직접 묻는다."""
    page = _KrPage()
    with _modules(requests=page, FinanceDataReader=_OLD_LIBRARY), swap((prices.time, "sleep", lambda s: None)):
        for years in (1, 5, 30):
            page.asked.clear()
            got = prices._fetch("KR", "005930", years)
            assert got is not None and not got.empty, f"{years}년: 시세가 비었다"
            assert len(page.asked) == 1 and page.asked[0]["symbol"] == "005930", page.asked
            assert page.asked[0]["count"] <= prices.KR_MAX_BARS, page.asked
            want = page.days[page.days >= prices._first_day(years)][-prices.KR_MAX_BARS:]
            assert list(got.index) == list(want), (years, len(got), len(want))            # 모자라게 받지도 않는다
            assert list(got.columns) == ["open", "high", "low", "close", "adj_close", "volume"]
            last = len(page.days) - 1
            assert (got["open"].iloc[-1], got["high"].iloc[-1], got["low"].iloc[-1]) == (100 + last, 102 + last, 99 + last)
            assert got["close"].iloc[-1] == got["adj_close"].iloc[-1] == 101 + last and got["volume"].iloc[-1] == 1000 + last
    assert prices.kr_bars_needed(pd.Timestamp("2026-01-01"), pd.Timestamp("2027-01-01")) == 271   # 평일 261 + 여유 10
    assert prices.kr_bars_needed(pd.Timestamp("1990-01-01"), pd.Timestamp("2027-01-01")) == prices.KR_MAX_BARS == 3000


def test_a_refused_korean_price_is_asked_once_and_again_later():
    """거절(4xx)은 곧바로 다시 물어도 같다: 한 번만 묻고 '못 받은 종목'에 적어 밤 스캔이 나중에 다시 묻게 한다
    (세 번씩 물으면 2,500종목 스캔이 두 시간을 기다린다). 서버 오류(5xx)는 세 번 묻는다. 봉이 하나도 없는 코드는
    실패가 아니라 '시세 없음'이다."""
    slept = []
    with swap((prices.time, "sleep", slept.append)):
        for status, empty, asks, failed in ((403, False, 1, True), (429, False, 1, True), (503, False, 3, True),
                                            (None, True, 1, False)):
            page = _KrPage(status=status, empty=empty)
            prices.failed.clear()
            with _modules(requests=page, FinanceDataReader=_OLD_LIBRARY):
                assert prices._fetch("KR", "005930", 1) is None
            assert len(page.asked) == asks, (status, len(page.asked))
            assert (("KR", "005930") in prices.failed) == failed, (status, prices.failed)
    prices.failed.clear()
    assert slept == [1, 2], slept                                                        # 기다린 것은 503 때 두 번뿐


def test_korean_index_still_comes_from_the_library():
    """지수(KS11)는 주식 코드가 아니다. 그 페이지에 묻지 않고 FinanceDataReader가 다른 곳에서 받는다."""
    idx = pd.bdate_range(end=pd.Timestamp.now().normalize(), periods=300)
    c = pd.Series(np.linspace(2500.0, 2600.0, 300), index=idx)
    full = pd.DataFrame({"Open": c, "High": c, "Low": c, "Close": c, "Volume": 1})
    page = _KrPage()
    library = types.SimpleNamespace(DataReader=lambda t, start: full[full.index >= start])
    with _modules(requests=page, FinanceDataReader=library):
        got = prices._fetch("KR", "KS11", 1)
    assert not page.asked and got is not None and got["close"].iloc[-1] == 2600.0


def test_korean_index_comes_from_the_page_when_the_library_gets_nothing():
    """2027-01-01 클라우드 스캔: 거래소(KRX)가 그 주소의 접속을 하루 막아 코스피 지수를 못 받았다. 그날 공개된
    지수 파일에 한국 지수가 빠져, 앱이 한국 종목을 비교할 기준이 없었다. 라이브러리가 오류를 내거나 빈 표를 주면
    같은 지수를 일봉 페이지에서(그 페이지의 이름 KOSPI로) 받는다. 한 번만 묻고, 기다리지 않는다."""
    def blocked(*a, **k):
        raise ValueError("KRX has temporarily restricted access from this IP (usually for 1 day)")

    slept = []
    for library in (types.SimpleNamespace(DataReader=blocked), _OLD_LIBRARY):
        page = _KrPage()
        prices.failed.clear()
        with _modules(requests=page, FinanceDataReader=library), swap((prices.time, "sleep", slept.append)):
            got = prices._fetch("KR", "KS11", 2)
        assert [a["symbol"] for a in page.asked] == ["KOSPI"], page.asked
        assert page.asked[0]["count"] <= prices.KR_MAX_BARS, page.asked
        want = page.days[page.days >= prices._first_day(2)]
        assert got is not None and list(got.index) == list(want), (len(want), None if got is None else len(got))
        assert got["close"].iloc[-1] == 101 + len(page.days) - 1
        assert ("KR", "KS11") not in prices.failed and not slept, (prices.failed, slept)

    # 페이지도 거절하면 지수는 '못 받음'이다: 한 번씩만 묻고, 못 받은 목록에 적힌다
    page = _KrPage(status=403)
    with _modules(requests=page, FinanceDataReader=types.SimpleNamespace(DataReader=blocked)), \
            swap((prices.time, "sleep", slept.append)):
        assert prices._fetch("KR", "KS11", 2) is None
    assert len(page.asked) == 1 and ("KR", "KS11") in prices.failed and not slept, (page.asked, prices.failed, slept)
    prices.failed.clear()

    # 페이지에 이름이 없는 기호는 예전처럼 라이브러리의 오류가 그대로 실패로 남는다(페이지에 묻지 않는다)
    page = _KrPage()
    with _modules(requests=page, FinanceDataReader=types.SimpleNamespace(DataReader=blocked)), \
            swap((prices.time, "sleep", lambda s: None)):
        assert prices._fetch("KR", "KQ11", 2) is None
    assert not page.asked and ("KR", "KQ11") in prices.failed, (page.asked, prices.failed)
    prices.failed.clear()


# ------------------------------------------------------------------ 거절당한 종목
def _bars(last_day: str, close: float = 20.0) -> pd.DataFrame:
    idx = pd.bdate_range(end=last_day, periods=60)
    c = pd.Series(np.r_[100.0, np.full(59, close)], index=idx)                              # 5년 고점의 −80%
    return pd.DataFrame({"open": c, "high": c, "low": c, "close": c, "adj_close": c, "volume": 1e6})


def _yahoo_that_refuses(refusals: dict):
    """refusals: 종목 → 앞으로 거절할 횟수. (요청 함수, 종목별 요청 수, 가짜 시계, 쉰 초 목록)."""
    left, asked, slept, clock = dict(refusals), {}, [], [1000.0]

    def ask(ticker):
        asked[ticker] = asked.get(ticker, 0) + 1
        if left.get(ticker, 0) > 0:
            left[ticker] -= 1
            raise RuntimeError("Too Many Requests. Rate limited. Try after a while.")

    def sleep(s):
        slept.append(s)
        clock[0] += s

    return ask, asked, types.SimpleNamespace(sleep=sleep, monotonic=lambda: clock[0]), slept


def _scan(refusals: dict, **kw):
    """(후보, 쉰 초 목록, 종목별 요청 수)를 돌려준다."""
    ask, asked, fake_time, slept = _yahoo_that_refuses(refusals)

    def fetch(ticker, years):
        ask(ticker)
        return _bars("2026-12-22")

    names = [f"T{i}" for i in range(kw.pop("n", 6))]
    with swap((prices, "_fetch_us", fetch), (prices, "time", fake_time),
              (cache, "load_prices", lambda *a: None), (cache, "save_prices", lambda *a: None),
              (engine.universe_mod, "build_universe", lambda m, include_types: [
                  {"ticker": t, "market": "US", "name": t, "security_type": "common"} for t in names])):
        got = engine.build_candidates(["US"], base_params={"years": 5, "min_drop_pct": 50}, **kw)
    return [c.ticker for c in got], [s for s in slept if s > 2], asked


def test_refused_names_are_asked_again():
    got, waits, asked = _scan({"T2": 3, "T4": 3}, ask_again=True)                           # 한 번의 시도 = 요청 3회
    assert sorted(got) == ["T0", "T1", "T2", "T3", "T4", "T5"] and len(waits) == 1
    assert waits[0] <= prices.REFUSAL_SECONDS and asked["T2"] == 4 and asked["T0"] == 1     # 받은 종목은 다시 안 묻는다
    assert _scan({}, ask_again=True)[1] == []                                               # 거절이 없으면 기다리지 않는다
    assert _scan({"T2": 3})[0] == ["T0", "T1", "T3", "T4", "T5"]                            # 앱의 라이브 스캔은 멈추지 않는다


def test_asking_again_ends():
    got, waits, asked = _scan({"T1": 999}, ask_again=True)                                  # 끝까지 거절: 두 번 더 묻고 만다
    assert got == ["T0", "T2", "T3", "T4", "T5"] and len(waits) == 2 and asked["T1"] == 9
    with swap((engine, "MAX_ASK_AGAIN", 3)):                                                # 장애면(전부 실패) 다시 묻지 않는다
        got, waits, asked = _scan({f"T{i}": 999 for i in range(4)}, ask_again=True)
    assert got == ["T4", "T5"] and waits == [] and asked["T0"] == 3


def _valuations(refusals: dict, **kw):
    """기업가치 수집을 끝까지. ({종목: 받았나}, 쉰 초 목록, 종목별 요청 수, 저장 뒤 순위 단계가 더 보낸 요청 수)."""
    ask, asked, fake_time, slept = _yahoo_that_refuses(refusals)

    class Ticker:
        def __init__(self, t):
            self.t = t

        @property
        def fast_info(self):
            ask(self.t)
            return types.SimpleNamespace(market_cap=1e9)

        @property
        def info(self):
            ask(self.t)
            return {"trailingPE": 12.0, "priceToBook": 1.5}

    kept = sys.modules.get("yfinance")
    sys.modules["yfinance"] = types.SimpleNamespace(Ticker=Ticker)
    names = [TickerData(ticker=f"T{i}", market="US", name="N", prices=cache.screen_frame(_bars("2026-12-22"))) for i in range(4)]
    try:
        with tempfile.TemporaryDirectory() as d, swap(
                (prices, "time", fake_time), (valuation, "time", fake_time), (valuation, "_primed", {}),
                (valuation, "_raw", lambda m, t: None), (valuation.fundamentals_mod, "annual_net_income", lambda *a: None)):
            path = snapshot.export_valuations(names, Path(d) / "valuations.parquet", max_workers=1, **kw)
            out = pd.read_parquet(path).set_index("ticker")
            before = sum(asked.values())
            for c in names:
                assert valuation.get_valuation("US", c.ticker).pbr == (1.5 if out.at[c.ticker, "available"] else None)
            return out["available"].to_dict(), slept, asked, sum(asked.values()) - before
    finally:
        sys.modules.pop("yfinance")
        if kept is not None:
            sys.modules["yfinance"] = kept


def test_refused_valuations_are_asked_again():
    everyone = {f"T{i}": True for i in range(4)}
    got, waits, asked, extra = _valuations({"T1": 2, "T3": 2}, ask_again=True)              # 한 종목 = 요청 2회
    assert got == everyone and len(waits) == 1 and waits[0] <= prices.REFUSAL_SECONDS
    assert asked == {"T0": 2, "T1": 4, "T2": 2, "T3": 4} and extra == 0                     # 알림 순위는 저장한 값을 그대로 쓴다
    assert _valuations({}, ask_again=True)[:2] == (everyone, [])                            # 거절이 없으면 기다리지 않는다
    got, waits, asked, extra = _valuations({"T1": 999}, ask_again=True)                     # 계속 거절해도 한 번만 더 묻는다
    assert got == {**everyone, "T1": False} and len(waits) == 1 and asked["T1"] == 4 and extra == 0
    assert _valuations({"T1": 2})[:2] == ({**everyone, "T1": False}, [])


# ------------------------------------------------------------------ 신선도 점검과 알림
def test_index_comes_from_the_symbol_that_has_the_day():
    """12-23 13:33 스캔: ^GSPC는 21일까지, 같은 지수인 ^SPX는 22일까지 왔다. 한 시간 전에는 둘 다 22일이었다."""
    def last(days: dict, market="US"):
        def get(m, sym, **kw):
            return cache.screen_frame(_bars(days[sym], close=20.0 + len(sym))) if days.get(sym) else None
        with swap((prices, "get_prices", get), (benchmark, "_cache", {}), (track, "_market_last", {})):
            s, day = benchmark.get_benchmark(market), track._market_last_date(market)
        assert (s is None and day is None) or s.index[-1].date() == day                     # 성적 추적의 기준일도 같은 지수를 본다
        return None if s is None else (str(day), float(s.iloc[-1]))

    assert last({"^GSPC": "2026-12-21", "^SPX": "2026-12-22"}) == ("2026-12-22", 24.0)
    assert last({"^GSPC": "2026-12-22", "^SPX": "2026-12-21"}) == ("2026-12-22", 25.0)
    assert last({"^GSPC": "2026-12-22", "^SPX": "2026-12-22"}) == ("2026-12-22", 25.0)      # 같으면 원래 쓰던 기호
    assert last({"^SPX": "2026-12-22"}) == ("2026-12-22", 24.0) and last({}) is None
    assert last({"KS11": "2026-12-22"}, "KR") == ("2026-12-22", 24.0)


def _names(market: str, n: int, day: str) -> list[TickerData]:
    px = cache.screen_frame(_bars(day))
    return [TickerData(ticker=f"{market}{day[-2:]}{i}", market=market, name=f"N{i}", prices=px) for i in range(n)]


def test_price_date_is_the_one_most_names_have():
    mixed = _names("US", 6, "2026-12-22") + _names("US", 1247, "2026-12-21") + _names("KR", 459, "2026-12-23")
    assert snapshot.price_dates(mixed, ["KR", "US"]) == {"KR": date(2026, 12, 23), "US": date(2026, 12, 21)}
    late = _names("US", 30, "2026-11-02") + _names("US", 70, "2026-12-22")                  # 거래정지 몇 종목은 끌어내리지 못한다
    assert snapshot.price_dates(late, ["US", "KR"]) == {"US": date(2026, 12, 22)}
    assert snapshot.price_dates([], ["US"]) == {}


def _run_scan(cands, session: dict, *flags, now="2026-12-23 03:00"):
    """daily_scan.main()을 가짜 시세로 끝까지. now는 UTC, session은 지수의 마지막 날(없으면 조회 실패).
    (종료 코드, 화면 출력, 보낸 알림, health.json, 쿨다운 기록 수)를 돌려준다."""
    sent, recorded, ages = [], [], []
    with tempfile.TemporaryDirectory() as d:
        health = Path(d) / "health.json"
        real = snapshot.export_health

        def index(market, years=2, max_age_days=1.0):
            ages.append(max_age_days)
            return pd.Series(1.0, index=pd.bdate_range(end=session[market], periods=10)) if session[market] else None

        out = io.StringIO()
        with swap((engine, "build_candidates", lambda *a, **k: cands), (benchmark, "get_benchmark", index),
                  (snapshot, "export_candidates", lambda c, p: p), (snapshot, "export_benchmarks", lambda m: None),
                  (snapshot, "export_health", lambda c, m: real(c, m, health)),
                  (snapshot, "load_health", lambda s: json.loads(health.read_text(encoding="utf-8"))),
                  (engine, "apply_filters", lambda *a, **k: [{"ticker": "KR0", "market": "KR", "name": "N", "close": 20.0, "점수": 80.0,
                                                             "하락률": 80.0, "_security_type": "common", "_parts": []}]),
                  (engine, "drop_fund4_missing", lambda rows, keys: (rows, 0)),
                  (daily_scan.cooldown, "filter_alerts", lambda conn, rows, **k: (rows, [])),
                  (daily_scan.cooldown, "record_alerts", lambda conn, rows: recorded.append(len(rows))),
                  (daily_scan.db_mod, "get_connection", lambda: types.SimpleNamespace(close=lambda: None)),
                  (daily_scan, "send_message", lambda m: sent.append(m) or True),
                  (daily_scan, "_now", lambda: pd.Timestamp(now, tz="UTC").to_pydatetime()),
                  (sys, "argv", ["daily_scan.py", "--no-enrich", *flags])), contextlib.redirect_stdout(out):
            code = daily_scan.main()
        h = json.loads(health.read_text(encoding="utf-8")) if health.exists() else {}
    assert set(ages[:2]) == {0.5}, ages                                                     # 지수도 스캔과 같은 12시간 기준으로 새로 받는다
    return code, out.getvalue(), sent, h, len(recorded)


def test_one_day_old_us_list_is_reported():
    """12-23에 실제로 있었던 구성. 예전 점검은 '0 biz day(s)'로 통과했다."""
    cands = _names("KR", 459, "2026-12-23") + _names("US", 6, "2026-12-22") + _names("US", 1247, "2026-12-21")
    code, out, sent, h, n = _run_scan(cands, {"KR": "2026-12-23", "US": "2026-12-22"})
    assert code == 0 and "freshness US: last 2026-12-21" in out and "1 biz day(s)" in out
    assert "US 시세 2026-12-21 (1영업일 낡음" in sent[0] and "시세 KR 12-23/US 12-21" in sent[0]
    assert h["last_price_by_market"] == {"KR": "2026-12-23", "US": "2026-12-21"} and n == 1


def test_fresh_list_passes_and_older_list_stops():
    fresh = _names("KR", 100, "2026-12-23") + _names("US", 100, "2026-12-22")
    code, out, sent, _, _ = _run_scan(fresh, {"KR": "2026-12-22", "US": "2026-12-22"})
    assert code == 0 and "낡음" not in sent[0] and out.count("-> 0 biz day(s)") == 2
    old = _names("KR", 100, "2026-12-23") + _names("US", 5, "2026-12-22") + _names("US", 95, "2026-12-18")
    code, out, sent, h, _ = _run_scan(old, {"KR": "2026-12-23", "US": "2026-12-22"})
    assert code == 1 and "ABORT: US" in out and not sent and not h                          # 좋은 스냅샷을 덮지 않는다


def test_list_and_index_late_together_is_reported():
    """지수도 Yahoo에서 오므로 목록과 같은 날에 멈출 수 있다. 거래소 달력은 22일 장이 끝난 것을 안다."""
    cands = _names("KR", 100, "2026-12-23") + _names("US", 100, "2026-12-21")
    for index in ({"KR": "2026-12-22", "US": "2026-12-21"}, {"KR": None, "US": None}):
        code, out, sent, _, _ = _run_scan(cands, index)
        assert code == 0 and "US 시세 2026-12-21 (1영업일 낡음" in sent[0] and "KR 시세" not in sent[0], index
    older = _names("KR", 100, "2026-12-23") + _names("US", 100, "2026-12-18")               # 지수가 같이 멈췄으면 알리기만 한다
    code, out, sent, _, _ = _run_scan(older, {"KR": "2026-12-22", "US": "2026-12-18"})
    assert code == 0 and "US 시세 2026-12-18 (2영업일 낡음" in sent[0]
    assert _run_scan(older, {"KR": None, "US": None})[0] == 1                               # 지수가 없으면 달력이 멈춤도 정한다


def test_holidays_are_not_delays():
    eve = _names("KR", 100, "2026-12-24") + _names("US", 100, "2026-12-24")                 # 성탄절은 두 시장 모두 쉰다
    code, out, sent, _, _ = _run_scan(eve, {"KR": "2026-12-24", "US": "2026-12-24"}, now="2026-12-26 01:00")
    assert code == 0 and "낡음" not in sent[0] and out.count("-> 0 biz day(s)") == 2
    late = _names("KR", 100, "2026-12-29") + _names("US", 100, "2026-12-24")                # 연휴 뒤 하루 늦음: 예전에는 쉬는 날도 세어 멈췄다
    code, out, sent, _, _ = _run_scan(late, {"KR": "2026-12-28", "US": "2026-12-28"}, now="2026-12-29 01:00")
    assert code == 0 and "US 시세 2026-12-24 (1영업일 낡음" in sent[0]


def test_second_run_of_a_day_is_quiet():
    cands = _names("KR", 100, "2026-12-23") + _names("US", 100, "2026-12-22")
    code, out, sent, h, n = _run_scan(cands, {"KR": "2026-12-23", "US": "2026-12-22"}, "--no-alert")
    assert code == 0 and not sent and n == 0 and "alert not sent" in out and h["snapshot_tickers"] == 200


def test_app_shows_one_date_per_market():
    """앱 머리말: 한국 장중에 도는 스캔이라 가장 새 날짜 하나로는 미국 가격이 며칠 것인지 알 수 없다."""
    from streamlit.testing.v1 import AppTest

    from test_app_selection import _make_snapshot
    today, base = pd.Timestamp.today().normalize(), {"last_run_utc": "2026-12-23T02:57:23+00:00", "snapshot_tickers": 12}
    d = lambda n: str((today - pd.Timedelta(days=n)).date())                                # noqa: E731
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        snap = Path(tmp) / "candidates.parquet"
        _make_snapshot(snap)
        with swap_env(SNAPSHOT_URL=str(snap)):
            for health, words, stale in (
                    ({"last_price_by_market": {"KR": d(0), "US": d(1)}, "last_price_date": d(0)}, f"시세 한국 {d(0)[5:]}, 미국 {d(1)[5:]}", False),
                    ({"last_price_by_market": {"KR": d(0), "US": d(9)}, "last_price_date": d(0)}, "9일 전", True),     # 한 시장만 멈춰도 알린다
                    ({"last_price_date": d(1)}, f"시세 {d(1)}", False)):                                              # 예전 스캔의 파일
                (Path(tmp) / "health.json").write_text(json.dumps({**base, **health}), encoding="utf-8")
                import streamlit as st
                st.cache_data.clear()
                at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=60).run()
                assert not at.exception, at.exception
                shown = [str(x.value) for x in (*at.main.caption, *at.main.error)]
                assert any(words in s for s in shown), (words, shown[:4])
                assert stale == any("오래됐습니다" in str(x.value) for x in at.main.error), health


def _run() -> int:
    tests = [v for k, v in globals().items() if k.startswith("test_")]
    for t in tests:
        t()
        print(f"  {t.__name__} OK")
    print(f"✅ 스캔 신선도 테스트 통과 ({len(tests)})")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
