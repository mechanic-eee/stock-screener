"""config · store · journal · market_hours · bars · guards.  python tests/test_trading_infra.py"""
import json
import subprocess
import sys
import tempfile
import threading
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

from _trading_helpers import KEYS, ROOT, B, Clock, World, raises, run, trading_days, utc
from screener.trading import bars as BR
from screener.trading import guards as G
from screener.trading import market_hours as mh
from screener.trading.config import load_config
from screener.trading.journal import Journal, redact
from screener.trading.store import LockTimeout, Store, StoreError, apply_fill_to_holding, file_lock


# ---- config
def test_config_modes():
    c = load_config({}, ROOT)
    assert c.mode == "paper" and c.ok and not c.applies_fills_to_book
    c = load_config({"TRADING_MODE": "live", **KEYS}, ROOT)
    assert c.mode == "live" and not c.ok                                  # ACK 없음 → 오류, 페이퍼로 안 떨어짐
    assert not load_config({"TRADING_MODE": "live", "TRADING_LIVE_ACK": "real-money", **KEYS}, ROOT).ok
    assert not load_config({"TRADING_MODE": "live", "TRADING_LIVE_ACK": "REAL-MONEY"}, ROOT).ok    # 키 없음
    c = load_config({"TRADING_MODE": "live", "TRADING_LIVE_ACK": "REAL-MONEY", **KEYS}, ROOT)
    assert c.ok and c.writes_ledger and c.book_path.name == "holdings.json"
    assert not any(v in repr(c) + json.dumps(c.describe()) for v in KEYS.values())     # 비밀값이 담기지 않는다
    c = load_config({"TRADING_MODE": "mock", **KEYS}, ROOT)
    assert not c.ok and "모의투자 서버가 없습니다" in c.errors[0]             # 토스에는 모의 서버가 없다
    assert c.book_path.name == "holdings.mock.json" and not c.writes_ledger
    assert not load_config({"TRADING_MODE": "lvie"}, ROOT).ok
    c = load_config({"TRADING_MAX_ORDER_USD": "1e99", "TRADING_GAP_PCT": "abc", "TRADING_MAX_AUTO_ORDERS_PER_DAY": "3"}, ROOT)
    assert c.max_order_usd == 2000 and c.gap_pct == 3 and c.max_auto_orders_per_day == 3 and len(c.warnings) == 2


def test_config_data_dir():
    with tempfile.TemporaryDirectory() as t:
        repo = Path(t) / "repo"
        repo.mkdir()
        assert load_config({}, repo).data_dir == repo / "data" / "trading"
        (Path(t) / "stock-investing" / "data").mkdir(parents=True)
        assert load_config({}, repo).data_dir == Path(t) / "stock-investing" / "data"
        assert load_config({"TRADING_DATA_DIR": t}, repo).data_dir == Path(t)


# ---- store
def test_store_preserves_fields_and_bytes():
    w = World()
    src = '{\n  "_note": "메모 — 그대로",\n  "usdkrw": 1460,\n  "themes": {\n    "NAND": {\n      "label": "낸드"\n    }\n  },\n' \
          '  "holdings": [\n    {\n      "ticker": "U",\n      "zzz": [\n        1\n      ],\n      "market": "US",\n      "shares": 43,\n' \
          '      "stop": 1600.0,\n      "aaa": null\n    }\n  ],\n  "watch": [\n    {\n      "ticker": "NVO"\n    }\n  ]\n}'
    w.cfg.book_path.write_bytes(src.encode("utf-8"))
    with w.store.edit_book():
        pass
    assert w.cfg.book_path.read_bytes() == src.encode("utf-8")            # 안 바꾸면 한 바이트도 안 바뀐다
    with w.store.edit_book() as b:
        b.find("US:U")["stop"] = 40.0
    assert w.cfg.book_path.read_bytes() == src.replace("1600.0", "40.0").encode("utf-8")
    w.cfg.book_path.write_bytes(src.replace("\n", "\r\n").encode("utf-8"))
    with w.store.edit_book() as b:
        b.find("US:U")["shares"] = 1
    got = w.cfg.book_path.read_bytes()
    assert got == src.replace("43", "1").replace("\n", "\r\n").encode("utf-8") and not got.startswith(b"\xef\xbb\xbf")
    assert not list(w.dir.glob("*.tmp"))


