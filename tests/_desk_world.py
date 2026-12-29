"""트레이딩 화면 시험·캡처용 무대: 임시 폴더 + 합성 시세 + 고정 시각. 네트워크 없음.

종목·수량·평단은 전부 지어낸 것이다(이 저장소는 공개다). tests/_desk_app.py가 이 무대를 깔고
실제 app.py를 실행한다. AppTest는 같은 프로세스에서 ``install()``만 부른다.
"""
from __future__ import annotations

import json
import os
from dataclasses import replace
import random
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pandas as pd  # noqa: F401  (시험이 빈 이력을 만들 때 쓴다)

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _trading_helpers import KEYS, ROOT, FakeBroker, load_config, toss_caps, trading_days  # noqa: E402

from screener.trading import service as S  # noqa: E402
from screener.trading import ticks  # noqa: E402
from screener.trading.bars import StaticBars  # noqa: E402

NOW = datetime(2026, 12, 22, 12, 5, tzinfo=timezone.utc)      # 21:05 KST: 국내장 마감, 미국장 개장 전
LAST = {"KR": date(2026, 12, 22), "US": date(2026, 12, 21)}

# key: (이름, 시작가, 지금가, 수량, 평단, 매수일, 규칙)
EXAMPLES = {
    "US:EXRB": ("예시로보틱스", 21.5, 52.40, 40, 31.20, "2026-03-09", {"stop": 46.50, "theme": "예시"}),
    "KR:999010": ("가상바이오", 14200, 18120, 150, 18900, "2026-10-14",
                  {"stop": 16900, "take_profit": 22500, "tp_basis": "touch"}),
    "US:EXPH": ("데모파마", 74.0, 60.90, 25, 62.10, None, {"stop": None}),
    "KR:999020": ("샘플전자", 96000, 81400, 30, 74300, "2026-08-03",
                  {"stop": 76000, "take_profit": 98000, "stop_mode": "auto"}),      # 이 모드에서 승인된 적 없음
    "US:EXEN": ("모의에너지", 15.2, 11.32, 60, 12.40, "2026-11-20", {"stop": 10.80, "trail_atr_mult": 2.5}),
    "US:ZZNEW": ("신규테크", 60.0, 48.20, 0, 0.0, None, {}),                       # 장부에 없는 종목(매수 시험)
}
# 종목명 조회가 로컬 스크리너 DB를 읽지 않게 한다(PC마다 결과가 달라진다)
S._known_name = lambda market, ticker: EXAMPLES.get(f"{market}:{ticker}", ("",))[0]


def synth(market: str, start: float, end: float, seed: int, n: int = 320) -> list[tuple]:
    """양 끝이 고정된 무작위 걸음. 호가에 맞춘 (날짜, 시, 고, 저, 종)."""
    rng = random.Random(seed)
    last = LAST[market]
    days = [d for d in trading_days(market, last - timedelta(days=n * 2), n * 2) if d <= last][-n:]
    walk = [0.0]
    for _ in range(n - 1):
        walk.append(walk[-1] + rng.gauss(0, 0.021))
    drift = walk[-1]
    closes = [start * (end / start) ** (i / (n - 1)) * pow(2.718281828, walk[i] - drift * i / (n - 1)) for i in range(n)]
    rows, prev = [], closes[0]
    for d, c in zip(days, closes):
        o = prev * (1 + rng.gauss(0, 0.005))
        hi, lo = max(o, c) * (1 + abs(rng.gauss(0, 0.009))), min(o, c) * (1 - abs(rng.gauss(0, 0.009)))
        r = [ticks.round_nearest(market, x) for x in (o, hi, lo, c)]
        rows.append((d, r[0], max(r), min(r), r[3]))
        prev = c
    return rows


