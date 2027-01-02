#!/usr/bin/env python3
"""premise_us_verify_fund.py — 전제 검증(미국): 다시 만든 시점 고정 재무가 **기존 패널의 저장값과 같은가.** 네트워크 없음. 수익은 보지 않는다.

  python backtest/premise_us_verify_fund.py --data <큰 자료 폴더> [--search]      # --search: 태그 순서 후보를 저장값과의 일치율로 고른다
  python backtest/premise_us_verify_fund.py --data <큰 자료 폴더> --spot 20 --src <exports> [--new-cache <폴더>]   # 원본 파일과 20행 대조

대조 대상: 기존 계좌 연구의 월말 패널(exports/exit_ohlc_cache/tmsim/panel_US.parquet, 77,436행)과 15일 패널.
  행마다 (종목, 신호일) → 그 회사의 신호일 이전 마지막 epoch → 가용 여부, 원값 8개(raw_*), 점수 6개를 견준다.
기존 패널의 시점 규칙 파일을 열 수 없어 태그 목록의 순서(회사가 두 태그를 다 쓸 때 어느 쪽을 쓰는가)는 알 수 없다.
--search 는 순서 후보를 전부 넣어 보고 저장값과 가장 잘 맞는 순서를 찾는다(맞추는 대상은 저장된 재무 값이지 수익이 아니다).

출력: exports/premise_us_verify_fund.json · premise_us_verify_fund_diff.csv(다른 행의 표본) · premise_us_spotcheck_fund.csv
"""
from __future__ import annotations

import argparse
import itertools
import json
from pathlib import Path

import numpy as np
import pandas as pd

import premise_us_fund as PF
import premise_us_lib as PL

TM = PL.EXP / "exit_ohlc_cache" / "tmsim"
D15 = PL.EXP / "exit_ohlc_cache" / "struct_in" / "panel_US_d15.parquet"
RAW = [f"raw_{f}" for f in PF.RAW_FIELDS]
SC = [f"_score_{k}" for k in PF.FKEYS]


def attach(panel: pd.DataFrame, ep: pd.DataFrame, t2c: dict) -> pd.DataFrame:
    """패널 행에 신호일 이전 마지막 epoch 의 값을 붙인다(열 이름 앞에 n_)."""
    p = panel[["ticker", "date"] + ["fund_available", "fund_period"] + RAW + SC].copy()
    p["cik"] = p["ticker"].map(t2c)
    p["T"] = pd.to_datetime(p["date"]).dt.strftime("%Y-%m-%d")
    ep = ep.sort_values(["cik", "epoch"])
    by = {c: g for c, g in ep.groupby("cik", sort=False)}
    cols = ["fund_available", "fund_period", "end_latest", "epoch"] + RAW + SC
    out = {f"n_{c}": [None] * len(p) for c in cols}
    for cik, ix in p.groupby("cik", sort=False).indices.items():
        g = by.get(cik)
        if g is None:
            continue
        e = g["epoch"].to_numpy()
        pos = np.searchsorted(e, p["T"].to_numpy()[ix], side="right") - 1
        vals = {c: g[c].to_numpy() for c in cols}
        for i, j in zip(ix, pos):
            if j >= 0:
                for c in cols:
                    out[f"n_{c}"][i] = vals[c][j]
    for c in cols:
        p[f"n_{c}"] = out[f"n_{c}"]
    p["n_fund_available"] = p["n_fund_available"].fillna(False).astype(bool)
    for c in RAW + SC:
        p[f"n_{c}"] = pd.to_numeric(p[f"n_{c}"], errors="coerce")
    return p


def compare(p: pd.DataFrame) -> dict:
    res = {"rows": int(len(p)), "old_available": int(p["fund_available"].sum()), "new_available": int(p["n_fund_available"].sum()),
           "availability_same": float((p["fund_available"] == p["n_fund_available"]).mean())}
    both = p["fund_available"] & p["n_fund_available"]
    res["both_available"] = int(both.sum())
    q = p[both]
    res["period_same"] = float((q["fund_period"] == q["n_fund_period"]).mean()) if len(q) else None
    fields = {}
    for c in RAW + SC:
        a, b = q[c].to_numpy(dtype=float), q[f"n_{c}"].to_numpy(dtype=float)
        na, nb = np.isnan(a), np.isnan(b)
        same_na = na == nb
        close = np.isclose(a, b, rtol=1e-6, atol=1e-6, equal_nan=True)
        fields[c] = {"old_present": int((~na).sum()), "new_present": int((~nb).sum()), "presence_same": float(same_na.mean()),
                     "value_same_where_both": float(close[~na & ~nb].mean()) if (~na & ~nb).any() else None,
                     "all_same": float((same_na & close).mean())}
    res["fields"] = fields
    f4 = [f"_score_{k}" for k in ("fundamental", "altman_z", "piotroski", "gross_profit")]
    o4 = p[f4].notna().all(axis=1)
    n4 = p[[f"n_{c}" for c in f4]].notna().all(axis=1)
    res["fund4_old"], res["fund4_new"], res["fund4_same"] = int(o4.sum()), int(n4.sum()), float((o4 == n4).mean())
    bothf = o4 & n4
    d = np.abs(p.loc[bothf, f4].to_numpy(dtype=float) - p.loc[bothf, [f"n_{c}" for c in f4]].to_numpy(dtype=float))
    res["fund4_rows_all_four_scores_same"] = float((d.max(axis=1) < 1e-6).mean()) if bothf.any() else None
    return res


