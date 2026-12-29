#!/usr/bin/env python3
"""exit_sim.py — 운영 출구 규칙을 일봉에 재생하는 시뮬레이터. 봉이 들어가고 체결이 나온다. I/O·시계·난수 없음.

"언제 발동하는가"는 여기서 다시 정의하지 않는다. 봉마다 `screener.trading.rules.evaluate` 와
`trailed_stop` 을 그대로 부른다(운영 엔진과 같은 함수). 여기서 더하는 것은 체결 가격뿐이다.

    손절 / 종가 기준   봉의 종가 ≤ 손절가 → **다음 봉**에 전량 매도(시가, 또는 stop_exec="close" 면 종가)
    손절 / 장중 도달   봉의 저가 ≤ 손절가 → 그 봉에서 손절가에 체결. 시가가 이미 손절가 이하면(갭) 시가에 체결
    익절 / 장중 도달   증권사에 걸어 둔 지정가 매도로 본다: 봉의 고가 ≥ 익절가 → 익절가에 체결,
                       시가가 익절가보다 높게 시작하면 시가에 체결. 정한 수량만 한 번 판다
    같은 봉에서 둘 다  손절이 이긴다(rules.evaluate 가 손절을 먼저 본다) — 익절은 체결되지 않은 것으로 친다
    트레일링           판정이 끝난 봉의 종가 − k×ATR(그 봉) 로 손절가를 올리기만 한다. 새 손절가는 다음 봉부터 쓴다
    지평 끝            남은 수량은 마지막 봉의 종가로 평가한다(마지막 봉에서 발동한 종가 손절도 그 종가로 평가)

운영과 다른 점: 호가 단위 내림을 하지 않는다(수정주가라 호가 단위가 뜻이 없다). 기업행위 감지로 판정을 멈추는
동작도 없다(자료를 그대로 믿는다 — 의심 봉은 backtest/exit_rules_backtest.py 가 따로 센다).
"""
from __future__ import annotations

import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional, Sequence

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from screener.trading import rules as R  # noqa: E402

UNITS = 600     # 한 포지션 = 600단위(1/2·1/3이 정수로 떨어진다). rules.ExitRules 의 수량이 정수라서 둔 값이다


@dataclass(frozen=True)
class ExitSpec:
    """한 가지 출구 규칙 묶음. 손절가·익절가는 진입가와 **진입 시 ATR**로 한 번 정한다."""

    name: str = ""
    stop_k: Optional[float] = 2.5          # 손절가 = 진입가 − stop_k × ATR. None = 손절 없음
    stop_basis: str = R.BASIS_CLOSE        # close | touch
    stop_exec: str = "open"                # 종가 기준 손절의 체결: 다음 봉의 open | close
    tp_r: Optional[float] = None           # 익절가 = 진입가 + tp_r × R  (R = r_k × ATR). None = 익절 없음
    tp_frac: tuple[int, int] = (1, 2)      # 익절 수량 = 포지션의 (분자, 분모)
    trail_mult: Optional[float] = None     # 트레일링 배수 k. None = 없음
    trail_after_tp: bool = False           # True = 첫 익절이 체결된 뒤부터만 트레일링
    r_k: float = 2.5                       # R(처음 위험)의 기준 거리 = 2.5 × ATR (운영 손절 초안과 같다)


@dataclass(frozen=True)
class Fill:
    kind: str                  # stop | tp | mark(지평 끝 평가)
    i: int                     # 체결 봉 위치(진입 봉 = 0)
    date: object
    price: float
    qty: int                   # UNITS 중 몇 단위
    level: Optional[float]     # 발동한 규칙의 가격(mark 는 None)
    trigger_i: Optional[int]   # 판정 봉 위치(종가 기준 손절은 i − 1)
    gap: bool = False          # 시가가 규칙 가격을 건너뛰어 시가에 체결됐다
    trailed: bool = False      # 손절가가 트레일링으로 올라간 상태에서 발동했다


