#!/usr/bin/env python3
"""entry_explore.py — 탐색(사전 등록 §7). **확정 검정과 분리된 사후 분석이다.** 여기서 나온 것은 권고의 근거가 아니다.

  python backtest/entry_explore.py            # 약 3분, 네트워크 없음

표본은 확정 검정과 같다: 진입일 줄을 모두 합치고(한국 4줄, 미국 2줄) 통계는 달력 월 단위로 낸다. 순위는 운영 ATR 순위(`Lr`).
시도한 것(개수는 결과 문서에 적는다):
  A 분해      가설 특징 11개의 3분위마다 손절 비율 · 손절된 포지션의 평균 R · 손절되지 않은 포지션의 평균 R
  B 순위(L)   L(두 정의)과 그 6개 신호가 op_R·손절·수익을 맞히는가, L 순위 구간별 수준
  C 레짐별    가설 특징 11개의 IC를 지수 200일선 위·아래 신호일로 나눔
  D ATR 통제  가설 특징 10개의 IC를 ATR% 3분위 안에서
  E 재진입    지난달에 샀다면 이미 손절됐을 종목을 이번 달에 다시 사면
  F 날짜 특징 지수·풀 상태 10개와 그 묶음의 성적
  G 합성 모형 발견 표본에서 한 번 맞춘 순위 모형을 보류 표본·다른 시장에 그대로 적용
  H 모양      6개 특징의 5분위 곡선
  I 시총 구간 한국 자료의 미래 참조(2026-05 시총 1,000억 원 하한)가 수익에 드러나는지
  J 연도별    주요 가설 5개의 IC·3분위 차이를 신호 연도별로
(같은 절의 다른 탐색: entry_explore_timing.py 진입 방식 4가지 · entry_explore_premise.py 폭락하지 않은 종목에 같은 출구 ·
 entry_rules.py --tag explore 계좌)

출력: exports/entry_explore_{decomp,L,Lbuckets,regime,atr_neutral,misc,dates,model,shapes,capbias,years}.csv
"""
from __future__ import annotations

import numpy as np
import pandas as pd

import entry_lib as E
from entry_hypo import HYP, LAGS, load, nw_ols, spearman, boot_stat

FEATS = [(h, f, s) for h, f, s, _ in HYP]
L_PARTS = ["Lr", "L", "atr_score_ohlc", "_score_atr_risk", "_score_drawdown", "_score_fundamental", "_score_altman_z", "_score_piotroski",
           "_score_gross_profit"]
MODEL_X = ["px_ma200", "px_ma50", "ret_6m", "mom_12_1", "days_since_low", "drawdown_pct", "value3", "log_turn20", "atr_pct", "ret_1m",
           "Lr", "off_low52", "vol250", "tv_trend", "quality2"]


def mm(s: pd.Series) -> float:
    """날짜별 값 → 달력 월 평균 → 그 평균."""
    s = s.dropna()
    return float(E.month_mean(s, s.index).mean()) if len(s) else np.nan


def msum(s: pd.Series, lag: int) -> dict:
    s = s.dropna()
    return E.summarize(E.month_mean(s, s.index).to_numpy(), lag) if len(s) else E.summarize(np.array([]), lag)


def tercile_label(g: pd.DataFrame, feat: str) -> pd.Series:
    x = g[feat]
    if x.dropna().nunique() <= 2:
        return x.map({0.0: 0, 1.0: 2})
    r = x.groupby(g["date"]).rank(pct=True)
    return pd.Series(np.where(r.isna(), np.nan, np.where(r <= 1 / 3, 0, np.where(r <= 2 / 3, 1, 2))), index=g.index)


