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
# 기존 미국 패널이 쓰는 계정(슬림 캐시 410개에 나타나는 us-gaap 태그 전부). 한 계정에 태그가 여럿이면 앞의 것이 우선이다.
# 순서는 기존 패널의 저장값과 맞춰 정했다(premise_us_verify_fund.py --search: 이 순서에서 원값 8개가 전 행에서 같다).
SEC_TAGS = {
    "revenue": ["RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues", "SalesRevenueNet",
                "RevenueFromContractWithCustomerIncludingAssessedTax"],
    "cogs": ["CostOfGoodsAndServicesSold", "CostOfRevenue", "CostOfGoodsSold"],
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


# --------------------------------------------------------------------------- 봉
class AllBars:
    """한 종목의 모든 봉(거래 없는 봉 포함) — 기존 패널이 쓰던 '종가·거래량' 시계열과 같은 모양."""

    __slots__ = ("dates", "close", "volume")

    def __init__(self, dates, close, volume):
        self.dates, self.close, self.volume = dates, close, volume


class USeries:
    """엔진용 시계열(거래 없는 봉 제외, 운영 ATR 포함). exit_data.Series 와 같은 속성·같은 ATR 함수 — 메모리를 아끼려고
    큰 배열의 조각을 그대로 가리키고 atr22 는 만들지 않는다(이 연구에서 쓰지 않는다)."""

    __slots__ = ("ticker", "dates", "open", "high", "low", "close", "volume", "closeonly", "atr14")

    def __init__(self, ticker, dates, o, h, l, c, v, closeonly):
        from screener.indicators import atr

        self.ticker, self.dates, self.open, self.high, self.low, self.close, self.volume = ticker, dates, o, h, l, c, v
        self.closeonly = closeonly
        self.atr14 = atr(pd.Series(h), pd.Series(l), pd.Series(c), 14).to_numpy(dtype=float)   # screener.indicators.atr 그대로


def load_series(data: Path, tickers=None, cut: str | None = None, engine: bool = True) -> tuple[dict, dict]:
    """({종목: 모든 봉}, {종목: 엔진용 시계열}). cut 이 있으면 그 날짜 뒤의 봉을 버린다(미래 참조 점검용)."""
    fp = data / "us_panel" / "bars.parquet"
    if not fp.exists():
        raise SystemExit(f"모은 봉 없음: {fp} — 먼저 backtest/premise_us_bars.py 를 돌린다")
    df = pd.read_parquet(fp)
    if tickers is not None:
        df = df[df["ticker"].isin(set(tickers))]
    if cut is not None:
        df = df[df["date"] <= pd.Timestamp(cut)]
    df = df.reset_index(drop=True)
    codes = df["ticker"].cat.codes.to_numpy()
    names = df["ticker"].cat.categories
    d = df["date"].to_numpy(dtype="datetime64[ns]")
    o, h, l, c, v = (df[k].to_numpy(dtype=float) for k in ("open", "high", "low", "close", "volume"))
    halt = (df["kind"] == "halt").to_numpy()
    co = (df["kind"] == "closeonly").to_numpy()
    del df
    edges = np.flatnonzero(np.diff(codes)) + 1
    starts = np.concatenate([[0], edges])
    ends = np.concatenate([edges, [len(codes)]])
    allb, ser = {}, {}
    for a, b in zip(starts, ends):
        t = str(names[codes[a]])
        allb[t] = AllBars(d[a:b], c[a:b], v[a:b])
        if not engine:
            continue
        if halt[a:b].any():
            m = ~halt[a:b]
            s = USeries(t, d[a:b][m], o[a:b][m], h[a:b][m], l[a:b][m], c[a:b][m], v[a:b][m], co[a:b][m])
        else:
            s = USeries(t, d[a:b], o[a:b], h[a:b], l[a:b], c[a:b], v[a:b], co[a:b])
        if len(s.dates):
            ser[t] = s
    return allb, ser


def load_deep(data: Path) -> dict:
    """{종목: (날짜, 종가)} — 2016-06-01 앞의 이은 종가(5년 고가 계산용)."""
    fp = data / "us_panel" / "deep_close.parquet"
    if not fp.exists():
        return {}
    d = pd.read_parquet(fp)
    return {t: (g["date"].to_numpy(dtype="datetime64[ns]"), g["close"].to_numpy(dtype=float)) for t, g in d.groupby("ticker", sort=False)}


# --------------------------------------------------------------------------- 시뮬레이터(상속)
def _engine():
    import attr_lib as AL
    import exit_data as D
    import tmsim_core as C

    return AL, D, C


def make_market(series: dict, cal: np.ndarray | None = None, bench: np.ndarray | None = None):
    """attr_lib.AMarket 의 계좌·경로·묶음·부트스트랩을 그대로 쓰되, 시세와 후보 목록을 밖에서 넣는 시장 객체.
    부모의 __init__ 은 부르지 않는다(그쪽은 기존 캐시의 시세·패널을 읽는다). 대신 tmsim_core.Market.__init__ 이 만드는
    속성(달력·지수·200일선 레짐·끝 가드)을 같은 식으로 만든다."""
    AL, D, C = _engine()

    class PMarket(AL.AMarket):
        def __init__(self, series, cal, bench):  # noqa: D401
            self.mk = MK
            self.series = series
            if cal is None:
                cal, bench = calendar()
            self.cal, self.bench = cal, bench
            s = pd.Series(self.bench)
            ma = s.rolling(200).mean()
            self.regime = (s >= ma).to_numpy()            # tmsim_core.Market 과 같은 식(recommend._regime)
            self.reg_dist = (s / ma - 1.0).to_numpy() * 100.0
            self.nd = len(self.cal)
            self.end_guard = self.cal[-1] - np.timedelta64(5, "D")
            self._paths = {}
            self._bm = {}
            self._pcache = {}
            self.bench_tr, self.index_name = total_return_index(self.cal), "S&P 500 총수익지수"
            self.day = None

        def set_dates(self, rdates):
            self._paths.clear()
            self._bm.clear()
            self.dates = [pd.Timestamp(T) for T in rdates]
            self.cp = [int(np.searchsorted(self.cal, np.datetime64(T), side="right")) - 1 for T in self.dates]
            self.kof = {d: k for k, d in enumerate(self.dates)}
            self.d0 = self.cp[0]
            self.ddates = self.cal[self.d0:]
            self.years = float((self.ddates[-1] - self.ddates[0]) / np.timedelta64(1, "D")) / 365.25
            self.spy = (len(self.ddates) - 1) / self.years          # 이 줄의 연 거래일 수(실제 달력)
            self.top = [[] for _ in self.dates]
            self.pool = [[] for _ in self.dates]
            return self

        def set_line(self, line):                    # 부모의 set_line(패널 읽기)을 쓰지 않는다
            self.line = line
            return self.set_dates(signal_dates(line))

        def cand(self, ticker, k, rank=0, L=float("nan")):
            """엔진의 후보 하나. tmsim_core.Market._build 와 같은 조건(봉 60개 이상, 신호 봉이 7일 안, 진입 봉이 5거래일 안)을
            확인하고, 하나라도 어긋나면 None. ATR 게이트는 여기서 걸지 않는다(부르는 쪽이 건다)."""
            s = self.series.get(ticker)
            if s is None:
                return None
            T, cp = self.dates[k], self.cp[k]
            si = int(np.searchsorted(s.dates, np.datetime64(T), side="right")) - 1
            if si < C.MIN_BARS or (T - pd.Timestamp(s.dates[si])).days > C.STALE_DAYS:
                return None
            ei = si + 1
            if ei >= len(s.dates) or cp + C.ENTRY_WAIT >= self.nd or s.dates[ei] > self.cal[cp + C.ENTRY_WAIT]:
                return None
            atr = float(s.atr14[si])
            return C.Cand(ticker, int(rank), float(L), si, ei, atr, atr / s.close[si] * 100.0)

        def front_back(self):
            """일별 로그수익(길이 n−1)의 앞 구간(~2021-12-31)·뒤 구간 마스크."""
            m = self.ddates[1:] <= SPLIT
            return m, ~m

    return PMarket(series, cal, bench)


def random_picks(pools: list[list], seed: int, n: int = N_PICK):
    """tmsim_core.Market.random 과 같은 난수(default_rng([시드, 날짜 번호]) 의 순열). 풀에서 n개(풀이 작으면 전부)."""
    def f(k: int):
        pl = pools[k]
        if not pl:
            return []
        idx = np.random.default_rng([seed, k]).permutation(len(pl))[:min(n, len(pl))]
        return [pl[i] for i in idx]
    return f


def list_picks(lists: list[list]):
    return lambda k: lists[k]


# --------------------------------------------------------------------------- 패널 읽기·점수
FUND4 = ["fundamental", "altman_z", "piotroski", "gross_profit"]
ATR_GATE = 8.0
ALT_FLOOR, PIO_FLOOR = 1.1, 2.0
SMALL_POOL = 3 * N_PICK


def load_feat(data: Path, line: str, with_tgt: bool = False, tag: str = "") -> pd.DataFrame:
    """줄 하나의 패널(premise_us_panel.py 가 만든 것). with_tgt: 결과 변수(premise_us_targets.py)를 붙인다."""
    f = pd.read_parquet(data / "us_panel" / f"feat_{line}{tag}.parquet")
    if with_tgt:
        t = pd.read_parquet(data / "us_panel" / f"tgt_{line}.parquet")
        f = f.merge(t.drop(columns=["k"]), on=["ticker", "date"], how="left")
    f["front"] = f["date"] <= pd.Timestamp("2021-12-31")
    return f


def cands_of(rows: pd.DataFrame, rank_col: str | None = None, score_col: str | None = None) -> list:
    """패널 행들 → 엔진 후보 목록. rows 는 eng_ok 인 행이어야 한다. 종목코드 순(무작위 뽑기가 재현되도록)."""
    _AL, _D, C = _engine()
    out = []
    for r in rows.sort_values("ticker").itertuples():
        out.append(C.Cand(r.ticker, int(getattr(r, rank_col)) if rank_col else 0, float(getattr(r, score_col)) if score_col else float("nan"),
                          int(r.si), int(r.ei), float(r.atr), float(r.atr_pct)))
    return out


def pools_by_date(f: pd.DataFrame, mask: np.ndarray, n_dates: int) -> list[list]:
    """신호일 번호(k) → 그 조건에 드는 후보 목록."""
    pools: list[list] = [[] for _ in range(n_dates)]
    sub = f[mask]
    for k, g in sub.groupby("k", sort=True):
        pools[int(k)] = cands_of(g)
    return pools


def ranked_lists(f: pd.DataFrame, mask: np.ndarray, score: str, n_dates: int, top: int = N_PICK, gate: str | None = None) -> list[list]:
    """조건(mask)에 드는 행을 점수 순(같으면 종목코드 순)으로 세워 앞의 top 개를 자른 뒤, gate 열이 참인 것만 남긴다
    (앞선 검증의 엔진과 같은 순서: 15위까지 자르고 나서 ATR 게이트·부도 재확인·엔진 조건을 건다)."""
    _AL, _D, C = _engine()
    out: list[list] = [[] for _ in range(n_dates)]
    sub = f[mask & f[score].notna().to_numpy()]
    for k, g in sub.groupby("k", sort=True):
        g = g.sort_values([score, "ticker"], ascending=[False, True]).head(top)
        rows = []
        for i, r in enumerate(g.itertuples()):
            if gate is not None and not getattr(r, gate):
                continue
            rows.append(C.Cand(r.ticker, i + 1, float(getattr(r, score)), int(r.si), int(r.ei), float(r.atr), float(r.atr_pct)))
        out[int(k)] = rows
    return out


def run_accounts(M, pools: list[list], seeds: int, n_fn=None, cfg=None) -> dict:
    """무작위 계좌 seeds 개(운영 규칙 B0). 반환: 일별 로그수익 행렬(float32)과 계좌별 개수들.
    n_fn(k) 가 있으면 신호일 k에 뽑는 개수(순위 계좌와 같은 개수로 맞출 때)."""
    AL, _D, _C = _engine()
    cfg = cfg or AL.B0
    nr = M.nd - M.d0 - 1
    A = np.empty((seeds, nr), dtype=np.float32)
    npos, nstop, nclosed, inv = (np.empty(seeds) for _ in range(4))
    for s in range(seeds):
        if n_fn is None:
            pk = random_picks(pools, s)
        else:
            def pk(k, s=s):
                pl = pools[k]
                m = min(n_fn(k), len(pl))
                if not pl or m <= 0:
                    return []
                idx = np.random.default_rng([s, k]).permutation(len(pl))[:m]
                return [pl[i] for i in idx]
        r = M.run_x(cfg, pk)
        A[s] = np.diff(np.log(r["equity"]))
        npos[s], nstop[s], nclosed[s], inv[s] = r["n_pos"], r["n_stop"], r["n_closed"], r["invested_mean"]
    return {"A": A, "n_pos": npos, "n_stop": nstop, "n_closed": nclosed, "invested": inv}


def rows_mdd(R: np.ndarray) -> np.ndarray:
    c = np.concatenate([np.zeros((R.shape[0], 1)), np.cumsum(R, axis=1, dtype=np.float64)], axis=1)
    return 1.0 - np.exp(-(np.maximum.accumulate(c, axis=1) - c).max(axis=1))


def sub_mask(dates: np.ndarray, lo: str, hi: str) -> np.ndarray:
    """일별 로그수익(길이 n−1) 가운데 (lo, hi] 에 드는 날."""
    return (dates[1:] > np.datetime64(lo)) & (dates[1:] <= np.datetime64(hi))


def acct_summary(M, res: dict) -> dict:
    """무작위 계좌 묶음의 수준: 연 로그수익(전체·앞·뒤·2020년), 낙폭, 손절 비율, 투자 비중, 한 해 포지션 수."""
    A = res["A"].astype(np.float64)
    mf, mb = M.front_back()
    m20 = sub_mask(M.ddates, Y2020[1], Y2020[2])
    ann = A.sum(axis=1) / M.years
    af = A[:, mf].sum(axis=1) / (mf.sum() / M.spy)
    ab = A[:, mb].sum(axis=1) / (mb.sum() / M.spy)
    a20 = A[:, m20].sum(axis=1) / (m20.sum() / M.spy)
    mdd = rows_mdd(A)
    return {"ann_mean": float(ann.mean()), "ann_med": float(np.median(ann)), "ann_p05": float(np.quantile(ann, 0.05)),
            "ann_p95": float(np.quantile(ann, 0.95)), "ann_sd": float(ann.std(ddof=1)), "cagr_of_mean": float(np.expm1(ann.mean())),
            "ann_front": float(af.mean()), "ann_back": float(ab.mean()), "ann_2020": float(a20.mean()),
            "ann_ex2020": float((A[:, ~m20].sum(axis=1) / ((~m20).sum() / M.spy)).mean()),
            "mdd_mean": float(mdd.mean()), "mdd_med": float(np.median(mdd)),
            "stop_share": float(res["n_stop"].sum() / max(1.0, res["n_closed"].sum())), "invested": float(res["invested"].mean()),
            "pos_per_year": float(res["n_pos"].mean() / M.years), "_ann": ann, "_af": af, "_ab": ab, "_a20": a20, "_mdd": mdd}


def acct_contrast(M, a: dict, b: dict, sa: dict, sb: dict, mdd_seeds: int = 200, mdd_B: int = 1000) -> dict:
    """계좌 묶음 a − b: 시드 평균 연 로그수익의 차이와 달 블록 범위(전체·앞·뒤·2020년·2020년 제외), 앞선 시드의 비율, 낙폭 차이."""
    AL, _D, _C = _engine()
    ma, mb_ = a["A"].mean(axis=0, dtype=np.float64), b["A"].mean(axis=0, dtype=np.float64)
    out = {}
    c = AL.boot_contrast(ma, mb_, M.boot_mat(), M.spy)
    out.update(d=c["d_ret"], d_lo=c["d_ret_lo"], d_hi=c["d_ret_hi"], d_se=c["d_ret_se"], mde=c["mde"], p_pos=c["p_pos"])
    for tag, (_nm, lo, hi) in (("front", PERIODS[0]), ("back", PERIODS[1])):
        m = sub_mask(M.ddates, lo, hi)
        cc = AL.boot_contrast(ma, mb_, M.sub_boot_mat(lo, hi), M.spy)       # 범위: 그 구간의 달만 다시 뽑는다(수익 분해와 같은 방식)
        out.update({f"d_{tag}": AL.ann((ma - mb_)[m], M.spy), f"d_{tag}_lo": cc["d_ret_lo"], f"d_{tag}_hi": cc["d_ret_hi"]})
    m20 = sub_mask(M.ddates, Y2020[1], Y2020[2])
    out["d_2020"] = AL.ann((ma - mb_)[m20], M.spy)
    out["d_ex2020"] = AL.ann((ma - mb_)[~m20], M.spy)
    n = min(len(sa["_ann"]), len(sb["_ann"]))
    out["seeds_ahead_paired"] = float((sa["_ann"][:n] > sb["_ann"][:n]).mean())
    ra = pd.Series(np.concatenate([sa["_ann"], sb["_ann"]])).rank().to_numpy()[:len(sa["_ann"])]
    out["seeds_ahead_all_pairs"] = float((ra.sum() - len(sa["_ann"]) * (len(sa["_ann"]) + 1) / 2) / (len(sa["_ann"]) * len(sb["_ann"])))
    out["d_mdd"] = float(sa["_mdd"].mean() - sb["_mdd"].mean())
    if mdd_seeds:
        mat, _lens = M.boot_mat()
        rng = np.random.default_rng(AL.BOOT_SEED)
        pick = rng.choice(len(mat), size=min(mdd_B, len(mat)), replace=False)
        na, nb = min(mdd_seeds, len(a["A"])), min(mdd_seeds, len(b["A"]))
        Aa = np.concatenate([a["A"][:na].astype(np.float64), np.zeros((na, 1))], axis=1)
        Ab = np.concatenate([b["A"][:nb].astype(np.float64), np.zeros((nb, 1))], axis=1)
        dm = np.empty(len(pick))
        for i, bi in enumerate(pick):
            ix = mat[bi]
            dm[i] = rows_mdd(Aa[:, ix]).mean() - rows_mdd(Ab[:, ix]).mean()
        out["d_mdd_lo"], out["d_mdd_hi"] = float(np.quantile(dm, 0.025)), float(np.quantile(dm, 0.975))
    return out


def spearman(a: np.ndarray, b: np.ndarray, min_n: int = 10) -> float:
    ok = np.isfinite(a) & np.isfinite(b)
    if ok.sum() < min_n:
        return float("nan")
    ra = pd.Series(a[ok]).rank().to_numpy()
    rb = pd.Series(b[ok]).rank().to_numpy()
    if ra.std() == 0 or rb.std() == 0:
        return float("nan")
    return float(np.corrcoef(ra, rb)[0, 1])


def month_key(dates) -> np.ndarray:
    d = pd.to_datetime(pd.Series(dates))
    return (d.dt.year * 100 + d.dt.month).to_numpy()


class BoundedDict(dict):
    """엔진의 경로 캐시(Market._paths) 자리에 넣는 사전: 항목이 cap 개를 넘으면 비운다(메모리를 묶어 두려는 것 — 값은 다시 계산된다)."""

    def __init__(self, cap: int):
        super().__init__()
        self.cap = int(cap)

    def __setitem__(self, k, v):
        if len(self) >= self.cap:
            self.clear()
        super().__setitem__(k, v)


def boot_mean_diff(a, b, B: int = 5000) -> dict:
    """시간 순으로 짝지은 두 값(달·신호일마다)의 평균 차이와 95% 범위(12개 묶음 원형 블록). NaN 인 짝은 뺀다."""
    AL, _D, _C = _engine()
    a, b = np.asarray(a, dtype=float), np.asarray(b, dtype=float)
    ok = np.isfinite(a) & np.isfinite(b)
    r = AL.boot_mean(a[ok] - b[ok], B=B)
    return {"d": r["mean"], "lo": r["lo"], "hi": r["hi"], "n": r["n"], "share_pos": float(((a[ok] - b[ok]) > 0).mean()) if ok.any() else float("nan")}


def period_of_dates(dates) -> dict:
    """신호일(또는 달) 배열 → {구간 이름: 마스크}. 앞(~2021-12)·뒤·2020년·2020년 제외."""
    d = pd.to_datetime(pd.Series(dates)).to_numpy(dtype="datetime64[ns]")
    front = d <= SPLIT
    y20 = (d > np.datetime64(Y2020[1])) & (d <= np.datetime64(Y2020[2]))
    return {"all": np.ones(len(d), dtype=bool), "front": front, "back": ~front, "y2020": y20, "ex2020": ~y20}
