#!/usr/bin/env python3
"""premise_us_fund.py — 전제 검증(미국): 시점 고정 재무 신호. 회사마다 "새 연간 보고서가 공시된 날"(epoch)별로 한 줄. 네트워크 없음.

  python backtest/premise_us_fund.py --data <큰 자료 폴더>

기존 미국 패널(tmsim_panel.py → wopt_oos_panel.EdgarSource → 시점 규칙 → screener.fundamentals._signals_from_rows → 운영 필터)과
**같은 정의**를 작은 사실 표(premise_us_facts.py) 위에서 다시 만든 것이다. 기존 패널의 시점 규칙을 담은 파일은 이 환경에서 열 수 없어서
(보호돼 있다), 12-22 검증이 그 규칙을 옮겨 적고 저장 점수와 99.7 ~ 100% 일치를 확인한 에뮬레이션(sigcand_us_fundfix.py 의 'old')을 따랐다.
같은 결과가 나오는지는 기존 패널의 저장값과 행마다 대조한다(premise_us_verify_fund.py).

규칙
  · 연간 값 = 양식 10-K·10-K/A 이고 fp = FY 인 값. 흐름 계정(매출·원가·이익·현금흐름)은 기간이 350 ~ 380일인 것만.
  · 시점: 신호일 T 에 `filed <= T` 인 값만. 같은 기준일(end)의 값이 여럿이면 가장 늦게 공시된 것.
  · 계정마다 **회사 단위로 첫 태그 하나**(그 회사 파일에 있는 태그 가운데 목록의 앞쪽)만 쓴다(기존 방식 그대로 — 12-22 문서가 적은 한계 포함).
  · 기준일은 총자산(없으면 순이익)이 있는 날짜의 최근 3개. 회계연도는 기준일의 연도로 묶는다(`fy` 필드는 공시의 회계연도라 쓰지 않는다).
  · 부채 = 총자산 − 자본. 매출총이익이 없으면 매출 − 매출원가.
  · **낡음 상한이 없다**(기존과 같다). 대신 기준일이 신호일보다 18개월(548일) 넘게 앞선 행은 패널에서 `fund_stale` 로 표시한다.

출력: <data>/us_panel/fund_epochs.parquet — cik, epoch(공시일), end_latest(가장 최근 기준일), fund_period, raw_*, _score_*, _val_*, _pass_*
      exports/premise_us_fund_summary.json
"""
from __future__ import annotations

import argparse
import json
import time
from datetime import date

import numpy as np
import pandas as pd

import premise_us_lib as PL

FKEYS = ["fundamental", "altman_z", "piotroski", "gross_profit", "accruals", "share_issuance"]
RAW_FIELDS = ["revenue_yoy", "op_margin", "debt_to_equity", "f_score", "altman_z", "accrual_ratio", "gross_profitability",
              "share_change_yoy"]
FLOW_TAGS = {t for f in PL.SEC_FLOW for t in PL.SEC_TAGS[f]}


def build_index(F: pd.DataFrame) -> dict:
    """cik → tag → end → [(filed, val)] (10-K·10-K/A, fp=FY; 흐름은 350 ~ 380일)."""
    ann = F[F["form"].isin(["10-K", "10-K/A"]) & (F["fp"] == "FY")]
    idx: dict = {}
    for r in ann.itertuples(index=False):
        if r.tag in FLOW_TAGS:
            if not r.start:
                continue
            try:
                dur = (date.fromisoformat(r.end[:10]) - date.fromisoformat(r.start[:10])).days
            except (ValueError, TypeError):
                continue
            if not (350 <= dur <= 380):
                continue
        idx.setdefault(r.cik, {}).setdefault(r.tag, {}).setdefault(r.end, []).append((r.filed, r.val))
    return idx


def by_end(ci: dict, tag: str | None, T: str) -> dict:
    out = {}
    if not tag:
        return out
    for e, lst in ci.get(tag, {}).items():
        best = None
        for fl, v in lst:
            if fl <= T and (best is None or fl > best[0]):
                best = (fl, v)
        if best is not None:
            out[e] = best[1]
    return out