def decomp(df: pd.DataFrame, mk: str) -> list[dict]:
    rows = []
    pool = df[df["pool"] & df["op_R"].notna()].copy()
    pool["stopped"] = (pool["kind"] == "stop").astype(float)
    pool["bigwin"] = (pool["op_R"] >= 3).astype(float)
    for hid, feat, _ in FEATS:
        g = pool[pool["days_since_low"] > 20] if hid == "H6" else pool
        g = g.assign(_t=tercile_label(g, feat)).dropna(subset=["_t"])
        for smp in ("disc", "hold"):
            x = g[g["sample"] == smp]
            for t, name in ((0, "하위"), (1, "가운데"), (2, "상위")):
                y = x[x["_t"] == t]
                if y.empty:
                    continue
                by = y.groupby("date")
                rows.append({"market": mk, "sample": smp, "hyp": hid, "feature": feat, "tercile": name, "n_dates": int(by.ngroups),
                             "n_names": float(by.size().mean()), "stop_share": mm(by["stopped"].mean()),
                             "R_if_stopped": mm(y[y["stopped"] == 1].groupby("date")["op_R"].mean()),
                             "R_if_not": mm(y[y["stopped"] == 0].groupby("date")["op_R"].mean()),
                             "R_median_if_not": float(y.loc[y["stopped"] == 0, "op_R"].median()),
                             "R_mean": mm(by["op_R"].mean()), "R_2t_mean": mm(by["op_R_2t"].mean()),
                             "big_win_share": mm(by["bigwin"].mean()), "op_xs": mm(by["op_xs"].mean())})
    return rows


def context_L(df: pd.DataFrame, mk: str) -> tuple[list[dict], list[dict]]:
    rows, buckets = [], []
    for smp in ("disc", "hold"):
        g = df[df["pool"] & (df["sample"] == smp)]
        for feat in L_PARTS:
            for tg in ("op_R", "op_R_2t", "stop60", "stop250", "fwd_250", "fwd_60"):
                pm = E.per_month(g, feat, tg)
                s = E.summarize(pm["ic"].to_numpy(), LAGS[tg])
                sp = E.summarize((pm["top"] - pm["bot"]).to_numpy(), LAGS[tg])
                rows.append({"market": mk, "sample": smp, "feature": feat, "target": tg, "ic": s["mean"], "t_nw": s["t_nw"], "lo": s["lo"],
                             "hi": s["hi"], "share_pos": s["share_pos"], "n_months": s["n_dates"], "spread": sp["mean"], "spread_t": sp["t_nw"],
                             "spread_lo": sp["lo"], "spread_hi": sp["hi"], "top": float(pm["top"].mean()), "bot": float(pm["bot"].mean())})
        b = pd.cut(g["pool_rank"], [0, 15, 30, 60, 120, 1e9], labels=["1-15", "16-30", "31-60", "61-120", "121+"])
        for name, y in g.groupby(b, observed=True):
            by = y.groupby("date")
            buckets.append({"market": mk, "sample": smp, "bucket": str(name), "n_names": float(by.size().mean()),
                            **{c: mm(by[c].mean()) for c in ("op_R", "op_R_2t", "op_ret", "stop60", "stop250", "xs_250", "op_xs", "fwd_250")}})
    return rows, buckets


def regime_split(df: pd.DataFrame, dts: pd.DataFrame, mk: str) -> list[dict]:
    rows = []
    for smp in ("disc", "hold"):
        base = df[df["pool"] & (df["sample"] == smp)]
        for hid, feat, _ in FEATS + [("L", "Lr", 1)]:
            g = base[base["days_since_low"] > 20] if hid == "H6" else base
            for tg in ("op_R", "fwd_250"):
                pdx = E.per_date(g, feat, tg).merge(dts[["date", "idx_above200"]], on="date")
                a, b = pdx.loc[pdx["idx_above200"], "ic"], pdx.loc[~pdx["idx_above200"], "ic"]
                rows.append({"market": mk, "sample": smp, "hyp": hid, "feature": feat, "target": tg, "ic_above": float(a.mean()), "n_above": int(a.notna().sum()),
                             "ic_below": float(b.mean()), "n_below": int(b.notna().sum())})
    return rows


