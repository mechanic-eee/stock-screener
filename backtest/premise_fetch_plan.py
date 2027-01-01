#!/usr/bin/env python3
"""premise_fetch_plan.py — 전제 검증 2부 준비: 한국 전 종목 재무 패널을 만들려면 **어떤 (회사, 회계연도)를 더 받아야 하는가.**

네트워크 없음. 키·자격증명을 읽지 않는다. 로컬 재무 캐시는 **파일 이름과 크기만** 본다(읽기 전용).

  python backtest/premise_fetch_plan.py --data <큰 자료 폴더> --src <기존 재무 캐시가 있는 exports 폴더(읽기 전용)>
         [--new-cache <새로 받은 캐시 폴더>]   # 이미 일부 받았다면 그만큼 뺀다

무엇이 필요한가
  · 신호일(월말·8·15·22일, 2022-06-30 ~ 2026-11-30)에 **운영 유동성 하한을 넘는 보통주**의 (Y, Y−1) 사업보고서.
    Y = 그 신호일에 공개돼 있던 회계연도(다음 해 4월 1일부터 — backtest/dart_pit.fiscal_year_asof 와 같은 규칙).
    하한: 이력 252봉 이상 · 신호 봉이 7일 안 · 종가 ≥ 1,000원 · 20봉 중앙 거래대금 ≥ 5억 원(기존 패널과 같다).
    하한을 한 번도 넘지 못한 종목은 후보가 될 수 없으므로 받지 않는다.
  · 주식수(시점 고정 시가총액·규모 통제용): 같은 종목의 회계연도 Y(우선), 그리고 Y−1(주식수 증감용, 맨 뒤).

우선순위: ① 재무제표(2020 ~ 2025 회계연도) — 패널에 가장 자주 나오는 종목부터, 종목 하나의 연도를 모두 받은 뒤 다음 종목
          ② 주식수(Y)  ③ 주식수(Y−1만 필요한 연도)
  요청 수: 재무제표는 (회사, 연도)마다 1번(연결재무제표가 있을 때) 또는 2번(없어서 별도재무제표를 다시 물을 때).
           주식수는 (회사, 연도)마다 1번.

출력(큰 자료 폴더): <data>/universe/fetch_universe.csv  — premise_fetch_dart.py --universe 에 그대로 넣는다
                    <data>/universe/dart_corp_map.json  — 종목코드 → 회사 고유번호(저장소 data/dart_corp_map.json 의 사본)
출력(저장소):       exports/premise_fetch_plan.json · exports/premise_fetch_plan_by_year.csv
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
from pathlib import Path

import numpy as np
import pandas as pd

import premise_lib as PL

FLOOR_TURN, FLOOR_PRICE = 500_000_000.0, 1000.0       # screener.engine.LIQUIDITY_FLOORS["KR"]
FS_YEARS = range(2020, 2026)


def cached_years(folders: list[Path]) -> tuple[set, set]:
    """(자료가 있는 (회사, 연도), 빈 답으로 적혀 있는 (회사, 연도)). 파일 이름과 크기만 본다."""
    have, empty = set(), set()
    for d in folders:
        if d is None or not d.exists():
            continue
        for p in d.iterdir():
            m = re.fullmatch(r"(\d{8})_(\d{4})\.json", p.name)
            if not m:
                continue
            k = (m.group(1), int(m.group(2)))
            (have if p.stat().st_size > 4 else empty).add(k)
    return have, empty - have


def eligible(dates: np.ndarray, close: np.ndarray, vol: np.ndarray, rd: np.ndarray, fy: np.ndarray) -> tuple[dict, int]:
    """신호일마다 유동성 하한을 넘는지 보고 {회계연도 Y: 그 해를 Y로 쓰는 신호일 수}를 돌려준다."""
    n = len(close)
    if n <= PL.MIN_HISTORY:
        return {}, 0
    tv = pd.Series(close * vol).replace([np.inf, -np.inf], np.nan)
    med = tv.rolling(20, min_periods=1).median().to_numpy()
    pos = np.searchsorted(dates, rd, side="right") - 1
    ok = pos >= PL.MIN_HISTORY
    p = np.clip(pos, 0, n - 1)
    stale = (rd - dates[p]) / np.timedelta64(1, "D")
    ok &= (stale <= PL.STALE_DAYS) & (close[p] >= FLOOR_PRICE) & (med[p] >= FLOOR_TURN)
    out: dict[int, int] = {}
    for y in fy[ok]:
        out[int(y)] = out.get(int(y), 0) + 1
    return out, int(ok.sum())


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=None)
    ap.add_argument("--src", required=True, help="기존 재무 캐시(dart_cache, wopt_dart_cache)가 있는 exports 폴더 — 읽기 전용")
    ap.add_argument("--new-cache", default=None, help="premise_fetch_dart.py 로 이미 받은 캐시 폴더(있으면 그만큼 뺀다)")
    args = ap.parse_args()
    data = PL.data_dir(args.data)
    src = Path(args.src)
    uni = PL.load_universe(data)
    uni = uni[uni["share_type"] == "common"].reset_index(drop=True)
    cmap = json.loads((PL.ROOT / "data" / "dart_corp_map.json").read_text(encoding="utf-8"))
    shutil.copyfile(PL.ROOT / "data" / "dart_corp_map.json", data / "universe" / "dart_corp_map.json")
    new = Path(args.new_cache) if args.new_cache else None
    have, empty = cached_years([src / "dart_cache", src / "wopt_dart_cache", new])
    sh_have, sh_empty = cached_years([new / "shares"] if new else [])

    rd_list = sorted({T for line in PL.LINES for T in PL.signal_dates(line)})
    rd = np.array(rd_list, dtype="datetime64[ns]")
    fy = np.array([PL.fy_asof(T) for T in rd_list])
    old_deli = pd.read_parquet(PL.EXP / "prices_kr_delisted.parquet", columns=["ticker", "date", "adj_close", "volume"])
    old_deli["date"] = pd.to_datetime(old_deli["date"])
    deli_by = {t: g for t, g in old_deli.groupby("ticker", sort=False)}

    rows = []
    n_nofile = n_nobars = 0
    for r in uni.itertuples():
        t = r.ticker
        fp = data / "kr_ohlc" / f"{t}.parquet"
        raw = pd.read_parquet(fp) if fp.exists() else None
        assumed = False
        if raw is not None and len(raw):
            g = raw[np.isfinite(raw["close"]) & (raw["close"] > 0)].drop_duplicates("date").sort_values("date")
            d, c, v = pd.to_datetime(g["date"]).to_numpy(dtype="datetime64[ns]"), g["close"].to_numpy(float), g["volume"].fillna(0).to_numpy(float)
        elif t in deli_by:
            g = deli_by[t]
            g = g[np.isfinite(g["adj_close"]) & (g["adj_close"] > 0)].drop_duplicates("date").sort_values("date")
            d, c, v = g["date"].to_numpy(dtype="datetime64[ns]"), g["adj_close"].to_numpy(float), g["volume"].fillna(0).to_numpy(float)
        elif raw is None:
            n_nofile += 1
            assumed = True                      # 시세를 아직 받지 못한 종목: 전 기간이 필요하다고 본다
            d = c = v = None
        else:
            n_nobars += 1
            continue
        if assumed:
            by_y, n_dates = {int(y): int((fy == y).sum()) for y in sorted(set(fy))}, len(rd_list)
        else:
            by_y, n_dates = eligible(d, c, v, rd, fy)
        if not by_y:
            continue
        need_y = sorted(by_y)                                   # 신호일이 Y로 쓰는 회계연도
        need_fs = sorted({y for Y in need_y for y in (Y, Y - 1)})
        rows.append({"ticker": t, "status": r.status, "corp_code": cmap.get(t), "n_dates": n_dates, "assumed_no_prices": assumed,
                     "need_fs": need_fs, "need_sh": need_y, "need_sh_prev": sorted(set(need_fs) - set(need_y)), "rows_by_y": by_y})
    plan = pd.DataFrame(rows).sort_values(["n_dates", "ticker"], ascending=[False, True]).reset_index(drop=True)
    nocorp = plan[plan["corp_code"].isna()]
    pl = plan[plan["corp_code"].notna()].copy()

    def miss(years, corp, hv, em):
        return [y for y in years if (corp, y) not in hv and (corp, y) not in em]

    pl["fs_years"] = [miss(ys, c, have, empty) for ys, c in zip(pl["need_fs"], pl["corp_code"])]
    pl["share_years"] = [miss(ys, c, sh_have, sh_empty) for ys, c in zip(pl["need_sh"], pl["corp_code"])]
    pl["share_years_prev"] = [miss(ys, c, sh_have, sh_empty) for ys, c in zip(pl["need_sh_prev"], pl["corp_code"])]
    pl.insert(0, "priority", np.arange(1, len(pl) + 1))
    out = pl[["priority", "ticker", "corp_code", "status", "n_dates"]].copy()
    for c in ("fs_years", "share_years", "share_years_prev"):
        out[c] = [" ".join(str(y) for y in ys) for ys in pl[c]]
    out.to_csv(data / "universe" / "fetch_universe.csv", index=False, encoding="utf-8")

    need_all = [(c, y) for ys, c in zip(pl["need_fs"], pl["corp_code"]) for y in ys]
    fs_missing = [(c, y) for ys, c in zip(pl["fs_years"], pl["corp_code"]) for y in ys]
    by_year = []
    for y in sorted({y for _, y in need_all}):
        nn = sum(1 for _, yy in need_all if yy == y)
        hv = sum(1 for c, yy in need_all if yy == y and (c, yy) in have)
        em = sum(1 for c, yy in need_all if yy == y and (c, yy) in empty)
        ms = sum(1 for _, yy in fs_missing if yy == y)
        by_year.append({"fiscal_year": y, "needed": nn, "cached": hv, "cached_empty": em, "missing": ms,
                        "shares_needed": int(sum(1 for ys in pl["share_years"] for yy in ys if yy == y)),
                        "shares_prev_only": int(sum(1 for ys in pl["share_years_prev"] for yy in ys if yy == y))})
    by = pd.DataFrame(by_year)
    by.to_csv(PL.EXP / "premise_fetch_plan_by_year.csv", index=False)
    n_fs, n_sh, n_sh2 = len(fs_missing), int(by["shares_needed"].sum()), int(by["shares_prev_only"].sum())
    # 패널 행(신호일 × 종목) 기준: 지금 캐시로 (Y, Y−1)이 모두 있는 행의 비율
    tot_rows = cov_rows = 0
    for rby, c in zip(plan["rows_by_y"], plan["corp_code"]):
        for Y, n in rby.items():
            tot_rows += n
            if c is not None and (c, Y) in have and (c, Y - 1) in have:
                cov_rows += n
    summary = {
        "universe_common": int(len(uni)), "tickers_no_price_file_yet": n_nofile, "tickers_no_bars": n_nobars,
        "tickers_ever_above_liquidity_floor": int(len(plan)), "of_which_delisted": int((plan["status"] == "delisted").sum()),
        "tickers_without_corp_code": int(len(nocorp)), "tickers_without_corp_code_delisted": int((nocorp["status"] == "delisted").sum()),
        "panel_rows_all_lines": int(tot_rows), "panel_rows_with_both_reports_cached_now": int(cov_rows),
        "panel_rows_cached_share": round(cov_rows / tot_rows, 4) if tot_rows else None,
        "signal_dates": len(rd_list), "fiscal_years": [int(min(FS_YEARS)), int(max(FS_YEARS))],
        "company_years_needed": int(len(need_all)), "company_years_cached": int(sum(1 for k in need_all if k in have)),
        "company_years_cached_empty": int(sum(1 for k in need_all if k in empty)),
        "fs_company_years_to_fetch": n_fs, "fs_tickers_to_fetch": int(sum(1 for ys in pl["fs_years"] if ys)),
        "fs_requests_min": n_fs, "fs_requests_max": 2 * n_fs,
        "share_company_years_to_fetch": n_sh, "share_prev_company_years_to_fetch": n_sh2,
        "requests_total_min": n_fs + n_sh + n_sh2, "requests_total_max": 2 * n_fs + n_sh + n_sh2,
        "priority_order": ["재무제표(종목별로 필요한 연도 전부, 패널에 자주 나오는 종목부터)", "주식수 Y", "주식수 Y−1"],
        "outputs": {"universe_file": "<data>/universe/fetch_universe.csv", "corp_map": "<data>/universe/dart_corp_map.json"},
    }
    (PL.EXP / "premise_fetch_plan.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=1))
    print(by.to_string(index=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
