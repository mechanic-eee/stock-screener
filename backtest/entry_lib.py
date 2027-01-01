#!/usr/bin/env python3
"""entry_lib.py — 진입 조건 검증(2027-01-01)의 공용 함수. 네트워크 없음, 운영 코드 변경 없음.

사전 등록: exports/entry_prereg_2027-01-01.md

  후보(행)   = 월말 패널(tmsim_panel)에서 펀더 4신호가 있고 순위(L)가 매겨지며 다음 거래일에 살 수 있는 종목.
               게이트 통과 여부(ATR% ≤ 8, 부도 이중확인)는 열로 남긴다. `pool` = 계좌 시뮬레이터의 무작위 풀과 같은 집합,
               `top15` = 시뮬레이터가 순위대로 사는 후보와 같은 집합(build_candidates 가 tmsim_core 와 대조한다).
  특징(열)   = 신호 봉(T 이하 마지막 거래 봉)까지의 가격·거래량만으로 계산한다. 재무는 패널이 이미 시점 고정으로 붙였다.
  목표(열)   = entry_targets.py 가 따로 만든다(사전 등록을 커밋한 뒤에만 계산한다).
  통계       = 날짜별 순위상관(IC), 상·하위 3분위 차이, 달 블록 부트스트랩, Newey-West t.

tmsim_*.py 는 고치지 않고 불러 쓴다.
"""
from __future__ import annotations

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


def _no_network(*a, **k):
    raise RuntimeError("entry_*: 네트워크 차단(로컬 캐시만 읽는다)")


socket.socket.connect = _no_network          # type: ignore[assignment]
socket.create_connection = _no_network       # type: ignore[assignment]

import exit_data as D  # noqa: E402
import tmsim_core as C  # noqa: E402
import wopt_lib as WL  # noqa: E402

OUT = C.TM / "entry"                               # 중간 산출물(parquet) — git 제외 폴더
SPLIT = pd.Timestamp("2024-12-31")                 # 신호 월말이 이 날짜 이하 = 발견 표본, 그 뒤 = 보류 표본
LOOKBACK = 5 * 252
MKS = ("KR", "US")
BOOT_B, BOOT_BLOCK, BOOT_SEED = 5000, 12, 20270101

PANEL_KEEP = ["ticker", "date", "pos", "ended", "delisted_file", "close_T", "turnover20", "drawdown_pct", "fund_period",
              "capital_impairment", "raw_revenue_yoy", "raw_op_margin", "raw_debt_to_equity", "raw_f_score", "raw_altman_z",
              "raw_gross_profitability", "raw_share_change_yoy", "_score_drawdown", "_score_atr_risk", "_val_atr_risk",
              "_score_fundamental", "_score_altman_z", "_val_altman_z", "_score_piotroski", "_val_piotroski",
              "_score_gross_profit", "_score_share_issuance"]


def sample_of(dates) -> np.ndarray:
    d = pd.to_datetime(pd.Series(dates))
    return np.where(d <= SPLIT, "disc", "hold")


