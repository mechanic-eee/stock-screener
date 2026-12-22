#!/usr/bin/env python3
"""sigcand 2·3군(US) 평가 — PIT 밸류·퀄리티 후보의 IC / 잔차 IC / 커버리지 아티팩트 + valuation 필터 검증.

입력: exports/sigcand_feat_fund_US.parquet (sigcand_fund_us.py 산출물 — 재계산하지 않음)
      exports/sigcand_feat_price_US.parquet, validation_panel_US_v1.parquet
출력: exports/sigcand_fund_results.md, exports/sigcand_results_fund.csv

시총 이상치 가드(사후): EDGAR 표지 주식수에는 단위 오류(천주 단위 기재, 15주·100주 등)가 섞여 있다.
  ① 주식수 ∈ [2e5, 3e10]  ② 20일 중앙 거래대금/시총 ∈ [0.002%, 50%]/일
  ③ public float가 정상 범위($1M~$3T)일 때 시총/float ∈ [1/100, 100]
을 벗어나면 시총 의존 후보를 결측 처리한다(재무만 쓰는 3군 후보는 영향 없음).

Usage: python backtest/sigcand_fund_eval.py
"""
from __future__ import annotations

import numpy as np
import pandas as pd

import sigcand_common as C

VALUE = ["bm", "bm_pos", "ep", "ep_pos", "sp", "s_ev", "neg_ev_sales", "cfp", "fcfp", "ebit_ev",
         "netcash_p", "ncav_p", "div_yield", "net_payout_p", "val_prod", "size", "turn_rate", "rd_mv"]
QUALITY = ["roa", "roe", "int_cov", "nd_ebitda", "runway", "asset_growth", "cur_ratio", "cash_ta",
           "rd_sales", "oscore", "gm_trend"]
MCAP_DEP = VALUE + ["mcap", "ev", "per", "pbr"]


