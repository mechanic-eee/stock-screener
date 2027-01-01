#!/usr/bin/env python3
"""entry_hypo.py — 사전 등록한 가설 14개를 발견 표본에서, 그다음 그대로 보류 표본에서 검정한다. 네트워크 없음.

  python backtest/entry_hypo.py                                  # 기준: 진입일 줄을 모두 합친 표본 · 운영 ATR 순위 (약 2분)
  python backtest/entry_hypo.py --lines me --rank close --tag r1  # 둘째 줄: 월말만 · 종가 ATR 순위(1차 실행과 같은 표본)

입력: exports/exit_ohlc_cache/tmsim/entry/{feat,tgt,dates}_{mk}_{line}.parquet
출력(꼬리표가 있으면 파일 이름 끝에 붙는다):
      exports/entry_hypo_stats.csv     — 가설 × 시장 × 표본 × 모집단 × 목표: IC 평균·t·구간·3분위 차이
      exports/entry_hypo_levels.csv    — 3분위 묶음의 수준(op_R·손절 비율·지수 대비 수익)
      exports/entry_hypo_perdate.csv   — 주 목표(op_R)의 날짜별 IC(줄·달 표시)
      exports/entry_hypo_lines.csv     — 주 목표 IC의 줄별 평균
      exports/entry_hypo_datelevel.csv — H9·T1·T2(신호일 단위)
      exports/entry_hypo_verdict.csv · entry_hypo_verdict.json — 사전 등록 §4의 판정
      exports/entry_dates_{KR,US}.csv  — 신호일마다의 지수 상태와 그 묶음의 성적
정의·기준: exports/entry_prereg_2027-01-01.md §3 ~ §4, 수정 A1·A2.
  통계의 단위는 달력 월이다: 날짜별 IC·3분위 차이를 신호일의 달마다 평균한 월 시계열에 Newey-West t와 12개월 블록 부트스트랩을 적용한다.
"""
from __future__ import annotations

import argparse
import json

import numpy as np
import pandas as pd

import entry_lib as E

# (가설, 특징, 기대 부호(0 = 양측), 부분집합)
HYP = [("H1", "px_ma200", +1, None), ("H2", "px_ma50", +1, None), ("H3", "ret_6m", +1, None), ("H4", "mom_12_1", +1, None),
       ("H5", "knife", -1, None), ("H6", "days_since_low", +1, "nonknife"), ("H7", "drawdown_pct", -1, None),
       ("H8", "value3", +1, None), ("H10", "log_turn20", 0, None), ("H11", "atr_pct", -1, None), ("H12", "ret_1m", +1, None)]
SECONDARY = [("H10b", "log_mcap", 0, None)]                 # 보조(판정에 쓰지 않는다)
LAGS = {"op_R": 11, "op_R_2t": 11, "op_ret": 11, "op_xs": 11, "stop20": 0, "stop60": 2, "stop250": 11,
        "fwd_60": 2, "fwd_120": 5, "fwd_250": 11, "xs_60": 2, "xs_120": 5, "xs_250": 11}
IC_TARGETS = ["op_R", "op_R_2t", "op_ret", "stop20", "stop60", "stop250", "fwd_60", "fwd_120", "fwd_250"]
LEVEL_TARGETS = ["op_R", "op_R_2t", "stop60", "stop250", "xs_60", "xs_120", "xs_250", "op_xs", "op_ret"]
PRIMARY = "op_R"
T_STRICT, T_MOD, T_HOLD, SHARE_HOLD = 2.91, 1.96, 1.65, 0.60
BIG_CAP = 3e11            # 한국 보조 점검: 시점 고정 시총 3,000억 원 이상


def load(mk: str, lines=None, rank: str = "ohlc") -> tuple[pd.DataFrame, pd.DataFrame]:
    """줄을 합친 표. `Lr`·`rank_r`·`top15_r` = 고른 순위 정의(ohlc = 운영 ATR 순위, close = 연구 정의)."""
    df, d = E.load_lines(mk, lines)
    df["Lr"] = df["L_ohlc"] if rank == "ohlc" else df["L"]
    df["top15_r"] = df["top15_ohlc"] if rank == "ohlc" else df["top15"]
    df["pool_rank"] = df[df["pool"]].groupby("date")["Lr"].rank(ascending=False, method="first")
    df["top50"] = df["pool"] & (df["pool_rank"] <= 50)
    return df, d


