#!/usr/bin/env python3
"""select_us_facts.py — 선별 지표 탐색(미국): SEC 회사 파일에서 **이자비용·차입금 계정만** 더 뽑는다. 네트워크 없음.

  python backtest/select_us_facts.py --src <기존 재무 캐시가 있는 exports 폴더(읽기 전용)> [--data <큰 자료 폴더>]

전제 검증의 작은 사실 표(us_panel/facts.parquet)에는 기존 패널이 쓰는 계정만 있어서 ROIC·이자보상배율·이익수익률을 만들 수 없다.
같은 회사 파일을 **하나씩** 읽고 바로 버리면서(premise_us_facts.py 와 같은 방식, 같은 폴더 순서) 아래 계정의 연간 양식 값만 모은다.
계정 목록은 12월 검증(sigcand_edgar_extract.TAGS)의 이자비용·차입금 부분 그대로다.

  · 폴더 순서: <src>/edgar_cache → <src>/wopt_edgar_cache → <data>/us_facts (앞의 것이 우선 — 전제 검증과 같다).
  · wopt_edgar_cache 의 파일은 기존 패널의 계정만 남긴 작은 파일이라 이 계정들이 없다 → 그 회사는 '알 수 없음'으로 표시한다(0으로 보지 않는다).
  · 단위는 USD 만. 시점 규칙(`filed <= 신호일`)은 읽는 쪽(select_fund_us.py)이 건다.
출력: <data>/us_select/facts_extra.parquet (cik, field, prio, start, end, val, filed, form, fp) · facts_extra_files.parquet (cik, folder)
      exports/select_us_facts_summary.json
"""
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import pandas as pd

import select_lib as SL

SL.block_network()

ANNUAL_FORMS = {"10-K", "10-K/A"}
# sigcand_edgar_extract.TAGS 의 해당 부분(필드 → 태그 우선순위)
XTAGS = {
    "interest_exp": ["InterestExpense", "InterestExpenseDebt", "InterestAndDebtExpense", "InterestExpenseNonoperating", "InterestPaidNet"],
    "debt_combined": ["DebtLongtermAndShorttermCombinedAmount"],
    "lt_debt_total": ["LongTermDebt"],
    "lt_debt_nc": ["LongTermDebtNoncurrent"],
    "lt_debt_cur": ["LongTermDebtCurrent"],
    "debt_cur": ["DebtCurrent"],
    "st_borrow": ["ShortTermBorrowings"],
    "lt_debt_lease": ["LongTermDebtAndCapitalLeaseObligations"],
    "lt_debt_lease_cur": ["LongTermDebtAndCapitalLeaseObligationsCurrent"],
    "notes_lt": ["LongTermNotesPayable", "NotesPayable"],
    "notes_cur": ["NotesPayableCurrent"],
    "conv_notes": ["ConvertibleNotesPayable", "ConvertibleDebtNoncurrent", "ConvertibleNotesPayableCurrent"],
    "loc": ["LineOfCredit", "LongTermLineOfCredit", "LinesOfCreditCurrent"],
}
TAG2 = {t: (f, i) for f, tags in XTAGS.items() for i, t in enumerate(tags)}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=None)
    ap.add_argument("--src", required=True)
    args = ap.parse_args()
    data = SL.data_dir(args.data)
    PL = SL.lib("US")
    src = Path(args.src)
    tc = pd.read_parquet(data / "us_panel" / "ticker_cik.parquet")
    need = sorted({c for c in tc["cik"] if isinstance(c, str) and c})
    folders = [src / "edgar_cache", src / "wopt_edgar_cache", data / "us_facts"]
    have, _null = PL.cik_files(folders)
    rows, files = [], []
    t0 = time.time()
    for i, cik in enumerate(need, 1):
        fp = have.get(cik)
        if fp is None:
            continue
        files.append((cik, fp.parent.name))
        if fp.parent.name == "wopt_edgar_cache":      # 작은 파일: 이 계정들이 애초에 없다
            continue
        try:
            cf = json.loads(fp.read_bytes())
        except Exception:  # noqa: BLE001
            continue
        g = ((cf.get("facts") or {}).get("us-gaap") or {}) if isinstance(cf, dict) else {}
        for tag, (field, prio) in TAG2.items():
            node = g.get(tag)
            if not node:
                continue
            for f in (node.get("units") or {}).get("USD", []):
                if f.get("form") not in ANNUAL_FORMS:
                    continue
                end, val, filed = f.get("end"), f.get("val"), f.get("filed")
                if not end or val is None or not filed:
                    continue
                rows.append((cik, field, prio, f.get("start"), end, float(val), filed, f.get("form"), f.get("fp")))
        del cf
        if i % 500 == 0:
            print(f"  {i}/{len(need)} 회사 · 값 {len(rows):,} · {time.time() - t0:.0f}s", flush=True)
    out = SL.sel_dir(data, "US")
    F = pd.DataFrame(rows, columns=["cik", "field", "prio", "start", "end", "val", "filed", "form", "fp"])
    F.to_parquet(out / "facts_extra.parquet", index=False)
    P = pd.DataFrame(files, columns=["cik", "folder"])
    P.to_parquet(out / "facts_extra_files.parquet", index=False)
    summary = {"companies_needed": len(need), "company_files": int(len(P)), "files_by_folder": {str(k): int(v) for k, v in P["folder"].value_counts().items()},
               "fact_rows": int(len(F)), "companies_with_any_extra_fact": int(F["cik"].nunique()),
               "companies_with_interest": int(F.loc[F["field"] == "interest_exp", "cik"].nunique()),
               "companies_with_any_debt_tag": int(F.loc[F["field"] != "interest_exp", "cik"].nunique()),
               "rows_by_field": {str(k): int(v) for k, v in F["field"].value_counts().items()}}
    (SL.EXP / "select_us_facts_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=1), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