def test_store_never_overwrites_corrupt():
    w = World()
    w.cfg.book_path.write_text('{"holdings": [', encoding="utf-8")
    raises(StoreError, lambda: w.store.edit_book().__enter__())
    assert w.cfg.book_path.read_text(encoding="utf-8") == '{"holdings": ['
    w.cfg.state_path.write_text("[]", encoding="utf-8")
    raises(StoreError, w.store.read_state)


def test_store_exception_rolls_back():
    w = World()
    before = w.cfg.book_path.read_bytes()

    def boom():
        with w.store.edit_book() as b:
            b.find("US:U")["shares"] = 0
            raise RuntimeError
    raises(RuntimeError, boom)
    assert w.cfg.book_path.read_bytes() == before


def test_lock_threads_and_processes():
    w = World()

    def add():
        for _ in range(15):
            with w.store.edit_state() as st:
                st["n"] = st.get("n", 0) + 1
    ts = [threading.Thread(target=add) for _ in range(4)]
    [t.start() for t in ts], [t.join() for t in ts]
    assert w.store.read_state()["n"] == 60
    lock = w.dir / "x.lock"
    code = ("import sys,time; sys.path.insert(0, sys.argv[1]); from pathlib import Path\n"
            "from screener.trading.store import file_lock\n"
            "with file_lock(Path(sys.argv[2]), 5):\n    print('held', flush=True); time.sleep(30)\n")
    p = subprocess.Popen([sys.executable, "-c", code, str(ROOT / "src"), str(lock)], stdout=subprocess.PIPE)
    try:
        assert p.stdout.readline().strip() == b"held"
        e = raises(LockTimeout, lambda: file_lock(lock, 0.2).__enter__())
        assert "pid=" in str(e)
    finally:
        p.kill()
        p.wait()
        p.stdout.close()
    with file_lock(lock, 5), file_lock(lock, 0):                          # 죽은 프로세스의 잠금은 풀린다 + 재진입
        pass


def test_fill_application():
    w = World()
    with w.store.edit_book() as b:
        assert apply_fill_to_holding(b, "US:U", "sell", 10, 42.0) == (40, 30)
        assert apply_fill_to_holding(b, "US:U", "buy", 10, 40.0) == (30, 40)
        assert b.find("US:U")["cost"] == 25.0
        assert apply_fill_to_holding(b, "US:U", "sell", 40, 42.0) == (40, 0)
        assert b.find("US:U") is None and b.data["watch"] == [{"ticker": "NVO"}]
        apply_fill_to_holding(b, "KR:005930", "buy", 3, 70000, lambda: {"name": "삼성전자", "stop": 65000})
        assert b.find("KR:005930")["stop"] == 65000


# ---- journal
def test_journal_fold_and_torn_lines():
    with tempfile.TemporaryDirectory() as t:
        j = Journal(Path(t) / "o.jsonl", Clock(utc(2026, 12, 22, 12)))
        req = {"side": "sell", "qty": 5}
        assert j.begin("k", market="US", ticker="U", kind="stop", auto=True, request=req, session="2026-12-22")
        assert not j.begin("k", market="US", ticker="U")                  # G4
        o = j.orders()["k"]
        assert o.status == "unknown" and not o.submitted and o.is_open    # submit 전 크래시 = 결과 불명
        with open(j.path, "ab") as f:
            f.write('{"event": "submit", "key": "k", "sta'.encode())      # 정전으로 잘린 줄
        assert j.orders()["k"].status == "unknown" and j.bad_lines == 1
        j.append("submit", "k", status="new", order_id="A1")
        j.append("state", "k", status="partial", filled_qty=2, avg_fill_price=9.5)
        j.append("state", "k", status="filled", filled_qty=5, avg_fill_price=9.0)
        o = j.orders()["k"]
        assert (o.status, o.filled_qty, o.avg_fill_price, o.is_open) == ("filled", 5, 9.0, False)
        assert j.auto_count_on(G.kst_day, date(2026, 12, 22)) == 1 and j.auto_count_on(G.kst_day, date(2026, 12, 23)) == 0


