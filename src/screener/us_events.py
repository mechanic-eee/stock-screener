"""US event flags from SEC EDGAR — the counterpart of the KR audit/관리종목 checks.

The score cannot see a delisting notice, a bankruptcy filing or a restated annual
report. This reads the company's own filing list (free, public) and turns the few
filing types that matter for a fallen stock into short Korean flags for the weekly
checklist. Flags only: they have not been back-tested, so nothing is dropped
automatically — a human looks at each one.

Three states like monitor._distress: list of flags / [] checked and clean / None not checked.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import urllib.request
from pathlib import Path
from typing import Optional, Sequence

ROOT = Path(__file__).resolve().parents[2]
CIK_MAP = ROOT / "exports" / "edgar_cache" / "_cik_map.json"     # shared with backtest/edgar_pit.py
# SEC asks automated clients to identify themselves; override with your own contact if you like.
USER_AGENT = os.environ.get("SEC_USER_AGENT") or "stock-screener-research/1.0"

# 8-K item -> (severity, meaning). https://www.sec.gov/forms (Form 8-K item list)
ITEMS = {
    "1.03": ("🔴", "파산·법정관리"),
    "3.01": ("🔴", "상장폐지·상장요건 미달 통보"),
    "4.02": ("🔴", "과거 재무제표 신뢰 불가(정정)"),
    "4.01": ("🟠", "감사인 교체"),
    # default/acceleration, but also filed when a company redeems its own bonds early
    "2.04": ("🟠", "채무 조기상환 공시(자발적 상환일 수 있음)"),
}
HARD_DAYS, DILUTION_DAYS = 365, 180


def event_flags(forms: Sequence[str], dates: Sequence[str], items: Sequence[str],
                today: Optional[dt.date] = None) -> list[str]:
    """(pure) filing lists as EDGAR returns them -> flags, most severe first, newest date per kind."""
    today = today or dt.date.today()
    found: dict[str, tuple[str, dt.date, int]] = {}

    def add(sev: str, label: str, day: dt.date) -> None:
        old = found.get(label)
        found[label] = (sev, max(day, old[1]) if old else day, (old[2] if old else 0) + 1)

    for form, d, its in zip(forms, dates, items):
        try:
            day = dt.date.fromisoformat(str(d))
        except ValueError:
            continue
        age, f = (today - day).days, str(form).upper()
        if age < 0:
            continue
        if f.startswith("8-K") and age <= HARD_DAYS:
            for it in str(its or "").split(","):
                if it.strip() in ITEMS:
                    add(*ITEMS[it.strip()], day)
        elif f.startswith("NT 10") and age <= HARD_DAYS:
            add("🔴", "정기보고서 지연 신고(NT)", day)
        elif f in ("25", "25-NSE") and age <= HARD_DAYS:
            # also filed when a listed bond matures (AAPL does it routinely) — not proof about the stock
            add("🟠", "일부 증권 상장폐지 신고(Form 25, 채권·우선주일 수 있음)", day)
        elif f.startswith("424B5") and age <= DILUTION_DAYS:
            add("🟠", "증자 진행(424B5)", day)
        elif f.startswith(("S-3", "S-1")) and not f.startswith("S-1MEF") and age <= DILUTION_DAYS:
            add("🟡", "증자 등록(S-3/S-1)", day)
    order = {"🔴": 0, "🟠": 1, "🟡": 2}
    return [f"{sev} {label} {day.isoformat()}" + (f" 외 {n - 1}건" if n > 1 else "")
            for label, (sev, day, n) in sorted(found.items(), key=lambda kv: (order[kv[1][0]], -kv[1][1].toordinal()))]


def fetch(ticker: str, timeout: float = 15.0) -> Optional[tuple[list, list, list]]:
    """(forms, filing dates, 8-K items) of the most recent filings, or None when unavailable."""
    try:
        cik = json.loads(CIK_MAP.read_text(encoding="utf-8")).get(ticker.upper())
        if not cik:
            return None
        req = urllib.request.Request(f"https://data.sec.gov/submissions/CIK{int(cik):010d}.json",
                                     headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            rec = json.loads(r.read()).get("filings", {}).get("recent", {})
        forms, dates = rec.get("form") or [], rec.get("filingDate") or []
        items = rec.get("items") or [""] * len(forms)
        return forms, dates, items
    except Exception:  # noqa: BLE001 — None = 미수행, 호출자가 그대로 표기한다
        return None


def flags_for(ticker: str) -> Optional[list[str]]:
    got = fetch(ticker)
    return None if got is None else event_flags(*got)
