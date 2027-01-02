#!/usr/bin/env python3
"""select_lib.py — 선별 지표 탐색(2027-01-02)의 공용 층. 네트워크 없음.

사전 등록: exports/select_prereg_2027-01-02.md

  · 자료: 전제 검증이 만든 큰 자료 폴더(--data 또는 환경변수 PREMISE_DATA)의 kr_panel/·us_panel/ 을 **읽기만** 한다.
    이 연구가 새로 만드는 큰 파일은 그 폴더의 kr_select/·us_select/ 아래에만 쓴다.
  · 엔진: 전제 검증의 공용 층(premise_lib / premise_us_lib)을 고치지 않고 불러 쓴다.
  · 두 시장의 패널을 같은 열 이름으로 맞춘다(load_base). 결과 변수는 with_tgt=True 일 때만 붙인다 —
    신호를 만드는 스크립트(select_price·select_fund_*·select_panel)는 결과 변수를 읽지 않는다.
"""
from __future__ import annotations

import os
import socket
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

MARKETS = ("KR", "US")
LINES = ("me", "d08", "d15", "d22")
LINE_LABEL = {"me": "월말", "d08": "8일", "d15": "15일", "d22": "22일"}
SPLIT = {"KR": pd.Timestamp("2024-12-31"), "US": pd.Timestamp("2021-12-31")}       # 발견 표본의 마지막 신호일
HOLD_START = {"KR": pd.Timestamp("2025-01-01"), "US": pd.Timestamp("2022-01-01")}
INDEX_NAME = {"KR": "KOSPI", "US": "S&P 500(배당 포함)"}
N_PICK = 15
MIN_NAMES = 30            # 신호일마다 그 신호가 있는 종목이 이만큼은 있어야 통계를 낸다
MIN_COVER = 0.30          # 가용률이 이보다 낮으면 "시험 못 함"
CAP_R = 10.0
BOOT_B, BOOT_BLOCK = 5000, 12

# 하락률(%)로 나눈 모집단: (아래 끝 이상, 위 끝 미만)
UNIV = {"U50": (50.0, np.inf), "U30": (30.0, 50.0), "NC": (-np.inf, 30.0), "UALL": (-np.inf, np.inf),
        "D30": (30.0, np.inf), "U5075": (50.0, 75.0)}
U_LABEL = {"U50": "폭락(50% 이상)", "U30": "30 ~ 50%", "NC": "덜 빠진 종목(30% 미만)", "UALL": "전 종목",
           "D30": "30% 이상 하락", "U5075": "50 ~ 75% 하락"}

