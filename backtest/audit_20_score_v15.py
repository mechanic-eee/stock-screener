#!/usr/bin/env python3
"""audit_20_score_v15.py — 점수 질문 1(한국 가치 지표 V15)을 **내 코드로 다시 계산**한다. scoreq_lib / wopt_lib 를 가져오지 않는다.

입력: exports/options_panel_KR.parquet(12월 23일 산출물), 시세 parquet, exports/scoreq_fund_2026-09-30.csv(9월 코호트 재무 신호).
하는 일
  1. 표본내(2022-06 ~ 2024-12 분기말 11날짜)·표본외(12월분)에서 L과 V15의 날짜별 순위상관(Spearman), Δ, 블록 부트스트랩.
  2. 상위 15·30·50, 하위 10%의 날짜중립 초과수익 변화.
  3. 새 칸 3개의 수익률을 시세에서 직접 만들어 Δ를 다시 잰다.
  4. **정말 새 자료만:** 2026-06-30 코호트의 61~119일째, 2025-12-31 코호트의 121~239일째 수익(12월에 본 창을 뺀 나머지)으로 Δ를 잰다.
  5. 선택 효과: 12월에 시험한 선택 지표 19개를 같은 방식(.15)으로 얹은 Δ 전부 + 가치 점수를 종목끼리 뒤섞은 순열 검정.
  6. 가치 묶음이 '싼가'를 재는지 '흑자인가'를 재는지: 이익·현금흐름이 0 이하인 종목 표시만 넣은 변형과 견준다.
출력: exports/audit_score_v15.json, exports/audit_score_options19.csv
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
EXP = ROOT / "exports"
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass
pd.set_option("display.width", 250)
pd.set_option("display.max_rows", 200)

LIVE = {"drawdown": .10, "atr_risk": .20, "fundamental": .25, "altman_z": .18, "piotroski": .20, "gross_profit": .10}
VAL3 = ("earnings_yield", "psr", "cfo_yield")
H = (60, 120, 250)


def column(df: pd.DataFrame, key: str) -> np.ndarray:
    for c in (f"_x_{key}", f"_opt_{key}", f"_score_{key}"):
        if c in df.columns:
            return df[c].to_numpy(dtype=float)
    raise KeyError(key)


def composite(df: pd.DataFrame, w: dict) -> np.ndarray:
    num = np.zeros(len(df))
    den = np.zeros(len(df))
    for k, x in w.items():
        if x <= 0:
            continue
        v = column(df, k)
        ok = np.isfinite(v)
        num[ok] += x * v[ok]
        den[ok] += x
    out = np.full(len(df), np.nan)
    m = den > 1e-12
    out[m] = num[m] / den[m]
    return out


def spearman(a: np.ndarray, b: np.ndarray, min_n: int = 8) -> float:
    m = np.isfinite(a) & np.isfinite(b)
    if m.sum() < min_n:
        return np.nan
    x = pd.Series(a[m]).rank().to_numpy()
    y = pd.Series(b[m]).rank().to_numpy()
    if x.max() == x.min():
        return np.nan
    x, y = x - x.mean(), y - y.mean()
    d = np.sqrt((x * x).sum() * (y * y).sum())
    return float((x * y).sum() / d) if d > 0 else np.nan


def per_date(df: pd.DataFrame, score: np.ndarray, ret: str) -> pd.Series:
    out = {}
    r = df[ret].to_numpy(dtype=float)
    for d, ix in df.groupby("date").indices.items():
        if np.isfinite(r[ix]).sum() >= 8:
            out[pd.Timestamp(d)] = spearman(score[ix], r[ix])
    return pd.Series(out).sort_index()


def edges(df: pd.DataFrame, score: np.ndarray, ret: str) -> pd.DataFrame:
    rows = []
    r = df[ret].to_numpy(dtype=float)
    for d, ix in df.groupby("date").indices.items():
        c, rr = score[ix], r[ix]
        m = np.isfinite(c) & np.isfinite(rr)
        n = int(m.sum())
        if np.isfinite(rr).sum() < 8 or n < 20:
            continue
        order = np.argsort(-c[m], kind="mergesort")
        rs = rr[m][order]
        base = rr[m].mean()
        rec = {"date": pd.Timestamp(d)}
        for N in (15, 30, 50):
            rec[f"top{N}"] = rs[:N].mean() - base if n >= 2 * N else np.nan
        rec["bot10"] = rs[-max(1, int(round(n * 0.1))):].mean() - base
        rows.append(rec)
    return pd.DataFrame(rows).set_index("date").sort_index() if rows else pd.DataFrame()


def block_boot(x: np.ndarray, block: int = 4, B: int = 5000, seed: int = 7) -> tuple[float, float]:
    x = x[np.isfinite(x)]
    n = len(x)
    rng = np.random.default_rng(seed)
    nb = int(np.ceil(n / block))
    means = np.empty(B)
    for b in range(B):
        st = rng.integers(0, n, size=nb)
        idx = ((st[:, None] + np.arange(block)[None, :]) % n).reshape(-1)[:n]
        means[b] = x[idx].mean()
    return float(np.quantile(means, .025)), float(np.quantile(means, .975))


def delta_table(df: pd.DataFrame, base: np.ndarray, var: np.ndarray, rets: dict) -> dict:
    out, hm, series = {}, [], {}
    for h, rc in rets.items():
        a, b = per_date(df, base, rc), per_date(df, var, rc)
        d = (b - a).dropna()
        if len(d):
            out[str(h)] = {"d": float(d.mean()), "n": int(len(d)), "win": int((d > 0).sum()), "base_ic": float(a.mean()), "var_ic": float(b.mean())}
            hm.append(float(d.mean()))
            series[h] = d
    out["head"] = float(np.mean(hm)) if hm else np.nan
    if series:
        hd = pd.concat(series, axis=1).mean(axis=1)
        out["head_by_date"] = {str(k.date()): round(float(v), 4) for k, v in hd.items()}
        out["head_win"] = int((hd > 0).sum())
        out["head_n"] = int(len(hd))
        if len(hd) >= 3:
            lo, hi = block_boot(hd.to_numpy())
            out["head_ci_block4"] = [lo, hi]
            sd = hd.std(ddof=1)
            out["head_t"] = float(hd.mean() / (sd / np.sqrt(len(hd)))) if sd > 0 else np.nan
            out["head_loo_min"] = float(min((hd.sum() - v) / (len(hd) - 1) for v in hd))
    return out


def edge_delta(df: pd.DataFrame, base: np.ndarray, var: np.ndarray, rets: dict) -> dict:
    out = {}
    for k in ("top15", "top30", "top50", "bot10"):
        per = {}
        for h, rc in rets.items():
            a, b = edges(df, base, rc), edges(df, var, rc)
            if len(a) and a[k].notna().any():
                per[str(h)] = {"base": float(a[k].mean()), "var": float(b[k].mean()), "d": float((b[k] - a[k]).mean())}
        out[k] = {"by_h": per, "avg_d": float(np.mean([x["d"] for x in per.values()])) if per else np.nan}
    return out


# ------------------------------------------------------------------ 시세(새 칸용, 내 방식의 이어 붙이기)
def linked_kr() -> tuple[dict, np.ndarray]:
    old = pd.read_parquet(EXP / "prices_kr.parquet", columns=["ticker", "date", "adj_close"])
    deli = pd.read_parquet(EXP / "prices_kr_delisted.parquet", columns=["ticker", "date", "adj_close"])
    ext = pd.read_parquet(EXP / "wopt_px_ext_kr.parquet")
    for d in (old, deli, ext):
        d["date"] = pd.to_datetime(d["date"])
    ext = ext[np.isfinite(ext["close"].astype(float)) & (ext["close"].astype(float) > 0)]
    ext_by = {t: g.sort_values("date") for t, g in ext.groupby("ticker", sort=False)}
    out = {}
    for t, g in old.sort_values(["ticker", "date"]).groupby("ticker", sort=False):
        d, c = g["date"].to_numpy(dtype="datetime64[ns]"), g["adj_close"].to_numpy(dtype=float)
        e = ext_by.get(t)
        if e is not None and len(e):
            ed, ec = e["date"].to_numpy(dtype="datetime64[ns]"), e["close"].to_numpy(dtype=float)
            common = np.intersect1d(d, ed)
            if len(common):
                ds = common.max()
                f = c[d == ds][0] / ec[ed == ds][0]
                new = ed > d[-1]
                if f > 0 and new.any():
                    d, c = np.concatenate([d, ed[new]]), np.concatenate([c, ec[new] * f])
        out[t] = (d, c)
    for t, g in deli.sort_values(["ticker", "date"]).groupby("ticker", sort=False):
        out[t] = (g["date"].to_numpy(dtype="datetime64[ns]"), g["adj_close"].to_numpy(dtype=float))
    b = pd.read_parquet(EXP / "wopt_bench.parquet")
    cal = np.sort(pd.to_datetime(b.loc[b["market"] == "KR", "date"]).to_numpy(dtype="datetime64[ns]"))
    return out, cal


def fwd_between(series: dict, cal: np.ndarray, tickers, T: pd.Timestamp, a: int, b: int) -> np.ndarray:
    """T의 마지막 봉을 0으로 두고, a번째 봉 종가 → b번째 봉 종가의 수익률(%). 시세가 달력 끝 5일 전에 끊긴 종목은 마지막 종가까지."""
    out = np.full(len(tickers), np.nan)
    guard = cal[-1] - np.timedelta64(5, "D")
    Tn = np.datetime64(T)
    for i, t in enumerate(tickers):
        s = series.get(t)
        if s is None:
            continue
        d, c = s
        pos = int(np.searchsorted(d, Tn, side="right")) - 1
        if pos < 0 or pos + a >= len(c):
            continue
        j = pos + b
        if j < len(c):
            out[i] = (c[j] / c[pos + a] - 1) * 100.0
        elif d[-1] < guard:
            out[i] = (c[-1] / c[pos + a] - 1) * 100.0
    return out


def main() -> int:
    res: dict = {}
    p = pd.read_parquet(EXP / "options_panel_KR.parquet")
    p["date"] = pd.to_datetime(p["date"])
    # 9월 코호트 재무 신호(연구가 만든 csv) — 비어 있는 곳만 채운다
    fs = pd.read_csv(EXP / "scoreq_fund_2026-09-30.csv", dtype={"ticker": str})
    fs = fs[fs["market"] == "KR"].copy()
    fs["date"] = pd.to_datetime(fs["date"])
    res["sept_fund_csv"] = {"rows": int(len(fs)), "fund_period_counts": fs["fund_period"].value_counts().to_dict(),
                            "max_fund_period": str(fs["fund_period"].dropna().max()), "fund4_share": float(
                                fs[[f"_score_{k}" for k in ("fundamental", "altman_z", "piotroski", "gross_profit")]].notna().all(axis=1).mean())}
    sc = [c for c in fs.columns if c.startswith("_score_")]
    p = p.merge(fs[["ticker", "date", *sc]].rename(columns={c: c + "__s" for c in sc}), on=["ticker", "date"], how="left")
    for c in sc:
        p[c] = p[c].where(p[c].notna(), p[c + "__s"])
    p = p.drop(columns=[c + "__s" for c in sc]).sort_values(["date", "ticker"]).reset_index(drop=True)
    V15 = {**LIVE, **{k: .05 for k in VAL3}}
    ins = p[(p["sample"] == "in") & p["clean"]].reset_index(drop=True)
    oos = p[(p["sample"] == "oos") & (p["date"] <= "2026-06-30")].reset_index(drop=True)
    rets = {h: f"fwd_{h}" for h in H}
    res["dates"] = {"in": [str(d.date()) for d in sorted(ins["date"].unique())], "oos": [str(d.date()) for d in sorted(oos["date"].unique())]}
    for name, df in (("in", ins), ("oos", oos)):
        base, var = composite(df, LIVE), composite(df, V15)
        res[name] = {"delta": delta_table(df, base, var, rets), "edges": edge_delta(df, base, var, rets), "rows": int(len(df)),
                     "share_with_all3": float(np.all([np.isfinite(column(df, k)) for k in VAL3], axis=0).mean())}
        d = res[name]["delta"]
        print(f"[{name}] L IC " + " / ".join(f"{d[str(h)]['base_ic']:+.3f}" for h in H if str(h) in d) + " | V15 Δ "
              + " / ".join(f"{d[str(h)]['d']:+.4f} ({d[str(h)]['win']}/{d[str(h)]['n']})" for h in H if str(h) in d)
              + f" | 헤드라인 {d['head']:+.4f} CI {d.get('head_ci_block4')} t {d.get('head_t')} 이긴 날짜 {d.get('head_win')}/{d.get('head_n')} 하나 빼기 최소 {d.get('head_loo_min')}")
        e = res[name]["edges"]
        print("     형태 변화(%p, 지평 평균): " + " · ".join(f"{k} {e[k]['avg_d']:+.2f}" for k in e))

    # ---- 새 칸: 수익률을 시세에서 직접
    series, cal = linked_kr()
    fresh = {}
    cells = {"2026-09-30": 60, "2026-06-30": 120, "2025-12-31": 250}
    for T, hn in cells.items():
        Tts = pd.Timestamp(T)
        cp = int(np.searchsorted(cal, np.datetime64(Tts), side="right")) - 1
        h_act = len(cal) - 1 - cp
        df = p[(p["sample"] == "oos") & (p["date"] == Tts)].reset_index(drop=True).copy()
        df["fresh"] = fwd_between(series, cal, df["ticker"].tolist(), Tts, 0, h_act)
        base, var = composite(df, LIVE), composite(df, V15)
        ic0, ic1 = spearman(base, df["fresh"].to_numpy()), spearman(var, df["fresh"].to_numpy())
        rec = {"h_actual": int(h_act), "n": int(len(df)), "n_ret": int(df["fresh"].notna().sum()), "cohort_mean": float(df["fresh"].mean()),
               "L_ic": ic0, "V15_ic": ic1, "d": ic1 - ic0}
        # 12월에 본 창을 뺀 나머지 구간
        seen = {"2026-06-30": 60, "2025-12-31": 120}.get(T)
        if seen:
            df["incr"] = fwd_between(series, cal, df["ticker"].tolist(), Tts, seen, h_act)
            df["seen"] = fwd_between(series, cal, df["ticker"].tolist(), Tts, 0, seen)
            i0, i1 = spearman(base, df["incr"].to_numpy()), spearman(var, df["incr"].to_numpy())
            s0, s1 = spearman(base, df["seen"].to_numpy()), spearman(var, df["seen"].to_numpy())
            rec.update(seen_days=seen, seen_L_ic=s0, seen_d=s1 - s0, new_only_days=[seen + 1, int(h_act)], new_only_L_ic=i0, new_only_V15_ic=i1, new_only_d=i1 - i0,
                       corr_seen_vs_full=spearman(df["seen"].to_numpy(dtype=float), df["fresh"].to_numpy(dtype=float)),
                       corr_seen_vs_new=spearman(df["seen"].to_numpy(dtype=float), df["incr"].to_numpy(dtype=float)))
        # 재무 신호가 있는 종목만
        f = df[df["_score_fundamental"].notna()].reset_index(drop=True)
        if len(f) >= 8:
            b2, v2 = composite(f, LIVE), composite(f, V15)
            rec["fund_only"] = {"n": int(len(f)), "L_ic": spearman(b2, f["fresh"].to_numpy()), "d": spearman(v2, f["fresh"].to_numpy()) - spearman(b2, f["fresh"].to_numpy())}
        fresh[T] = rec
        print(f"[새 칸 {T}] 실제 {h_act}일 · L IC {ic0:+.3f} · V15 Δ {ic1 - ic0:+.4f}" + (f" · 본 구간(0~{seen}) Δ {rec['seen_d']:+.4f} · 새 구간({seen + 1}~{h_act}) L IC {rec['new_only_L_ic']:+.3f} Δ {rec['new_only_d']:+.4f}" if seen else "")
              + (f" · 재무 있는 종목만 Δ {rec['fund_only']['d']:+.4f}" if 'fund_only' in rec else ""))
    res["fresh"] = fresh
    res["fresh_mean_d"] = float(np.mean([x["d"] for x in fresh.values()]))

    # ---- 선택 효과: 선택 지표 전부를 .15로 얹기
    opts = sorted(c[len("_opt_"):] for c in p.columns if c.startswith("_opt_"))
    rows = []
    for k in opts:
        w = {**LIVE, k: .15}
        rec = {"indicator": k}
        for name, df in (("in", ins), ("oos", oos)):
            d = delta_table(df, composite(df, LIVE), composite(df, w), rets)
            rec[f"{name}_head"] = d["head"]
            rec[f"{name}_win"] = d.get("head_win")
            rec[f"{name}_n"] = d.get("head_n")
            rec[f"{name}_cover"] = float(np.isfinite(column(df, k)).mean())
        rows.append(rec)
    o19 = pd.DataFrame(rows).sort_values("in_head", ascending=False)
    o19.round(5).to_csv(EXP / "audit_score_options19.csv", index=False)
    print("\n선택 지표를 하나씩 .15로 얹은 헤드라인 Δ (표본내 내림차순)")
    print(o19.round(4).to_string(index=False))
    res["options19"] = {"n_indicators": len(o19), "n_in_positive": int((o19["in_head"] > 0).sum()), "n_both_positive": int(((o19["in_head"] > 0) & (o19["oos_head"] > 0)).sum()),
                        "rank_of_value3_in": {k: int(o19.reset_index(drop=True).index[o19.reset_index(drop=True)["indicator"] == k][0]) + 1 for k in VAL3}}

    # ---- 순열 검정: 가치 점수 세 개를 날짜 안에서 종목끼리 통째로 뒤섞는다(가진 종목끼리만)
    rng = np.random.default_rng(11)
    obs = {"in": res["in"]["delta"]["head"], "oos": res["oos"]["delta"]["head"]}
    null = {"in": [], "oos": []}
    for name, df in (("in", ins), ("oos", oos)):
        cols = [f"_opt_{k}" for k in VAL3]
        arr = df[cols].to_numpy(dtype=float)
        base = composite(df, LIVE)
        groups = list(df.groupby("date").indices.values())
        for _ in range(400):
            sh = arr.copy()
            for ix in groups:
                sh[ix] = arr[ix][rng.permutation(len(ix))]
            d2 = df.copy()
            d2[cols] = sh
            null[name].append(delta_table(d2, base, composite(d2, V15), rets)["head"])
    res["permutation"] = {k: {"observed": obs[k], "null_mean": float(np.mean(v)), "null_p95": float(np.quantile(v, .95)), "null_max": float(np.max(v)),
                              "p_value": float((np.array(v) >= obs[k]).mean())} for k, v in null.items()}
    print("\n순열 검정(가치 점수를 종목끼리 뒤섞음, 400회): " + json.dumps(res["permutation"], ensure_ascii=False))

    # ---- '싼가' 대 '흑자인가'
    for df in (ins, oos):
        ey, cf = df["_raw_earnings_yield"].to_numpy(dtype=float), df["_raw_cfo_yield"].to_numpy(dtype=float)
        df["_x_ey_sign"] = np.where(np.isfinite(ey), np.where(ey > 0, 100.0, 0.0), np.nan)
        df["_x_cf_sign"] = np.where(np.isfinite(cf), np.where(cf > 0, 100.0, 0.0), np.nan)
    sign_w = {**LIVE, "ey_sign": .05, "cf_sign": .05}
    sign_psr = {**LIVE, "ey_sign": .05, "cf_sign": .05, "psr": .05}
    res["sign_only"] = {}
    for name, df in (("in", ins), ("oos", oos)):
        b = composite(df, LIVE)
        a1 = delta_table(df, b, composite(df, sign_w), rets)["head"]
        a2 = delta_table(df, b, composite(df, sign_psr), rets)["head"]
        res["sign_only"][name] = {"sign_of_earnings_and_cashflow_only_.10": a1, "signs_plus_psr_.15": a2, "V15": res[name]["delta"]["head"]}
    print("흑자 여부만 넣은 변형: " + json.dumps(res["sign_only"], ensure_ascii=False))
    (EXP / "audit_score_v15.json").write_text(json.dumps(res, ensure_ascii=False, indent=1, default=float), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
