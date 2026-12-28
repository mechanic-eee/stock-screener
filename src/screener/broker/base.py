"""Broker abstraction — the one seam between the trading engine and a brokerage.

Everything the engine knows about a broker is in this file. Adapters (paper
simulation, Toss Securities) implement ``Broker``; the engine never imports an
adapter directly (see ``screener.broker.get_broker``).

Design rules
- Prices/quantities are plain numbers in the instrument's own currency
  (KRW for market "KR", USD for market "US"). No FX inside the broker layer.
- An adapter NEVER sends an order twice. A timeout or an unparseable reply must
  surface as ``OrderAck(status=UNKNOWN)`` (or raise ``BrokerError(unknown_outcome=True)``)
  so the engine can reconcile first. The one exception: when the broker documents an
  idempotency key, repeating the SAME key and body inside its validity window is a
  query for the first result, not a second order (Toss: clientOrderId, 10 minutes).
- Adapters redact credentials and account numbers from every exception/log.
- ``capabilities()`` is how the engine learns what it may ask for; an adapter
  raises ``NotSupported`` for anything outside it instead of approximating.
"""
from __future__ import annotations

import abc
from dataclasses import dataclass, field, asdict
from datetime import date, datetime
from typing import Optional

# ---- enums as plain strings (JSON-friendly; these values are persisted) ----
MARKETS = ("KR", "US")

SIDE_BUY = "buy"
SIDE_SELL = "sell"

TYPE_MARKET = "market"
TYPE_LIMIT = "limit"
TYPE_PROTECT = "protect"      # broker-side conditional SELL (see ProtectRequest)

# when the order should reach the exchange
WHEN_NOW = "now"              # immediately (regular session must be open)
WHEN_NEXT_OPEN = "next_open"  # the next regular session (broker-side reservation)
WHEN_CLOSE = "close"          # closing auction of the current/next regular session (limit-on-close)

# order lifecycle (broker-agnostic)
ST_NEW = "new"                # accepted by the broker, working
ST_PARTIAL = "partial"        # partly filled, still working
ST_FILLED = "filled"
ST_CANCELLED = "cancelled"
ST_REJECTED = "rejected"      # broker refused it — nothing is working
ST_EXPIRED = "expired"        # day order died unfilled
ST_UNKNOWN = "unknown"        # submission outcome not known (timeout) — MUST reconcile

WORKING = (ST_NEW, ST_PARTIAL)
TERMINAL = (ST_FILLED, ST_CANCELLED, ST_REJECTED, ST_EXPIRED)

# which side of a protective order fired
LEG_STOP = "stop"
LEG_TP = "tp"

# normalized rejection reasons (OrderAck.reason) the engine branches on;
# OrderAck.code keeps the broker's own code for humans
REJ_ALREADY_MET = "already_met"       # the trigger price is already satisfied by the current price
REJ_SESSION = "session"               # this order type is not accepted at this time of day
REJ_DUPLICATE = "duplicate_protect"   # another OCO/conditional group already exists for this symbol
REJ_QTY = "insufficient_qty"          # not enough sellable shares (possibly locked by our own protective order)
REJ_AUTH = "auth"                     # credentials, permission or allowed-IP problem


class BrokerError(Exception):
    """Any broker failure. ``unknown_outcome`` marks 'the order may or may not
    have been accepted' — the engine must not resubmit until it has reconciled."""

    def __init__(self, message: str, *, code: str = "", unknown_outcome: bool = False,
                 retryable: bool = False):
        super().__init__(message)
        self.code = code
        self.unknown_outcome = unknown_outcome
        self.retryable = retryable


class NotSupported(BrokerError):
    """The adapter cannot do this (order type, market, or mode)."""


@dataclass(frozen=True)
class Capabilities:
    """What this adapter can do, per market. Missing market key = unsupported."""

    markets: tuple[str, ...] = MARKETS
    # immediate market order during the regular session
    market_order: dict = field(default_factory=dict)        # {"KR": True, "US": False}
    # broker-side reservation for the next regular session
    next_open_market: dict = field(default_factory=dict)    # market(-on-open) style
    next_open_limit: dict = field(default_factory=dict)     # limit, valid for that session
    # a next_open limit is live from the moment it is accepted (may fill before the regular open)
    next_open_immediate: dict = field(default_factory=dict)
    # live quote is real-time (False = delayed; engine widens its sanity checks)
    realtime_quote: dict = field(default_factory=dict)
    # limit-on-close order for the current/next regular session can be entered in advance
    close_auction_limit: dict = field(default_factory=dict)
    # the BROKER watches a stop and/or take-profit price and sells by itself (PC may be off)
    server_protect: dict = field(default_factory=dict)
    # a stop-only protective order may sell at market (False = it needs a limit price)
    protect_stop_market: dict = field(default_factory=dict)
    # can report the sellable quantity (holdings minus shares locked by working orders)
    sellable_qty: bool = False
    notes: tuple[str, ...] = ()

    def can(self, what: str, market: str) -> bool:
        return bool(getattr(self, what, {}).get(market, False))


