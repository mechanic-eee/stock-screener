"""자산 곡선(성과 탭) 시험·화면 캡처용 가짜 기록. 종목·수량·금액은 전부 지어낸 것이다(tests/_desk_world.py의 예시 장부).

    write_sample(folder, mode)      # equity_history.{mode}.jsonl + equity_flows.{mode}.json 을 쓴다
    index_source()                  # 지어낸 KOSPI·S&P 500·환율. perf_equity.INDEX_SOURCE 에 넣으면 네트워크를 쓰지 않는다

기록은 _desk_world 무대(2026-12-22 21:05 KST)에서 매일 밤 record_equity가 적었을 값과 같은 식으로 만든다: 국내는 그날 종가,
미국은 전날 세션 종가. 마지막 날은 그 무대의 장부·시세 그대로라서 화면에서 [지금 기록]을 눌러도 곡선이 튀지 않는다.
들어 있는 것: 80일쯤의 기록, 기록한 입금 1건과 달러 출금 1건, 적지 않은 입금 1건(화면이 물어본다), 깊이 빠졌다 돌아온 구간,
PC가 꺼져 빈 이틀, 가격이 없어 불완전한 하루, 그리고 그 앞에 되살린 기록(점선).
"""
from __future__ import annotations

import json
import math
import random
import sys
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _desk_world as W  # noqa: E402

from screener import equity as E  # noqa: E402
from screener.trading import market_hours as mh  # noqa: E402

LAST = W.NOW.astimezone(mh.TZ["KR"]).date()         # 2026-12-22
FX_END = 1460.0                                      # 무대 장부의 환율
CASH = {"krw": 1_250_000.0, "usd": 1_840.5}          # 무대의 현금(마지막 날 값)
FLOWS = [{"id": "sample-in", "date": "2026-10-13", "krw": 600_000, "note": "월급에서"},
         {"id": "sample-out", "date": "2026-11-10", "krw": 0, "usd": -300.0, "note": "달러로 찾음"}]
UNRECORDED = ("2026-12-08", 400_000)                 # 입금했지만 적지 않은 돈 → 화면이 입금이었는지 묻는다
PC_OFF = ("2026-11-19", "2026-11-20")
NO_PRICE = ("2026-10-27", "US:EXPH")
DIP = ("2026-10-19", "2026-11-13", 0.16)             # 이 사이에 보유 종목이 함께 빠졌다 돌아온다(가장 깊은 곳 −16%)


def _weekdays(end: date, n: int) -> list[date]:
    out, d = [], end
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d -= timedelta(days=1)
    return out[::-1]


def _fx(d: date) -> float:
    """천천히 출렁이다 마지막 날 무대의 환율로 끝난다."""
    return round(FX_END * (1 + 0.022 * math.sin((LAST - d).days / 13.0)), 2)


def _dip(d: date) -> float:
    a, b, depth = date.fromisoformat(DIP[0]), date.fromisoformat(DIP[1]), DIP[2]
    return 1.0 if not a < d < b else 1 - depth * math.sin(math.pi * (d - a).days / (b - a).days)


def _bars() -> dict:
    """무대와 같은 합성 시세: {종목: [(날짜, 종가)]}"""
    return {k: [(r[0], r[4]) for r in W.synth(k[:2], v[1], v[2], seed)] for seed, (k, v) in enumerate(W.EXAMPLES.items(), 7) if v[3]}


def _close(rows: list, limit: date):
    hit = [(d, c) for d, c in rows if d <= limit]
    return hit[-1] if hit else (None, None)


def _portfolio(d: date, bars: dict, cash: dict, skip: str = "") -> dict:
    """그날 밤 9시의 service.portfolio()와 같은 모양(자산 기록이 읽는 칸만)."""
    fx, pos, value = _fx(d), [], 0.0
    for key, rows in bars.items():
        market, shares = key[:2], W.EXAMPLES[key][3]
        when, px = _close(rows, d if market == "KR" else d - timedelta(days=1))      # 미국은 아직 열리지 않았다
        px = None if key == skip or px is None else round(px * _dip(d), 0 if market == "KR" else 2)
        val = None if px is None else px * shares
        pos.append({"key": key, "name": W.EXAMPLES[key][0], "shares": shares, "price": px, "value": val,
                    "price_date": when.isoformat() if when else None})
        value += 0.0 if val is None else val / fx if market == "KR" else val
    return {"ok": True, "fx": fx, "as_of": f"{d.isoformat()}T12:05:00+00:00", "positions": pos, "warnings": [],
            "totals": {"value_usd": value, "cash_krw": cash["krw"], "cash_usd": cash["usd"],
                       "account_usd": value + cash["usd"] + cash["krw"] / fx}}


def _cash_on(d: date) -> dict:
    """마지막 날 현금에서 그 뒤에 들어온 돈을 되돌린 값."""
    later = [f for f in FLOWS if f["date"] > d.isoformat()]
    extra = UNRECORDED[1] if UNRECORDED[0] > d.isoformat() else 0
    return {"krw": CASH["krw"] - sum(f["krw"] for f in later) - extra, "usd": CASH["usd"] - sum(f.get("usd", 0) for f in later)}


def sample_rows(mode: str = "paper", days: int = 80, backfill: int = 15) -> list[dict]:
    bars, all_days = _bars(), _weekdays(LAST, days + backfill)
    out = []
    for d in all_days[:backfill]:                   # 예전 account_state.json 이력: 날짜와 달러 합계뿐, 현금은 손으로 적은 값
        pf = _portfolio(d, bars, _cash_on(all_days[backfill]))
        out.append({"v": 1, "date": d.isoformat(), "source": E.BACKFILL, "total_usd": round(pf["totals"]["account_usd"]), "incomplete": []})
    for d in all_days[backfill:]:
        if d.isoformat() in PC_OFF:
            continue
        skip = NO_PRICE[1] if d.isoformat() == NO_PRICE[0] else ""
        out.append(E.snapshot_row(_portfolio(d, bars, _cash_on(d), skip), d, mode))
    return out


def write_sample(folder, mode: str = "paper", days: int = 80, backfill: int = 15) -> dict:
    """지어낸 기록과 입출금을 ``folder``에 쓴다(있던 파일은 덮어쓴다). ``backfill=0``이면 되살린 기록(점선) 없이."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    rows = sample_rows(mode, days, backfill)
    hist, flows = folder / f"equity_history.{mode}.jsonl", folder / f"equity_flows.{mode}.json"
    hist.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    flows.write_text(json.dumps({"flows": FLOWS, "dismissed": []}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {"history": hist, "flows": flows, "first": rows[0]["date"], "last": rows[-1]["date"], "rows": len(rows)}


def index_source(seed: int = 3) -> dict:
    """지어낸 지수와 환율(네트워크 없음): {"kospi", "sp500", "usdkrw"} 각 [(날짜, 종가)]. 기록보다 조금 앞에서 시작한다."""
    rng, days = random.Random(seed), _weekdays(LAST, 130)
    out = {"kospi": [], "sp500": [], "usdkrw": [(d, _fx(d)) for d in days]}
    for name, market, level, drift in (("kospi", "KR", 2710.0, 0.0004), ("sp500", "US", 6020.0, 0.0007)):
        for d in days:
            if mh.is_trading_day(market, d):
                level *= 1 + drift + rng.gauss(0, 0.009) - (0.004 if DIP[0] < d.isoformat() < "2026-11-01" else 0)
                out[name].append((d, round(level, 2)))
    return out
