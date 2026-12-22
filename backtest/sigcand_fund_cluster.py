#!/usr/bin/env python3
"""sigcand 2·3군 종합 — (1) 가격 무관 퀄리티 후보의 두 시장 복제  (2) US 밸류 해부(싼 것 vs 수익성)
(3) S/P·규모·현금비중의 생존편향 점검  (4) 합성점수에 얹었을 때의 변화.

입력(전부 기존 산출물): sigcand_feat_fund_{KR,US_extra,US_clean}.parquet, sigcand_feat_price_*.parquet, 패널
출력: exports/sigcand_fund_cluster.md
Usage: python backtest/sigcand_fund_cluster.py
"""
from __future__ import annotations

import numpy as np
import pandas as pd

import sigcand_common as C

QF = ["roa", "roe", "opm", "cfo_ta", "cfo_pos", "runway", "int_cov", "oscore", "asset_turn", "lev_ta",
      "cur_ratio", "cash_ta", "asset_growth", "gm_trend"]
FUND_CTL = ["_score_fundamental", "_score_altman_z", "_score_piotroski"]


def ic2(d, col, control=None) -> str:
    out = []
    for h in (120, 250):
        s = C.within_bin_ic_series(d, col, f"fwd_{h}", control) if control else C.ic_series(d, col, f"fwd_{h}")
        r = C.summarize(s)
        out.append(C.fmt_ic(r["ic"], r["t"]))
    return " / ".join(out)


def par2(d, col, controls) -> str:
    out = []
    for h in (120, 250):
        r = C.summarize(C.partial_ic_series(d, col, f"fwd_{h}", controls))
        out.append(C.fmt_ic(r["ic"], r["t"]))
    return " / ".join(out)


def load(market: str) -> pd.DataFrame:
    p = C.load_panel(market)
    W = C.registry_weights()
    p["fund_now"] = C.weighted_composite(p, W, C.FUND_KEYS)
    pf = pd.read_parquet(C.EXPORTS / f"sigcand_feat_price_{market}.parquet")[["ticker", "date", "rvol_250", "atr_pct", "log_turnover"]]
    p = p.merge(pf, on=["ticker", "date"], how="left")
    if market == "KR":
        f = pd.read_parquet(C.EXPORTS / "sigcand_feat_fund_KR.parquet")
        return p.merge(f, on=["ticker", "date"], how="left")
    ex = pd.read_parquet(C.EXPORTS / "sigcand_feat_fund_US_extra.parquet")
    cl = pd.read_parquet(C.EXPORTS / "sigcand_feat_fund_US_clean.parquet")
    keep = [c for c in cl.columns if c not in ex.columns or c in ("ticker", "date")]
    return p.merge(ex, on=["ticker", "date"], how="left").merge(cl[keep], on=["ticker", "date"], how="left")


