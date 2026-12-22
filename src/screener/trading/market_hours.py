"""KR/US 정규장 세션과 휴장일 — 순수 함수(시계를 직접 부르지 않는다).

모든 함수는 tz-aware ``datetime``을 받는다. "날짜"는 항상 그 시장의 현지 거래일이다.

한계
- KR은 2026~2028 정적 표다. 표 밖 날짜는 주말만 휴장으로 보고 ``coverage_warning``이 경고한다.
  임시공휴일(정부가 몇 주 전에 지정)은 표에 없으면 '열림'으로 본다 — 그날 주문은 증권사가
  거부하고, 봉 신선도 검사는 2영업일 여유가 있어 견딘다.
- US는 규칙으로 계산한다(13:00 조기 폐장 포함). 국장(國葬) 같은 임시 휴장은 다루지 않는다.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import Optional

try:
    from zoneinfo import ZoneInfo

    TZ = {"KR": ZoneInfo("Asia/Seoul"), "US": ZoneInfo("America/New_York")}
except Exception as e:  # noqa: BLE001 — Windows에 tzdata가 없을 때
    raise ImportError("시간대 데이터(IANA)를 읽을 수 없습니다 — `pip install tzdata` 후 다시 실행하세요.") from e

# --- KRX 휴장일 -------------------------------------------------------------
# 출처: 한국거래소 유가증권시장 업무규정 시행세칙(토·공휴일, 근로자의 날/노동절, 12/31 — 휴일이면 직전 거래일)
#  · 2026-06-03 지방선거·07-17 제헌절 휴장: 아시아경제 2026-05-20
#    (asiae.co.kr/en/article/2026052010280055447)
#  · 2027: 우주항공청 2027 월력요항 보도(노동절·제헌절이 대체공휴일 대상, 대체공휴일 연 7일
#    = 2/9·5/3·7/19·8/16·10/4·10/11·12/27)
#  · 2028: 월력요항 발표 전 — 관공서 공휴일 규정으로 계산한 **잠정치**. 발표되면 대조할 것.
KR_HOLIDAYS: frozenset[date] = frozenset(date.fromisoformat(s) for s in (
    # 2026
    "2026-01-01", "2026-02-16", "2026-02-17", "2026-02-18", "2026-03-02", "2026-05-01",
    "2026-05-05", "2026-05-25", "2026-06-03", "2026-07-17", "2026-08-17", "2026-09-24",
    "2026-09-25", "2026-10-05", "2026-10-09", "2026-12-25", "2026-12-31",
    # 2027
    "2027-01-01", "2027-02-08", "2027-02-09", "2027-03-01", "2027-05-03", "2027-05-05",
    "2027-05-13", "2027-07-19", "2027-08-16", "2027-09-14", "2027-09-15", "2027-09-16",
    "2027-10-04", "2027-10-11", "2027-12-27", "2027-12-31",
    # 2028 (잠정)
    "2028-01-26", "2028-01-27", "2028-01-28", "2028-03-01",
    "2028-04-12",   # 제23대 총선(법정일 계산 — 불확실, 확정 공고 후 확인)
    "2028-05-01", "2028-05-02", "2028-05-05", "2028-06-06", "2028-07-17", "2028-08-15",
    "2028-10-02", "2028-10-03", "2028-10-04", "2028-10-05",   # 추석 + 개천절 겹침 → 10/5 대체
    "2028-10-09", "2028-12-25",
    "2028-12-29",   # 12/31이 일요일 → 직전 거래일이 연말 휴장
))
KR_COVERAGE_FROM = date(2026, 1, 1)
KR_COVERAGE_UNTIL = date(2028, 12, 31)
# 수능일: 정규장 10:00~16:30. 2028학년도 이후 날짜는 공고 후 추가(불확실).
KR_CSAT_DAYS = frozenset({date(2026, 11, 19), date(2027, 11, 18)})


def _nth_weekday(y: int, m: int, weekday: int, n: int) -> date:
    d = date(y, m, 1)
    return d + timedelta(days=(weekday - d.weekday()) % 7 + 7 * (n - 1))


def _last_weekday(y: int, m: int, weekday: int) -> date:
    d = (date(y, m + 1, 1) if m < 12 else date(y + 1, 1, 1)) - timedelta(days=1)
    return d - timedelta(days=(d.weekday() - weekday) % 7)


def easter(y: int) -> date:
    """그레고리력 부활절(Meeus/Jones/Butcher)."""
    a, b, c = y % 19, y // 100, y % 100
    d, e = divmod(b, 4)
    g = (8 * b + 13) // 25
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    j = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * j) // 451
    month, day = divmod(h + j - 7 * m + 114, 31)
    return date(y, month, day + 1)


def _observed(d: date) -> date:
    """토요일 → 금요일, 일요일 → 월요일."""
    return d - timedelta(days=1) if d.weekday() == 5 else d + timedelta(days=1) if d.weekday() == 6 else d


def us_holidays(y: int) -> frozenset[date]:
    """NYSE 정기 휴장일."""
    out = {
        _nth_weekday(y, 1, 0, 3), _nth_weekday(y, 2, 0, 3), easter(y) - timedelta(days=2),
        _last_weekday(y, 5, 0), _observed(date(y, 7, 4)), _nth_weekday(y, 9, 0, 1),
        _nth_weekday(y, 11, 3, 4), _observed(date(y, 12, 25)),
    }
    if date(y, 1, 1).weekday() != 5:      # 1/1이 토요일이면 NYSE는 전날(회계연도 말)을 쉬지 않는다
        out.add(_observed(date(y, 1, 1)))
    if y >= 2022:
        out.add(_observed(date(y, 6, 19)))
    return frozenset(out)


def us_early_closes(y: int) -> frozenset[date]:
    """13:00(ET) 조기 폐장: 독립기념일 전날(월~목), 추수감사절 다음 날, 12/24(평일)."""
    hol = us_holidays(y)
    out = {_nth_weekday(y, 11, 3, 4) + timedelta(days=1)}
    if date(y, 7, 3).weekday() < 4:
        out.add(date(y, 7, 3))
    if date(y, 12, 24).weekday() < 5:
        out.add(date(y, 12, 24))
    return frozenset(d for d in out if d not in hol)


def _check(market: str) -> None:
    if market not in TZ:
        raise ValueError(f"unknown market: {market!r}")


def is_trading_day(market: str, d: date) -> bool:
    _check(market)
    if d.weekday() >= 5:
        return False
    return d not in (KR_HOLIDAYS if market == "KR" else us_holidays(d.year))


@dataclass(frozen=True)
class Session:
    market: str
    date: date
    open: datetime     # UTC
    close: datetime    # UTC


def session_for(market: str, d: date) -> Optional[Session]:
    """그 날짜의 정규장, 휴장이면 None."""
    if not is_trading_day(market, d):
        return None
    if market == "KR":
        o, c = time(9, 0), time(15, 30)
        if d in KR_CSAT_DAYS:
            o, c = time(10, 0), time(16, 30)
        elif d.month == 1 and not any(is_trading_day("KR", date(d.year, 1, k)) for k in range(1, d.day)):
            o = time(10, 0)     # 새해 첫 거래일
    else:
        o, c = time(9, 30), (time(13, 0) if d in us_early_closes(d.year) else time(16, 0))
    tz = TZ[market]
    return Session(market, d, datetime.combine(d, o, tz).astimezone(timezone.utc),
                   datetime.combine(d, c, tz).astimezone(timezone.utc))


def _aware(now: datetime) -> datetime:
    if now.tzinfo is None:
        raise ValueError("시각에는 시간대가 있어야 합니다(tz-aware)")
    return now


def local_date(market: str, now: datetime) -> date:
    _check(market)
    return _aware(now).astimezone(TZ[market]).date()


def current_session(market: str, now: datetime) -> Optional[Session]:
    """지금 열려 있는 정규장(개장 포함, 폐장 시각 제외) 또는 None."""
    s = session_for(market, local_date(market, now))
    return s if s and s.open <= now < s.close else None


def is_open(market: str, now: datetime) -> bool:
    return current_session(market, now) is not None


def next_session(market: str, now: datetime) -> Session:
    """아직 열리지 않은 첫 정규장."""
    d = local_date(market, now)
    for i in range(30):
        s = session_for(market, d + timedelta(days=i))
        if s and s.open > now:
            return s
    raise RuntimeError(f"{market}: 30일 안에 정규장이 없습니다(휴장일 표 확인)")


def last_completed_session(market: str, now: datetime) -> Session:
    """이미 끝난 가장 최근 정규장."""
    d = local_date(market, now)
    for i in range(30):
        s = session_for(market, d - timedelta(days=i))
        if s and s.close <= now:
            return s
    raise RuntimeError(f"{market}: 30일 안에 끝난 정규장이 없습니다(휴장일 표 확인)")


def is_completed(market: str, d: date, now: datetime) -> bool:
    """그 날짜 봉의 정규장이 이미 끝났는가. 달력에 없는 날의 봉은 하루가 완전히 지나야 완료로 본다."""
    s = session_for(market, d)
    if s is not None:
        return s.close <= _aware(now)
    return d < local_date(market, now)


def close_time(market: str, d: date) -> datetime:
    """그 날짜 봉이 끝난 시각(UTC). 휴장일로 알려진 날의 봉이면 16:30 현지로 근사."""
    s = session_for(market, d)
    return s.close if s else datetime.combine(d, time(16, 30), TZ[market]).astimezone(timezone.utc)


def sessions_behind(market: str, last: date, ref: date) -> int:
    """``last`` 다음 날부터 ``ref``까지의 거래일 수(0이면 최신)."""
    n, d = 0, last
    while d < ref:
        d += timedelta(days=1)
        n += is_trading_day(market, d)
    return n


def coverage_warning(now: datetime) -> Optional[str]:
    """KR 휴장일 표가 60일 안에 끝나거나 이미 벗어났으면 경고 문구."""
    d = local_date("KR", now)
    if d < KR_COVERAGE_FROM or d > KR_COVERAGE_UNTIL:
        return f"KRX 휴장일 표가 {KR_COVERAGE_UNTIL.isoformat()}까지입니다 — 표를 갱신하기 전에는 평일 휴장을 알아보지 못합니다."
    if (KR_COVERAGE_UNTIL - d).days < 60:
        return f"KRX 휴장일 표가 {KR_COVERAGE_UNTIL.isoformat()}에 끝납니다 — market_hours.py에 다음 해를 추가하세요."
    return None
