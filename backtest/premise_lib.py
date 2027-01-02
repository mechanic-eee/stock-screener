#!/usr/bin/env python3
"""premise_lib.py — 전제 검증(한국 1부, 2027-01-02)의 공용 층. 네트워크 없음.

  · 큰 자료 폴더(--data 또는 환경변수 PREMISE_DATA): 받은 일봉(kr_ohlc/), 모은 봉(kr_panel/bars.parquet), 패널, 계좌 결과.
  · 달력·지수: 앞선 여섯 검증과 같은 파일(exports/wopt_bench.parquet, KOSPI 가격지수, 2026-12-22까지).
  · 시뮬레이터: 검증된 엔진을 **고치지 않고 상속**한다. PMarket ⊂ attr_lib.AMarket ⊂ tmsim_core.Market.
      시세를 전 종목으로 바꾸고 후보 목록을 밖에서 넣을 수 있게 한 것뿐이고, 포지션 경로(path)·계좌 재생(run_x)·
      묶음 계좌(sleeves)·달 블록 부트스트랩은 부모의 함수 그대로다.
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

import attr_lib as AL  # noqa: E402
import exit_data as D  # noqa: E402
import tmsim_core as C  # noqa: E402

MK = "KR"
LINES = ("me", "d08", "d15", "d22")
LINE_LABEL = {"me": "월말", "d08": "8일", "d15": "15일", "d22": "22일"}
BARS_FROM = pd.Timestamp("2017-01-01")          # 5년 + 30일 창(가장 이른 신호일 2022-06-30 → 2017-06-01)을 덮는다
MIN_HISTORY, STALE_DAYS = 252, 7                # 기존 패널(tmsim_panel.py)과 같다
FIVE_Y_DAYS = 5 * 365 + 30                      # 운영: 시세를 오늘 − (5×365 + 30)일부터 읽는다(prices._first_day)
LOOKBACK_BARS = 5 * 252                         # 운영 drawdown 필터: 마지막 1,260봉의 최고 종가
OLD_LIVE_START = pd.Timestamp("2021-04-26")     # 기존 시세 파일(prices_kr.parquet)의 첫 봉
OLD_DELI_START = pd.Timestamp("2017-01-02")     # 기존 상폐 파일의 첫 봉
SPLIT = np.datetime64("2024-12-31")             # 앞 구간의 마지막 날
PERIODS = AL.PERIODS["KR"]                      # 앞(2022-07~2024-12) · 뒤(2025-01~)
N_PICK = C.RANK_CUT                             # 신호일마다 뽑는 개수 = 운영의 상위 15
HZ = (60, 120, 250)
# 5년 고가 대비 하락률(%)로 나눈 모집단. (아래 끝 이상, 위 끝 미만)
UNIVERSES = {"U50": (50.0, np.inf), "U30": (30.0, 50.0), "U10": (10.0, 30.0), "U0": (-np.inf, 10.0),
             "NC": (-np.inf, 30.0), "UALL": (-np.inf, np.inf)}
U_LABEL = {"U50": "폭락(50% 이상)", "U30": "30 ~ 50%", "U10": "10 ~ 30%", "U0": "10% 미만", "NC": "덜 빠진 종목(30% 미만)",
           "UALL": "전 종목"}


def data_dir(arg: str | None = None) -> Path:
    p = arg or os.environ.get("PREMISE_DATA")
    if not p:
        raise SystemExit("큰 자료 폴더를 --data 또는 환경변수 PREMISE_DATA 로 준다")
    return Path(p)


def calendar() -> tuple[np.ndarray, np.ndarray]:
    b = pd.read_parquet(EXP / "wopt_bench.parquet")
    b = b[b["market"] == MK].sort_values("date")
    return pd.to_datetime(b["date"]).to_numpy(dtype="datetime64[ns]"), b["close"].to_numpy(dtype=float)


def signal_dates(line: str) -> list[pd.Timestamp]:
    """기존 패널과 같은 신호 날짜. 월말 54개(2022-06-30 ~ 2026-11-30), 8·15·22일 각 53개(2022-07 ~ 2026-11)."""
    if line == "me":
        return [pd.Timestamp(d) for d in pd.date_range("2022-06-30", "2026-11-30", freq="ME")]
    day = int(line[1:])
    return [pd.Timestamp(year=d.year, month=d.month, day=day) for d in pd.date_range("2022-07-01", "2026-11-30", freq="MS")]


def fy_asof(T) -> int:
    """backtest/dart_pit.fiscal_year_asof 와 같은 규칙: 그 회계연도 보고서는 다음 해 4월 1일부터 쓴다."""
    T = pd.Timestamp(T)
    return T.year - 1 if (T.month, T.day) >= (4, 1) else T.year - 2


def universe_mask(dd: np.ndarray, u: str) -> np.ndarray:
    lo, hi = UNIVERSES[u]
    return (dd >= lo) & (dd < hi)


# --------------------------------------------------------------------------- 봉
def load_universe(data: Path) -> pd.DataFrame:
    return pd.read_parquet(data / "universe" / "universe.parquet")


def load_bars(data: Path, columns: list[str] | None = None) -> pd.DataFrame:
    fp = data / "kr_panel" / "bars.parquet"
    if not fp.exists():
        raise SystemExit(f"모은 봉 없음: {fp} — 먼저 backtest/premise_bars.py 를 돌린다")
    return pd.read_parquet(fp, columns=columns)


class AllBars:
    """한 종목의 모든 봉(거래정지 봉 포함) — 기존 패널이 쓰던 '종가·거래량' 시계열과 같은 모양."""

    __slots__ = ("dates", "close", "volume")

    def __init__(self, dates, close, volume):
        self.dates, self.close, self.volume = dates, close, volume


def load_series(data: Path, tickers=None, cut: str | None = None) -> tuple[dict[str, AllBars], dict[str, D.Series]]:
    """({종목: 모든 봉}, {종목: 엔진용 시계열(거래정지 봉 제외, 운영 ATR 포함)}).
    cut 이 있으면 그 날짜 뒤의 봉을 버린다(미래 참조 점검용)."""
    df = load_bars(data)
    if tickers is not None:
        df = df[df["ticker"].isin(set(tickers))]
    if cut is not None:
        df = df[df["date"] <= pd.Timestamp(cut)]
    allb, ser = {}, {}
    for t, g in df.groupby("ticker", sort=False, observed=True):
        t = str(t)
        allb[t] = AllBars(g["date"].to_numpy(dtype="datetime64[ns]"), g["close"].to_numpy(dtype=float), g["volume"].to_numpy(dtype=float))
        s = D.Series(t, g)
        if len(s.dates):
            ser[t] = s
    del df
    return allb, ser


# --------------------------------------------------------------------------- 시뮬레이터(상속)
class PMarket(AL.AMarket):
    """attr_lib.AMarket 의 계좌·경로·묶음·부트스트랩을 그대로 쓰되, 시세와 후보 목록을 밖에서 넣는다.

    부모의 __init__ 은 부르지 않는다(그쪽은 기존 캐시의 시세·패널을 읽는다). 대신 tmsim_core.Market.__init__ 이 만드는
    속성(달력·지수·200일선 레짐·끝 가드)을 같은 식으로 만든다.
    """

    def __init__(self, series: dict, cal: np.ndarray | None = None, bench: np.ndarray | None = None):  # noqa: D401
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
        self._paths: dict = {}
        self._bm: dict = {}
        self._pcache: dict = {}
        self.bench_tr, self.index_name = self.bench.copy(), "KOSPI(배당 제외)"
        self.day = None

    def set_dates(self, rdates: list[pd.Timestamp]) -> "PMarket":
        self._paths.clear()
        self._bm.clear()
        self.dates = [pd.Timestamp(T) for T in rdates]
        self.cp = [int(np.searchsorted(self.cal, np.datetime64(T), side="right")) - 1 for T in self.dates]
        self.kof = {d: k for k, d in enumerate(self.dates)}
        self.d0 = self.cp[0]
        self.ddates = self.cal[self.d0:]
        self.years = float((self.ddates[-1] - self.ddates[0]) / np.timedelta64(1, "D")) / 365.25
        self.spy = (len(self.ddates) - 1) / self.years
        self.top = [[] for _ in self.dates]
        self.pool = [[] for _ in self.dates]
        return self

    def set_line(self, line: str) -> "PMarket":       # 부모의 set_line(패널 읽기)을 쓰지 않는다
        self.line = line
        return self.set_dates(signal_dates(line))

    def cand(self, ticker: str, k: int, rank: int = 0, L: float = float("nan")):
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

    def front_back(self) -> tuple[np.ndarray, np.ndarray]:
        """일별 로그수익(길이 n−1)의 앞 구간(~2024-12-31)·뒤 구간 마스크."""
        m = self.ddates[1:] <= SPLIT
        return m, ~m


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
FUND4 = list(D.FUND4)
ATR_GATE = C.ATR_GATE
SMALL_POOL = 3 * N_PICK


def load_feat(data: Path, line: str, with_fund: bool = True, with_tgt: bool = False, fund_name: str = "fund.parquet") -> pd.DataFrame:
    """줄 하나의 패널. with_fund: 재무 신호를 두 가지로 붙인다.
      f_*  신호일의 회계연도 Y로 붙인 것(기존 패널과 같은 방식 — 캐시에 있으면 쓴다)
      c_*  마지막으로 분기말 후보였던 때의 회계연도 Yc로 붙인 것(사전 등록 Q2-lite의 '깨끗한' 재무). stale = Y − Yc
    gate = 엔진이 살 수 있음 & 운영 ATR% ≤ 8 (모든 모집단에 같은 게이트).
    fund_name: 재무 파일(1부 = 기존 캐시만의 fund.parquet, 2부 = 새 캐시를 더한 fund_<tag>.parquet)."""
    from screener import scoring

    f = pd.read_parquet(data / "kr_panel" / f"feat_{line}.parquet")
    f["gate"] = f["eng_ok"] & (f["atr_pct"] <= ATR_GATE)
    f["dd_score"] = [float(scoring.drawdown_score(x)) for x in f["dd"]]
    if with_fund:
        fund = pd.read_parquet(data / "kr_panel" / fund_name)
        cols = {f"_score_{k}": f"s_{k}" for k in FUND4}
        cols.update({"_val_altman_z": "v_altman_z", "_val_piotroski": "v_piotroski", "fund_period": "period"})
        fu = fund[["ticker", "Y", *cols]].rename(columns=cols)
        a = f.merge(fu.rename(columns={c: f"f_{c}" for c in cols.values()}), on=["ticker", "Y"], how="left")
        b = fu.rename(columns={"Y": "Yc", **{c: f"c_{c}" for c in cols.values()}})
        b["Yc"] = b["Yc"].astype(float)
        f = a.merge(b, on=["ticker", "Yc"], how="left")
        f["stale"] = f["Y"] - f["Yc"]
        w = D.l_weights()
        for pre in ("f", "c"):
            f[f"{pre}_fund4"] = f[[f"{pre}_s_{k}" for k in FUND4]].notna().all(axis=1)
            S = np.column_stack([f["dd_score"].to_numpy(float), f["atr_score"].to_numpy(float)]
                                + [f[f"{pre}_s_{k}"].to_numpy(float) for k in FUND4])
            f[f"{pre}_L"] = C.WL.composite(S, w)
            f[f"{pre}_Lx"] = C.WL.composite(S[:, 1:], w[1:])
            f[f"{pre}_distress"] = (f[f"{pre}_v_altman_z"] < C.ALT_FLOOR) & (f[f"{pre}_v_piotroski"] <= C.PIO_FLOOR)
    if with_tgt:
        t = pd.read_parquet(data / "kr_panel" / f"tgt_{line}.parquet")
        f = f.merge(t.drop(columns=["k"]), on=["ticker", "date"], how="left")
    f["front"] = f["date"] <= pd.Timestamp("2024-12-31")
    return f


def cands_of(rows: pd.DataFrame, rank_col: str | None = None, score_col: str | None = None) -> list:
    """패널 행들 → 엔진 후보(C.Cand) 목록. rows 는 eng_ok 인 행이어야 한다. 종목코드 순(무작위 뽑기가 재현되도록)."""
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


def ranked_lists(f: pd.DataFrame, mask: np.ndarray, score: str, n_dates: int, top: int = N_PICK, ascending: bool = False) -> list[list]:
    """조건에 드는 행을 점수 순(같으면 종목코드 순)으로 세워 앞의 top 개."""
    out: list[list] = [[] for _ in range(n_dates)]
    sub = f[mask & f[score].notna().to_numpy()]
    for k, g in sub.groupby("k", sort=True):
        g = g.sort_values([score, "ticker"], ascending=[ascending, True]).head(top)
        out[int(k)] = [C.Cand(r.ticker, i + 1, float(getattr(r, score)), int(r.si), int(r.ei), float(r.atr), float(r.atr_pct))
                       for i, r in enumerate(g.itertuples())]
    return out


def run_accounts(M: "PMarket", pools: list[list], seeds: int, n_fn=None) -> dict:
    """무작위 계좌 seeds 개(운영 규칙 B0). 반환: 일별 로그수익 행렬(float32)과 계좌별 개수들.
    n_fn(k) 가 있으면 신호일 k에 뽑는 개수(순위 계좌와 같은 개수로 맞출 때)."""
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
        r = M.run_x(AL.B0, pk)
        A[s] = np.diff(np.log(r["equity"]))
        npos[s], nstop[s], nclosed[s], inv[s] = r["n_pos"], r["n_stop"], r["n_closed"], r["invested_mean"]
    return {"A": A, "n_pos": npos, "n_stop": nstop, "n_closed": nclosed, "invested": inv}


def acct_summary(M: "PMarket", res: dict) -> dict:
    """무작위 계좌 묶음의 수준: 연 로그수익(전체·앞·뒤), 낙폭, 손절 비율, 투자 비중, 한 해 포지션 수."""
    A = res["A"].astype(np.float64)
    mf, mb = M.front_back()
    ann = A.sum(axis=1) / M.years
    af = A[:, mf].sum(axis=1) / (mf.sum() / M.spy)
    ab = A[:, mb].sum(axis=1) / (mb.sum() / M.spy)
    mdd = rows_mdd(A)
    return {"ann_mean": float(ann.mean()), "ann_med": float(np.median(ann)), "ann_p05": float(np.quantile(ann, 0.05)),
            "ann_p95": float(np.quantile(ann, 0.95)), "ann_sd": float(ann.std(ddof=1)), "cagr_of_mean": float(np.expm1(ann.mean())),
            "ann_front": float(af.mean()), "ann_back": float(ab.mean()), "mdd_mean": float(mdd.mean()), "mdd_med": float(np.median(mdd)),
            "stop_share": float(res["n_stop"].sum() / max(1.0, res["n_closed"].sum())), "invested": float(res["invested"].mean()),
            "pos_per_year": float(res["n_pos"].mean() / M.years), "_ann": ann, "_af": af, "_ab": ab, "_mdd": mdd}


def acct_contrast(M: "PMarket", a: dict, b: dict, sa: dict, sb: dict, mdd_seeds: int = 200, mdd_B: int = 1000) -> dict:
    """계좌 묶음 a − b: 시드 평균 연 로그수익의 차이와 달 블록 범위(전체·앞·뒤), 앞선 시드의 비율, 낙폭 차이."""
    ma, mb_ = a["A"].mean(axis=0, dtype=np.float64), b["A"].mean(axis=0, dtype=np.float64)
    out = {}
    c = AL.boot_contrast(ma, mb_, M.boot_mat(), M.spy)
    out.update(d=c["d_ret"], d_lo=c["d_ret_lo"], d_hi=c["d_ret_hi"], d_se=c["d_ret_se"], mde=c["mde"], p_pos=c["p_pos"])
    for nm, lo, hi in PERIODS:
        tag = "front" if lo < "2024" else "back"
        m = AL.sub_mask(M.ddates, lo, hi)
        cc = AL.boot_contrast(ma, mb_, M.sub_boot_mat(lo, hi), M.spy)       # 범위: 그 구간의 달만 다시 뽑는다(수익 분해와 같은 방식)
        out.update({f"d_{tag}": AL.ann((ma - mb_)[m], M.spy), f"d_{tag}_lo": cc["d_ret_lo"], f"d_{tag}_hi": cc["d_ret_hi"]})
    n = min(len(sa["_ann"]), len(sb["_ann"]))
    out["seeds_ahead_paired"] = float((sa["_ann"][:n] > sb["_ann"][:n]).mean())
    ra = pd.Series(np.concatenate([sa["_ann"], sb["_ann"]])).rank().to_numpy()[:len(sa["_ann"])]
    out["seeds_ahead_all_pairs"] = float((ra.sum() - len(sa["_ann"]) * (len(sa["_ann"]) + 1) / 2) / (len(sa["_ann"]) * len(sb["_ann"])))
    out["d_mdd"] = float(sa["_mdd"].mean() - sb["_mdd"].mean())
    if mdd_seeds:
        mat, _lens = M.boot_mat()
        rng = np.random.default_rng(AL.BOOT_SEED)
        pick = rng.choice(len(mat), size=min(mdd_B, len(mat)), replace=False)
        Aa = np.concatenate([a["A"][:mdd_seeds].astype(np.float64), np.zeros((min(mdd_seeds, len(a["A"])), 1))], axis=1)
        Ab = np.concatenate([b["A"][:mdd_seeds].astype(np.float64), np.zeros((min(mdd_seeds, len(b["A"])), 1))], axis=1)
        dm = np.empty(len(pick))
        for i, bi in enumerate(pick):
            ix = mat[bi]
            dm[i] = rows_mdd(Aa[:, ix]).mean() - rows_mdd(Ab[:, ix]).mean()
        out["d_mdd_lo"], out["d_mdd_hi"] = float(np.quantile(dm, 0.025)), float(np.quantile(dm, 0.975))
    return out


# --------------------------------------------------------------------------- 통계
def rows_mdd(R: np.ndarray) -> np.ndarray:
    c = np.concatenate([np.zeros((R.shape[0], 1)), np.cumsum(R, axis=1, dtype=np.float64)], axis=1)
    return 1.0 - np.exp(-(np.maximum.accumulate(c, axis=1) - c).max(axis=1))


def spearman(a: np.ndarray, b: np.ndarray) -> float:
    ok = np.isfinite(a) & np.isfinite(b)
    if ok.sum() < 10:
        return float("nan")
    ra = pd.Series(a[ok]).rank().to_numpy()
    rb = pd.Series(b[ok]).rank().to_numpy()
    if ra.std() == 0 or rb.std() == 0:
        return float("nan")
    return float(np.corrcoef(ra, rb)[0, 1])


def month_key(dates) -> np.ndarray:
    d = pd.to_datetime(pd.Series(dates))
    return (d.dt.year * 100 + d.dt.month).to_numpy()