def atr_neutral(df: pd.DataFrame, mk: str) -> list[dict]:
    rows = []
    for smp in ("disc", "hold"):
        base = df[df["pool"] & (df["sample"] == smp)].copy()
        base["_a"] = base.groupby("date")["atr_pct"].rank(pct=True)
        base["_a"] = np.where(base["_a"] <= 1 / 3, 0, np.where(base["_a"] <= 2 / 3, 1, 2))
        for hid, feat, _ in FEATS + [("L", "Lr", 1)]:
            if feat == "atr_pct":
                continue
            g = base[base["days_since_low"] > 20] if hid == "H6" else base
            ics = [E.per_date(g[g["_a"] == a], feat, "op_R", min_names=12).set_index("date")["ic"] for a in (0, 1, 2)]
            s = msum(pd.concat(ics, axis=1).mean(axis=1), 11)
            rows.append({"market": mk, "sample": smp, "hyp": hid, "feature": feat, "ic_within_atr": s["mean"], "t_nw": s["t_nw"], "lo": s["lo"],
                         "hi": s["hi"], "share_pos": s["share_pos"], "n_months": s["n_dates"]})
    return rows


def reentry(df: pd.DataFrame, dts: pd.DataFrame, mk: str) -> list[dict]:
    """같은 줄의 지난 신호일에 샀다면 이번 신호일까지 손절로 나갔을 종목(이번에도 풀에 있음) 대 그렇지 않은 종목."""
    cpk = {(ln, int(k)): int(cp) for ln, k, cp in zip(dts["line"], dts["k"], dts["cp"])}
    p = df[df["pool"]][["line", "ticker", "k", "kind", "hold"]].copy()
    p["k"] = p["k"] + 1
    now = np.array([cpk.get((ln, int(k)), np.nan) for ln, k in zip(p["line"], p["k"])], dtype=float)
    prev = np.array([cpk.get((ln, int(k) - 1), np.nan) for ln, k in zip(p["line"], p["k"])], dtype=float)
    p["prev_stop"] = ((p["kind"] == "stop") & (p["hold"] <= now - prev - 1)).astype(float)
    cur = df[df["pool"]].merge(p[["line", "ticker", "k", "prev_stop"]], on=["line", "ticker", "k"], how="left")
    rows = []
    for smp in ("disc", "hold"):
        for grp, mask in (("pool", cur["pool"]), ("top15", cur["top15_r"])):
            g = cur[mask & (cur["sample"] == smp) & cur["prev_stop"].notna()]
            rec = {"market": mk, "sample": smp, "what": "재진입(지난 신호일에 샀다면 손절)", "group": grp}
            for v, name in ((1.0, "yes"), (0.0, "no")):
                y = g[g["prev_stop"] == v]
                by = y.groupby("date")
                rec.update({f"n_{name}": float(by.size().mean()) if len(y) else 0.0,
                            f"op_R_{name}": mm(by["op_R"].mean()) if len(y) else np.nan,
                            f"stop60_{name}": mm(by["stop60"].mean()) if len(y) else np.nan,
                            f"stop250_{name}": mm(by["stop250"].mean()) if len(y) else np.nan})
            d = g[g["prev_stop"] == 1].groupby("date")["op_R"].mean() - g[g["prev_stop"] == 0].groupby("date")["op_R"].mean()
            s = msum(d, 11)
            rec.update(d_op_R=s["mean"], d_t=s["t_nw"], d_lo=s["lo"], d_hi=s["hi"], n_months=s["n_dates"])
            rows.append(rec)
    return rows


def date_timing(dd: pd.DataFrame, mk: str, nl: int) -> list[dict]:
    dd = dd.sort_values("date").reset_index(drop=True)
    fp = E.EXP / f"entry_premise_dates_{mk}.csv"
    if fp.exists():      # 폭락 묶음의 비중: 그 신호일 이전의 가장 가까운 월말 값(미래 참조 없이)
        pr = pd.read_csv(fp, parse_dates=["date"])[["date", "crash_share"]].sort_values("date")
        dd = pd.merge_asof(dd, pr, on="date", direction="backward")
    feats = ["idx_vs_200", "idx_ret_6m", "idx_ret_12m", "idx_dd_252", "idx_vol60", "knife_share", "breadth_ma50", "pool_dd_median", "n_pool"]
    if "crash_share" in dd.columns:
        feats.append("crash_share")
    rows = []
    for smp in ("disc", "hold", "all"):
        g = dd if smp == "all" else dd[dd["sample"] == smp]
        for f in feats:
            for tg in ("top_op_R", "pool_op_R", "pool_xs_250", "pool_op_xs"):
                y, x, mo = g[tg].to_numpy(float), g[f].to_numpy(float), g["month"].to_numpy()
                ok = np.isfinite(y) & np.isfinite(x)
                if len(np.unique(mo[ok])) < 10:
                    continue
                rho = spearman(x[ok], y[ok])
                _, t = nw_ols(y[ok], E.WL.rankdata(x[ok]) / ok.sum(), 11 * nl)
                lo, hi = boot_stat(spearman, [x[ok], y[ok]], mo[ok], B=2000)
                rows.append({"market": mk, "sample": smp, "feature": f, "target": tg, "spearman": rho, "t_nw": t, "lo": lo, "hi": hi,
                             "n_dates": int(ok.sum()), "n_months": int(len(np.unique(mo[ok])))})
    return rows


