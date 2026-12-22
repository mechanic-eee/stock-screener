"""완료된 일봉(원주가) + ATR(14) + 기업행위 감지(G11).

세 가지를 책임진다.
1. **원주가**: 화면용 ``get_prices``는 수정주가라 배당락 뒤 과거 봉이 깎인다. 여기서는 DB/소스의
   raw OHLC를 읽는다. (주의: yfinance의 Close는 배당은 미반영이지만 **분할은 소급 반영**된다.
   KR(FDR)은 전수정주가라 원주가 계열이 따로 없다.)
2. **완료 봉만**: 정규장이 끝난 날짜이고, 그 데이터를 **폐장 뒤에 받아 온** 봉만 넘긴다. 장중에 캐시된
   부분봉이 폐장 뒤에 '완료 봉'으로 둔갑하는 것을 막는다.
3. **기업행위**: 분할·병합 뒤 단위가 바뀐 봉을 옛 단위의 손절가·익절가와 비교하지 않게 표시한다.
"""
from __future__ import annotations

import logging
import math
import threading
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Optional, Sequence

import pandas as pd

from screener.broker.base import Quote
from screener.indicators import atr as _atr

from . import market_hours as mh
from .rules import Bar

log = logging.getLogger(__name__)

SETTLE = timedelta(minutes=15)      # 폐장 후 이만큼 지나 받은 데이터만 그날 봉을 확정으로 본다
ATR_WINDOW = 14
US_HUGE = 2.8
SPLIT_RATIOS = (2, 2.5, 3, 4, 5, 6, 7, 8, 10, 12, 15, 20, 25, 30, 40, 50, 60, 75, 80, 100)


@dataclass(frozen=True)
class CorporateAction:
    date: Optional[date]        # 단위가 바뀐 날(과거 봉 재작성만 확인되면 None)
    price_factor: float         # 새 단위 가격 / 옛 단위 가격 (10:1 분할 ≈ 0.1, 1:10 병합 ≈ 10)
    how: str                    # adj_factor | jump | rewritten | live | level

    def describe(self) -> str:
        if self.how == "level":
            return "장부 가격이 최근 2년 시세 범위 밖 — 분할·병합 전 단위로 보임"
        f = self.price_factor
        kind = f"분할·증자 추정 약 {1 / f:.3g}:1" if f < 1 else f"병합·감자 추정 약 1:{f:.3g}"
        return f"{kind}" + (f", {self.date.isoformat()}" if self.date else ", 과거 시세가 새 단위로 다시 쓰임")

    def to_dict(self) -> dict:
        return {"date": self.date.isoformat() if self.date else None,
                "price_factor": round(self.price_factor, 6), "how": self.how}


def near_split_ratio(r: float) -> bool:
    """가격 비율이 흔한 분할·병합 배수와 3% 안에서 일치하는가."""
    if not (r > 0):
        return False
    x = 1 / r if r < 1 else r
    return any(abs(x / k - 1) <= 0.03 for k in SPLIT_RATIOS)


def price_jump_is_action(market: str, prev: float, cur: float, jump_pct: float = 40.0) -> bool:
    """전일 종가 → 가격의 불연속이 기업행위인가.

    KR: 가격제한폭(±30%)을 넘는 변동은 정상 거래로 나올 수 없다. US: 제한폭이 없어 급락 자체는
    정상일 수 있으므로, 분할 배수에 거의 정확히 맞거나 하루 2.8배 넘게 어긋날 때만."""
    if not (prev and prev > 0 and cur and cur > 0):
        return False
    r = cur / prev
    if market == "KR":
        return abs(r - 1) * 100 > jump_pct
    # 3배 가까운 하루 변동은 그날 등락이 섞여 배수에 정확히 맞지 않아도 단위 변경으로 본다(진짜 폭락이면 팔지 않고 크게 알린다)
    return near_split_ratio(r) or r >= US_HUGE or r <= 1 / US_HUGE