def universes(df: pd.DataFrame, mk: str) -> dict[str, pd.Series]:
    u = {"pool": df["pool"], "top50": df["top50"]}
    if mk == "KR":
        u["bigcap"] = df["pool"] & (df["mcap_pit"] >= BIG_CAP)
    return u


def subset(g: pd.DataFrame, sub: str | None) -> pd.DataFrame:
    return g[g["days_since_low"] > 20] if sub == "nonknife" else g


def nw_ols(y: np.ndarray, x: np.ndarray, lags: int) -> tuple[float, float]:
    """y = a + b x 의 기울기와 Newey-West t."""
    m = np.isfinite(y) & np.isfinite(x)
    y, x = y[m], x[m]
    n = len(y)
    if n < 8 or x.max() == x.min():
        return np.nan, np.nan
    X = np.column_stack([np.ones(n), x])
    XtXi = np.linalg.inv(X.T @ X)
    beta = XtXi @ X.T @ y
    u = y - X @ beta
    Z = X * u[:, None]
    L = int(min(lags, n - 2))
    S = Z.T @ Z
    for j in range(1, L + 1):
        G = Z[j:].T @ Z[:-j]
        S += (1.0 - j / (L + 1.0)) * (G + G.T)
    V = XtXi @ S @ XtXi
    se = np.sqrt(max(V[1, 1], 1e-18))
    return float(beta[1]), float(beta[1] / se)


def boot_stat(fn, arrays: list[np.ndarray], months: np.ndarray, B: int = E.BOOT_B) -> tuple[float, float]:
    """여러 시계열(신호일 단위)을 같은 달력 월 블록(12개월)으로 다시 뽑아 fn(...)의 95% 구간."""
    idx = E.month_blocks(months, B=B)
    if not idx:
        return np.nan, np.nan
    vals = np.array([fn(*[a[ix] for a in arrays]) for ix in idx])
    vals = vals[np.isfinite(vals)]
    if len(vals) < B * 0.5:
        return np.nan, np.nan
    lo, hi = np.quantile(vals, [0.025, 0.975])
    return float(lo), float(hi)


def diff_by_dummy(y: np.ndarray, dmy: np.ndarray) -> float:
    a, b = y[(dmy > 0.5) & np.isfinite(y)], y[(dmy < 0.5) & np.isfinite(y)]
    return float(a.mean() - b.mean()) if len(a) >= 2 and len(b) >= 2 else np.nan


def spearman(x: np.ndarray, y: np.ndarray) -> float:
    return E.ic_one(x, y, min_names=8)


