#!/usr/bin/env python3
"""audit_07_compare_intermediates.py — 넘겨받은 중간 산출물(tmsim_shipped)과 내가 문서의 명령으로 다시 만든 것(tmsim)을 견준다.

  python backtest/audit_07_compare_intermediates.py panel
  python backtest/audit_07_compare_intermediates.py ohlc
출력: exports/audit_rebuild_compare.json (누적 갱신)
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
EXP = ROOT / "exports"
A = EXP / "exit_ohlc_cache" / "tmsim_shipped"
B = EXP / "exit_ohlc_cache" / "tmsim"
OUT = EXP / "audit_rebuild_compare.json"
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass


def cmp(a: pd.DataFrame, b: pd.DataFrame, keys: list[str]) -> dict:
    rec = {"rows_shipped": len(a), "rows_rebuilt": len(b), "cols_equal": list(a.columns) == list(b.columns)}
    a = a.sort_values(keys).reset_index(drop=True)
    b = b.sort_values(keys).reset_index(drop=True)
    ka = a[keys].astype(str).agg("|".join, axis=1)
    kb = b[keys].astype(str).agg("|".join, axis=1)
    rec["keys_only_shipped"] = int((~ka.isin(kb)).sum())
    rec["keys_only_rebuilt"] = int((~kb.isin(ka)).sum())
    if len(a) == len(b) and (ka.values == kb.values).all():
        diffs = {}
        for c in a.columns:
            if c not in b.columns:
                continue
            x, y = a[c], b[c]
            if pd.api.types.is_float_dtype(x) and pd.api.types.is_float_dtype(y):
                xv, yv = x.to_numpy(dtype=float), y.to_numpy(dtype=float)
                bad = ~((xv == yv) | (np.isnan(xv) & np.isnan(yv)))
                if bad.any():
                    with np.errstate(invalid="ignore", divide="ignore"):
                        rel = np.abs(xv[bad] - yv[bad]) / np.maximum(np.abs(xv[bad]), 1e-12)
                    diffs[c] = {"n": int(bad.sum()), "max_rel": float(np.nanmax(rel)) if np.isfinite(rel).any() else None,
                                "nan_mismatch": int((np.isnan(xv) != np.isnan(yv)).sum())}
            else:
                bad = ~((x.astype(str) == y.astype(str)) | (x.isna() & y.isna()))
                if bad.any():
                    diffs[c] = {"n": int(bad.sum())}
        rec["columns_with_differences"] = diffs
        rec["identical"] = not diffs
    else:
        rec["identical"] = False
    return rec


def main() -> int:
    what = sys.argv[1] if len(sys.argv) > 1 else "panel"
    out = json.loads(OUT.read_text(encoding="utf-8")) if OUT.exists() else {}
    for mk in ("KR", "US"):
        fa, fb = A / f"{what}_{mk}.parquet", B / f"{what}_{mk}.parquet"
        if not fb.exists():
            continue
        a, b = pd.read_parquet(fa), pd.read_parquet(fb)
        rec = cmp(a, b, ["ticker", "date"])
        out[f"{what}_{mk}"] = rec
        print(f"[{what} {mk}] " + json.dumps(rec, ensure_ascii=False)[:1500])
        if what == "ohlc":
            ma = json.loads((A / f"meta_{mk}.json").read_text(encoding="utf-8"))
            mb = json.loads((B / f"meta_{mk}.json").read_text(encoding="utf-8"))
            dm = [t for t in ma if ma.get(t) != mb.get(t)]
            out[f"meta_{mk}"] = {"tickers_shipped": len(ma), "tickers_rebuilt": len(mb), "different": len(dm), "examples": dm[:10]}
            print(f"[meta {mk}] 다른 종목 {len(dm)} {dm[:10]}")
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
