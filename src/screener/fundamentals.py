"""Quarterly fundamentals: fetch + cache + derived signals (PRD §5.4.3).

US via yfinance (no key). KR via DART OpenAPI (needs ``DART_API_KEY``); without
the key, KR returns an *unavailable* bundle so the ticker is scored neutral
(50) and never excluded — matching the PRD's fail-soft rule for missing data.

Period rows are normalized to a common shape across markets:
    {period: 'YYYY-MM-DD', revenue, op_income, net_income, total_debt, total_equity}
ordered most-recent first. `_signals_from_rows` then derives the bundle the same
way for both markets — the year-over-year comparison row is found by *date
distance* (~365 days), not a fixed index, so it tolerates missing quarters and
KR's single prior-year figure alike.

Results cache to the `fundamentals` SQLite table and refresh quarterly.
"""
from __future__ import annotations

import io
import logging
import os
import re
import time
import zipfile
import zlib
from datetime import date, datetime, timezone, timedelta
from typing import Optional

import pandas as pd

from .data import db as db_mod
from .models import FundamentalsBundle

log = logging.getLogger(__name__)


def _redact(e: object) -> str:
    """Exception text with the DART key masked.

    requests errors embed the full URL (incl. ``crtfc_key=<KEY>``), and Actions
    logs on this public repo are world-readable — never log an exception from a
    DART call without passing it through here.
    """
    s = str(e)
    key = os.getenv("DART_API_KEY", "").strip()
    return s.replace(key, "***") if key else s


REFRESH_DAYS = 80          # financials change at most quarterly
# A >=35% fall in the share count within a year is a reverse split or a data error in this
# universe (0.33% of observations, docs/signal-candidates-2026-12-22.md §4) — treating it as
# a buyback gave it the top share_issuance score.
SHARE_DROP_SUSPECT = -0.35
_YOY_TOLERANCE_DAYS = 60   # how far from "exactly 1 year ago" a YoY match may be
# Rows cached before this date predate the extended-fundamentals columns
# (op_cash_flow / total_assets / Altman / Piotroski inputs / audit signals), so
# their derived signals come back empty. Treat them as stale and refetch once,
# so the new filters actually populate instead of waiting out the 80-day cache.
# 2026-09-05: bumped again — rows fetched before this date came from a KR
# report-candidate list that never asked for the current year's 반기/3분기
# report, so every KR row sat on 1Q data into September (시스템-평가 2026-09-05 P0-1).
_SCHEMA_CUTOFF = "2026-09-05T11:00:00"  # UTC ISO, compared as string against fetched_at
# A cached bundle whose latest period is older than what the market's filing
# calendar says must exist by now is re-fetched once this many days after the
# last fetch (cheap retry cadence for late filers / off-cycle fiscal years).
PERIOD_STALE_RECHECK_DAYS = 7

# Rows fetched before the 2026-12 lines (interest, cash, borrowings, currency) carry no
# `lines_at` stamp. Each such ticker is re-asked once, a third of the tickers per day, so the
# first nightly run after the deploy is not a full refetch. A line the company does not report
# stays NULL on a stamped row and is never asked for again; a failed attempt keeps the cached
# rows and comes up again on the ticker's next day.
LINES_SPREAD_DAYS = 3

# Filing deadlines: KR quarterly/half-year reports are due 45 days after period
# end, the annual report 90 days; US 10-Q ~40-45 days, 10-K 60-90 days. One
# conservative lag per market so 'expected' is never ahead of reality.
_FILING_LAG_DAYS = {"KR": {"Q": 45, "FY": 90}, "US": {"Q": 45, "FY": 90}}


def _quarter_ends(year: int) -> list[date]:
    return [date(year, 3, 31), date(year, 6, 30), date(year, 9, 30), date(year, 12, 31)]


def expected_latest_period(market: str, today: Optional[date] = None) -> date:
    """Latest calendar quarter-end whose report *must* have been filed by `today`.

    Off-cycle fiscal years (US 01-31 etc.) may legitimately lag this by one
    quarter — callers use it as a staleness *hint* (re-check cadence), not a gate.
    """
    today = today or date.today()
    lag = _FILING_LAG_DAYS.get(market, _FILING_LAG_DAYS["US"])
    best = date(today.year - 2, 12, 31)
    for y in (today.year - 1, today.year):
        for qe in _quarter_ends(y):
            days = lag["FY"] if qe.month == 12 else lag["Q"]
            if qe + timedelta(days=days) <= today and qe > best:
                best = qe
    return best


def _period_stale(latest_period, market: str, today: Optional[date] = None) -> bool:
    """True when the cached latest period predates the expected latest period."""
    d = _to_date(latest_period)
    if d is None:
        return True
    return d < expected_latest_period(market, today)


def _kr_report_candidates(today: Optional[date] = None) -> list[tuple[int, str]]:
    """DART (year, reprt_code) to try, newest-first, skipping reports whose period
    hasn't ended yet (each entry is one API call when absent).

    Pre-2026-09 the list only tried the current year's 1Q (11013) and then fell
    back to *last* year, so from mid-August every KR name scored on March data.
    """
    today = today or date.today()
    ty = today.year
    order = [(ty, "11014"), (ty, "11012"), (ty, "11013"), (ty - 1, "11011"),
             (ty - 1, "11014"), (ty - 1, "11012"), (ty - 1, "11013"), (ty - 2, "11011")]
    out = []
    for yr, rc in order:
        mm, dd = _REPRT_MONTH_DAY[rc].split("-")
        if date(yr, int(mm), int(dd)) < today:
            out.append((yr, rc))
    return out

# Per-process cache of precomputed derived bundles, keyed by ticker. The hosted
# app has neither a DART key nor the SQLite cache (screener.db isn't published),
# so the daily scan bakes the derived FundamentalsBundle into a sidecar and the
# app primes them here — get_fundamentals() then returns it without any fetch.
_primed: dict[str, FundamentalsBundle] = {}

