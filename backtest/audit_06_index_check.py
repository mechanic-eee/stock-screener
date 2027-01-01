#!/usr/bin/env python3
"""audit_06_index_check.py — 지수(wopt_bench.parquet)를 독립 원천과 날짜별로 견준다. 가격지수 대 총수익지수의 차이도 잰다.

KR: 공개 일봉 페이지의 KOSPI, Yahoo ^KS11. US: Yahoo ^GSPC, ^SP500TR(배당 재투자).
출력: exports/audit_index_check.json
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
EXP = ROOT / "exports"
RAW = EXP / "exit_ohlc_cache" / "audit_raw"
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass
pd.set_option("display.width", 250)
pd.set_option("display.max_rows", 200)


def ser(fp: Path, col: str = "close") -> pd.Series:
    d = pd.read_parquet(fp)
    return pd.Series(d[col].to_numpy(dtype=float), index=pd.to_datetime(d["date"])).dropna()


def regime(s: pd.Series) -> pd.Series:
    return s >= s.rolling(200).mean()


b = pd.read_parquet(EXP / "wopt_bench.parquet")
out = {}
for mk, start, end, others in (("KR", "2022-06-30", "2026-12-22", [("page_KOSPI", RAW / "kr_KOSPI.parquet"), ("yahoo_KS11", RAW / "us_IDX_KS11.parquet")]),
                               ("US", "2017-06-30", "2026-12-21", [("yahoo_GSPC", RAW / "us_IDX_GSPC.parquet")])):
    s = b[b["market"] == mk].sort_values("date")
    s = pd.Series(s["close"].to_numpy(dtype=float), index=pd.to_datetime(s["date"]))
    rec = {}
    for name, fp in others:
        o = ser(fp)
        both = pd.concat([s.rename("bench"), o.rename("other")], axis=1)
        w = both[(both.index >= start) & (both.index <= end)]
        only_b = w[w["other"].isna() & w["bench"].notna()]
        only_o = w[w["bench"].isna() & w["other"].notna()]
        c = w.dropna()
        rel = (c["bench"] / c["other"] - 1).abs()
        # 레짐: 각자의 전체 이력으로 200일 평균을 내고 월말 신호일에서 비교
        rb, ro = regime(s), regime(o)
        me = [s.index[s.index.searchsorted(T, side="right") - 1] for T in pd.date_range(start, "2026-11-30", freq="ME")]
        diff_reg = [str(d.date()) for d in me if d in ro.index and bool(rb[d]) != bool(ro[d])]
        miss_reg = [str(d.date()) for d in me if d not in ro.index]
        rec[name] = {"common_days": int(len(c)), "bench_only_days": [str(d.date()) for d in only_b.index][:20], "n_bench_only": int(len(only_b)),
                     "other_only_days": [str(d.date()) for d in only_o.index][:20], "n_other_only": int(len(only_o)),
                     "max_rel_diff": float(rel.max()), "days_rel_diff_gt_0.1pct": int((rel > 1e-3).sum()),
                     "worst_days": {str(d.date()): [float(c.loc[d, "bench"]), float(c.loc[d, "other"])] for d in rel.sort_values(ascending=False).index[:5]},
                     "month_end_regime_mismatch": diff_reg, "month_end_not_in_other": miss_reg,
                     "bench_total": float(c["bench"].iloc[-1] / c["bench"].iloc[0] - 1), "other_total": float(c["other"].iloc[-1] / c["other"].iloc[0] - 1)}
        print(f"[{mk}] {name}: 공통 {len(c)}일 · 최대 상대 차이 {rel.max():.5f} · 0.1% 넘는 날 {(rel > 1e-3).sum()} · 지수에만 {len(only_b)} · 저쪽에만 {len(only_o)} · "
              f"월말 레짐 불일치 {diff_reg}")
        if len(only_o):
            print("   저쪽에만 있는 날:", [str(d.date()) for d in only_o.index][:20])
        if len(only_b):
            print("   지수 파일에만 있는 날:", [str(d.date()) for d in only_b.index][:20])
    out[mk] = rec
# 총수익지수와의 차이(미국)
pr, tr = ser(RAW / "us_IDX_GSPC.parquet"), ser(RAW / "us_IDX_SP500TR.parquet")
both = pd.concat([pr.rename("pr"), tr.rename("tr")], axis=1).dropna()
w = both[(both.index >= "2017-06-30") & (both.index <= "2026-12-21")]
yrs = (w.index[-1] - w.index[0]).days / 365.25
cp, ct = (w["pr"].iloc[-1] / w["pr"].iloc[0]) ** (1 / yrs) - 1, (w["tr"].iloc[-1] / w["tr"].iloc[0]) ** (1 / yrs) - 1
out["US"]["price_vs_total_return"] = {"years": yrs, "cagr_price": float(cp), "cagr_total_return": float(ct), "gap": float(ct - cp)}
print(f"[US] 2017-06-30 ~ 2026-12-21 가격지수 연 {cp:+.4f} · 총수익지수 연 {ct:+.4f} · 차이 {ct - cp:+.4f}")
(EXP / "audit_index_check.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
