"""Daily account-value history: equity curve, returns, drawdown, index comparison (docs/자산-곡선.md).

One JSON line per Korean calendar date in ``equity_history.{mode}.jsonl`` (written by
``trading.service.record_equity`` after the 21:00 check) and the deposits/withdrawals the user typed in
``equity_flows.{mode}.json``. Plain Python on dicts: no Streamlit, and no network except the default
index providers, which are injected, time-limited and never raise.

Conventions
- Flow sign: + deposit, − withdrawal. A flow dated D belongs to the interval that *ends* at the first
  snapshot on or after D (the money is assumed to be inside that snapshot's total).
- A row is usable for returns when it was recorded here (not backfilled), has no ``incomplete``
  reason and a positive total. Other rows are kept and drawn but bridged over.
- Anything that feeds a number to the screen gives None plus a short Korean reason, never a guess.
"""
from __future__ import annotations

import bisect
import functools
import json
import logging
import math
import subprocess
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Callable, Iterable, Mapping, Optional, Sequence

from .trading import market_hours as mh
from .trading.store import StoreError, atomic_write_text, file_lock, read_json, write_json

log = logging.getLogger(__name__)

RECORD, BACKFILL = "record", "backfill"
KRW, USD = "krw", "usd"
CURRENCIES = (KRW, USD)
INDEXES = ("kospi", "sp500")
HINT_MIN_KRW = 50_000.0             # a flow hint needs at least this much unexplained money ...
HINT_MIN_SHARE = 0.005              # ... and at least this share of the account
MIN_VOL_RETURNS = 20
YEAR_DAYS = 365.0
INDEX_MAX_AGE_DAYS = 0.25           # today's close is needed tonight: do not reuse a morning download
INDEX_TIMEOUT_SEC = 20.0
FX_JUMP = 0.01                      # a rate this far from the last recorded one, and equal to the book's typed constant, was not looked up
# wording of service.portfolio() warnings that mean "this total is not the whole account"
CASH_FALLBACK_MARK = "현금을 증권사에서 읽지 못해"
BAD_ENTRY_MARK = "잘못된 장부 항목"
NEED_TWO = "기록이 이틀 이상 쌓여야 합니다"


# ---------------------------------------------------------------- small helpers
def _f(v) -> Optional[float]:
    """A finite float, or None (bools and text that is not a number are not numbers)."""
    if v is None or isinstance(v, bool):
        return None
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def _day(v) -> Optional[date]:
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    try:
        return date.fromisoformat(str(v).strip()[:10])
    except ValueError:
        return None


def _md(iso: str) -> str:
    """2026-12-16 → 12/16"""
    d = date.fromisoformat(iso)
    return f"{d.month}/{d.day}"


def _unique(items: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(items))


def _m(value=None, reason: str = "", **more) -> dict:
    """One metric: a value, or None with the reason it cannot be shown."""
    return {"value": value, "reason": reason, **more}


# ---------------------------------------------------------------- snapshot row
def snapshot_row(pf: Mapping, day: date, mode: str, extra_incomplete: Sequence[str] = ()) -> dict:
    """One history row from a ``service.portfolio()`` result for the Korean date ``day``.

    ``incomplete`` lists why the total is not the whole account (a position without a price, cash from
    the hand-written fallback file, plus whatever the caller knows). Such a row is stored but not used
    for returns. Raises ValueError when there is no total to store at all."""
    t = pf.get("totals") or {}
    fx, total = _f(pf.get("fx")), _f(t.get("account_usd"))
    if fx is None or fx <= 0 or total is None:
        raise ValueError("계좌 합계를 읽을 수 없습니다")
    why = [str(x) for x in extra_incomplete]
    warns = [str(w) for w in pf.get("warnings") or []]
    if any(CASH_FALLBACK_MARK in w for w in warns):
        why.append("현금을 증권사에서 읽지 못함(예전에 적어 둔 값)")
    if any(BAD_ENTRY_MARK in w for w in warns):
        why.append("장부에 읽을 수 없는 항목이 있음")
    positions = []
    for p in pf.get("positions") or []:
        price, value = _f(p.get("price")), _f(p.get("value"))
        if price is None:
            why.append(f"가격 없음: {p.get('name') or p.get('key')}")
        shares = _f(p.get("shares")) or 0.0
        positions.append({"key": str(p.get("key")), "shares": int(shares) if shares == int(shares) else shares, "price": price,
                          "value": None if value is None else round(value, 4), "price_date": p.get("price_date")})
    return {"v": 1, "date": day.isoformat(), "at": pf.get("as_of"), "mode": mode, "source": RECORD,
            "fx": round(fx, 4), "cash_krw": round(_f(t.get("cash_krw")) or 0.0, 2),
            "cash_usd": round(_f(t.get("cash_usd")) or 0.0, 2), "stock_usd": round(_f(t.get("value_usd")) or 0.0, 2),
            "total_usd": round(total, 2), "total_krw": round(total * fx), "positions": positions,
            "incomplete": _unique(why)}


def rate_looks_fixed(path: Path, fx: float) -> bool:
    """Is ``fx`` — already known to equal the constant typed into the book — a failed lookup rather than today's rate?

    The service falls back to that constant without saying so. A constant that sits within 1% of the last
    complete recorded rate is taken as current (someone keeps the book up to date); further away, or with
    nothing recorded to compare with, the day is treated as valued at a stale rate."""
    try:
        rows, _ = read_history(path)
    except StoreError:
        return True
    last = next((r["fx"] for r in reversed(rows) if r["source"] == RECORD and not r["incomplete"] and r["fx"]), None)
    return last is None or abs(fx / last - 1) > FX_JUMP