@dataclass(frozen=True)
class BarSeries:
    market: str
    ticker: str
    bars: tuple[Bar, ...] = ()                 # 완료 봉만, 오래된 것부터
    adj_closes: tuple[float, ...] = ()
    atrs: tuple[Optional[float], ...] = ()
    last_price: Optional[float] = None         # 화면 표시용(장중 부분봉 포함)
    last_date: Optional[date] = None
    last_completed: bool = True
    error: str = ""
    partial: Optional[Bar] = None              # 아직 끝나지 않은 봉(판정에는 쓰지 않는다 — 분할 당일을 알아보는 데만)
    partial_adj: float = 0.0

    @property
    def last(self) -> Optional[Bar]:
        return self.bars[-1] if self.bars else None

    @property
    def atr(self) -> Optional[float]:
        return self.atrs[-1] if self.atrs else None

    def on_or_before(self, d: date) -> Optional[Bar]:
        for b in reversed(self.bars):
            if b.date <= d:
                return b
        return None

    def on(self, d: date) -> Optional[Bar]:
        b = self.on_or_before(d)
        return b if b and b.date == d else None

    def corporate_action(self, since: Optional[date], ref: Optional[dict] = None,
                         ratio_pct: float = 5.0, jump_pct: float = 40.0) -> Optional[CorporateAction]:
        """``since``(마지막 판정 봉) 뒤의 봉과 그 직전 봉 사이에서 단위 변경을 찾는다.

        ``ref`` = {"date","close"}: 승인 시 기록한 종가. 지금 계열의 같은 날짜 종가와 다르면
        과거 봉이 다시 쓰인 것이다(같은 날 종가는 기업행위 외에는 바뀌지 않는다)."""
        for i in range(1, len(self.bars)):
            if since is None or self.bars[i].date > since:
                ca = self._step_action(i, ratio_pct, jump_pct)
                if ca:
                    return ca
        if ref and ref.get("close") and ref.get("date"):
            try:
                b = self.on(date.fromisoformat(str(ref["date"])))
                rc = float(ref["close"])
            except (TypeError, ValueError):
                return None
            if b and rc > 0 and abs(b.close / rc - 1) * 100 > ratio_pct:
                return CorporateAction(None, b.close / rc, "rewritten")
        return None

    def level_out_of_range(self, kind: str, level: float) -> Optional[CorporateAction]:
        """기준 종가 없이도 옛 단위 가격을 알아보는 검사.

        손절가는 정할 때의 주가보다 아래, 익절가는 위에 있다. 그런데 손절가가 계열 전체의 최고가보다
        높거나 익절가가 최저가보다 낮다면 지금 단위의 가격일 수 없다(예: 8:1 분할 뒤
        옛 단위 손절가 $1,600 vs 현재가 $95)."""
        if len(self.bars) < 60:
            return None
        hi, lo = max(b.high for b in self.bars), min(b.low for b in self.bars)
        if (kind == "stop" and level > hi) or (kind == "tp" and level < lo):
            return CorporateAction(None, self.bars[-1].close / level, "level")
        return None

    def partial_action(self, ratio_pct: float = 5.0, jump_pct: float = 40.0) -> Optional[CorporateAction]:
        """분할 당일 장중: 끝나지 않은 봉의 단위가 마지막 완료 봉과 다른가."""
        if self.partial is None or not self.bars:
            return None
        return _step_action(self.market, (self.bars[-1], self.partial), (self.adj_closes[-1], self.partial_adj), 1, ratio_pct, jump_pct)

    def _step_action(self, i: int, ratio_pct: float, jump_pct: float) -> Optional[CorporateAction]:
        return _step_action(self.market, self.bars, self.adj_closes, i, ratio_pct, jump_pct)


def _step_action(market, bars, adj, i, ratio_pct, jump_pct) -> Optional[CorporateAction]:
    p, c = bars[i - 1].close, bars[i].close
    if adj and adj[i - 1] > 0 and adj[i] > 0:
        rel = (c / p) / (adj[i] / adj[i - 1])       # 원주가 비율 ÷ 수정주가 비율
        if abs(rel - 1) * 100 > ratio_pct:
            return CorporateAction(bars[i].date, rel, "adj_factor")
    o = bars[i].open
    # 분할 당일의 시가는 종가보다 배수에 가깝다(그날 등락이 아직 없다)
    if price_jump_is_action(market, p, c, jump_pct) or (near_split_ratio(o / p) and not 1 / 1.6 < c / p < 1.6):
        return CorporateAction(bars[i].date, c / p, "jump")
    return None


def _num(v) -> Optional[float]:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) and f > 0 else None