# 오프라인 모드: True면 get_fundamentals가 네트워크를 절대 치지 않는다(프라임 사이드카와
# 로컬 DB 캐시만; 없으면 available=False). 매일 도는 감시 스크립트(review/monitor)가
# 랭킹을 조회할 때 사이드카에 없는 수백 종목을 라이브로 재조회해 실행이 5분~4시간까지
# 늘어난 사고(2026-09-08)의 차단막. 주간 깔때기·스캔은 끄고 쓴다.
OFFLINE = False


def set_offline(flag: bool = True) -> None:
    global OFFLINE
    OFFLINE = bool(flag)


def prime(mapping: dict[str, FundamentalsBundle]) -> None:
    """Seed the per-process fundamentals cache from a precomputed source (snapshot)."""
    for ticker, fb in mapping.items():
        if fb is not None:
            _primed[str(ticker)] = fb


# --------------------------------------------------------------------------- #
# Derived-signal computation (market-agnostic)
# --------------------------------------------------------------------------- #
def _to_date(s: str) -> Optional[date]:
    try:
        return datetime.strptime(s[:10], "%Y-%m-%d").date()
    except (ValueError, TypeError):
        return None


def _yoy_row(rows: list[dict], cur_d: Optional[date]) -> Optional[dict]:
    """The row whose period is closest to ~1 year before cur_d (within tolerance).

    Used for the trend signals (Piotroski deltas, share issuance) — guards each
    field itself, so unlike the revenue-YoY finder it has no field requirement.
    """
    if cur_d is None:
        return None
    best, best_gap = None, 1e9
    for r in rows[1:]:
        d = _to_date(r.get("period"))
        if d is None:
            continue
        gap = abs((cur_d - d).days - 365)
        if gap < best_gap:
            best, best_gap = r, gap
    return best if best_gap <= _YOY_TOLERANCE_DAYS else None


_KR_YTD = ("revenue", "gross_profit", "op_income", "net_income")


def _annual(rows: list[dict], field: str, market: str, least: int = 1) -> Optional[float]:
    """Annual figure of a flow line (rows newest first). Both backtests scored annual reports, so
    every ratio with an annual threshold (Altman, gross profit / assets, accruals) goes through here.

    KR: year to date x 12 / months. In quarterly and half-year reports DART puts the 3-MONTH
    figure of an income line in `thstrm_amount` and the year to date in its own column (*_ytd
    here); cash flow lines are year to date. Rows cached before 2026-12 hold only the 3-month
    figure: x4, or x1 for an annual report. (Until 2026-12-23 that figure was scaled as if it were
    year to date, and KR gross profit / assets read a third of the truth from a Q3 report.)
    US: the quarters of the last 12 months, scaled up when some are missing. None when fewer than
    `least` quarters are there, or when the company reports half-years."""
    cur_d = _to_date(rows[0].get("period"))
    if cur_d is None:
        return None
    if market == "KR":
        v = rows[0].get(f"{field}_ytd" if field in _KR_YTD else field)
        if v is not None:
            return v * 12.0 / cur_d.month
        v = rows[0].get(field)
        return v if v is None or cur_d.month == 12 else v * 4.0
    dated = [(d, r) for r in rows if (d := _to_date(r.get("period")))]
    last = [(d, r) for d, r in dated if (cur_d - d).days < 350]
    if len(last) > 1 and min((a[0] - b[0]).days for a, b in zip(dated, dated[1:])) > 130:
        return None
    vals = [r[field] for _, r in last if r.get(field) is not None]
    return sum(vals) * 4.0 / len(vals) if len(vals) >= least else None


def _option_signals(rows: list[dict], prev: Optional[dict], market: str) -> dict:
    """Ratios behind the optional indicators (never part of the default score).

    One quarter alone is too little for them. Banks and insurers do not split assets into current
    and non-current; return on capital and interest cover mean something else for them, so those
    stay None."""
    cur = rows[0]
    out: dict = {}
    ebit, cfo = _annual(rows, "op_income", market, 2), _annual(rows, "op_cash_flow", market, 2)
    interest, ta = _annual(rows, "interest_expense", market, 2), cur.get("total_assets")
    equity, debt = cur.get("total_equity"), _borrowings(cur, market)
    if cur.get("current_assets") is not None and ebit is not None:
        if interest and interest > 0:
            out["interest_cover"] = ebit / interest
        if equity is not None and debt is not None and equity + debt > 0:
            out["roic"] = ebit / (equity + debt)
    if cfo is not None and ta and ta > 0:
        out["cfo_assets"] = cfo / ta
        if cfo < 0 and cur.get("cash") is not None:
            out["runway_months"] = cur["cash"] / (-cfo / 12.0)

    def margin(r):
        if r is None or r.get("op_income") is None or not r.get("revenue") or r["revenue"] <= 0:
            return None
        return r["op_income"] / r["revenue"]
    now, before = margin(cur), margin(prev)      # same quarter a year apart, both markets
    if now is not None and before is not None:
        out["op_margin_chg"] = now - before
    return out


def _borrowings(row: dict, market: str) -> Optional[float]:
    """Interest-bearing debt. KR `total_debt` is total liabilities, so it is no substitute."""
    if row.get("borrowings") is not None:
        return row["borrowings"]
    return row.get("total_debt") if market == "US" else None