# ---------------------------------------------------------------- history file (JSON lines)
def _clean(obj) -> Optional[dict]:
    """A stored line as a row the maths can trust, or None when it is not a row."""
    if not isinstance(obj, dict):
        return None
    d, total = _day(obj.get("date")), _f(obj.get("total_usd"))
    if d is None or total is None or total < 0:
        return None
    row = dict(obj, date=d.isoformat(), total_usd=total)
    for k in ("total_krw", "fx", "cash_krw", "cash_usd", "stock_usd"):
        row[k] = _f(obj.get(k))
    if row["fx"] is not None and row["fx"] <= 0:
        row["fx"] = None
    row["source"] = BACKFILL if obj.get("source") == BACKFILL else RECORD
    inc = obj.get("incomplete")
    row["incomplete"] = [str(x) for x in inc] if isinstance(inc, list) else [str(inc)] if inc else []
    pos = obj.get("positions")
    row["positions"] = [p for p in pos if isinstance(p, dict) and isinstance(p.get("key"), str)] if isinstance(pos, list) else []
    return row


def _read_bytes(path: Path) -> Optional[bytes]:
    for attempt in range(20):
        try:
            return Path(path).read_bytes()
        except FileNotFoundError:
            return None
        except OSError as e:
            if isinstance(e, PermissionError) and attempt < 19:     # Windows: another process is replacing the file
                time.sleep(0.05)
                continue
            raise StoreError(f"파일을 읽을 수 없습니다: {Path(path).name} ({e.__class__.__name__})") from e
    return None


def _parse(raw: Optional[bytes]) -> tuple[dict[str, tuple[dict, str]], list[str]]:
    """({date: (row, its line as stored)}, unreadable lines). A later line for the same date wins."""
    rows: dict[str, tuple[dict, str]] = {}
    bad: list[str] = []
    for line in (raw or b"").split(b"\n"):
        if not line.strip():
            continue
        text = line.decode("utf-8-sig", "replace").rstrip("\r")
        try:
            row = _clean(json.loads(line.decode("utf-8-sig")))
        except ValueError:                  # broken JSON or bytes that are not UTF-8
            row = None
        if row is None:
            bad.append(text)
        else:
            rows[row["date"]] = (row, text)
    return rows, bad


def read_history(path: Path) -> tuple[list[dict], int]:
    """(rows oldest first, one per date; number of unreadable lines skipped).

    A missing file is an empty history. StoreError only when the file itself cannot be opened."""
    rows, bad = _parse(_read_bytes(Path(path)))
    return [rows[d][0] for d in sorted(rows)], len(bad)


def save_rows(path: Path, rows: Sequence[dict], *, overwrite: bool = True, keep_complete: bool = False,
              lock_timeout: float = 10.0) -> dict:
    """Merge rows into the history under the file lock: one row per date, one atomic write.

    ``overwrite=True`` (the nightly record) replaces that date's row. ``overwrite=False`` (backfill)
    only fills dates that have no recorded row; it may refresh an earlier backfill row. With
    ``keep_complete`` an incomplete row does not replace a complete recorded row of the same date.
    Lines that could not be read are kept at the end of the file as they were, never dropped."""
    path = Path(path)
    added = replaced = kept = 0
    with file_lock(path.with_name(path.name + ".lock"), lock_timeout):
        old, bad = _parse(_read_bytes(path))
        for r in rows:
            row = _clean(r)
            if row is None:
                raise ValueError(f"기록할 수 없는 행입니다: {str(r)[:80]}")
            cur = old.get(row["date"])
            if cur is not None and cur[0]["source"] != BACKFILL and (
                    not overwrite or (keep_complete and row["incomplete"] and not cur[0]["incomplete"])):
                kept += 1
                continue
            added, replaced = added + (cur is None), replaced + (cur is not None)
            old[row["date"]] = (row, json.dumps(r, ensure_ascii=False))
        if added or replaced:
            atomic_write_text(path, "".join(old[d][1] + "\n" for d in sorted(old)) + "".join(b + "\n" for b in bad))
    return {"added": added, "replaced": replaced, "kept": kept}


def record_row(path: Path, row: dict, *, lock_timeout: float = 10.0) -> tuple[dict, bool]:
    """Store the row for its date → (the row now on file for that date, whether this one was written).

    Recording the same date again replaces the row, with one exception: a row whose total is incomplete
    does not replace a complete one already recorded that day (a later lookup that failed must not cost
    the day)."""
    if not save_rows(path, [row], keep_complete=True, lock_timeout=lock_timeout)["kept"]:
        return row, True
    return next(r for r in read_history(path)[0] if r["date"] == row["date"]), False


# ---------------------------------------------------------------- deposits and withdrawals
def _flows_doc(path: Path) -> dict:
    doc = read_json(Path(path), None)
    if doc is None:
        return {"flows": [], "dismissed": []}
    if not isinstance(doc, dict) or not isinstance(doc.get("flows", []), list):
        raise StoreError(f"{Path(path).name} 구조가 예상과 다릅니다(flows 목록이 없음)")
    doc.setdefault("flows", [])
    if not isinstance(doc.get("dismissed"), list):
        doc["dismissed"] = []
    return doc