def build_series(market: str, ticker: str, rows: Sequence[tuple], now: datetime,
                 fetched_at: Optional[datetime] = None) -> BarSeries:
    """``rows`` = (date, open, high, low, close, adj_close) 오름차순 → BarSeries.

    시가·고가·저가가 0이거나 비어 있는 행(KR 거래정지일의 FDR 표기)은 거래가 없던 날이라 버린다 —
    저가 0원으로 손절이 발동하면 안 된다. 그런 날이 쌓이면 신선도 검사가 '거래정지'로 잡는다."""
    bars: list[Bar] = []
    adj: list[float] = []
    last_price = last_date = partial = None
    partial_adj = 0.0
    last_completed = True
    cutoff = now if fetched_at is None else min(now, fetched_at - SETTLE)
    for d, o, h, l, c, a in rows:
        o, h, l, c, a = _num(o), _num(h), _num(l), _num(c), _num(a)
        if None in (o, h, l, c):
            continue
        last_price, last_date = c, d
        last_completed = mh.is_completed(market, d, cutoff)
        if not last_completed:
            partial, partial_adj = Bar(d, o, max(h, o, c), min(l, o, c), c), a or c
            continue
        bars.append(Bar(d, o, max(h, o, c), min(l, o, c), c))
        adj.append(a or c)
    if last_price is None:
        return BarSeries(market, ticker, error="가격조회 실패")
    atrs: list[Optional[float]] = [None] * len(bars)
    if bars:
        # 단위가 바뀐 봉을 사이에 두고 ATR을 이어 계산하면 변동폭이 폭발한다 → 마지막 단위 변경 이후만 쓴다
        start = 0
        for i in range(1, len(bars)):
            if _step_action(market, bars, adj, i, 5.0, 40.0):
                start = i
        seg = bars[start:]
        s = _atr(pd.Series([b.high for b in seg]), pd.Series([b.low for b in seg]),
                 pd.Series([b.close for b in seg]), ATR_WINDOW)
        for j, v in enumerate(s):
            if j >= ATR_WINDOW and pd.notna(v) and v > 0:
                atrs[start + j] = float(v)
    return BarSeries(market, ticker, tuple(bars), tuple(adj), tuple(atrs), last_price, last_date, last_completed,
                     partial=None if last_completed else partial, partial_adj=partial_adj)


class BarSource:
    """엔진이 쓰는 봉 공급자 포트."""

    def get(self, market: str, ticker: str, now: datetime) -> BarSeries:
        raise NotImplementedError


class StaticBars(BarSource):
    """테스트용: {"US:U": [(date, o, h, l, c[, adj])]}."""

    def __init__(self, rows: Optional[dict] = None):
        self.rows = rows or {}

    def get(self, market, ticker, now):
        rows = [tuple(r) + ((r[4],) if len(r) == 5 else ()) for r in self.rows.get(f"{market}:{ticker}", [])]
        return build_series(market, ticker, rows, now)