@dataclass
class Result:
    entry: float
    stop0: Optional[float]
    tp: Optional[float]
    r: float                                   # R = r_k × ATR (가격 단위)
    fills: list[Fill] = field(default_factory=list)
    stop_path: list[Optional[float]] = field(default_factory=list)   # 봉마다, 그 봉의 판정·트레일링이 끝난 뒤의 손절가
    both_in_one_bar: int = 0                   # 손절과 익절이 한 봉에 겹쳐 손절로 처리한 횟수
    trigger_i: Optional[int] = None            # 손절이 발동한 판정 봉(체결이 지평 밖이어도 남는다)

    def ret(self, cost: float = 0.0) -> float:
        """포지션 수익률(진입 금액 대비). cost = 편도 비용(0.0015 = 0.15%)."""
        return sum(f.qty * (f.price * (1 - cost) / (self.entry * (1 + cost)) - 1.0) for f in self.fills) / UNITS

    def ret_at(self, closes: Sequence[float], n: int, cost: float = 0.0) -> float:
        """앞의 n개 봉만 있었을 때의 수익률 — n번째 봉까지의 체결은 그대로, 남은 수량은 n번째 봉 종가로 평가.

        미래 봉이 과거 체결을 바꾸지 않으므로 bars[:n] 으로 다시 돌린 것과 같다(테스트가 확인한다)."""
        done = [f for f in self.fills if f.kind != "mark" and f.i < n]
        left = UNITS - sum(f.qty for f in done)
        tot = sum(f.qty * (f.price * (1 - cost) / (self.entry * (1 + cost)) - 1.0) for f in done)
        if left:
            tot += left * (closes[n - 1] * (1 - cost) / (self.entry * (1 + cost)) - 1.0)
        return tot / UNITS

    def stop_fill(self) -> Optional[Fill]:
        return next((f for f in self.fills if f.kind == "stop"), None)

    def tp_fill(self) -> Optional[Fill]:
        return next((f for f in self.fills if f.kind == "tp"), None)


def simulate(bars: Sequence[R.Bar], atr_entry: float, spec: ExitSpec, *, trail_atr: Optional[Sequence] = None,
             entry_price: Optional[float] = None, market: str = "US", ticker: str = "") -> Result:
    """``bars[0]`` 의 시가에 사서 ``bars[-1]`` 까지 규칙을 재생한다. bars 밖의 값은 쓰지 않는다.

    ``atr_entry``  진입 직전(신호 봉)의 ATR — 손절가·익절가·R을 정한다.
    ``trail_atr``  bars 와 같은 길이의 봉별 ATR(트레일링에만 쓴다). 없으면 트레일링은 움직이지 않는다.
    """
    if not bars:
        raise ValueError("봉이 없습니다")
    if not (atr_entry > 0):
        raise ValueError(f"ATR이 양수가 아닙니다: {atr_entry!r}")
    entry = float(bars[0].open if entry_price is None else entry_price)
    stop = entry - spec.stop_k * atr_entry if spec.stop_k else None
    if stop is not None and stop <= 0:
        stop = None                                    # 손절가가 0 이하 — 걸 수 없는 손절(운영 초안도 내지 않는다)
    r_unit = spec.r_k * atr_entry
    tp = entry + spec.tp_r * r_unit if spec.tp_r else None
    tp_qty = UNITS * spec.tp_frac[0] // spec.tp_frac[1] if tp is not None else 0
    out = Result(entry=entry, stop0=stop, tp=tp, r=r_unit)

    shares, tp_armed, tp_done, trailed = UNITS, tp is not None, False, False
    pending: Optional[R.Trigger] = None
    for i, bar in enumerate(bars):
        if pending is not None:                        # 종가 기준 손절: 판정 다음 봉에 전량 매도
            px = bar.open if spec.stop_exec == "open" else bar.close
            out.fills.append(Fill("stop", i, bar.date, px, shares, pending.level, i - 1,
                                  gap=bool(spec.stop_exec == "open" and bar.open < pending.level), trailed=trailed))
            shares, pending = 0, None
            break
        rules = R.ExitRules(ticker=ticker, market=market, shares=shares, stop=stop, stop_basis=spec.stop_basis,
                            stop_mode=R.MODE_AUTO, take_profit=tp if tp_armed else None, tp_basis=R.BASIS_TOUCH,
                            tp_mode=R.MODE_AUTO, tp_shares=tp_qty if tp_armed else None)
        tr = R.evaluate(rules, [bar])
        fired_stop = tr is not None and tr.kind == R.KIND_STOP
        if fired_stop:
            out.trigger_i = i
            if tp_armed and bar.high >= tp:
                out.both_in_one_bar += 1
            if spec.stop_basis == R.BASIS_TOUCH:
                gap = bool(bar.open <= stop)
                out.fills.append(Fill("stop", i, bar.date, bar.open if gap else stop, shares, stop, i, gap=gap, trailed=trailed))
                shares = 0
                break
            pending = tr
        elif tr is not None:                           # 익절(걸어 둔 지정가)
            out.fills.append(Fill("tp", i, bar.date, max(tp, bar.open), tr.qty, tp, i, gap=bool(bar.open > tp)))
            shares -= tr.qty
            tp_armed, tp_done = False, True
            if shares <= 0:
                break
        if not fired_stop and spec.trail_mult and trail_atr is not None and (tp_done or not spec.trail_after_tp):
            new = R.trailed_stop(stop, bar.close, trail_atr[i], spec.trail_mult)
            if new is not None:
                stop, trailed = float(new), True
        out.stop_path.append(stop)
    if shares > 0:
        last = len(bars) - 1
        out.fills.append(Fill("mark", last, bars[last].date, bars[last].close, shares, None, None))
    return out