def _clean_flow(f) -> Optional[dict]:
    if not isinstance(f, dict) or not f.get("id"):
        return None
    d, krw, usd = _day(f.get("date")), _f(f.get("krw", 0)), _f(f.get("usd", 0))
    if d is None or krw is None or usd is None or (krw == 0 and usd == 0):
        return None
    return {"id": str(f["id"]), "date": d.isoformat(), "krw": krw, "usd": usd, "note": str(f.get("note") or "")}


def list_flows(path: Path) -> list[dict]:
    """Recorded flows, oldest first: {id, date, krw, usd, note}. StoreError when the file is broken."""
    flows = [c for c in map(_clean_flow, _flows_doc(path)["flows"]) if c]
    return sorted(flows, key=lambda f: (f["date"], f["id"]))


def _safe(fn: Callable) -> Callable:
    """Flow edits answer the screen with {"ok", "errors"} instead of raising."""
    @functools.wraps(fn)
    def run(*a, **k) -> dict:
        try:
            return fn(*a, **k)
        except (StoreError, ValueError) as e:
            return {"ok": False, "errors": [str(e)]}
    return run


@_safe
def add_flow(path: Path, day, krw=0.0, usd=0.0, note: str = "", *, flow_id: Optional[str] = None,
             today: Optional[date] = None, lock_timeout: float = 10.0) -> dict:
    """Record a deposit (+) or withdrawal (−). Adding an ``flow_id`` that is already there changes nothing
    (the same click arriving twice is one flow)."""
    d, k, u = _day(day), _f(krw), _f(usd)
    if d is None:
        raise ValueError("날짜를 읽을 수 없습니다")
    if today is not None and d > today:
        raise ValueError("입출금 날짜가 미래입니다")
    if k is None or u is None:
        raise ValueError("금액은 숫자여야 합니다")
    if k == 0 and u == 0:
        raise ValueError("금액을 입력하세요")
    if abs(k) > 1e13 or abs(u) > 1e10:
        raise ValueError("금액이 너무 큽니다")
    fid = str(flow_id or uuid.uuid4().hex[:12])
    flow = {"id": fid, "date": d.isoformat(), "krw": int(k) if k == int(k) else k,
            **({"usd": u} if u else {}), "note": str(note or "").strip()[:200]}
    path = Path(path)
    with file_lock(path.with_name(path.name + ".lock"), lock_timeout):
        doc = _flows_doc(path)
        same = next((f for f in doc["flows"] if isinstance(f, dict) and str(f.get("id")) == fid), None)
        if same is not None:
            return {"ok": True, "errors": [], "flow": same, "duplicate": True}
        doc["flows"].append(flow)
        write_json(path, doc)
    return {"ok": True, "errors": [], "flow": flow, "duplicate": False}


@_safe
def remove_flow(path: Path, flow_id: str, *, lock_timeout: float = 10.0) -> dict:
    """Delete one flow. Removing what is already gone is fine (``removed`` False)."""
    path = Path(path)
    with file_lock(path.with_name(path.name + ".lock"), lock_timeout):
        doc = _flows_doc(path)
        left = [f for f in doc["flows"] if not (isinstance(f, dict) and str(f.get("id")) == str(flow_id))]
        removed = len(left) != len(doc["flows"])
        if removed:
            doc["flows"] = left
            write_json(path, doc)
    return {"ok": True, "errors": [], "removed": removed}


@_safe
def dismiss_hint(path: Path, hint_id: str, *, lock_timeout: float = 10.0) -> dict:
    """The user says a hint was not a deposit or withdrawal: do not show it again."""
    path = Path(path)
    with file_lock(path.with_name(path.name + ".lock"), lock_timeout):
        doc = _flows_doc(path)
        if str(hint_id) not in doc["dismissed"]:
            doc["dismissed"] = (doc["dismissed"] + [str(hint_id)])[-300:]
            write_json(path, doc)
    return {"ok": True, "errors": []}


def flow_in(flow: Mapping, cur: str, fx: Optional[float]) -> Optional[float]:
    """A flow in one currency, converted with the rate of the snapshot that first contains it."""
    k, u = flow["krw"], flow["usd"]
    if cur == KRW:
        return k if not u else None if not fx else k + u * fx
    return u if not k else None if not fx else u + k / fx


# ---------------------------------------------------------------- returns
def value_of(row: Mapping, cur: str) -> Optional[float]:
    return row.get("total_krw") if cur == KRW else row.get("total_usd")


def usable_rows(rows: Sequence[dict], cur: str, include_backfill: bool = False) -> list[dict]:
    return [r for r in rows if not r["incomplete"] and (include_backfill or r["source"] == RECORD)
            and (value_of(r, cur) or 0) > 0]


def chain(rows: Sequence[dict], flows: Sequence[dict], cur: str) -> list[dict]:
    """Time-weighted steps between consecutive usable rows: r = (V_t − F_t) / V_{t−1} − 1.

    F_t is every flow dated after the previous row and up to this one, so a gap of several days (PC off)
    or a run of skipped incomplete rows is simply one longer step. ``ret`` is None, with ``why``, when the
    step cannot be computed honestly."""
    out = []
    for a, b in zip(rows, rows[1:]):
        inside = [f for f in flows if a["date"] < f["date"] <= b["date"]]
        amounts = [flow_in(f, cur, b.get("fx")) for f in inside]
        step = {"from": a["date"], "to": b["date"], "start": value_of(a, cur), "end": value_of(b, cur),
                "flow": None, "flows": [], "ret": None, "why": ""}
        if any(x is None for x in amounts):
            step["why"] = "환율이 없어 입출금을 환산하지 못했습니다"
        else:
            step["flow"], step["flows"] = sum(amounts), [(f["date"], x) for f, x in zip(inside, amounts)]
            if step["end"] - step["flow"] <= 0:
                step["why"] = "입출금 기록이 계좌 금액보다 큽니다"
            else:
                step["ret"] = (step["end"] - step["flow"]) / step["start"] - 1
        out.append(step)
    return out


