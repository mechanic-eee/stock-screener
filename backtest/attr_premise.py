#!/usr/bin/env python3
"""attr_premise.py — 계획서 §2: 폭락주라는 모집단이 지수에 뒤지는가. 코호트(월말)별 전향수익, 손절 없음, 동일가중.

모집단: ALL(폭락주 전체) · FUND4 · POOL(게이트 통과 풀) · TOP15 · TOP6 · ACCT(운영 계좌가 산 것)
출력: exports/attr_premise_cohorts.csv(코호트 × 모집단) · attr_premise_summary.csv(집계 + 달 블록 범위)
  python backtest/attr_premise.py     # 먼저 attr_positions.py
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

# TOP15·TOP6·ACCT = 주 줄(운영 ATR 순위), _S = 둘째 줄(계좌 연구의 순위). ALL·FUND4·POOL 은 순위와 무관하다.
GROUPS = ["ALL", "FUND4", "POOL", "TOP15", "TOP6", "ACCT", "TOP15_S", "TOP6_S", "ACCT_S"]
CONTRASTS = [("ALL", "IDX"), ("POOL", "ALL"), ("FUND4", "ALL"), ("POOL", "FUND4"), ("TOP15", "POOL"), ("TOP6", "TOP15"),
             ("ACCT", "TOP15"), ("TOP15", "IDX"), ("ACCT", "IDX"), ("POOL", "IDX"),
             ("TOP15_S", "POOL"), ("TOP6_S", "TOP15_S"), ("ACCT_S", "TOP15_S"), ("TOP15", "TOP15_S"), ("TOP6", "POOL"), ("TOP6_S", "POOL")]


def masks(df: pd.DataFrame) -> dict:
    return {"ALL": np.ones(len(df), dtype=bool), "FUND4": df["in_fund4"].to_numpy(), "POOL": df["in_pool"].to_numpy(),
            "TOP15": df["in_top"].to_numpy(), "TOP6": (df["top_ord"] <= 6).to_numpy(), "ACCT": df["in_acct"].to_numpy(),
            "TOP15_S": df["in_top_s"].to_numpy(), "TOP6_S": (df["top_ord_s"] <= 6).to_numpy(), "ACCT_S": df["in_acct_s"].to_numpy()}


def acct_cat(why, bought) -> str:
    if bought and bought > 0:
        return "샀다"
    return {"regime": "레짐이 막음", "heat": "히트가 막음(0개)", "full": "자리가 참(0개)"}.get(why, "그 밖")


def cohorts(mk: str) -> pd.DataFrame:
    df = pd.read_parquet(A.ATTR / f"positions_{mk}.parquet")
    ms = masks(df)
    rows = []
    for g, m in ms.items():
        d = df[m]
        for k, x in d.groupby("k"):
            r = {"market": mk, "k": int(k), "date": x["date"].iloc[0], "group": g, "n": len(x),
                 "regime_above": bool(x["regime_above"].iloc[0]),
                 "acct": acct_cat(x["acct_why"].iloc[0], x["acct_bought"].iloc[0])}
            for h in A.HZ:
                v = x[f"fwd_{h}"]
                r[f"fwd_{h}"] = float(v.mean()) if v.notna().any() else np.nan
                r[f"med_{h}"] = float(v.median()) if v.notna().any() else np.nan
                r[f"idx_{h}"] = float(x[f"idx_{h}"].iloc[0]) if v.notna().any() else np.nan
                r[f"win_{h}"] = float((v > 0).mean()) if v.notna().any() else np.nan
            rows.append(r)
    return pd.DataFrame(rows)


def summarize(mk: str, co: pd.DataFrame) -> pd.DataFrame:
    base = co[co["group"] == "ALL"].set_index("k").sort_index()
    wide = {g: co[co["group"] == g].set_index("k").sort_index() for g in GROUPS}
    year = base["date"].dt.year
    slices: list[tuple[str, str, pd.Index]] = [("전체", "전체", base.index)]
    for y in sorted(year.unique()):
        slices.append(("연도", str(y), base.index[year == y]))
    slices.append(("레짐", "200일선 위", base.index[base["regime_above"]]))
    slices.append(("레짐", "200일선 아래", base.index[~base["regime_above"]]))
    for nm, lo, hi in A.PERIODS[mk]:
        slices.append(("구간", nm, base.index[(base["date"] > pd.Timestamp(lo)) & (base["date"] <= pd.Timestamp(hi))]))
    for c in ["샀다", "레짐이 막음", "히트가 막음(0개)", "자리가 참(0개)"]:
        slices.append(("계좌가 한 일", c, base.index[base["acct"] == c]))
    rows = []
    for st, sn, ks in slices:
        for h in A.HZ:
            col = f"fwd_{h}"
            idx = base.loc[ks, f"idx_{h}"]
            for g in GROUPS + ["IDX"]:
                if g == "IDX":
                    x = idx
                    med = pd.Series(np.nan, index=ks)
                else:
                    x = wide[g][col].reindex(ks)
                    x = x.where(idx.notna())
                    med = wide[g][f"med_{h}"].reindex(ks)
                b = A.boot_mean(x.to_numpy())
                rows.append({"market": mk, "slice_type": st, "slice": sn, "h": h, "kind": "level", "item": g, **b,
                             "median_of_medians": float(np.nanmedian(med)) if med.notna().any() else np.nan})
            for a, bb in CONTRASTS:
                xa = wide[a][col].reindex(ks)
                xb = idx if bb == "IDX" else wide[bb][col].reindex(ks)
                dlt = (xa - xb).to_numpy()
                b = A.boot_mean(dlt)
                pos = float((dlt[np.isfinite(dlt)] > 0).mean()) if np.isfinite(dlt).any() else np.nan
                rows.append({"market": mk, "slice_type": st, "slice": sn, "h": h, "kind": "contrast", "item": f"{a} − {bb}", **b,
                             "share_pos": pos})
    return pd.DataFrame(rows)


def main() -> int:
    cos, sms = [], []
    for mk in ("KR", "US"):
        co = cohorts(mk)
        cos.append(co)
        sms.append(summarize(mk, co))
    co = pd.concat(cos, ignore_index=True)
    sm = pd.concat(sms, ignore_index=True)
    co["date"] = co["date"].dt.strftime("%Y-%m-%d")
    co.round(5).to_csv(A.EXP / "attr_premise_cohorts.csv", index=False)
    sm.round(5).to_csv(A.EXP / "attr_premise_summary.csv", index=False)
    pd.set_option("display.width", 250)
    pd.set_option("display.max_rows", 400)
    for mk in ("KR", "US"):
        s = sm[(sm["market"] == mk) & (sm["slice_type"] == "전체")]
        print(f"\n[{mk}] 전체 — 수준")
        print(s[s["kind"] == "level"].pivot(index="item", columns="h", values="mean").reindex(GROUPS + ["IDX"]).round(4).to_string())
        print(f"[{mk}] 전체 — 대비 (평균 [범위] n)")
        c = s[s["kind"] == "contrast"]
        for r in c.itertuples():
            print(f"  {r.item:16s} h={r.h:3d}  {r.mean * 100:+6.1f}%p [{r.lo * 100:+6.1f} ~ {r.hi * 100:+6.1f}] n={r.n} 양(+) {r.share_pos:.0%}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