@dataclass(frozen=True)
class Quote:
    market: str
    ticker: str
    price: float                       # last trade
    ts: datetime                       # when the price was observed (tz-aware, UTC preferred)
    prev_close: Optional[float] = None
    bid: Optional[float] = None
    ask: Optional[float] = None
    delayed: bool = False              # True when the feed is known to be delayed
    source: str = ""


@dataclass(frozen=True)
class BrokerPosition:
    market: str
    ticker: str
    qty: float
    avg_price: float                   # broker's average cost, instrument currency
    sellable_qty: Optional[float] = None   # None = adapter cannot tell
    name: str = ""


@dataclass(frozen=True)
class OrderRequest:
    market: str
    ticker: str
    side: str                          # SIDE_BUY | SIDE_SELL
    qty: int
    order_type: str = TYPE_LIMIT       # TYPE_MARKET | TYPE_LIMIT
    limit_price: Optional[float] = None    # required for TYPE_LIMIT, already tick-rounded
    when: str = WHEN_NOW               # WHEN_NOW | WHEN_NEXT_OPEN
    client_key: str = ""               # engine idempotency key (journal join key)
    note: str = ""

    def validate(self) -> None:
        if self.market not in MARKETS:
            raise ValueError(f"unknown market: {self.market!r}")
        if self.side not in (SIDE_BUY, SIDE_SELL):
            raise ValueError(f"unknown side: {self.side!r}")
        if not isinstance(self.qty, int) or isinstance(self.qty, bool) or self.qty <= 0:
            raise ValueError(f"qty must be a positive int, got {self.qty!r}")
        if self.order_type not in (TYPE_MARKET, TYPE_LIMIT):
            raise ValueError(f"unknown order_type: {self.order_type!r}")
        if self.order_type == TYPE_LIMIT:
            if self.limit_price is None or not (self.limit_price > 0):
                raise ValueError("limit order needs a positive limit_price")
        if self.when not in (WHEN_NOW, WHEN_NEXT_OPEN, WHEN_CLOSE):
            raise ValueError(f"unknown when: {self.when!r}")

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class ProtectRequest:
    """One broker-side protective SELL: stop only, take-profit only, or both
    (one-cancels-the-other). The broker watches the price; when a trigger is
    touched it submits the sell itself.

    ``stop_limit=None`` means "sell at market" and is only valid for a stop-only
    request on a market where ``protect_stop_market`` is True. With both legs the
    quantity is shared, and both legs carry a limit price."""

    market: str
    ticker: str
    qty: int
    expires: date                          # last day the broker keeps watching
    stop_trigger: Optional[float] = None
    stop_limit: Optional[float] = None     # normally below the trigger, so the order is marketable
    tp_trigger: Optional[float] = None
    tp_limit: Optional[float] = None       # normally equal to the trigger
    client_key: str = ""
    note: str = ""

    # duck-typed with OrderRequest so the journal/UI can treat both alike
    side: str = SIDE_SELL
    order_type: str = TYPE_PROTECT
    when: str = "server"

    @property
    def limit_price(self) -> Optional[float]:
        return None

    @property
    def is_oco(self) -> bool:
        return self.stop_trigger is not None and self.tp_trigger is not None

    def validate(self) -> None:
        if self.market not in MARKETS:
            raise ValueError(f"unknown market: {self.market!r}")
        if self.side != SIDE_SELL:
            raise ValueError("protective orders are sell-only")
        if not isinstance(self.qty, int) or isinstance(self.qty, bool) or self.qty <= 0:
            raise ValueError(f"qty must be a positive int, got {self.qty!r}")
        if self.stop_trigger is None and self.tp_trigger is None:
            raise ValueError("protective order needs a stop and/or a take-profit trigger")
        for name in ("stop_trigger", "stop_limit", "tp_trigger", "tp_limit"):
            v = getattr(self, name)
            if v is not None and not (v > 0):
                raise ValueError(f"{name} must be positive, got {v!r}")
        if self.tp_trigger is not None and self.tp_limit is None:
            raise ValueError("take-profit leg needs a limit price")
        if self.stop_trigger is None and self.stop_limit is not None:
            raise ValueError("stop_limit without stop_trigger")
        if self.stop_limit is not None and self.stop_limit > self.stop_trigger:
            raise ValueError("stop_limit above stop_trigger would not be marketable")
        if self.is_oco:
            if self.stop_limit is None:
                raise ValueError("with both legs the stop needs a limit price")
            if self.stop_trigger >= self.tp_trigger:
                raise ValueError("stop_trigger must be below tp_trigger")

    def to_dict(self) -> dict:
        return {**asdict(self), "expires": self.expires.isoformat()}