def write_data(folder: Path, mode: str = "paper", keys=None) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    hs = []
    for key, (name, _s, _e, shares, cost, bought, rules) in EXAMPLES.items():
        if shares and (keys is None or key in keys):
            m, t = key.split(":")
            hs.append({"ticker": t, "market": m, "name": name, "shares": shares, "cost": cost, "stop_basis": "close",
                       **rules, **({"buy_date": bought} if bought else {})})
    book = folder / ("holdings.mock.json" if mode == "mock" else "holdings.json")
    book.write_text(json.dumps({"_note": "예시", "usdkrw": 1460, "holdings": hs, "watch": []}, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8")
    (folder / "portfolio.json").write_text(json.dumps(
        {"account_krw": 16_000_000, "account_usd": 11_000, "cash_krw": 1_250_000, "cash_usd": 1_840.5, "risk_pct": 1.0,
         "max_pos_pct": 15}), encoding="utf-8")


class DeskBroker(FakeBroker):
    """실전 화면용 가짜 증권사(토스 능력표). 평단·이름을 예시와 맞춘다. 실제 주문은 어디에도 나가지 않는다."""

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.avg = {k: v[4] for k, v in EXAMPLES.items() if v[4]}

    def get_positions(self):
        return [replace(p, avg_price=self.avg.get(k, p.avg_price), name=EXAMPLES[k][0] if k in EXAMPLES else "")
                for p in super().get_positions() for k in (f"{p.market}:{p.ticker}",)]


class World:
    broker = None
    clock_offset = 0.0


def install(folder: Path, mode: str = "paper", *, ack: bool = True, ticking: bool = False, live_broker: bool = True, kill: bool = False):
    """service.deps를 이 무대로 바꾼다. ``ack=False``는 실전 동의가 빠진 설정 오류 상태.
    실전 첫 실행은 전체 정지 상태로 시작하므로 ``kill=False``면 풀어 둔다."""
    env = {"TRADING_DATA_DIR": str(folder), "TRADING_MODE": mode, "TRADING_LIVE_ACK": "REAL-MONEY" if ack else "", **KEYS}
    t0, w = time.monotonic(), World()
    S.deps.reset()
    S.deps.config = lambda: load_config(env, ROOT)
    S.deps.clock = lambda: NOW + timedelta(seconds=(time.monotonic() - t0 if ticking else 0) + w.clock_offset)
    S.deps.sleep = lambda _s: None
    S.deps.bars = StaticBars({k: synth(k[:2], v[1], v[2], seed) for seed, (k, v) in enumerate(EXAMPLES.items(), 7)})
    if mode != "paper" and live_broker:
        w.broker = DeskBroker(S.deps.clock, mode)
        w.broker.caps = toss_caps()
        w.broker.positions = {k: v[3] for k, v in EXAMPLES.items() if v[3]}
        w.broker.cash = {"KRW": 1_250_000.0, "USD": 1_840.5}
        w.broker.quotes = {k: v[2] for k, v in EXAMPLES.items()}
        S.deps.broker = lambda cfg: w.broker
    if mode == "live" and ack and not kill:
        S.set_kill(False)
    w.dir, w.mode = folder, mode
    return w


def showcase(folder: Path):
    """화면 캡처용 장부: 서버 감시·자동·알림만·미설정·재승인 필요가 한 화면에 보이고, 체결·미체결 주문이 있다."""
    write_data(folder)
    w = install(folder)
    k = "KR:999010"
    with S.make_engine().store.edit_book() as b:
        b.find("US:EXEN")["stop"] = 11.60   # 현재가 11.32 — 이미 손절가 아래
    w.clock_offset = -86400                 # 전날 저녁에 낸 주문 → 그날 밤 미국장에서 체결
    S.submit_order({"market": "US", "ticker": "EXRB", "side": "sell", "qty": 5, "order_type": "limit", "limit_price": 45.0, "when": "next_open"},
                   confirm=True, client_id="showcase-1")
    w.clock_offset = 0
    S.save_bracket(k, stop=16900, stop_basis="touch", stop_mode="auto", take_profit=22500, tp_basis="touch", tp_mode="auto", tp_shares=None, trail_atr_mult=None)
    S.arm_rule("US:EXRB", "stop")
    S.run_daily()
    S.submit_order({"market": "US", "ticker": "EXEN", "side": "buy", "qty": 40, "order_type": "limit", "limit_price": 11.10, "when": "next_open", "stop": 10.4},
                   confirm=True, client_id="showcase-2")
    S.deps.reset()


def install_from_env():
    """_desk_app.py용: 환경변수로 받은 폴더·모드로 한 번만 깐다(rerun마다 다시 깔면 가짜 주문이 사라진다)."""
    if getattr(install_from_env, "done", None) is None:
        slow = float(os.environ.get("DESK_TEST_SLOW", "0"))
        folder, mode = Path(os.environ["DESK_TEST_DIR"]), os.environ.get("DESK_TEST_MODE", "paper")
        install_from_env.done = install(folder, mode, ack=os.environ.get("DESK_TEST_ACK", "1") == "1", ticking=True,
                                        kill=os.environ.get("DESK_TEST_KILL", "0") == "1")
        if os.environ.get("DESK_TEST_PERF") == "1":     # 성과 화면 캡처용: 지어낸 원장·자산 기록, 지수도 지어낸 값으로(시세 서버에 가지 않는다)
            import _perf_samples_equity as eq
            import _perf_samples_tax as tx
            from screener.ui.desk import perf_equity

            tx.write_sample(folder)
            eq.write_sample(folder, mode)
            perf_equity.set_index_source(eq.index_source())
        if slow:                            # 시세 서버가 느린 날
            get = S.deps.bars.get
            S.deps.bars.get = lambda *a: (time.sleep(slow), get(*a))[1]
    return install_from_env.done
