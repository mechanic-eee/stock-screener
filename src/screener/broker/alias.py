"""미국 클래스주 표기(BRK.B / BRK-B / BRK/B) 차이를 흡수하는 껍데기.

장부의 표기와 증권사의 표기가 달라도 같은 종목으로 다룬다: 나가는 요청은 증권사 표기로, 들어오는 잔고·주문·체결은
장부 표기로 바꾼다. 증권사 표기는 추측하지 않고 **잔고에서 배운다**(토스 명세에는 표기가 적혀 있지 않다). 보유하지 않은 종목(처음
사는 클래스주)은 현재가가 조회되는 표기를 찾는다. 구분 기호가 없는 티커에는 아무 영향이 없다."""
from __future__ import annotations

import re
from dataclasses import replace
from typing import Callable

from screener.trading.store import canon_key

from .base import BrokerError

_MARKS = (".", "-", "/", " ")


class AliasBroker:
    def __init__(self, inner, book_keys: Callable[[], list]):
        self.inner, self._book_keys, self._broker_spelling, self._asked = inner, book_keys, {}, False

    def __getattr__(self, name):
        return getattr(self.inner, name)

    # ---- 표기 ----
    @staticmethod
    def _plain(market, ticker) -> bool:
        return market != "US" or not any(c in str(ticker) for c in _MARKS)

    def _out(self, market: str, ticker: str) -> str:
        """장부 표기 → 증권사 표기."""
        if self._plain(market, ticker):
            return ticker
        key = canon_key(f"{market}:{ticker}")
        if key not in self._broker_spelling and not self._asked:
            self.get_positions()            # 실패하면 예외가 그대로 나간다 — 틀린 표기로 보내 '없는 종목'으로 거절되지 않게
        if key not in self._broker_spelling:
            self._broker_spelling[key] = self._probe(market, ticker)
        return self._broker_spelling[key]

    def _probe(self, market: str, ticker: str) -> str:
        for t in dict.fromkeys((ticker, re.sub(r"[-/ ]", ".", ticker), re.sub(r"[./ ]", "-", ticker))):
            try:
                self.inner.get_quote(market, t)
                return t
            except BrokerError as e:
                if e.retryable:             # 그런 종목이 없다는 답이 아니라 연결 문제다
                    raise
        return ticker

    def _in(self, x):
        """증권사 표기 → 장부 표기."""
        if x is None or self._plain(x.market, x.ticker):
            return x
        key = canon_key(f"{x.market}:{x.ticker}")
        self._broker_spelling[key] = x.ticker
        mine = next((k for k in self._book_keys() if canon_key(k) == key), None)
        return replace(x, ticker=mine.partition(":")[2]) if mine else x

    def _send(self, req):
        t = self._out(req.market, req.ticker)
        return req if t == req.ticker else replace(req, ticker=t)

    # ---- 포트 ----
    def get_quote(self, market, ticker):
        q = self.inner.get_quote(market, self._out(market, ticker))
        return q if q is None or q.ticker == ticker else replace(q, ticker=ticker)

    def get_positions(self):
        rows = [self._in(p) for p in self.inner.get_positions()]
        self._asked = True
        return rows

    def place_order(self, req): return self.inner.place_order(self._send(req))
    def place_protect(self, req): return self.inner.place_protect(self._send(req))
    def get_order(self, order_id): return self._in(self.inner.get_order(order_id))
    def list_open_orders(self): return [self._in(s) for s in self.inner.list_open_orders()]
    def list_protects(self): return [self._in(s) for s in self.inner.list_protects()]
    def list_fills(self, since): return [self._in(f) for f in self.inner.list_fills(since)]
