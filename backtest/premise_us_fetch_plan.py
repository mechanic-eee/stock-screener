#!/usr/bin/env python3
"""premise_us_fetch_plan.py — 전제 검증(미국) 준비: 전 종목 재무 패널을 만들려면 **어떤 회사의 SEC 재무 파일(companyfacts)을 더 받아야 하는가.**

네트워크 없음. 키·연락처를 읽지 않는다. 로컬 재무 캐시는 **파일 이름과 크기만** 본다(읽기 전용).

  python backtest/premise_us_fetch_plan.py --data <큰 자료 폴더> --src <기존 재무 캐시가 있는 exports 폴더(읽기 전용)>
         [--new-cache <새로 받은 캐시 폴더>]   # 이미 일부 받았다면 그만큼 뺀다

무엇이 필요한가
  · 신호일(월말·8·15·22일, 2017-06-30 ~ 2026-11-30)에 **운영 유동성 하한을 한 번이라도 넘는 보통주**의 회사 파일 하나씩.
    하한: 이력 252봉 이상 · 신호 봉이 7일 안 · 종가 ≥ 1달러 · 20봉 중앙 거래대금 ≥ 100만 달러(기존 패널과 같다).
    시세는 기존 패널과 같은 방식(wopt_oos_panel.load_linked: 시세 파일 + 2026-12-21까지의 연장분)으로 잇는다.
  · SEC 의 회사 파일은 회사(CIK)마다 하나이고 모든 연도가 들어 있다 → 요청 수 = 받을 회사 수.
  · 종목코드 → CIK 표는 로컬(<src>/edgar_cache/_cik_map.json, 2026-08 저장분)을 쓴다. 거기에 없는 종목은 목록에 CIK 없이 적어 두고,
    수집 스크립트가 **첫 요청으로** SEC 의 공개 표(https://www.sec.gov/files/company_tickers.json)를 받아 채운다(요청 1번 추가).

우선순위: 패널에 자주 나오는 종목(하한을 넘는 신호일 수가 많은 종목)부터. 같은 회사의 종목이 여럿이면 가장 많이 나오는 것 기준.

출력(큰 자료 폴더): <data>/us_universe/fetch_universe_us.csv   — premise_us_fetch_sec.py --universe 에 그대로 넣는다
                    <data>/us_universe/ciks_cached.txt         — 이미 로컬에 있는 회사 번호(다시 받지 않게)
                    <data>/us_universe/eligibility.parquet     — 종목별로 하한을 넘는 신호일 수(줄마다)
출력(저장소):       exports/premise_us_fetch_plan.json · exports/premise_us_fetch_plan_by_year.csv
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

import premise_us_lib as PL


def eligible_counts(series: dict, lines=PL.LINES) -> pd.DataFrame:
    """종목 × 줄: 유동성 하한을 넘는 신호일 수. 연도별 행 수도 함께(월말 줄)."""
    rds = {ln: np.array(PL.signal_dates(ln), dtype="datetime64[ns]") for ln in lines}
    rows = []
    for t, s in series.items():
        n = len(s)
        if n <= PL.MIN_HISTORY:
            continue
        d = s["date"].to_numpy(dtype="datetime64[ns]")
        c = s["close"].to_numpy(dtype=float)
        v = s["volume"].to_numpy(dtype=float)
        tv = pd.Series(c * v).replace([np.inf, -np.inf], np.nan)
        med = tv.rolling(20, min_periods=1).median().to_numpy()
        rec = {"ticker": t, "first_ok": pd.NaT, "last_ok": pd.NaT}
        any_ok = False
        for ln, rd in rds.items():
            pos = np.searchsorted(d, rd, side="right") - 1
            ok = pos >= PL.MIN_HISTORY
            p = np.clip(pos, 0, n - 1)
            stale = (rd - d[p]) / np.timedelta64(1, "D")
            ok &= (stale <= PL.STALE_DAYS) & (c[p] >= PL.FLOOR_PRICE) & (med[p] >= PL.FLOOR_TURN)
            rec[f"n_{ln}"] = int(ok.sum())
            if ok.any():
                any_ok = True
                f, l = pd.Timestamp(rd[ok][0]), pd.Timestamp(rd[ok][-1])
                rec["first_ok"] = f if rec["first_ok"] is pd.NaT else min(rec["first_ok"], f)
                rec["last_ok"] = l if rec["last_ok"] is pd.NaT else max(rec["last_ok"], l)
            if ln == "me":
                yrs = pd.DatetimeIndex(rd[ok]).year
                for y in np.unique(yrs):
                    rec[f"me_{int(y)}"] = int((yrs == y).sum())
        if any_ok:
            rows.append(rec)
    out = pd.DataFrame(rows).fillna({c: 0 for c in [f"n_{ln}" for ln in lines]})
    out["n_dates"] = out[[f"n_{ln}" for ln in lines]].sum(axis=1).astype(int)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=None)
    ap.add_argument("--src", required=True, help="기존 재무 캐시(edgar_cache, wopt_edgar_cache)가 있는 exports 폴더 — 읽기 전용")
    ap.add_argument("--new-cache", default=None, help="premise_us_fetch_sec.py 로 이미 받은 캐시 폴더(있으면 그만큼 뺀다)")
    args = ap.parse_args()
    data = PL.data_dir(args.data)
    src = Path(args.src)
    udir = data / "us_universe"
    uni = PL.load_universe(data)
    uni = uni[uni["security_type"] == "common"].reset_index(drop=True)

    import wopt_oos_panel as W

    series, _meta, _cal = W.load_linked("US", use_ext=True)
    series = {t: s for t, s in series.items() if t in set(uni["ticker"])}
    el = eligible_counts(series)
    del series
    el.to_parquet(udir / "eligibility.parquet", index=False)
    plan = uni.merge(el, on="ticker", how="inner")

    new = Path(args.new_cache) if args.new_cache else None
    old_have, old_null = PL.cik_files([src / "edgar_cache", src / "wopt_edgar_cache"])
    new_have, new_null = PL.cik_files([new]) if new else ({}, set())
    have = set(old_have) | set(new_have)
    null = (old_null | new_null) - have
    (udir / "ciks_cached.txt").write_text("\n".join(sorted(have | null)) + "\n", encoding="utf-8")
    sizes_full = np.array([p.stat().st_size for p in old_have.values() if p.parent.name == "edgar_cache"], dtype=float)

    plan["facts"] = np.where(plan["cik"].isna(), "no_cik", np.where(plan["cik"].isin(have), "cached",
                             np.where(plan["cik"].isin(null), "cached_not_found", "missing")))
    # 받을 목록: 회사(CIK) 하나에 한 줄 + CIK 가 없는 종목은 종목마다 한 줄(수집 스크립트가 SEC 표로 채운다)
    miss = plan[plan["facts"] == "missing"].sort_values(["n_dates", "ticker"], ascending=[False, True])
    by_cik = miss.groupby("cik", sort=False).agg(ticker=("ticker", "first"), tickers=("ticker", lambda s: " ".join(s)),
                                                  n_dates=("n_dates", "max")).reset_index()
    nocik = plan[plan["facts"] == "no_cik"].sort_values(["n_dates", "ticker"], ascending=[False, True])
    rows = pd.concat([by_cik[["ticker", "cik", "n_dates", "tickers"]],
                      pd.DataFrame({"ticker": nocik["ticker"], "cik": "", "n_dates": nocik["n_dates"], "tickers": nocik["ticker"]})],
                     ignore_index=True).sort_values(["n_dates", "ticker"], ascending=[False, True]).reset_index(drop=True)
    rows.insert(0, "priority", np.arange(1, len(rows) + 1))
    rows.to_csv(udir / "fetch_universe_us.csv", index=False, encoding="utf-8")

    # 패널 행(월말 줄) 기준: 지금 캐시로 회사 파일이 있는 행의 비율 — 연도별
    ycols = sorted(c for c in plan.columns if c.startswith("me_"))
    by_year = []
    for yc in ycols:
        y = int(yc[3:])
        n = plan[yc].fillna(0)
        by_year.append({"year": y, "panel_rows_month_end": int(n.sum()), "tickers": int((n > 0).sum()),
                        "rows_facts_cached": int(n[plan["facts"] == "cached"].sum()),
                        "rows_facts_missing": int(n[plan["facts"] == "missing"].sum()),
                        "rows_not_found_or_no_cik": int(n[plan["facts"].isin(["no_cik", "cached_not_found"])].sum())})
    by = pd.DataFrame(by_year)
    by["cached_share"] = (by["rows_facts_cached"] / by["panel_rows_month_end"]).round(4)
    by.to_csv(PL.EXP / "premise_us_fetch_plan_by_year.csv", index=False)

    n_req = int((rows["cik"] != "").sum())
    n_nocik = int((rows["cik"] == "").sum())
    mean_mb = float(sizes_full.mean() / 1e6) if len(sizes_full) else float("nan")
    tot_rows = int(plan["n_dates"].sum())
    summary = {
        "universe_common": int(len(uni)),
        "tickers_ever_above_liquidity_floor": int(len(plan)),
        "tickers_never_above_floor": int(len(uni) - len(plan)),
        "signal_dates": {ln: len(PL.signal_dates(ln)) for ln in PL.LINES},
        "panel_rows_all_lines": tot_rows,
        "panel_rows_facts_cached_share": round(float(plan.loc[plan["facts"] == "cached", "n_dates"].sum() / tot_rows), 4),
        "tickers_by_facts_status": {str(k): int(v) for k, v in plan["facts"].value_counts().items()},
        "distinct_cik_needed": int(plan["cik"].nunique()),
        "cik_cached_locally": int(plan.loc[plan["facts"] == "cached", "cik"].nunique()),
        "cik_cached_as_not_found": int(plan.loc[plan["facts"] == "cached_not_found", "cik"].nunique()),
        "cik_to_fetch": n_req,
        "tickers_without_cik_in_local_map": n_nocik,
        "requests_expected": {"companyfacts": n_req, "ticker_table_first_request": 1 if n_nocik else 0,
                              "companyfacts_for_tickers_resolved_at_fetch_time_max": n_nocik,
                              "total_min": n_req + (1 if n_nocik else 0), "total_max": n_req + n_nocik + (1 if n_nocik else 0)},
        "size_expected": {"basis": "로컬에 있는 전체 파일(edgar_cache)의 평균 크기", "mean_file_mb": round(mean_mb, 2),
                          "on_disk_gb_full": round(n_req * mean_mb / 1e3, 2),
                          "on_disk_gb_slim_option": round(n_req * 0.15 / 1e3, 2),
                          "note": "전송은 압축돼 디스크 크기의 10% 안팎이다. --slim 을 주면 패널이 쓰는 계정만 남겨 파일 하나가 약 0.15 MB다."},
        "duration_expected_minutes_at_default_pause": round(n_req * 0.6 / 60.0, 0),
        "local_cache_files": {"edgar_cache": int(sum(1 for p in old_have.values() if p.parent.name == "edgar_cache")),
                              "wopt_edgar_cache": int(sum(1 for p in old_have.values() if p.parent.name == "wopt_edgar_cache")),
                              "new_cache": int(len(new_have))},
        "outputs": {"universe_file": "<data>/us_universe/fetch_universe_us.csv", "cached_list": "<data>/us_universe/ciks_cached.txt"},
    }
    (PL.EXP / "premise_us_fetch_plan.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=1))
    print(by.to_string(index=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