# 후보 신호 30개: (키, 기대 부호, 출처, 이름) — 사전 등록 §4 의 순서 그대로
SIGNALS = [
    ("dd", -1, "가", "5년 고가 대비 하락률"),
    ("atr_pct", -1, "가", "운영 ATR%"),
    ("s_fund", +1, "가", "펀더멘털 점수"),
    ("altman", +1, "가", "Altman Z''"),
    ("piotroski", +1, "가", "Piotroski F"),
    ("gp_assets", +1, "가", "매출총이익 ÷ 총자산"),
    ("rs_63", +1, "가", "상대강도(63봉)"),
    ("vs_ma200", +1, "가", "200일선 대비"),
    ("macd_hist", +1, "가", "MACD 히스토그램 ÷ 종가"),
    ("rsi14", -1, "가", "RSI(14)"),
    ("bb_pctb", -1, "가", "볼린저 %B"),
    ("vol_surge", -1, "가", "거래량 급증(5봉 ÷ 60봉)"),
    ("obv_30", -1, "가", "OBV 변화(30봉)"),
    ("share_chg", -1, "가·다", "주식수 변화(전년 대비)"),
    ("accruals", -1, "가", "발생액 ÷ 총자산"),
    ("roic", +1, "나", "ROIC"),
    ("int_cover", +1, "나", "이자보상배율"),
    ("op_margin", +1, "나", "영업이익률"),
    ("op_margin_chg", +1, "나", "영업이익률 변화"),
    ("psr", -1, "나", "PSR(시가총액 ÷ 매출)"),
    ("ey", +1, "나", "이익수익률"),
    ("cfo_yield", +1, "나", "현금흐름 수익률"),
    ("mom_12_1", +1, "다", "12-1 모멘텀"),
    ("ret_1m", -1, "다", "최근 1개월 수익(되돌림)"),
    ("hi52", +1, "다", "52주 고가 근접"),
    ("ret_6m", +1, "다", "6개월 수익"),
    ("vol250", -1, "다", "250일 변동성"),
    ("asset_growth", -1, "다", "자산 성장률"),
    ("size_tv", +1, "다", "규모(거래대금)"),
    ("earn_growth", +1, "다", "이익 성장(영업이익 변화 ÷ 전년 자산)"),
]
SIG_KEYS = [s[0] for s in SIGNALS]
SIG_SIGN = {s[0]: s[1] for s in SIGNALS}
SIG_LABEL = {s[0]: s[3] for s in SIGNALS}
SIG_SRC = {s[0]: s[2] for s in SIGNALS}
CONTAMINATED = ("dd", "size_tv")                 # 전체 기간에서 이미 본 신호 — 합성에 넣지 않는다
REF_SIGNALS = [("L", +1, "참고", "지금의 점수 L"), ("Lx", +1, "참고", "하락률 항을 뺀 점수 Lx")]
EXPLORE_SIGNALS = [("beta250", -1, "탐색", "베타(250봉)")]
VALUE_KEYS = ("psr", "ey", "cfo_yield")
PRICE_KEYS = ("dd", "atr_pct", "rs_63", "vs_ma200", "macd_hist", "rsi14", "bb_pctb", "vol_surge", "obv_30", "mom_12_1", "ret_1m",
              "hi52", "ret_6m", "vol250", "size_tv")


def block_network() -> None:
    """이 연구의 스크립트는 로컬 자료만 읽는다. 실수로라도 연결을 열지 못하게 막아 둔다."""
    def _no(*a, **k):
        raise RuntimeError("select: 네트워크 차단(로컬 자료만 읽는다)")
    socket.socket.connect = _no          # type: ignore[assignment]
    socket.create_connection = _no       # type: ignore[assignment]


def data_dir(arg: str | None = None) -> Path:
    p = arg or os.environ.get("PREMISE_DATA")
    if not p:
        raise SystemExit("큰 자료 폴더를 --data 또는 환경변수 PREMISE_DATA 로 준다")
    return Path(p)


def sel_dir(data: Path, mk: str) -> Path:
    d = data / f"{mk.lower()}_select"
    d.mkdir(parents=True, exist_ok=True)
    return d


def lib(mk: str):
    """그 시장의 전제 검증 공용 층(모듈). 미국은 총수익지수 파일이 exports/exit_ohlc_cache/struct_in/ 에 있어야 한다."""
    if mk == "KR":
        import premise_lib as PL
    else:
        import premise_us_lib as PL
        fp = EXP / "exit_ohlc_cache" / "struct_in" / "us_IDX_SP500TR.parquet"
        if not fp.exists():                                   # 저장소 밖에 둔 사본에서 가져온다(작은 파일, git 제외 경로)
            src = data_dir() / "us_select" / "us_IDX_SP500TR.parquet"
            if not src.exists():
                raise SystemExit(f"총수익지수 없음: {fp} (독립 검증의 audit_05_fetch_independent.py --what index 가 받은 파일)")
            fp.parent.mkdir(parents=True, exist_ok=True)
            fp.write_bytes(src.read_bytes())
    return PL


def umask(dd: np.ndarray, u: str) -> np.ndarray:
    lo, hi = UNIV[u]
    return (dd >= lo) & (dd < hi)


def month_key(dates) -> np.ndarray:
    d = pd.to_datetime(pd.Series(dates))
    return (d.dt.year * 100 + d.dt.month).to_numpy()