def _signals_from_rows(rows: list[dict], market: str = "US") -> FundamentalsBundle:
    """Compute the PRD §5.4.3 signals from normalized period rows."""
    rows = [r for r in rows if r.get("period")]
    if not rows:
        return FundamentalsBundle(available=False)
    rows = sorted(rows, key=lambda r: r["period"], reverse=True)
    cur = rows[0]

    revenue = cur.get("revenue")
    op_income = cur.get("op_income")
    equity = cur.get("total_equity")
    debt = cur.get("total_debt")

    op_margin = (op_income / revenue) if (op_income is not None and revenue) else None
    debt_to_equity = (debt / equity) if (debt is not None and equity and equity > 0) else None
    capital_impairment = equity is not None and equity <= 0

    # revenue YoY: the row closest to ~1 year before `cur` (within tolerance)
    revenue_yoy = None
    cur_d = _to_date(cur["period"])
    if cur_d is not None and revenue:
        best, best_gap = None, 1e9
        for r in rows[1:]:
            d = _to_date(r["period"])
            if d is None or r.get("revenue") in (None, 0):
                continue
            gap = abs((cur_d - d).days - 365)
            if gap < best_gap:
                best, best_gap = r, gap
        if best is not None and best_gap <= _YOY_TOLERANCE_DAYS:
            prev_rev = best["revenue"]
            revenue_yoy = (revenue - prev_rev) / abs(prev_rev)

    # 4 consecutive quarters of losses — US-only by design. US (yfinance) gives
    # consecutive quarters so this fires; KR (DART) rows are the latest report and
    # its year-ago twin, so it stays inert for KR ON PURPOSE. Rationale
    # (score-validation-2026-06-27; the backtests ran without this gate in both markets):
    # KR distress is already covered by *solvency* signals that ARE validated/
    # factual — altman_z (bankruptcy distance, per-date IC t5.1), capital_impairment
    # (equity<=0), and DART audit_qualified / risk_event. Adding KR 4-quarter fetch
    # would cost ~8 extra DART calls/name + a serialization round-trip for a LETHAL
    # gate built on mere *unprofitability* — which over-excludes the very recovery
    # candidates this screen targets (a fallen name with loss quarters that is
    # solvent and turning around). So it is intentionally not implemented for KR.
    # Enforced in code (not just by row count): once the cache holds several KR
    # periods (1Q/FY/1Q/FY...) the length check alone would fire on rows that are
    # not consecutive quarters.
    if market == "US":
        ni_hist = [r.get("net_income") for r in rows[:4] if r.get("net_income") is not None]
        four_q_all_loss = len(ni_hist) >= 4 and all(x < 0 for x in ni_hist)
    else:
        four_q_all_loss = False

    # --- extra derived signals (all guard their own inputs; None when missing) ---
    ni = cur.get("net_income")
    cfo = cur.get("op_cash_flow")
    gp = cur.get("gross_profit")
    ta = cur.get("total_assets")
    ca = cur.get("current_assets")
    cl = cur.get("current_liabilities")
    re = cur.get("retained_earnings")
    shares = cur.get("shares")
    prev = _yoy_row(rows, cur_d)

    # annual flows over point-in-time assets, as in the backtests
    ni_ann, cfo_ann, gp_ann, ebit_ann = (
        _annual(rows, f, market) for f in ("net_income", "op_cash_flow", "gross_profit", "op_income"))
    accrual_ratio = ((ni_ann - cfo_ann) / ta) if (ni_ann is not None and cfo_ann is not None and ta and ta > 0) else None
    gross_profitability = (gp_ann / ta) if (gp_ann is not None and ta and ta > 0) else None

    # Altman Z'' (emerging-market / non-manufacturing). Total liabilities is
    # derived (assets - equity) since `total_debt` is interest-bearing only.
    # Guard the denominators; EBIT/RE may legitimately be negative (that lowers Z).
    altman_z = None
    if (ta and ta > 0 and ca is not None and cl is not None and re is not None
            and ebit_ann is not None and equity is not None):
        tl = ta - equity
        if tl and tl > 0:
            wc = ca - cl
            altman_z = (3.25 + 6.56 * (wc / ta) + 3.26 * (re / ta)
                        + 6.72 * (ebit_ann / ta) + 1.05 * (equity / tl))

    share_change_yoy = None
    if shares is not None and prev is not None:
        ps = prev.get("shares")
        if ps and ps > 0:
            share_change_yoy = (shares - ps) / ps
            if share_change_yoy <= SHARE_DROP_SUSPECT:
                share_change_yoy = None     # reverse split or bad filing data, not a buyback

    # KR: the cash flow line is year to date, the income line 3 months; US: both the same quarter
    f_score = _piotroski(cur, prev, cash_backed=(cfo_ann, ni_ann) if market == "KR" else (cfo, ni))

    return FundamentalsBundle(
        available=True,
        revenue_yoy=revenue_yoy,
        op_margin=op_margin,
        debt_to_equity=debt_to_equity,
        four_quarters_all_loss=four_q_all_loss,
        capital_impairment=capital_impairment,
        periods=len(rows),
        f_score=f_score,
        altman_z=altman_z,
        accrual_ratio=accrual_ratio,
        gross_profitability=gross_profitability,
        share_change_yoy=share_change_yoy,
        audit_qualified=bool(cur.get("audit_qualified")),
        risk_event=(cur.get("risk_event") or None),
        period=str(cur.get("period")) if cur.get("period") else None,
        **_option_signals(rows, prev, market),
    )


def _piotroski(cur: dict, prev: Optional[dict], cash_backed: tuple) -> Optional[int]:
    """Piotroski F-score from current + year-ago rows. `cash_backed` = (operating cash flow, net
    income) over one and the same period, for signal 4.

    Counts the 9 binary signals where inputs exist; if at least 5 are evaluable,
    normalizes earned/evaluable to a 0-9 scale so partial data (e.g. financials
    without a current ratio) isn't unfairly penalized. None when too sparse.
    """
    def _ratio(row, num, den):
        if row is None:
            return None
        a, b = row.get(num), row.get(den)
        return (a / b) if (a is not None and b and b > 0) else None

    cfo, (cfo4, ni4) = cur.get("op_cash_flow"), cash_backed
    roa_c = _ratio(cur, "net_income", "total_assets")
    roa_p = _ratio(prev, "net_income", "total_assets")
    lev_c = _ratio(cur, "total_debt", "total_assets")
    lev_p = _ratio(prev, "total_debt", "total_assets")
    cur_c = _ratio(cur, "current_assets", "current_liabilities")
    cur_p = _ratio(prev, "current_assets", "current_liabilities")
    mar_c = _ratio(cur, "gross_profit", "revenue")
    mar_p = _ratio(prev, "gross_profit", "revenue")
    to_c = _ratio(cur, "revenue", "total_assets")
    to_p = _ratio(prev, "revenue", "total_assets")
    sh_c = cur.get("shares")
    sh_p = prev.get("shares") if prev else None

    signals: list[bool] = []
    if roa_c is not None:                         signals.append(roa_c > 0)          # 1 profitability
    if cfo is not None:                           signals.append(cfo > 0)            # 2 cash flow
    if roa_c is not None and roa_p is not None:   signals.append(roa_c > roa_p)      # 3 ΔROA
    if cfo4 is not None and ni4 is not None:      signals.append(cfo4 > ni4)         # 4 accrual quality
    if lev_c is not None and lev_p is not None:   signals.append(lev_c < lev_p)      # 5 Δleverage
    if cur_c is not None and cur_p is not None:   signals.append(cur_c > cur_p)      # 6 Δliquidity
    if sh_c is not None and sh_p is not None:     signals.append(sh_c <= sh_p)       # 7 no dilution
    if mar_c is not None and mar_p is not None:   signals.append(mar_c > mar_p)      # 8 Δmargin
    if to_c is not None and to_p is not None:     signals.append(to_c > to_p)        # 9 Δturnover

    evaluable = len(signals)
    if evaluable < 5:
        return None
    earned = sum(1 for s in signals if s)
    return round(earned * 9 / evaluable)