def test_redact():
    import os
    os.environ["TOSS_CLIENT_ID"] = "fakeclient-part2"
    try:
        r = redact({"msg": "키 fakeclientpart2 오류 fakeclient", "accountNo": "1", "raw": {"access_token": "zz", "orderId": "77"}})
        assert "fakeclient" not in json.dumps(r) and r["accountNo"] == "***" and r["raw"] == {"access_token": "***", "orderId": "77"}
    finally:
        del os.environ["TOSS_CLIENT_ID"]


# ---- market_hours
def test_us_calendar():
    h26 = {date.fromisoformat(s) for s in ("2026-01-01", "2026-01-19", "2026-02-16", "2026-04-03", "2026-05-25", "2026-06-19",
                                           "2026-07-03", "2026-09-07", "2026-11-26", "2026-12-25")}
    assert mh.us_holidays(2026) == h26
    assert date(2027, 12, 24) in mh.us_holidays(2027) and date(2027, 7, 5) in mh.us_holidays(2027)
    assert date(2027, 6, 18) in mh.us_holidays(2027) and date(2027, 3, 26) in mh.us_holidays(2027)
    assert date(2027, 12, 31) not in mh.us_holidays(2027) | mh.us_holidays(2028)     # 2028-01-01 토 → 대체 없음
    assert mh.us_early_closes(2026) == {date(2026, 11, 27), date(2026, 12, 24)}
    assert mh.us_early_closes(2025) == {date(2025, 7, 3), date(2025, 11, 28), date(2025, 12, 24)}
    assert mh.session_for("US", date(2026, 12, 24)).close == utc(2026, 12, 24, 18)   # 13:00 EST


def test_dst_and_sessions():
    assert mh.session_for("US", date(2026, 3, 6)).open == utc(2026, 3, 6, 14, 30)    # EST
    assert mh.session_for("US", date(2026, 3, 9)).open == utc(2026, 3, 9, 13, 30)    # EDT
    assert mh.session_for("US", date(2026, 11, 2)).close == utc(2026, 11, 2, 21)     # 다시 EST
    now = utc(2026, 12, 22, 12)
    assert not mh.is_open("US", now) and mh.next_session("US", now).date == date(2026, 12, 22)
    assert mh.last_completed_session("US", now).date == date(2026, 12, 21)
    assert mh.last_completed_session("KR", now).date == date(2026, 12, 22)
    assert mh.next_session("US", utc(2026, 12, 24, 19)).date == date(2026, 12, 28)   # 성탄절+주말
    assert mh.is_open("US", utc(2026, 12, 22, 14, 30)) and not mh.is_open("US", utc(2026, 12, 22, 21))
    assert mh.is_completed("US", date(2026, 12, 22), utc(2026, 12, 22, 21)) and not mh.is_completed("US", date(2026, 12, 22), utc(2026, 12, 22, 20, 59))
    raises(ValueError, mh.is_open, "US", datetime(2026, 12, 22))
    raises(ValueError, mh.is_open, "JP", now)


def test_kr_calendar():
    for s in ("2026-02-17", "2026-06-03", "2026-07-17", "2026-12-31", "2027-05-03", "2028-12-29", "2026-12-26"):
        assert not mh.is_trading_day("KR", date.fromisoformat(s)), s
    assert mh.next_session("KR", utc(2026, 12, 30, 12)).date == date(2027, 1, 4)     # 연말·신정·주말
    assert mh.session_for("KR", date(2027, 1, 4)).open == utc(2027, 1, 4, 1)         # 새해 첫 거래일 10시
    assert mh.session_for("KR", date(2026, 11, 19)).close == utc(2026, 11, 19, 7, 30)
    assert mh.sessions_behind("KR", date(2026, 12, 30), date(2027, 1, 5)) == 2
    assert mh.coverage_warning(utc(2026, 12, 22, 12)) is None
    assert mh.coverage_warning(utc(2028, 12, 1, 0)) and mh.coverage_warning(utc(2029, 1, 5, 0))
    assert all(d.weekday() < 5 for d in mh.KR_HOLIDAYS)


