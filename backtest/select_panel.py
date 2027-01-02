#!/usr/bin/env python3
"""select_panel.py — 선별 지표 탐색: 신호 30개(+탐색용 베타)를 전제 검증 패널의 모든 행에 붙인다. **결과 변수는 읽지 않는다.** 네트워크 없음.

  python backtest/select_panel.py --market KR|US [--data <큰 자료 폴더>]

입력: 전제 검증 패널(feat_<줄>.parquet) · select_price.py 의 가격 신호 · select_fund_kr.py / select_fund_us.py 의 확장 재무 · (미국) 시점 고정 시가총액
출력: <data>/<kr|us>_select/sig_<줄>.parquet (ticker, date, 신호들, mcap_pit)
      exports/select_coverage_<시장>.csv   신호 × 모집단 × 표본 × 풀의 가용률(개수만)
      exports/select_sigcorr_<시장>.csv    덜 빠진 종목 풀 F 안에서 신호끼리의 순위상관(신호일 평균 — 결과 변수와 무관)
      exports/select_panel_<시장>.json     L의 여섯 구성 요소 재현, 시가총액 대조

신호의 정의는 사전 등록 §4 그대로다. 가치 지표(psr·ey·cfo_yield)는 시점 고정 시가총액이 있는 행에만 값이 있다.
  한국 시가총액 = 신호일 수정종가 × n_adj(그 회계연도의 순이익 ÷ EPS 를 그 뒤의 분할·병합에 맞춘 주식수). 거래대금 ÷ 시가총액이 0.002% ~ 50% 밖이면 결측.
  미국 시가총액 = 전제 검증의 mcap_<줄>.parquet.
"""
from __future__ import annotations

import argparse
import json

import numpy as np
import pandas as pd

import select_lib as SL

SL.block_network()

from screener import scoring  # noqa: E402

FUND4 = ["fundamental", "altman_z", "piotroski", "gross_profit"]


def value_ratios(m: pd.DataFrame, cap: np.ndarray) -> dict:
    """운영 valuation 과 같은 식(연간 행) — options_panel.price_ratios 를 배열로 옮긴 것."""
    rev, oi, cfo, bor = (m[f"v_{k}"].to_numpy(float) for k in ("revenue", "op_income", "op_cash_flow", "borrowings"))
    bank = np.array([True if (x is None or x != x) else bool(x) for x in m["bank"].to_numpy(dtype=object)])
    ok = np.isfinite(cap) & (cap > 0)
    with np.errstate(invalid="ignore", divide="ignore"):
        psr = np.where(ok & np.isfinite(rev) & (rev > 0), cap / rev, np.nan)
        ey = np.where(ok & np.isfinite(oi) & np.isfinite(bor) & ~bank & (cap + bor > 0), oi / (cap + bor), np.nan)
        cy = np.where(ok & np.isfinite(cfo) & ~bank, cfo / cap, np.nan)
    return {"psr": psr, "ey": ey, "cfo_yield": cy}


