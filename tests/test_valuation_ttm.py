"""밸류에이션 연환산 회귀 테스트 — 네트워크 없음.

2026-12 발견: 누적 보고서용 계수(3월×4, 6월×2, 9월×4/3, 12월×1)를 US 단일 분기 순이익에도
적용해, US PER이 6월 분기 2배·9월 분기 3배·12월 분기 4배로 부풀고 ROE는 그만큼 낮게 나왔다
(PODD 49.2 vs 실제 약 26.7). US는 최근 4개 분기 합(TTM)이다. KR은 누적 순이익(net_income_ytd)에
그 계수를 쓰고, 누적 열이 없는 옛 행의 net_income은 3개월치이므로 ×4다(사업보고서는 ×1).

  python tests/test_valuation_ttm.py
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

from screener import fundamentals as F  # noqa: E402
from screener import valuation as V  # noqa: E402
from screener.data import db as db_mod  # noqa: E402


def _seed(conn, ticker, rows):
    for period, ni, equity, shares in rows:
        conn.execute(
            "INSERT OR REPLACE INTO fundamentals (ticker, period, net_income, total_equity, shares, fetched_at)"
            " VALUES (?,?,?,?,?,?)", (ticker, period, ni, equity, shares, db_mod.now_iso()))
    conn.commit()


def _run() -> None:
    tmp = Path(tempfile.mkdtemp()) / "t.db"
    orig_conn = db_mod.get_connection
    orig_get = F.get_fundamentals
    orig_fast = V._fast_info_market_cap
    orig_info = V._us_valuation_info
    db_mod.get_connection = lambda *a, **k: orig_conn(tmp)
    F.get_fundamentals = lambda *a, **k: None            # 캐시 보장 호출을 네트워크 없이 무력화
    V._fast_info_market_cap = lambda t: None
    V._us_valuation_info = lambda t: V.ValuationBundle(available=False)
    try:
        conn = db_mod.get_connection()
        # US: 분기별 순이익 25/30/20/25 (TTM 100), 최신 분기 = 9월
        _seed(conn, "USQ", [("2026-09-30", 25.0, 400.0, 10.0), ("2026-06-30", 30.0, 390.0, 10.0),
                            ("2026-03-31", 20.0, 380.0, 10.0), ("2025-12-31", 25.0, 370.0, 10.0)])
        # US: 분기 2개만 캐시됨 → (25+30)×(4/2) = 110
        _seed(conn, "US2", [("2026-09-30", 25.0, 400.0, 10.0), ("2026-06-30", 30.0, 390.0, 10.0)])
        # US: 최신 분기 = 12월 (예전 계수 ×1 → PER 4배 과대였던 경우)
        _seed(conn, "USD", [("2026-12-31", 25.0, 400.0, 10.0), ("2026-09-30", 25.0, 400.0, 10.0),
                            ("2026-06-30", 25.0, 400.0, 10.0), ("2026-03-31", 25.0, 400.0, 10.0)])
        # US: 적자 기업
        _seed(conn, "USL", [("2026-09-30", -10.0, 200.0, 10.0), ("2026-06-30", -12.0, 210.0, 10.0),
                            ("2026-03-31", -8.0, 220.0, 10.0), ("2025-12-31", -10.0, 230.0, 10.0)])
        # KR 반기: 3개월 순이익 35, 누적 60 → 연환산 120. 누적 열이 없는 옛 행은 35×4 = 140
        _seed(conn, "005930", [("2026-06-30", 35.0, 1000.0, None)])
        _seed(conn, "000660", [("2026-06-30", 35.0, 1000.0, None)])
        _seed(conn, "035420", [("2025-12-31", 35.0, 1000.0, None)])
        conn.execute("UPDATE fundamentals SET net_income_ytd=60.0 WHERE ticker='005930'")
        conn.execute("INSERT OR REPLACE INTO tickers (ticker, market, name, market_cap) VALUES (?,?,?,?)",
                     ("005930", "KR", "테스트", 1200.0))
        conn.commit()
        conn.close()

        # --- annual_net_income: US = TTM, KR = 누적 연환산 (누적이 없으면 3개월 ×4, 사업보고서 ×1) ---
        assert F.annual_net_income("USQ", "US") == 100.0
        assert F.annual_net_income("US2", "US") == 110.0
        assert F.annual_net_income("USD", "US") == 100.0
        assert F.annual_net_income("USL", "US") == -40.0
        assert F.annual_net_income("005930", "KR") == 120.0
        assert F.annual_net_income("000660", "KR") == 140.0
        assert F.annual_net_income("035420", "KR") == 35.0
        assert F.annual_net_income("NONE", "US") is None

        # --- US 밸류: 주가 20 × 주식수 10 = 시총 200 ---
        v = V._us_valuation("USQ", last_price=20.0)
        assert v.available and abs(v.per - 2.0) < 1e-9, v            # 200 / TTM 100
        assert abs(v.roe - 100.0 / 400.0) < 1e-9, v
        assert abs(v.pbr - 0.5) < 1e-9, v
        # 예전 계산(9월 ×4/3)이었다면 PER = 200/(25×4/3) = 6.0 → 3배 과대

        v = V._us_valuation("USD", last_price=20.0)
        assert abs(v.per - 2.0) < 1e-9, v                            # 12월 분기도 TTM (예전엔 8.0)
        v = V._us_valuation("US2", last_price=20.0)
        assert abs(v.per - 200.0 / 110.0) < 1e-9, v

        # 적자: PER 없음, ROE는 음수로 남는다
        v = V._us_valuation("USL", last_price=20.0)
        assert v.available and v.per is None and abs(v.roe - (-40.0 / 200.0)) < 1e-9, v

        # --- KR: 반기 누적 ×2 ---
        v = V._kr_valuation("005930")
        assert v.available and abs(v.per - 1200.0 / 120.0) < 1e-9 and abs(v.roe - 0.12) < 1e-9, v

        # --- _bundle_from 직접: 연간 순이익이 없으면 PER/ROE 없음(PBR만). 분기 순이익으로 대신하지 않는다 ---
        b = V._bundle_from({"period": "2026-09-30", "net_income": 25.0, "total_equity": 400.0}, 200.0,
                           ni_annual=None)
        assert b.available and b.per is None and b.roe is None and abs(b.pbr - 0.5) < 1e-9, b
    finally:
        db_mod.get_connection = orig_conn
        F.get_fundamentals = orig_get
        V._fast_info_market_cap = orig_fast
        V._us_valuation_info = orig_info
    print("✅ 밸류에이션 TTM 연환산 테스트 통과")


if __name__ == "__main__":
    _run()