# --------------------------------------------------------------------------- 패널(두 시장 같은 열 이름)
def load_base(data: Path, mk: str, line: str, with_tgt: bool = False) -> pd.DataFrame:
    """전제 검증의 패널을 같은 열 이름으로. with_tgt=True 면 결과 변수(전제 검증이 만든 tgt_<줄>.parquet)를 붙인다.

    공통 열: ticker, date, k, line, dd, gate(가격 게이트), fund4, distress, gate_f(재무 게이트 = 풀 F), eng_ok, si, ei, atr, atr_pct,
             L, Lx, disc(발견 표본인가), emb(250거래일 창이 발견 기간 안에서 끝나는가)
    결과 변수: ret60·ret120·ret250(손절 없는 종가 수익), idx60·idx120·idx250(같은 창의 지수), R(운영 출구의 실현 손익), Rhold,
             stop250, stop60, ok60(60거래일이 지났는가), complete(250거래일 창이 끝났는가), r_unit, wR(비중 15% 상한을 반영한 R),
             R10 = min(R, 10), wR10 = min(wR, 10)
    """
    PL = lib(mk)
    if mk == "KR":
        f = PL.load_feat(data, line, with_fund=True, with_tgt=with_tgt, fund_name="fund_p2.parquet").reset_index(drop=True)
        f = f.rename(columns={"f_fund4": "fund4", "f_distress": "distress", "f_L": "L", "f_Lx": "Lx"})
        f["gate_f"] = f["gate"].to_numpy() & f["fund4"].to_numpy() & ~f["distress"].to_numpy()
        if with_tgt:
            f = f.rename(columns={"c2c_60": "ret60", "c2c_120": "ret120", "c2c_250": "ret250", "idx_60": "idx60", "idx_120": "idx120",
                                  "idx_250": "idx250", "op_R": "R", "hold_R": "Rhold", "p_trig_2.5": "trig", "p_entry": "entry",
                                  "p_ret_2.5": "ret_stop", "p_hold_ret": "hold_ret"})
            f["complete"] = (f["p_complete"] == 1.0).to_numpy()
            f["stop250"] = f["p_stop_2.5"].astype(float)
            f["r_unit"] = 2.5 * f["atr"].to_numpy(float) / f["entry"].to_numpy(float)
    else:
        f = PL.load_feat(data, line, with_tgt=with_tgt).reset_index(drop=True)
        if with_tgt:
            f = f.rename(columns={"c2c_60": "ret60", "c2c_120": "ret120", "c2c_250": "ret250", "idx_60": "idx60", "idx_120": "idx120",
                                  "idx_250": "idx250", "R_stop": "R", "R_hold": "Rhold"})
            f["complete"] = f["complete"].fillna(False).astype(bool).to_numpy() & f["eng_ok"].to_numpy()
            f["stop250"] = np.where(f["eng_ok"].to_numpy(), f["stop"].astype(float), np.nan)
    f["line"] = line
    f["disc"] = (f["date"] <= SPLIT[mk]).to_numpy()
    cal, _b = PL.calendar()
    cp = np.searchsorted(cal, f["date"].to_numpy(dtype="datetime64[ns]"), side="right") - 1
    end = cp + 250
    okw = end <= len(cal) - 1
    f["emb"] = okw & (cal[np.minimum(end, len(cal) - 1)] <= np.datetime64(SPLIT[mk]))
    if with_tgt:
        trig = f["trig"].to_numpy(float)
        f["stop60"] = np.where(np.isfinite(f["stop250"].to_numpy(float)), ((f["stop250"].to_numpy(float) == 1.0) & (trig >= 0) & (trig < 60)).astype(float), np.nan)
        f["ok60"] = f["ret60"].notna().to_numpy() & f["eng_ok"].to_numpy()
        ru = f["r_unit"].to_numpy(float)
        R = f["R"].to_numpy(float)
        f["wR"] = R * np.minimum(1.0, 15.0 * ru)               # 비중 상한 15% ÷ 위험 1% = 15 → 위험이 1%에 못 미치는 만큼 줄인다
        f["R10"] = np.minimum(R, CAP_R)
        f["wR10"] = np.minimum(f["wR"].to_numpy(float), CAP_R)
    return f


