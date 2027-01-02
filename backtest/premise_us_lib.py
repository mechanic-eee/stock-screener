#!/usr/bin/env python3
"""premise_us_lib.py — 전제 검증(미국, 2027-01-02)의 공용 층. 네트워크 없음.

  · 큰 자료 폴더(--data 또는 환경변수 PREMISE_DATA): us_universe/ · us_ohlc/ · us_panel/ · us_facts/ (전부 git 밖).
  · 달력·지수: 앞선 검증과 같은 파일(exports/wopt_bench.parquet 의 S&P 500 가격지수, 2026-12-21까지).
      지수 보유·지수 대비에는 총수익지수(exports/exit_ohlc_cache/struct_in/us_IDX_SP500TR.parquet)를 쓴다.
  · 시뮬레이터: 검증된 엔진을 **고치지 않고 상속**한다. PMarket ⊂ attr_lib.AMarket ⊂ tmsim_core.Market.
      시세를 전 종목으로 바꾸고 후보 목록을 밖에서 넣을 수 있게 한 것뿐이고, 포지션 경로(path)·계좌 재생(run_x)·
      묶음 계좌(sleeves)·달 블록 부트스트랩은 부모의 함수 그대로다. (한국 쪽 premise_lib.PMarket 과 같은 방식)
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
EXP = ROOT / "exports"
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

MK = "US"
LINES = ("me", "d08", "d15", "d22")
LINE_LABEL = {"me": "월말", "d08": "8일", "d15": "15일", "d22": "22일"}
OLD_START = pd.Timestamp("2016-06-01")          # 기존 시세 파일(prices_us.parquet)의 첫 봉
DEEP_FROM = pd.Timestamp("2012-05-01")          # 5년 + 30일 창(가장 이른 신호일 2017-06-30 → 2012-05-31)을 덮는다
MIN_HISTORY, STALE_DAYS = 252, 7                # 기존 패널(tmsim_panel.py)과 같다
FIVE_Y_DAYS = 5 * 365 + 30                      # 운영: 시세를 오늘 − (5×365 + 30)일부터 읽는다
LOOKBACK_BARS = 5 * 252                         # 운영 drawdown 필터: 마지막 1,260봉의 최고 종가
FLOOR_TURN, FLOOR_PRICE = 1_000_000.0, 1.0      # screener.engine.LIQUIDITY_FLOORS["US"]
SPLIT = np.datetime64("2021-12-31")             # 앞 구간(2017-07 ~ 2021-12)의 마지막 날
PERIODS = [("앞(2017-07~2021-12)", "2017-06-30", "2021-12-31"), ("뒤(2022-01~)", "2021-12-31", "2027-01-01")]
Y2020 = ("2020년", "2019-12-31", "2020-12-31")  # 따로 보이는 해(앞선 검증에서 미국 평균을 끌어올린 해)
N_PICK = 15                                     # 신호일마다 뽑는 개수 = 운영의 상위 15
HZ = (60, 120, 250)
STALE_FUND_DAYS = 548                           # 재무제표의 기준일이 신호일보다 18개월 넘게 앞서면 '묵은 재무'로 표시
# 5년 고가 대비 하락률(%)로 나눈 모집단. (아래 끝 이상, 위 끝 미만) — 한국 쪽과 같은 이름·같은 경계
UNIVERSES = {"U50": (50.0, np.inf), "U30": (30.0, 50.0), "U10": (10.0, 30.0), "U0": (-np.inf, 10.0),
             "NC": (-np.inf, 30.0), "UALL": (-np.inf, np.inf)}
U_LABEL = {"U50": "폭락(50% 이상)", "U30": "30 ~ 50%", "U10": "10 ~ 30%", "U0": "10% 미만", "NC": "덜 빠진 종목(30% 미만)",
           "UALL": "전 종목"}
SEC_TAGS = {                                    # 기존 미국 패널이 쓰는 계정(슬림 캐시 410개에 나타나는 us-gaap 태그 전부)
    "revenue": ["RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues", "SalesRevenueNet",
                "RevenueFromContractWithCustomerIncludingAssessedTax"],
    "cogs": ["CostOfRevenue", "CostOfGoodsAndServicesSold", "CostOfGoodsSold"],
    "gross_profit": ["GrossProfit"],
    "op_income": ["OperatingIncomeLoss"],
    "net_income": ["NetIncomeLoss"],
    "op_cash_flow": ["NetCashProvidedByUsedInOperatingActivities",
                     "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations"],
    "total_assets": ["Assets"],
    "total_equity": ["StockholdersEquity", "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"],
    "current_assets": ["AssetsCurrent"],
    "current_liabilities": ["LiabilitiesCurrent"],
    "retained_earnings": ["RetainedEarningsAccumulatedDeficit"],
    "shares": ["CommonStockSharesOutstanding", "CommonStockSharesIssued"],
}
SEC_FLOW = ("revenue", "cogs", "gross_profit", "op_income", "net_income", "op_cash_flow")   # 기간 350 ~ 380일인 것만 연간으로 본다
SEC_DEI_SHARES = "EntityCommonStockSharesOutstanding"


def data_dir(arg: str | None = None) -> Path:
    p = arg or os.environ.get("PREMISE_DATA")
    if not p:
        raise SystemExit("큰 자료 폴더를 --data 또는 환경변수 PREMISE_DATA 로 준다")
    return Path(p)


def calendar() -> tuple[np.ndarray, np.ndarray]:
    b = pd.read_parquet(EXP / "wopt_bench.parquet")
    b = b[b["market"] == MK].sort_values("date")
    return pd.to_datetime(b["date"]).to_numpy(dtype="datetime64[ns]"), b["close"].to_numpy(dtype=float)


def total_return_index(cal: np.ndarray) -> np.ndarray:
    """S&P 500 총수익지수를 연구 달력에 맞춘 것(지수 보유·지수 대비용). 레짐은 가격지수로 판정한다(운영과 같다)."""
    fp = EXP / "exit_ohlc_cache" / "struct_in" / "us_IDX_SP500TR.parquet"
    t = pd.read_parquet(fp)
    s = pd.Series(t["close"].to_numpy(dtype=float), index=pd.to_datetime(t["date"])).reindex(pd.DatetimeIndex(cal))
    first = int(np.argmax(s.notna().to_numpy()))
    if s.iloc[first:].isna().any():
        raise SystemExit("총수익지수에 빈 날이 있다")
    return s.to_numpy(dtype=float)


def signal_dates(line: str) -> list[pd.Timestamp]:
    """기존 미국 패널과 같은 신호 날짜. 월말 114개(2017-06-30 ~ 2026-11-30), 8·15·22일 각 113개(2017-07 ~ 2026-11)."""
    if line == "me":
        return [pd.Timestamp(d) for d in pd.date_range("2017-06-30", "2026-11-30", freq="ME")]
    day = int(line[1:])
    return [pd.Timestamp(year=d.year, month=d.month, day=day) for d in pd.date_range("2017-07-01", "2026-11-30", freq="MS")]


def universe_mask(dd: np.ndarray, u: str) -> np.ndarray:
    lo, hi = UNIVERSES[u]
    return (dd >= lo) & (dd < hi)


def load_universe(data: Path) -> pd.DataFrame:
    return pd.read_parquet(data / "us_universe" / "universe.parquet")


def cik_files(folders: list[Path]) -> tuple[dict, set]:
    """({CIK 10자리: 파일 경로}, 없다고 적힌 CIK). 파일 이름과 크기만 본다. 앞 폴더가 우선."""
    have: dict[str, Path] = {}
    null: set[str] = set()
    for d in folders:
        if d is None or not Path(d).exists():
            continue
        for nm in os.listdir(d):
            if not (nm.startswith("CIK") and nm.endswith(".json") and len(nm) == 18):
                continue
            cik = nm[3:13]
            if cik in have:
                continue
            fp = Path(d) / nm
            if fp.stat().st_size > 8:
                have[cik] = fp
            else:
                null.add(cik)
    return have, null - set(have)
