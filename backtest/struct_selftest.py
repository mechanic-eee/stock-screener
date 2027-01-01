#!/usr/bin/env python3
"""struct_selftest.py — struct_core 의 규칙을 손으로 만든 주가로 확인한다(자료·네트워크 없음, 1초).

  python backtest/struct_selftest.py

진입가 100, ATR 4 → R(처음 위험) = 10, 운영 손절가 = 90. 달력은 평일 200일, 신호일은 0번째 날, 진입 봉은 1번째 날이다.
각 장면의 기대값은 아래에 손으로 적었다. 하나라도 틀리면 AssertionError 로 끝난다.
"""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

import struct_core as S  # noqa: E402
from struct_core import Cand, Design, XSpec  # noqa: E402

ND = 200
CB = CS = 0.0015                     # 가짜 시장은 US 비용


def series(closes: dict[int, float], opens: dict[int, float] | None = None, highs: dict[int, float] | None = None,
           n: int = ND, base: float = 100.0):
    """0번째 봉 = 신호 봉(달력 0번째 날), 1번째 봉 = 진입 봉. 적지 않은 봉은 시가=고가=저가=종가=base."""
    c = np.full(n, base)
    for i, v in closes.items():
        c[i] = v
    o = c.copy()
    for i, v in (opens or {}).items():
        o[i] = v
    h = np.maximum(o, c)
    for i, v in (highs or {}).items():
        h[i] = v
    lo = np.minimum(o, c)
    return SimpleNamespace(open=o, high=h, low=lo, close=c, atr14=np.full(n, 4.0))


ALL: list = []


def market(ser: dict[str, SimpleNamespace], signals=(0,), top=None, ranks=None, n: int = ND, bench=None) -> S.SMarket:
    M = object.__new__(S.SMarket)
    ALL.append(M)
    cal = pd.bdate_range("2020-01-01", periods=n).to_numpy(dtype="datetime64[ns]")
    M.mk, M.cal, M.nd = "US", cal, n
    M.bench = np.ones(n) if bench is None else np.asarray(bench, dtype=float)
    M.bench_tr = M.bench
    M.regime = np.ones(n, dtype=bool)
    M.end_guard = cal[-1] - np.timedelta64(5, "D")
    for s in ser.values():
        s.dates = cal[: len(s.close)]
    M.series = ser
    M.cp = list(signals)
    M.dates = [pd.Timestamp(cal[i]) for i in signals]
    tops = top or [[t for t in ser] for _ in signals]
    M.top = [[Cand(t, i + 1, 50.0, M.cp[k], M.cp[k] + 1, 4.0, 4.0) for i, t in enumerate(tt)] for k, tt in enumerate(tops)]
    M.pool = M.top
    M.rk = ranks or [{} for _ in signals]
    M.nrk = [10 for _ in signals]
    M._gp, M._assets, M._paths = {}, {}, {}
    M.tick_sorted = sorted(ser)
    M.split = np.datetime64("2020-03-31")
    return M


def path(M, xs, t="A", k=0):
    return M.gpath(M.top[k][[c.ticker for c in M.top[k]].index(t)], k, xs)


def bar(day: int) -> int:
    """달력 날 번호 → 진입 봉을 0으로 센 봉 번호."""
    return day - 1


def approx(a, b, tol=1e-12):
    assert abs(a - b) <= tol, (a, b)


