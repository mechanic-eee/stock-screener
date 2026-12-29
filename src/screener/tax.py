"""해외주식 양도소득세 계산에 가깝게 맞춘 실현손익 — 순수 함수(파일·네트워크·시계를 직접 읽지 않는다).

참고용이며 세무 자문이 아니다. 신고는 증권사 자료가 기준이다. 규칙의 출처와 근사는 docs/세금-원장.md.

원장 한 줄(realized_ledger.json 의 trades)
    date(그 시장의 체결일), ticker, name, market("US"|"KR"), qty, buy(주당 평균 원가), sell(수수료를 떼기 전 체결가), note
    있으면 쓰는 칸: fee·tax(그 매도에 증권사가 뗀 금액), settle_date(증권사 결제일, 한국 날짜),
    buy_date(매수 체결일), buy_fx(매수 결제일 환율 — buy_date보다 먼저 쓴다), buy_fee(매수 수수료)

계산
- 매도 금액은 매도 결제일 환율로, 원가는 매수 결제일 환율로 원화로 바꾼다. 수수료·세금은 뺀다.
- 귀속 연도는 결제일로 정한다. 증권사 결제일이 없으면 체결일에서 추정하고 그 줄에 표시한다.
- 해외(US)만 더해 250만원을 빼고 22%를 곱한다. 손실은 다음 해로 넘기지 않는다. 국내(KR)는 보여 주기만 한다.

환율은 ``fx_on(날짜) -> 환율 | None``으로 받는다(그 날짜에 쓸 환율. 만드는 곳은 screener/fx.py).
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Callable, Iterable, Optional

from .fx import sane
from .trading import market_hours as mh

EXEMPTION_KRW = 2_500_000
TAX_RATE = 0.22
DISCLAIMER = "참고용입니다. 신고는 증권사 자료가 기준입니다."
_WEEKDAY = "월화수목금토일"

# 한 줄이 근사로 계산된 이유: (짧은 이름, 풀어 쓴 설명). 이 순서대로 보인다.
FLAGS: dict[str, tuple[str, str]] = {
    "settle_est": ("결제일 추정", "증권사 결제일 기록이 없어 체결일에서 계산했습니다. 하루쯤 다를 수 있습니다."),
    "fx_missing": ("환율 없음", "매도 결제일 환율을 구하지 못해 최근 환율로 바꿨습니다."),
    "buy_fx_same": ("매수 환율 모름", "매수일 기록이 없어 원가도 매도 결제일 환율로 바꿨습니다. 그동안 환율이 움직여 생긴 손익은 빠집니다."),
    "buy_fx_missing": ("매수 환율 없음", "매수 결제일 환율을 구하지 못해 원가를 매도 환율로 바꿨습니다."),
    "no_fee": ("수수료 기록 없음", "수수료·세금 기록이 없어 빼지 못했습니다. 이익이 조금 크게 잡힙니다."),
    "no_cost": ("원가 없음", "매수 평단이 비어 있어 0으로 계산했습니다. 매도 금액 전부가 이익으로 잡힙니다."),
}
NOTE_FX = "환율은 결제일 전 마지막 시장 종가입니다. 은행이 고시하는 매매기준율과 조금 다릅니다."
NOTE_COST = "원가는 장부의 평균 매수가입니다. 여러 번 나눠 샀어도 매수 환율은 하나만 반영됩니다."


# ---------------------------------------------------------------- 읽기·형식
def _day(v) -> Optional[date]:
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    try:
        return date.fromisoformat(str(v).strip()[:10])
    except ValueError:
        return None


def _num(v) -> Optional[float]:
    """사람이 적은 숫자("1,200")도 읽는다. 읽을 수 없으면 None."""
    try:
        f = None if v is None or isinstance(v, bool) else float(str(v).replace(",", ""))
    except ValueError:
        return None
    return f if f is not None and f == f and abs(f) != float("inf") else None


def won(v: float, sign: bool = False) -> str:
    r = round(v)
    return ("−" if r < 0 else "+" if sign and r > 0 else "") + f"{abs(r):,}원"


def usd(v: float, sign: bool = False) -> str:
    r = round(v, 2)
    return ("−" if r < 0 else "+" if sign and r > 0 else "") + f"${abs(r):,.2f}"


def _md(d: date) -> str:
    return f"{d.month}/{d.day}({_WEEKDAY[d.weekday()]})"


# ---------------------------------------------------------------- 결제일
def _next_trading_day(market: str, d: date) -> date:
    for _ in range(30):
        d += timedelta(days=1)
        if mh.is_trading_day(market, d):
            return d
    raise RuntimeError(f"{market}: 30일 안에 거래일이 없습니다(휴장일 표 확인)")


def _kr_year_end_closure(d: date) -> bool:
    """거래소 연말 휴장일(그해 마지막 평일)인가. 증시만 쉬고 은행은 연다."""
    last = date(d.year, 12, 31)
    while last.weekday() >= 5:
        last -= timedelta(days=1)
    return d == last and d in mh.KR_HOLIDAYS


def _kr_settles(d: date) -> bool:
    """해외주식 대금이 한국에서 결제되는 날인가(은행 영업일로 본다)."""
    return d.weekday() < 5 and (d not in mh.KR_HOLIDAYS or _kr_year_end_closure(d))


def estimate_settle_date(market: str, trade_date: date) -> date:
    """체결일 → 결제일(한국 날짜) 추정.

    US: 체결일 다음 미국 거래일(T+1)의 하루 뒤. 그날이 주말·한국 휴일이면 다음 영업일로 민다
        (연말 휴장일은 증시만 쉬므로 결제일로 본다). 2026-12-28 체결 → 2026-12-30.
    KR: 체결일에서 한국 거래일로 이틀 뒤(T+2).
    증권사가 준 결제일이 있으면 그것을 쓴다(``settle_of``). 휴장일 표(2026~2028) 밖은 주말만 본다."""
    if market == "KR":
        return _next_trading_day("KR", _next_trading_day("KR", trade_date))
    if market != "US":
        raise ValueError(f"unknown market: {market!r}")
    d = _next_trading_day("US", trade_date) + timedelta(days=1)
    while not _kr_settles(d):
        d += timedelta(days=1)
    return d


def settle_of(trade: dict) -> Optional[tuple[date, bool]]:
    """(결제일, 추정인가). 줄의 settle_date가 언제나 이긴다. 날짜·시장을 읽을 수 없으면 None."""
    market, traded = _market(trade), _day(trade.get("date"))
    if market is None or traded is None:
        return None
    given = _day(trade.get("settle_date"))
    return (given, False) if given else (estimate_settle_date(market, traded), True)


def _market(trade: dict) -> Optional[str]:
    m = str(trade.get("market") or "US").strip().upper()
    return m if m in ("US", "KR") else None


def _us_days_until(first: date, last: date) -> list[date]:
    return [d for d in (first + timedelta(days=i) for i in range((last - first).days + 1)) if mh.is_trading_day("US", d)]


def year_end_deadline(year: int, today: Optional[date] = None) -> dict:
    """그해 귀속으로 잡히는 마지막 미국 거래일(추정). 증권사마다 다를 수 있다.

    미국 D일 장은 한국시간 D일 밤에 열려 D+1일 아침에 끝난다. ``today``(한국 날짜)를 주면
    남은 미국 거래일 수(오늘 포함)와 지났는지도 담는다. 2026년은 12-29."""
    d = date(year, 12, 31)
    while not (mh.is_trading_day("US", d) and estimate_settle_date("US", d).year == year):
        d -= timedelta(days=1)
    out = {"year": year, "date": d.isoformat(), "settle_date": estimate_settle_date("US", d).isoformat(),
           "label": f"미국 {_md(d)} 장",
           "window": f"한국시간 {_md(d)} 밤 ~ {_md(d + timedelta(days=1))} 아침 체결분까지",
           "last_days": [x.isoformat() for x in _us_days_until(d - timedelta(days=14), d)[-5:]],
           "days_left": None, "passed": None}
    if today is not None:
        out["days_left"], out["passed"] = len(_us_days_until(today, d)), today > d
    return out


# ---------------------------------------------------------------- 한 줄
def _rate(fx_on: Optional[Callable], d: date) -> Optional[float]:
    return sane(fx_on(d)) if fx_on is not None else None


def compute_row(trade: dict, *, fx_on: Optional[Callable] = None, fallback_fx: Optional[float] = None,
                single_fx: Optional[float] = None) -> Optional[dict]:
    """원장 한 줄 → 계산한 줄. 날짜나 시장을 읽을 수 없으면 None.

    ``single_fx``를 주면 매도·매수 모두 그 환율 하나로 바꾼다(줄마다의 환율 표시는 하지 않는다)."""
    if not isinstance(trade, dict):
        return None
    when = settle_of(trade)
    if when is None:
        return None
    (settle, estimated), market, traded = when, _market(trade), _day(trade.get("date"))
    flags = ["settle_est"] if estimated else []
    qty, sell, buy = _num(trade.get("qty")) or 0.0, _num(trade.get("sell")) or 0.0, _num(trade.get("buy"))
    if buy is None:
        buy = 0.0
        flags.append("no_cost")
    paid = [_num(trade.get(k)) for k in ("fee", "tax")]
    fee, buy_fee = sum(x or 0.0 for x in paid), _num(trade.get("buy_fee")) or 0.0
    if all(x is None for x in paid):
        flags.append("no_fee")
    proceeds, cost = sell * qty, buy * qty + buy_fee
    gain = proceeds - cost - fee
    fx_sell = fx_buy = buy_settle = None
    if market == "KR":
        gain_krw, fees_krw = gain, fee + buy_fee
    else:
        bought = _day(trade.get("buy_date"))
        if bought is not None and bought <= traded:
            buy_settle = estimate_settle_date("US", bought)
        if single_fx is not None:
            fx_sell = fx_buy = float(single_fx)
        else:
            fx_sell = _rate(fx_on, settle)
            if fx_sell is None:
                fx_sell = sane(fallback_fx)
                if fx_sell is None:
                    raise ValueError("fallback_fx(환율을 못 구했을 때 쓸 값)는 500~5000 사이여야 합니다")
                flags.append("fx_missing")
            fx_buy = sane(trade.get("buy_fx"))
            if fx_buy is None and buy_settle is not None:
                fx_buy = _rate(fx_on, buy_settle)
                if fx_buy is None:
                    fx_buy = fx_sell
                    flags.append("buy_fx_missing")
            elif fx_buy is None:
                fx_buy = fx_sell
                flags.append("buy_fx_same")
        gain_krw = proceeds * fx_sell - cost * fx_buy - fee * fx_sell
        fees_krw = fee * fx_sell + buy_fee * fx_buy
    return {
        "date": traded.isoformat(), "settle_date": settle.isoformat(), "settle_estimated": estimated, "year": settle.year,
        "ticker": str(trade.get("ticker") or "?"), "name": str(trade.get("name") or trade.get("ticker") or "?"),
        "market": market, "qty": int(qty) if qty == int(qty) else qty, "buy": buy, "sell": sell,
        "gain": gain, "pct": gain / cost * 100.0 if cost > 0 else None, "fees": fee + buy_fee,
        "fx_sell": fx_sell, "fx_buy": fx_buy, "buy_settle_date": buy_settle.isoformat() if buy_settle else None,
        "gain_krw": gain_krw, "fees_krw": fees_krw,
        "flags": [f for f in FLAGS if f in flags], "note": str(trade.get("note") or ""),
    }


# ---------------------------------------------------------------- 한 해
def cumulative(rows: Iterable[dict]) -> list[dict]:
    """결제일 순서의 누적 실현 손익(원). taxable_krw는 해외(과세 대상)만, all_krw는 국내까지."""
    out, taxable, everything = [], 0.0, 0.0
    for r in sorted(rows, key=lambda r: (r["settle_date"], r["date"])):
        everything += r["gain_krw"]
        taxable += r["gain_krw"] if r["market"] == "US" else 0.0
        out.append({"date": r["settle_date"], "name": r["name"], "ticker": r["ticker"], "market": r["market"],
                    "gain_krw": r["gain_krw"], "taxable_krw": taxable, "all_krw": everything})
    return out


def _outside_table(rows: list[dict]) -> bool:
    return any(r["settle_estimated"] and not mh.KR_COVERAGE_FROM <= date.fromisoformat(r["settle_date"]) <= mh.KR_COVERAGE_UNTIL
               for r in rows)


def report(trades: Iterable, year: Optional[int] = None, *, fx_on: Optional[Callable] = None,
           fallback_fx: Optional[float] = None, single_fx: Optional[float] = None, today: Optional[date] = None) -> dict:
    """원장 전체 → 한 해의 보고서(화면과 CLI가 함께 쓴다).

    ``year``가 없으면 기록이 있는 가장 최근 귀속 연도(기록이 없으면 ``today``의 해).
    ``fx_on``이 환율을 주지 못한 줄은 ``fallback_fx``로 바꾸고 표시한다. ``single_fx``는 환율 하나로 전부.

    반환: year, years(기록이 있는 귀속 연도, 최근부터), rows, totals, approx(근사 이유별 건수),
    series(누적), deadline, notes(언제나 해당하는 근사), skipped(읽지 못해 뺀 줄 수), disclaimer."""
    if single_fx is not None and sane(single_fx) is None:
        raise ValueError("single_fx는 500~5000 사이의 원/달러 환율이어야 합니다")
    every, skipped = [], 0
    for t in trades or []:
        r = compute_row(t, fx_on=fx_on, fallback_fx=fallback_fx, single_fx=single_fx)
        if r is None:
            skipped += 1
        else:
            every.append(r)
    years = sorted({r["year"] for r in every}, reverse=True)
    if year is None:
        year = years[0] if years else today.year if today else None
    rows = sorted((r for r in every if r["year"] == year), key=lambda r: (r["settle_date"], r["date"]))
    us, kr = [r for r in rows if r["market"] == "US"], [r for r in rows if r["market"] == "KR"]
    us_krw = sum(r["gain_krw"] for r in us)
    taxable = max(0.0, us_krw - EXEMPTION_KRW)
    kr_krw = sum(r["gain_krw"] for r in kr)
    totals = {
        "us_total_usd": sum(r["gain"] for r in us), "us_total_krw": us_krw, "kr_total_krw": kr_krw,
        "realized_krw": us_krw + kr_krw, "taxable_krw": taxable, "est_tax_krw": taxable * TAX_RATE,
        "exemption_left_krw": EXEMPTION_KRW - us_krw,       # 음수면 공제를 넘었다. 손실이면 그만큼 여유가 늘어난다
        "us_fees_usd": sum(r["fees"] for r in us), "us_fees_krw": sum(r["fees_krw"] for r in us),
        "kr_fees_krw": sum(r["fees_krw"] for r in kr), "n_rows": len(rows), "n_us": len(us), "n_kr": len(kr),
        "n_approx": sum(bool(r["flags"]) for r in rows),
    }
    approx = [{"code": c, "label": FLAGS[c][0], "why": FLAGS[c][1], "count": n}
              for c in FLAGS for n in [sum(c in r["flags"] for r in rows)] if n]
    notes = [f"환율 하나({single_fx:,.0f}원)로 전부 계산했습니다. 건별 결제일 환율이 아닙니다." if single_fx is not None else NOTE_FX, NOTE_COST]
    if _outside_table(rows):
        notes.append(f"한국 휴장일 표가 {mh.KR_COVERAGE_FROM.year}~{mh.KR_COVERAGE_UNTIL.year}년만 있어, 그 밖의 결제일 추정은 주말만 봅니다.")
    if skipped:
        notes.append(f"날짜나 시장을 읽을 수 없는 줄 {skipped}건은 뺐습니다.")
    return {"year": year, "years": years, "rows": rows, "totals": totals, "approx": approx, "series": cumulative(rows),
            "deadline": year_end_deadline(year, today) if year else None, "notes": notes, "skipped": skipped,
            "single_fx": single_fx, "disclaimer": DISCLAIMER}


# ---------------------------------------------------------------- 12월 알림
def notice_due(today: date) -> bool:
    """오늘(한국 날짜) 12월 알림을 보내는 날인가: 12월 1일부터 귀속 마감일까지의 매주 월요일,
    그리고 마지막 미국 거래일 다섯 번째 전날부터 마감일까지는 매일."""
    if today.month != 12:
        return False
    dl = year_end_deadline(today.year)
    return today <= date.fromisoformat(dl["date"]) and (today.weekday() == 0 or today.isoformat() >= dl["last_days"][0])


def tax_line(totals: dict) -> str:
    """공제까지 남은 금액 또는 예상 세금 한 줄."""
    if totals["exemption_left_krw"] >= 0:
        return (f"공제 {EXEMPTION_KRW // 10_000:,}만원까지 {won(totals['exemption_left_krw'])} 남았습니다. "
                "지금까지 예상 세금 0원")
    return (f"공제 {EXEMPTION_KRW // 10_000:,}만원을 넘었습니다. 넘은 {won(totals['taxable_krw'])}의 "
            f"{TAX_RATE * 100:.0f}% = 예상 세금 {won(totals['est_tax_krw'])}")


def december_notice(rep: dict, today: date) -> Optional[str]:
    """12월 알림 문구. 보내는 날이 아니거나 올해 보고서가 아니면 None."""
    if rep.get("year") != today.year or not notice_due(today):
        return None
    t, dl = rep["totals"], year_end_deadline(today.year, today)
    left = "오늘 밤 장이 마지막입니다" if today.isoformat() == dl["date"] else f"남은 미국 거래일 {dl['days_left']}일"
    lines = [f"🧾 해외주식 세금 점검 — {today.year}년 귀속 (참고용)",
             f"• 올해 실현 손익(해외): {won(t['us_total_krw'], sign=True)} ({usd(t['us_total_usd'], sign=True)}, 매도 {t['n_us']}건)"]
    if t["n_kr"]:
        lines.append(f"• 국내 {won(t['kr_total_krw'], sign=True)}은 세금 계산에서 뺍니다(비과세)")
    lines += [f"• {tax_line(t)}",
              f"• 올해 귀속 마감(추정): {dl['label']}, {dl['window']}. {left}",
              "• 손실은 내년으로 넘어가지 않습니다. 올해 낸 이익과 손실만 서로 상쇄됩니다"]
    if t["n_approx"]:
        lines.append(f"• 근사로 계산한 매도 {t['n_approx']}건 포함(" + ", ".join(f"{a['label']} {a['count']}" for a in rep["approx"]) + ")")
    lines.append("마감은 증권사마다 다릅니다. 증권사 공지를 확인하세요. " + DISCLAIMER)
    return "\n".join(lines)
