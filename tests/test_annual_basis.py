"""운영 점수가 검증한 점수와 같은 자로 재는지 — 연환산과 분할 시세. 숫자는 모두 손으로 계산했다. 네트워크 없음.

과거 시험은 두 시장 모두 연간 보고서로 했다. 운영은 분기 자료라 같은 값이 되려면
  ① 한국 손익은 누적 x 12/개월 (DART 분기 보고서의 thstrm_amount는 3개월치다. 2026-12-23까지 누적으로 읽었다)
  ② 알트만 Z의 영업이익은 1년치 (두 시장 모두 최신 분기 하나만 썼다)
  ③ 피오트로스키 4번(영업현금 > 순이익)은 같은 기간끼리
  ④ Yahoo가 분할을 옛 시세에 반영하지 않은 종목은 맞춘 뒤 하락률을 잰다 (EMBJ가 −76% 폭락주로 나왔다)

  python tests/test_annual_basis.py
"""
from __future__ import annotations

import sys
import types
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

from screener import fundamentals as F  # noqa: E402
from screener.data import cache, prices  # noqa: E402
from screener.filters import base as fbase  # noqa: E402
from screener.models import TickerData  # noqa: E402

fbase.load_all()


def near(a, b, tol=1e-9):
    assert a is not None and abs(a - b) <= tol * max(1.0, abs(b)), (a, b)


# 재무상태표: 유동 200/90, 이익잉여금 50, 자산 500, 자본 240 → 영업이익을 뺀 Z''
#   3.25 + 6.56*110/500 + 3.26*50/500 + 1.05*240/260 = 5.98843...
SHEET = {"total_assets": 500.0, "total_equity": 240.0, "current_assets": 200.0, "current_liabilities": 90.0, "retained_earnings": 50.0}
Z0 = 3.25 + 1.4432 + 0.326 + 252 / 260


def _row(period, **k):
    return {**SHEET, "period": period, "revenue": 100.0, "total_debt": 260.0, **k}


# ------------------------------------------------------------------ ①② 연환산
def test_kr_income_lines_use_year_to_date():
    q3 = _row("2026-09-30", gross_profit=40.0, op_income=10.0, net_income=6.0, op_cash_flow=18.0,          # 3개월치(현금흐름만 누적)
              gross_profit_ytd=111.0, op_income_ytd=24.0, net_income_ytd=15.0)
    b = F._signals_from_rows([q3], "KR")
    near(b.gross_profitability, 148 / 500)              # 111 x 12/9 = 148. 예전 계산은 40 x 12/9 = 53.3
    near(b.altman_z, Z0 + 6.72 * 32 / 500)              # 24 x 12/9 = 32. 예전에는 10
    near(b.accrual_ratio, (20 - 24) / 500)              # 15 → 20, 18 → 24
    near(b.op_margin, 0.10)                             # 이익률은 3개월 ÷ 3개월 그대로


def test_kr_rows_cached_before_the_new_columns():
    old = dict(gross_profit=40.0, op_income=10.0, net_income=6.0, op_cash_flow=18.0)
    for period, times in (("2026-09-30", 4), ("2026-06-30", 4), ("2026-03-31", 4), ("2025-12-31", 1)):     # 3개월치 x4, 사업보고서 x1
        b = F._signals_from_rows([_row(period, **old)], "KR")
        near(b.gross_profitability, 40 * times / 500)
        near(b.altman_z, Z0 + 6.72 * 10 * times / 500)
    near(F._annual([_row("2026-09-30", **old)], "op_cash_flow", "KR"), 24.0)                               # 현금흐름은 늘 누적