def _pct(df: pd.DataFrame, cols: list[str]) -> np.ndarray:
    X = df.groupby("date")[cols].rank(pct=True).to_numpy(float)
    return np.where(np.isfinite(X), X, 0.5) - 0.5


def model(dfs: dict[str, pd.DataFrame]) -> list[dict]:
    """발견 표본에서 한 번 맞춘 릿지 순위 모형(특징 백분위 → op_R 백분위). 계수는 고정해 보류 표본과 다른 시장에 그대로 쓴다."""
    rows, betas = [], {}
    for mk, df in dfs.items():
        tr = df[df["pool"] & (df["sample"] == "disc") & df["op_R"].notna()]
        X = _pct(tr, MODEL_X)
        y = tr.groupby("date")["op_R"].rank(pct=True).to_numpy(float) - 0.5
        lam = 0.1 * len(tr) / 12.0                       # 고정(고르지 않는다): 특징 분산(1/12)의 10% 크기
        betas[mk] = np.linalg.solve(X.T @ X + lam * np.eye(X.shape[1]), X.T @ y)
    for fit_mk, beta in betas.items():
        for app_mk, df in dfs.items():
            g = df[df["pool"]].copy()
            g["_m"] = _pct(g, MODEL_X) @ beta
            for smp in ("disc", "hold"):
                x = g[g["sample"] == smp]
                pm = E.per_month(x, "_m", "op_R")
                s = E.summarize(pm["ic"].to_numpy(), 11)
                top = x[x.groupby("date")["_m"].rank(ascending=False, method="first") <= 15].groupby("date")
                ltop = x[x["pool_rank"] <= 15].groupby("date")
                ds = msum(top["op_R"].mean() - ltop["op_R"].mean(), 11)
                ds2 = msum(top["op_R"].mean() - x.groupby("date")["op_R"].mean(), 11)
                rows.append({"fit": fit_mk, "apply": app_mk, "sample": smp, "in_sample": bool(fit_mk == app_mk and smp == "disc"),
                             "ic": s["mean"], "t_nw": s["t_nw"], "lo": s["lo"], "hi": s["hi"], "share_pos": s["share_pos"], "n_months": s["n_dates"],
                             "top15_op_R": mm(top["op_R"].mean()), "L_top15_op_R": mm(ltop["op_R"].mean()),
                             "pool_op_R": mm(x.groupby("date")["op_R"].mean()),
                             "top15_stop250": mm(top["stop250"].mean()), "top15_op_xs": mm(top["op_xs"].mean()),
                             "d_vs_L": ds["mean"], "d_vs_L_t": ds["t_nw"], "d_vs_L_lo": ds["lo"], "d_vs_L_hi": ds["hi"],
                             "d_vs_pool": ds2["mean"], "d_vs_pool_t": ds2["t_nw"], "d_vs_pool_lo": ds2["lo"], "d_vs_pool_hi": ds2["hi"]})
    for mk, b in betas.items():
        for f, v in zip(MODEL_X, b):
            rows.append({"fit": mk, "apply": "계수", "sample": f, "ic": float(v)})
    return rows