def load_panel(data: Path, mk: str, line: str, with_tgt: bool = False, tag: str = "") -> pd.DataFrame:
    """load_base + 이 연구의 신호(select_panel.py 가 만든 sig_<줄>.parquet)."""
    f = load_base(data, mk, line, with_tgt=with_tgt)
    s = pd.read_parquet(sel_dir(data, mk) / f"sig_{line}{tag}.parquet")
    dup = [c for c in s.columns if c in f.columns and c not in ("ticker", "date")]
    f = f.drop(columns=dup).merge(s, on=["ticker", "date"], how="left", validate="one_to_one")
    return f


# --------------------------------------------------------------------------- 통계
def boot_index(n: int, B: int = BOOT_B, block: int = BOOT_BLOCK) -> np.ndarray:
    import attr_lib as AL

    return AL.boot_index(n, B, block)


def boot(x, B: int = BOOT_B, block: int = BOOT_BLOCK) -> dict:
    """달 시계열 x 의 평균, 95%·90% 범위, 양측 유의확률(12개월 원형 블록 — attr_lib.boot_index 와 같은 재표본), 양(+)인 달의 비율."""
    x = np.asarray(x, dtype=float)
    x = x[np.isfinite(x)]
    n = len(x)
    out = {"mean": np.nan, "lo": np.nan, "hi": np.nan, "lo90": np.nan, "hi90": np.nan, "p": np.nan, "se": np.nan, "n": n, "pos": np.nan}
    if n == 0:
        return out
    out["mean"], out["pos"] = float(x.mean()), float((x > 0).mean())
    if n < 3:
        return out
    m = x[boot_index(n, B, block)].mean(axis=1)
    q = np.quantile(m, [0.025, 0.975, 0.05, 0.95])
    p = 2.0 * min(float((m <= 0).mean()), float((m >= 0).mean()))
    out.update(lo=float(q[0]), hi=float(q[1]), lo90=float(q[2]), hi90=float(q[3]), p=float(min(1.0, max(p, 1.0 / B))), se=float(m.std(ddof=1)))
    return out


def bh(p) -> np.ndarray:
    """Benjamini–Hochberg q값. NaN 은 그대로 둔다."""
    p = np.asarray(p, dtype=float)
    q = np.full(len(p), np.nan)
    ok = np.isfinite(p)
    m = int(ok.sum())
    if m == 0:
        return q
    idx = np.flatnonzero(ok)
    order = idx[np.argsort(p[idx])]
    ranked = p[order] * m / np.arange(1, m + 1)
    ranked = np.minimum.accumulate(ranked[::-1])[::-1]
    q[order] = np.minimum(ranked, 1.0)
    return q


def rank_avg(x: np.ndarray) -> np.ndarray:
    return pd.Series(x).rank().to_numpy()


def spearman(a: np.ndarray, b: np.ndarray, min_n: int = 10) -> float:
    ok = np.isfinite(a) & np.isfinite(b)
    if ok.sum() < min_n:
        return float("nan")
    ra, rb = rank_avg(a[ok]), rank_avg(b[ok])
    sa, sb = ra.std(), rb.std()
    if sa == 0 or sb == 0:
        return float("nan")
    return float(((ra - ra.mean()) * (rb - rb.mean())).mean() / (sa * sb))