class PriceInfraBars(BarSource):
    """가격 인프라(SQLite 캐시 → yfinance/FDR)에서 원주가를 읽는다. 결과는 프로세스 안에서만 캐시한다."""

    def __init__(self, years: int = 2, open_ttl_sec: float = 300.0, use_db: bool = True):
        self.years = years
        self.open_ttl = timedelta(seconds=open_ttl_sec)
        self.use_db = use_db
        self._memo: dict[str, tuple[datetime, list]] = {}
        self._frames: dict[str, pd.DataFrame] = {}
        self._guard = threading.Lock()

    @staticmethod
    def _rows(df: pd.DataFrame) -> list[tuple]:
        return [(ts.date(), r.open, r.high, r.low, r.close, r.adj_close)
                for ts, r in zip(pd.to_datetime(df.index), df.itertuples(index=False))]

    def _fresh(self, market: str, fetched: datetime, now: datetime) -> bool:
        """그 데이터가 마지막으로 끝난 세션의 확정 봉을 담을 수 있는 시점에 받은 것인가."""
        if fetched < mh.last_completed_session(market, now).close + SETTLE:
            # 폐장 직후(15분 안)라면 다시 받아도 아직 확정 전이다 — 짧은 TTL만 적용
            return now - fetched < min(self.open_ttl, timedelta(seconds=60))
        return not mh.is_open(market, now) or now - fetched < self.open_ttl

    def _load(self, market: str, ticker: str, now: datetime) -> tuple[Optional[datetime], Optional[pd.DataFrame]]:
        if market == "US":
            ticker = ticker.upper().replace(".", "-").replace("/", "-")     # 시세 소스의 클래스주 표기(BRK-B)
        key = f"{market}:{ticker}"
        with self._guard:
            hit = self._memo.get(key)
            if hit and self._fresh(market, hit[0], now):
                return hit[0], self._frames[key]
        df = fetched = None
        if self.use_db:
            try:
                from screener.data import cache

                df, ts = cache.load_raw_prices(ticker)
                if df is not None:
                    df = df[df.index >= pd.Timestamp(now.date() - timedelta(days=self.years * 365 + 30))]
                    fetched = datetime.fromisoformat(ts)
                    if fetched.tzinfo is None:
                        fetched = fetched.replace(tzinfo=timezone.utc)
                    if df.empty:
                        df = fetched = None
            except Exception as e:  # noqa: BLE001 — 캐시 장애는 네트워크 조회로 넘어간다
                log.warning("raw price cache failed %s: %s", key, e.__class__.__name__)
                df = fetched = None
        if df is None or not self._fresh(market, fetched, now):
            from screener.data import prices

            fresh = prices._fetch(market, ticker, self.years)
            if fresh is not None and not fresh.empty:
                df, fetched = fresh, now
        if df is not None:
            with self._guard:
                self._memo[key] = (fetched, [])
                self._frames[key] = df
        return fetched, df

    def get(self, market, ticker, now):
        try:
            fetched, df = self._load(market, ticker, now)
        except Exception as e:  # noqa: BLE001
            return BarSeries(market, ticker, error=f"가격조회 실패({e.__class__.__name__})")
        if df is None or df.empty:
            return BarSeries(market, ticker, error="가격조회 실패")
        return build_series(market, ticker, self._rows(df), now, fetched)

    def frame(self, market: str, ticker: str, now: datetime) -> Optional[pd.DataFrame]:
        """차트용 원주가 프레임(open/high/low/close/volume)."""
        _, df = self._load(market, ticker, now)
        return None if df is None else df[["open", "high", "low", "close", "volume"]].copy()


class InfraQuotes:
    """PaperBroker의 기본 QuoteSource. 장중이면 지연 시세, 아니면 마지막 완료 종가."""

    def __init__(self, bars: BarSource, min_refetch_sec: float = 20.0):
        self.bars = bars
        self.min_refetch = timedelta(seconds=min_refetch_sec)
        self._memo: dict[str, tuple[datetime, Quote]] = {}

    def _intraday(self, market: str, ticker: str, now: datetime) -> Optional[Quote]:
        if market == "US":
            import yfinance as yf

            df = yf.Ticker(ticker.upper().replace(".", "-").replace("/", "-")).history(period="1d", interval="1m", auto_adjust=False, raise_errors=False)
            if df is None or df.empty:
                return None
            ts = df.index[-1].to_pydatetime().astimezone(timezone.utc)
            return Quote(market, ticker, float(df["Close"].iloc[-1]), min(ts, now), delayed=True, source="yfinance-1m")
        from screener.data import prices

        df = prices._fetch(market, ticker, 1, max_retries=1)
        if df is None or df.empty or df.index[-1].date() != mh.local_date(market, now):
            return None
        return Quote(market, ticker, float(df["close"].iloc[-1]), now, delayed=True, source="fdr")

    def get(self, market: str, ticker: str, now: datetime) -> Optional[Quote]:
        key = f"{market}:{ticker}"
        if mh.is_open(market, now):
            hit = self._memo.get(key)
            if hit and now - hit[0] < self.min_refetch:
                return hit[1]
            try:
                q = self._intraday(market, ticker, now)
            except Exception as e:  # noqa: BLE001
                log.warning("intraday quote failed %s: %s", key, e.__class__.__name__)
                q = None
            if q:
                self._memo[key] = (now, q)
                return q
        s = self.bars.get(market, ticker, now)
        if not s.last:
            return None
        return Quote(market, ticker, s.last.close, mh.close_time(market, s.last.date), delayed=True, source="daily-close")