def attach_kr(data, line: str) -> tuple[pd.DataFrame, dict]:
    sd = SL.sel_dir(data, "KR")
    f = pd.read_parquet(data / "kr_panel" / f"feat_{line}.parquet",
                        columns=["ticker", "date", "Y", "close_T", "turnover20", "dd", "atr_pct", "ret_1m", "ret_6m", "mom_12_1", "vs_ma200",
                                 "hi52", "vol250", "mcap_proxy"])
    p = pd.read_parquet(sd / f"price_{line}.parquet")
    fx = pd.read_parquet(sd / "fundx.parquet")
    m = f.merge(p, on=["ticker", "date"], how="left", validate="one_to_one").merge(fx, on=["ticker", "Y"], how="left", validate="many_to_one")
    n_ok = m["n_ok"].fillna(False).astype(bool).to_numpy()
    cap_raw = np.where(n_ok, m["n_fin"].to_numpy(float), np.nan) * m["close_T"].to_numpy(float)
    with np.errstate(invalid="ignore", divide="ignore"):
        tr = m["turnover20"].to_numpy(float) / cap_raw
    cap = np.where(np.isfinite(cap_raw) & (tr >= 2e-5) & (tr <= 0.5), cap_raw, np.nan)
    s = m[["ticker", "date"]].copy()
    s["dd"], s["atr_pct"] = m["dd"], m["atr_pct"]
    s["s_fund"], s["altman"], s["piotroski"], s["gp_assets"] = m["_score_fundamental"], m["raw_altman_z"], m["raw_f_score"], m["raw_gross_profitability"]
    for k in ("rs_63", "macd_hist", "rsi14", "bb_pctb", "vol_surge", "obv_30", "beta250"):
        s[k] = m[k]
    s["vs_ma200"] = m["vs_ma200"]
    s["share_chg"], s["accruals"] = m["share_chg"], m["raw_accrual_ratio"]
    s["roic"], s["int_cover"], s["op_margin"], s["op_margin_chg"] = m["roic"], m["interest_cover"], m["raw_op_margin"], m["op_margin_chg"]
    for k, v in value_ratios(m, cap).items():
        s[k] = v
    s["mom_12_1"], s["ret_1m"], s["hi52"], s["ret_6m"], s["vol250"] = m["mom_12_1"], m["ret_1m"], m["hi52"], m["ret_6m"], m["vol250"]
    s["asset_growth"], s["earn_growth"] = m["asset_growth"], m["earn_growth"]
    s["size_tv"] = np.log(m["turnover20"].to_numpy(float))
    s["mcap_pit"] = cap
    aux = {"scores": {k: m[f"_score_{k}"].to_numpy(float) for k in FUND4}, "p_dd": m["p_dd"].to_numpy(float), "p_atr_pct": m["p_atr_pct"].to_numpy(float),
           "mcap_proxy": m["mcap_proxy"].to_numpy(float), "cap_raw": cap_raw,
           "cap_chain_only": m["n_adj"].to_numpy(float) * m["close_T"].to_numpy(float)}
    return s, aux


def attach_us(data, line: str) -> tuple[pd.DataFrame, dict]:
    sd = SL.sel_dir(data, "US")
    f = pd.read_parquet(data / "us_panel" / f"feat_{line}.parquet",
                        columns=["ticker", "date", "cik", "close_T", "turnover20", "dd", "atr_pct", "ret_1m", "ret_6m", "mom_12_1", "vs_ma200", "hi52", "vol250"])
    p = pd.read_parquet(sd / f"price_{line}.parquet")
    m = f.merge(p, on=["ticker", "date"], how="left", validate="one_to_one")
    ep = pd.read_parquet(sd / "fundx_epochs.parquet").sort_values(["cik", "epoch"]).reset_index(drop=True)
    ep["epoch_dt"] = pd.to_datetime(ep["epoch"])
    fcols = [c for c in ep.columns if c not in ("cik", "epoch", "epoch_dt", "end_latest")]
    take = np.full(len(m), -1, dtype=np.int64)
    T = m["date"].to_numpy(dtype="datetime64[ns]")
    by = ep.groupby("cik", sort=False).indices
    e_all = ep["epoch_dt"].to_numpy(dtype="datetime64[ns]")
    for cik, ix in m.groupby("cik", sort=False).indices.items():
        g = by.get(cik)
        if g is None:
            continue
        j = np.searchsorted(e_all[g], T[ix], side="right") - 1          # 신호일 이전 마지막 공시일(기존 패널의 attach_fund 와 같다)
        ok = j >= 0
        take[ix[ok]] = g[j[ok]]
    has = take >= 0
    for c in fcols:
        col = ep[c].to_numpy()
        if col.dtype == bool:
            v = np.zeros(len(m), dtype=bool)
            v[has] = col[take[has]]
        else:
            v = np.full(len(m), np.nan)
            v[has] = col[take[has]].astype(float)
        m[c] = v
    m.loc[~has, "bank"] = True
    mc = pd.read_parquet(data / "us_panel" / f"mcap_{line}.parquet", columns=["ticker", "date", "mcap"])
    m = m.merge(mc, on=["ticker", "date"], how="left", validate="one_to_one")
    cap = m["mcap"].to_numpy(float)
    s = m[["ticker", "date"]].copy()
    s["dd"], s["atr_pct"] = m["dd"], m["atr_pct"]
    s["s_fund"], s["altman"], s["piotroski"], s["gp_assets"] = m["_score_fundamental"], m["raw_altman_z"], m["raw_f_score"], m["raw_gross_profitability"]
    for k in ("rs_63", "macd_hist", "rsi14", "bb_pctb", "vol_surge", "obv_30", "beta250"):
        s[k] = m[k]
    s["vs_ma200"] = m["vs_ma200"]
    s["share_chg"], s["accruals"] = m["raw_share_change_yoy"], m["raw_accrual_ratio"]
    s["roic"], s["int_cover"], s["op_margin"], s["op_margin_chg"] = m["roic"], m["interest_cover"], m["raw_op_margin"], m["op_margin_chg"]
    for k, v in value_ratios(m, cap).items():
        s[k] = v
    s["mom_12_1"], s["ret_1m"], s["hi52"], s["ret_6m"], s["vol250"] = m["mom_12_1"], m["ret_1m"], m["hi52"], m["ret_6m"], m["vol250"]
    s["asset_growth"], s["earn_growth"] = m["asset_growth"], m["earn_growth"]
    s["size_tv"] = np.log(m["turnover20"].to_numpy(float))
    s["mcap_pit"] = cap
    aux = {"scores": {k: m[f"_score_{k}"].to_numpy(float) for k in FUND4}, "p_dd": m["p_dd"].to_numpy(float), "p_atr_pct": m["p_atr_pct"].to_numpy(float)}
    return s, aux


