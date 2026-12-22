#!/usr/bin/env python3
"""신규 신호 3종(vol250·skew_250·high52_prox)의 순수 표본외 시험.

사전 등록: docs/signal-candidates-2026-12-22.md §1.3 (이 스크립트를 돌리기 전에 작성).
표본내 = sigcand_panel(KR 클린 11날짜, US 31날짜), 표본외 = wopt_oos_panel(2025-03 이후 분기말).
점수곡선은 표본내 분위로 고정했고 표본외를 보고 고치지 않는다. 네트워크 없음, 약 1분.

  python backtest/sigcand_oos.py
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backtest"))
sys.path.insert(0, str(ROOT / "src"))
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

from wopt_oos_panel import load_linked  # noqa: E402

EXP = ROOT / "exports"
LIVE = {"drawdown": .10, "atr_risk": .20, "fundamental": .25, "altman_z": .18, "piotroski": .20, "gross_profit": .10}
H = (60, 120, 250)
CURVES = {
    "vol250": ("mar_250", [(1.2, 100), (2.0, 75), (3.0, 45), (4.5, 20), (7.0, 0)]),
    "skew": ("skew_250", [(-1.5, 90), (0.0, 60), (0.8, 45), (2.5, 10)]),
    "high52": ("high52_prox", [(0.35, 10), (0.6, 50), (0.85, 90)]),
}
SETS = {
    "현행(6신호)": {},
    "+vol250 0.20": {"vol250": .20},
    "+skew 0.10": {"skew": .10},
    "+high52 0.10": {"high52": .10},
    "+vol250 0.20 & high52 0.10": {"vol250": .20, "high52": .10},
    "ATR→vol250 대체": {"vol250": .20, "atr_risk": 0.0},
    "[2차] +vol250 0.20 & skew 0.10": {"vol250": .20, "skew": .10},
}


def ic(x: np.ndarray, y: np.ndarray) -> float:
    ok = np.isfinite(x) & np.isfinite(y)
    if ok.sum() < 8:
        return np.nan
    a, b = pd.Series(x[ok]).rank().to_numpy(), pd.Series(y[ok]).rank().to_numpy()
    if a.std() == 0 or b.std() == 0:
        return np.nan
    return float(np.corrcoef(a, b)[0, 1])


def mt(v) -> str:
    v = np.asarray([x for x in v if np.isfinite(x)])
    if not len(v):
        return "—"
    t = v.mean() / (v.std(ddof=1) / np.sqrt(len(v))) if len(v) > 1 and v.std(ddof=1) > 0 else np.nan
    return f"{v.mean():+.3f} (t{t:+.1f}, {len(v)})"


def features(close: np.ndarray) -> tuple[float, float, float]:
    """T까지의 종가 → (mar_250 %, skew_250, high52_prox). sigcand_price/vol_deepdive와 같은 정의."""
    c = close[-251:]
    if len(c) < 200 or not np.all(np.isfinite(c)) or np.any(c <= 0):
        return np.nan, np.nan, np.nan
    r = c[1:] / c[:-1] - 1.0
    d = r - r.mean()
    s = d.std()
    return float(np.abs(r).mean() * 100), float((d ** 3).mean() / s ** 3) if s > 0 else np.nan, float(c[-1] / close[-252:].max())


def composite(df: pd.DataFrame, extra: dict) -> np.ndarray:
    w = {**LIVE, **{k: v for k, v in extra.items() if k in LIVE}}
    num, den = np.zeros(len(df)), np.zeros(len(df))
    cols = [(f"_score_{k}", v) for k, v in w.items()] + [(f"_s_{k}", v) for k, v in extra.items() if k not in LIVE]
    for c, v in cols:
        x = df[c].to_numpy(float)
        ok = np.isfinite(x)
        num[ok] += v * x[ok]
        den[ok] += v
    return np.where(den > 0, num / np.where(den > 0, den, 1), np.nan)


def add_scores(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    for k, (col, pts) in CURVES.items():
        xs, ys = zip(*pts)
        v = df[col].to_numpy(float)
        df[f"_s_{k}"] = np.where(np.isfinite(v), np.interp(v, xs, ys), np.nan)
    return df


def edges(score: np.ndarray, r: np.ndarray) -> tuple[float, float]:
    """(상위 50 − 코호트, 하위 10% − 코호트) %p."""
    ok = np.isfinite(score) & np.isfinite(r)
    s, y = score[ok], r[ok]             # fwd_* 는 이미 % 단위
    if len(s) < 60:
        return np.nan, np.nan
    o = np.argsort(-s, kind="stable")
    return float(y[o[:50]].mean() - y.mean()), float(y[o[-max(5, len(s) // 10):]].mean() - y.mean())


def report(name: str, df: pd.DataFrame) -> dict:
    df = add_scores(df)
    dates = sorted(df["date"].unique())
    groups = [df[df["date"] == d] for d in dates]
    print(f"\n### {name} — {len(df)}행, {len(dates)}날짜")
    print("신호 단독 IC (점수: 높을수록 좋음)          60d                  120d                 250d")
    single = {}
    for k in ("atr_risk", *CURVES):
        col = f"_score_{k}" if k in LIVE else f"_s_{k}"
        cells = [[ic(g[col].to_numpy(float), g[f"fwd_{h}"].to_numpy(float)) for g in groups] for h in H]
        single[k] = float(np.nanmean([np.nanmean(c) for c in cells if np.isfinite(c).any()]))
        print(f"  {k:<34}" + "".join(f"{mt(c):<21}" for c in cells))
    print("합성 IC 와 현행 대비 Δ                       60d                  120d                 250d              Δ(세 지평 평균)")
    base, out = None, {}
    for label, extra in SETS.items():
        cells = []
        for h in H:
            cells.append(np.array([ic(composite(g, extra), g[f"fwd_{h}"].to_numpy(float)) for g in groups]))
        if base is None:
            base = cells
        deltas = [np.nanmean(c - b) for c, b in zip(cells, base) if np.isfinite(c - b).any()]
        out[label] = {"delta": float(np.mean(deltas)), "per_h": deltas,
                      "win": [int(np.nansum((c - b) > 0)) for c, b in zip(cells, base)]}
        print(f"  {label:<32}" + "".join(f"{mt(c):<21}" for c in cells) + f"{out[label]['delta']:+.4f}  이긴 날짜 {out[label]['win']}")
    print("실전 형태(날짜중립 %p): 상위 50 − 코호트 / 하위 10% − 코호트   [60d | 120d | 250d]")
    for label, extra in SETS.items():
        cells = []
        for h in H:
            e = [edges(composite(g, extra), g[f"fwd_{h}"].to_numpy(float)) for g in groups]
            t, b = np.array([x[0] for x in e]), np.array([x[1] for x in e])
            cells.append((np.nanmean(t) if np.isfinite(t).any() else np.nan, np.nanmean(b) if np.isfinite(b).any() else np.nan))
        out[label]["edge"] = cells
        print(f"  {label:<32}" + " | ".join(f"{t:+5.1f} / {b:+5.1f}" for t, b in cells))
    return {"single": single, "sets": out}


def main() -> None:
    res = {}
    for m in ("KR", "US"):
        s = pd.read_parquet(EXP / f"sigcand_panel_{m}.parquet")
        res[(m, "in")] = report(f"{m} 표본내" + (" (클린 11날짜)" if m == "KR" else " (31날짜)"), s[s["clean"]] if m == "KR" else s)
        o = pd.read_parquet(EXP / f"wopt_oos_panel_{m}.parquet")
        series, _meta, _cal = load_linked(m)
        rows, bad = [], 0
        for t, pos, bar in zip(o["ticker"], o["pos"], pd.to_datetime(o["bar_date"])):
            g = series.get(t)
            if g is None or int(pos) >= len(g) or pd.Timestamp(g["date"].iloc[int(pos)]) != bar:
                bad += 1
                rows.append((np.nan,) * 3)
                continue
            rows.append(features(g["close"].to_numpy(float)[: int(pos) + 1]))
        o[["mar_250", "skew_250", "high52_prox"]] = rows
        print(f"\n[{m}] 표본외 정렬 불일치 {bad}건 / {len(o)}행 · 신호 결측 {o['mar_250'].isna().mean():.1%}")
        res[(m, "oos")] = report(f"{m} 순수 표본외 (2025-03~)", o)
    print("\n=== 사전 등록 판정 (docs/signal-candidates §1.3) ===")
    for k in CURVES:
        a, b = res[("KR", "oos")]["single"][k], res[("US", "oos")]["single"][k]
        print(f"  (1) {k:<8} 단독 표본외 IC 평균: KR {a:+.3f} · US {b:+.3f} → {'통과' if a > 0 and b > 0 else '탈락'}")
    base = {m: res[(m, "oos")]["sets"]["현행(6신호)"]["edge"] for m in ("KR", "US")}
    for label in list(SETS)[1:]:
        d = {(m, k): res[(m, k)]["sets"][label]["delta"] for m in ("KR", "US") for k in ("in", "oos")}
        worst = 0.0
        for m in ("KR", "US"):
            for (t, b), (t0, b0) in zip(res[(m, "oos")]["sets"][label]["edge"], base[m]):
                if np.isfinite(t):
                    worst = min(worst, t - t0, b0 - b)      # 상위는 클수록, 하위는 작을수록 좋다
        c2, c3, c4 = d[("KR", "oos")] >= 0 and d[("US", "oos")] >= 0, d[("KR", "in")] > 0 and d[("US", "in")] > 0, worst >= -2.0
        print(f"  {label:<28} (2)표본외 Δ KR {d[('KR','oos')]:+.4f} US {d[('US','oos')]:+.4f} {'○' if c2 else '✗'} · "
              f"(3)표본내 Δ KR {d[('KR','in')]:+.4f} US {d[('US','in')]:+.4f} {'○' if c3 else '✗'} · (4)최악 {worst:+.1f}%p {'○' if c4 else '✗'}")


if __name__ == "__main__":
    main()