def run_market(mk: str, lines, rank: str):
    df, dts = load(mk, lines, rank)
    nl = len(lines)
    line_of = dict(zip(dts["date"], dts["line"]))
    stats, levels, perdate, byline, verdict = [], [], [], [], {}
    for uname, mask in universes(df, mk).items():
        for smp in ("disc", "hold"):
            base = df[mask & (df["sample"] == smp)]
            for hid, feat, sign, sub in HYP + SECONDARY:
                g = subset(base, sub)
                for tg in IC_TARGETS:
                    pm = E.per_month(g, feat, tg)
                    s = E.summarize(pm["ic"].to_numpy(), LAGS[tg])
                    sp = E.summarize((pm["top"] - pm["bot"]).to_numpy(), LAGS[tg])
                    stats.append({"market": mk, "universe": uname, "sample": smp, "hyp": hid, "feature": feat, "sign": sign,
                                  "target": tg, "n_months": s["n_dates"], "n_dates": int(pm["n_dates"].sum()) if len(pm) else 0,
                                  "n_names": float(pm["n"].mean()) if len(pm) else np.nan, "ic": s["mean"],
                                  "t_nw": s["t_nw"], "lo": s["lo"], "hi": s["hi"], "share_pos": s["share_pos"],
                                  "spread": sp["mean"], "spread_t": sp["t_nw"], "spread_lo": sp["lo"], "spread_hi": sp["hi"],
                                  "top": float(pm["top"].mean()) if len(pm) else np.nan, "bot": float(pm["bot"].mean()) if len(pm) else np.nan,
                                  "all": float(pm["all"].mean()) if len(pm) else np.nan})
                    if tg == PRIMARY and uname == "pool":
                        pdx = E.per_date(g, feat, tg)
                        pdx["line"] = pdx["date"].map(line_of)
                        for r in pdx.itertuples():
                            perdate.append({"market": mk, "sample": smp, "hyp": hid, "line": r.line, "date": str(pd.Timestamp(r.date).date()),
                                            "ic": r.ic, "top": r.top, "bot": r.bot, "all": r.all, "n": r.n})
                        for ln, x in pdx.groupby("line"):
                            byline.append({"market": mk, "sample": smp, "hyp": hid, "line": ln, "n_dates": int(x["ic"].notna().sum()),
                                           "ic": float(x["ic"].mean()), "share_pos": float((x["ic"].dropna() > 0).mean()),
                                           "spread": float((x["top"] - x["bot"]).mean())})
                for tg in LEVEL_TARGETS:
                    pm = E.per_month(g, feat, tg)
                    sp = E.summarize((pm["top"] - pm["bot"]).to_numpy(), LAGS[tg])
                    levels.append({"market": mk, "universe": uname, "sample": smp, "hyp": hid, "feature": feat, "target": tg,
                                   "n_months": sp["n_dates"], "top": float(pm["top"].mean()) if len(pm) else np.nan,
                                   "bot": float(pm["bot"].mean()) if len(pm) else np.nan, "all": float(pm["all"].mean()) if len(pm) else np.nan,
                                   "spread": sp["mean"], "spread_lo": sp["lo"], "spread_hi": sp["hi"]})
    st = pd.DataFrame(stats)

    # ---- 판정: 종목 가설
    def row(hid, smp, uname="pool", tg=PRIMARY):
        r = st[(st["hyp"] == hid) & (st["sample"] == smp) & (st["universe"] == uname) & (st["target"] == tg)]
        return r.iloc[0] if len(r) else None

    for hid, feat, sign, sub in HYP:
        d, h = row(hid, "disc"), row(hid, "hold")
        verdict[hid] = judge(sign, d["ic"], d["t_nw"], d["lo"], d["hi"], d["spread"], h["ic"], h["t_nw"], h["share_pos"],
                             extra={"feature": feat, "disc_n": int(d["n_months"]), "hold_n": int(h["n_months"]),
                                    "disc_spread": d["spread"], "disc_spread_lo": d["spread_lo"], "disc_spread_hi": d["spread_hi"],
                                    "hold_spread": h["spread"], "hold_spread_lo": h["spread_lo"], "hold_spread_hi": h["spread_hi"],
                                    "disc_stop60_ic": row(hid, "disc", tg="stop60")["ic"], "hold_stop60_ic": row(hid, "hold", tg="stop60")["ic"],
                                    "disc_fwd250_ic": row(hid, "disc", tg="fwd_250")["ic"], "hold_fwd250_ic": row(hid, "hold", tg="fwd_250")["ic"],
                                    "disc_top50_ic": row(hid, "disc", "top50")["ic"], "hold_top50_ic": row(hid, "hold", "top50")["ic"]})

    # ---- H9: 퀄리티 IC × 레짐 (신호일 단위, 달 블록)
    pool = df[df["pool"]]
    date_rows = []
    for smp in ("disc", "hold"):
        g = pool[pool["sample"] == smp]
        pdx = E.per_date(g, "quality2", PRIMARY).merge(dts[["date", "idx_above200", "month"]], on="date").sort_values("date")
        y, below = pdx["ic"].to_numpy(float), (~pdx["idx_above200"].to_numpy(bool)).astype(float)
        ok = np.isfinite(y)
        y, below, mo = y[ok], below[ok], pdx["month"].to_numpy()[ok]
        nb, na = len(np.unique(mo[below > 0.5])), len(np.unique(mo[below < 0.5]))
        if nb >= 4 and na >= 4:
            b, t = nw_ols(y, below, LAGS[PRIMARY] * nl)
            lo, hi = boot_stat(diff_by_dummy, [y, below], mo)
        else:
            b, t, lo, hi = np.nan, np.nan, np.nan, np.nan
        date_rows.append({"market": mk, "sample": smp, "hyp": "H9", "stat": "IC(아래) − IC(위)", "value": b, "t_nw": t, "lo": lo, "hi": hi,
                          "n_a": int((below > 0.5).sum()), "n_b": int((below < 0.5).sum()), "months_a": nb, "months_b": na,
                          "mean_a": float(y[below > 0.5].mean()) if nb else np.nan, "mean_b": float(y[below < 0.5].mean()) if na else np.nan})

    # ---- T1 · T2: 신호일 단위
    top = df[df["top15_r"]].groupby("date").agg(top_op_R=("op_R", "mean"), top_op_R_2t=("op_R_2t", "mean"), top_xs_250=("xs_250", "mean"),
                                                top_stop60=("stop60", "mean"), top_op_xs=("op_xs", "mean"))
    pl = pool.groupby("date").agg(pool_op_R=("op_R", "mean"), pool_op_R_2t=("op_R_2t", "mean"), pool_xs_250=("xs_250", "mean"),
                                  pool_xs_120=("xs_120", "mean"), pool_xs_60=("xs_60", "mean"), pool_stop60=("stop60", "mean"),
                                  pool_op_xs=("op_xs", "mean"), pool_fwd_250=("fwd_250", "mean"))
    dd = dts.merge(top, left_on="date", right_index=True, how="left").merge(pl, left_on="date", right_index=True, how="left")
    for smp in ("disc", "hold"):
        g = dd[dd["sample"] == smp].sort_values("date")
        for tg in ("top_op_R", "pool_op_R", "top_xs_250", "pool_xs_250", "pool_stop60", "top_op_R_2t", "pool_op_xs"):
            y = g[tg].to_numpy(float)
            ab = g["idx_above200"].to_numpy(bool).astype(float)
            ok = np.isfinite(y)
            yy, aa, mo = y[ok], ab[ok], g["month"].to_numpy()[ok]
            ma, mb = len(np.unique(mo[aa > 0.5])), len(np.unique(mo[aa < 0.5]))
            if ma >= 4 and mb >= 4:
                b, t = nw_ols(yy, aa, 11 * nl)
                lo, hi = boot_stat(diff_by_dummy, [yy, aa], mo)
            else:
                b, t, lo, hi = np.nan, np.nan, np.nan, np.nan
            date_rows.append({"market": mk, "sample": smp, "hyp": "T1", "target": tg, "stat": "평균(위) − 평균(아래)", "value": b,
                              "t_nw": t, "lo": lo, "hi": hi, "n_a": int((aa > 0.5).sum()), "n_b": int((aa < 0.5).sum()), "months_a": ma, "months_b": mb,
                              "mean_a": float(yy[aa > 0.5].mean()) if ma else np.nan, "mean_b": float(yy[aa < 0.5].mean()) if mb else np.nan})
            x = g["breadth_ma200"].to_numpy(float)[ok]
            if len(np.unique(mo)) >= 8:
                rho = spearman(x, yy)
                rk = E.WL.rankdata(x) / len(x)
                _, t2 = nw_ols(yy, rk, 11 * nl)
                lo2, hi2 = boot_stat(spearman, [x, yy], mo)
            else:
                rho, t2, lo2, hi2 = np.nan, np.nan, np.nan, np.nan
            date_rows.append({"market": mk, "sample": smp, "hyp": "T2", "target": tg, "stat": "신호일 사이 Spearman", "value": rho,
                              "t_nw": t2, "lo": lo2, "hi": hi2, "n_a": int(len(yy)), "n_b": 0, "months_a": len(np.unique(mo)), "months_b": 0,
                              "mean_a": np.nan, "mean_b": np.nan})
    dr = pd.DataFrame(date_rows)

    def drow(hid, smp, tg=None):
        r = dr[(dr["hyp"] == hid) & (dr["sample"] == smp)]
        if tg is not None:
            r = r[r["target"] == tg]
        return r.iloc[0]

    for hid, sign, tg in (("H9", +1, None), ("T1", 0, "top_op_R"), ("T2", +1, "top_op_R")):
        d, h = drow(hid, "disc", tg), drow(hid, "hold", tg)
        verdict[hid] = judge(sign, d["value"], d["t_nw"], d["lo"], d["hi"], d["value"], h["value"], h["t_nw"], None,
                             extra={"feature": {"H9": "quality2 × 레짐", "T1": "idx_above200", "T2": "breadth_ma200"}[hid],
                                    "disc_n": int(d["months_a"] + d["months_b"]) if hid != "T2" else int(d["months_a"]),
                                    "hold_n": int(h["months_a"] + h["months_b"]) if hid != "T2" else int(h["months_a"])})
    return st, pd.DataFrame(levels), pd.DataFrame(perdate), pd.DataFrame(byline), dr, verdict, dd