def index_of(steps: Sequence[dict], base: float = 100.0) -> list[float]:
    """Growth of 100 along the chain (one value per usable row). A step without a return stays flat."""
    out = [base]
    for s in steps:
        out.append(out[-1] * (1 + (s["ret"] or 0.0)))
    return out


def xirr_period(flows: Sequence[tuple[date, float]]) -> Optional[float]:
    """Money-weighted return over the whole span, not annualized.

    Solves Σ cf·(1+R)^(−τ) = 0 by bisection, τ = the share of the span elapsed at each cash flow.
    Investor's sign: money put in is negative, money taken out (and the final value) positive.
    None when the dates do not span a day or no rate balances the flows."""
    cf = sorted((d, v) for d, v in flows if v)
    if len(cf) < 2:
        return None
    span = (cf[-1][0] - cf[0][0]).days
    if span <= 0 or not (any(v < 0 for _, v in cf) and any(v > 0 for _, v in cf)):
        return None
    tau = [((d - cf[0][0]).days / span, v) for d, v in cf]

    def g(u: float) -> float:               # u = ln(1+R): keeps a three-day span from needing absurd rates
        return sum(v * math.exp(-u * t) for t, v in tau)

    edge = 1e-3
    while g(-edge) * g(edge) > 0:           # widen around zero so the answer nearest 0% is the one found
        edge *= 2
        if edge > 40:
            return None
    lo, hi = -edge, edge
    sign = g(lo)
    if sign == 0 or g(hi) == 0:
        return math.expm1(lo if sign == 0 else hi)
    for _ in range(200):
        mid = (lo + hi) / 2
        if (g(mid) > 0) == (sign > 0):
            lo = mid
        else:
            hi = mid
    return math.expm1((lo + hi) / 2)


def _span(flows: Sequence[tuple[date, float]]) -> int:
    days = [d for d, v in flows if v]
    return (max(days) - min(days)).days if days else 0


def xirr(flows: Sequence[tuple[date, float]]) -> Optional[float]:
    """The classic annual rate (365-day year). None when it cannot be computed."""
    r, span = xirr_period(flows), _span(flows)
    try:
        return None if r is None else (1 + r) ** (YEAR_DAYS / span) - 1
    except OverflowError:
        return None


def money_weighted(flows: Sequence[tuple[date, float]]) -> dict:
    """Annualized only when the span is a year or more; a shorter span shows the figure for the span itself."""
    r, span = xirr_period(flows), _span(flows)
    if r is None:
        return _m(reason="입출금과 평가액으로 수익률을 풀 수 없습니다")
    if span >= YEAR_DAYS:
        return _m((1 + r) ** (YEAR_DAYS / span) - 1, annualized=True, period=r, days=span)
    return _m(r, annualized=False, period=r, days=span)


def drawdowns(index: Sequence[float]) -> list[float]:
    """Each point's fall from the highest point so far (0 at a new high, negative below it)."""
    out, top = [], -math.inf
    for v in index:
        top = max(top, v)
        out.append(v / top - 1 if top > 0 else 0.0)
    return out


def max_drawdown(days: Sequence[str], index: Sequence[float]) -> dict:
    """The deepest fall, the high it fell from, the low, and the day the high was regained (None if not yet)."""
    if len(index) < 2:
        return _m(reason=NEED_TWO)
    worst, peak, at, top = 0.0, None, None, 0
    for i, v in enumerate(index):
        if v > index[top]:
            top = i
        dd = v / index[top] - 1
        if dd < worst:
            worst, peak, at = dd, top, i
    if at is None:
        return _m(0.0, peak=None, trough=None, recovered=None)
    back = next((days[j] for j in range(at + 1, len(index)) if index[j] >= index[peak]), None)
    return _m(worst, peak=days[peak], trough=days[at], recovered=back)


def current_drawdown(days: Sequence[str], index: Sequence[float]) -> dict:
    if len(index) < 2:
        return _m(reason=NEED_TWO)
    top = max(range(len(index)), key=lambda i: (index[i], i))        # the latest of equal highs
    return _m(index[-1] / index[top] - 1, peak=days[top])


def volatility(returns: Sequence[float], span_days: int) -> dict:
    """Annualized standard deviation of the step returns. The steps are not always one day apart, so the
    year is counted in steps actually recorded (steps ÷ years covered) instead of a fixed 252."""
    n = len(returns)
    if n < MIN_VOL_RETURNS:
        return _m(reason=f"수익률이 {MIN_VOL_RETURNS}개 이상 쌓여야 합니다(지금 {n}개)")
    if span_days <= 0:
        return _m(reason="기간을 알 수 없습니다")
    mean = sum(returns) / n
    sd = math.sqrt(sum((r - mean) ** 2 for r in returns) / (n - 1))
    per_year = n / (span_days / YEAR_DAYS)
    return _m(sd * math.sqrt(per_year), steps=n, per_year=per_year)