# --------------------------------------------------------------------------- 후보
def build_candidates(M: C.Market) -> tuple[pd.DataFrame, dict]:
    """tmsim_core.Market._build 와 같은 규칙으로 후보 표를 만든다(게이트 탈락도 열로 남긴다).

    반환 (cand, check). check = 시뮬레이터의 pool·top 과 종목 집합이 날짜마다 같은지."""
    p = pd.read_parquet(C.TM / f"panel_{M.mk}.parquet")
    p["date"] = pd.to_datetime(p["date"])
    S = p[[f"_score_{k}" for k in D.L_KEYS]].to_numpy(dtype=float)
    p["L"] = WL.composite(S, D.l_weights())
    p["fund4"] = p[[f"_score_{k}" for k in D.FUND4]].notna().all(axis=1).to_numpy()
    n_cohort = p.groupby("date").size()
    q = p[p["fund4"] & p["L"].notna()].sort_values(["date", "L", "ticker"], ascending=[True, False, True]).copy()
    q["rank"] = q.groupby("date").cumcount() + 1
    n_fund4 = q.groupby("date").size()
    kof = {T: k for k, T in enumerate(M.dates)}
    rows, dropped = [], {"no_series": 0, "stale": 0, "no_entry": 0}
    for r in q[PANEL_KEEP + ["L", "rank"]].to_dict("records"):
        T = r["date"]
        k = kof[T]
        cp = M.cp[k]
        s = M.series.get(r["ticker"])
        si = -1 if s is None else int(np.searchsorted(s.dates, np.datetime64(T), side="right")) - 1
        if si < C.MIN_BARS:
            dropped["no_series"] += 1
            continue
        if (T - pd.Timestamp(s.dates[si])).days > C.STALE_DAYS:
            dropped["stale"] += 1
            continue
        ei = si + 1
        if ei >= len(s.dates) or cp + C.ENTRY_WAIT >= M.nd or s.dates[ei] > M.cal[cp + C.ENTRY_WAIT]:
            dropped["no_entry"] += 1
            continue
        atr = float(s.atr14[si])
        atr_pct = atr / s.close[si] * 100.0
        alt, pio = r["_val_altman_z"], r["_val_piotroski"]
        r.update(k=k, cp=cp, si=si, ei=ei, atr=atr, atr_pct=atr_pct, gate_atr=bool(atr_pct <= C.ATR_GATE),
                 gate_distress=not bool(alt < C.ALT_FLOOR and pio <= C.PIO_FLOOR),
                 n_cohort=int(n_cohort[T]), n_fund4=int(n_fund4[T]))
        rows.append(r)
    cand = pd.DataFrame(rows)
    cand["pool"] = cand["gate_atr"] & cand["gate_distress"]
    cand["top15"] = cand["pool"] & (cand["rank"] <= C.RANK_CUT)
    cand["market"] = M.mk
    cand["sample"] = sample_of(cand["date"])
    # 시뮬레이터와 대조
    bad_pool = bad_top = 0
    for k in range(len(M.dates)):
        g = cand[cand["k"] == k]
        if set(g.loc[g["pool"], "ticker"]) != {c.ticker for c in M.pool[k]}:
            bad_pool += 1
        if list(g.loc[g["top15"]].sort_values("rank")["ticker"]) != [c.ticker for c in M.top[k]]:
            bad_top += 1
    check = {"dates": len(M.dates), "rows": int(len(cand)), "pool_rows": int(cand["pool"].sum()),
             "top15_rows": int(cand["top15"].sum()), "dates_pool_mismatch": bad_pool, "dates_top_mismatch": bad_top,
             "dropped": dropped}
    return cand.sort_values(["date", "rank"]).reset_index(drop=True), check


# --------------------------------------------------------------------------- 가격 특징 (신호 봉 si 까지만 본다)
def _rsi14(c: np.ndarray) -> float:
    if len(c) < 60:
        return np.nan
    d = np.diff(c[-250:])
    g, l = np.clip(d, 0, None), np.clip(-d, 0, None)
    ag = pd.Series(g).ewm(alpha=1 / 14, adjust=False).mean().iloc[-1]
    al = pd.Series(l).ewm(alpha=1 / 14, adjust=False).mean().iloc[-1]
    return float(100.0 - 100.0 / (1.0 + ag / al)) if al > 0 else 100.0


def price_features(s: D.Series, si: int) -> dict:
    """한 종목·한 날짜의 가격 특징. 전부 s.*[: si + 1] 만 쓴다."""
    c, v = s.close[: si + 1], s.volume[: si + 1]
    px = float(c[-1])
    n = len(c)
    f: dict = {"bars": n}

    def back(kb: int) -> float:
        return float(c[-1 - kb]) if n > kb and c[-1 - kb] > 0 else np.nan

    for name, kb in (("ret_1m", 21), ("ret_3m", 63), ("ret_6m", 126), ("ret_12m", 252)):
        f[name] = px / back(kb) - 1.0
    f["mom_12_1"] = back(21) / back(252) - 1.0
    f["mom_6_1"] = back(21) / back(126) - 1.0
    ma50 = float(c[-50:].mean()) if n >= 50 else np.nan
    ma200 = float(c[-200:].mean()) if n >= 200 else np.nan
    f["px_ma50"], f["px_ma200"] = px / ma50 - 1.0, px / ma200 - 1.0
    f["ma50_ma200"] = ma50 / ma200 - 1.0
    f["ma200_slope"] = ma200 / float(c[-221:-21].mean()) - 1.0 if n >= 221 else np.nan
    if n >= 200:
        w = c[-252:]
        f["off_low52"] = px / float(w.min()) - 1.0
        f["high52_prox"] = px / float(w.max())
        f["days_since_low52"] = int(np.argmin(w[::-1]))
        f["days_since_high52"] = int(np.argmax(w[::-1]))
    W = c[-LOOKBACK:]
    f["lb_bars"] = len(W)
    f["dd_calc"] = (1.0 - px / float(W.max())) * 100.0
    f["off_low"] = px / float(W.min()) - 1.0
    f["days_since_low"] = int(np.argmin(W[::-1]))          # 조회 창(최대 5년, 자료가 짧으면 있는 만큼) 최저 종가 뒤 지난 거래 봉 수
    f["days_since_high"] = int(np.argmax(W[::-1]))
    lr = np.diff(np.log(c[-251:])) if n >= 2 else np.array([])
    for name, kb in (("vol20", 20), ("vol60", 60), ("vol250", 250)):
        f[name] = float(lr[-kb:].std(ddof=1) * np.sqrt(252.0) * 100.0) if len(lr) >= kb else np.nan
    f["vol20_250"] = f["vol20"] / f["vol250"] if f["vol250"] == f["vol250"] and f["vol250"] > 0 else np.nan
    tv = c * v
    tv20 = float(np.nanmean(tv[-20:])) if n >= 20 else np.nan
    tv60 = float(np.nanmean(tv[-60:])) if n >= 60 else np.nan
    tv250 = float(np.nanmean(tv[-250:])) if n >= 250 else np.nan
    f["tv_trend"] = tv20 / tv250 if tv250 and tv250 > 0 else np.nan          # 거래대금 추세: 최근 20일 평균 ÷ 250일 평균
    f["log_tv60"] = float(np.log10(tv60)) if tv60 and tv60 > 0 else np.nan   # 규모·유동성 대용
    dr = c[-21:] / c[-22:-1] - 1.0 if n >= 22 else np.array([np.nan])
    f["max_1m"] = float(np.nanmax(dr)) * 100.0
    f["min_1m"] = float(np.nanmin(dr)) * 100.0
    f["rsi14"] = _rsi14(c)
    f["atr22_pct"] = float(s.atr22[si]) / px * 100.0
    return f


