#!/usr/bin/env python3
"""attr_profit.py — 계획서 §5: 이익은 어디서 나오나. **탐색**이다(규칙 제안으로 쓰지 않는다).

  ① 집중도: 수익 상위 10% 포지션이 이익 합계에서 차지하는 몫, 나머지 90%의 평균 (A 계좌 · M 상위 15 · P 풀)
  ② R배수(수익 ÷ 처음 건 위험)의 분포 — 계좌가 1년에 몇 번 걸어 얼마를 기대할 수 있는지의 재료
  ③ 진입 때의 모습: 풀 안에서 달마다 큰 승자(상위 10%)와 큰 패자(하위 10%), 손절된 것과 안 된 것의 특징 차이
     (특징은 전부 신호일 종가까지의 자료). 달마다 차이를 낸 뒤 달 블록 부트스트랩.

출력: exports/attr_profit_conc.csv · attr_r_stats.csv · attr_profit_features.csv
  python backtest/attr_profit.py      # 먼저 attr_positions.py, attr_stops.py(attr_trades_*.csv)
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

import attr_lib as A  # noqa: E402

FEATURES = [
    ("L", "L(운영 ATR 순위)"), ("L_study", "L(계좌 연구의 순위)"), ("_score_drawdown", "낙폭 점수"), ("_score_atr_risk_ohlc", "ATR 점수(운영 정의)"),
    ("_score_atr_risk", "ATR 점수(종가만)"), ("_score_fundamental", "펀더멘털 점수"),
    ("_score_altman_z", "알트만 점수"), ("_score_piotroski", "피오트로스키 점수"), ("_score_gross_profit", "매출총이익 점수"),
    ("drawdown_pct", "5년 고가 대비 낙폭(%)"), ("atr_pct", "ATR%(운영)"), ("rvol_60", "60일 변동성(연 %)"),
    ("mom_1m", "1개월 수익(%)"), ("mom_3m", "3개월 수익(%)"), ("mom_6m", "6개월 수익(%)"), ("mom_12m", "12개월 수익(%)"),
    ("vs_ma50", "50일 평균 대비(%)"), ("vs_ma200", "200일 평균 대비(%)"), ("bars_since_low", "5년 저가 뒤 지난 봉 수"),
    ("off_low_pct", "5년 저가 대비 위(%)"), ("bars_since_high", "5년 고가 뒤 지난 봉 수"),
    ("log_turnover", "20일 거래대금(log10)"), ("log_price", "주가(log10)"),
    ("raw_op_margin", "영업이익률"), ("raw_debt_to_equity", "부채비율"), ("raw_f_score", "F 점수(원값)"), ("raw_altman_z", "알트만 Z(원값)"),
    ("raw_gross_profitability", "매출총이익 ÷ 자산"), ("raw_revenue_yoy", "매출 성장률"),
    ("_raw_earnings_yield", "이익수익률(분기말만)"), ("_raw_psr", "PSR(분기말만)"), ("_raw_cfo_yield", "현금흐름 수익률(분기말만)"),
]


def prep(df: pd.DataFrame) -> pd.DataFrame:
    d = df.copy()
    d["log_turnover"] = np.log10(d["turnover20"].clip(lower=1.0))
    d["log_price"] = np.log10(d["close_T"].clip(lower=1e-6))
    for c, _ in FEATURES:
        x = d[c].astype(float)
        lo, hi = x.quantile(0.01), x.quantile(0.99)
        d[c] = x.clip(lo, hi)
    return d


def concentration(mk: str, st: str, df: pd.DataFrame, col: str, label: str) -> dict:
    d = df[df[col].notna()]
    v = d[col].to_numpy(dtype=float)
    n = len(v)
    if n < 5:
        return {"market": mk, "set": st, "measure": label, "n": n}
    nt = int(np.ceil(0.10 * n))
    order = np.argsort(-v)
    top, rest = v[order[:nt]], v[order[nt:]]
    gross_profit = v[v > 0].sum()
    r = {"market": mk, "set": st, "measure": label, "n": n, "n_cohorts": int(d["k"].nunique()), "n_top10": nt,
         "mean_all": float(v.mean()), "median_all": float(np.median(v)), "win_share": float((v > 0).mean()),
         "sum_all": float(v.sum()), "sum_top10": float(top.sum()), "sum_rest": float(rest.sum()),
         "top10_share_of_gross_profit": float(top[top > 0].sum() / gross_profit) if gross_profit > 0 else np.nan,
         "mean_top10": float(top.mean()), "mean_rest90": float(rest.mean()),
         "top5pos_share_of_gross_profit": float(np.sort(v)[::-1][:5].clip(min=0).sum() / gross_profit) if gross_profit > 0 else np.nan}
    cs = A.cluster_stat(d[["k", col]], lambda x, c=col: float(np.sort(x[c].to_numpy())[:max(1, len(x) - int(np.ceil(0.10 * len(x))))].mean()))
    r["mean_rest90_lo"], r["mean_rest90_hi"] = cs["lo"], cs["hi"]
    return r


def r_stats(mk: str, st: str, df: pd.DataFrame, col: str, label: str) -> dict:
    """R배수의 분포. n_for_2se = 평균이 0과 2 표준오차만큼 떨어져 보이려면 필요한 (독립) 포지션 수."""
    d = df[df[col].notna()]
    r = d[col].to_numpy(dtype=float)
    cm = A.cluster_mean(d, col)
    sd = float(r.std(ddof=1))
    m = float(r.mean())
    return {"market": mk, "set": st, "measure": label, "n": len(r), "n_cohorts": int(d["k"].nunique()), "r_mean": m, "r_mean_lo": cm["lo"],
            "r_mean_hi": cm["hi"], "r_sd": sd, "r_median": float(np.median(r)), "r_p05": float(np.quantile(r, 0.05)),
            "r_p95": float(np.quantile(r, 0.95)), "r_max": float(r.max()), "share_pos": float((r > 0).mean()),
            "share_above_2r": float((r >= 2).mean()), "n_for_2se": float((2 * sd / m) ** 2) if m > 0 else np.nan}


def decile_contrast(mk: str, d: pd.DataFrame, outcome: str, olabel: str, frac: float = 0.10, min_n: int = 30) -> list:
    """달마다 outcome 상위 frac 대 하위 frac 의 특징 평균 차이 → 달 블록 범위."""
    out = []
    per = {c: [] for c, _ in FEATURES}
    lv = {c: {"w": [], "l": [], "a": [], "sd": []} for c, _ in FEATURES}
    for k, g in d.groupby("k", sort=True):
        g = g[g[outcome].notna()]
        if len(g) < min_n:
            continue
        m = int(np.ceil(frac * len(g)))
        o = g.sort_values(outcome)
        lo, hi = o.iloc[:m], o.iloc[-m:]
        for c, _ in FEATURES:
            if g[c].notna().sum() < min_n * 0.5 or hi[c].notna().sum() < 2 or lo[c].notna().sum() < 2:
                per[c].append(np.nan)
                continue
            per[c].append(hi[c].mean() - lo[c].mean())
            lv[c]["w"].append(hi[c].mean())
            lv[c]["l"].append(lo[c].mean())
            lv[c]["a"].append(g[c].mean())
            lv[c]["sd"].append(g[c].std(ddof=1))
    for c, lab in FEATURES:
        x = np.array(per[c], dtype=float)
        b = A.boot_mean(x)
        sd = float(np.nanmean(lv[c]["sd"])) if lv[c]["sd"] else np.nan
        out.append({"market": mk, "contrast": olabel, "feature": lab, "col": c, "winners": float(np.mean(lv[c]["w"])) if lv[c]["w"] else np.nan,
                    "losers": float(np.mean(lv[c]["l"])) if lv[c]["l"] else np.nan, "all": float(np.mean(lv[c]["a"])) if lv[c]["a"] else np.nan,
                    "diff": b["mean"], "lo": b["lo"], "hi": b["hi"], "n_cohorts": b["n"],
                    "diff_in_sd": b["mean"] / sd if sd and np.isfinite(sd) and sd > 0 else np.nan,
                    "share_pos": float((x[np.isfinite(x)] > 0).mean()) if np.isfinite(x).any() else np.nan})
    return out


def group_contrast(mk: str, d: pd.DataFrame, flag: pd.Series, olabel: str, min_each: int = 3) -> list:
    """달마다 (flag 가 참인 종목 평균 − 거짓인 종목 평균)."""
    out = []
    d = d.assign(_f=flag.to_numpy(dtype=bool))
    for c, lab in FEATURES:
        xs, ws, ls, sds = [], [], [], []
        for k, g in d.groupby("k", sort=True):
            a, b = g.loc[g["_f"], c].dropna(), g.loc[~g["_f"], c].dropna()
            if len(a) < min_each or len(b) < min_each:
                continue
            xs.append(a.mean() - b.mean())
            ws.append(a.mean())
            ls.append(b.mean())
            sds.append(g[c].std(ddof=1))
        x = np.array(xs, dtype=float)
        bm = A.boot_mean(x)
        sd = float(np.nanmean(sds)) if sds else np.nan
        out.append({"market": mk, "contrast": olabel, "feature": lab, "col": c, "winners": float(np.mean(ws)) if ws else np.nan,
                    "losers": float(np.mean(ls)) if ls else np.nan, "all": np.nan, "diff": bm["mean"], "lo": bm["lo"], "hi": bm["hi"],
                    "n_cohorts": bm["n"], "diff_in_sd": bm["mean"] / sd if sd and np.isfinite(sd) and sd > 0 else np.nan,
                    "share_pos": float((x > 0).mean()) if len(x) else np.nan})
    return out


def pooled_contrast(mk: str, d: pd.DataFrame, fa: pd.Series, fb: pd.Series, olabel: str) -> list:
    """합친 평균의 차이(달 군집 부트스트랩) — 상위 15처럼 달마다 종목이 적은 집합용."""
    out = []
    ks = sorted(d["k"].unique())
    for c, lab in FEATURES:
        x = d[d[c].notna()]
        a = x[fa.reindex(x.index).to_numpy(dtype=bool)].groupby("k")[c].agg(["sum", "count"]).reindex(ks).fillna(0.0)
        b = x[fb.reindex(x.index).to_numpy(dtype=bool)].groupby("k")[c].agg(["sum", "count"]).reindex(ks).fillna(0.0)
        if a["count"].sum() < 5 or b["count"].sum() < 5:
            continue
        dd = A.boot_diff_ratio(a["sum"], a["count"], b["sum"], b["count"])
        sd = float(x[c].std(ddof=1))
        out.append({"market": mk, "contrast": olabel, "feature": lab, "col": c, "winners": float(a["sum"].sum() / a["count"].sum()),
                    "losers": float(b["sum"].sum() / b["count"].sum()), "all": float(x[c].mean()), "diff": dd["mean"], "lo": dd["lo"],
                    "hi": dd["hi"], "n_cohorts": dd["n"], "diff_in_sd": dd["mean"] / sd if sd > 0 else np.nan,
                    "n_a": int(a["count"].sum()), "n_b": int(b["count"].sum())})
    return out


def main() -> int:
    conc, feat, rst = [], [], []
    for mk in ("KR", "US"):
        pos = pd.read_parquet(A.ATTR / f"positions_{mk}.parquet")
        P = pos[pos["in_pool"] & pos["complete"]]
        M_ = pos[pos["in_top"] & pos["complete"]]                 # 주 줄: 월말 · 운영 ATR 순위
        M2 = pos[pos["in_top_s"] & pos["complete"]]               # 둘째 줄: 계좌 연구의 순위
        ALL = pos[pos["complete"]]
        for st, fn in (("A", f"attr_trades_{mk}.csv"), ("A2", f"attr_trades_{mk}_study.csv")):
            tr = pd.read_csv(A.EXP / fn)
            conc.append(concentration(mk, st, tr, "pnl", "계좌 손익(처음 자산 = 1 기준 금액)"))
            conc.append(concentration(mk, st, tr, "ret_acct", "포지션 수익률"))
            rst.append(r_stats(mk, st, tr[tr["kind"] != "open"], "r_mult", "운영 계좌의 끝난 거래(2트랜치 반영, 비용 전)"))
        for st, d in (("M", M_), ("M2", M2), ("P", P)):
            conc.append(concentration(mk, st, d, "ret_2.5", "포지션 수익률, 손절 있음"))
            conc.append(concentration(mk, st, d, "hold_ret", "포지션 수익률, 손절 없음"))
            d2 = d.assign(_r=d["ret_2.5"] / (2.5 * d["atr_pct_entry"] / 100.0), _r0=d["hold_ret"] / (2.5 * d["atr_pct_entry"] / 100.0))
            rst.append(r_stats(mk, st, d2, "_r", "손절 2.5×ATR, 한 번에 진입"))
            rst.append(r_stats(mk, st, d2, "_r0", "손절 없음(같은 수량)"))
        conc.append(concentration(mk, "ALL", ALL, "hold_ret", "포지션 수익률, 손절 없음"))
        Pp = prep(P)
        feat += decile_contrast(mk, Pp, "ret_2.5", "풀: 손절을 둔 수익 상위 10% − 하위 10%")
        feat += decile_contrast(mk, Pp, "hold_ret", "풀: 손절 없는 수익 상위 10% − 하위 10%")
        feat += group_contrast(mk, Pp, Pp["stop_2.5"].astype(bool), "풀: 손절된 것 − 안 된 것")
        feat += group_contrast(mk, Pp, Pp["ret_2.5"] >= 0.30, "풀: 손절을 두고도 +30% 이상 − 나머지")
        feat += group_contrast(mk, Pp, Pp["in_top"].astype(bool), "풀: 상위 15에 든 것 − 나머지(참고: 운영 ATR 순위가 고르는 모습)")
        feat += group_contrast(mk, Pp, Pp["in_top_s"].astype(bool), "풀: 상위 15에 든 것 − 나머지(참고: 계좌 연구의 순위가 고르는 모습)")
        Mp = prep(M_)
        feat += pooled_contrast(mk, Mp, Mp["ret_2.5"] >= 0.30, Mp["stop_2.5"].astype(bool), "상위 15(운영 ATR 순위): +30% 이상으로 끝난 것 − 손절된 것")
        print(f"[{mk}] 끝", flush=True)
    pd.DataFrame(conc).round(5).to_csv(A.EXP / "attr_profit_conc.csv", index=False)
    pd.DataFrame(feat).round(5).to_csv(A.EXP / "attr_profit_features.csv", index=False)
    pd.DataFrame(rst).round(5).to_csv(A.EXP / "attr_r_stats.csv", index=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