def test_paths():
    # A. 운영 손절: 3번째 날 종가 89 ≤ 90 → 4번째 날 시가 88 에 매도
    M = market({"A": series({2: 95, 3: 89, 4: 87}, opens={4: 88})})
    p = path(M, XSpec())
    assert (p.kind, p.jf, p.x, p.exit_px, p.t2) == ("stop", bar(3), 4, 88.0, -1), (p.kind, p.jf, p.x, p.exit_px, p.t2)
    # 같은 주가, 넓은 손절(6×ATR = 76, −35% = 65)·손절 없음 → 250일 지평까지(달력이 200일이라 끝까지 보유 = open)
    for xs in (XSpec(stop_k=6.0), XSpec(stop_k=None, stop_pct=0.35), XSpec(stop_k=None)):
        q = path(M, xs)
        assert q.kind == "open" and q.jf == -1 and q.t2 == 1 + 15, (q.kind, q.jf, q.t2)
    approx(path(M, XSpec(stop_k=6.0)).lv0, 76.0)
    approx(path(M, XSpec(stop_k=None, stop_pct=0.35)).lv0, 65.0)
    assert path(M, XSpec(stop_k=None)).lv0 is None and path(M, XSpec(stop_k=None)).hs0 == 90.0     # 히트는 가상 손절가로
    assert path(M, XSpec(stop_k=6.0)).hs0 == 90.0

    # B. 본전 올리기(+1R): 3번째 날 종가 111 ≥ 110 → 그다음 봉부터 손절가 100. 5번째 날 종가 99.5 ≤ 100 → 6번째 날 시가 99
    M = market({"A": series({2: 105, 3: 111, 4: 104, 5: 99.5, 6: 99}, opens={6: 99})})
    p = path(M, XSpec(be_r=1.0))
    assert (p.kind, p.jf, p.x, p.exit_px) == ("stop", bar(5), 6, 99.0)
    assert p.changes == [(bar(3), 100.0)] and p.hs[3 - p.e0] == 100.0 and p.hs[2 - p.e0] == 90.0
    assert path(M, XSpec()).kind == "open"                       # 운영 손절(90)은 닿지 않는다
    q = path(M, XSpec(stop_k=6.0, be_r=1.0))                     # 넓게 시작해도 +1R 뒤에는 같은 본전 손절
    assert (q.kind, q.jf, q.exit_px) == ("stop", bar(5), 99.0) and q.lv0 == 76.0 and q.hs[2 - q.e0] == 90.0

    # C. +2R 절반 익절(2차 트랜치 뒤): 16번째 날 시가 101 에 2차. 19번째 날 시가 118·고가 121 → 120 에 절반.
    #    그 뒤 손절가 100. 23번째 날 종가 99 → 24번째 날 시가 98 에 나머지
    M = market({"A": series({19: 119, 20: 110, 21: 105, 22: 105, 23: 99, 24: 97}, opens={16: 101, 19: 118, 24: 98}, highs={19: 121})})
    p = path(M, XSpec(tp_r=2.0))
    assert (p.t2, p.t2_px, p.part_d, p.part_px, p.part_frac) == (16, 101.0, 19, 120.0, 0.5)
    assert (p.kind, p.jf, p.x, p.exit_px) == ("stop", bar(23), 24, 98.0)
    # 시가가 익절가 위에서 시작하면 시가에 체결
    M2 = market({"A": series({19: 124}, opens={19: 123}, highs={19: 125})})
    assert path(M2, XSpec(tp_r=2.0)).part_px == 123.0
    # 손절가를 올리지 않는 익절(12-29 실험의 TP2H): 99 로는 나가지 않는다
    assert path(M, XSpec(tp_r=2.0, tp_be=False)).kind == "open"

    # D. 2차 트랜치 전에 +2R: 팔지 않고 2차를 취소, 손절가는 본전으로
    M = market({"A": series({6: 122, 7: 108, 8: 105, 9: 99, 10: 98}, highs={6: 125}, opens={10: 98})})
    p = path(M, XSpec(tp_r=2.0))
    assert (p.part_bar, p.part_d, p.part_frac, p.t2) == (bar(6), -1, 0.0, -1)
    assert (p.kind, p.jf, p.exit_px) == ("stop", bar(9), 98.0)

    # E. +2R 뒤 트레일링(3×ATR14 = 12): 11번째 날 고가 121·종가 119 → 손절가 107. 12번째 날 종가 125 → 113.
    #    13번째 날 종가 112 ≤ 113 → 14번째 날 시가 111
    M = market({"A": series({11: 119, 12: 125, 13: 112, 14: 110}, highs={11: 121}, opens={14: 111})})
    p = path(M, XSpec(trail_r=2.0))
    assert (p.kind, p.jf, p.x, p.exit_px, p.part_bar) == ("stop", bar(13), 14, 111.0, -1)
    hb = M.bar_levels(p)
    assert (hb[bar(10)], hb[bar(11)], hb[bar(12)]) == (90.0, 107.0, 113.0)
    assert p.t2 == -1                                            # 손절 판정이 15번째 봉 전에 났으므로 2차 없음

    # F. 시간 손절(5번째 봉): 종가 99 ≤ 100 → 다음 봉 시가. 종가 101 이면 그대로
    M = market({"A": series({6: 99, 7: 98}, opens={7: 98.5})})
    p = path(M, XSpec(tstop=5))
    assert (p.kind, p.jf, p.x, p.exit_px) == ("tstop", 5, 7, 98.5)
    M = market({"A": series({6: 101})})
    assert path(M, XSpec(tstop=5)).kind == "open"

    # G. 순위 청산: 21번째 날(두 번째 신호)에 10종목 중 8위 → 22번째 날 시가. 3위면 그대로, 순위표에 없어도 그대로
    ser = {"A": series({22: 103}, opens={22: 102})}
    M = market(ser, signals=(0, 21), ranks=[{}, {"A": 8}])
    p = path(M, XSpec(rank_exit=True))
    assert (p.kind, p.jf, p.x, p.exit_px) == ("rank", bar(21), 22, 102.0)
    assert path(market(ser, signals=(0, 21), ranks=[{}, {"A": 3}]), XSpec(rank_exit=True)).kind == "open"
    assert path(market(ser, signals=(0, 21), ranks=[{}, {}]), XSpec(rank_exit=True)).kind == "open"

    # H. 시간 청산 120: 신호일 + 120번째 날 종가
    M = market({"A": series({120: 130})})
    p = path(M, XSpec(hold=120))
    assert (p.kind, p.x, p.exit_px) == ("time", 120, 130.0)

    # 배열 연산과 봉마다 규칙 함수를 부른 재생이 같은가(위 장면 전부)
    for xs in (XSpec(), XSpec(be_r=1.0), XSpec(tp_r=2.0), XSpec(tp_r=2.0, tp_be=False), XSpec(trail_r=2.0), XSpec(tstop=5),
               XSpec(stop_k=6.0, be_r=1.0), XSpec(stop_k=None), XSpec(rank_exit=True), XSpec(hold=120)):
        for mk_ in ALL:
            assert mk_.verify_gpaths(xs)["mismatch"] == 0, xs
    print("경로 장면 A~H 통과")


