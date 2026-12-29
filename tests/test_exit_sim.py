"""출구 규칙 시뮬레이터(backtest/exit_sim.py)와 자료 조립(backtest/exit_data.assemble)의 정답 대조.
네트워크·파일 없음.  python tests/test_exit_sim.py"""
import random
import sys
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from _trading_helpers import raises, run

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backtest"))

import exit_data as D  # noqa: E402
import exit_sim as X  # noqa: E402
from screener.trading import rules as R  # noqa: E402

D0 = date(2026, 1, 5)
U = X.UNITS


def bars(*rows):
    """(시가, 고가, 저가, 종가) 줄 → 하루씩 이어진 봉."""
    return [R.Bar(D0 + timedelta(days=i), *map(float, r)) for i, r in enumerate(rows)]


def close_to(a, b, tol=1e-12):
    return abs(a - b) <= tol


# 공통 설정: 진입가 100, ATR 4 → 2.5×ATR 손절가 90, R = 10, +2R = 120, +3R = 130
STOP = X.ExitSpec(stop_k=2.5)
TOUCH = X.ExitSpec(stop_k=2.5, stop_basis="touch")
HALF = X.ExitSpec(stop_k=2.5, tp_r=2.0, tp_frac=(1, 2))
THIRD = X.ExitSpec(stop_k=2.5, tp_r=3.0, tp_frac=(1, 3))


def test_levels_from_entry_atr():
    r = X.simulate(bars((100, 101, 99, 100)), 4.0, HALF)
    assert (r.entry, r.stop0, r.tp, r.r) == (100.0, 90.0, 120.0, 10.0)
    assert X.simulate(bars((100, 101, 99, 100)), 4.0, X.ExitSpec(stop_k=7.0)).stop0 == 72.0
    assert X.simulate(bars((100, 101, 99, 100)), 4.0, X.ExitSpec(stop_k=None)).stop0 is None
    assert X.simulate(bars((100, 101, 99, 100)), 20.0, X.ExitSpec(stop_k=7.0)).stop0 is None      # 손절가 ≤ 0 은 걸 수 없다
    raises(ValueError, X.simulate, [], 4.0, STOP)
    raises(ValueError, X.simulate, bars((100, 101, 99, 100)), 0.0, STOP)


def test_close_basis_stop_sells_at_next_open():
    b = bars((100, 101, 99, 100), (100, 100, 88, 91),      # 저가 88은 손절가 아래지만 종가 91 > 90 → 발동 안 함
             (91, 92, 89, 90),                              # 종가 90 = 손절가 → 발동
             (87, 95, 86, 94), (94, 99, 93, 98))            # 다음 봉 시가 87에 전량 매도
    r = X.simulate(b, 4.0, STOP)
    f, = r.fills
    assert (f.kind, f.i, f.trigger_i, f.price, f.qty, f.level, f.gap) == ("stop", 3, 2, 87.0, U, 90.0, True)
    assert close_to(r.ret(), -0.13) and r.trigger_i == 2
    r = X.simulate(b, 4.0, X.ExitSpec(stop_k=2.5, stop_exec="close"))                # 다음 봉 종가에 매도
    assert r.fills[0].price == 94.0 and r.fills[0].i == 3 and not r.fills[0].gap


def test_touch_stop_fills_at_level_and_gap_fills_at_open():
    r = X.simulate(bars((100, 101, 99, 100), (100, 100, 88, 91)), 4.0, TOUCH)        # 장중에 손절가를 지나감
    f, = r.fills
    assert (f.kind, f.i, f.trigger_i, f.price, f.gap) == ("stop", 1, 1, 90.0, False)
    r = X.simulate(bars((100, 101, 99, 100), (84, 86, 80, 85)), 4.0, TOUCH)          # 시가가 손절가 아래(갭)
    f, = r.fills
    assert (f.price, f.gap, f.i) == (84.0, True, 1) and close_to(r.ret(), -0.16)
    r = X.simulate(bars((100, 101, 99, 100), (90, 95, 90, 94)), 4.0, TOUCH)          # 시가 = 손절가 → 시가 체결
    assert r.fills[0].price == 90.0 and r.fills[0].gap