def metrics(use: Sequence[dict], steps: Sequence[dict], index: Sequence[float]) -> dict:
    """Figures for one currency from its usable rows, their steps and the growth-of-100 index."""
    names = ("period_return", "money_weighted", "max_drawdown", "current_drawdown", "best", "worst", "volatility")
    if not steps:
        return {k: _m(reason=NEED_TWO) for k in names}
    bad = next((s for s in steps if s["ret"] is None), None)
    if bad is not None:                     # one wrong flow would bend every figure: say so instead of showing them
        why = f"{_md(bad['from'])}~{_md(bad['to'])} 구간: {bad['why']} — 입출금 기록을 확인하세요"
        return {k: _m(reason=why) for k in names}
    days = [r["date"] for r in use]
    d0, d1 = date.fromisoformat(days[0]), date.fromisoformat(days[-1])
    cash = [(d0, -steps[0]["start"])] + [(date.fromisoformat(d), -x) for s in steps for d, x in s["flows"]] + [(d1, steps[-1]["end"])]
    best, worst = max(steps, key=lambda s: s["ret"]), min(steps, key=lambda s: s["ret"])
    return {"period_return": _m(index[-1] / index[0] - 1, **{"from": days[0], "to": days[-1], "days": (d1 - d0).days}),
            "money_weighted": money_weighted(cash),
            "max_drawdown": max_drawdown(days, index),
            "current_drawdown": current_drawdown(days, index),
            "best": _m(best["ret"], **{"from": best["from"], "to": best["to"]}),
            "worst": _m(worst["ret"], **{"from": worst["from"], "to": worst["to"]}),
            "volatility": volatility([s["ret"] for s in steps], (d1 - d0).days)}


# ---------------------------------------------------------------- flow hints
def _unexplained(prev: Mapping, cur: Mapping) -> Optional[float]:
    """total_t − (cash_{t−1} + Σ shares_{t−1} × price_t), in KRW at day t's rate.

    What yesterday's account would be worth at today's prices, against what it is worth: the difference
    is money that came in or went out — or a dividend, a fee, or a trade away from the close. A position
    that is gone today is valued at its previous price (the sale left that much in cash)."""
    fx, total = cur.get("fx"), cur.get("total_krw")
    cash_krw, cash_usd = prev.get("cash_krw"), prev.get("cash_usd")
    if not fx or total is None or cash_krw is None or cash_usd is None:
        return None
    now = {p["key"]: _f(p.get("price")) for p in cur["positions"]}
    expected = cash_krw + cash_usd * fx
    for p in prev["positions"]:
        shares, px = _f(p.get("shares")), now.get(p["key"]) or _f(p.get("price"))
        if shares is None or px is None:
            return None
        expected += shares * px * (fx if p["key"].startswith("US:") else 1.0)
    return total - expected


def flow_hints(rows: Sequence[dict], flows: Sequence[dict], dismissed: Iterable[str] = ()) -> list[dict]:
    """Possible deposits or withdrawals the user has not recorded, newest first.

    ``rows`` are the usable recorded rows. A hint appears when the unexplained change between two of
    them, less the flows already recorded for that interval, is at least max(50,000 KRW, 0.5% of the
    account). It is only a hint: the user confirms it or says it was not a flow."""
    gone, out = set(dismissed), []
    for a, b in zip(rows, rows[1:]):
        gap = _unexplained(a, b)
        if gap is None or not a.get("total_krw"):
            continue
        known = sum(flow_in(f, KRW, b["fx"]) for f in flows if a["date"] < f["date"] <= b["date"])
        rest = gap - known
        if abs(rest) < max(HINT_MIN_KRW, HINT_MIN_SHARE * a["total_krw"]):
            continue
        amount = int(round(rest))
        hid = f"hint-{b['date']}-{amount}"
        if hid in gone:
            continue
        kind, span = "deposit" if amount > 0 else "withdrawal", f"{_md(a['date'])}~{_md(b['date'])}"
        if known:                           # a recorded flow that the account does not show: wrong date or amount more often than a second flow
            text = (f"{span} 사이에 적어 둔 입출금 {round(known):+,}원을 빼고도 {amount:+,}원이 남습니다. "
                    "적은 날짜와 금액이 맞는지 먼저 확인하세요(밤 9시 기록 뒤의 입출금은 다음 날 날짜).")
        else:
            text = (f"{span} 사이에 시세로 설명되지 않는 {amount:+,}원이 있습니다. {'입금' if amount > 0 else '출금'}이었다면 기록하세요. "
                    "배당·수수료·종가와 다른 값에 한 매매도 여기에 잡히니 확인하고 누르세요.")
        out.append({"id": hid, "from": a["date"], "to": b["date"], "krw": amount, "kind": kind, "share": rest / a["total_krw"],
                    "known": known, "text": text})
    return out[::-1]


# ---------------------------------------------------------------- index comparison
def closes(obj) -> list[tuple[date, float]]:
    """What a provider returned (a frame with ``close``, a series, a mapping or pairs) as sorted (date, close)."""
    if obj is None:
        return []
    if hasattr(obj, "columns"):
        obj = obj["close"]
    out = {}
    for k, v in (obj.items() if hasattr(obj, "items") else obj):
        d, x = _day(k), _f(v)
        if d is not None and x is not None and x > 0:
            out[d] = x
    return sorted(out.items())