def norm_ppf(u: np.ndarray) -> np.ndarray:
    """표준정규의 역함수(Acklam 근사, 상대 오차 1e-9 안팎) — scipy 없이."""
    u = np.asarray(u, dtype=float)
    a = [-3.969683028665376e+01, 2.209460984245205e+02, -2.759285104469687e+02, 1.383577518672690e+02, -3.066479806614716e+01, 2.506628277459239e+00]
    b = [-5.447609879822406e+01, 1.615858368580409e+02, -1.556989798598866e+02, 6.680131188771972e+01, -1.328068155288572e+01]
    c = [-7.784894002430293e-03, -3.223964580411365e-01, -2.400758277161838e+00, -2.549732539343734e+00, 4.374664141464968e+00, 2.938163982698783e+00]
    d = [7.784695709041462e-03, 3.224671290700398e-01, 2.445134137142996e+00, 3.754408661907416e+00]
    out = np.full(u.shape, np.nan)
    lo, hi = u < 0.02425, u > 1 - 0.02425
    mid = ~(lo | hi) & np.isfinite(u)
    if lo.any():
        q = np.sqrt(-2 * np.log(u[lo]))
        out[lo] = (((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / ((((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1)
    if hi.any():
        q = np.sqrt(-2 * np.log(1 - u[hi]))
        out[hi] = -(((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / ((((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1)
    if mid.any():
        q = u[mid] - 0.5
        r = q * q
        out[mid] = (((((a[0] * r + a[1]) * r + a[2]) * r + a[3]) * r + a[4]) * r + a[5]) * q / (((((b[0] * r + b[1]) * r + b[2]) * r + b[3]) * r + b[4]) * r + 1)
    return out


# --------------------------------------------------------------------------- 합성 점수(사전 등록 §8)
def comp_members() -> dict:
    """발견 표본에서 통과한 신호로 정해지는 합성의 구성원. select_stats.py 가 쓴 통과 목록(덜 빠진 종목 풀 F)을 읽는다.
    K_KR = 한국에서 통과한 것, K_US = 미국에서 통과한 것, K_BOTH = 두 시장 모두에서 통과한 것. dd·size_tv 는 통과해도 넣지 않는다.
    해당 신호가 없는 합성은 만들지 않는다(사전에서 빠진다)."""
    import json

    kr = json.loads((EXP / "select_pass_KR.json").read_text(encoding="utf-8"))["NC"]["eligible_for_composite"]
    us = json.loads((EXP / "select_pass_US.json").read_text(encoding="utf-8"))["NC"]["eligible_for_composite"]
    out = {"K_KR": [k for k in SIG_KEYS if k in kr], "K_US": [k for k in SIG_KEYS if k in us],
           "K_BOTH": [k for k in SIG_KEYS if k in kr and k in us]}
    return {k: v for k, v in out.items() if v}


def add_composites(f: pd.DataFrame, members: dict, universes=("NC", "UALL")) -> pd.DataFrame:
    """합성 점수 열 comp_<합성>_<모집단> 을 붙인다. 신호일마다, 순위를 매기는 집합(그 모집단에서 재무 네 신호가 있는 패널 행) 안에서
    각 신호에 기대 부호를 곱해 평균순위를 매기고 정규 점수 z = Φ⁻¹((순위 − 0.5) ÷ n) 로 바꾼 뒤, 있는 것들을 동일가중 평균한다.
    구성원의 절반 이상(올림)이 있어야 값이 있다."""
    f = f.copy()
    dd = f["dd"].to_numpy(float)
    f4 = f["fund4"].to_numpy(bool)
    need = sorted({k for v in members.values() for k in v})
    for u in universes:
        rs = umask(dd, u) & f4
        sub = f.loc[rs, ["k"] + need].copy()
        Z = {}
        for k in need:
            x = sub[k] * SIG_SIGN[k]
            g = x.groupby(sub["k"])
            r, n = g.rank(method="average"), g.transform("count")
            Z[k] = pd.Series(norm_ppf(((r - 0.5) / n).to_numpy(float)), index=sub.index)
        for name, keys in members.items():
            M = np.column_stack([Z[k].to_numpy(float) for k in keys])
            cnt = np.isfinite(M).sum(axis=1)
            with np.errstate(invalid="ignore"):
                val = np.where(cnt >= int(np.ceil(len(keys) / 2.0)), np.nansum(M, axis=1) / np.maximum(cnt, 1), np.nan)
            col = np.full(len(f), np.nan)
            col[np.flatnonzero(rs)] = val
            f[f"comp_{name}_{u}"] = col
    return f


def top_flags(f: pd.DataFrame, score: str, rank_mask: np.ndarray, ok_mask: np.ndarray, top: int = N_PICK) -> np.ndarray:
    """전제 검증의 자르는 순서 그대로: rank_mask 인 행을 점수 순(같으면 종목코드 순)으로 top 위까지 자른 뒤 ok_mask(게이트 통과)인 것만 참."""
    sub = f[rank_mask & f[score].notna().to_numpy()]
    head = sub.sort_values(["k", score, "ticker"], ascending=[True, False, True]).groupby("k", sort=False).head(top)
    flag = np.zeros(len(f), dtype=bool)
    flag[f.index.get_indexer(head.index)] = True
    return flag & ok_mask