def pit_rows(ci: dict, pres: set, T: str, tags: dict | None = None) -> tuple[list[dict], str | None]:
    """(운영 함수에 넣는 기간 행들, 가장 최근 기준일)."""
    tags = tags or PL.SEC_TAGS
    series: dict = {}
    for fld, tg_list in tags.items():
        tg = next((t for t in tg_list if t in pres), None)
        if fld == "shares" and tg is None:
            tg = PL.SEC_DEI_SHARES
        series[fld] = by_end(ci, tg, T)
    ends = sorted(series["total_assets"].keys(), reverse=True) or sorted(series["net_income"].keys(), reverse=True)
    rows = []
    for end in ends[:3]:
        g = lambda fld: series[fld].get(end)      # noqa: E731
        rev, gp = g("revenue"), g("gross_profit")
        if gp is None and rev is not None and g("cogs") is not None:
            gp = rev - g("cogs")
        ta, eq = g("total_assets"), g("total_equity")
        rows.append({"period": f"{int(end[:4])}-12-31", "revenue": rev, "op_income": g("op_income"), "net_income": g("net_income"),
                     "total_debt": (ta - eq) if (ta is not None and eq is not None) else None, "total_equity": eq, "shares": g("shares"),
                     "op_cash_flow": g("op_cash_flow"), "gross_profit": gp, "current_assets": g("current_assets"),
                     "current_liabilities": g("current_liabilities"), "total_assets": ta, "retained_earnings": g("retained_earnings")})
    return rows, (ends[0] if ends else None)


class Scorer:
    """운영 함수 그대로: _signals_from_rows(market="KR" — 연간 값을 그대로 쓰는 경로, 기존 패널과 같다) → 운영 필터."""

    def __init__(self):
        from screener import fundamentals as fund
        from screener.filters import base as fbase
        from screener.models import TickerData

        fbase.load_all()
        self.fund, self.fbase, self.TickerData = fund, fbase, TickerData
        self.empty = pd.DataFrame({"open": [], "high": [], "low": [], "close": [], "volume": []})

    def score(self, rows: list[dict]) -> dict:
        fb = self.fund._signals_from_rows(rows, market="KR") if rows else None
        if fb is None:
            return {"fund_available": False}
        data = self.TickerData(ticker="X", market="US", name="X", prices=self.empty)
        data.fundamentals = fb
        rec = {"fund_available": bool(fb.available), "fund_period": fb.period,
               "capital_impairment": bool(fb.capital_impairment) if fb.available else False}
        for f in RAW_FIELDS:
            v = getattr(fb, f, None)
            rec[f"raw_{f}"] = float(v) if v is not None else np.nan
        for k in FKEYS:
            o = self.fbase.get(k).apply(data)
            rec[f"_score_{k}"] = float(o.score) if o.available else np.nan
            rec[f"_val_{k}"] = float(o.value) if (o.available and o.value is not None) else np.nan
            rec[f"_pass_{k}"] = bool(o.passed)
        return rec


def load_index(data, tags: dict | None = None) -> tuple[dict, dict]:
    F = pd.read_parquet(data / "us_panel" / "facts.parquet")
    for c in ("tag", "form", "fp"):
        F[c] = F[c].astype(str)
    idx = build_index(F)
    del F
    P = pd.read_parquet(data / "us_panel" / "facts_present.parquet")
    present: dict = {}
    for cik, tag in zip(P["cik"], P["tag"]):
        present.setdefault(cik, set()).add(tag)
    return idx, present


def epochs_of(ci: dict, last: str) -> list[str]:
    fl = {f for tag in ci.values() for lst in tag.values() for f, _ in lst}
    return sorted(f for f in fl if f <= last)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=None)
    args = ap.parse_args()
    data = PL.data_dir(args.data)
    idx, present = load_index(data)
    sc = Scorer()
    last = max(T for ln in PL.LINES for T in PL.signal_dates(ln)).strftime("%Y-%m-%d")
    recs, t0 = [], time.time()
    for i, (cik, ci) in enumerate(sorted(idx.items()), 1):
        prev_key = None
        for E in epochs_of(ci, last):
            rows, end_latest = pit_rows(ci, present.get(cik, set()), E)
            if not rows:
                continue
            key = json.dumps(rows, sort_keys=True)
            if key == prev_key:
                continue
            prev_key = key
            rec = {"cik": cik, "epoch": E, "end_latest": end_latest, "n_rows": len(rows)}
            rec.update(sc.score(rows))
            recs.append(rec)
        if i % 500 == 0:
            print(f"  {i}/{len(idx)} 회사 · {len(recs)}줄 · {time.time() - t0:.0f}s", flush=True)
    out = pd.DataFrame(recs)
    out["fund_period"] = out["fund_period"].astype(object).where(out["fund_period"].notna(), None)
    out.to_parquet(data / "us_panel" / "fund_epochs.parquet", index=False)
    f4 = out[[f"_score_{k}" for k in ("fundamental", "altman_z", "piotroski", "gross_profit")]].notna().all(axis=1)
    summary = {"companies_with_10K_index": int(len(idx)), "epochs": int(len(out)), "companies_with_epochs": int(out["cik"].nunique()),
               "epochs_all_four_signals": int(f4.sum()), "companies_ever_all_four": int(out.loc[f4, "cik"].nunique()),
               "signal_coverage_of_epochs": {k: round(float(out[f"_score_{k}"].notna().mean()), 4) for k in FKEYS}}
    (PL.EXP / "premise_us_fund_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=1), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
