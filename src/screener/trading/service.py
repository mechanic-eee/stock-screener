"""UI·CLI가 부르는 파사드(Streamlit 의존 없음) — 시그니처는 docs/trading-architecture.md §4.

모든 함수는 예외 대신 ``{"ok": False, "errors": [...]}``를 돌려준다(``orders``는 빈 목록,
``price_history``는 빈 프레임). 반환값은 JSON 직렬화 가능하다(``price_history`` 제외).
"""
from __future__ import annotations

import functools
import importlib.util
import logging
import math
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import asdict
from datetime import date, datetime, timedelta, timezone
from typing import Callable, Optional

import pandas as pd

from screener.broker import base as B
from screener.broker import get_broker

from . import guards as G
from . import market_hours as mh
from . import rules as R
from . import ticks
from .bars import BarSeries, PriceInfraBars, near_split_ratio
from .config import load_config
from .engine import UNFIRED_WHY, Engine, _err, live_bar_price
from .journal import redact
from .store import (StoreError, canon_key, holding_key, iso, norm_qty, parse_key, read_json, same_symbol, shares_of,
                    to_number)

log = logging.getLogger(__name__)

DEFAULT_FX = 1460.0
DEFAULT_HEAT_CAP_PCT = 6.0      # scripts/review.py HEAT_CAP_PCT와 같은 값(account_state.json이 있으면 그 값을 쓴다)
PRICE_TIMEOUT_SEC = 25.0
FX_TIMEOUT_SEC = 4.0
CASH_TIMEOUT_SEC = 4.0
KINDS = (R.KIND_STOP, R.KIND_TP)


