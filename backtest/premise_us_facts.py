#!/usr/bin/env python3
"""premise_us_facts.py — 전제 검증(미국): SEC 회사 파일(companyfacts)에서 패널이 쓰는 계정만 뽑아 작은 표로 만든다. 네트워크 없음.

  python backtest/premise_us_facts.py --data <큰 자료 폴더> --src <기존 재무 캐시가 있는 exports 폴더(읽기 전용)> [--new-cache <새로 받은 폴더>]

  · 파일을 **하나씩** 읽고 바로 버린다(파일 하나가 2 MB 안팎이라 한꺼번에 읽지 않는다). 캐시 폴더에는 쓰지 않는다.
  · 대상: 유동성 하한을 넘은 적이 있는 보통주의 회사(CIK). 폴더 순서 = 기존 운영 캐시 → 기존 슬림 캐시 → 새로 받은 폴더(앞의 것이 우선).
  · 뽑는 것: premise_us_lib.SEC_TAGS 의 us-gaap 계정, 연간 보고서 양식(10-K, 10-K/A, 10-KT, 20-F, 40-F 와 그 정정)의 값 전부
    (start, end, val, filed, form, fp). 시점 규칙(`filed <= T`)과 "10-K·FY 만 쓴다"는 규칙은 읽는 쪽(premise_us_fund.py)이 건다.
    단위는 계정마다 하나: USD 가 있으면 USD, 없으면 shares, 없으면 파일에 먼저 나오는 단위(기존 패널의 방식).
  · 표지의 발행주식수(dei EntityCommonStockSharesOutstanding)는 분기 보고서 것까지 따로 모은다(시점 고정 시가총액용).

출력: <data>/us_panel/facts.parquet · facts_present.parquet(회사 × 계정: 그 계정이 파일에 있는가, 고른 단위) · dei_shares.parquet
      exports/premise_us_facts_summary.json
"""
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import pandas as pd

import premise_us_lib as PL

ANNUAL_FORMS = {"10-K", "10-K/A", "10-KT", "10-KT/A", "20-F", "20-F/A", "40-F", "40-F/A"}
SHARE_FORMS = ANNUAL_FORMS | {"10-Q", "10-Q/A"}
WANT = {t for tags in PL.SEC_TAGS.values() for t in tags}


def pick_unit(units: dict) -> str | None:
    if not units:
        return None
    if "USD" in units:
        return "USD"
    if "shares" in units:
        return "shares"
    return next(iter(units))


def extract_facts(cf: dict, cik: str) -> list[tuple]:
    """(cik, tag, unit, start, end, val, filed, form, fp) — 연간 양식의 값."""
    g = (cf.get("facts") or {}).get("us-gaap") or {}
    out = []
    for tag in WANT:
        node = g.get(tag)
        if not node:
            continue
        units = node.get("units") or {}
        u = pick_unit(units)
        if u is None:
            continue
        for f in units[u]:
            form = f.get("form")
            if form not in ANNUAL_FORMS:
                continue
            end, val, filed = f.get("end"), f.get("val"), f.get("filed")
            if not end or val is None or not filed:
                continue
            out.append((cik, tag, u, f.get("start"), end, float(val), filed, form, f.get("fp")))
    return out


def extract_present(cf: dict, cik: str) -> list[tuple]:
    g = (cf.get("facts") or {}).get("us-gaap") or {}
    out = []
    for tag in WANT:
        node = g.get(tag)
        if not node:
            continue
        units = node.get("units") or {}
        u = pick_unit(units)
        n_all = sum(len(v) for v in units.values())
        out.append((cik, tag, u, int(n_all), int(len(units.get(u, [])) if u else 0), " ".join(units.keys())))
    return out