def test_us_uses_twelve_months():
    ends = ["2026-09-30", "2026-06-30", "2026-03-31", "2025-12-31", "2025-09-30"]
    rows = [_row(p, op_income=v, gross_profit=25.0) for p, v in zip(ends, (10.0, 20.0, 30.0, 40.0, 1000.0))]
    b = F._signals_from_rows(rows, "US")
    near(b.altman_z, Z0 + 6.72 * 100 / 500)             # 10+20+30+40. 예전에는 최신 분기 10만
    near(b.gross_profitability, 100 / 500)
    near(F._signals_from_rows(rows[:1], "US").altman_z, Z0 + 6.72 * 40 / 500)                              # 분기가 하나뿐이면 x4
    gap = [rows[0], *rows[2:]]                          # Yahoo에 2분기가 빠진 회사(BSX 등 33곳): 1년 전 분기(1000)로 채우지 않는다
    near(F._signals_from_rows(gap, "US").altman_z, Z0 + 6.72 * (80 * 4 / 3) / 500)
    near(F._signals_from_rows([rows[0], rows[4]], "US").altman_z, Z0 + 6.72 * 40 / 500)                    # 최신 분기와 1년 전 분기만
    half = [_row(p, op_income=50.0, gross_profit=50.0) for p in ("2026-06-30", "2025-12-31", "2025-06-30", "2024-12-31")]
    b = F._signals_from_rows(half, "US")
    assert b.altman_z is None and b.gross_profitability is None                                            # 반기 보고: 두 배로 세지 않는다


def test_same_year_gives_the_same_signals_everywhere():
    """시험에 쓴 연간 행, 미국 네 분기, 한국 9개월 누적이 같은 한 해라면 신호도 같다."""
    year = F._signals_from_rows([_row("2025-12-31", op_income=100.0, gross_profit=120.0, net_income=24.0, op_cash_flow=32.0)], "KR")
    quarters = F._signals_from_rows(
        [_row(p, op_income=v, gross_profit=30.0, net_income=6.0, op_cash_flow=8.0)
         for p, v in zip(("2026-09-30", "2026-06-30", "2026-03-31", "2025-12-31"), (10.0, 20.0, 30.0, 40.0))], "US")
    nine = F._signals_from_rows([_row("2026-09-30", op_income=1.0, gross_profit=1.0, net_income=1.0, op_cash_flow=24.0,
                                      op_income_ytd=75.0, gross_profit_ytd=90.0, net_income_ytd=18.0)], "KR")
    near(year.altman_z, Z0 + 6.72 * 100 / 500), near(year.gross_profitability, 0.24), near(year.accrual_ratio, -8 / 500)
    for b in (quarters, nine):
        near(b.altman_z, year.altman_z), near(b.gross_profitability, year.gross_profitability), near(b.accrual_ratio, year.accrual_ratio)


# ------------------------------------------------------------------ ③ 피오트로스키
def test_piotroski_compares_the_same_period():
    now = dict(net_income=6.0, op_cash_flow=12.0, gross_profit=40.0)
    before = {**_row("2025-09-30", net_income=5.0, op_cash_flow=1.0, gross_profit=39.0), "total_debt": 270.0, "current_assets": 180.0, "revenue": 99.0}
    # 8개 중 1·2·3·5·6·8·9 충족. 4번만 갈린다: 9개월 현금 12 대 9개월 순이익
    f = lambda **k: F._signals_from_rows([_row("2026-09-30", **{**now, **k}), before], "KR").f_score       # noqa: E731
    assert f(net_income_ytd=15.0) == round(7 * 9 / 8) == 8      # 12 < 15 불충족. 예전에는 12 > 6(3개월)으로 충족 → 9
    assert f(net_income_ytd=9.0) == 9                           # 12 > 9 충족
    assert f() == 8 and f(net_income=3.0) == 8                  # 누적이 없으면 3개월 x3 = 18로 비교(불충족). 3 → 9이면 충족이지만 ΔROA가 깨진다
    us = F._signals_from_rows([_row("2026-09-30", **now), before], "US")
    assert us.f_score == 9                                      # 미국은 둘 다 같은 분기: 12 > 6