# ---- bars
def rows(market, closes, end=date(2026, 12, 21), adj=None):
    days = [d for d in trading_days(market, end - timedelta(days=len(closes) * 2 + 20), len(closes) * 2 + 20) if d <= end][-len(closes):]
    return [(d, c, c * 1.01, c * 0.99, c, (adj or closes)[i]) for i, (d, c) in enumerate(zip(days, closes))]


def test_partial_bars_excluded():
    r = rows("US", [10.0] * 20) + [(date(2026, 12, 22), 10, 10, 5, 5, 5)]
    s = BR.build_series("US", "U", r, utc(2026, 12, 22, 15))              # 장중
    assert s.last.date == date(2026, 12, 21) and s.last_price == 5 and not s.last_completed
    s = BR.build_series("US", "U", r, utc(2026, 12, 23, 12))
    assert s.last.date == date(2026, 12, 22)
    # 장중에 캐시된 봉은 폐장 뒤에 읽어도 완료 봉이 아니다
    s = BR.build_series("US", "U", r, utc(2026, 12, 23, 12), fetched_at=utc(2026, 12, 22, 15))
    assert s.last.date == date(2026, 12, 21)


def test_halted_rows_dropped():
    r = rows("KR", [1000.0] * 20) + [(date(2026, 12, 22), 0, 0, 0, 1000, 1000)]
    s = BR.build_series("KR", "000001", r, utc(2026, 12, 22, 12))
    assert s.last.date == date(2026, 12, 21) and s.atr > 0
    assert BR.build_series("KR", "000001", [], utc(2026, 12, 22, 12)).error


def test_corporate_action_detection():
    now, prev = utc(2026, 12, 22, 12), date(2026, 12, 18)
    # 원주가 100→10인데 수정주가는 10→10 : 10:1 분할
    s = BR.build_series("US", "U", rows("US", [100.0] * 20 + [10.0], adj=[10.0] * 21), now)
    ca = s.corporate_action(prev)
    assert ca.how == "adj_factor" and abs(ca.price_factor - 0.1) < 1e-9 and ca.date == date(2026, 12, 21)
    assert s.corporate_action(date(2026, 12, 21)) is None                 # 이미 판정한 구간
    # US 급락 −60%는 기업행위가 아니다. −50% 정확히(2:1)는 의심
    assert BR.build_series("US", "U", rows("US", [100.0] * 20 + [38.0]), now).corporate_action(prev) is None
    assert BR.build_series("US", "U", rows("US", [100.0] * 20 + [50.0]), now).corporate_action(prev).how == "jump"
    # KR: −30%(하한가)는 정상, +44%는 불연속
    assert BR.build_series("KR", "000001", rows("KR", [1000.0] * 20 + [700.0]), now).corporate_action(prev) is None
    assert BR.build_series("KR", "000001", rows("KR", [1000.0] * 20 + [1440.0]), now).corporate_action(prev)
    # 과거 봉 재작성: 승인 때 1,000원이던 날이 지금 계열에서 10,000원 (1:10 병합)
    s = BR.build_series("KR", "000001", rows("KR", [10000.0] * 21), now)
    ca = s.corporate_action(date(2026, 12, 21), {"date": "2026-12-18", "close": 1000})
    assert ca.how == "rewritten" and ca.price_factor == 10
    assert s.corporate_action(date(2026, 12, 21), {"date": "2026-12-18", "close": 9900}) is None
    assert s.corporate_action(date(2026, 12, 21), {"date": "x", "close": 1}) is None