def extract_dei_shares(cf: dict, cik: str) -> list[tuple]:
    node = ((cf.get("facts") or {}).get("dei") or {}).get(PL.SEC_DEI_SHARES)
    out = []
    if not node:
        return out
    for u, arr in (node.get("units") or {}).items():
        if u != "shares":
            continue
        for f in arr:
            if f.get("form") in SHARE_FORMS and f.get("end") and f.get("val") is not None and f.get("filed"):
                out.append((cik, f["end"], float(f["val"]), f["filed"], f.get("form"), f.get("fp")))
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=None)
    ap.add_argument("--src", required=True)
    ap.add_argument("--new-cache", default=None)
    args = ap.parse_args()
    data = PL.data_dir(args.data)
    src = Path(args.src)
    uni = PL.load_universe(data)
    el = pd.read_parquet(data / "us_universe" / "eligibility.parquet", columns=["ticker"])
    uni = uni[(uni["security_type"] == "common") & uni["ticker"].isin(set(el["ticker"]))].copy()
    extra_map = {}
    if args.new_cache:
        fp = Path(args.new_cache) / "_cik_map_extra.json"
        if fp.exists():
            extra_map = {k: v for k, v in json.loads(fp.read_text(encoding="utf-8")).items() if v}
    uni["cik"] = [c if isinstance(c, str) and c else extra_map.get(t) for t, c in zip(uni["ticker"], uni["cik"])]
    folders = [src / "edgar_cache", src / "wopt_edgar_cache"] + ([Path(args.new_cache)] if args.new_cache else [])
    have, null = PL.cik_files(folders)
    need = sorted(set(uni["cik"].dropna()))
    facts, present, shares = [], [], []
    by_folder: dict[str, int] = {}
    n_bad = 0
    t0 = time.time()
    for i, cik in enumerate(need, 1):
        fp = have.get(cik)
        if fp is None:
            continue
        try:
            cf = json.loads(fp.read_bytes())
        except Exception:  # noqa: BLE001
            cf = None
        if not isinstance(cf, dict):
            n_bad += 1
            continue
        by_folder[fp.parent.name] = by_folder.get(fp.parent.name, 0) + 1
        facts.extend(extract_facts(cf, cik))
        present.extend(extract_present(cf, cik))
        shares.extend(extract_dei_shares(cf, cik))
        del cf
        if i % 500 == 0:
            print(f"  {i}/{len(need)} 회사 · 값 {len(facts):,} · {time.time() - t0:.0f}s", flush=True)
    out = data / "us_panel"
    F = pd.DataFrame(facts, columns=["cik", "tag", "unit", "start", "end", "val", "filed", "form", "fp"])
    for c in ("tag", "unit", "form", "fp"):
        F[c] = F[c].astype("category")
    F.to_parquet(out / "facts.parquet", index=False)
    P = pd.DataFrame(present, columns=["cik", "tag", "unit", "n_all", "n_unit", "units"])
    P.to_parquet(out / "facts_present.parquet", index=False)
    S = pd.DataFrame(shares, columns=["cik", "end", "val", "filed", "form", "fp"])
    S.to_parquet(out / "dei_shares.parquet", index=False)
    uni[["ticker", "cik"]].to_parquet(out / "ticker_cik.parquet", index=False)
    tk = uni.copy()
    tk["status"] = ["no_cik" if not isinstance(c, str) else ("file" if c in have else ("not_found" if c in null else "missing")) for c in tk["cik"]]
    ann = F[F["form"].isin(["10-K", "10-K/A"])]
    summary = {
        "tickers": int(len(tk)), "tickers_by_status": {str(k): int(v) for k, v in tk["status"].value_counts().items()},
        "companies_needed": int(len(need)), "company_files_read": int(sum(by_folder.values())), "files_by_folder": by_folder,
        "files_unreadable": n_bad, "companies_marked_not_found": int(len(set(need) & null)),
        "companies_missing": int(len([c for c in need if c not in have and c not in null])),
        "fact_rows": int(len(F)), "companies_with_any_annual_fact": int(F["cik"].nunique()),
        "companies_with_10K_facts": int(ann["cik"].nunique()),
        "companies_only_foreign_forms(20-F/40-F)": int(F["cik"].nunique() - ann["cik"].nunique()),
        "rows_by_form": {str(k): int(v) for k, v in F["form"].value_counts().items() if v},
        "non_usd_unit_company_tags": int(((P["unit"] != "USD") & (P["unit"] != "shares")).sum()),
        "dei_share_rows": int(len(S)), "companies_with_dei_shares": int(S["cik"].nunique()),
        "new_cache_used": bool(args.new_cache), "tickers_resolved_by_new_ticker_table": int(len(extra_map)),
    }
    (PL.EXP / "premise_us_facts_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=1), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