# --------------------------------------------------------------------------- #
# US — yfinance
# --------------------------------------------------------------------------- #
def _series_row(df: Optional[pd.DataFrame], *names: str):
    if df is None or df.empty:
        return None
    for n in names:
        if n in df.index:
            return df.loc[n]
    return None


def _us_statement_currency(tk) -> Optional[str]:
    """Reporting currency of the balance sheet just fetched, or None.

    yfinance drops the `currencyCode` Yahoo sends with every figure. Asking its own response
    cache for the same URL costs no request. Any surprise in yfinance internals -> None."""
    import json

    from yfinance import const
    try:
        sym = tk.ticker
        keys = ",".join("quarterly" + k for k in const.fundamentals_keys["balance-sheet"])
        end = pd.Timestamp.now("UTC").ceil("D")
        url = (f"https://query2.finance.yahoo.com/ws/fundamentals-timeseries/v1/finance/timeseries/"
               f"{sym}?symbol={sym}&type={keys}"
               f"&period1={int(datetime(2016, 12, 31).timestamp())}&period2={int(end.timestamp())}")
        for block in json.loads(tk._data.cache_get(url=url).text)["timeseries"]["result"]:
            for name, points in block.items():
                if name.startswith("quarterly"):
                    for p in points:
                        if p and p.get("currencyCode"):
                            return str(p["currencyCode"])
    except Exception:  # noqa: BLE001 — optional metadata
        pass
    return None


def _fetch_us(ticker: str) -> list[dict]:
    import yfinance as yf

    tk = yf.Ticker(ticker)
    inc = tk.quarterly_income_stmt
    bs = tk.quarterly_balance_sheet
    try:
        cf = tk.quarterly_cashflow
    except Exception:  # noqa: BLE001 — cash flow is optional (accruals/F-score degrade)
        cf = None
    if inc is None or inc.empty:
        return []
    opi = _series_row(inc, "Operating Income", "Total Operating Income As Reported")
    ni = _series_row(inc, "Net Income", "Net Income Common Stockholders")
    gp = _series_row(inc, "Gross Profit")
    debt = _series_row(bs, "Total Debt")
    eq = _series_row(bs, "Stockholders Equity", "Common Stock Equity")
    ta = _series_row(bs, "Total Assets")
    ca = _series_row(bs, "Current Assets", "Total Current Assets")
    cl = _series_row(bs, "Current Liabilities", "Total Current Liabilities")
    ret = _series_row(bs, "Retained Earnings")
    ocf = _series_row(cf, "Operating Cash Flow", "Cash Flow From Continuing Operating Activities")
    # shares outstanding -> price-based market cap (yfinance .info/.fast_info are
    # blocked on datacenter IPs, but the balance sheet endpoint works there)
    shr = _series_row(bs, "Ordinary Shares Number", "Share Issued")
    intr = _series_row(inc, "Interest Expense", "Interest Expense Non Operating")
    cash = _series_row(bs, "Cash Cash Equivalents And Short Term Investments",
                       "Cash And Cash Equivalents")
    currency, asked = _us_statement_currency(tk), db_mod.now_iso()

    def val(s, col):
        if s is None or col not in s.index:
            return None
        v = s.get(col)
        return None if pd.isna(v) else float(v)

    # From yfinance 1.9 on (2026-12) the newest column can be a quarter that is announced but not
    # filed: revenue and EPS only. It is not a report (see _REPORTED), and it pushes the year-ago
    # quarter out of Total Revenue. Operating Revenue still has it; the two are never mixed.
    filed = [c for c in inc.columns if any(val(s, c) is not None for s in (opi, ni, eq))]
    rev = max((_series_row(inc, n) for n in ("Total Revenue", "Operating Revenue")),
              key=lambda s: sum(val(s, c) is not None for c in filed))

    rows: list[dict] = []
    for col in filed:
        rows.append({
            "period": pd.Timestamp(col).strftime("%Y-%m-%d"),
            "revenue": val(rev, col),
            "op_income": val(opi, col),
            "net_income": val(ni, col),
            "total_debt": val(debt, col),
            "total_equity": val(eq, col),
            "shares": val(shr, col),
            "op_cash_flow": val(ocf, col),
            "gross_profit": val(gp, col),
            "current_assets": val(ca, col),
            "current_liabilities": val(cl, col),
            "total_assets": val(ta, col),
            "retained_earnings": val(ret, col),
            "interest_expense": val(intr, col),
            "cash": val(cash, col),
            "borrowings": val(debt, col),
            "currency": currency,
            "lines_at": asked,
        })
    return rows