# ---------------------------------------------------------------- 주입 지점
class _Deps:
    """테스트가 바꿔 끼우는 의존성. 기본값은 실제 환경."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.config: Callable = load_config
        self.broker: Optional[Callable] = None      # (cfg) -> Broker
        self.bars = None
        self.clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)
        self.sleep: Optional[Callable] = None
        self.rechecked: dict[str, datetime] = {}    # 상태 파일 → 화면을 열며 증권사에 마지막으로 물은 시각(recheck_orders)


deps = _Deps()


def make_engine(notifier=None) -> Engine:
    """현재 설정으로 엔진을 만든다. 브로커를 못 만들면 설정 오류로 담는다(페이퍼로 떨어지지 않는다)."""
    cfg = deps.config()
    if deps.bars is None:
        deps.bars = PriceInfraBars()        # 프로세스 안 시세 캐시를 공유
    broker, why = None, ""
    try:
        broker = deps.broker(cfg) if deps.broker else get_broker(cfg, clock=deps.clock, bars=deps.bars)
    except B.BrokerError as e:
        why = _err(e)
    kw = {"sleep": deps.sleep} if deps.sleep else {}
    return Engine(cfg, broker, bars=deps.bars, clock=deps.clock, notifier=notifier, broker_error=why, **kw)


def _safe(default: Optional[Callable] = None):
    def deco(fn):
        @functools.wraps(fn)
        def wrap(*a, **k):
            try:
                return fn(*a, **k)
            except (StoreError, B.BrokerError, ValueError) as e:
                msg = _err(e)
            except Exception as e:  # noqa: BLE001 — 화면이 죽지 않게
                log.exception("service.%s failed", fn.__name__)
                msg = f"{e.__class__.__name__}: {_err(e)}"
            return default() if default else {"ok": False, "errors": [msg]}
        return wrap
    return deco


def _num(v, name: str, *, integer: bool = False, allow_none: bool = True):
    if v is None or v == "":
        if allow_none:
            return None
        raise ValueError(f"{name}을(를) 입력하세요")
    try:
        if isinstance(v, bool):
            raise ValueError
        f = float(v)
        if not math.isfinite(f) or f <= 0 or (integer and f != int(f)):
            raise ValueError
    except (TypeError, ValueError):
        raise ValueError(f"{name}은(는) 0보다 큰 {'정수' if integer else '숫자'}여야 합니다: {v!r}") from None
    return int(f) if integer else f


def _store_num(market: str, v: Optional[float]):
    """장부에 쓰는 모양: 원화는 정수로."""
    return int(v) if v is not None and market == "KR" and v == int(v) else v


# ---------------------------------------------------------------- 상태
@_safe()
def status(ping: bool = False) -> dict:
    """네트워크 없이 즉시. ``ping=True``일 때만 증권사 연결을 확인한다."""
    eng = make_engine()
    cfg, now, errors = eng.cfg, deps.clock(), list(eng.config_errors)
    try:
        st = eng.store.read_state()
    except StoreError as e:
        errors.append(str(e))
        st = {"kill": {"on": True, "reason": "상태 파일을 읽을 수 없음", "at": None}, "last_daily": None, "watch": {}}
    ok, msg = eng.broker is not None and not errors, "설정됨(연결 확인 안 함)" if not errors else errors[0]
    if ping and eng.broker is not None:
        try:
            ok, msg = eng.broker.ping()
        except Exception as e:  # noqa: BLE001
            ok, msg = False, _err(e)
    w = st.get("watch") or {}
    running = False
    if w.get("pid") and w.get("last_tick"):
        running = (now - datetime.fromisoformat(w["last_tick"])).total_seconds() < max(120.0, 4 * cfg.watch_interval_sec)
    ses = {}
    for m in B.MARKETS:
        cur = mh.current_session(m, now)
        ses[m] = {"open": cur is not None, "next": iso(mh.next_session(m, now).open), "closes": iso(cur.close) if cur else None}
    warnings = list(cfg.warnings)
    cw = mh.coverage_warning(now)
    if cw:
        warnings.append(cw)
    return {"ok": not errors, "errors": errors, "mode": cfg.mode, "mode_label": cfg.mode_label, "badge": cfg.badge,
            "config_errors": errors, "config_warnings": warnings,
            "broker": {"name": cfg.broker_name, "ok": bool(ok), "message": str(redact(msg)), "caps": _caps(eng),
                       "server_protect": any(eng.server_protect(m) for m in B.MARKETS)},
            "kill": st["kill"], "last_daily": st.get("last_daily"),
            "watch": {"running": running, "pid": w.get("pid"), "last_tick": w.get("last_tick")},
            "data_dir": str(cfg.data_dir), "book_path": str(cfg.book_path),
            "book_writable_shares": cfg.mode == "paper", "session": ses, "limits": cfg.describe()["limits"]}


def _caps(eng: Engine) -> Optional[dict]:
    """화면이 쓸 능력표(JSON). 브로커를 못 만들었으면 None."""
    if eng.broker is None:
        return None
    return {k: list(v) if isinstance(v, tuple) else v for k, v in asdict(eng.broker.capabilities()).items()}


@_safe()
def set_kill(on: bool, reason: str = "", *, register: bool = False) -> dict:
    """전체 정지 켜기·끄기. 끌 때 ``register=True``면 미뤄 둔 서버 보호주문을 바로 건다. 아니면 안 걸린 종목을 warnings로 알린다
    (화면은 해제 뒤 직접 건다). 어느 쪽이든 정지 중에 기준을 넘은 종목을 그 자리에서 팔지 않는다."""
    eng = make_engine()
    with eng.store.edit_state() as st:
        old = st["kill"] if isinstance(st.get("kill"), dict) else {}
        since = old.get("at") if on and old.get("on") is True else None     # 사유만 나중에 적어도 정지 시각은 그대로
        st["kill"] = {"on": bool(on), "reason": str(reason or ""), "at": since or iso(deps.clock())}
        kill = dict(st["kill"])
    eng.journal.append("kill", "-", on=bool(on), reason=str(reason or ""))
    n = len(eng.journal.open_orders())
    warn = [f"이미 증권사에 걸려 있는 주문 {n}건은 그대로입니다 — 필요하면 직접 취소하세요."] if on and n else []
    p = sum(o.is_protect for o in eng.journal.open_orders())
    if on and p:
        warn.append(f"그중 {p}건은 서버 보호주문이라 계속 발동할 수 있습니다 — 걷어내려면 보호주문 취소를 쓰세요.")
    out = {"ok": True, "errors": [], "kill": kill, "warnings": warn}
    if not on:
        out.update(_after_release(eng, warn, register))
    return out


def _after_release(eng: Engine, warn: list, register: bool) -> dict:
    """정지를 푼 직후: 미뤄 둔 서버 보호주문을 바로 걸고, 보류 중인 매도가 있으면 언제 다시 보는지 알린다."""
    if eng.config_errors:
        return {}
    book, held, eng.hold_fire = eng.store.read_book(), 0, True
    protection = {}
    for h in book.holdings:
        if not isinstance(h, dict):
            continue
        r, key = R.rules_from_holding(h), holding_key(h)
        rules = eng.store.read_state()["rules"].get(key, {})
        held += sum(rules.get(k, {}).get("status") == "triggered" for k in KINDS)
        if r.market in B.MARKETS and eng.server_protect(r.market) and any(
                rules.get(k, {}).get("armed_at") and r.mode(k) == R.MODE_AUTO and r.basis(k) == R.BASIS_TOUCH for k in KINDS):
            s = eng.bars.get(*parse_key(key), deps.clock()) if register else None
            if s is not None and s.last_price and ((r.stop and s.last_price <= r.stop) or (r.take_profit and s.last_price >= r.take_profit)):
                warn.append(f"⚠️ {h.get('name') or key}: 가격이 이미 기준을 넘어 서버에 걸지 않았습니다 — 다음 점검에서 판정합니다")
                continue
            protection[key] = _resync(eng, key) if register else eng.protection_view(key)
            if protection[key]["status"] in ("none", "error"):
                warn.append(f"⚠️ {h.get('name') or key}: 서버 보호주문이 걸리지 않았습니다 — {protection[key]['detail']}")
    if held:
        warn.append(f"정지 중에 보류된 매도 {held}건은 다음 점검에서 최신 가격으로 다시 판정합니다(지금 하려면 '지금 점검').")
    return {"protection": protection, "events": [e["text"] for e in eng.events]}


# ---------------------------------------------------------------- 포트폴리오
def _load_many(eng: Engine, keys: list[str], timeout: Optional[float] = None) -> dict[str, BarSeries]:
    """시세를 동시에 받되 전체 시간을 제한한다. 늦는 종목은 가격 없음으로 돌려준다."""
    now = deps.clock()
    if not keys:
        return {}
    ex = ThreadPoolExecutor(max_workers=min(8, len(keys)))
    fut = {ex.submit(eng.bars.get, *parse_key(k), now): k for k in keys}
    done, late = wait(fut, timeout=PRICE_TIMEOUT_SEC if timeout is None else timeout)
    ex.shutdown(wait=False, cancel_futures=True)
    out = {}
    for f, k in fut.items():
        m, t = parse_key(k)
        if f in late:
            out[k] = BarSeries(m, t, error="가격조회 시간 초과")
        else:
            out[k] = BarSeries(m, t, error="가격조회 실패") if f.exception() else f.result()
    return out


def _fx(book_data: dict) -> float:
    """현재 환율. 장부의 고정값은 조회가 안 될 때만 쓴다(시세를 주입한 시험에서는 언제나 장부 값)."""
    book = _finite(book_data.get("usdkrw")) or DEFAULT_FX
    book = book if book > 0 else DEFAULT_FX
    if not isinstance(deps.bars, PriceInfraBars):
        return book
    ex = ThreadPoolExecutor(max_workers=1)
    try:
        from screener.fx import usdkrw

        return ex.submit(usdkrw, book).result(timeout=FX_TIMEOUT_SEC)
    except Exception:  # noqa: BLE001 — 늦거나 실패하면 장부 값
        return book
    finally:
        ex.shutdown(wait=False, cancel_futures=True)


def _cash(eng: Engine, warnings: list[str]) -> dict:
    """실계좌 모드의 현금은 증권사 값이다. 조회가 안 될 때와 페이퍼 모드에서만 portfolio.json의 기록을 쓴다."""
    if eng.cfg.applies_fills_to_book and eng.broker is not None and not eng.config_errors:
        ex = ThreadPoolExecutor(max_workers=1)
        try:
            got = ex.submit(eng.broker.get_cash).result(timeout=CASH_TIMEOUT_SEC)
            krw, usd = _finite(got.get("KRW")), _finite(got.get("USD"))
            if krw is not None and usd is not None:
                return {"KRW": krw, "USD": usd}
        except Exception as e:  # noqa: BLE001 — 늦거나 실패하면 기록값
            log.warning("cash lookup failed: %s", e.__class__.__name__)
        finally:
            ex.shutdown(wait=False, cancel_futures=True)
        warnings.append("현금을 증권사에서 읽지 못해 예전에 적어 둔 값을 보여 줍니다 — 실제 잔고와 다를 수 있습니다")
    try:
        pf = read_json(eng.cfg.portfolio_path, {}) or {}
        return {"KRW": _finite(pf.get("cash_krw")) or 0.0, "USD": _finite(pf.get("cash_usd")) or 0.0}
    except StoreError as e:
        warnings.append(str(e))
        return {"KRW": 0.0, "USD": 0.0}


def _finite(v) -> Optional[float]:
    try:
        f = float(v)
        return f if math.isfinite(f) else None
    except (TypeError, ValueError):
        return None


UNFIRED = "서버 손절 주문은 아직 '감시 중'"


def _position(eng: Engine, h: dict, s: BarSeries, st: dict, now: datetime, orders: Optional[list] = None) -> dict:
    r, key = R.rules_from_holding(h), holding_key(h)
    price, cost, atr = s.last_price, _finite(h.get("cost")), s.atr
    note = s.error or G.bars_stale(r.market, s.last.date if s.last else None, now, eng.cfg.stale_biz_days) or ""
    if not note and not s.last_completed:
        note = "장중 시세(지연될 수 있음)"
    warns = R.level_warnings(r.market, price, r.stop, r.take_profit, atr, r.stop_basis)
    if r.stop is None:
        warns.append("⚠️ 손절선 미설정")
    if any(r.has(k) and s.level_out_of_range(k, r.level(k)) for k in KINDS):
        warns.append("⛔ 손절가·익절가가 최근 2년 시세 범위 밖입니다 — 분할·병합이 장부(수량·평단·가격)에 반영되지 않은 것으로 보입니다")
    states, armed = {}, {}
    for kind in KINDS:
        rule = st["rules"].get(key, {}).get(kind, {})
        armed[kind] = r.has(kind) and eng._alert_only_reason(kind, r, rule) is None and rule.get("status") != "done"
        if not r.has(kind):
            states[kind] = {"status": "none", "detail": "미설정"}
            continue
        code = rule.get("status") or "armed"
        why = eng._alert_only_reason(kind, r, rule)
        if code == "armed" and why:
            code = "alert" if r.mode(kind) == R.MODE_ALERT else "unarmed"
        states[kind] = {"status": code, "detail": rule.get("detail") or (why if why else "자동 매도 승인됨"),
                        "breached": bool(rule.get("breached")), "reason": (rule.get("pending") or {}).get("reason", "")}
        if r.mode(kind) == R.MODE_AUTO and why:
            warns.append(f"⚠️ {'손절' if kind == R.KIND_STOP else '익절'} 자동 매도가 꺼져 있습니다: {why}")
    guard = eng.protection_view(key, h, st, orders)
    waiting = [x["stop"] for x in guard["orders"] if x.get("stop") and not x.get("leg")]
    current = s.last_completed or live_bar_price(s, now) is not None       # 지난 세션의 장중 봉에 머문 가격으로는 경고하지 않는다
    if guard["status"] == "watching" and price and current and waiting and price <= max(waiting):
        # 서버는 증권사 시세로 판다. 화면의 가격(다른 시세)이 먼저 지나갔으면 그 사이를 알려 준다 — 일일 점검은 다음 날에야 넘겨받는다
        warns.append(f"⛔ 가격 {ticks.fmt_price(r.market, price)}이 손절가 {ticks.fmt_price(r.market, max(waiting))} 아래인데 {UNFIRED}입니다 — "
                     f"{UNFIRED_WHY[r.market]}. 증권사 앱에서 확인하세요")
    conv = lambda v: None if v is None else float(v)    # noqa: E731
    entry = cost if (cost and r.stop is not None and r.stop < cost) else price
    shares = shares_of(h)       # 소수점 보유 포함(자동 매도는 정수 부분만)
    if shares != r.shares:
        warns.append(f"소수점 {norm_qty(shares - r.shares):g}주는 자동 매도되지 않습니다 — 증권사 앱에서 파세요")
    val = price * shares if price else None
    return {"key": key, "ticker": r.ticker, "market": r.market, "name": h.get("name") or r.ticker, "shares": shares,
            "cost": cost, "buy_date": h.get("buy_date"), "theme": h.get("theme"), "thesis": h.get("thesis"),
            "price": conv(price), "price_date": s.last_date.isoformat() if s.last_date else None, "price_note": note,
            "value": val, "pnl": (price - cost) * shares if price and cost else None,
            "protection": guard,
            "pnl_pct": (price / cost - 1) * 100 if price and cost else None, "atr": conv(atr),
            "stop": r.stop, "stop_basis": r.stop_basis, "stop_mode": r.stop_mode, "take_profit": r.take_profit,
            "tp_basis": r.tp_basis, "tp_mode": r.tp_mode, "tp_shares": r.tp_shares, "trail_atr_mult": r.trail_atr_mult,
            "stop_dist_pct": (price - r.stop) / price * 100 if price and r.stop else None,
            "stop_atr_mult": (price - r.stop) / atr if price and r.stop and atr else None,
            "rr": R.risk_reward(entry, r.stop, r.take_profit), "armed": armed, "rule_state": states, "warnings": warns}


def refresh_prices() -> None:
    """화면의 [새로고침] — 프로세스 안 시세 캐시를 비워 다음 조회가 다시 받게 한다."""
    if isinstance(deps.bars, PriceInfraBars):
        deps.bars = None


@_safe()
def portfolio(price_timeout: Optional[float] = None) -> dict:
    """``price_timeout``(초): 화면이 느린 시세를 기다릴 한도. 늦은 종목은 가격 없이 오고 받기는 뒤에서 계속된다."""
    eng, now, warnings = make_engine(), deps.clock(), []
    book, st = eng.store.read_book(), eng.store.read_state()
    hs = [h for h in book.holdings if isinstance(h, dict)]
    good = [h for h in hs if str(h.get("market", "")).upper() in B.MARKETS and str(h.get("ticker", "")).strip()]
    if len(good) != len(hs):
        warnings.append(f"시장·티커가 잘못된 장부 항목 {len(hs) - len(good)}개를 건너뛰었습니다")
    series = _load_many(eng, list(dict.fromkeys(holding_key(h) for h in good)), price_timeout)
    live = eng.journal.open_orders()
    pos = [_position(eng, h, series[holding_key(h)], st, now, live) for h in good]
    fx = _fx(book.data)
    cash = _cash(eng, warnings)
    try:
        cap = _finite((read_json(eng.cfg.account_state_path, {}) or {}).get("cap_pct")) or DEFAULT_HEAT_CAP_PCT
    except (StoreError, AttributeError):
        cap = DEFAULT_HEAT_CAP_PCT
    # 히트 공식은 scripts/review.py _account_heat와 같다: Σ (가격−손절)×수량, 손절이 없거나 이미 지났으면 전액
    value = cost = risk = 0.0
    for p in pos:
        k = 1 / fx if p["market"] == "KR" else 1.0
        warnings += [f"{p['name']}: {w}" for w in p["warnings"] if UNFIRED in w]      # 상세를 열지 않아도 보이게
        if p["price"] is None:
            warnings.append(f"{p['name']}: {p['price_note'] or '가격 없음'} — 합계에서 제외")
            continue
        value += p["value"] * k
        cost += (p["cost"] or 0) * p["shares"] * k
        risk += ((p["price"] - p["stop"]) * p["shares"] if p["stop"] and p["stop"] < p["price"] else p["value"]) * k
    total = value + cash["USD"] + cash["KRW"] / fx
    return {"ok": True, "errors": [], "as_of": iso(now), "fx": fx, "positions": pos, "warnings": warnings,
            "totals": {"value_usd": value, "cost_usd": cost, "pnl_usd": value - cost, "cash_usd": cash["USD"],
                       "cash_krw": cash["KRW"], "heat_pct": risk / total * 100 if total > 0 else None,
                       "open_risk_usd": risk, "account_usd": total, "heat_cap_pct": cap}}


@_safe()
def record_equity() -> dict:
    """오늘(한국 날짜)의 계좌 평가액을 자산 곡선 기록에 한 줄 적는다. 같은 날 다시 부르면 그 줄을 바꿔 쓴다.

    합계가 온전하지 않은 날(가격 없는 종목, 증권사에서 읽지 못한 현금, 조회되지 않은 환율)도 적되 ``row["incomplete"]``에
    이유를 남긴다 — 수익률 계산은 그런 날을 건너뛴다. 다만 오늘 이미 온전한 기록이 있으면 온전하지 않은 값으로 바꾸지 않는다
    (``written`` False, ``row``는 남아 있는 기록). 호출한 쪽으로 예외를 던지지 않는다(21시 점검 끝에 불린다)."""
    from screener import equity

    pf = portfolio()
    if not pf.get("ok"):
        return {"ok": False, "errors": list(pf.get("errors") or ["계좌를 읽을 수 없습니다"])}
    eng, why = make_engine(), []
    if eng.cfg.applies_fills_to_book and (eng.broker is None or eng.config_errors):
        why.append("증권사에 연결되지 않아 현금을 확인하지 못함")      # 이때 portfolio()는 경고 없이 적어 둔 값을 쓴다
    fixed = _finite(eng.store.read_book().data.get("usdkrw")) or DEFAULT_FX
    if (isinstance(deps.bars, PriceInfraBars) and pf["fx"] == (fixed if fixed > 0 else DEFAULT_FX)      # _fx가 조회에 실패하면 돌려주는 바로 그 값
            and equity.rate_looks_fixed(eng.cfg.equity_path, pf["fx"])):
        why.append("환율을 읽지 못해 장부에 적힌 값을 씀")
    row = equity.snapshot_row(pf, mh.local_date("KR", datetime.fromisoformat(pf["as_of"])), eng.cfg.mode, why)
    stored, written = equity.record_row(eng.cfg.equity_path, row, lock_timeout=eng.cfg.lock_timeout_sec)
    warn = list(row["incomplete"]) if written else [
        "오늘은 이미 온전한 기록이 있어, 합계가 온전하지 않은 이번 값으로 바꾸지 않았습니다(" + "; ".join(row["incomplete"]) + ")"]
    return {"ok": True, "errors": [], "warnings": warn, "row": stored, "written": written, "path": str(eng.cfg.equity_path)}


@_safe(default=pd.DataFrame)
def price_history(market: str, ticker: str, years: int = 2) -> pd.DataFrame:
    """차트용 **원주가** 일봉(손절·익절선과 같은 단위)."""
    eng, now = make_engine(), deps.clock()
    if hasattr(eng.bars, "frame"):
        df = eng.bars.frame(market, ticker, now)
    else:
        s = eng.bars.get(market, ticker, now)
        df = pd.DataFrame([(b.open, b.high, b.low, b.close, 0) for b in s.bars], columns=["open", "high", "low", "close", "volume"],
                          index=pd.to_datetime([b.date for b in s.bars]))
    if df is None or df.empty:
        return pd.DataFrame(columns=["open", "high", "low", "close", "volume"])
    return df[df.index >= pd.Timestamp(now.date() - timedelta(days=int(years * 365.25)))]


def _known_name(market: str, ticker: str) -> str:
    """스크리너 종목표에 있는 이름. 없거나 읽을 수 없으면 빈 문자열."""
    try:
        from screener.data import db

        if not db.DEFAULT_DB.exists():
            return ""
        conn = db.get_connection()
        try:
            row = conn.execute("SELECT name FROM tickers WHERE ticker=? AND market=?", (ticker, market)).fetchone()
        finally:
            conn.close()
        return str(row[0] or "") if row else ""
    except Exception as e:  # noqa: BLE001 — 이름은 참고 정보다
        log.warning("name lookup failed: %s", e.__class__.__name__)
        return ""


@_safe()
def lookup(market: str, ticker: str) -> dict:
    """종목 하나의 이름·현재가·ATR(장부에 없어도 된다). 직접 입력과 주문 티켓이 종목을 확인할 때 쓴다."""
    eng, now = make_engine(), deps.clock()
    market = str(market or "").strip().upper()
    ticker = _clean_ticker(market, ticker)
    s, h = eng.bars.get(market, ticker, now), eng.store.read_book().find(f"{market}:{ticker}")
    price, atr = s.last_price, s.atr
    note = s.error or G.bars_stale(market, s.last.date if s.last else None, now, eng.cfg.stale_biz_days) or ""
    if not note and not s.last_completed:
        note = "장중 시세(지연될 수 있음)"
    return {"ok": price is not None, "errors": [] if price is not None else [s.error or "가격 없음"],
            "key": f"{market}:{ticker}", "market": market, "ticker": ticker,
            "name": (h or {}).get("name") or _known_name(market, ticker) or ticker,
            "shares": R.rules_from_holding(h).shares if h else 0, "price": None if price is None else float(price),
            "price_date": s.last_date.isoformat() if s.last_date else None, "price_note": note,
            "atr": None if atr is None else float(atr),
            "stop_2_5atr": ticks.round_down(market, price - 2.5 * atr) if price and atr and price > 2.5 * atr else None}


@_safe()
def suggest_bracket(key: str) -> dict:
    eng = make_engine()
    h = eng.store.read_book().find(key)
    if h is None:
        raise ValueError(f"장부에 없는 종목입니다: {key}")
    r, s, cost = R.rules_from_holding(h), eng.bars.get(*parse_key(key), deps.clock()), _finite(h.get("cost"))
    price, atr = s.last_price, s.atr
    snap = lambda v: ticks.round_nearest(r.market, v) if v and v > 0 else None      # noqa: E731
    basis = "cost" if cost and (r.stop is None or r.stop < cost) else "price"
    entry = cost if basis == "cost" else price
    risk = entry - r.stop if entry and r.stop and entry > r.stop else None
    return {"ok": True, "errors": [s.error] if s.error else [], "price": price, "atr": atr,
            "stop_2_5atr": ticks.round_down(r.market, price - 2.5 * atr) if price and atr and price > 2.5 * atr else None,
            "breakeven": ticks.round_up(r.market, cost) if cost else None, "r_basis": basis,
            "tp_2r": snap(entry + 2 * risk) if risk else None, "tp_3r": snap(entry + 3 * risk) if risk else None}


# ---------------------------------------------------------------- 장부 편집
def _is_kr_code(t: str) -> bool:
    """KRX 단축코드(숫자, 또는 0101N0처럼 영문 섞임). 한글 6글자 이름을 코드로 오인하지 않는다."""
    return len(t) == 6 and t.isascii() and t.isalnum() and any(c.isdigit() for c in t)


def _search_kr_names(text: str, limit: int = 8) -> list[tuple[str, str]]:
    """스크리너 종목표에서 이름에 text가 들어간 국내 종목(시가총액 큰 순)."""
    from screener.data import db

    if not db.DEFAULT_DB.exists():
        return []
    like = "%" + text.replace("\\", "").replace("%", "").replace("_", "") + "%"
    conn = db.get_connection()
    try:
        return [(str(t), str(n)) for t, n in conn.execute(
            "SELECT ticker, name FROM tickers WHERE market='KR' AND REPLACE(name,' ','') LIKE ? "
            "ORDER BY market_cap DESC LIMIT ?", (like.replace(" ", ""), limit))]
    finally:
        conn.close()


@_safe()
def find_ticker(market: str, text: str) -> dict:
    """국내 종목 이름 → 6자리 코드. 코드와 미국 티커는 그대로 돌려준다.

    하나로 정해질 때만 고른다. 여러 개가 맞으면 후보를 보여 주고 고르지 않는다 — 다른 종목을 주문하면 안 된다."""
    market, t = str(market or "").strip().upper(), str(text or "").strip()
    if market != "KR" or not t or _is_kr_code(t.upper()):
        return {"ok": True, "errors": [], "ticker": t.upper(), "name": "", "matches": []}
    rows = _search_kr_names(t)
    same = [r for r in rows if r[1].replace(" ", "").lower() == t.replace(" ", "").lower()]
    pick = same if len(same) == 1 else rows
    out = {"ok": len(pick) == 1, "errors": [], "ticker": pick[0][0] if len(pick) == 1 else "", "name": pick[0][1] if len(pick) == 1 else "",
           "matches": [{"ticker": a, "name": b} for a, b in rows]}
    if not rows:
        out["errors"] = [f"'{t}' 이름의 국내 종목을 찾지 못했습니다 — 6자리 코드를 넣으세요"]
    elif len(pick) > 1:
        out["errors"] = [f"'{t}'에 맞는 종목이 여러 개입니다: " + " · ".join(f"{b} {a}" for a, b in rows) + " — 이름을 더 적거나 코드를 넣으세요"]
    return out


def _clean_ticker(market: str, ticker) -> str:
    t = str(ticker or "").strip().upper()
    if market not in B.MARKETS:
        raise ValueError(f"시장은 KR 또는 US여야 합니다: {market!r}")
    if market == "KR" and not _is_kr_code(t):
        raise ValueError(f"국내 종목코드는 6자리여야 합니다: {t!r}")
    if not t or not all(c.isalnum() or c in ".-" for c in t):
        raise ValueError(f"티커 형식이 올바르지 않습니다: {t!r}")
    return t


@_safe()
def save_holding(payload: dict, *, create: bool) -> dict:
    """보유 항목 추가(create=True)·수정. 수정은 payload에 있는 항목만 바꾸고 나머지 필드는 보존한다."""
    eng, warnings = make_engine(), []
    market = str(payload.get("market") or "").strip().upper()
    ticker = _clean_ticker(market, payload.get("ticker"))
    key, fields = f"{market}:{ticker}", {}
    for name, label in (("shares", "수량"), ("cost", "평균 단가")):
        if create or name in payload:
            # 미국 주식은 소수점 보유가 가능하다. 국내는 정수만.
            fields[name] = _num(payload.get(name), label, integer=name == "shares" and market == "KR", allow_none=False)
    if "shares" in fields:
        fields["shares"] = norm_qty(fields["shares"])
        if fields["shares"] <= 0:
            raise ValueError("수량이 너무 작습니다")
    if "cost" in fields:
        fields["cost"] = _store_num(market, fields["cost"])
    if "buy_date" in payload:
        d = payload["buy_date"]
        d = d.isoformat()[:10] if isinstance(d, (date, datetime)) else (str(d).strip() or None) if d else None
        if d:
            try:
                d = date.fromisoformat(d).isoformat()
            except ValueError:
                raise ValueError(f"매수일은 YYYY-MM-DD 형식이어야 합니다: {d!r}") from None
            if d > mh.local_date("KR", deps.clock()).isoformat():
                raise ValueError("매수일이 미래입니다")
        fields["buy_date"] = d
    for name in ("name", "theme", "thesis"):
        if name in payload:
            fields[name] = str(payload[name] or "").strip()
    with eng.store.edit_book() as book:
        h = book.find(key)
        if create:
            if any(isinstance(x, dict) and same_symbol(holding_key(x), key) for x in book.holdings):
                raise ValueError(f"이미 장부에 있는 종목입니다: {key}")
            h = {"ticker": ticker, "market": market, "name": fields.get("name") or ticker, "shares": fields["shares"],
                 "cost": fields["cost"], "stop": None, "stop_basis": "close"}
            h.update({k: v for k, v in fields.items() if k not in h and v})
            book.holdings.append(h)
        else:
            if h is None:
                raise ValueError(f"장부에 없는 종목입니다: {key}")
            if eng.cfg.mode != "paper" and "shares" in fields and fields["shares"] != h.get("shares"):
                warnings.append("증권사 수량과 달라지면 자동 매도가 멈춥니다 — 수량은 동기화로 맞추는 것이 안전합니다.")
            for k, v in fields.items():
                if k in h or v:
                    h[k] = v
        out = dict(h)
    return {"ok": True, "errors": [], "warnings": warnings, "key": key, "holding": out}


@_safe()
def delete_holding(key: str) -> dict:
    eng = make_engine()
    with eng.action():
        if eng.store.read_book().find(key) is None:
            raise ValueError(f"장부에 없는 종목입니다: {key}")
        live, guards = [o for o in eng.journal.open_orders() if o.holding_key == key], eng._protects(key)
        # 지울 수 있는지 **먼저** 확인하고, 그 다음에만 서버 보호주문을 걷는다
        if len(live) > len(guards) or any(o.status == B.ST_UNKNOWN for o in live):
            raise ValueError("진행 중인 주문이 있습니다 — 먼저 취소하거나 결과를 확인하세요(보호주문은 그대로 있습니다)")
        if guards and eng.broker is None:
            raise ValueError("증권사에 연결되지 않아 서버 보호주문을 취소할 수 없습니다: " + "; ".join(eng.config_errors))
        if not all([eng._cancel(o, "engine") for o in guards]):
            eng.sync_protection(key)
            raise ValueError("서버 보호주문의 취소가 확인되지 않아 삭제하지 않았습니다 — 증권사 앱에서 확인하세요")
        with eng.store.edit_book() as book:
            if not book.remove(key):
                raise ValueError(f"장부에 없는 종목입니다: {key}")
        with eng.store.edit_state() as st:
            st["rules"].pop(key, None)
            st["protect"].pop(key, None)
    return {"ok": True, "errors": [], "key": key}


# ---------------------------------------------------------------- 출구 규칙
_PROTECT_NOTE = "{}: 증권사 서버가 가격을 감시해 자동으로 매도합니다.{} 실제 등록 여부는 보호 상태를 확인하세요."
_US_HOURS = " 미국 주식은 데이마켓·프리·애프터마켓 가격에도 발동할 수 있습니다."
_BRACKET_DEFAULTS = {"stop_basis": "close", "stop_mode": "alert", "take_profit": None, "tp_basis": "touch",
                     "tp_mode": "alert", "tp_shares": None, "trail_atr_mult": None, "stop": None}


@_safe()
def save_bracket(key: str, *, stop, stop_basis, stop_mode, take_profit, tp_basis, tp_mode, tp_shares, trail_atr_mult,
                 confirm_immediate: bool = False, confirm_live: bool = False) -> dict:
    return _save_bracket(key, {"stop": stop, "stop_basis": stop_basis, "stop_mode": stop_mode, "take_profit": take_profit,
                               "tp_basis": tp_basis, "tp_mode": tp_mode, "tp_shares": tp_shares,
                               "trail_atr_mult": trail_atr_mult}, KINDS, confirm_immediate, confirm_live)


@_safe()
def arm_rule(key: str, kind: str, *, confirm_immediate: bool = False, confirm_live: bool = False) -> dict:
    """장부에 있는 가격 그대로 한 규칙만 자동 매도로 승인한다(CLI arm)."""
    return _switch_mode(key, (kind,), R.MODE_AUTO, confirm_immediate, confirm_live)


@_safe()
def disarm_rule(key: str, kind: Optional[str] = None) -> dict:
    return _switch_mode(key, (kind,) if kind else KINDS, R.MODE_ALERT, True, True)


def _switch_mode(key, kinds, mode, confirm_immediate, confirm_live) -> dict:
    h = make_engine().store.read_book().find(key)
    if h is None:
        raise ValueError(f"장부에 없는 종목입니다: {key}")
    r = R.rules_from_holding(h)
    for k in kinds:
        if mode == R.MODE_AUTO and r.invalid_reason(k):
            raise ValueError(f"{r.invalid_reason(k)} — 화면에서 값을 고친 뒤 승인하세요")
    new = {"stop": r.stop, "stop_basis": r.stop_basis, "stop_mode": r.stop_mode, "take_profit": r.take_profit,
           "tp_basis": r.tp_basis, "tp_mode": r.tp_mode, "tp_shares": r.tp_shares, "trail_atr_mult": r.trail_atr_mult}
    for k in kinds:
        new[f"{k}_mode"] = mode
    return _save_bracket(key, new, kinds, confirm_immediate, confirm_live, explicit=True)


def _save_bracket(key: str, new: dict, kinds, confirm_immediate: bool, confirm_live: bool, explicit: bool = False) -> dict:
    """검증 → 호가 스냅 → 경고·확인 → 장부 저장 → ``kinds``의 auto 규칙 승인(이미 같은 내용으로 승인된 규칙은 유지)."""
    eng = make_engine()
    market, _ = parse_key(key)
    for f, ok in (("stop_basis", ("close", "touch")), ("tp_basis", ("close", "touch")),
                  ("stop_mode", ("alert", "auto")), ("tp_mode", ("alert", "auto"))):
        if new[f] not in ok:
            raise ValueError(f"{f} 값이 올바르지 않습니다: {new[f]!r}")
    new = dict(new, stop=_num(new["stop"], "손절가"), take_profit=_num(new["take_profit"], "익절가"),
               tp_shares=_num(new["tp_shares"], "익절 수량", integer=True), trail_atr_mult=_num(new["trail_atr_mult"], "트레일링 배수"))
    if new["trail_atr_mult"] and not 0.5 <= new["trail_atr_mult"] <= 20:
        raise ValueError("트레일링 배수는 0.5~20 사이여야 합니다")
    with eng.action():
        # 화면이 모르는 체결·결과 불명 주문을 먼저 확인한다(방금 팔린 수량을 다시 걸지 않게)
        moved = eng._reconcile(key) if eng.broker is not None and not eng.config_errors else False
        h = eng.store.read_book().find(key)
        if h is None:
            raise ValueError(f"장부에 없는 종목입니다: {key}" + (" (방금 전량 매도됐습니다)" if moved else ""))
        old = R.rules_from_holding(h)
        for f, cur in (("stop", old.stop), ("take_profit", old.take_profit)):
            if new[f] is not None and new[f] != cur:        # 손대지 않은 기존 가격은 그대로 둔다
                new[f] = ticks.round_nearest(market, new[f])
        s = eng.bars.get(*parse_key(key), deps.clock())
        price = s.last_price
        warnings = R.level_warnings(market, price, new["stop"], new["take_profit"], s.atr, new["stop_basis"])
        if price is None:
            warnings.append(f"⚠️ 현재가를 확인하지 못했습니다({s.error or '시세 없음'})")
        state = eng.store.read_state()["rules"].get(key, {})
        nr = R.rules_from_holding({**h, **new})

        finished: list[str] = []

        def needs_arm(kind: str) -> bool:
            if nr.mode(kind) != R.MODE_AUTO:
                return False
            rule = state.get(kind, {})
            same = (old.basis(kind), old.level(kind), old.tp_shares if kind == R.KIND_TP else 0) == \
                   (nr.basis(kind), nr.level(kind), nr.tp_shares if kind == R.KIND_TP else 0)
            if same and rule.get("status") == "done" and not explicit and eng._approval_gap(kind, nr, rule) is None:
                finished.append(kind)       # 이미 다 판 규칙을 다른 칸을 고치다가 되살리지 않는다
                return False
            return not (same and rule.get("status") != "done" and eng._alert_only_reason(kind, nr, rule) is None)

        arming = [k for k in kinds if needs_arm(k)]
        eng.user_saved, eng.user_off = True, {k for k in kinds if nr.mode(k) != R.MODE_AUTO and old.mode(k) == R.MODE_AUTO}
        if new["tp_shares"] and new["tp_shares"] > old.shares and (R.KIND_TP in arming or new["tp_shares"] != old.tp_shares):
            raise ValueError(f"익절 수량 {new['tp_shares']}주가 보유 {old.shares}주를 넘습니다")
        if moved and arming:        # 사용자가 본 화면은 이 체결 전의 것이다 — 승인하지 않고 다시 보게 한다
            eng.sync_protection(key)
            return {"ok": False, "changed": True, "armed": [], "warnings": [], "protection": eng.protection_view(key),
                    "errors": ["방금 이 종목의 체결이 확인되어 저장하지 않았습니다 — 화면을 새로 고쳐 남은 수량과 규칙을 확인한 뒤 다시 저장하세요"],
                    "events": [e["text"] for e in eng.events], "stop": new["stop"], "take_profit": new["take_profit"]}
        for k in arming:
            if nr.level(k) is None:
                raise ValueError(f"자동 {'손절' if k == R.KIND_STOP else '익절'}을 켜려면 가격을 입력하세요")
        if arming and eng.config_errors:
            raise ValueError("설정 오류가 있어 자동 매도를 승인할 수 없습니다: " + "; ".join(eng.config_errors))
        unknown = eng.unknown_orders(key) if arming else []
        if arming and key in eng.unsynced and not unknown:
            raise ValueError("이 종목의 걸려 있는 주문 상태를 확인하지 못해 승인하지 않았습니다(방금 체결됐을 수 있습니다) — 잠시 뒤 다시 저장하세요")
        if unknown and (key in eng.unsynced or eng.maybe_ours(key)):
            raise ValueError("결과가 확인되지 않은 주문이 있는데 증권사에서 확인하지 못해 승인하지 않았습니다 — 그 주문이 살아 있으면 두 번 팔릴 수 "
                             "있습니다. 연결을 확인하거나, 증권사 앱에서 그 종목의 주문을 정리한 뒤 다시 승인하세요")
        if unknown:
            warnings.append(f"⛔ 결과가 확인되지 않은 주문 {len(unknown)}건이 있습니다 — 증권사 앱에서 체결 여부를 확인하고 수량을 "
                            "맞춘 뒤 승인하세요(승인하면 그 주문은 종결 처리됩니다).")
        need_now = any(w.startswith("⛔") for w in warnings) and not confirm_immediate
        need_live = bool(arming) and eng.cfg.mode == "live" and not confirm_live
        if need_now or need_live:
            errs = (["즉시 발동 경고를 확인해야 저장됩니다"] if need_now else []) + \
                   (["실전 자동 매도 동의가 필요합니다"] if need_live else [])
            return {"ok": False, "errors": errs, "needs_confirm": need_now, "needs_confirm_live": need_live,
                    "warnings": warnings, "stop": new["stop"], "take_profit": new["take_profit"]}
        if arming:
            bad = s.error or G.bars_stale(market, s.last.date if s.last else None, deps.clock(), eng.cfg.stale_biz_days)
            if bad:
                raise ValueError(f"시세를 확인할 수 없어 자동 매도를 승인하지 않았습니다(저장 안 함): {bad}")
            for k in arming:
                if s.level_out_of_range(k, nr.level(k)):
                    raise ValueError(f"{'손절가' if k == R.KIND_STOP else '익절가'} {ticks.fmt_price(market, nr.level(k))} 가 최근 2년 "
                                     "시세 범위 밖입니다 — 분할·병합 전 가격이 아닌지 확인하세요(저장 안 함)")
        with eng.store.edit_book() as book:
            h = book.find(key)
            if h is None:
                raise ValueError(f"장부에 없는 종목입니다: {key}")
            for f, v in new.items():
                v = _store_num(market, v) if f in ("stop", "take_profit") else v
                if f in h or v != _BRACKET_DEFAULTS[f]:
                    h[f] = v
        for o in unknown:
            eng.abandon(o)
        for k in kinds:
            if k in arming:
                hit = price is not None and (nr.stop >= price if k == R.KIND_STOP else nr.take_profit <= price)
                eng.arm(key, k, breach_ack=bool(confirm_immediate and hit))
            elif nr.mode(k) != R.MODE_AUTO:
                eng.disarm(key, k)
        eng._cancel_orphans(key)    # 바뀐·해제된 규칙으로 걸려 있던 주문 정리
        protection = eng.sync_protection(key)       # 서버 보호주문은 저장 즉시 맞춘다(실패해도 저장은 유지)
    notes, served = [], protection["supported"]
    if finished:
        notes.append("익절: 이 규칙은 이미 체결이 끝났습니다 — 다시 쓰려면 가격을 바꾸거나 껐다 켜세요." if R.KIND_TP in finished else
                     "손절: 이 규칙은 이미 매도를 마쳤습니다.")
    if R.KIND_STOP in arming:
        notes.append("손절: 다음 21시 점검부터 종가로 판정합니다(점검이 돌아야 합니다)." if nr.stop_basis == "close"
                     else _PROTECT_NOTE.format("손절", _US_HOURS if market == "US" else "") if served
                     else "손절: 실시간 감시가 돌 때만 장중에 바로 매도합니다. 감시가 꺼져 있으면 21시 점검이 사후 판정합니다.")
    if R.KIND_TP in arming:
        notes.append(_PROTECT_NOTE.format("익절", _US_HOURS if market == "US" else "") if served and nr.tp_basis == "touch"
                     else "익절: 다음 21시 점검이 익절가 지정가 주문을 겁니다(점검이 돌아야 합니다)." if nr.tp_basis == "touch"
                     else "익절: 다음 21시 점검부터 종가로 판정합니다(점검이 돌아야 합니다).")
    return {"ok": True, "errors": [], "warnings": warnings, "notes": notes, "armed": arming, "stop": new["stop"],
            "take_profit": new["take_profit"], "events": [e["text"] for e in eng.events], "protection": protection}


# ---------------------------------------------------------------- 동기화
def _split_factor(qty0: float, cost0: Optional[float], qty1: float, cost1: Optional[float]) -> Optional[float]:
    """수량이 f배, 평단이 1/f배(2% 안)면 분할·병합이다 → f(1주가 몇 주가 됐는가). 아니면 None."""
    if not (qty0 and cost0 and qty1 and cost1) or min(qty0, cost0, qty1, cost1) <= 0:
        return None
    f = qty1 / qty0
    # 장부 평단은 수수료·손 입력으로 몇 % 다를 수 있다 → 수량이 흔한 분할 배수면 평단은 넉넉히(15%) 본다.
    # 추가 매수는 평단이 1/f로 줄지 않으므로 여기 걸리지 않는다.
    loose = 0.15 if near_split_ratio(f) else 0.02
    return f if abs(f - 1) > 0.02 and abs(f * cost1 / cost0 - 1) <= loose else None


def _apply_split(h: dict, market: str, factor: float) -> None:
    """손절가·익절가·익절 수량을 새 단위로 환산한다(가격 ÷ f, 수량 × f)."""
    r = R.rules_from_holding(h)
    for f, v in (("stop", r.stop), ("take_profit", r.take_profit)):
        if v is not None:
            h[f] = _store_num(market, ticks.round_nearest(market, v / factor))
    if r.tp_shares is not None:
        h["tp_shares"] = max(1, int(round(r.tp_shares * factor)))


def _balances(eng: Engine) -> tuple[list, bool]:
    """증권사 잔고. 장부에는 종목이 있는데 잔고가 비어 오면 한 번 더 읽는다 → (잔고, 두 번 다 비었나)."""
    keys = {holding_key(h) for h in eng.store.read_book().holdings if isinstance(h, dict)} | {o.holding_key for o in eng.journal.orders().values()}
    pos = [p for p in eng.fresh_positions(keys) if p.qty > 0]
    if pos or not any(isinstance(h, dict) and shares_of(h) > 0 for h in eng.store.read_book().holdings):
        return pos, False
    eng.sleep(1.0)
    pos = [p for p in eng.broker.get_positions() if p.qty > 0]
    return pos, not pos


EMPTY_WARNING = ("🚨 증권사가 빈 잔고를 돌려줬습니다. 일시 오류일 수 있어 한꺼번에 지우지 않습니다 — 정말 다 판 종목만 하나씩 골라 적용하세요.")


def _diffs(eng: Engine, positions: list) -> list[dict]:
    book: dict[str, dict] = {}
    for h in eng.store.read_book().holdings:
        if isinstance(h, dict) and shares_of(h) > 0:
            book.setdefault(holding_key(h), h)
    pos = {f"{p.market}:{p.ticker}": p for p in positions}
    out = []
    for k in sorted(set(book) | set(pos)):
        h, p = book.get(k), pos.get(k)
        b = {"shares": h.get("shares"), "cost": h.get("cost"), "name": h.get("name")} if h else None
        r = {"shares": norm_qty(p.qty), "cost": p.avg_price, "name": p.name} if p else None
        factor = _split_factor(shares_of(h), to_number(h.get("cost")), p.qty, p.avg_price) if h and p else None
        if h is None:
            kind = "new"
        elif p is None:
            kind = "closed"
        elif factor:
            kind = "split"
        elif G.g8_qty_match(shares_of(h), p.qty):
            kind = "qty"
        elif p.avg_price and abs((to_number(h.get("cost")) or 0) / p.avg_price - 1) > 0.005:
            kind = "cost"
        else:
            continue
        # 평단이 크게 달라졌는데 분할로 딱 떨어지지 않는다(분할과 매매가 겹쳤을 수 있다) → 가격을 환산하지 않고 승인만 푼다
        c0, c1 = to_number(h.get("cost")) if h else None, p.avg_price if p else None
        doubt = bool(not factor and c0 and c1 and not 1 / 1.4 < c1 / c0 < 1.4)
        out.append({"key": k, "kind": kind, "book": b, "broker": r, **({"factor": factor} if factor else {}), **({"doubt": True} if doubt else {})})
    return out


@_safe()
def sync_preview() -> dict:
    eng = make_engine()
    if not eng.cfg.applies_fills_to_book:
        return {"ok": True, "errors": [], "supported": False, "diffs": [], "message": "페이퍼 모드는 증권사 잔고가 없습니다"}
    if eng.config_errors:
        return {"ok": False, "errors": eng.config_errors, "supported": True, "diffs": []}
    with eng.action():          # 잔고를 다시 읽는 동안 대사가 체결을 장부에 적을 수 있다 — 점검과 겹치지 않게 잠근다
        pos, empty = _balances(eng)
    return {"ok": True, "errors": [], "supported": True, "diffs": _diffs(eng, pos), "empty_balance": empty,
            "warnings": [EMPTY_WARNING] if empty else []}


@_safe()
def sync_apply(keys: Optional[list] = None) -> dict:
    """증권사 잔고로 장부를 맞춘다. 먼저 대사해 체결분을 반영한다(같은 체결을 두 번 빼지 않게).

    주문 상태를 확인하지 못한 종목은 건너뛴다. 잔고가 통째로 비어 오면 ``keys``로 고른 종목만 지운다."""
    eng = make_engine()
    if not eng.cfg.applies_fills_to_book:
        raise ValueError("페이퍼 모드에서는 동기화할 수 없습니다")
    if eng.config_errors:
        raise ValueError("; ".join(eng.config_errors))
    applied, skipped, warnings = [], [], []
    with eng.action():
        for _ in range(3):          # 잔고를 읽는 사이 체결되면 다시 읽는다 — 잔고와 체결이 같은 시점이어야 한다
            eng.unsynced.clear()
            eng._reconcile()
            pos, empty = _balances(eng)
            if not eng._reconcile():
                break
        diffs = [d for d in _diffs(eng, pos) if keys is None or d["key"] in keys]
        if empty:
            warnings.append(EMPTY_WARNING)
            if keys is None:
                diffs = []
        for d in [d for d in diffs if d["key"] in eng.unsynced and not all(o.status == B.ST_UNKNOWN and not o.is_protect
                                                                          for o in eng.journal.open_orders() if o.holding_key == d["key"])]:
            diffs.remove(d)
            skipped.append(d["key"])
            warnings.append(f"⚠️ {d['key']}: 주문 상태를 확인하지 못해 건너뛰었습니다 — 체결이 두 번 빠질 수 있어 연결이 돌아온 뒤 다시 하세요")
        for d in diffs:             # 결과 불명 주문은 지금 잔고에 이미 반영돼 있을 수 있다 → 나중에 확인돼도 장부에서 또 빼지 않는다
            for o in eng.unknown_orders(d["key"]):
                eng.journal.append("freeze", o.key)
        since = iso(deps.clock() - timedelta(days=30))
        recent = {k: v for k, v in eng.store.read_state()["gone"].items() if str(v.get("at")) >= since}
        with eng.store.edit_book() as book:
            for d in diffs:
                h, b, (m, t) = book.find(d["key"]), d["broker"], parse_key(d["key"])
                if d["kind"] == "closed":
                    book.remove(d["key"])
                elif d["kind"] == "new":
                    fresh = {"ticker": t, "market": m, "name": b["name"] or t, "shares": b["shares"],
                             "cost": _store_num(m, b["cost"]), "stop": None, "stop_basis": "close"}
                    was = recent.get(d["key"])
                    if was:         # 방금 우리가 다 판 것으로 적은 종목이다 → 메모·이름·자리를 되살리고 규칙 값만 비운다
                        entry = {**was["entry"], "shares": fresh["shares"], "cost": fresh["cost"], "stop": None}
                        entry.update({f: v for f, v in _BRACKET_DEFAULTS.items() if f in entry})
                        book.holdings.insert(min(int(was["index"]), len(book.holdings)), entry)
                    else:
                        book.holdings.append(fresh)
                else:
                    h["shares"], h["cost"] = b["shares"], _store_num(m, b["cost"]) or h.get("cost")
                    if d["kind"] == "split":
                        _apply_split(h, m, d["factor"])
                applied.append(d)
        for d in applied:
            eng.journal.append("sync", d["key"], kind=d["kind"], book=d["book"], broker=d["broker"])
            if d["kind"] == "split" or d.get("doubt"):      # 새 단위 가격을 사람이 확인하고 다시 승인해야 한다
                was = any(eng.store.rule(d["key"], k).get("armed_at") for k in KINDS)
                for k in KINDS:
                    eng.disarm(d["key"], k)
                if was:
                    eng._emit(f"⚠️ {d['broker']['name'] or d['key']} " + ("분할·병합에 맞춰 손절가·익절가를 환산했습니다" if d["kind"] == "split" else
                              "평균단가가 크게 달라졌습니다(분할·병합일 수 있음)") + " — 자동 매도를 껐으니 가격을 확인하고 다시 승인하세요",
                              d["key"], level="error")
        eng._cancel_orphans()               # 장부에서 사라진 종목의 주문
        protection = {d["key"]: eng.sync_protection(d["key"]) for d in applied if d["kind"] != "closed"}
    return {"ok": not skipped, "errors": [w for w in warnings if skipped and "건너뛰었" in w], "warnings": warnings, "applied": applied,
            "skipped": skipped, "empty_balance": empty, "protection": protection, "events": [e["text"] for e in eng.events]}


# ---------------------------------------------------------------- 수동 주문
def _sizing(eng: Engine, market: str, entry: float, stop: float) -> Optional[dict]:
    """scripts/position_size.py의 R% 사이징을 그대로 쓴다(권장 수량 표시용)."""
    try:
        spec = importlib.util.spec_from_file_location("_position_size", eng.cfg.repo_root / "scripts" / "position_size.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        pf = {**mod.DEFAULTS, **(read_json(eng.cfg.portfolio_path, {}) or {})}
        acct = float(pf["account_krw"] if market == "KR" else pf["account_usd"])
        risk, cap = float(pf["risk_pct"]), float(pf["max_pos_pct"])
        return {**mod.size_position(entry, stop, acct, risk, cap), "account": acct, "risk_pct": risk, "max_pos_pct": cap}
    except Exception as e:  # noqa: BLE001 — 참고 정보라 없어도 주문 검토는 된다
        log.warning("sizing unavailable: %s", e.__class__.__name__)
        return None


@_safe()
def sizing(market: str, entry, stop) -> dict:
    """권장 수량만 계산한다(네트워크 없음). ``preview_order``의 ``sizing``과 같은 식·같은 계좌값."""
    entry, stop = _num(entry, "진입가", allow_none=False), _num(stop, "손절가", allow_none=False)
    z = _sizing(make_engine(), str(market or "").strip().upper(), entry, stop)
    if z is None:
        raise ValueError("권장 수량을 계산할 수 없습니다(계좌 설정 확인)")
    return {**z, "errors": [] if z.get("ok") else [z["reason"]]}


def _preview(eng: Engine, payload: dict) -> tuple[dict, Optional[B.OrderRequest]]:
    errors, warnings, confirm = [], [], []
    now = deps.clock()
    market = str(payload.get("market") or "").strip().upper()
    ticker = _clean_ticker(market, payload.get("ticker"))
    key, side = f"{market}:{ticker}", str(payload.get("side") or "").lower()
    otype, when = str(payload.get("order_type") or B.TYPE_LIMIT), str(payload.get("when") or B.WHEN_NOW)
    qty = _num(payload.get("qty"), "수량", integer=True, allow_none=False)
    limit = _num(payload.get("limit_price"), "지정가") if otype == B.TYPE_LIMIT else None
    if limit and not ticks.is_valid(market, limit):
        snapped = ticks.round_down(market, limit)
        warnings.append(f"지정가를 호가단위에 맞춰 {ticks.fmt_price(market, snapped)} 로 조정했습니다")
        limit = snapped
    req = B.OrderRequest(market, ticker, side, qty, otype, limit, when)
    req.validate()
    cur = "KRW" if market == "KR" else "USD"
    out = {"ok": False, "errors": errors, "warnings": warnings, "needs_confirm": confirm, "request": req.to_dict(),
           "est_notional": None, "currency": cur, "sizing": None}
    for why in (G.g1_config(eng.config_errors), G.g2_kill(eng.store.read_state()["kill"]), G.g5_price(req)):
        if why:
            errors.append(why)
    if eng.config_errors or eng.broker is None:
        return out, req
    caps = eng.broker.capabilities()
    if market not in caps.markets:
        errors.append("이 증권사 연결은 해당 시장을 지원하지 않습니다")
    if when == B.WHEN_NOW:
        why = G.g6_session(req, now)
        if why:
            errors.append(f"{why} — " + ("장 열리기 전에 내려면 '미리 내기'를 선택하세요" if caps.can("next_open_immediate", market) else
                                         "'다음 정규장' 예약을 선택하세요"))
        if otype == B.TYPE_MARKET and not caps.can("market_order", market):
            errors.append("이 시장은 시장가 주문을 지원하지 않습니다 — 지정가를 쓰세요")
    elif when == B.WHEN_CLOSE:
        if otype != B.TYPE_LIMIT or not caps.can("close_auction_limit", market):
            errors.append("이 시장은 종가 지정가(LOC) 주문을 지원하지 않습니다")
    elif not caps.can("next_open_market" if otype == B.TYPE_MARKET else "next_open_limit", market):
        errors.append("이 시장은 다음 정규장 예약(해당 주문 유형)을 지원하지 않습니다")
    # 기준가: 장중 즉시 주문이면 현재가(신선도 검사), 아니면 마지막 종가
    ref = None
    if when == B.WHEN_NOW and mh.is_open(market, now):
        q, bad = eng._quote(key)
        ref = q.price if q else None
        if bad:
            (errors if otype == B.TYPE_MARKET else warnings).append(bad)
    else:
        if when == B.WHEN_NEXT_OPEN and caps.can("next_open_immediate", market):
            warnings.append("⚠️ 이 주문은 접수되는 즉시 유효합니다 — 정규장이 열리기 전 데이·프리마켓 가격에 체결될 수 있습니다")
        s = eng.bars.get(market, ticker, now)
        ref = s.last.close if s.last else None
        if ref is None:
            (errors if otype == B.TYPE_MARKET else warnings).append("직전 종가를 확인할 수 없습니다")
    px = limit or ref
    if px:
        out["est_notional"] = px * qty
    if limit and ref:
        gap = (limit / ref - 1) * 100
        if (side == B.SIDE_BUY and gap > 5) or (side == B.SIDE_SELL and gap < -5):
            confirm.append(f"⚠️ 지정가가 기준가 {ticks.fmt_price(market, ref)} 대비 {gap:+.1f}% — 불리한 가격입니다. 오타가 아닌지 확인하세요")
        if market == "KR" and abs(gap) > 30:
            errors.append("지정가가 가격제한폭(±30%) 밖입니다")
    h = eng.store.read_book().find(key)
    if side == B.SIDE_SELL:
        have = R.rules_from_holding(h).shares if h else 0
        if qty > have:
            errors.append(f"매도 수량 {qty}주가 장부 보유 {have}주를 넘습니다")
        avail = eng._sellable(key)
        if avail is not None and qty > avail:
            errors.append(f"매도 가능 수량은 {avail}주입니다(걸려 있는 주문이 있으면 먼저 취소하세요)")
        if eng.unknown_orders(key):
            confirm.append("⛔ 이 종목에 결과가 확인되지 않은 주문이 있습니다 — 이중 매도가 아닌지 증권사 앱에서 확인하세요")
    else:
        try:
            cash = eng.broker.get_cash().get(cur)
        except B.BrokerError as e:
            cash = None
            warnings.append(f"현금 조회 실패: {_err(e)}")
        try:
            acct = read_json(eng.cfg.account_state_path, None)
        except StoreError:
            acct = {"block_new": True, "reasons": ["계좌 상태 파일을 읽을 수 없음"]}
        e2, c2 = G.g9_buy(out["est_notional"] or 0.0, eng.cfg.max_order(market), cash, acct, market)
        errors.extend(e2)
        confirm.extend(c2)
        stop = _num(payload.get("stop"), "손절가")
        if stop and px:
            out["sizing"] = _sizing(eng, market, px, stop)
            z = out["sizing"]
            if z and z.get("ok") and qty > z["shares"]:
                warnings.append(f"⚠️ 리스크 기준 권장 수량 {z['shares']}주를 넘습니다")
            elif z and not z.get("ok"):
                errors.append(z["reason"])
        elif not stop:
            warnings.append("⚠️ 손절가 없이 매수합니다 — 매수 전에 손절가를 정하세요")
        target = _num(payload.get("take_profit"), "익절가")      # 계획만 적어 둔다 — 체결 뒤 화면이 규칙으로 저장할지 묻는다
        if target:
            target = ticks.round_nearest(market, target)
            if px and target <= px:
                errors.append("익절가가 매수가 이하 — 익절은 매수가보다 위여야 합니다")
            if stop and target <= stop:
                errors.append("익절가가 손절가 이하 — 두 가격을 확인하세요")
    out["ok"] = not errors
    return out, req


@_safe()
def preview_order(payload: dict) -> dict:
    return _preview(make_engine(), payload)[0]


def _order_dict(o) -> dict:
    """저널 한 건 + 화면이 체결 결과를 설명할 때 쓰는 값(평단, 발동한 규칙 가격, 매수 때 정한 손절가)."""
    return {**o.to_dict(), "cost": _finite(o.meta.get("cost")), "level": _finite(o.meta.get("level")),
            "stop": _finite(o.meta.get("stop")), "take_profit": _finite(o.meta.get("take_profit"))}


def _order_result(o, duplicate: bool) -> dict:
    ok = o.status not in (B.ST_REJECTED, B.ST_UNKNOWN)
    msg = {B.ST_FILLED: "체결됨", B.ST_REJECTED: f"거부됨: {o.message}",
           B.ST_UNKNOWN: "결과 불명 — 다시 보내지 말고 증권사 앱에서 확인하세요"}.get(o.status, "접수됨")
    return {"ok": ok, "errors": [] if ok else [msg], "status": o.status, "message": msg, "duplicate": duplicate, "order": _order_dict(o)}


@_safe()
def submit_order(payload: dict, *, confirm: bool, client_id: str) -> dict:
    """수동 주문 한 건. 같은 ``client_id``는 몇 번을 불러도 주문 한 건이다."""
    cid = str(client_id or "").strip()
    if not cid:
        raise ValueError("client_id가 없습니다 — 주문 화면을 다시 여세요")
    eng = make_engine()
    old = eng.manual_order(cid)
    if old is not None:
        return _order_result(old, True)
    pv, req = _preview(eng, payload)
    if not pv["ok"]:
        return pv
    if not confirm:
        return {**pv, "ok": False, "errors": ["주문 확인이 필요합니다"]}
    h = eng.store.read_book().find(f"{req.market}:{req.ticker}")
    meta = {"name": payload.get("name") or (h or {}).get("name", "")}
    if req.side == B.SIDE_BUY and payload.get("stop"):
        meta["stop"] = _store_num(req.market, ticks.round_nearest(req.market, float(payload["stop"])))
    if req.side == B.SIDE_BUY and payload.get("take_profit"):
        meta["take_profit"] = _store_num(req.market, ticks.round_nearest(req.market, float(payload["take_profit"])))
    key = f"{req.market}:{req.ticker}"
    with eng.action(key):               # 매도와 남은 수량의 보호주문 재등록은 한 동작이다(그 사이의 빈틈을 '보호 없음'으로 알리지 않게)
        o, why = eng.submit_manual(req, cid, h=h, meta=meta)
        if o is None:
            return {"ok": False, "errors": [why]}
        out = {**_order_result(o, False), "warnings": pv["warnings"]}
        if req.side == B.SIDE_SELL:     # 손으로 파는 수량만큼 서버 보호주문을 줄인다(이중 매도 방지)
            out["protection"] = eng.sync_protection(key)
    return out


@_safe()
def cancel_order(order_key: str) -> dict:
    eng = make_engine()
    o = eng.journal.orders().get(order_key)
    with eng.action(o.holding_key if o is not None else None):
        ok, msg = eng.cancel_by_user(order_key)
        out = {"ok": ok, "errors": [] if ok else [msg], "message": msg}
        if o is not None and o.side == B.SIDE_SELL:
            out["protection"] = eng.sync_protection(o.holding_key)
    return out


def _resync(eng: Engine, key: str) -> dict:
    try:
        with eng.action():
            return eng.sync_protection(key)
    except StoreError as e:             # 다른 점검이 도는 중 — 그 점검이 맞춘다
        return {**eng.protection_view(key), "detail": str(e)}


@_safe()
def protection(key: Optional[str] = None) -> dict:
    """종목별 서버 보호주문 상태(네트워크 없음)."""
    eng = make_engine()
    st, live = eng.store.read_state(), eng.journal.open_orders()
    rows = {holding_key(h): eng.protection_view(holding_key(h), h, st, live)
            for h in eng.store.read_book().holdings if isinstance(h, dict) and key in (None, holding_key(h))}
    if key and key not in rows:
        raise ValueError(f"장부에 없는 종목입니다: {key}")
    return {"ok": True, "errors": [], "protection": rows}


RECHECK_GAP_SEC = 20.0      # 화면을 연달아 열어도 증권사에는 이 간격으로만 묻는다


@_safe()
def recheck_orders(min_gap_sec: float = RECHECK_GAP_SEC) -> dict:
    """화면을 열 때 부른다: 걸려 있는 주문이 있으면 증권사에 지금 상태를 물어 반영한다.

    증권사 앱에서 멈추거나 바꾼 보호주문, 그 사이의 발동·체결이 21시 점검을 기다리지 않고 화면에 보인다. **주문을 내거나
    취소하지 않는다**(Engine.recheck). 찾은 일은 평소처럼 알림 대기열에도 들어가 다음 점검이 텔레그램으로 보낸다.

    ``checked``가 False면 묻지 않았다 — ``why``: none 걸린 주문 없음 · offline 증권사에 연결되지 않음 · recent 방금 물었음 ·
    busy 다른 점검이 도는 중. ``unsynced``: 물었지만 답을 받지 못한 종목(화면의 상태는 마지막으로 확인한 내용이다)."""
    eng, now = make_engine(), deps.clock()
    out = {"ok": True, "errors": [], "checked": False, "why": "", "events": [], "unsynced": [], "at": iso(now)}
    if eng.broker is None or eng.config_errors:
        return {**out, "why": "offline"}
    if not eng.journal.open_orders():
        return {**out, "why": "none"}
    where = str(eng.cfg.state_path)
    last = deps.rechecked.get(where)
    if last is not None and 0 <= (now - last).total_seconds() < min_gap_sec:
        return {**out, "why": "recent", "at": iso(last)}
    r = eng.recheck()
    if not r["checked"]:
        return {**out, "why": "busy"}
    deps.rechecked[where] = now
    return {**out, "checked": True, "events": [dict(e) for e in r["events"]], "unsynced": r["unsynced"]}


@_safe()
def cancel_protection(key: Optional[str] = None) -> dict:
    """서버에 걸린 보호주문을 걷어낸다(종목 하나 또는 전부). 규칙은 멈추고, 재승인해야 다시 걸린다."""
    eng = make_engine()
    if eng.broker is None:
        raise ValueError("; ".join(eng.config_errors))
    with eng.action():
        done, bad = eng.cancel_protection(key)
    errs = [f"{k}: 취소가 확인되지 않았습니다 — 증권사 앱에서 확인하세요" for k in bad]
    return {"ok": not bad, "errors": errs, "cancelled": done, "failed": bad, "events": [e["text"] for e in eng.events]}


@_safe()
def broker_check() -> dict:
    """증권사 연결을 읽기만 해서 확인한다(주문 없음). 어댑터의 connection_report(), 없으면 ping()."""
    eng = make_engine()
    if eng.broker is None:
        return {"ok": False, "errors": eng.config_errors, "report": None}
    fn = getattr(eng.broker, "connection_report", None)
    if fn is None:
        ok, msg = eng.broker.ping()
        return {"ok": bool(ok), "errors": [] if ok else [str(redact(msg))], "report": str(redact(msg))}
    rep = redact(fn(), by_name=False)      # "token: 정상" 같은 상태 문구까지 가리지 않게
    ok = bool(rep.get("ok", True)) if isinstance(rep, dict) else True
    errs = [str(e) for e in rep.get("errors") or []] if isinstance(rep, dict) else []
    return {"ok": ok, "errors": errs or ([] if ok else ["연결 확인 실패 — 아래 내용을 확인하세요"]), "report": rep}


@_safe(default=list)
def orders(days: int = 14, open_only: bool = False) -> list:
    eng = make_engine()
    cut = deps.clock() - timedelta(days=days)
    return [_order_dict(o) for o in reversed(list(eng.journal.orders().values()))
            if (o.is_open or (not open_only and datetime.fromisoformat(o.intent_at) >= cut))]


@_safe()
def run_daily(dry_run: bool = False, notifier=None) -> dict:
    """"지금 점검". notifier가 없으면 알림은 대기열에 남아 다음 예약 점검이 함께 보낸다."""
    return make_engine(notifier).run_daily(dry_run=dry_run)


@_safe()
def run_watch(interval: Optional[float] = None, notifier=None, max_ticks: Optional[int] = None) -> dict:
    return make_engine(notifier).run_watch(interval, max_ticks)