def main() -> int:
    L: list[str] = []

    def emit(s=""):
        print(s, flush=True)
        L.append(s)

    panel = C.load_panel("US")
    W = C.registry_weights()
    panel["fund_now"] = C.weighted_composite(panel, W, C.FUND_KEYS)
    f = pd.read_parquet(C.EXPORTS / "sigcand_feat_fund_US.parquet")
    pf = pd.read_parquet(C.EXPORTS / "sigcand_feat_price_US.parquet")[["ticker", "date", "log_turnover", "atr_pct", "rvol_250"]]
    df = panel.merge(f, on=["ticker", "date"], how="left").merge(pf, on=["ticker", "date"], how="left")

    # ---- 시총 이상치 가드 ----
    has = df["mcap"].notna()
    bad_sh = has & ~df["shares_T"].between(2e5, 3e10)
    tr = np.exp(df["turn_rate"])
    bad_tr = has & df["turn_rate"].notna() & ~tr.between(2e-5, 0.5)
    fl_ok = df["public_float"].between(1e6, 3e12)
    ratio = df["mcap"] / df["public_float"]
    bad_fl = has & fl_ok & ~ratio.between(0.01, 100)
    bad = bad_sh | bad_tr | bad_fl
    emit("## 2·3군 (US) — PIT 밸류·퀄리티")
    emit("")
    emit(f"- 패널 {len(df)}행 · 연간 재무(E0) 있음 {df['fin_end'].notna().mean():.1%} · PIT 시총 산출 {has.mean():.1%}")
    emit(f"- 시총 이상치 가드로 제외: {int(bad.sum())}행 ({bad.sum() / max(1, has.sum()):.1%} of 시총 산출분) "
         f"— 주식수 범위 {int(bad_sh.sum())}, 회전율 범위 {int(bad_tr.sum())}, float 대비 {int(bad_fl.sum())}")
    for c in MCAP_DEP:
        if c in df:
            df.loc[bad, c] = np.nan
    q = (df["mcap"] / 1e6).quantile([.01, .05, .25, .5, .75, .95, .99])
    emit(f"- 가드 후 시총($M) 분위: 1% {q[.01]:.0f} · 5% {q[.05]:.0f} · 25% {q[.25]:.0f} · 중앙 {q[.5]:.0f} · 75% {q[.75]:.0f} · 95% {q[.95]:.0f} · 99% {q[.99]:.0f}"
         f" · 최대 {df['mcap'].max() / 1e9:.0f}bn")
    emit(f"- 주식수 출처: {df.loc[df['mcap'].notna(), 'sh_src'].value_counts().to_dict()} · EV≤0 비율 {float((df['ev'] <= 0).mean()):.1%}"
         f" · 차입금 태그 없음(0 처리) {float(df['debt_missing'].fillna(False).astype(bool).mean()):.1%}")
    emit("")
    controls = {"합성": "composite_now", "펀더": "fund_now"}
    rows_all = []
    for title, feats in (("2군 밸류 (PIT 시총)", VALUE), ("3군 퀄리티·재무안전", QUALITY)):
        emit(f"### {title}")
        emit("")
        rows = []
        for c in feats:
            if c not in df:
                continue
            r = C.evaluate(df, c, controls)
            r["group"] = title
            rows.append(r)
            rows_all.append(r)
        for ln in C.results_table(rows, controls):
            emit(ln)
        emit("")
        emit("| 후보 | 60d IC (t) | 250d NW-t | 부분IC[합성] 120d | 부분IC[합성] 250d | 커버리지 갭 250d (있음−없음) | +IC날짜(250d) |")
        emit("|---|---:|---:|---:|---:|---:|---:|")
        for r in rows:
            emit(f"| {r['feature']} | {C.fmt_ic(r['ic_60'], r['t_60'])} | {r['tnw_250']:+.1f} | "
                 f"{C.fmt_ic(r['par_ic_120'], r['par_t_120'])} | {C.fmt_ic(r['par_ic_250'], r['par_t_250'])} | "
                 f"{r['cov_gap_250']:+.1f}%p (t{r['cov_gap_t']:+.1f}) | {r['pos_250']:.0%} |")
        emit("")
    pd.DataFrame(rows_all).to_csv(C.EXPORTS / "sigcand_results_fund.csv", index=False, encoding="utf-8-sig")

    # ---- production valuation 필터(가중 0.15) 검증 ----
    emit("### production `valuation` 필터 PIT 검증 (PER·PBR·ROE 곡선, 가중 0.15)")
    emit("")
    keys_all = C.PRICE_KEYS + C.FUND_KEYS
    df["_val"] = df["val_prod"]
    df["comp_val"] = C.weighted_composite(df, W, keys_all, {"val": ("_val", W.get("valuation", 0.15))})
    sub = df[df["_val"].notna()]
    emit("| 합성 | 표본 | 120d IC (t) | 250d IC (t) | 상위10 엣지 120d | 상위10 엣지 250d |")
    emit("|---|---|---:|---:|---:|---:|")
    for name, col, d in (("현행(밸류 제외)", "composite_now", df), ("현행 + valuation 0.15", "comp_val", df),
                         ("현행(밸류 제외)", "composite_now", sub), ("현행 + valuation 0.15", "comp_val", sub)):
        cells = []
        for h in (120, 250):
            s = C.summarize(C.ic_series(d, col, f"fwd_{h}"))
            cells.append(C.fmt_ic(s["ic"], s["t"]))
        e1, e2 = C.topn_edge(d, col, 120), C.topn_edge(d, col, 250)
        emit(f"| {name} | {'전체' if d is df else '밸류 데이터 있는 행'} (n={len(d)}) | {cells[0]} | {cells[1]} | "
             f"{e1['edge']:+.1f}%p (t{e1['t']:+.1f}) | {e2['edge']:+.1f}%p (t{e2['t']:+.1f}) |")
    emit("")
    # 구성요소
    from screener import scoring
    df["_v_per"] = df["per"].map(lambda x: scoring._val_per(x) if x == x else np.nan)
    df["_v_pbr"] = df["pbr"].map(lambda x: scoring._val_pbr(x) if x == x else np.nan)
    df["_v_roe"] = df["roe"].map(lambda x: scoring._val_roe(x) if x == x else np.nan)
    emit("구성요소 점수 IC (120d / 250d): " + " · ".join(
        f"{nm} {C.fmt_ic(*[C.summarize(C.ic_series(df, col, 'fwd_120'))[k] for k in ('ic', 't')])} / "
        f"{C.fmt_ic(*[C.summarize(C.ic_series(df, col, 'fwd_250'))[k] for k in ('ic', 't')])} (커버 {df[col].notna().mean():.0%})"
        for nm, col in (("PER 점수", "_v_per"), ("PBR 점수", "_v_pbr"), ("ROE 점수", "_v_roe"), ("합(val_prod)", "val_prod"))))
    emit("")
    # ---- 거래대금 분해: log_turnover = size + turn_rate ----
    emit("### 거래대금(log_turnover) 분해 — 규모 vs 회전율")
    emit("")
    emit("| 지표 | 120d IC (t) | 250d IC (t) | 잔차[size] 120d | 잔차[size] 250d | 잔차[rvol_250] 120d | 잔차[rvol_250] 250d |")
    emit("|---|---:|---:|---:|---:|---:|---:|")
    d2 = df[df["size"].notna()]
    for c in ("log_turnover", "size", "turn_rate"):
        cells = []
        for ctl in (None, "size", "rvol_250"):
            for h in (120, 250):
                if ctl == c:
                    cells.append("—")
                    continue
                s = C.within_bin_ic_series(d2, c, f"fwd_{h}", ctl) if ctl else C.ic_series(d2, c, f"fwd_{h}")
                r = C.summarize(s)
                cells.append(C.fmt_ic(r["ic"], r["t"]))
        emit(f"| {c} | " + " | ".join(cells) + " |")
    emit("")
    emit("상관: " + " · ".join(f"{a}×{b} {C.cross_corr(d2, a, b):+.2f}" for a, b in
                             (("size", "log_turnover"), ("size", "rvol_250"), ("size", "atr_pct"), ("turn_rate", "rvol_250"),
                              ("size", "composite_now"), ("bm", "composite_now"), ("bm", "size"), ("ep", "roa"),
                              ("val_prod", "composite_now"), ("val_prod", "fund_now"), ("roa", "fund_now"),
                              ("oscore", "_score_altman_z"), ("roa", "_score_altman_z"), ("cfp", "roa"),
                              ("net_payout_p", "_score_share_issuance"))))
    emit("")
    # ---- 하위기간 ----
    dates = sorted(df["date"].unique())
    half = dates[len(dates) // 2]
    emit(f"### 하위기간 (전반 < {pd.Timestamp(half).date()} ≤ 후반; 250d IC)")
    emit("")
    emit("| 후보 | 전반 | 후반 |")
    emit("|---|---:|---:|")
    for c in ("bm", "ep", "sp", "cfp", "fcfp", "ebit_ev", "netcash_p", "net_payout_p", "val_prod", "size",
              "roa", "roe", "runway", "asset_growth", "oscore", "cash_ta", "int_cov"):
        s = C.ic_series(df, c, "fwd_250")
        a, b = s[s.index < half], s[s.index >= half]
        emit(f"| {c} | {C.fmt_ic(a.mean(), C.tstat(a.values))} | {C.fmt_ic(b.mean(), C.tstat(b.values))} |")
    emit("")
    (C.EXPORTS / "sigcand_fund_results.md").write_text("\n".join(L) + "\n", encoding="utf-8")
    df[["ticker", "date"] + [c for c in VALUE + QUALITY + ["mcap", "per", "pbr"] if c in df]].to_parquet(
        C.EXPORTS / "sigcand_feat_fund_US_clean.parquet", index=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
