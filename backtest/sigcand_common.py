#!/usr/bin/env python3
"""sigcand 공통 도구 — 신규 신호 후보 PIT 검증 (2026-12-22).

패널 로더(+현행 레지스트리 가중치로 재계산한 composite_now), per-date IC, 통제변수
5분위 내 잔차 IC, 순위회귀 부분 IC, 커버리지 아티팩트 점검, Newey-West t.
기존 파일은 건드리지 않고 import만 한다(composite_decile_backtest.load_prices 등).
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "backtest"))

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

EXPORTS = ROOT / "exports"
HORIZONS = (60, 120, 250)
KR_CLEAN_START = pd.Timestamp("2022-06-30")
MIN_NAMES = 8

PRICE_KEYS = ["drawdown", "relative_strength", "vcp_contraction", "weekly_macd", "macd_cross",
              "volume_surge", "obv_accumulation", "atr_risk", "rsi", "bollinger", "moving_average"]
FUND_KEYS = ["fundamental", "altman_z", "piotroski", "gross_profit", "accruals", "share_issuance"]


def registry_weights() -> dict[str, float]:
    """현재 레지스트리(production) 가중치. drawdown은 base 필터."""
    from screener.filters import base as fbase
    fbase.load_all()
    w = {}
    for k in PRICE_KEYS + FUND_KEYS + ["valuation"]:
        try:
            w[k] = float(fbase.get(k).weight)
        except Exception:
            w[k] = float("nan")
    return w


def weighted_composite(panel: pd.DataFrame, weights: dict[str, float], keys: list[str],
                       extra: dict[str, tuple[str, float]] | None = None) -> pd.Series:
    """production 합성: sum(w*score)/sum(w) over AVAILABLE signals (희석 가드 동일).

    extra: {이름: (컬럼, 가중치)} — 패널에 없는 신호(예: PIT valuation 점수)를 얹을 때.
    """
    cols, ws = [], []
    for k in keys:
        c = f"_score_{k}"
        if c in panel and weights.get(k, 0) > 0:
            cols.append(c)
            ws.append(weights[k])
    for _, (c, w) in (extra or {}).items():
        if c in panel and w > 0:
            cols.append(c)
            ws.append(w)
    S = panel[cols].to_numpy(dtype=float)
    W = np.array(ws, dtype=float)
    avail = ~np.isnan(S)
    num = np.nansum(np.where(avail, S * W, 0.0), axis=1)
    den = np.where(avail, W, 0.0).sum(axis=1)
    return pd.Series(np.where(den > 0, num / den, np.nan), index=panel.index)


def load_panel(market: str) -> pd.DataFrame:
    p = pd.read_parquet(EXPORTS / f"validation_panel_{market}_v1.parquet")
    p["date"] = pd.to_datetime(p["date"])
    w = registry_weights()
    p["composite_now"] = weighted_composite(p, w, PRICE_KEYS + FUND_KEYS)
    p["composite_price_now"] = weighted_composite(p, w, PRICE_KEYS)
    p["clean"] = True if market == "US" else (p["date"] >= KR_CLEAN_START)
    return p


# --------------------------------------------------------------------------- #
# 통계
# --------------------------------------------------------------------------- #
def _rank_corr(a: np.ndarray, b: np.ndarray) -> float:
    ra = pd.Series(a).rank().to_numpy()
    rb = pd.Series(b).rank().to_numpy()
    sa, sb = ra.std(), rb.std()
    if sa == 0 or sb == 0:
        return np.nan
    return float(((ra - ra.mean()) * (rb - rb.mean())).mean() / (sa * sb))


def tstat(x) -> float:
    a = np.asarray([v for v in x if v == v], dtype=float)
    if len(a) < 2:
        return float("nan")
    sd = a.std(ddof=1)
    return float(a.mean() / (sd / np.sqrt(len(a)))) if sd > 0 else float("nan")


def nw_tstat(x, lags: int) -> float:
    """Newey-West(Bartlett) t — 겹치는 전향수익률 창의 자기상관 보정(보조 지표)."""
    a = np.asarray([v for v in x if v == v], dtype=float)
    n = len(a)
    if n < 3:
        return float("nan")
    m = a.mean()
    d = a - m
    var = (d * d).sum() / n
    for l in range(1, min(lags, n - 1) + 1):
        g = (d[l:] * d[:-l]).sum() / n
        var += 2.0 * (1.0 - l / (lags + 1.0)) * g
    if var <= 0:
        return float("nan")
    return float(m / np.sqrt(var / n))


def ic_series(df: pd.DataFrame, col: str, ret: str, min_names: int = MIN_NAMES) -> pd.Series:
    """날짜별 횡단면 Spearman(col, ret)."""
    out = {}
    sub = df[["date", col, ret]].dropna()
    for d, g in sub.groupby("date"):
        if len(g) >= min_names and g[col].nunique() > 1:
            ic = _rank_corr(g[col].to_numpy(), g[ret].to_numpy())
            if ic == ic:
                out[d] = ic
    return pd.Series(out, dtype=float)


def summarize(s: pd.Series, nw_lags: int | None = None) -> dict:
    if len(s) == 0:
        return {"ic": np.nan, "t": np.nan, "pos": np.nan, "nd": 0, "t_nw": np.nan}
    return {"ic": float(s.mean()), "t": tstat(s.values), "pos": float((s > 0).mean()), "nd": int(len(s)),
            "t_nw": nw_tstat(s.values, nw_lags) if nw_lags else np.nan}


def within_bin_ic_series(df: pd.DataFrame, col: str, ret: str, control: str, nbins: int = 5,
                         min_names: int = MIN_NAMES) -> pd.Series:
    """통제변수 5분위 **안에서** col의 IC(종목수 가중 평균) — 날짜별. 통제가 못 보는 정보만 남는다.

    분위는 그 날짜 코호트 전체(통제변수 가용 행)로 정의하고, 분위 내 IC는 col·ret 가용 행으로 계산.
    """
    out = {}
    for d, g in df[["date", col, ret, control]].groupby("date"):
        g = g.dropna(subset=[control])
        if len(g) < nbins * min_names:
            continue
        try:
            bins = pd.qcut(g[control].rank(method="first"), nbins, labels=False)
        except Exception:
            continue
        num = den = 0.0
        for _, gb in g.groupby(bins):
            gb = gb.dropna(subset=[col, ret])
            if len(gb) < min_names or gb[col].nunique() < 2:
                continue
            ic = _rank_corr(gb[col].to_numpy(), gb[ret].to_numpy())
            if ic == ic:
                num += ic * len(gb)
                den += len(gb)
        if den > 0:
            out[d] = num / den
    return pd.Series(out, dtype=float)


def partial_ic_series(df: pd.DataFrame, col: str, ret: str, controls: list[str],
                      min_names: int = 20) -> pd.Series:
    """순위회귀 잔차 IC: rank(col)을 rank(controls)에 회귀한 잔차와 ret의 Spearman (semi-partial)."""
    out = {}
    sub = df[["date", col, ret] + controls].dropna()
    for d, g in sub.groupby("date"):
        if len(g) < min_names or g[col].nunique() < 2:
            continue
        y = g[col].rank().to_numpy(dtype=float)
        X = np.column_stack([np.ones(len(g))] + [g[c].rank().to_numpy(dtype=float) for c in controls])
        beta, *_ = np.linalg.lstsq(X, y, rcond=None)
        resid = y - X @ beta
        if resid.std() == 0:
            continue
        ic = _rank_corr(resid, g[ret].to_numpy())
        if ic == ic:
            out[d] = ic
    return pd.Series(out, dtype=float)


def cross_corr(df: pd.DataFrame, a: str, b: str, min_names: int = MIN_NAMES) -> float:
    """날짜별 횡단면 Spearman(a, b)의 평균 (중복성 판단용)."""
    vals = []
    for _, g in df[["date", a, b]].dropna().groupby("date"):
        if len(g) >= min_names and g[a].nunique() > 1 and g[b].nunique() > 1:
            c = _rank_corr(g[a].to_numpy(), g[b].to_numpy())
            if c == c:
                vals.append(c)
    return float(np.mean(vals)) if vals else float("nan")


def coverage_gap(df: pd.DataFrame, col: str, ret: str, min_side: int = 5) -> dict:
    """커버리지 아티팩트: 날짜별 (데이터 있는 군 평균 − 없는 군 평균)의 평균·t."""
    diffs = []
    for _, g in df[["date", col, ret]].dropna(subset=[ret]).groupby("date"):
        has = g[col].notna()
        if has.sum() >= min_side and (~has).sum() >= min_side:
            diffs.append(g.loc[has, ret].mean() - g.loc[~has, ret].mean())
    return {"gap": float(np.mean(diffs)) if diffs else np.nan, "t": tstat(diffs), "nd": len(diffs),
            "coverage": float(df[col].notna().mean())}


def topn_edge(df: pd.DataFrame, score: str, h: int, topn: int = 10) -> dict:
    """날짜중립 상위N 엣지(상위N 평균 − 코호트 평균)의 날짜 평균·t."""
    e = []
    for _, g in df.groupby("date"):
        g = g.dropna(subset=[score, f"fwd_{h}"])
        if len(g) < topn * 2:
            continue
        top = g.sort_values(score, ascending=False).head(topn)
        e.append(top[f"fwd_{h}"].mean() - g[f"fwd_{h}"].mean())
    return {"edge": float(np.mean(e)) if e else np.nan, "t": tstat(e), "nd": len(e)}


def evaluate(df: pd.DataFrame, col: str, controls: dict[str, str], horizons=HORIZONS) -> dict:
    """후보 1개 평가: 지평별 원 IC + 통제변수별 분위 내 잔차 IC + 부분 IC + 커버리지."""
    res: dict = {"feature": col, "coverage": float(df[col].notna().mean()), "n": int(df[col].notna().sum())}
    for h in horizons:
        ret = f"fwd_{h}"
        lags = {60: 0, 120: 1, 250: 3}[h]
        s = summarize(ic_series(df, col, ret), nw_lags=lags or None)
        res[f"ic_{h}"], res[f"t_{h}"], res[f"pos_{h}"], res[f"nd_{h}"] = s["ic"], s["t"], s["pos"], s["nd"]
        res[f"tnw_{h}"] = s["t_nw"]
        for cname, ccol in controls.items():
            r = summarize(within_bin_ic_series(df, col, ret, ccol))
            res[f"res_{cname}_ic_{h}"], res[f"res_{cname}_t_{h}"] = r["ic"], r["t"]
        if controls:
            first = next(iter(controls.values()))
            pr = summarize(partial_ic_series(df, col, ret, [first]))
            res[f"par_ic_{h}"], res[f"par_t_{h}"] = pr["ic"], pr["t"]
    for cname, ccol in controls.items():
        res[f"corr_{cname}"] = cross_corr(df, col, ccol)
    cg = coverage_gap(df, col, "fwd_250")
    res["cov_gap_250"], res["cov_gap_t"] = cg["gap"], cg["t"]
    return res


def fmt_ic(ic, t) -> str:
    if ic != ic:
        return "—"
    return f"{ic:+.3f} (t{t:+.1f})" if t == t else f"{ic:+.3f}"


def results_table(rows: list[dict], controls: dict[str, str], horizons=(120, 250)) -> list[str]:
    """마크다운 결과표."""
    head = "| 후보 | 커버 | " + " | ".join(f"{h}d IC (t)" for h in horizons)
    for c in controls:
        head += " | " + " | ".join(f"잔차[{c}] {h}d" for h in horizons)
    head += " | " + " | ".join(f"ρ·{c}" for c in controls) + " |"
    sep = "|---|---:|" + "---:|" * (len(horizons) * (1 + len(controls)) + len(controls))
    out = [head, sep]
    for r in rows:
        line = f"| {r['feature']} | {r['coverage']:.0%} | "
        line += " | ".join(fmt_ic(r[f"ic_{h}"], r[f"t_{h}"]) for h in horizons)
        for c in controls:
            line += " | " + " | ".join(fmt_ic(r[f"res_{c}_ic_{h}"], r[f"res_{c}_t_{h}"]) for h in horizons)
        line += " | " + " | ".join(f"{r[f'corr_{c}']:+.2f}" for c in controls) + " |"
        out.append(line)
    return out