def add_price_features(M: C.Market, cand: pd.DataFrame) -> pd.DataFrame:
    recs = [price_features(M.series[t], int(si)) for t, si in zip(cand["ticker"], cand["si"])]
    out = pd.concat([cand.reset_index(drop=True), pd.DataFrame(recs)], axis=1)
    out["log_turn20"] = np.log10(out["turnover20"].where(out["turnover20"] > 0))
    out["knife"] = (out["days_since_low"] <= 20).astype(float)
    out["above_ma200"] = np.where(out["px_ma200"].notna(), (out["px_ma200"] > 0).astype(float), np.nan)
    out["above_ma50"] = np.where(out["px_ma50"].notna(), (out["px_ma50"] > 0).astype(float), np.nan)
    out["quality2"] = out[["_score_piotroski", "_score_altman_z"]].mean(axis=1)
    return out


def date_features(M: C.Market, cand: pd.DataFrame) -> pd.DataFrame:
    """날짜 단위 특징: 지수 상태와 후보 풀의 회복 폭. 신호일 종가까지만 본다."""
    b = M.bench
    rows = []
    for k, T in enumerate(M.dates):
        cp = M.cp[k]
        g = cand[(cand["k"] == k) & cand["pool"]]
        rec = {"market": M.mk, "date": T, "k": k, "cp": cp, "idx_above200": bool(M.regime[cp]),
               "idx_vs_200": float(M.reg_dist[cp]),
               "idx_ret_6m": float(b[cp] / b[cp - 126] - 1.0) * 100.0, "idx_ret_12m": float(b[cp] / b[cp - 252] - 1.0) * 100.0,
               "idx_dd_252": float(1.0 - b[cp] / b[cp - 251: cp + 1].max()) * 100.0,
               "idx_vol60": float(np.diff(np.log(b[cp - 60: cp + 1])).std(ddof=1) * np.sqrt(252.0) * 100.0),
               "n_pool": int(len(g)), "n_cohort": int(cand.loc[cand["k"] == k, "n_cohort"].iloc[0]) if (cand["k"] == k).any() else 0,
               "breadth_ma200": float(g["above_ma200"].mean()) if len(g) else np.nan,
               "breadth_ma50": float(g["above_ma50"].mean()) if len(g) else np.nan,
               "knife_share": float(g["knife"].mean()) if len(g) else np.nan,
               "pool_dd_median": float(g["drawdown_pct"].median()) if len(g) else np.nan}
        rows.append(rec)
    out = pd.DataFrame(rows)
    out["sample"] = sample_of(out["date"])
    return out


# --------------------------------------------------------------------------- 통계
def _rank(a: np.ndarray) -> np.ndarray:
    return WL.rankdata(a)


def ic_one(x: np.ndarray, y: np.ndarray, min_names: int = 20) -> float:
    m = np.isfinite(x) & np.isfinite(y)
    if m.sum() < min_names:
        return np.nan
    xx, yy = x[m], y[m]
    if xx.max() == xx.min() or yy.max() == yy.min():
        return np.nan
    return WL.pearson(_rank(xx), _rank(yy))


