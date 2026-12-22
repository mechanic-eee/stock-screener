"""Broker adapters (paper simulation, Toss Securities). See base.py for the port."""
from __future__ import annotations

from datetime import datetime, timezone

from .base import BrokerError


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def get_broker(cfg, *, clock=None, quotes=None, bars=None):
    """cfg(TradingConfig)의 모드에 맞는 어댑터.

    paper → PaperBroker(``cfg.broker_profile``의 능력과 규칙을 흉내 낸다).
    그 밖 → ``cfg.broker_name``의 실제 어댑터(toss → ``TossBroker``)를 지연 import.
    어댑터가 없거나 초기화에 실패하면 ``BrokerError`` — 호출자는 설정 오류로 표시한다
    (절대 페이퍼로 떨어지지 않는다). 여기서는 네트워크를 쓰지 않는다."""
    if cfg.mode == "paper":
        from screener.trading.bars import InfraQuotes, PriceInfraBars
        from screener.trading.store import Store, StoreError, read_json

        from .paper import PaperBroker

        store = Store(cfg)
        try:
            pf = read_json(cfg.portfolio_path, {}) or {}
        except StoreError:
            pf = {}
        return PaperBroker(cfg.paper_broker_path, quotes or InfraQuotes(bars or PriceInfraBars()),
                           clock or _utcnow, lambda: store.read_book().holdings,
                           {"KRW": pf.get("cash_krw"), "USD": pf.get("cash_usd")}, cfg.lock_timeout_sec,
                           profile=cfg.broker_profile)
    if cfg.errors:
        raise BrokerError("; ".join(cfg.errors), code="CONFIG")
    if cfg.broker_name != "toss":
        raise BrokerError(f"지원하지 않는 증권사입니다: {cfg.broker_name!r}", code="CONFIG")
    try:
        from .toss import TossBroker
    except ImportError as e:
        raise BrokerError(f"증권사 어댑터(토스증권)를 불러올 수 없습니다: {e}", code="CONFIG") from e
    try:
        return TossBroker(cfg, clock=clock or _utcnow)
    except BrokerError:
        raise
    except Exception as e:  # noqa: BLE001 — 값이 섞일 수 있는 메시지는 싣지 않는다
        raise BrokerError(f"증권사 어댑터 초기화 실패({e.__class__.__name__})", code="CONFIG") from e