def main() -> int:
    from screener import scoring
    L: list[str] = []

    def emit(s=""):
        print(s, flush=True)
        L.append(s)

    W = C.registry_weights()
    keys_all = C.PRICE_KEYS + C.FUND_KEYS
    data = {"KR": load("KR"), "US": load("US")}
    samples = [("KR 클린(11날짜)", data["KR"][data["KR"]["clean"]]), ("KR 전체(28날짜, 참고)", data["KR"]),
               ("US 전체(31날짜)", data["US"])]

    emit("## (1) 가격 무관 퀄리티 후보 — 두 시장 같은 정의")
    emit("")
    for label, d in samples:
        emit(f"### {label} — n={len(d)}")
        emit("")
        emit("| 후보 | 커버 | 원 IC 120/250d | 잔차[합성] | 잔차[fundamental 점수] | 잔차[altman 점수] | 부분IC[합성+기존 펀더 3점수] |")
        emit("|---|---:|---:|---:|---:|---:|---:|")
        for c in QF:
            emit(f"| {c} | {d[c].notna().mean():.0%} | {ic2(d, c)} | {ic2(d, c, 'composite_now')} | "
                 f"{ic2(d, c, '_score_fundamental')} | {ic2(d, c, '_score_altman_z')} | "
                 f"{par2(d, c, ['composite_now'] + FUND_CTL)} |")
        emit("")
        bur = d[d["runway"] < 99]
        emit(f"- 현금 소진 기업만(CFO<0, n={len(bur)}, {len(bur) / max(1, d['runway'].notna().sum()):.0%}): runway IC {ic2(bur, 'runway')} · "
             f"cash_ta IC {ic2(bur, 'cash_ta')} · roa IC {ic2(bur, 'roa')}")
        pos = d[d["cfo_pos"] == 1]
        emit(f"- 영업현금흐름 흑자 기업만(n={len(pos)}): roa IC {ic2(pos, 'roa')} · cfo_ta IC {ic2(pos, 'cfo_ta')} · lev_ta IC {ic2(pos, 'lev_ta')}")
        emit("- 기존 점수 참고: " + " · ".join(f"{k} {ic2(d, '_score_' + k)}" for k in ("fundamental", "altman_z", "piotroski", "gross_profit")))
        emit("- 상관: " + " · ".join(f"{a}×{b} {C.cross_corr(d, a, b):+.2f}" for a, b in (
            ("roa", "_score_fundamental"), ("roa", "_score_altman_z"), ("roa", "_score_piotroski"), ("roa", "cfo_ta"),
            ("roa", "opm"), ("roa", "composite_now"), ("cfo_ta", "composite_now"), ("lev_ta", "_score_altman_z"),
            ("cash_ta", "lev_ta"), ("asset_turn", "_score_gross_profit"), ("roa", "rvol_250"))))
        emit("")
        # 합성 실험: ROA·CFO/TA 수준 점수를 얹는다(곡선은 사전 지정: -20%→0, 0→50, +10%→100)
        d = d.copy()
        curve = [(-0.20, 0), (0.0, 50), (0.10, 100)]
        d["_s_roa"] = d["roa"].map(lambda x: scoring._piecewise(x, curve) if x == x else np.nan)
        d["_s_cfo"] = d["cfo_ta"].map(lambda x: scoring._piecewise(x, curve) if x == x else np.nan)
        emit("| 합성 | 120d IC (t) | 250d IC (t) | 상위10 엣지 120d | 상위10 엣지 250d |")
        emit("|---|---:|---:|---:|---:|")
        for name, s in (("현행", C.weighted_composite(d, W, keys_all)),
                        ("현행 + ROA 수준 0.15", C.weighted_composite(d, W, keys_all, {"r": ("_s_roa", 0.15)})),
                        ("현행 + CFO/TA 수준 0.15", C.weighted_composite(d, W, keys_all, {"c": ("_s_cfo", 0.15)})),
                        ("현행 + ROA 0.10 + CFO/TA 0.10", C.weighted_composite(d, W, keys_all, {"r": ("_s_roa", 0.10), "c": ("_s_cfo", 0.10)}))):
            d["_c"] = s
            e1, e2 = C.topn_edge(d, "_c", 120), C.topn_edge(d, "_c", 250)
            emit(f"| {name} | {ic2(d, '_c').replace(' / ', ' | ')} | {e1['edge']:+.1f}%p (t{e1['t']:+.1f}) | {e2['edge']:+.1f}%p (t{e2['t']:+.1f}) |")
        emit(f"단일 점수 IC: ROA 수준 {ic2(d, '_s_roa')} · CFO/TA 수준 {ic2(d, '_s_cfo')}")
        emit("")

    # ---------------- US 밸류 해부 ----------------
    d = data["US"].copy()
    emit("## (2) US 밸류 해부 — '싼 것'인가 '수익성'인가")
    emit("")
    emit("| 후보 | 전체 IC 120/250d | 분자>0 표본만(싼 정도만 남김) | 표본 비율 |")
    emit("|---|---:|---:|---:|")
    for c in ("ep", "cfp", "fcfp", "ebit_ev"):
        sub = d[d[c] > 0]
        emit(f"| {c} | {ic2(d, c)} | {ic2(sub, c)} | {len(sub) / max(1, d[c].notna().sum()):.0%} |")
    emit(f"| bm (자본>0) | {ic2(d, 'bm')} | {ic2(d[d['bm'] > 0], 'bm')} | {(d['bm'] > 0).sum() / max(1, d['bm'].notna().sum()):.0%} |")
    emit("")
    emit("수익성 통제 후(ROA 5분위 내): " + " · ".join(f"{c} {ic2(d, c, 'roa')}" for c in ("ep", "cfp", "fcfp", "ebit_ev", "sp", "s_ev", "bm", "val_prod")))
    emit("")
    emit("## (3) S/P·규모·현금비중 — 생존편향 점검 (US)")
    emit("")
    emit("| 지표 | 원 IC | 잔차[lev_ta] | 잔차[asset_turn] | 잔차[roa] | 잔차[size] | 잔차[rvol_250] | 부분IC[합성+roa+size+lev_ta+rvol] |")
    emit("|---|---:|---:|---:|---:|---:|---:|---:|")
    for c in ("sp", "s_ev", "asset_turn", "size", "netcash_p", "cash_ta", "cur_ratio", "lev_ta", "net_payout_p", "div_yield"):
        ctl = [x for x in ("composite_now", "roa", "size", "lev_ta", "rvol_250") if x != c]
        emit(f"| {c} | {ic2(d, c)} | " + " | ".join("—" if k == c else ic2(d, c, k) for k in ("lev_ta", "asset_turn", "roa", "size", "rvol_250"))
             + f" | {par2(d, c, ctl)} |")
    emit("")
    d["_lev_t"] = d.groupby("date")["lev_ta"].transform(lambda s: pd.qcut(s.rank(method="first"), 3, labels=False) if s.notna().sum() >= 30 else np.nan)
    emit("S/P IC — 레버리지(총부채/총자산) 3분위별: " + " · ".join(
        f"{nm} {ic2(d[d['_lev_t'] == k], 'sp')}" for k, nm in ((0, "저"), (1, "중"), (2, "고"))))
    emit("코호트 250d 평균수익률 — 레버리지 3분위별(US 생존자-only): " + " · ".join(
        f"{nm} {d.loc[d['_lev_t'] == k, 'fwd_250'].mean():+.1f}%" for k, nm in ((0, "저"), (1, "중"), (2, "고"))))
    k = data["KR"][data["KR"]["clean"]].copy()
    k["_lev_t"] = k.groupby("date")["lev_ta"].transform(lambda s: pd.qcut(s.rank(method="first"), 3, labels=False) if s.notna().sum() >= 30 else np.nan)
    emit("〃 KR 클린(상폐 포함): " + " · ".join(
        f"{nm} {k.loc[k['_lev_t'] == j, 'fwd_250'].mean():+.1f}%" for j, nm in ((0, "저"), (1, "중"), (2, "고"))))
    emit("")
    (C.EXPORTS / "sigcand_fund_cluster.md").write_text("\n".join(L) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