# --------------------------------------------------------------------------- #
# KR — DART OpenAPI (key-gated; best-effort, untested without a key)
# --------------------------------------------------------------------------- #
_DART_BASE = "https://opendart.fss.or.kr/api"
_corp_map: Optional[dict[str, str]] = None
# Match by canonical IFRS account_id first (exactly one consolidated-total line
# each — avoids grabbing a segment/sub-line that merely *contains* "매출"), then
# fall back to Korean account_nm for entity-specific tags.
_DART_ACCOUNT_IDS = {
    "revenue": ("ifrs-full_Revenue", "ifrs_Revenue", "dart_OperatingRevenue"),
    "op_income": ("dart_OperatingIncomeLoss", "ifrs-full_ProfitLossFromOperatingActivities"),
    "net_income": ("ifrs-full_ProfitLoss", "ifrs_ProfitLoss"),
    "total_debt": ("ifrs-full_Liabilities", "ifrs_Liabilities"),
    "total_equity": ("ifrs-full_Equity", "ifrs_Equity", "ifrs-full_EquityAttributableToOwnersOfParent"),
    # extras for Piotroski / Altman / accruals / gross-profitability
    "total_assets": ("ifrs-full_Assets",),
    "current_assets": ("ifrs-full_CurrentAssets",),
    "current_liabilities": ("ifrs-full_CurrentLiabilities",),
    "retained_earnings": ("ifrs-full_RetainedEarnings",),
    "gross_profit": ("ifrs-full_GrossProfit",),
    "cogs": ("ifrs-full_CostOfSales",),
    "op_cash_flow": ("ifrs-full_CashFlowsFromUsedInOperatingActivities",),
}
_DART_ACCOUNT_NAMES = {
    "revenue": ("수익(매출액)", "매출액", "영업수익"),
    "op_income": ("영업이익", "영업이익(손실)"),
    "net_income": ("당기순이익", "당기순이익(손실)", "분기순이익"),
    "total_debt": ("부채총계",),
    "total_equity": ("자본총계",),
    "total_assets": ("자산총계",),
    "current_assets": ("유동자산",),
    "current_liabilities": ("유동부채",),
    "retained_earnings": ("이익잉여금", "이익잉여금(결손금)", "결손금"),
    "gross_profit": ("매출총이익", "매출총이익(손실)"),
    "cogs": ("매출원가",),
    "op_cash_flow": ("영업활동현금흐름", "영업활동으로인한현금흐름", "영업활동으로 인한 현금흐름"),
}


def _dart_key() -> Optional[str]:
    return os.getenv("DART_API_KEY") or None


_CORP_MAP_PATH = db_mod.ROOT / "data" / "dart_corp_map.json"
_CORP_MAP_REFRESH_DAYS = 30


def _parse_corp_xml(xml: bytes) -> dict[str, str]:
    import xml.etree.ElementTree as ET

    out: dict[str, str] = {}
    for el in ET.fromstring(xml).iter("list"):
        stock = (el.findtext("stock_code") or "").strip()
        corp = (el.findtext("corp_code") or "").strip()
        if stock and corp:
            out[stock] = corp
    return out


def _load_corp_map(key: str) -> dict[str, str]:
    """stock_code (6-digit) -> DART corp_code (8-digit).

    DART's corpCode.xml endpoint is heavily rate-limited (it returns an HTML
    error page instead of the zip when throttled), so we download it at most
    once and cache to disk for `_CORP_MAP_REFRESH_DAYS`; later runs read the
    JSON. In-memory cache short-circuits within a process.
    """
    global _corp_map
    if _corp_map is not None:
        return _corp_map

    import json
    import requests

    # disk cache
    try:
        if _CORP_MAP_PATH.exists():
            age = time.time() - _CORP_MAP_PATH.stat().st_mtime
            if age < _CORP_MAP_REFRESH_DAYS * 86400:
                _corp_map = json.loads(_CORP_MAP_PATH.read_text(encoding="utf-8"))
                return _corp_map
    except Exception as e:  # noqa: BLE001
        log.warning("DART corp map disk-cache read failed: %s", _redact(e))

    # download
    try:
        resp = requests.get(f"{_DART_BASE}/corpCode.xml", params={"crtfc_key": key}, timeout=30)
        resp.raise_for_status()
        if not resp.content[:2] == b"PK":  # zip magic; HTML/JSON error page otherwise
            raise ValueError("corpCode endpoint returned non-zip (rate-limited or error)")
        with zipfile.ZipFile(io.BytesIO(resp.content)) as zf:
            xml = zf.read(zf.namelist()[0])
        _corp_map = _parse_corp_xml(xml)
        try:
            _CORP_MAP_PATH.parent.mkdir(parents=True, exist_ok=True)
            _CORP_MAP_PATH.write_text(json.dumps(_corp_map), encoding="utf-8")
        except Exception as e:  # noqa: BLE001
            log.warning("DART corp map disk-cache write failed: %s", _redact(e))
    except Exception as e:  # noqa: BLE001
        log.warning("DART corp map load failed: %s", _redact(e))
        _corp_map = {}
    return _corp_map


def _dart_report(key: str, corp: str, year: int, reprt: str) -> list[dict]:
    """One fnlttSinglAcntAll report -> normalized account rows.

    Each row: {account_id, account, sj, thstrm, frmtrm}. CFS (consolidated)
    first; if the company files no consolidated statements, retry OFS.
    """
    import requests

    def fetch(fs_div):
        params = {"crtfc_key": key, "corp_code": corp, "bsns_year": str(year),
                  "reprt_code": reprt, "fs_div": fs_div}
        r = requests.get(f"{_DART_BASE}/fnlttSinglAcntAll.json", params=params, timeout=30)
        data = r.json()
        if data.get("status") != "000":
            return []
        return [{
            "account_id": (item.get("account_id") or "").strip(),
            "account": (item.get("account_nm") or "").strip(),
            "sj": item.get("sj_div"),
            "thstrm": _parse_won(item.get("thstrm_amount")),
            "frmtrm": _parse_won(item.get("frmtrm_amount")),
            "add": _parse_won(item.get("thstrm_add_amount")),   # income statement, year to date
            "currency": (item.get("currency") or "").strip() or None,
        } for item in data.get("list", [])]

    return fetch("CFS") or fetch("OFS")


def _parse_won(s) -> Optional[float]:
    if s in (None, "", "-"):
        return None
    try:
        return float(str(s).replace(",", ""))
    except ValueError:
        return None