def _last_session(market: Optional[str], limit: date) -> date:
    """The last day on or before ``limit`` that should have a close (weekdays for the exchange rate)."""
    d = limit
    for _ in range(15):
        if (d.weekday() < 5) if market is None else mh.is_trading_day(market, d):
            return d
        d -= timedelta(days=1)
    return limit


def close_on(series: Sequence[tuple[date, float]], market: Optional[str], limit: date) -> Optional[float]:
    """The close of the last session on or before ``limit``.

    None when the series ends before the session that should exist by then: yesterday's close must not
    pass for today's just because the download is old."""
    if not series or series[-1][0] < _last_session(market, limit):
        return None
    i = bisect.bisect_right(series, (limit, math.inf)) - 1
    return series[i][1] if i >= 0 else None


def index_values(day: date, kospi: Sequence, sp500: Sequence) -> tuple[Optional[float], Optional[float]]:
    """(KOSPI, S&P 500) for a snapshot of Korean date ``day`` taken at 21:00: Korea has closed for the day,
    the US has not opened, so the S&P 500 close is the one of the last US session *before* that date."""
    return close_on(kospi, "KR", day), close_on(sp500, "US", day - timedelta(days=1))


def _years(first: date) -> int:
    return max(1, math.ceil((date.today() - first).days / 365.25) + 1)


def kospi_closes(first: date):
    from . import benchmark

    return benchmark.index_prices("KR", years=_years(first), max_age_days=INDEX_MAX_AGE_DAYS)


def sp500_closes(first: date):
    from . import benchmark

    return benchmark.index_prices("US", years=_years(first), max_age_days=INDEX_MAX_AGE_DAYS)


def usdkrw_closes(first: date):
    from .data import prices

    df = prices.get_prices("US", "KRW=X", years=_years(first), max_age_days=INDEX_MAX_AGE_DAYS)
    return [(d, v) for d, v in closes(df) if 500 < v < 5000]        # a wrong symbol or unit must not rescale anything


def load_indices(first: date, *, kospi=None, sp500=None, usdkrw=None, timeout: float = INDEX_TIMEOUT_SEC) -> dict:
    """{"kospi", "sp500", "usdkrw"}: sorted (date, close) lists. Never raises.

    Each argument is a provider ``fn(first_date)``, or data it already returned. A provider that fails,
    returns nothing or is still running after ``timeout`` gives an empty list (its download goes on in
    the background and is in the price cache next time)."""
    todo = {"kospi": kospi_closes if kospi is None else kospi, "sp500": sp500_closes if sp500 is None else sp500,
            "usdkrw": usdkrw_closes if usdkrw is None else usdkrw}
    out: dict[str, list] = {k: [] for k in todo}
    calls = {k: v for k, v in todo.items() if callable(v)}
    for k, v in todo.items():
        if k not in calls:
            try:
                out[k] = closes(v)
            except Exception:  # noqa: BLE001 — a missing index only removes the comparison
                log.warning("index data unreadable: %s", k)
    if calls:
        ex = ThreadPoolExecutor(max_workers=len(calls), thread_name_prefix="equity-index")
        jobs = {ex.submit(fn, first): k for k, fn in calls.items()}
        done, _late = wait(jobs, timeout=timeout)
        ex.shutdown(wait=False, cancel_futures=True)
        for job in done:
            try:
                out[jobs[job]] = closes(job.result())
            except Exception as e:  # noqa: BLE001
                log.warning("index provider failed %s: %s", jobs[job], e.__class__.__name__)
    return out


# ---------------------------------------------------------------- backfill from git history
def _git(repo: Path, *args: str, timeout: float = 60.0) -> str:
    try:
        r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, timeout=timeout)
    except FileNotFoundError:
        raise ValueError("git을 찾을 수 없습니다") from None
    except subprocess.TimeoutExpired:
        raise ValueError("git이 응답하지 않습니다") from None
    if r.returncode != 0:
        raise ValueError("git 오류: " + r.stderr.decode("utf-8", "replace").strip()[:200])
    return r.stdout.decode("utf-8-sig", "replace")


def backfill_from_git(repo_dir, rel_path: str = "data/account_state.json") -> dict:
    """Rebuild past ``{date, total_usd}`` rows from the commits of the daily account-state file.

    That file is overwritten every night; its git history still has each day
    (``{"date": "2026-12-28", "total_usd": 10000, ...}``). The newest commit of a date wins. Rows are
    marked ``source: "backfill"`` and carry no positions and no cash: the cash in them was typed by hand
    and deposits are unknown, so the report draws them but leaves them out of the return figures.
    Returns {"ok", "errors", "rows" (oldest first), "commits", "skipped"} and never raises."""
    repo, rel = Path(repo_dir), str(rel_path).replace("\\", "/")
    try:
        log_text = _git(repo, "log", "--format=%H", "--", rel)
    except ValueError as e:
        return {"ok": False, "errors": [str(e)], "rows": [], "commits": 0, "skipped": 0}
    shas = [s for s in log_text.split() if s]
    rows: dict[str, dict] = {}
    skipped = 0
    for sha in shas:                        # newest first
        try:
            obj = json.loads(_git(repo, "show", f"{sha}:{rel}"))
            d, total = _day(obj.get("date")), _f(obj.get("total_usd"))
        except (ValueError, AttributeError):    # the file was deleted or broken in that commit
            skipped += 1
            continue
        if d is None or total is None or total <= 0:
            skipped += 1
            continue
        if d.isoformat() in rows:
            continue
        left_out = [str(x) for x in obj.get("skipped") or []] if isinstance(obj.get("skipped"), list) else []
        rows[d.isoformat()] = {"v": 1, "date": d.isoformat(), "source": BACKFILL, "total_usd": total, "commit": sha[:12],
                               "incomplete": [f"가격 없는 종목이 합계에서 빠짐: {', '.join(left_out)}"] if left_out else []}
    return {"ok": True, "errors": [], "rows": [rows[d] for d in sorted(rows)], "commits": len(shas), "skipped": skipped}