def test_stop_and_take_profit_in_one_bar_is_a_stop():
    b = bars((100, 101, 99, 100), (100, 125, 85, 110), (110, 111, 109, 110))
    r = X.simulate(b, 4.0, X.ExitSpec(stop_k=2.5, stop_basis="touch", tp_r=2.0))     # 고가 125 ≥ 120, 저가 85 ≤ 90
    f, = r.fills
    assert (f.kind, f.price, f.qty) == ("stop", 90.0, U) and r.both_in_one_bar == 1 and r.tp_fill() is None
    b = bars((100, 101, 99, 100), (100, 125, 85, 89), (88, 90, 87, 89))              # 종가 기준: 고가 125, 종가 89
    r = X.simulate(b, 4.0, HALF)
    f, = r.fills
    assert (f.kind, f.price, f.qty, f.i) == ("stop", 88.0, U, 2) and r.both_in_one_bar == 1


def test_half_off_at_2r_then_rest_stopped():
    b = bars((100, 104, 99, 103), (103, 121, 102, 118),     # 고가 121 ≥ 120 → 절반을 120에
             (118, 119, 95, 96), (96, 97, 88, 89),          # 종가 89 ≤ 90 → 발동
             (86, 90, 85, 88))                              # 나머지 절반을 시가 86에
    r = X.simulate(b, 4.0, HALF)
    tp, st = r.fills
    assert (tp.kind, tp.i, tp.price, tp.qty, tp.gap) == ("tp", 1, 120.0, U // 2, False)
    assert (st.kind, st.i, st.trigger_i, st.price, st.qty) == ("stop", 4, 3, 86.0, U // 2)
    assert close_to(r.ret(), 0.5 * 0.20 + 0.5 * -0.14)                                # +3%
    assert close_to(r.ret(cost=0.0015), 0.5 * (120 * 0.9985 / 100.15 - 1) + 0.5 * (86 * 0.9985 / 100.15 - 1))


def test_third_off_at_3r_and_gap_up_fills_at_open():
    b = bars((100, 104, 99, 103), (135, 136, 128, 129), (129, 140, 128, 139))        # 시가 135 > 익절가 130
    r = X.simulate(b, 4.0, THIRD)
    tp, mark = r.fills
    assert (tp.kind, tp.price, tp.qty, tp.gap) == ("tp", 135.0, U // 3, True)
    assert (mark.kind, mark.price, mark.qty, mark.i) == ("mark", 139.0, U - U // 3, 2)
    assert close_to(r.ret(), (0.35 + 2 * 0.39) / 3)
    assert len([f for f in r.fills if f.kind == "tp"]) == 1                            # 익절은 한 번만


def test_open_at_horizon_is_marked_to_last_close():
    b = bars((100, 104, 99, 103), (103, 108, 101, 107), (107, 109, 104, 105))
    r = X.simulate(b, 4.0, STOP)
    f, = r.fills
    assert (f.kind, f.i, f.price, f.qty) == ("mark", 2, 105.0, U) and close_to(r.ret(), 0.05) and r.trigger_i is None
    r = X.simulate(b, 4.0, X.ExitSpec(stop_k=None))                                   # 손절 없이 보유
    assert close_to(r.ret(), 0.05)
    b = bars((100, 104, 99, 103), (103, 104, 88, 89))                                 # 마지막 봉에서 종가 손절 발동
    r = X.simulate(b, 4.0, STOP)
    assert r.fills[0].kind == "mark" and r.fills[0].price == 89.0 and r.trigger_i == 1


def test_chandelier_only_moves_up():
    b = bars((100, 102, 99, 101), (101, 111, 100, 110), (110, 112, 104, 105), (105, 121, 104, 120),
             (120, 121, 113, 114), (114, 115, 107, 108), (107, 108, 100, 101))
    atr = [3.0, 3.0, 5.0, 4.0, 4.0, 6.0, 6.0]
    r = X.simulate(b, 4.0, X.ExitSpec(stop_k=2.5, trail_mult=3.0), trail_atr=atr)
    # 봉0: 101−9=92 > 90 → 92 / 봉1: 110−9=101 / 봉2: 105−15=90 → 그대로 101 / 봉3: 120−12=108 /
    # 봉4: 114−12=102 → 그대로 108 / 봉5: 종가 108 ≤ 108 → 발동 / 봉6: 시가 107에 매도
    assert r.stop_path == [92.0, 101.0, 101.0, 108.0, 108.0, 108.0]
    assert all(b2 >= a for a, b2 in zip(r.stop_path, r.stop_path[1:]))
    f, = r.fills
    assert (f.kind, f.i, f.trigger_i, f.price, f.level, f.trailed) == ("stop", 6, 5, 107.0, 108.0, True)
    # 트레일링이 없으면 같은 봉들에서 손절가 90은 닿지 않는다
    assert X.simulate(b, 4.0, STOP).fills[0].kind == "mark"
    # ATR이 비어 있으면(초기 구간) 움직이지 않는다
    r = X.simulate(b, 4.0, X.ExitSpec(stop_k=2.5, trail_mult=3.0), trail_atr=[None] * 7)
    assert set(r.stop_path) == {90.0}


def test_trail_only_after_first_take_profit():
    b = bars((100, 102, 99, 101), (101, 111, 100, 110), (110, 121, 109, 119),         # 봉2: 고가 121 → 절반 익절
             (119, 124, 118, 123), (123, 124, 110, 111), (110, 112, 109, 111))
    atr = [3.0] * 6
    spec = X.ExitSpec(stop_k=2.5, tp_r=2.0, tp_frac=(1, 2), trail_mult=3.0, trail_after_tp=True)
    r = X.simulate(b, 4.0, spec, trail_atr=atr)
    # 익절 전(봉0·1)은 90 그대로, 익절이 체결된 봉2부터: 119−9=110, 봉3: 123−9=114, 봉4: 종가 111 ≤ 114 → 발동
    assert r.stop_path == [90.0, 90.0, 110.0, 114.0, 114.0]
    tp, st = r.fills
    assert (tp.kind, tp.i, tp.price) == ("tp", 2, 120.0) and (st.kind, st.i, st.price, st.qty) == ("stop", 5, 110.0, U // 2)
    # 처음부터 트레일링이면 익절 전에 이미 올라가 있다
    r2 = X.simulate(b, 4.0, X.ExitSpec(stop_k=2.5, tp_r=2.0, trail_mult=3.0), trail_atr=atr)
    assert r2.stop_path[:2] == [92.0, 101.0]
    # 익절이 한 번도 없으면 끝까지 움직이지 않는다
    flat = bars((100, 102, 99, 101), (101, 111, 100, 110), (110, 112, 109, 111))
    assert set(X.simulate(flat, 4.0, spec, trail_atr=atr).stop_path) == {90.0}


def test_no_look_ahead():
    b = bars((100, 104, 99, 103), (103, 121, 102, 118), (118, 119, 95, 96), (96, 97, 88, 89), (86, 90, 85, 88),
             (88, 300, 1, 250), (250, 400, 200, 390))
    full = X.simulate(b, 4.0, HALF)
    for n in range(5, len(b) + 1):                      # 손절 체결(봉4)이 끝난 뒤의 봉은 결과를 바꾸지 않는다
        cut = X.simulate(b[:n], 4.0, HALF)
        assert cut.fills == full.fills and close_to(cut.ret(), full.ret())
    closes = [x.close for x in b]
    for n in range(1, len(b) + 1):                      # 앞의 n개 봉만으로 본 수익 = 그 n개 봉으로 다시 돌린 수익
        assert close_to(full.ret_at(closes, n), X.simulate(b[:n], 4.0, HALF).ret())
    assert close_to(full.ret_at(closes, 4), 0.5 * 0.20 + 0.5 * -0.11)                 # 봉3까지: 절반 익절 + 나머지 종가 89


def _reference(b, atr_entry, spec, trail_atr):
    """rules 모듈을 쓰지 않고 비교식만으로 쓴 독립 구현(대조용). 반환: [(kind, i, price, qty)]."""
    entry = b[0].open
    stop = entry - spec.stop_k * atr_entry if spec.stop_k else None
    if stop is not None and stop <= 0:
        stop = None
    tp = entry + spec.tp_r * (spec.r_k * atr_entry) if spec.tp_r else None      # R을 먼저 곱한다(부동소수 순서)
    tp_qty = U * spec.tp_frac[0] // spec.tp_frac[1]
    left, tp_open, tp_done, sell_next, fills = U, tp is not None, False, False, []
    for i, x in enumerate(b):
        if sell_next:
            fills.append(("stop", i, x.open if spec.stop_exec == "open" else x.close, left))
            left = 0
            break
        hit = stop is not None and (x.close if spec.stop_basis == "close" else x.low) <= stop
        if hit and spec.stop_basis == "touch":
            fills.append(("stop", i, min(x.open, stop), left))
            left = 0
            break
        if hit:
            sell_next = True
            continue
        if tp_open and x.high >= tp:
            fills.append(("tp", i, max(x.open, tp), tp_qty))
            left -= tp_qty
            tp_open, tp_done = False, True
        if spec.trail_mult and (tp_done or not spec.trail_after_tp) and trail_atr[i] and trail_atr[i] > 0:
            cand = x.close - spec.trail_mult * trail_atr[i]
            if 0 < cand < x.close and (stop is None or cand > stop):
                stop = cand
    if left:
        fills.append(("mark", len(b) - 1, b[-1].close, left))
    return fills


def test_matches_independent_reference_on_random_paths():
    rng = random.Random(20261229)
    specs = [X.ExitSpec(stop_k=None), X.ExitSpec(stop_k=2.5), X.ExitSpec(stop_k=4.0), X.ExitSpec(stop_k=7.0),
             X.ExitSpec(stop_k=2.5, stop_exec="close"), X.ExitSpec(stop_k=2.5, stop_basis="touch"),
             X.ExitSpec(stop_k=2.5, tp_r=2.0, tp_frac=(1, 2)), X.ExitSpec(stop_k=2.5, tp_r=3.0, tp_frac=(1, 3)),
             X.ExitSpec(stop_k=2.5, trail_mult=3.0), X.ExitSpec(stop_k=2.5, tp_r=2.0, trail_mult=3.0),
             X.ExitSpec(stop_k=2.5, tp_r=2.0, trail_mult=3.0, trail_after_tp=True),
             X.ExitSpec(stop_k=2.5, stop_basis="touch", tp_r=2.0, trail_mult=3.0)]
    n_fills = n_stop = n_tp = 0
    for _ in range(400):
        px, rows, atrs = 100.0, [], []
        vol = rng.choice([0.01, 0.03, 0.06])
        for _ in range(rng.randint(2, 120)):
            o = px * (1 + rng.gauss(0, vol * 0.6))
            c = o * (1 + rng.gauss(0.0005, vol))
            h, lo = max(o, c) * (1 + abs(rng.gauss(0, vol * 0.5))), min(o, c) * (1 - abs(rng.gauss(0, vol * 0.5)))
            rows.append((o, h, lo, c))
            atrs.append(px * vol * rng.uniform(0.8, 1.6))
            px = c
        b, atr0 = bars(*rows), 100.0 * vol * 1.3
        for spec in specs:
            got = [(f.kind, f.i, f.price, f.qty) for f in X.simulate(b, atr0, spec, trail_atr=atrs).fills]
            assert got == _reference(b, atr0, spec, atrs), (spec, got[:3])
            n_fills += len(got)
            n_stop += sum(1 for g in got if g[0] == "stop")
            n_tp += sum(1 for g in got if g[0] == "tp")
    assert n_stop > 1000 and n_tp > 300 and n_fills > 5000        # 대조가 빈 경로만 본 것이 아님을 확인


def test_assemble_uses_in_bar_ratios_on_the_panel_close():
    old = pd.DataFrame({"date": pd.to_datetime(["2026-01-05", "2026-01-06", "2026-01-07", "2026-01-08"]),
                        "adj_close": [10.0, 11.0, 11.0, 12.0], "volume": [5, 6, 0, 7]})
    # 원천은 앞의 두 봉이 옛 단위(×10)다 — 비율만 쓰므로 영향이 없어야 한다. 셋째 날은 거래정지(시가·고가·저가 0)
    raw = pd.DataFrame({"date": pd.to_datetime(["2026-01-05", "2026-01-06", "2026-01-07", "2026-01-08"]),
                        "open": [95.0, 100.0, 0.0, 11.5], "high": [102.0, 121.0, 0.0, 12.6],
                        "low": [94.0, 99.0, 0.0, 11.4], "close": [100.0, 110.0, 11.0, 12.0]})
    ext = pd.DataFrame({"date": pd.to_datetime(["2026-01-08", "2026-01-09"]), "open": [23.0, 24.0], "high": [25.2, 27.0],
                        "low": [22.8, 23.0], "close": [24.0, 26.0], "adj_close": [24.0, 26.0], "volume": [7, 9]})
    df = D.assemble(old, raw, ext, "adj_close")
    assert df["kind"].tolist() == ["ohlc", "ohlc", "halt", "ohlc", "ohlc"]
    assert np.allclose(df["close"], [10.0, 11.0, 11.0, 12.0, 13.0])                   # 연장분은 12 ÷ 24 로 이어 붙는다
    assert np.allclose(df["open"], [9.5, 10.0, 11.0, 11.5, 12.0]) and np.allclose(df["high"], [10.2, 12.1, 11.0, 12.6, 13.5])
    assert np.allclose(df["low"], [9.4, 9.9, 11.0, 11.4, 11.5])
    s = D.Series("X", df)
    assert len(s.dates) == 4 and not s.closeonly.any()                                # 거래정지 봉은 빠진다
    only = D.assemble(old, None)
    assert set(only["kind"]) == {"closeonly"} and np.allclose(only["open"], only["close"])
    part = D.assemble(old, raw.iloc[:2])                                              # 원천에 없는 날짜 → 종가만
    assert part["kind"].tolist() == ["ohlc", "ohlc", "closeonly", "closeonly"]


def test_select_entries_gates_and_order():
    days = pd.bdate_range("2025-01-01", periods=140)
    cal = pd.DatetimeIndex(days)

    def frame(vol, last=None, kind="ohlc"):
        c = 100.0 + np.arange(len(days)) * 0.01
        df = pd.DataFrame({"date": days, "open": c, "high": c * (1 + vol), "low": c * (1 - vol), "close": c,
                           "volume": 1000.0, "kind": kind})
        return df if last is None else df[df["date"] <= last]

    T = pd.Timestamp("2025-06-30")
    series = {"CALM": D.Series("CALM", frame(0.01)), "WILD": D.Series("WILD", frame(0.06)),       # ATR 12% → 게이트 탈락
              "HALT": D.Series("HALT", frame(0.01, last=pd.Timestamp("2025-06-10"))),              # 신호 봉이 낡음
              "GONE": D.Series("GONE", frame(0.01, last=T)), "NEXT": D.Series("NEXT", frame(0.02))}  # 진입 봉 없음
    cand = pd.DataFrame({"ticker": ["WILD", "HALT", "MISS", "GONE", "CALM", "NEXT"], "date": T, "sample": "OOS",
                         "L": [90, 80, 70, 60, 50, 40], "rank": [1, 2, 3, 4, 5, 6], "n_cohort": 6, "n_fund4": 6,
                         "fwd_60": np.nan, "fwd_120": np.nan, "fwd_250": np.nan})
    ent, aud = D.select_entries("US", cand, series, cal, n_max=2)
    assert ent["ticker"].tolist() == ["CALM", "NEXT"] and ent["sel"].tolist() == [1, 2]
    a = aud.iloc[0]
    assert (a["atr_gate"], a["stale"], a["no_series"], a["no_entry"], a["taken"], a["depth"]) == (1, 1, 1, 1, 2, 6)
    e = ent.iloc[0]
    assert e["signal_date"] == T and e["entry_date"] == pd.Timestamp("2025-07-01") and abs(e["atr_pct"] - 2.0) < 0.05
    assert e["entry_open"] == series["CALM"].open[e["ei"]]


if __name__ == "__main__":
    run(globals(), "출구 규칙 시뮬레이터")