def _pick(report: list[dict], field: str):
    """Find the line for a field: by canonical IFRS account_id first, else name.

    Matching by id avoids picking a segment/sub-line whose Korean name merely
    contains the keyword; the name fallback covers entity-specific tags.
    """
    ids = _DART_ACCOUNT_IDS[field]
    for it in report:
        if it.get("account_id") in ids:
            return it
    names = _DART_ACCOUNT_NAMES[field]
    for it in report:
        if it["account"] in names:
            return it
    return None


_KR_DEBT = re.compile("차입금|차입부채|사채|리스부채")
_KR_NOT_DEBT = re.compile("자산|이자|할인|할증|조정|충당|대여|평가|파생|전환권|보증|미지급|선급|예수")
_KR_FIN_LIAB = re.compile("금융부채")
_KR_NOT_FIN = re.compile("자산|파생|보증|공정가치|당기손익|충당|합계|총계|이연|차입|사채|리스")
_KR_MONTHS = {"11013": 3, "11012": 6, "11014": 9, "11011": 12}
_KR_MAX_RATE = 0.15         # interest above 15% of the borrowings found = borrowings were missed
_KR_CASH_IDS = re.compile("CashAndCashEquivalents$|ShortTermDepositsNotClassifiedAsCashEquivalents$|"
                          "_CurrentFinancialAssets?(AtFairValueThroughProfitOrLoss|AtAmortisedCost|Designation)", re.I)
_KR_CASH_NAMES = re.compile("^(단기투자자산|단기금융상품|단기금융자산|단기예금)")
# interest expense where a company reports it, else the cash flow add-back, else interest paid
_KR_INTEREST = ((("IS", "CIS"), re.compile("이자비용"), re.compile("수익|순이자")),
                (("CF",), re.compile("이자비용"), re.compile("지급|수익|리스|법인세")),
                (("CF",), re.compile("이자(의|비용의|비용)?(지급|납부)|지급이자"), re.compile("수취|수익|신종|배당")))


def _kr_ytd(it: Optional[dict], reprt: str) -> Optional[float]:
    """Year-to-date amount of a flow line. Quarterly income statements carry it in
    `thstrm_add_amount`; annual reports and every cash flow statement in `thstrm_amount`."""
    if it is None:
        return None
    if reprt == "11011" or it.get("sj") == "CF":
        return it.get("thstrm")
    return it.get("add")


def _kr_extra_lines(report: list[dict], reprt: str) -> dict:
    """Interest, borrowings and cash of one DART report.

    Some groups file their loans and bonds under '기타 금융부채' (한국전력, HD현대). Interest far
    above what the borrowings found could cost gives them away: those lines are then added, and if
    the rate still makes no sense borrowings stay unknown. Checked on 4,218 annual reports: 8%
    trip the test, half of them are repaired (median rate 3.3%), 4% end up unknown
    (docs/월가-지표-옵션-2026-12-23.md §4.2)."""
    def name(it):
        return re.sub(r"\s", "", it.get("account") or "")

    interest = None
    for sj, want, skip in _KR_INTEREST:
        for it in report:
            if it.get("sj") in sj and want.search(name(it)) and not skip.search(name(it)):
                v = _kr_ytd(it, reprt)
                if v:
                    interest = abs(v)
                    break
        if interest is not None:
            break

    bs = [it for it in report if it.get("sj") == "BS" and it.get("thstrm")]
    lines = [it["thstrm"] for it in bs if it["thstrm"] > 0
             and _KR_DEBT.search(name(it)) and not _KR_NOT_DEBT.search(name(it))]
    debt = 0.0
    for i, v in enumerate(lines):       # skip a subtotal whose parts follow it
        run, header = 0.0, False
        for part in lines[i + 1:i + 7]:
            run += part
            if abs(run - v) <= 1 + 1e-6 * v:
                header = True
                break
        debt += 0.0 if header else v
    known: Optional[float] = debt if bs else None
    yearly = (interest or 0.0) * 12.0 / _KR_MONTHS.get(reprt, 12)
    assets = (_pick(report, "total_assets") or {}).get("thstrm") or 0.0
    if known is not None and yearly > 0.001 * assets and yearly > _KR_MAX_RATE * known:
        known += sum(it["thstrm"] for it in bs if it["thstrm"] > 0
                     and _KR_FIN_LIAB.search(name(it)) and not _KR_NOT_FIN.search(name(it)))
        limit = (_pick(report, "total_debt") or {}).get("thstrm") or float("inf")
        if yearly > _KR_MAX_RATE * known or known > 1.001 * limit:
            known = None
    cash = [it["thstrm"] for it in bs
            if _KR_CASH_IDS.search(it.get("account_id") or "") or _KR_CASH_NAMES.search(name(it))]
    return {"interest_expense": interest, "borrowings": known,
            "cash": sum(cash) if cash else None,
            "currency": next((it["currency"] for it in report if it.get("currency")), None)}


# DART report code -> the quarter-end (MM-DD) the cumulative figures cover.
_REPRT_MONTH_DAY = {"11013": "03-31", "11012": "06-30", "11014": "09-30", "11011": "12-31"}