# ------------------------------------------------------------------ ④ 분할
def _bars(close, start="2026-10-01", volume=1000.0):
    idx = pd.bdate_range(start, periods=len(close))
    c = pd.Series(np.asarray(close, float), index=idx)
    return pd.DataFrame({"open": c, "high": c * 1.02, "low": c * .98, "close": c, "adj_close": c * .99, "volume": volume})


def _split(df, k, ratio):
    s = pd.Series(0.0, index=df.index)
    s.iloc[k] = ratio
    return s


def test_forward_split_with_an_empty_split_day():
    f = _bars([80.0] * 10 + [np.nan] + [19.0, 19.4, 19.2, 19.0])       # EMBJ: 분할일 봉이 비어 있고 다음 날부터 새 단위
    f.loc[f.index[11:], "volume"] = 4000.0
    out, notes = prices.repair_splits(f, _split(f, 10, 4.0))
    assert len(notes) == 1 and f["close"].iloc[0] == 80.0               # 원본은 그대로
    near(out["close"].iloc[9], 20.0), near(out["high"].iloc[0], 20.4), near(out["adj_close"].iloc[0], 19.8), near(out["volume"].iloc[0], 4000.0)
    near(out["close"].iloc[11], 19.0), near(out["volume"].iloc[11], 4000.0)


def test_reverse_split_on_the_first_and_last_bar():
    f = _bars([0.13] * 9 + [2.54, 1.95, 1.2, 1.3, 1.4])                 # CAN: 25:1 병합, 그날 실제로 22% 하락(x19.5)
    out, notes = prices.repair_splits(f, _split(f, 9, 0.04))
    assert notes
    near(out["close"].iloc[0], 3.25), near(out["volume"].iloc[0], 40.0), near(out["close"].iloc[9], 2.54)
    last = _bars([0.13] * 9 + [2.6])
    near(prices.repair_splits(last, _split(last, 9, 0.05))[0]["close"].iloc[0], 2.6)        # 마지막 봉에서 갈린 경우
    for k in (0, 9):                                                    # 첫 봉의 분할(앞이 없음), 마지막 봉에 적혔지만 아직 가격에 없는 분할
        g = _bars([50.0] * 10)
        out, notes = prices.repair_splits(g, _split(g, k, 2.0))
        assert not notes and out["close"].equals(g["close"]) and out["volume"].equals(g["volume"])


def test_break_at_the_start_of_the_year():
    old, new = _bars([1.1] * 20, "2025-12-04"), _bars([55.0] * 180 + [16.0, 14.0, 12.5], "2026-01-02")     # NFE: 9월 50:1 병합을 올해 시세에만 반영
    f = pd.concat([old, new])
    out, notes = prices.repair_splits(f, _split(f, 201, 0.02))
    assert "2026-01-02" in notes[0]
    near(out["close"].iloc[0], 55.0), near(out["close"].iloc[25], 55.0)


def test_adjusted_close_is_rebuilt_after_a_repair():
    """NFE: Yahoo가 배당은 병합 단위로 고치고(2달러 → 100달러) 주가는 그대로 둬서 수정종가가 음수였다."""
    f = pd.concat([_bars([40.0] * 10 + [36.0] * 10, "2025-12-04"), _bars([1800.0] * 30, "2026-01-02")])
    paid = _split(f, 10, 100.0)
    f["adj_close"] = prices.adjust_for_dividends(f["close"], paid)
    near(f["adj_close"].iloc[0], 0.0)                                   # 40 x (1 - 100/40): 0 아래(여기서는 0에서 멈춘다)
    out, notes = prices.repair_splits(f, _split(f, 49, 0.02), paid)
    assert notes
    near(out["close"].iloc[0], 2000.0), near(out["adj_close"].iloc[0], 2000 * (1 - 100 / 2000)), near(out["adj_close"].iloc[9], 1900.0)
    near(out["adj_close"].iloc[10], 1800.0), near(out["adj_close"].iloc[-1], 1800.0)     # 배당락일부터는 그대로
    two = prices.adjust_for_dividends(pd.Series([100.0, 90.0, 80.0]), pd.Series([0.0, 10.0, 9.0]))
    near(two.iloc[0], 100 * .9 * .9), near(two.iloc[1], 90 * .9), near(two.iloc[2], 80.0)