def build_epochs(idx: dict, present: dict, tags: dict, sc: PF.Scorer, ciks: set, last: str = "2026-11-30") -> pd.DataFrame:
    recs = []
    for cik in ciks:
        ci = idx.get(cik)
        if ci is None:
            continue
        prev = None
        for E in PF.epochs_of(ci, last):
            rows, end_latest = PF.pit_rows(ci, present.get(cik, set()), E, tags)
            if not rows:
                continue
            key = json.dumps(rows, sort_keys=True)
            if key == prev:
                continue
            prev = key
            rec = {"cik": cik, "epoch": E, "end_latest": end_latest}
            rec.update(sc.score(rows))
            recs.append(rec)
    return pd.DataFrame(recs)


def spot(data: Path, src: Path, new_cache: str | None, n: int) -> None:
    """패널의 재무 행 n개를 무작위로 골라(난수 고정) 원본 회사 파일에서 직접 읽은 값과 견준다."""
    f = pd.read_parquet(data / "us_panel" / "feat_me.parquet")
    f = f[f["fund4"]].reset_index(drop=True)
    rng = np.random.default_rng(20270102)
    pick = f.iloc[np.sort(rng.choice(len(f), size=n, replace=False))]
    folders = [src / "edgar_cache", src / "wopt_edgar_cache"] + ([Path(new_cache)] if new_cache else [])
    have, _ = PL.cik_files(folders)
    rows = []
    for r in pick.itertuples():
        cf = json.loads(have[r.cik].read_bytes())
        g = cf["facts"]["us-gaap"]
        T = pd.Timestamp(r.date).strftime("%Y-%m-%d")

        def latest(tag, end, flow):
            node = g.get(tag)
            if not node:
                return None, None
            best = None
            for x in node["units"].get("USD", []):
                if x.get("form") not in ("10-K", "10-K/A") or x.get("fp") != "FY" or x.get("end") != end or x.get("filed") > T:
                    continue
                if flow:
                    dur = (pd.Timestamp(x["end"]) - pd.Timestamp(x["start"])).days if x.get("start") else -1
                    if not (350 <= dur <= 380):
                        continue
                if best is None or x["filed"] > best["filed"]:
                    best = x
            return (best["val"], best["filed"]) if best else (None, None)
        end = r.fund_end
        ta, ta_f = latest("Assets", end, False)
        ni, _ = latest("NetIncomeLoss", end, True)
        oi, _ = latest("OperatingIncomeLoss", end, True)
        gp, _ = latest("GrossProfit", end, True)
        ca, _ = latest("AssetsCurrent", end, False)
        cl, _ = latest("LiabilitiesCurrent", end, False)
        re_, _ = latest("RetainedEarningsAccumulatedDeficit", end, False)
        eq, _ = latest("StockholdersEquity", end, False)
        if eq is None:
            eq, _ = latest("StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest", end, False)
        z = None
        if None not in (ta, ca, cl, re_, oi, eq) and ta > 0 and (ta - eq) > 0:
            z = 3.25 + 6.56 * ((ca - cl) / ta) + 3.26 * (re_ / ta) + 6.72 * (oi / ta) + 1.05 * (eq / (ta - eq))
        any_later = any(x.get("form") in ("10-K", "10-K/A") and x.get("fp") == "FY" and x.get("filed") <= T and x.get("end") > end
                        for x in g.get("Assets", {}).get("units", {}).get("USD", []))
        rows.append({"ticker": r.ticker, "date": T, "cik": r.cik, "statement_end": end, "filed_first_seen": r.fund_epoch,
                     "assets_in_file": ta, "assets_filed": ta_f, "filed_on_or_before_T": bool(ta_f is not None and ta_f <= T),
                     "no_later_statement_available_at_T": not any_later,
                     "altman_z_from_file": None if z is None else round(z, 2), "altman_z_in_panel": r.v_altman_z,
                     "altman_same": bool(z is not None and abs(round(z, 2) - r.v_altman_z) < 0.011),
                     "gp_assets_from_file": None if (gp is None or not ta) else round(gp / ta, 4), "gp_assets_in_panel": r.v_gross_profit,
                     "net_income_in_file": ni, "days_statement_to_T": int((pd.Timestamp(T) - pd.Timestamp(end)).days)})
    out = pd.DataFrame(rows)
    out.to_csv(PL.EXP / "premise_us_spotcheck_fund.csv", index=False)
    print(out.to_string(index=False), flush=True)
    print(f"공시일 ≤ 신호일: {int(out['filed_on_or_before_T'].sum())}/{len(out)} · 더 최근 보고서가 없었음: {int(out['no_later_statement_available_at_T'].sum())}/{len(out)} · "
          f"Altman 일치: {int(out['altman_same'].sum())}/{len(out)}", flush=True)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=None)
    ap.add_argument("--search", action="store_true")
    ap.add_argument("--spot", type=int, default=0)
    ap.add_argument("--src", default=None)
    ap.add_argument("--new-cache", default=None)
    args = ap.parse_args()
    data = PL.data_dir(args.data)
    if args.spot:
        spot(data, Path(args.src), args.new_cache, args.spot)
        return 0
    old = pd.read_parquet(TM / "panel_US.parquet")
    t2c = dict(zip(*[pd.read_parquet(data / "us_panel" / "ticker_cik.parquet")[c] for c in ("ticker", "cik")]))
    old = old[old["ticker"].isin(t2c.keys())].reset_index(drop=True)
    out = {"old_panel_rows_common": int(len(old))}
    if args.search:
        idx, present = PF.load_index(data)
        sc = PF.Scorer()
        ciks = {t2c[t] for t in old["ticker"].unique() if isinstance(t2c.get(t), str)}
        base = {k: list(v) for k, v in PL.SEC_TAGS.items()}
        found = {}
        for fld, target in (("revenue", "raw_revenue_yoy"), ("cogs", "raw_gross_profitability"), ("op_cash_flow", "raw_accrual_ratio"),
                            ("total_equity", "raw_debt_to_equity"), ("shares", "raw_share_change_yoy")):
            cand = base[fld]
            perms = [list(p) for p in itertools.permutations(cand)] if fld != "revenue" else \
                [[cand[0], *p] for p in itertools.permutations(cand[1:])] + [[*p] for p in itertools.permutations(cand) if p[0] != cand[0]][:6]
            rows = []
            for perm in perms:
                tags = {**base, fld: perm}
                ep = build_epochs(idx, present, tags, sc, ciks)
                p = attach(old, ep, t2c)
                r = compare(p)["fields"][target]
                rows.append({"order": perm, "all_same": r["all_same"], "presence_same": r["presence_same"], "value_same": r["value_same_where_both"]})
                print(f"  {fld}: {[t[:28] for t in perm]} → {r['all_same']:.5f}", flush=True)
            rows.sort(key=lambda x: -x["all_same"])
            found[fld] = rows
        out["order_search"] = found
    ep = pd.read_parquet(data / "us_panel" / "fund_epochs.parquet")
    p = attach(old, ep, t2c)
    out["month_end"] = compare(p)
    if D15.exists():
        o15 = pd.read_parquet(D15)
        o15 = o15[o15["ticker"].isin(t2c.keys())].reset_index(drop=True)
        out["d15"] = compare(attach(o15, ep, t2c))
    # 다른 행의 표본과 분류
    both = p["fund_available"] & p["n_fund_available"]
    f4 = [f"_score_{k}" for k in ("fundamental", "altman_z", "piotroski", "gross_profit")]
    a, b = p[f4].to_numpy(dtype=float), p[[f"n_{c}" for c in f4]].to_numpy(dtype=float)
    diff = ~np.isclose(a, b, rtol=1e-6, atol=1e-6, equal_nan=True).all(axis=1) | (p["fund_available"] != p["n_fund_available"]).to_numpy()
    d = p[diff].copy()
    d["why"] = np.where(~d["fund_available"] & d["n_fund_available"], "new_only", np.where(d["fund_available"] & ~d["n_fund_available"], "old_only",
                        np.where(d["fund_period"] != d["n_fund_period"], "period_differs", "value_differs")))
    out["diff_rows"] = int(diff.sum())
    out["diff_rows_by_reason"] = {str(k): int(v) for k, v in d["why"].value_counts().items()}
    out["diff_tickers"] = int(d["ticker"].nunique())
    out["diff_tickers_by_reason"] = {str(k): int(v) for k, v in d.groupby("why")["ticker"].nunique().items()}
    out["both_available_rows"] = int(both.sum())
    d.drop(columns=["T"]).sort_values(["why", "ticker", "date"]).groupby(["why", "ticker"]).head(2).head(400).to_csv(
        PL.EXP / "premise_us_verify_fund_diff.csv", index=False)
    (PL.EXP / "premise_us_verify_fund.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    slim = {k: v for k, v in out.items() if k != "order_search"}
    print(json.dumps(slim, ensure_ascii=False, indent=1), flush=True)
    if args.search:
        for fld, rows in out["order_search"].items():
            print(fld, "best:", rows[0]["order"], round(rows[0]["all_same"], 5), "| worst:", round(rows[-1]["all_same"], 5))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