def shapes(df: pd.DataFrame, mk: str) -> list[dict]:
    rows = []
    for smp in ("disc", "hold"):
        g = df[df["pool"] & (df["sample"] == smp)].copy()
        for feat in ("drawdown_pct", "atr_pct", "off_low52", "px_ma200", "value3", "Lr"):
            q = g.groupby("date")[feat].rank(pct=True)
            g["_q"] = np.where(q.isna(), np.nan, np.ceil(q * 5).clip(1, 5))
            for qi, y in g.dropna(subset=["_q"]).groupby("_q"):
                by = y.groupby("date")
                rows.append({"market": mk, "sample": smp, "feature": feat, "quintile": int(qi), "feat_median": float(y[feat].median()),
                             **{c: mm(by[c].mean()) for c in ("op_R", "op_R_2t", "stop60", "stop250", "xs_250", "op_xs", "fwd_250")}})
    return rows


def capbias(df: pd.DataFrame, mk: str) -> list[dict]:
    """한국 자료의 미래 참조 점검: 살아 있는 종목은 2026-05 시총 1,000억 원 이상만 있다. 신호 시점 시총이 그 아래였던 종목은
    '그 뒤에 올라서 자료에 남은' 종목이므로 이후 수익이 유난히 높게 나와야 한다(치우침이 실제로 있는지 확인)."""
    if mk != "KR":
        return []
    rows = []
    g = df[df["pool"] & df["mcap_pit"].notna()].copy()
    g["cap"] = pd.cut(g["mcap_pit"], [0, 1e11, 2e11, 5e11, 1e18], labels=["1,000억 미만", "1,000 ~ 2,000억", "2,000 ~ 5,000억", "5,000억 이상"])
    for smp in ("disc", "hold"):
        for name, y in g[g["sample"] == smp].groupby("cap", observed=True):
            by = y.groupby("date")
            rows.append({"market": mk, "sample": smp, "cap_at_signal": str(name), "rows": int(len(y)), "n_names": float(by.size().mean()),
                         "delisted_share": float(y["delisted_file"].mean()),
                         **{c: mm(by[c].mean()) for c in ("fwd_60", "fwd_250", "xs_250", "op_R", "stop250")}})
    return rows


def years(df: pd.DataFrame, mk: str) -> list[dict]:
    rows = []
    g = df[df["pool"]]
    for hid, feat in (("H1", "px_ma200"), ("H3", "ret_6m"), ("H7", "drawdown_pct"), ("H8", "value3"), ("H11", "atr_pct")):
        pdx = E.per_date(g, feat, "op_R")
        pdx["year"] = pd.to_datetime(pdx["date"]).dt.year
        for y, x in pdx.groupby("year"):
            rows.append({"market": mk, "hyp": hid, "feature": feat, "year": int(y), "n_dates": int(x["ic"].notna().sum()), "ic": float(x["ic"].mean()),
                         "spread": float((x["top"] - x["bot"]).mean())})
    return rows


def main() -> int:
    out = {k: [] for k in ("decomp", "L", "Lbuckets", "regime", "atr_neutral", "misc", "dates", "shapes", "capbias", "years")}
    dfs = {}
    for mk in E.MKS:
        df, dts = load(mk)
        dfs[mk] = df
        out["decomp"] += decomp(df, mk)
        a, b = context_L(df, mk)
        out["L"] += a
        out["Lbuckets"] += b
        out["regime"] += regime_split(df, dts, mk)
        out["atr_neutral"] += atr_neutral(df, mk)
        out["misc"] += reentry(df, dts, mk)
        dd = pd.read_csv(E.EXP / f"entry_dates_{mk}.csv", parse_dates=["date"])
        out["dates"] += date_timing(dd, mk, len(E.LINES[mk]))
        out["shapes"] += shapes(df, mk)
        out["capbias"] += capbias(df, mk)
        out["years"] += years(df, mk)
        print(f"[{mk}] 탐색 A~F·H~J 끝", flush=True)
    out["model"] = model(dfs)
    for k, rows in out.items():
        pd.DataFrame(rows).round(5).to_csv(E.EXP / f"entry_explore_{k}.csv", index=False)
    pd.set_option("display.width", 250)
    pd.set_option("display.max_columns", 60)
    pd.set_option("display.max_rows", 400)
    for k in ("Lbuckets", "misc", "capbias", "model"):
        print(f"\n=== {k}")
        print(pd.DataFrame(out[k]).round(3).to_string(index=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