def tercile_one(x: np.ndarray, y: np.ndarray, min_names: int = 20) -> tuple[float, float, float]:
    """(상위 3분위 평균, 하위 3분위 평균, 전체 평균) — x 가 큰 쪽이 상위. x 가 0/1 이면 1인 쪽·0인 쪽 평균."""
    m = np.isfinite(x) & np.isfinite(y)
    if m.sum() < min_names:
        return np.nan, np.nan, np.nan
    xx, yy = x[m], y[m]
    u = np.unique(xx)
    if len(u) <= 2:
        if len(u) < 2:
            return np.nan, np.nan, float(yy.mean())
        hi, lo = yy[xx == u[-1]], yy[xx == u[0]]
        if len(hi) < 5 or len(lo) < 5:
            return np.nan, np.nan, float(yy.mean())
        return float(hi.mean()), float(lo.mean()), float(yy.mean())
    r = _rank(xx) / len(xx)
    hi, lo = yy[r > 2.0 / 3.0], yy[r <= 1.0 / 3.0]
    if len(hi) < 5 or len(lo) < 5:
        return np.nan, np.nan, float(yy.mean())
    return float(hi.mean()), float(lo.mean()), float(yy.mean())


def nw_t(x: np.ndarray, lags: int) -> tuple[float, float, int]:
    """평균의 Newey-West t (Bartlett 가중, 지정한 시차). 반환 (평균, t, n)."""
    x = np.asarray(x, dtype=float)
    x = x[np.isfinite(x)]
    n = len(x)
    if n < 6:
        return (float(x.mean()) if n else np.nan), np.nan, n
    m = x.mean()
    e = x - m
    L = int(min(lags, n - 2))
    var = float(e @ e) / n
    for j in range(1, L + 1):
        var += 2.0 * (1.0 - j / (L + 1.0)) * float(e[j:] @ e[:-j]) / n
    se = np.sqrt(max(var, 1e-18) / n)
    return float(m), float(m / se), n


def block_boot(x: np.ndarray, block: int = BOOT_BLOCK, B: int = BOOT_B, seed: int = BOOT_SEED) -> dict:
    """원형 블록 부트스트랩: 평균의 95% 구간과 P(평균 > 0). x 는 시간순(달마다 한 값)."""
    x = np.asarray(x, dtype=float)
    x = x[np.isfinite(x)]
    n = len(x)
    if n <= block:                      # 달이 블록 길이 이하면 다시 뽑아도 같은 표본이다 — 구간을 내지 않는다
        return {"lo": np.nan, "hi": np.nan, "p_pos": np.nan}
    bl = max(1, min(block, n))
    rng = np.random.default_rng(seed)
    nb = int(np.ceil(n / bl))
    starts = rng.integers(0, n, size=(B, nb))
    idx = ((starts[:, :, None] + np.arange(bl)[None, None, :]) % n).reshape(B, nb * bl)[:, :n]
    means = x[idx].mean(axis=1)
    lo, hi = np.quantile(means, [0.025, 0.975])
    return {"lo": float(lo), "hi": float(hi), "p_pos": float((means > 0).mean())}


def per_date(df: pd.DataFrame, feat: str, target: str, min_names: int = 20) -> pd.DataFrame:
    """날짜별 IC 와 3분위 평균. df 는 한 시장·한 모집단."""
    rows = []
    cols = ["date", feat] if feat == target else ["date", feat, target]
    for T, g in df[cols].groupby("date", sort=True):            # 넓은 표를 그대로 묶으면 느리다 — 필요한 열만
        x, y = g[feat].to_numpy(dtype=float), g[target].to_numpy(dtype=float)
        hi, lo, mid = tercile_one(x, y, min_names)
        rows.append({"date": T, "ic": ic_one(x, y, min_names), "top": hi, "bot": lo, "all": mid,
                     "n": int((np.isfinite(x) & np.isfinite(y)).sum())})
    return pd.DataFrame(rows)


def summarize(series: np.ndarray, lags: int) -> dict:
    m, t, n = nw_t(series, lags)
    bb = block_boot(series)
    s = np.asarray(series, dtype=float)
    s = s[np.isfinite(s)]
    return {"mean": m, "t_nw": t, "n_dates": n, "lo": bb["lo"], "hi": bb["hi"], "p_pos": bb["p_pos"],
            "share_pos": float((s > 0).mean()) if len(s) else np.nan}