def test_account():
    # C 장면을 계좌로: 자산 1, 위험 1% → 계획 수량 = min(0.01/10, 0.15/100) = 0.001주(비중 10%)
    M = market({"A": series({19: 119, 20: 110, 21: 105, 22: 105, 23: 99, 24: 97}, opens={16: 101, 19: 118, 24: 98}, highs={19: 121})})
    r = M.run(Design("x", x=XSpec(tp_r=2.0)), M.top, detail=True)
    cash = 1.0 - 0.0005 * 100 * (1 + CB) - 0.0005 * 101 * (1 + CB) + 0.0005 * 120 * (1 - CS) + 0.0005 * 98 * (1 - CS)
    approx(r["equity"][-1], cash, 1e-15)
    approx(r["equity"][18], 1.0 - 0.0005 * 100 * (1 + CB) - 0.0005 * 101 * (1 + CB) + 0.001 * 100.0, 1e-15)   # 18번째 날: 2주분 보유, 종가 100
    approx(r["equity"][19], 1.0 - 0.0005 * 100 * (1 + CB) - 0.0005 * 101 * (1 + CB) + 0.0005 * 120 * (1 - CS) + 0.0005 * 119.0, 1e-15)
    assert abs(r["identity_gap"]) < 1e-15 and r["trades"][0]["part"] and r["n_pos"] == 1

    # 히트: 종목 A 는 1번째 신호에서 사서(1차 100, 2차 160) 21번째 날 종가 160. 계좌 1, 수량 0.001주, 자산 약 1.03.
    #   코드식 히트 = (160 − 90) × 0.001 ÷ 자산 ≈ 6.8% > 6% → 두 번째 신호에서 B 를 못 산다
    #   문서식 히트 = (평균 매수가 130 − 90) × 0.001 ÷ 자산 ≈ 3.9% → 산다.  본전 올리기(+1R): 코드식 (160 − 100) × 0.001 ≈ 5.8% → 산다
    ser = {"A": series({i: 160.0 for i in range(10, ND)}), "B": series({})}
    tops = [["A"], ["B"]]
    sig = (0, 21)
    M = market(ser, signals=sig, top=tops)
    b0 = M.run(Design("x"), M.top, detail=True)
    assert b0["n_pos"] == 1 and b0["trace"][1]["why"] == "heat", b0["trace"]
    approx(b0["trace"][1]["heat"], (160 - 90) * 0.001 / b0["equity"][21] * 100, 1e-12)
    M = market(ser, signals=sig, top=tops)
    doc = M.run(Design("x", heat_def="doc"), M.top, detail=True)
    assert doc["n_pos"] == 2
    approx(doc["trace"][1]["heat"], (130 - 90) * 0.001 / doc["equity"][21] * 100, 1e-12)      # 평균 매수가 (100 + 160) / 2
    M = market(ser, signals=sig, top=tops)
    be = M.run(Design("x", x=XSpec(be_r=1.0)), M.top, detail=True)
    assert be["n_pos"] == 2
    approx(be["trace"][1]["heat"], (160 - 100) * 0.001 / be["equity"][21] * 100, 1e-12)
    M = market(ser, signals=sig, top=tops)
    bx = M.run(Design("x", x=XSpec(be_r=1.0), heat_def="init"), M.top, detail=True)
    assert bx["n_pos"] == 1 and bx["trace"][1]["why"] == "heat"

    # 재진입: A 가 3번째 날 종가 89 로 손절(4번째 날 매도). 21번째 날 신호에 A 가 다시 후보
    ser = {"A": series({3: 89, 4: 88, **{i: 95.0 for i in range(5, ND)}}, opens={4: 88})}
    M = market(ser, signals=(0, 21), top=[["A"], ["A"]])
    assert M.run(Design("x"), M.top, detail=True)["n_pos"] == 2
    M = market(ser, signals=(0, 21), top=[["A"], ["A"]])
    r = M.run(Design("x", noreentry=60), M.top, detail=True)
    assert r["n_pos"] == 1 and r["trace"][1].get("reentry_blocked") == 1
    M = market(ser, signals=(0, 21), top=[["A"], ["A"]])
    assert M.run(Design("x", noreentry=17), M.top, detail=True)["n_pos"] == 2       # 21 − 4 = 17거래일 지났다

    # 현금을 지수에: 지수가 날마다 +1%. 0번째 날 종가에 전액 지수(비용 0.15%). 1번째 날 시가에 A 를 0.0005주 산다.
    #   필요한 현금은 어제(0번째 날) 종가 기준으로 지수를 팔아 댄다(매도 비용 0.15%)
    bench = 1.01 ** np.arange(ND)
    M = market({"A": series({})}, bench=bench)
    r = M.run(Design("x", cash="index"), M.top, detail=True)
    u0 = 1.0 * (1 - 0.0015)                                  # 지수 단위(0번째 날 지수 = 1)
    e0 = u0                                                  # 신호일 자산(지수 평가액)
    plan = min(e0 * 0.01 / 10.0, e0 * 0.15 / 100.0)
    need = plan / 2 * 100.0 * (1 + CB)
    u1 = u0 - need / (1.0 * (1 - 0.0015))
    approx(r["equity"][1], u1 * 1.01 + plan / 2 * 100.0, 1e-14)
    approx(r["equity"][0], 1.0)
    # 연 3%: 주식이 없으면 복리
    M = market({"A": series({})}, top=[[]])
    r = M.run(Design("x", cash="r3"), M.top)
    days = (M.cal - M.cal[0]) / np.timedelta64(1, "D")
    assert np.allclose(r["equity"], 1.03 ** (days / 365.25), rtol=0, atol=1e-15)
    print("계좌 장면(부분 매도·히트 세 가지·재진입·현금 자산) 통과")


if __name__ == "__main__":
    test_paths()
    test_account()
    print("struct_selftest: 전부 통과")