# ---------------------------------------------------------------- report
def _empty_report(mode: str, errors: Sequence[str]) -> dict:
    none = {k: _m(reason=NEED_TWO) for k in ("period_return", "money_weighted", "max_drawdown", "current_drawdown",
                                             "best", "worst", "volatility")}
    return {"ok": not errors, "errors": list(errors), "mode": mode, "include_backfill": False,
            "days": {"all": 0, "usable": 0, "incomplete": 0, "backfill": 0, "bad_lines": 0}, "last": None, "points": [],
            "series": {c: {"base": None, "rows": []} for c in CURRENCIES}, "drawdown": {c: [] for c in CURRENCIES},
            "metrics": {c: {**none, "vs": {}} for c in CURRENCIES}, "flows": [], "hints": [], "notes": [],
            "indexes": {n: True for n in INDEXES}}


def report(equity_path: Path, flows_path: Path, *, mode: str = "", include_backfill: bool = False,
           kospi=None, sp500=None, usdkrw=None, index_timeout: float = INDEX_TIMEOUT_SEC) -> dict:
    """Everything the screen and the CLI show, as a plain dict. Never raises: ``ok`` False with ``errors``.

    points    every stored day (for the amount view): {date, krw, usd, kind: record|backfill|incomplete, why}
    series    per currency: the account against KOSPI and the S&P 500, all 100 on ``base`` (the first usable
              day on which every available index has a value). Backfilled days before it are drawn
              backwards from there by plain value ratio and marked kind "backfill".
    drawdown  per currency: {date, dd} on the flow-adjusted account index
    metrics   per currency: each {"value", "reason", ...}, value None when there is not enough data
    flows     recorded flows with ``used`` (inside the measured span) and their KRW amount
    hints     possible unrecorded flows; notes  short Korean sentences about what was left out and why
    indexes   {name: False} for an index that was asked for and could not be read (callers may retry sooner)
    ``kospi``/``sp500``/``usdkrw``: providers ``fn(first_date)`` or ready data; default = the price cache."""
    try:
        return _report(Path(equity_path), Path(flows_path), mode, include_backfill, kospi, sp500, usdkrw, index_timeout)
    except StoreError as e:
        return _empty_report(mode, [str(e)])
    except Exception as e:  # noqa: BLE001 — the page must open even when a record is odd
        log.exception("equity report failed")
        return _empty_report(mode, [f"{e.__class__.__name__}: {e}"])