def _same(a: np.ndarray, b: np.ndarray) -> dict:
    ok = np.isfinite(a) & np.isfinite(b)
    return {"rows_both": int(ok.sum()), "nan_pattern_same": bool((np.isnan(a) == np.isnan(b)).all()),
            "max_abs_diff": float(np.abs(a[ok] - b[ok]).max()) if ok.any() else 0.0}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--market", required=True, choices=SL.MARKETS)
    ap.add_argument("--data", default=None)
    args = ap.parse_args()
    mk = args.market
    data = SL.data_dir(args.data)
    import exit_data as D
    import wopt_lib as WL

    w = D.l_weights()
    cov_rows, verify, corr_acc, corr_n = [], {}, None, 0
    keys = SL.SIG_KEYS + ["beta250"]
    for line in SL.LINES:
        s, aux = (attach_kr if mk == "KR" else attach_us)(data, line)
        s.to_parquet(SL.sel_dir(data, mk) / f"sig_{line}.parquet", index=False)
        base = SL.load_base(data, mk, line, with_tgt=False)
        b = base[["ticker", "date", "dd", "gate", "gate_f", "fund4", "disc", "L", "dd_score", "atr_score", "atr_pct"]
                 + ([f"f_s_{k}" for k in FUND4] if mk == "KR" else [f"s_{k}" for k in FUND4])].merge(
            s.assign(_i=np.arange(len(s))), on=["ticker", "date"], how="left", suffixes=("", "_sig"), validate="one_to_one")
        ii = b["_i"].to_numpy()
        # ---- L의 여섯 구성 요소와 L
        dd_sc = np.array([float(scoring.drawdown_score(x)) for x in aux["p_dd"][ii]])
        atr_sc = np.array([float(scoring.atr_risk_score(x)) if np.isfinite(x) else np.nan for x in aux["p_atr_pct"][ii]])
        S = np.column_stack([dd_sc, atr_sc] + [aux["scores"][k][ii] for k in FUND4])
        L_new = WL.composite(S, w)
        rec = {"rows": int(len(b)), "drawdown_score": _same(dd_sc, b["dd_score"].to_numpy(float)), "atr_risk_score": _same(atr_sc, b["atr_score"].to_numpy(float))}
        for k in FUND4:
            rec[f"score_{k}"] = _same(aux["scores"][k][ii], b[(f"f_s_{k}" if mk == "KR" else f"s_{k}")].to_numpy(float))
        rec["L"] = _same(L_new, b["L"].to_numpy(float))
        verify[line] = rec
        print(f"[{mk} {line}] L 재현: " + " · ".join(f"{k} {v['max_abs_diff']:.1e}{'' if v['nan_pattern_same'] else '(결측 다름)'}" for k, v in rec.items() if isinstance(v, dict)), flush=True)
        # ---- 가용률
        dd = b["dd"].to_numpy(float)
        for pool, gcol in (("F", "gate_f"), ("P", "gate")):
            g = b[gcol].to_numpy(bool)
            for u in ("NC", "UALL", "U50", "U30"):
                um = SL.umask(dd, u) & g
                for smp, sm in (("발견", b["disc"].to_numpy(bool)), ("보류", ~b["disc"].to_numpy(bool))):
                    mm = um & sm
                    n = int(mm.sum())
                    r = {"market": mk, "line": line, "pool": pool, "universe": u, "sample": smp, "rows": n,
                         "names_per_date": float(n / max(1, b.loc[mm, "date"].nunique()))}
                    for k in keys + ["mcap_pit"]:
                        r[k] = float(b.loc[mm, k].notna().mean()) if n else np.nan
                    cov_rows.append(r)
        # ---- 신호끼리의 순위상관(덜 빠진 종목 풀 F, 월말 줄만)
        if line == "me":
            nc = b[b["gate_f"].to_numpy(bool) & SL.umask(dd, "NC")]
            for _T, g in nc.groupby("date"):
                if len(g) < SL.MIN_NAMES:
                    continue
                c = g[keys].rank().corr(min_periods=20).to_numpy()
                c = np.where(np.isfinite(c), c, 0.0)
                corr_acc = c if corr_acc is None else corr_acc + c
                corr_n += 1
            if mk == "KR":
                pr, raw = aux["mcap_proxy"][ii], aux["cap_raw"][ii]
                gf = b["gate_f"].to_numpy(bool)
                ratio = raw / pr
                okr = np.isfinite(ratio) & gf
                last = b["date"] == b["date"].max()
                uni = SL.lib("KR").load_universe(data).set_index("ticker")["marcap_now"]
                now = b.loc[last & gf, "ticker"].map(uni).to_numpy(float)
                mine = b.loc[last & gf, "mcap_pit"].to_numpy(float)
                okn = np.isfinite(now) & np.isfinite(mine) & (now > 0)
                chain = aux["cap_chain_only"][ii] / pr
                okc = np.isfinite(chain) & gf
                verify["mcap_check"] = {
                    "rows_pool_F": int(gf.sum()), "with_share_count_before_guards": float(np.isfinite(chain[gf]).mean()),
                    "with_share_count": float(np.isfinite(raw[gf]).mean()), "after_turnover_guard": float(b.loc[gf, "mcap_pit"].notna().mean()),
                    "before_final_link_ratio_within_0.5_2": float(((chain[okc] >= 0.5) & (chain[okc] <= 2)).mean()),
                    "before_final_link_ratio_outside_0.33_3": float(((chain[okc] < 1 / 3) | (chain[okc] > 3)).mean()),
                    "ratio_to_price_x_current_shares": {"median": float(np.median(ratio[okr])), "p05": float(np.quantile(ratio[okr], 0.05)),
                                                        "p95": float(np.quantile(ratio[okr], 0.95)), "within_0.5_2": float(((ratio[okr] >= 0.5) & (ratio[okr] <= 2)).mean()),
                                                        "within_0.8_1.25": float(((ratio[okr] >= 0.8) & (ratio[okr] <= 1.25)).mean())},
                    "last_signal_date_vs_listed_market_cap": {"date": str(b["date"].max().date()), "names": int(okn.sum()),
                                                              "median_ratio": float(np.median(mine[okn] / now[okn])) if okn.any() else None,
                                                              "within_0.8_1.25": float((((mine[okn] / now[okn]) >= 0.8) & ((mine[okn] / now[okn]) <= 1.25)).mean()) if okn.any() else None,
                                                              "rank_corr": SL.spearman(mine[okn], now[okn]) if okn.any() else None}}
    cov = pd.DataFrame(cov_rows)
    cov.round(4).to_csv(SL.EXP / f"select_coverage_{mk}.csv", index=False)
    if corr_acc is not None and corr_n:
        pd.DataFrame(corr_acc / corr_n, index=keys, columns=keys).round(3).to_csv(SL.EXP / f"select_sigcorr_{mk}.csv")
    (SL.EXP / f"select_panel_{mk}.json").write_text(json.dumps(verify, ensure_ascii=False, indent=1), encoding="utf-8")
    me = cov[(cov["line"] == "me") & (cov["pool"] == "F")]
    pd.set_option("display.width", 250)
    pd.set_option("display.max_rows", 200)
    t = me.melt(id_vars=["universe", "sample"], value_vars=keys + ["mcap_pit"], var_name="signal", value_name="cover")
    print(t.pivot_table(index="signal", columns=["universe", "sample"], values="cover").reindex(keys + ["mcap_pit"]).round(2).to_string(), flush=True)
    if "mcap_check" in verify:
        print(json.dumps(verify["mcap_check"], ensure_ascii=False, indent=1), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