def test_infra_bars_refetch():
    """폐장 전에 받은 캐시는 폐장 뒤 다시 받고, 실패하면 옛 데이터의 완료 봉만 쓴다."""
    from screener.data import cache, prices
    df = pd.DataFrame(rows("US", [10.0] * 20) + [(date(2026, 12, 22), 10, 11, 5, 5, 5)],
                      columns=["date", "open", "high", "low", "close", "adj_close"]).assign(volume=1)
    df.index = pd.to_datetime(df.pop("date"))
    calls, o1, o2 = [], cache.load_raw_prices, prices._fetch
    cache.load_raw_prices = lambda t: (df, utc(2026, 12, 22, 15).isoformat())
    prices._fetch = lambda *a, **k: calls.append(a) or None
    try:
        s = BR.PriceInfraBars().get("US", "U", utc(2026, 12, 23, 12))
        assert calls and s.last.date == date(2026, 12, 21)
        fixed = df.copy()
        fixed.iloc[-1, fixed.columns.get_loc("close")] = 9.0
        prices._fetch = lambda *a, **k: calls.append(a) or fixed
        src, n = BR.PriceInfraBars(), len(calls)
        assert src.get("US", "U", utc(2026, 12, 23, 12)).last.close == 9.0
        src.get("US", "U", utc(2026, 12, 23, 13))
        assert len(calls) == n + 1                                        # 확정된 봉은 다시 받지 않는다
    finally:
        cache.load_raw_prices, prices._fetch = o1, o2


# ---- guards
def test_guards():
    now = utc(2026, 12, 22, 15)
    assert G.g1_config([]) is None and "키" in G.g1_config(["키 없음"])
    assert G.g2_kill({"on": False}) is None and G.g2_kill({"on": True, "reason": "휴가"}) and G.g2_kill({}) and G.g2_kill({"on": "off"})
    assert G.g3_auto_sell_only("sell", 5, 5) is None
    for bad in (("buy", 1, 5), ("sell", 6, 5), ("sell", 1, 0), ("sell", 0, 5), ("sell", 1.5, 5), ("sell", 1, None)):
        assert G.g3_auto_sell_only(*bad), bad
    assert G.g4_duplicate("a", {"a"}) and G.g4_duplicate("a", {}) is None
    R = B.OrderRequest
    assert G.g5_price(R("KR", "1", "sell", 1, "limit", 63700)) is None and G.g5_price(R("KR", "1", "sell", 1, "limit", 63735))
    q = lambda **k: B.Quote("US", "U", k.get("p", 10), now - timedelta(seconds=k.get("age", 0)), delayed=k.get("d", False))  # noqa: E731
    assert G.g5_quote(q(), now, 60, 1800) is None and G.g5_quote(q(age=61), now, 60, 1800)
    assert G.g5_quote(q(age=600, d=True), now, 60, 1800) is None and G.g5_quote(q(age=1801, d=True), now, 60, 1800)
    assert G.g5_quote(None, now, 60, 60) and G.g5_quote(q(p=0), now, 60, 60) and G.g5_quote(q(p=float("nan")), now, 60, 60) and G.g5_quote(q(age=-999), now, 60, 60)
    now_req = R("US", "U", "sell", 1, "market", None, "now")
    assert G.g6_session(now_req, now) is None and G.g6_session(now_req, utc(2026, 12, 22, 12))
    assert G.g7_daily_limit(9, 10) is None and G.g7_daily_limit(10, 10)
    assert G.g8_qty_match(5, 5.0) is None and G.g8_qty_match(5, None) and G.g8_qty_match(5, 50)
    assert G.g9_buy(100, 200, 150, {"block_new": False}, "US") == ([], [])
    assert len(G.g9_buy(300, 200, 150, None, "US")[0]) == 2 and G.g9_buy(100, 200, None, None, "US")[0]
    e, c = G.g9_buy(100, 200, 150, {"block_new": True, "reasons": ["히트"]}, "US")
    assert not e and "히트" in c[0]
    ok = {"armed_at": "x", "level": 40.0}
    assert G.g10_armed("auto", 40, ok) is None and G.g10_armed("alert", 40, ok) and G.g10_armed("auto", 41, ok)
    assert G.g10_armed("auto", 40, {}) and G.g10_armed("auto", None, ok)
    assert G.bars_stale("US", date(2026, 12, 17), utc(2026, 12, 22, 12), 2) is None        # 2거래일 지연은 허용
    assert G.bars_stale("US", date(2026, 12, 16), utc(2026, 12, 22, 12), 2) and G.bars_stale("US", None, now, 2)
    assert G.kst_day(utc(2026, 12, 22, 15)) == G.kst_day(utc(2026, 12, 22, 20, 59)) == date(2026, 12, 22)


if __name__ == "__main__":
    run(globals(), "config·store·journal·세션·봉·가드")