def test_left_alone_when_the_price_does_not_match():
    flat = _bars([20.0] * 12)
    rally = _bars([1.0] * 30 + [5.4] + [4.8] * 10 + [5.0] * 20)         # TOP: 5:1 병합과 우연히 같은 x5.4 급등이 다른 날에 있다
    crash = _bars([20.0] * 6 + [12.0] * 6)                              # 2:1 분할일에 진짜로 40% 하락
    single = _bars([75.0] * 8 + [3.8] + [65.0] * 8)                     # APRE: 분할일 봉 하나만 옛 단위
    for f, k, ratio in ((flat, 6, 4.0), (flat, 6, 0.1), (rally, 45, 0.2), (crash, 6, 2.0), (single, 8, 0.05), (crash, 6, 1.02)):
        out, notes = prices.repair_splits(f, _split(f, k, ratio))
        assert not notes and out["close"].equals(f["close"]), (ratio, notes)
    both = _bars([160.0] * 8 + [40.0] * 8 + [20.0] * 8)                 # 분할 두 번이 모두 빠진 경우
    s = _split(both, 8, 4.0) + _split(both, 16, 2.0)
    out, notes = prices.repair_splits(both, s)
    assert len(notes) == 2 and np.allclose(out["close"], 20.0)


def test_split_name_is_no_longer_a_crash_candidate():
    """수집 경로 전체: Yahoo가 준 그대로면 −76%, 고친 뒤에는 폭락 기준(−50%)에 못 미친다."""
    f = _bars(list(np.linspace(60, 83, 300)) + [np.nan] + [19.7] * 20, "2025-09-01").rename(
        columns={"open": "Open", "high": "High", "low": "Low", "close": "Close", "adj_close": "Adj Close", "volume": "Volume"})
    f["Adj Close"], f["Stock Splits"] = f["Close"], _split(f, 300, 4.0)
    f.index = f.index.tz_localize("America/New_York")
    f = pd.concat([f.iloc[:5], f])                                      # Yahoo는 같은 날을 두 번 보내기도 한다
    saved, kept = {}, (sys.modules.get("yfinance"), cache.save_prices, cache.save_splits)
    sys.modules["yfinance"] = types.SimpleNamespace(Ticker=lambda t: types.SimpleNamespace(history=lambda **k: f))
    cache.save_prices, cache.save_splits = lambda m, t, df: saved.update({t: df}), lambda t, s: None
    repair = prices.repair_splits
    try:
        got = prices.get_prices("US", "EMBJ", use_cache=False)
        prices.repair_splits = lambda *a: 1 / 0
        assert prices.get_prices("US", "EMBJ2", use_cache=False)["close"].max() == 83.0       # 수리가 실패해도 시세는 잃지 않는다
    finally:
        prices.repair_splits = repair
        cache.save_prices, cache.save_splits = kept[1:]
        sys.modules.pop("yfinance")
        if kept[0] is not None:
            sys.modules["yfinance"] = kept[0]
    screen = lambda px: fbase.base_filters()[0].apply(TickerData(ticker="EMBJ", market="US", name="E", prices=px),      # noqa: E731
                                                      {"years": 5, "min_drop_pct": 50})
    raw = cache.screen_frame(f.iloc[5:].rename(columns=lambda c: c.lower().replace(" ", "_")).dropna(subset=["close"]).tz_localize(None))
    assert screen(raw).passed and not screen(got).passed
    assert got["close"].max() < 21 and saved["EMBJ"]["close"].max() < 21                                                # 캐시에도 고친 값이 들어간다


def _run() -> int:
    tests = [v for k, v in globals().items() if k.startswith("test_")]
    for t in tests:
        t()
        print(f"  {t.__name__} OK")
    print(f"✅ 연환산·분할 시세 테스트 통과 ({len(tests)})")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
