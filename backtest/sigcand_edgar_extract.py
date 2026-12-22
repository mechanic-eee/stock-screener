#!/usr/bin/env python3
"""sigcand — SEC companyfacts 캐시에서 후보 지표용 계정만 뽑아 긴 테이블(parquet)로 저장.

네트워크를 쓰지 않는다(읽기 전용: exports/edgar_cache/CIK*.json — 공유 캐시는 건드리지 않음).
`_cik_map.json`도 직접 읽는다(edgar_pit.load_cik_map()은 30일이 지나면 SEC에서 다시 받아
공유 캐시 파일을 덮어쓰므로 호출하지 않는다).

출력: exports/sigcand_edgar_facts.parquet
    cik, tag, unit, start, end, val, filed, form, fp, accn
  - us-gaap 계정(아래 TAGS) + dei(EntityCommonStockSharesOutstanding, EntityPublicFloat)
  - form ∈ {10-K, 10-K/A, 10-Q, 10-Q/A, 20-F, 20-F/A, 40-F, 40-F/A}, end ≥ 2012-01-01

PIT 규칙은 소비 측(sigcand_fund_us.py)에서 `filed <= T`로 적용한다. 여기서는 필터링 없이 전부 보존.

Usage: python backtest/sigcand_edgar_extract.py
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
CACHE = ROOT / "exports" / "edgar_cache"
OUT = ROOT / "exports" / "sigcand_edgar_facts.parquet"

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

# field -> us-gaap 태그 후보(우선순위 순). 소비 측에서 (field, end)별로 첫 가용 태그를 쓴다.
TAGS: dict[str, list[str]] = {
    # ---- flow (연간 = 350~380일 기간) ----
    "revenue": ["RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues", "SalesRevenueNet",
                "RevenueFromContractWithCustomerIncludingAssessedTax", "SalesRevenueGoodsNet",
                "RevenuesNetOfInterestExpense"],
    "cogs": ["CostOfGoodsAndServicesSold", "CostOfRevenue", "CostOfGoodsSold"],
    "gross_profit": ["GrossProfit"],
    "op_income": ["OperatingIncomeLoss"],
    "pretax": ["IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
               "IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments"],
    "net_income": ["NetIncomeLoss", "ProfitLoss", "NetIncomeLossAvailableToCommonStockholdersBasic"],
    "interest_exp": ["InterestExpense", "InterestExpenseDebt", "InterestAndDebtExpense",
                     "InterestExpenseNonoperating", "InterestPaidNet"],
    "tax": ["IncomeTaxExpenseBenefit"],
    "da": ["DepreciationDepletionAndAmortization", "DepreciationAndAmortization",
           "DepreciationAmortizationAndAccretionNet", "Depreciation"],
    "rd": ["ResearchAndDevelopmentExpense", "ResearchAndDevelopmentExpenseExcludingAcquiredInProcessCost"],
    "cfo": ["NetCashProvidedByUsedInOperatingActivities",
            "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations"],
    "capex": ["PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsToAcquireProductiveAssets"],
    "dividends": ["PaymentsOfDividends", "PaymentsOfDividendsCommonStock", "PaymentsOfOrdinaryDividends"],
    "buyback": ["PaymentsForRepurchaseOfCommonStock"],
    "issuance": ["ProceedsFromIssuanceOfCommonStock", "ProceedsFromIssuanceOrSaleOfEquity"],
    "wavg_shares": ["WeightedAverageNumberOfSharesOutstandingBasic",
                    "WeightedAverageNumberOfDilutedSharesOutstanding"],
    # ---- instant ----
    "total_assets": ["Assets"],
    "total_liab": ["Liabilities"],
    "equity": ["StockholdersEquity",
               "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"],
    "current_assets": ["AssetsCurrent"],
    "current_liab": ["LiabilitiesCurrent"],
    "retained": ["RetainedEarningsAccumulatedDeficit"],
    "cash": ["CashAndCashEquivalentsAtCarryingValue",
             "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents", "Cash"],
    "st_inv": ["ShortTermInvestments", "MarketableSecuritiesCurrent",
               "AvailableForSaleSecuritiesDebtSecuritiesCurrent", "AvailableForSaleSecuritiesCurrent"],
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
    "shares_bs": ["CommonStockSharesOutstanding", "CommonStockSharesIssued"],
    "goodwill": ["Goodwill"],
    "intangibles": ["IntangibleAssetsNetExcludingGoodwill"],
}
DEI = ["EntityCommonStockSharesOutstanding", "EntityPublicFloat"]
FORMS = {"10-K", "10-K/A", "10-Q", "10-Q/A", "20-F", "20-F/A", "40-F", "40-F/A"}
MIN_END = "2012-01-01"


def main() -> int:
    files = sorted(CACHE.glob("CIK*.json"))
    want = {t for tags in TAGS.values() for t in tags}
    recs: list[tuple] = []
    n_null = n_ok = 0
    t0 = time.time()
    for i, fp in enumerate(files, 1):
        try:
            cf = json.loads(fp.read_text(encoding="utf-8"))
        except Exception:
            cf = None
        if not cf:
            n_null += 1
            continue
        n_ok += 1
        cik = fp.stem[3:]
        facts = cf.get("facts", {})
        for ns, names in (("us-gaap", want), ("dei", set(DEI))):
            g = facts.get(ns, {})
            for tag in names:
                node = g.get(tag)
                if not node:
                    continue
                for unit, arr in node.get("units", {}).items():
                    for f in arr:
                        form = f.get("form")
                        if form not in FORMS:
                            continue
                        end = f.get("end")
                        val = f.get("val")
                        filed = f.get("filed")
                        if not end or val is None or not filed or end < MIN_END:
                            continue
                        recs.append((cik, tag, unit, f.get("start"), end, float(val), filed, form,
                                     f.get("fp"), f.get("accn")))
        if i % 200 == 0:
            print(f"  {i}/{len(files)} files, {len(recs):,} facts, {time.time() - t0:.0f}s", flush=True)
    df = pd.DataFrame(recs, columns=["cik", "tag", "unit", "start", "end", "val", "filed", "form", "fp", "accn"])
    for c in ("tag", "unit", "form", "fp"):
        df[c] = df[c].astype("category")
    df.to_parquet(OUT, index=False)
    print(f"done: files {len(files)} (ok {n_ok}, null {n_null}) -> {len(df):,} facts, "
          f"{df['cik'].nunique()} CIKs -> {OUT}  ({time.time() - t0:.0f}s)", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
