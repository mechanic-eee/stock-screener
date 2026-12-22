#!/usr/bin/env python3
"""wopt_lib.py — 가중치 최적화 검증(2026-12-22) 공용 함수. numpy/pandas만 쓴다(scipy 없음).

핵심 규칙
  - 합성 = production(engine.apply_filters)과 동일: 가용 신호만 가중합 → 가용 가중치 합으로 나눔.
  - IC = 날짜별 횡단면 Spearman(평균순위 Pearson), 날짜당 8종목 미만·점수 상수면 제외.
  - 적합(릿지·직접최대화)은 결측을 날짜 평균으로 대치해 선형화하지만, **평가는 항상 production 합성**으로 한다.
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
EXP = ROOT / "exports"
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

PRICE_KEYS = ["drawdown", "relative_strength", "vcp_contraction", "weekly_macd", "macd_cross",
              "volume_surge", "obv_accumulation", "atr_risk", "rsi", "bollinger", "moving_average"]
FUND_KEYS = ["fundamental", "altman_z", "piotroski", "gross_profit", "accruals", "share_issuance"]
F_KEYS = PRICE_KEYS + FUND_KEYS                      # 레지스트리 전체(6월 검증 대상)
L_KEYS = ["drawdown", "atr_risk", "fundamental", "altman_z", "piotroski", "gross_profit"]  # 실전 랭킹(ALERT_SET − valuation)
HORIZONS = [60, 120, 250]
EMBARGO_Q = {60: 1, 120: 2, 250: 5}
KR_CLEAN_START = pd.Timestamp("2022-06-30")

# 2026-06-27 확정 가중치(scripts/selftest.py 의 회귀 가드와 동일 + share_issuance)
EXPECTED_W = {
    "drawdown": 0.10, "relative_strength": 0.05, "vcp_contraction": 0.10, "weekly_macd": 0.05,
    "macd_cross": 0.10, "volume_surge": 0.0, "obv_accumulation": 0.0, "atr_risk": 0.20,
    "rsi": 0.05, "bollinger": 0.05, "moving_average": 0.05,
    "fundamental": 0.25, "altman_z": 0.18, "piotroski": 0.20, "gross_profit": 0.10,
    "accruals": 0.0, "share_issuance": 0.10,
}


def registry_weights(keys: list[str], verify: bool = True) -> np.ndarray:
    """현재 레지스트리(src/screener/filters)의 weight. 6/27 확정값과 다르면 경고."""
    from screener.filters import base as fbase
    fbase.load_all()
    w = np.array([float(fbase.get(k).weight) for k in keys])
    if verify:
        bad = [k for k, x in zip(keys, w) if abs(x - EXPECTED_W[k]) > 1e-12]
        if bad:
            print(f"⚠️ 레지스트리 가중치가 6/27 확정값과 다름: {bad}", flush=True)
    return w


def qidx(d) -> int:
    d = pd.Timestamp(d)
    return d.year * 4 + (d.month - 1) // 3


# --------------------------------------------------------------------------- #
# 패널
# --------------------------------------------------------------------------- #
class Panel:
    """날짜별로 쪼갠 점수행렬 S[d] (n_d × K, 결측 NaN) + 전향수익률 R[h][d]."""

    def __init__(self, df: pd.DataFrame, keys: list[str], name: str = ""):
        df = df.sort_values(["date", "ticker"]).reset_index(drop=True)
        self.name = name
        self.keys = list(keys)
        self.df = df
        self.dates = [pd.Timestamp(d) for d in sorted(df["date"].unique())]
        self.S: list[np.ndarray] = []
        self.R: dict[int, list[np.ndarray]] = {h: [] for h in HORIZONS}
        self.rows: list[np.ndarray] = []
        for d in self.dates:
            idx = np.flatnonzero((df["date"] == d).to_numpy())
            g = df.iloc[idx]
            cols = []
            for k in keys:
                c = f"_score_{k}"
                cols.append(g[c].to_numpy(dtype=float) if c in g.columns else np.full(len(g), np.nan))
            self.S.append(np.column_stack(cols))
            for h in HORIZONS:
                c = f"fwd_{h}"
                self.R[h].append(g[c].to_numpy(dtype=float) if c in g.columns else np.full(len(g), np.nan))
            self.rows.append(idx)

    @property
    def n(self) -> int:
        return len(self.dates)

    def idx_where(self, fn) -> list[int]:
        return [i for i, d in enumerate(self.dates) if fn(d)]

    def with_scores(self, key: str, values_by_date: list[np.ndarray]) -> "Panel":
        """한 신호의 점수열만 바꾼 얕은 복사(곡선 대안 실험용)."""
        import copy
        p = copy.copy(self)
        j = self.keys.index(key)
        p.S = []
        for S, v in zip(self.S, values_by_date):
            S2 = S.copy()
            S2[:, j] = v
            p.S.append(S2)
        return p


def load_panel(market: str, keys: list[str], version: str = "v1") -> Panel:
    suffix = f"_{version}" if version else ""
    df = pd.read_parquet(EXP / f"validation_panel_{market}{suffix}.parquet")
    df["date"] = pd.to_datetime(df["date"])
    return Panel(df, keys, name=market)


# --------------------------------------------------------------------------- #
# 순위·상관
# --------------------------------------------------------------------------- #
def rankdata(a: np.ndarray) -> np.ndarray:
    """평균순위(동률 평균) — pandas Series.rank() 기본과 동일."""
    n = len(a)
    order = np.argsort(a, kind="mergesort")
    sa = a[order]
    new = np.empty(n, dtype=bool)
    new[0] = True
    np.not_equal(sa[1:], sa[:-1], out=new[1:])
    gid = np.cumsum(new) - 1
    counts = np.bincount(gid)
    starts = np.concatenate(([0], np.cumsum(counts)[:-1]))
    avg = starts + (counts + 1) / 2.0
    out = np.empty(n, dtype=float)
    out[order] = avg[gid]
    return out


def pearson(x: np.ndarray, y: np.ndarray) -> float:
    x = x - x.mean()
    y = y - y.mean()
    den = np.sqrt((x * x).sum() * (y * y).sum())
    return float((x * y).sum() / den) if den > 0 else np.nan


def spearman_ic(c: np.ndarray, r: np.ndarray, min_names: int = 8) -> float:
    m = np.isfinite(c) & np.isfinite(r)
    if m.sum() < min_names:
        return np.nan
    cc, rr = c[m], r[m]
    if cc.max() == cc.min():
        return np.nan
    return pearson(rankdata(cc), rankdata(rr))


def composite(S: np.ndarray, w: np.ndarray) -> np.ndarray:
    """production 합성: sum(w*score)/sum(w) over 가용 신호. 가용 가중치 합이 0이면 NaN."""
    A = ~np.isnan(S)
    num = np.where(A, S, 0.0) @ w
    den = A.astype(float) @ w
    with np.errstate(invalid="ignore", divide="ignore"):
        return np.where(den > 1e-12, num / den, np.nan)


def pct_normalize(S: np.ndarray) -> np.ndarray:
    """신호별 횡단면 백분위(0~100, 평균순위). 결측은 결측 유지."""
    out = np.full_like(S, np.nan, dtype=float)
    for j in range(S.shape[1]):
        col = S[:, j]
        m = np.isfinite(col)
        k = int(m.sum())
        if k == 0:
            continue
        if k == 1:
            out[m, j] = 50.0
            continue
        r = rankdata(col[m])
        out[m, j] = (r - 1.0) / (k - 1.0) * 100.0
    return out


def ic_series(panel: Panel, w: np.ndarray, h: int, comp_fn=composite, idx=None) -> np.ndarray:
    idx = range(panel.n) if idx is None else idx
    return np.array([spearman_ic(comp_fn(panel.S[i], w), panel.R[h][i]) for i in idx])


def ic_stats(a: np.ndarray) -> tuple[float, float, float, int]:
    a = a[np.isfinite(a)]
    n = len(a)
    if n == 0:
        return np.nan, np.nan, np.nan, 0
    mean = float(a.mean())
    sd = float(a.std(ddof=1)) if n > 1 else np.nan
    t = mean / (sd / np.sqrt(n)) if n > 1 and sd > 0 else np.nan
    return mean, t, float((a > 0).mean()), n


def signal_ic_matrix(panel: Panel, h: int) -> np.ndarray:
    """(n_dates × K) 신호 단독 per-date IC."""
    K = len(panel.keys)
    out = np.full((panel.n, K), np.nan)
    for i in range(panel.n):
        r = panel.R[h][i]
        for j in range(K):
            out[i, j] = spearman_ic(panel.S[i][:, j], r)
    return out


# --------------------------------------------------------------------------- #
# 부트스트랩
# --------------------------------------------------------------------------- #
def block_boot_ci(x: np.ndarray, block: int = 4, B: int = 5000, seed: int = 20261222,
                  alpha: float = 0.05) -> tuple[float, float, float, float]:
    """원형 블록 부트스트랩으로 평균의 (mean, lo, hi, P(mean>0)). x는 시간순 날짜별 값."""
    x = np.asarray(x, dtype=float)
    x = x[np.isfinite(x)]
    n = len(x)
    if n < 3:
        return (float(x.mean()) if n else np.nan), np.nan, np.nan, np.nan
    block = max(1, min(block, n))
    rng = np.random.default_rng(seed)
    nb = int(np.ceil(n / block))
    starts = rng.integers(0, n, size=(B, nb))
    offs = np.arange(block)
    idx = (starts[:, :, None] + offs[None, None, :]) % n
    idx = idx.reshape(B, nb * block)[:, :n]
    means = x[idx].mean(axis=1)
    lo, hi = np.quantile(means, [alpha / 2, 1 - alpha / 2])
    return float(x.mean()), float(lo), float(hi), float((means > 0).mean())


# --------------------------------------------------------------------------- #
# 적합용 날짜 통계 (결측=날짜 평균 대치 → 날짜 내 중심화)
# --------------------------------------------------------------------------- #
def date_stats(panel: Panel, h: int) -> list[dict | None]:
    out = []
    for i in range(panel.n):
        S, r = panel.S[i], panel.R[h][i]
        m = np.isfinite(r)
        if m.sum() < 8:
            out.append(None)
            continue
        X = S[m].copy()
        col_mean = np.nanmean(np.where(np.isnan(X), np.nan, X), axis=0) if X.size else np.zeros(X.shape[1])
        col_mean = np.where(np.isfinite(col_mean), col_mean, 0.0)
        X = np.where(np.isnan(X), col_mean[None, :], X)
        X = X - X.mean(axis=0, keepdims=True)
        y = rankdata(r[m]) / m.sum() - 0.5
        y = y - y.mean()
        out.append({"G": X.T @ X, "b": X.T @ y, "yy": float(y @ y), "n": int(m.sum())})
    return out


def _warn_np():
    return np.errstate(invalid="ignore", divide="ignore")


def nn_ridge(G: np.ndarray, b: np.ndarray, lam: float) -> np.ndarray:
    """비음 릿지(좌표하강). 표준화 공간에서 풀고 원 스케일 계수로 되돌린다."""
    K = len(b)
    sd = np.sqrt(np.clip(np.diag(G), 0, None))
    ok = sd > 1e-9
    if not ok.any():
        return np.zeros(K)
    Gs = G[np.ix_(ok, ok)] / np.outer(sd[ok], sd[ok])
    bs = b[ok] / sd[ok]
    k = int(ok.sum())
    beta = np.zeros(k)
    for _ in range(2000):
        old = beta.copy()
        for j in range(k):
            resid = bs[j] - Gs[j] @ beta + Gs[j, j] * beta[j]
            beta[j] = max(0.0, resid / (Gs[j, j] + lam))
        if np.abs(beta - old).max() < 1e-12:
            break
    out = np.zeros(K)
    out[ok] = beta / sd[ok]
    return out


def _avg_gram(stats: list[dict]) -> tuple[np.ndarray, np.ndarray]:
    """날짜 동일가중 평균 Gram(행 가중 1/n_d)."""
    G = sum(s["G"] / s["n"] for s in stats) / len(stats)
    b = sum(s["b"] / s["n"] for s in stats) / len(stats)
    return G, b


def _norm(w: np.ndarray) -> np.ndarray | None:
    w = np.clip(np.asarray(w, dtype=float), 0, None)
    s = w.sum()
    return w / s if s > 1e-12 else None


def fit_ridge(panel: Panel, h: int, train: list[int], stats: list, lam_grid=(0.01, 0.1, 1.0, 10.0)):
    """C4. λ는 훈련 구간 안 leave-one-date-out IC(production 합성·Spearman)로 선택. 반환 (w, λ)."""
    tr = [i for i in train if stats[i] is not None]
    if len(tr) < 3:
        return None, None
    best_lam, best_score = lam_grid[0], -np.inf
    for lam in lam_grid:
        ics = []
        for d in tr:
            rest = [stats[i] for i in tr if i != d]
            G, b = _avg_gram(rest)
            w = _norm(nn_ridge(G, b, lam))
            if w is None:
                continue
            ic = spearman_ic(composite(panel.S[d], w), panel.R[h][d])
            if np.isfinite(ic):
                ics.append(ic)
        score = float(np.mean(ics)) if ics else -np.inf
        if score > best_score + 1e-12:
            best_lam, best_score = lam, score
    G, b = _avg_gram([stats[i] for i in tr])
    return _norm(nn_ridge(G, b, best_lam)), best_lam


def _proj_simplex(v: np.ndarray) -> np.ndarray:
    u = np.sort(v)[::-1]
    css = np.cumsum(u) - 1.0
    k = np.arange(1, len(v) + 1)
    cond = u - css / k > 0
    rho = k[cond][-1]
    theta = css[cond][-1] / rho
    return np.clip(v - theta, 0, None)


def fit_direct(stats_tr: list[dict], starts: list[np.ndarray], iters: int = 600):
    """C5. mean_d corr(X_d w, y_d) 를 단체(w>=0, 합=1) 위에서 사영 경사상승. 표준화 파라미터 v=w*sd."""
    stats_tr = [s for s in stats_tr if s is not None]
    if len(stats_tr) < 3:
        return None
    G, _ = _avg_gram(stats_tr)
    sd = np.sqrt(np.clip(np.diag(G), 0, None))
    ok = sd > 1e-9
    if not ok.any():
        return None
    Gs = [s["G"][np.ix_(ok, ok)] / np.outer(sd[ok], sd[ok]) for s in stats_tr]
    bs = [s["b"][ok] / sd[ok] for s in stats_tr]
    yy = [s["yy"] for s in stats_tr]

    def f_and_g(v):
        f, g = 0.0, np.zeros_like(v)
        for Gd, bd, y2 in zip(Gs, bs, yy):
            q = float(v @ Gd @ v)
            if q <= 1e-18 or y2 <= 0:
                continue
            num = float(v @ bd)
            den = np.sqrt(q * y2)
            f += num / den
            g += bd / den - num * (Gd @ v) / (q * den)
        return f / len(Gs), g / len(Gs)

    best_v, best_f = None, -np.inf
    for s0 in starts:
        if s0 is None:
            continue
        v = np.clip(np.asarray(s0, dtype=float)[ok] * sd[ok], 0, None)
        if v.sum() <= 0:
            v = np.ones(int(ok.sum()))
        v = v / v.sum()
        f, g = f_and_g(v)
        step = 1.0
        for _ in range(iters):
            improved = False
            for _bt in range(25):
                v2 = _proj_simplex(v + step * g)
                f2, g2 = f_and_g(v2)
                if f2 > f + 1e-12:
                    v, f, g = v2, f2, g2
                    step = min(step * 1.5, 50.0)
                    improved = True
                    break
                step *= 0.5
            if not improved:
                break
        if f > best_f:
            best_f, best_v = f, v
    if best_v is None:
        return None
    w = np.zeros(len(sd))
    w[ok] = best_v / sd[ok]
    return _norm(w)


def fit_ic_prop(sig_ic: np.ndarray, train: list[int], ir: bool = False):
    """C2/C3. sig_ic = (n_dates × K) 신호 단독 IC."""
    M = sig_ic[train]
    with _warn_np():
        mean = np.nanmean(M, axis=0)
        if ir:
            cnt = np.isfinite(M).sum(axis=0)
            sd = np.nanstd(M, axis=0, ddof=1)
            val = np.where((cnt >= 3) & (sd > 0), mean / sd, 0.0)
        else:
            val = mean
    val = np.where(np.isfinite(val), val, 0.0)
    return _norm(val)


def group_scaled(cur: np.ndarray, keys: list[str], g: float) -> np.ndarray:
    w = cur.copy().astype(float)
    for j, k in enumerate(keys):
        if k in FUND_KEYS:
            w[j] *= g
    return w


G_GRID = (0.5, 0.75, 1.0, 1.5, 2.0, 3.0)


def fit_group(panel: Panel, h: int, train: list[int], cur: np.ndarray):
    best_g, best = 1.0, -np.inf
    for g in G_GRID:
        w = group_scaled(cur, panel.keys, g)
        m = np.nanmean(ic_series(panel, w, h, idx=train))
        if m > best + 1e-12:
            best, best_g = m, g
    return group_scaled(cur, panel.keys, best_g), best_g


METHODS = ["C1", "C1b", "C2", "C3", "C4", "C5", "C5s", "C6", "C6f"]
METHOD_LABEL = {
    "C0": "현행", "C1": "동일가중(전체)", "C1b": "동일가중(비영 신호)", "C2": "IC 비례", "C3": "IC·IR 비례",
    "C4": "릿지(비음)", "C5": "IC 직접 최대화", "C5s": "IC 최대화→현행 50% 축소",
    "C6": "펀더 총비중 배수(훈련 선택)", "C6f": "펀더 총비중 ×1.5 고정",
}


def fit_all(panel: Panel, h: int, train: list[int], cur: np.ndarray, sig_ic: np.ndarray, stats: list,
            keep_cur_if_untrainable: bool = True) -> dict[str, np.ndarray]:
    """훈련 날짜 인덱스 `train`으로 모든 후보 벡터를 만든다(합=1로 정규화). 실패하면 현행으로 폴백."""
    K = len(panel.keys)
    curn = _norm(cur)
    out: dict[str, np.ndarray] = {}
    # 훈련 구간에서 한 번도 가용하지 않은 신호(예: KR share_issuance) — 추정 불가
    avail_any = np.zeros(K, dtype=bool)
    for i in train:
        avail_any |= np.isfinite(panel.S[i]).any(axis=0)

    def finish(w):
        if w is None or not np.isfinite(w).all():
            return curn.copy()
        w = np.clip(w, 0, None)
        if keep_cur_if_untrainable and (~avail_any).any():
            # 추정 불가 신호는 현행 비중을 그대로 두고 나머지를 (1 − 그 비중)에 맞춘다
            fixed = curn[~avail_any].sum()
            rest = w[avail_any].sum()
            w2 = np.zeros(K)
            w2[~avail_any] = curn[~avail_any]
            if rest > 1e-12:
                w2[avail_any] = w[avail_any] / rest * (1.0 - fixed)
            else:
                return curn.copy()
            return w2
        return _norm(w)

    out["C1"] = finish(np.ones(K))
    out["C1b"] = finish((cur > 0).astype(float))
    out["C2"] = finish(fit_ic_prop(sig_ic, train, ir=False))
    out["C3"] = finish(fit_ic_prop(sig_ic, train, ir=True))
    w4, lam = fit_ridge(panel, h, train, stats)
    out["C4"] = finish(w4)
    w5 = fit_direct([stats[i] for i in train], [curn, np.ones(K) / K, out["C2"]])
    out["C5"] = finish(w5)
    out["C5s"] = finish(0.5 * out["C5"] + 0.5 * curn)
    w6, g = fit_group(panel, h, train, cur)
    out["C6"] = finish(w6)
    out["C6f"] = finish(group_scaled(cur, panel.keys, 1.5))
    out["_meta"] = {"lam": lam, "g": g}
    return out


def walk_forward(panel: Panel, cur: np.ndarray, h: int, eval_idx: list[int], min_train: int = 8,
                 train_pool: list[int] | None = None):
    """확장 윈도 워크포워드. 반환: {method: IC 배열(len eval)}, 사용한 eval 인덱스, 가중치 이력."""
    sig_ic = signal_ic_matrix(panel, h)
    stats = date_stats(panel, h)
    pool = list(range(panel.n)) if train_pool is None else train_pool
    emb = EMBARGO_Q[h]
    res: dict[str, list[float]] = {m: [] for m in ["C0"] + METHODS}
    used, hist = [], []
    for i in eval_idx:
        qi = qidx(panel.dates[i])
        train = [j for j in pool if qidx(panel.dates[j]) <= qi - emb
                 and np.isfinite(panel.R[h][j]).sum() >= 8]
        if len(train) < min_train:
            continue
        ws = fit_all(panel, h, train, cur, sig_ic, stats)
        meta = ws.pop("_meta")
        ic0 = spearman_ic(composite(panel.S[i], cur), panel.R[h][i])
        if not np.isfinite(ic0):
            continue
        res["C0"].append(ic0)
        for m in METHODS:
            res[m].append(spearman_ic(composite(panel.S[i], ws[m]), panel.R[h][i]))
        used.append(i)
        hist.append({"date": panel.dates[i], "n_train": len(train), **meta, **{m: ws[m] for m in METHODS}})
    return {m: np.array(v) for m, v in res.items()}, used, hist


# --------------------------------------------------------------------------- #
# 실전 형태 지표: 상위 N / 분위 날짜중립 초과수익
# --------------------------------------------------------------------------- #
SHAPES = ["top10", "top25", "top50", "topQ20", "botD10"]


def shape_edges(c: np.ndarray, r: np.ndarray) -> dict[str, float]:
    """한 날짜: 상위 N 평균 − 코호트 평균(%p). botD10 = 하위 10% 평균 − 코호트 평균(음수일수록 회피 가치 큼)."""
    m = np.isfinite(c) & np.isfinite(r)
    out = {k: np.nan for k in SHAPES}
    n = int(m.sum())
    if n < 20:
        return out
    cc, rr = c[m], r[m]
    order = np.argsort(-cc, kind="mergesort")
    rs = rr[order]
    base = rr.mean()
    for N in (10, 25, 50):
        if n >= 2 * N:
            out[f"top{N}"] = rs[:N].mean() - base
    q = max(1, int(round(n * 0.2)))
    out["topQ20"] = rs[:q].mean() - base
    d = max(1, int(round(n * 0.1)))
    out["botD10"] = rs[-d:].mean() - base
    return out


def shape_series(panel: Panel, w: np.ndarray, h: int, comp_fn=composite, idx=None) -> dict[str, np.ndarray]:
    idx = range(panel.n) if idx is None else idx
    rows = [shape_edges(comp_fn(panel.S[i], w), panel.R[h][i]) for i in idx]
    return {k: np.array([x[k] for x in rows]) for k in SHAPES}


def mean_t(a: np.ndarray) -> tuple[float, float, int]:
    a = a[np.isfinite(a)]
    n = len(a)
    if n == 0:
        return np.nan, np.nan, 0
    sd = a.std(ddof=1) if n > 1 else np.nan
    t = a.mean() / (sd / np.sqrt(n)) if n > 1 and sd > 0 else np.nan
    return float(a.mean()), float(t), n


def fmt_w(keys: list[str], w: np.ndarray, digits: int = 3) -> str:
    return " · ".join(f"{k} {x:.{digits}f}" for k, x in zip(keys, w))