def judge(sign: int, d_ic, d_t, d_lo, d_hi, d_spread, h_ic, h_t, h_share, extra: dict | None = None) -> dict:
    """사전 등록 §4. sign = 0 이면 양측(발견의 부호를 보류에서 확인)."""
    fin = lambda v: v is not None and np.isfinite(v)                                           # noqa: E731
    exp = sign if sign != 0 else (int(np.sign(d_ic)) if fin(d_ic) else 0)
    d_sign_ok = fin(d_ic) and exp != 0 and np.sign(d_ic) == exp
    ci_out = fin(d_lo) and fin(d_hi) and (d_lo > 0 or d_hi < 0)
    sp_ok = fin(d_spread) and np.sign(d_spread) == exp
    strict = bool(d_sign_ok and fin(d_t) and abs(d_t) >= T_STRICT and ci_out and sp_ok)
    mod = bool(d_sign_ok and fin(d_t) and abs(d_t) >= T_MOD and ci_out and sp_ok)
    h_sign_ok = fin(h_ic) and exp != 0 and np.sign(h_ic) == exp
    if h_share is None:
        share_ok, share_exp = True, None
    else:
        share_exp = float(h_share if exp > 0 else 1.0 - h_share) if fin(h_share) else np.nan
        share_ok = fin(share_exp) and share_exp >= SHARE_HOLD
    hold = bool(h_sign_ok and fin(h_t) and exp * h_t >= T_HOLD and share_ok)
    if strict and hold:
        label = "통과(강)"
    elif mod and hold:
        label = "통과(중)"
    elif not d_sign_ok and fin(d_ic) and sign != 0:
        label = "미통과(발견에서 반대 부호)"
    elif mod:
        label = "미통과(발견만)"
    elif hold:
        label = "미통과(보류만)"
    else:
        label = "미통과"
    out = {"expected_sign": sign, "disc_ic": d_ic, "disc_t": d_t, "disc_lo": d_lo, "disc_hi": d_hi, "disc_strict": strict,
           "disc_moderate": mod, "hold_ic": h_ic, "hold_t": h_t, "hold_share_expected": share_exp, "hold_confirm": hold, "label": label}
    out.update(extra or {})
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--lines", nargs="+", default=None, help="진입일 줄(기본: 시장의 모든 줄)")
    ap.add_argument("--rank", choices=["ohlc", "close"], default="ohlc", help="순위의 ATR 점수 정의")
    ap.add_argument("--tag", default="")
    args = ap.parse_args()
    tag = f"_{args.tag}" if args.tag else ""
    sts, lvs, pds, bls, drs, vrows, allv = [], [], [], [], [], [], {}
    for mk in E.MKS:
        lines = [x for x in (args.lines or E.LINES[mk]) if x in E.LINES[mk]]
        st, lv, pdx, bl, dr, verdict, dd = run_market(mk, lines, args.rank)
        sts.append(st)
        lvs.append(lv)
        pds.append(pdx)
        bls.append(bl)
        drs.append(dr)
        allv[mk] = verdict
        for hid, v in verdict.items():
            vrows.append({"market": mk, "hyp": hid, **v})
        dd.drop(columns=["k", "cp"]).round(4).to_csv(E.EXP / f"entry_dates{tag}_{mk}.csv", index=False)
    pd.concat(sts).round(5).to_csv(E.EXP / f"entry_hypo_stats{tag}.csv", index=False)
    pd.concat(lvs).round(5).to_csv(E.EXP / f"entry_hypo_levels{tag}.csv", index=False)
    pd.concat(pds).round(5).to_csv(E.EXP / f"entry_hypo_perdate{tag}.csv", index=False)
    pd.concat(bls).round(5).to_csv(E.EXP / f"entry_hypo_lines{tag}.csv", index=False)
    pd.concat(drs).round(5).to_csv(E.EXP / f"entry_hypo_datelevel{tag}.csv", index=False)
    v = pd.DataFrame(vrows)
    v.round(5).to_csv(E.EXP / f"entry_hypo_verdict{tag}.csv", index=False)
    (E.EXP / f"entry_hypo_verdict{tag}.json").write_text(
        json.dumps({"lines": args.lines or "all", "rank": args.rank,
                    "thresholds": {"t_strict": T_STRICT, "t_moderate": T_MOD, "t_hold": T_HOLD, "share_hold": SHARE_HOLD},
                    "verdict": allv}, ensure_ascii=False, indent=1,
                   default=lambda o: None if (isinstance(o, float) and not np.isfinite(o)) else (bool(o) if isinstance(o, np.bool_) else float(o))),
        encoding="utf-8")
    pd.set_option("display.width", 250)
    pd.set_option("display.max_columns", 40)
    pd.set_option("display.max_rows", 200)
    cols = ["market", "hyp", "feature", "expected_sign", "disc_ic", "disc_t", "disc_lo", "disc_hi", "disc_n", "disc_spread", "hold_ic", "hold_t",
            "hold_share_expected", "hold_n", "hold_spread", "label"]
    print(v[cols].round(3).to_string(index=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
