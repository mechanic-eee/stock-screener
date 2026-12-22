#!/usr/bin/env python3
"""선택 지표 등급과 투자 스타일 7종 시험 — 규칙은 docs/월가-지표-옵션-2026-12-23.md §0.3~0.4에 먼저 고정했다.

  python backtest/options_eval.py        (네트워크 없음, 약 1분. 먼저 options_panel.py KR·US)
출력: exports/options_results.md (표), exports/options_results.json (evidence.py 숫자의 원본)
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import sigcand_common as C  # noqa: E402
from screener.filters import base as fbase  # noqa: E402

fbase.load_all()
BASE = {"drawdown": .10}
STYLES = {
    "기본 모델": {"fundamental": .25, "piotroski": .20, "atr_risk": .20, "altman_z": .18, "gross_profit": .10},
    "퀄리티형": {"gross_profit": .20, "roic": .20, "cfo_assets": .20, "altman_z": .15, "interest_cover": .15, "margin_trend": .10},
    "마법공식형": {"earnings_yield": .50, "roic": .50},
    "딥밸류형": {"valuation": .30, "cfo_yield": .25, "psr": .15, "altman_z": .15, "interest_cover": .15},
    "저위험형": {"long_vol": .40, "beta": .20, "atr_risk": .20, "max_ret": .20},
    "추세 전환형": {"trend_template": .40, "mom_12_1": .20, "high52": .20, "updown_vol": .20},
    "성장형": {"rev_growth": .35, "interest_cover": .25, "rule40": .20, "margin_trend": .20},
}
CORE = STYLES["기본 모델"]
NEW = ["roic", "cfo_assets", "interest_cover", "cash_runway", "earnings_yield", "psr", "cfo_yield", "rev_growth",
       "margin_trend", "rule40", "mom_12_1", "trend_template", "updown_vol", "beta", "max_ret"]
REF = ["long_vol", "skewness", "high52", "valuation"]
OLD = [*CORE, "drawdown", "share_issuance", "vcp_contraction", "relative_strength", "weekly_macd", "macd_cross", "rsi",
       "bollinger", "moving_average", "obv_accumulation", "volume_surge", "accruals"]
H = (60, 120, 250)


def col(df: pd.DataFrame, key: str) -> np.ndarray:
    for c in (f"_opt_{key}", f"_score_{key}"):
        if c in df:
            return df[c].to_numpy(float)
    return np.full(len(df), np.nan)


def comp(df: pd.DataFrame, w: dict) -> tuple[np.ndarray, np.ndarray]:
    """(앱과 같은 가중평균 점수, 자료가 있는 가중치 비율[기본 낙폭 제외])."""
    S = np.column_stack([col(df, k) for k in w])
    W = np.array(list(w.values()))
    ok = np.isfinite(S)
    den = (ok * W).sum(1)
    score = np.where(den > 0, np.nansum(np.where(ok, S * W, 0.0), axis=1) / np.where(den > 0, den, 1), np.nan)
    opt = np.array([k not in BASE for k in w])
    return score, (ok[:, opt] * W[opt]).sum(1) / W[opt].sum() if opt.any() else den


def ics(df: pd.DataFrame, x: np.ndarray, h: int) -> pd.Series:
    d = pd.DataFrame({"date": df["date"].to_numpy(), "x": x, "r": df[f"fwd_{h}"].to_numpy(float)})
    return C.ic_series(d, "x", "r")


def m_t(s) -> tuple[float, float, int]:
    v = np.asarray([x for x in s if x == x], float)
    return (float(v.mean()) if len(v) else np.nan, C.tstat(v), len(v))


def indicator(ins: pd.DataFrame, oos: pd.DataFrame, key: str) -> dict:
    out: dict = {"cover": float(np.isfinite(col(ins, key)).mean())}
    live = {**BASE, **CORE}
    ctrl = {k: w for k, w in live.items() if k != key}
    for h in (120, 250):
        x = col(ins, key)
        out[f"ic{h}"], out[f"t{h}"], out[f"n{h}"] = m_t(ics(ins, x, h))
        d = pd.DataFrame({"date": ins["date"].to_numpy(), "x": x, "r": ins[f"fwd_{h}"].to_numpy(float), "c": comp(ins, ctrl)[0]})
        out[f"r{h}"], out[f"rt{h}"], _ = m_t(C.within_bin_ic_series(d, "x", "r", "c"))
    plus = {**ctrl, key: live.get(key, .10)}
    for name, df in (("in", ins), ("oos", oos)):
        a, b = comp(df, plus)[0], comp(df, ctrl)[0]
        hs = H if name == "oos" else (120, 250)
        ds = [float((ics(df, a, h) - ics(df, b, h)).mean()) for h in hs]
        out[f"d_{name}"] = float(np.nanmean(ds)) if np.isfinite(ds).any() else np.nan
    solo = [float(ics(oos, col(oos, key), h).mean()) for h in H]
    out["ic_oos"] = float(np.nanmean(solo)) if np.isfinite(solo).any() else np.nan
    out["grade"] = grade(out)
    return out


def grade(r: dict) -> str:
    if r["cover"] < .30 or min(r["n120"], r["n250"]) < 8:
        return "시험 못 함"
    pos, t, rt = r["ic120"] > 0 and r["ic250"] > 0, max(r["t120"], r["t250"]), max(r["rt120"], r["rt250"])
    if pos and t >= 3:
        if rt < 2:
            return "겹침"
        if r["r120"] > 0 and r["r250"] > 0:
            bad = r["ic_oos"] == r["ic_oos"] and (r["ic_oos"] <= 0 or r["d_oos"] < 0)
            return "약함" if bad else "유효"
    return "약함" if pos and t >= 1.5 else "효과 없음"


def style(df: pd.DataFrame, w: dict, hs) -> dict:
    s, cov = comp(df, {**BASE, **w})
    s0, cov0 = comp(df, {**BASE, **CORE})
    s, s0 = np.where(cov > .5 + 1e-9, s, np.nan), np.where(cov0 > .5 + 1e-9, s0, np.nan)      # 가중치 절반 초과(§0.4 정정)
    both = np.isfinite(s) & np.isfinite(s0)
    out: dict = {"cover": float(np.isfinite(s).mean())}
    for h in hs:
        own = ics(df, s, h)
        out[f"ic{h}"], out[f"t{h}"], out[f"n{h}"] = m_t(own)
        a, b = ics(df, np.where(both, s, np.nan), h), ics(df, np.where(both, s0, np.nan), h)
        out[f"dic{h}"], out[f"dt{h}"], _ = m_t(a - b)
        out[f"cic{h}"], out[f"cbase{h}"] = float(a.mean()), float(b.mean())      # 둘 다 자격이 있는 종목에서
        r = df[f"fwd_{h}"].to_numpy(float)
        med, crash, beat = [], [], []
        for _, g in pd.DataFrame({"d": df["date"].to_numpy(), "s": s, "r": r}).dropna().groupby("d"):
            if len(g) < 100:
                continue
            top = g.sort_values("s", ascending=False, kind="stable")["r"].to_numpy()[:50]
            med.append(np.median(top)), crash.append((top <= -50).mean() * 100), beat.append(np.median(top) - np.median(g["r"]))
        out[f"med{h}"], out[f"crash{h}"], out[f"beat{h}"] = (float(np.mean(v)) if v else np.nan for v in (med, crash, beat))
    return out


def main() -> int:
    L, res = [], {"indicators": {}, "styles": {}}

    def emit(s=""):
        print(s, flush=True)
        L.append(s)

    data = {}
    for m in ("KR", "US"):
        p = pd.read_parquet(C.EXPORTS / f"options_panel_{m}.parquet")
        data[m] = (p[(p["sample"] == "in") & p["clean"]], p[p["sample"] == "oos"])
    f = lambda v, t=None: "—" if v != v else (f"{v:+.3f}" + (f" ({t:.1f})" if t is not None else ""))   # noqa: E731
    for title, keys in (("새 지표", NEW), ("기존 참고 지표", REF), ("기존 지표", OLD)):
        emit(f"\n### {title}\n")
        emit("| 지표 | 시장 | 커버 | IC 120일 (t) | IC 250일 (t) | 잔차 120일 (t) | 잔차 250일 (t) | Δ 표본내 | 표본외 IC | Δ 표본외 | 등급 |")
        emit("|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|")
        for k in keys:
            for m in ("KR", "US"):
                r = indicator(*data[m], k)
                res["indicators"].setdefault(k, {})[m] = r
                emit(f"| {fbase.get(k).label} `{k}` | {m} | {r['cover']:.0%} | {f(r['ic120'], r['t120'])} | {f(r['ic250'], r['t250'])} | "
                     f"{f(r['r120'], r['rt120'])} | {f(r['r250'], r['rt250'])} | {f(r['d_in'])} | {f(r['ic_oos'])} | {f(r['d_oos'])} | {r['grade']} |")
    for m in ("KR", "US"):
        for name, df, hs in (("표본내", data[m][0], (120, 250)), ("표본외 2025-03~", data[m][1], (60, 120, 250))):
            emit(f"\n### 스타일 — {m} {name} ({df['date'].nunique()}날짜)\n")
            emit("| 스타일 | 자격 종목 | " + " | ".join(f"IC {h}일 (t)" for h in hs) + " | " + " | ".join(f"IC차 {h}일 (t)" for h in hs)
                 + " | " + " | ".join(f"상위50 중앙값 {h}일" for h in hs) + " | " + " | ".join(f"반토막 {h}일" for h in hs) + " | 상위50−전체 중앙값 " + "/".join(map(str, hs)) + " |")
            emit("|---|---:|" + "---:|" * (4 * len(hs) + 1))
            for s, w in STYLES.items():
                r = style(df, w, hs)
                res["styles"].setdefault(s, {}).setdefault(m, {})["in" if name == "표본내" else "oos"] = r
                emit(f"| {s} | {r['cover']:.0%} | " + " | ".join(f(r[f'ic{h}'], r[f't{h}']) for h in hs) + " | "
                     + " | ".join(f(r[f'dic{h}'], r[f'dt{h}']) for h in hs) + " | " + " | ".join(f"{r[f'med{h}']:+.1f}%" for h in hs)
                     + " | " + " | ".join(f"{r[f'crash{h}']:.1f}%" for h in hs) + " | " + " / ".join(f"{r[f'beat{h}']:+.1f}" for h in hs) + " |")
    (C.EXPORTS / "options_results.md").write_text("\n".join(L) + "\n", encoding="utf-8")
    (C.EXPORTS / "options_results.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