def _report(equity_path: Path, flows_path: Path, mode: str, include_backfill: bool, kospi, sp500, usdkrw,
            index_timeout: float) -> dict:
    rows, bad_lines = read_history(equity_path)
    doc = _flows_doc(flows_path)
    flows = sorted((c for c in map(_clean_flow, doc["flows"]) if c), key=lambda f: (f["date"], f["id"]))
    out = _empty_report(mode, [])
    out["include_backfill"] = bool(include_backfill)
    notes: list[str] = []
    recorded = [r for r in rows if r["source"] == RECORD]
    complete = [r for r in rows if not r["incomplete"]]

    # index closes for the days that can be drawn; the exchange-rate history fills backfilled days
    idx = {"kospi": [], "sp500": [], "usdkrw": []}
    if len(complete) >= 2:
        idx = load_indices(date.fromisoformat(complete[0]["date"]), kospi=kospi, sp500=sp500, usdkrw=usdkrw, timeout=index_timeout)
        out["indexes"] = {n: bool(idx[n]) for n in INDEXES}
    ref: dict[str, dict] = {}
    for r in rows:
        d = date.fromisoformat(r["date"])
        if r["fx"] is None and r["source"] == BACKFILL:
            r["fx"] = close_on(idx["usdkrw"], None, d)
        if r["total_krw"] is None and r["fx"]:
            r["total_krw"] = r["total_usd"] * r["fx"]
        k, s = index_values(d, idx["kospi"], idx["sp500"])
        fx = r["fx"]
        ref[r["date"]] = {KRW: {"kospi": k, "sp500": s * fx if s and fx else None},
                          USD: {"kospi": k / fx if k and fx else None, "sp500": s}}

    out["points"] = [{"date": r["date"], "krw": r["total_krw"], "usd": r["total_usd"],
                      "kind": "incomplete" if r["incomplete"] else r["source"], "why": list(r["incomplete"])} for r in rows]
    last = (recorded or rows or [None])[-1]
    if last is not None:
        out["last"] = {k: last.get(k) for k in ("date", "at", "fx", "cash_krw", "cash_usd", "stock_usd", "total_usd", "total_krw")}
        out["last"].update(kind=last["source"], incomplete=list(last["incomplete"]))

    use = {c: usable_rows(rows, c, include_backfill) for c in CURRENCIES}
    for c in CURRENCIES:
        steps = chain(use[c], flows, c)
        index = index_of(steps) if use[c] else []
        out["metrics"][c] = {**metrics(use[c], steps, index), "vs": {}}
        out["drawdown"][c] = [{"date": r["date"], "dd": dd} for r, dd in zip(use[c], drawdowns(index))]
        out["series"][c], out["metrics"][c]["vs"] = _series(rows, use[c], index, ref, c, include_backfill)
        for s in steps:
            if s["ret"] is None:
                notes.append(f"{_md(s['from'])}~{_md(s['to'])} 구간({'원화' if c == KRW else '달러'}): {s['why']}. 입출금 기록을 확인하세요.")

    main = use[KRW]
    span = (main[0]["date"], main[-1]["date"]) if main else None
    for f in flows:
        at = next((r for r in main if r["date"] >= f["date"]), main[-1] if main else None)
        used = bool(span) and span[0] < f["date"] <= span[1]
        why = "" if used else "첫 기록보다 앞이라 계산에 쓰이지 않습니다" if span and f["date"] <= span[0] else "다음 기록부터 반영됩니다"
        out["flows"].append({**f, "amount_krw": flow_in(f, KRW, at["fx"] if at else None), "used": used, "why": why})
    out["hints"] = flow_hints(usable_rows(rows, KRW), flows, doc["dismissed"])

    n_back, n_inc = sum(r["source"] == BACKFILL for r in rows), sum(bool(r["incomplete"]) for r in recorded)
    out["days"] = {"all": len(rows), "usable": len(main), "incomplete": n_inc, "backfill": n_back, "bad_lines": bad_lines}
    if n_back:
        notes.append(f"예전 기록에서 되살린 {n_back}일은 현금이 손으로 적은 값이고 입출금을 알 수 없습니다. "
                     + ("요청대로 수익률 계산에 넣었지만 정확하지 않습니다." if include_backfill else "곡선에는 점선으로 그리고 수익률 계산에서는 뺐습니다."))
    if n_inc:
        why = _unique(x.split(":")[0] for r in recorded for x in r["incomplete"])
        notes.append(f"합계가 온전하지 않은 {n_inc}일({', '.join(why[:3])})은 수익률 계산에서 건너뛰었습니다.")
    have = {r["date"] for r in rows}
    between = [date.fromisoformat(a["date"]) + timedelta(days=n) for a, b in zip(main, main[1:])
               for n in range(1, (date.fromisoformat(b["date"]) - date.fromisoformat(a["date"])).days)]
    gap = sum(d.weekday() < 5 and d.isoformat() not in have for d in between)
    if gap:
        notes.append(f"기록이 없는 평일 {gap}일(PC가 꺼져 있던 날 등)은 앞뒤 기록을 한 구간으로 이어 계산했습니다.")
    if len(complete) >= 2:
        for name, label in (("kospi", "KOSPI"), ("sp500", "S&P 500")):
            if not idx[name]:
                notes.append(f"{label} 자료를 읽지 못해 비교에서 뺐습니다.")
    if bad_lines:
        notes.append(f"기록 파일에서 읽을 수 없는 줄 {bad_lines}개를 건너뛰었습니다.")
    out["notes"] = _unique(notes)
    return out


def _series(rows: Sequence[dict], use: Sequence[dict], index: Sequence[float], ref: Mapping, cur: str,
            include_backfill: bool) -> tuple[dict, dict]:
    """(the rebased series for one currency, the account-against-index comparison)."""
    if not use:
        return {"base": None, "rows": []}, {}
    pts = [(r, lv) for r, lv in zip(use, index)]
    if not include_backfill:                # draw earlier backfilled days backwards from the first usable day
        level, nxt, left = index[0], value_of(use[0], cur), []
        for r in reversed([r for r in rows if r["source"] == BACKFILL and not r["incomplete"]
                           and r["date"] < use[0]["date"] and (value_of(r, cur) or 0) > 0]):
            level, nxt = level * value_of(r, cur) / nxt, value_of(r, cur)
            left.append((r, level))
        pts = left[::-1] + pts
    start = len(pts) - len(use)
    names = [n for n in INDEXES if any(ref[r["date"]][cur][n] for r in use)]
    base = next((i for i in range(start, len(pts)) if all(ref[pts[i][0]["date"]][cur][n] for n in names)), None)
    if base is None:                        # no day has every index: compare with none rather than shift the base per line
        names, base = [], start
    b_row, b_level = pts[base]
    out_rows = []
    for r, lv in pts:
        row = {"date": r["date"], "kind": r["source"], "account": lv / b_level * 100.0}
        for n in INDEXES:
            v, v0 = ref[r["date"]][cur][n], ref[b_row["date"]][cur][n]
            row[n] = v / v0 * 100.0 if n in names and v and v0 else None
        out_rows.append(row)
    vs = {}
    for n in INDEXES:
        if n not in names:
            vs[n] = _m(reason="지수 자료가 없습니다")
            continue
        end = next((x for x in reversed(out_rows[base:]) if x[n] is not None), None)
        if end is None or end["date"] == b_row["date"]:
            vs[n] = _m(reason="비교할 날이 이틀 이상 쌓여야 합니다")
            continue
        acct, bench = end["account"] / 100.0 - 1, end[n] / 100.0 - 1
        vs[n] = _m(acct - bench, account=acct, index=bench, **{"from": b_row["date"], "to": end["date"]})
    return {"base": b_row["date"], "rows": out_rows}, vs