@dataclass(frozen=True)
class OrderAck:
    """Result of a submission attempt."""

    status: str                        # ST_NEW | ST_REJECTED | ST_UNKNOWN (| ST_FILLED for instant paper fills)
    order_id: str = ""                 # broker order reference (opaque; adapter can parse it back)
    message: str = ""                  # broker message, credentials/account redacted
    code: str = ""                     # broker result code
    raw: Optional[dict] = None         # redacted raw reply, for the journal
    reason: str = ""                   # normalized REJ_* when the broker refused it ("" = other)
    transient: bool = False            # refused because of an outage / rate limit / no connection, not because of its content


@dataclass(frozen=True)
class OrderState:
    order_id: str
    market: str
    ticker: str
    side: str
    qty: float                         # orders made in the broker's app can be fractional
    filled_qty: float
    avg_fill_price: Optional[float]
    status: str
    order_type: str = TYPE_LIMIT
    limit_price: Optional[float] = None
    submitted_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
    message: str = ""
    # protective orders only (order_type == TYPE_PROTECT)
    leg: str = ""                      # LEG_STOP | LEG_TP once a trigger fired, else ""
    child_order_id: str = ""           # the real sell order the broker created when it fired
    stop_trigger: Optional[float] = None
    tp_trigger: Optional[float] = None
    paused: bool = False               # the user paused it in the broker's app: it will NOT fire
    # what the fills so far cost, cumulative, instrument currency. None = the broker did not say
    fee: Optional[float] = None        # commission
    tax: Optional[float] = None        # transaction tax / regulatory fees
    settle_date: Optional[date] = None


@dataclass(frozen=True)
class Fill:
    order_id: str
    market: str
    ticker: str
    side: str
    qty: float
    price: float
    ts: Optional[datetime] = None
    trade_date: Optional[date] = None


class Broker(abc.ABC):
    """Synchronous broker port. All methods may raise ``BrokerError``."""

    #: adapter name for logs/UI, e.g. "paper", "toss"
    name: str = "broker"
    #: "paper" | "mock" | "live"
    mode: str = "paper"

    @abc.abstractmethod
    def capabilities(self) -> Capabilities: ...

    @abc.abstractmethod
    def ping(self) -> tuple[bool, str]:
        """(ok, human message) — cheap connectivity/credential check for the UI."""

    @abc.abstractmethod
    def get_quote(self, market: str, ticker: str) -> Quote: ...

    @abc.abstractmethod
    def get_positions(self) -> list[BrokerPosition]: ...

    @abc.abstractmethod
    def get_cash(self) -> dict:
        """Orderable cash per currency, e.g. {"KRW": 500000.0, "USD": 1200.5}."""

    @abc.abstractmethod
    def place_order(self, req: OrderRequest) -> OrderAck:
        """Submit once. Never retries. Unknown outcome -> OrderAck(ST_UNKNOWN)."""

    @abc.abstractmethod
    def cancel_order(self, order_id: str) -> OrderAck:
        """Request cancellation of a working order (ST_CANCELLED on success)."""

    @abc.abstractmethod
    def get_order(self, order_id: str) -> Optional[OrderState]:
        """Current state of one order, or None if the broker no longer lists it."""

    @abc.abstractmethod
    def list_open_orders(self) -> list[OrderState]: ...

    @abc.abstractmethod
    def list_fills(self, since: date) -> list[Fill]:
        """Executions on/after ``since`` (trade date in the market's local calendar)."""

    # ---- broker-side protective orders (optional; see Capabilities.server_protect) ----
    def place_protect(self, req: ProtectRequest) -> OrderAck:
        """Register a protective sell. The returned ``order_id`` works with
        ``get_order`` / ``cancel_order``: status stays ST_NEW while the broker is
        watching, then follows the sell order it created (``leg`` says which side
        fired). Cancelling also cancels an unfilled child order."""
        raise NotSupported(f"{self.name}: broker-side protective orders are not supported")

    def list_protects(self) -> list[OrderState]:
        """Every live broker-side conditional order, including ones the user made in
        the broker's own app (the engine must never touch those, only warn)."""
        return []