def _row_from_report(report: list[dict], year: int, reprt: str) -> dict:
    """Normalize one DART report's current-period (thstrm) amounts to a row."""
    def amt(field: str):
        it = _pick(report, field)
        return it["thstrm"] if it else None
    revenue = amt("revenue")
    gross_profit = amt("gross_profit")
    if gross_profit is None:  # fall back to revenue - cost of sales
        cogs = amt("cogs")
        if revenue is not None and cogs is not None:
            gross_profit = revenue - cogs
    ytd = {f: _kr_ytd(_pick(report, f), reprt) for f in (*_KR_YTD, "cogs")}
    if ytd["gross_profit"] is None and ytd["revenue"] is not None and ytd["cogs"] is not None:
        ytd["gross_profit"] = ytd["revenue"] - ytd["cogs"]
    return {
        **_kr_extra_lines(report, reprt),
        **{f"{f}_ytd": ytd[f] for f in _KR_YTD},
        "lines_at": db_mod.now_iso(),
        "period": f"{year}-{_REPRT_MONTH_DAY.get(reprt, '12-31')}",
        "revenue": revenue,
        "op_income": amt("op_income"),
        "net_income": amt("net_income"),
        "total_debt": amt("total_debt"),
        "total_equity": amt("total_equity"),
        "total_assets": amt("total_assets"),
        "current_assets": amt("current_assets"),
        "current_liabilities": amt("current_liabilities"),
        "retained_earnings": amt("retained_earnings"),
        "gross_profit": gross_profit,
        "op_cash_flow": amt("op_cash_flow"),
        # KR shares outstanding isn't in fnlttSinglAcntAll; left None (share
        # issuance / price-based cap stay US-only until a KR shares source lands).
        "shares": None,
    }


# KR exchange-confirmed distress signals (DART). These are *facts* (a disclaimed
# audit opinion or a bankruptcy filing), not estimates — so the fundamental filter
# treats them as lethal standalone exclusions.
_BAD_OPINIONS = ("한정", "부적정", "의견거절")
_RISK_ENDPOINTS = {
    "dfOcr": "부도", "bsnSp": "영업정지",
    "ctrcvsBgrq": "회생절차", "bnkMngtPcbg": "채권은행관리",
}


def _dart_audit_opinion(key: str, corp: str) -> bool:
    """True if the most recent annual audit opinion is non-적정 (한정/부적정/의견거절).

    Checks the latest year with data; fail-soft (no data / error -> False).
    """
    import requests

    for yr in (date.today().year - 1, date.today().year - 2):
        try:
            r = requests.get(f"{_DART_BASE}/accnutAdtorNmNdAdtOpinion.json",
                             params={"crtfc_key": key, "corp_code": corp,
                                     "bsns_year": str(yr), "reprt_code": "11011"}, timeout=20)
            d = r.json()
        except Exception:  # noqa: BLE001
            continue
        if d.get("status") != "000":
            continue
        ops = [str(it.get("adt_opinion") or "") for it in d.get("list", [])]
        if not ops:
            continue
        return any(any(bad in op for bad in _BAD_OPINIONS) for op in ops)  # most recent year decides
    return False


def _dart_risk_events(key: str, corp: str) -> Optional[str]:
    """Name of a recent (≤1y) 주요사항보고서 distress event, else None. Fail-soft."""
    import requests
    from datetime import timedelta

    end = date.today()
    bgn = end - timedelta(days=365)
    for ep, label in _RISK_ENDPOINTS.items():
        try:
            r = requests.get(f"{_DART_BASE}/{ep}.json",
                             params={"crtfc_key": key, "corp_code": corp,
                                     "bgn_de": bgn.strftime("%Y%m%d"), "end_de": end.strftime("%Y%m%d")},
                             timeout=20)
            d = r.json()
        except Exception:  # noqa: BLE001
            continue
        if d.get("status") != "000" or not d.get("list"):
            continue
        if ep == "bsnSp":
            # 영업정지(bsnSp)는 전사 부도가 아니라 부분/행정 사업라인 정지도 포함한다.
            # 영향 매출비중(sl_vs)이 높을 때만 치명으로 본다(예: 호텔신라 10.9% 제외,
            # 대우건설 72.8% 유지).
            ratios = [_parse_won(it.get("sl_vs")) for it in d["list"]]
            ratios = [v for v in ratios if v is not None]
            if not ratios or max(ratios) < 50.0:
                continue  # partial line suspension -> not a lethal exclusion
        return label
    return None


def _fetch_kr(ticker: str) -> list[dict]:
    key = _dart_key()
    if not key:
        return []  # no key -> unavailable -> neutral (fail-soft)
    corp = _load_corp_map(key).get(ticker)
    if not corp:
        return []

    # Find the most recent available report, newest-first by filing calendar.
    # (DART IS lines often omit prior-period comparatives, so we don't rely on frmtrm.)
    candidates = _kr_report_candidates()
    cur_year = cur_rc = None
    report: list[dict] = []
    for yr, rc in candidates:
        report = _dart_report(key, corp, yr, rc)
        if report:
            cur_year, cur_rc = yr, rc
            break
    if not report:
        return []

    rows = [_row_from_report(report, cur_year, cur_rc)]
    # prior-year, same period -> a clean same-period YoY baseline
    prior = _dart_report(key, corp, cur_year - 1, cur_rc)
    if prior:
        rows.append(_row_from_report(prior, cur_year - 1, cur_rc))

    # exchange-confirmed distress (annual audit opinion + recent major events).
    # Best-effort: a failure here must not lose the financial rows above.
    try:
        rows[0]["audit_qualified"] = _dart_audit_opinion(key, corp)
        rows[0]["risk_event"] = _dart_risk_events(key, corp)
    except Exception as e:  # noqa: BLE001
        log.warning("DART risk-signal fetch failed %s: %s", ticker, _redact(e))
    return rows


# --------------------------------------------------------------------------- #
# Cache + public entry point
# --------------------------------------------------------------------------- #
# A row with revenue only is a quarter that is announced but not filed (see _fetch_us). Read as the
# latest report it emptied every other figure of 100 US companies within a week, for up to 80 days
# each. The scan's cache still holds such rows, so they are skipped here: the last complete quarter
# counts, and the company is asked again every week. A KR row with an audit flag or a risk event
# counts even without figures.
_REPORTED = "COALESCE(op_income, net_income, total_equity, audit_qualified, risk_event) IS NOT NULL"


def _load_cached(conn, ticker: str, market: str = "US") -> Optional[list[dict]]:
    row = conn.execute(
        f"SELECT MAX(fetched_at), MAX(period) FROM fundamentals WHERE ticker=? AND {_REPORTED}", (ticker,)
    ).fetchone()
    if not row or not row[0]:
        return None
    if row[0] < _SCHEMA_CUTOFF:
        return None  # pre-cutoff row -> refetch once (schema / fetch-logic change)
    fetched = _to_date(row[0])
    age = (date.today() - fetched).days if fetched else None
    if age is not None and age > REFRESH_DAYS:
        return None  # stale by wall clock
    # Stale by filing calendar: a newer report must exist by now but the cache
    # still holds the older period -> re-check on a short cadence.
    if (age is None or age >= PERIOD_STALE_RECHECK_DAYS) and _period_stale(row[1], market):
        return None
    return cached_rows(conn, ticker)


