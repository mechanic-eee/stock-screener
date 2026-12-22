#!/usr/bin/env python3
"""sigcand — 후보 원값을 붙인 최종 패널 조립 (가중치 실험 등 후속 작업용).

기존 산출물을 (ticker, date)로 합치기만 한다(재계산 없음).
출력: exports/sigcand_panel_{KR,US}.parquet  — 컬럼 설명은 docs/signal-candidates-2026-12-22.md 부록.
Usage: python backtest/sigcand_build_panel.py
"""
from __future__ import annotations

import pandas as pd

import sigcand_common as C

RENAME_FUND_FIX = {"fix_fundamental": "_scorefix_fundamental", "fix_piotroski": "_scorefix_piotroski",
                   "fix_altman_z": "_scorefix_altman_z", "fix_gross_profit": "_scorefix_gross_profit",
                   "fix_share_issuance": "_scorefix_share_issuance", "fix_accruals": "_scorefix_accruals"}


def main() -> int:
    for market in ("KR", "US"):
        p = C.load_panel(market)
        parts = [f"sigcand_feat_price_{market}.parquet", f"sigcand_feat_vol_{market}.parquet"]
        if market == "KR":
            parts += ["sigcand_feat_fund_KR.parquet"]
        else:
            parts += ["sigcand_feat_fund_US_extra.parquet", "sigcand_feat_fund_US_clean.parquet",
                      "sigcand_share_change_US.parquet", "sigcand_us_fund_scores_fixed.parquet"]
        for fn in parts:
            f = pd.read_parquet(C.EXPORTS / fn)
            if fn == "sigcand_us_fund_scores_fixed.parquet":
                f = f[["ticker", "date", "composite_fix"] + list(RENAME_FUND_FIX)].rename(columns=RENAME_FUND_FIX)
            if fn == "sigcand_share_change_US.parquet":
                f = f.rename(columns={"chg": "share_chg_yoy", "chg_adj": "share_chg_yoy_adj", "F_e": "split_factor_window",
                                      "rs": "reverse_split_in_window", "fs": "forward_split_in_window"})[
                    ["ticker", "date", "share_chg_yoy", "share_chg_yoy_adj", "split_factor_window", "same_accn",
                     "reverse_split_in_window", "forward_split_in_window"]]
            dup = [c for c in f.columns if c in p.columns and c not in ("ticker", "date")]
            p = p.merge(f.drop(columns=dup), on=["ticker", "date"], how="left")
        p = p.drop(columns=[c for c in p.columns if c.startswith("_sd")], errors="ignore")
        out = C.EXPORTS / f"sigcand_panel_{market}.parquet"
        p.to_parquet(out, index=False)
        print(f"[{market}] {p.shape} -> {out}")
        print("  columns:", ", ".join(p.columns))
        for c in ("oscore", "mar_250", "rvol_250", "skew_250", "atr_pct", "opm", "roa", "cfo_ta"):
            if c in p:
                q = p.loc[p["clean"], c].quantile([.1, .25, .5, .75, .9])
                print(f"  {c} 분위(10/25/50/75/90%): " + " / ".join(f"{v:+.3f}" for v in q))
        if "opm" in p:
            d = p[p["clean"]]
            print(f"  영업이익률≤0 비율 {float((d['opm'] <= 0).mean() / max(1e-9, d['opm'].notna().mean())):.0%} · "
                  f"ROA<0 비율 {float((d['roa'] < 0).sum() / max(1, d['roa'].notna().sum())):.0%} · "
                  f"CFO<0 비율 {float((d['cfo_ta'] < 0).sum() / max(1, d['cfo_ta'].notna().sum())):.0%}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