_ROW_COLS = ("period", "revenue", "op_income", "net_income", "total_debt", "total_equity",
             "shares", "op_cash_flow", "gross_profit", "current_assets", "current_liabilities",
             "total_assets", "retained_earnings", "audit_qualified", "risk_event",
             "interest_expense", "cash", "borrowings", "revenue_ytd", "gross_profit_ytd",
             "op_income_ytd", "net_income_ytd", "currency", "lines_at")


def cached_rows(conn, ticker: str) -> list[dict]:
    """Every cached report of a ticker, newest first, whatever its age."""
    cur = conn.execute(f"SELECT {', '.join(_ROW_COLS)} FROM fundamentals "
                       f"WHERE ticker=? AND {_REPORTED} ORDER BY period DESC", (ticker,))
    return [dict(zip(_ROW_COLS, r)) for r in cur.fetchall()]


def _lines_due(rows: list[dict], ticker: str, today: Optional[date] = None) -> bool:
    """True when rows from before the 2026-12 lines should be re-asked today (see LINES_SPREAD_DAYS)."""
    if not rows or any(r.get("lines_at") for r in rows):
        return False
    today = today or date.today()
    return zlib.crc32(ticker.encode()) % LINES_SPREAD_DAYS == today.toordinal() % LINES_SPREAD_DAYS


def _save(conn, ticker: str, rows: list[dict]) -> None:
    now = db_mod.now_iso()
    def cell(r: dict, col: str):
        v = r.get(col)
        return (1 if v else 0) if col == "audit_qualified" and v is not None else v

    conn.executemany(
        f"INSERT OR REPLACE INTO fundamentals(ticker, {', '.join(_ROW_COLS)}, fetched_at)"
        f" VALUES ({','.join('?' * (len(_ROW_COLS) + 2))})",
        [(ticker, *(cell(r, c) for c in _ROW_COLS), now) for r in rows],
    )
    conn.commit()


def latest_raw(ticker: str) -> Optional[dict]:
    """Latest cached period's raw figures (for valuation). None if not cached.

    Yahoo often publishes the share count a few weeks after the income statement, so a missing
    latest count falls back to the one of the two quarters before."""
    conn = db_mod.get_connection()
    try:
        rows = cached_rows(conn, ticker)[:3]
    finally:
        conn.close()
    if not rows:
        return None
    counts = [(r["period"], r["shares"]) for r in rows if r["shares"]] + [(None, None)] * 2
    return {**rows[0], "shares_period": counts[0][0], "shares": counts[0][1], "shares_before": counts[1][1]}


def annual_figures(ticker: str, market: str) -> dict:
    """Annual EBIT / revenue / operating cash flow and borrowings from the cached rows, for the
    price-based ratios. {} when nothing is cached."""
    conn = db_mod.get_connection()
    try:
        rows = cached_rows(conn, ticker)
    finally:
        conn.close()
    if not rows:
        return {}
    return {"ebit": _annual(rows, "op_income", market, 2), "revenue": _annual(rows, "revenue", market, 2),
            "cfo": _annual(rows, "op_cash_flow", market, 2), "borrowings": _borrowings(rows[0], market),
            "currency": rows[0].get("currency"), "banklike": rows[0].get("current_assets") is None}


def annual_net_income(ticker: str, market: str) -> Optional[float]:
    """Annual net income from the cached rows, for valuation (PER / ROE). None when nothing usable
    is cached. Valuation used to scale a US single quarter as if it were year to date, which
    overstated PER 2x to 4x (PODD 49.2 vs a true ~26.7, 2026-09)."""
    conn = db_mod.get_connection()
    try:
        rows = cached_rows(conn, ticker)
    finally:
        conn.close()
    return _annual(rows, "net_income", market) if rows else None


def primed_bundle(ticker: str) -> Optional[FundamentalsBundle]:
    """The sidecar-primed bundle for `ticker` (None if not primed). Never fetches —
    for consumers that only need metadata such as the fundamentals as-of period."""
    return _primed.get(ticker)


def get_fundamentals(market: str, ticker: str, use_cache: bool = True,
                     max_retries: int = 3) -> FundamentalsBundle:
    """Fetch (or load cached) fundamentals and return the derived bundle.

    Always returns a bundle; `available=False` means no usable data (treat as
    neutral, never exclude).
    """
    if use_cache:
        primed = _primed.get(ticker)
        if primed is not None:
            return primed

    conn = db_mod.get_connection()
    cached: Optional[list[dict]] = None
    try:
        if use_cache:
            cached = _load_cached(conn, ticker, market)
            if cached is not None and (OFFLINE or not _lines_due(cached, ticker)):
                return _signals_from_rows(cached, market)

        if OFFLINE:
            return FundamentalsBundle(available=False)   # 네트워크 금지(감시 경로)
        rows: list[dict] = []
        for attempt in range(max_retries):
            try:
                rows = _fetch_kr(ticker) if market == "KR" else _fetch_us(ticker)
                break
            except Exception as e:  # noqa: BLE001 — fail-soft, never kill the scan
                if attempt < max_retries - 1:
                    time.sleep(2 ** attempt)
                else:
                    log.warning("fundamentals fetch failed %s/%s: %s", market, ticker, _redact(e))
        if not rows:    # a failed top-up of old rows must not lose what is cached
            return _signals_from_rows(cached, market) if cached else FundamentalsBundle(available=False)
        try:
            _save(conn, ticker, rows)
        except Exception as e:  # noqa: BLE001
            log.warning("fundamentals cache save failed %s/%s: %s", market, ticker, _redact(e))
        return _signals_from_rows(rows, market)
    finally:
        conn.close()
