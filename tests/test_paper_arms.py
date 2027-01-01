"""페이퍼 병행 기록(scripts/paper_arms.py)과 채점(backtest/paper_arms_eval.py) — 합성 스냅샷, 임시 폴더, 네트워크 0.

    python tests/test_paper_arms.py

기록기가 지켜야 할 것: 운영과 같은 순위, 날짜 파일 하나, 같은 날짜는 다시 써도 같은 결과, 옛 날짜는 건드리지 않음,
어떤 실패에도 종료 코드 0이고 --out 밖에는 아무것도 쓰지 않음, 거래·증권사 모듈을 들이지 않음, 네트워크로 나가지 않음.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import traceback
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "backtest"))
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import paper_arms as PA  # noqa: E402
import recommend as rec  # noqa: E402
from screener import engine, scoring, snapshot  # noqa: E402
from screener.data import db as db_mod  # noqa: E402
from screener.filters.base import base_filters, get  # noqa: E402
from screener.models import TickerData  # noqa: E402

D1, D2 = "2027-01-04", "2027-01-05"
TODAY = date(2027, 1, 6)
PA._today = lambda: TODAY


def _no_db(*a, **k):                    # 기록기는 시세·재무 DB를 열지 않는다(사이드카에 없는 종목을 다시 찾지 않는다)
    raise AssertionError("기록기가 data/screener.db 를 열었습니다")


db_mod.get_connection = _no_db


# --------------------------------------------------------------------------- 합성 스냅샷
def _prices(end: str, drop: float, vol: float, seed: int, n: int = 700) -> pd.DataFrame:
    """고점 250에서 drop 만큼 빠진 뒤 횡보하는 일봉. vol 이 클수록 ATR이 크다."""
    rng = np.random.default_rng(seed)
    low = 250.0 * (1 - drop)
    path = np.concatenate([np.linspace(100, 250, 150), np.linspace(250, low * 0.95, 300), np.linspace(low * 0.95, low, n - 450)])
    close = path * (1 + vol * rng.uniform(-1, 1, n))
    return pd.DataFrame({"open": close, "high": close * (1 + vol), "low": close * (1 - vol), "close": close,
                         "volume": np.full(n, 1_000_000.0)}, index=pd.bdate_range(end=end, periods=n))


# (ticker, market, 유형, 낙폭, 변동, F, Z, GP, 매출YoY, 위험표시) — F·Z가 None이면 펀더 4신호 결측
NAMES = [
    ("K01", "KR", "common", .62, .010, 8, 3.2, .30, .10, False), ("K02", "KR", "common", .66, .015, 7, 2.9, .25, .05, False),
    ("K03", "KR", "common", .70, .020, 6, 2.4, .22, .00, False), ("K04", "KR", "common", .58, .012, 5, 2.0, .18, -.05, False),
    ("K05", "KR", "common", .74, .018, 4, 1.8, .15, .02, False), ("K06", "KR", "preferred", .64, .011, 7, 2.7, .20, .03, False),
    ("K07", "KR", "common", .68, .060, 8, 3.0, .28, .08, False),          # ATR% > 8 → 게이트 탈락
    ("K08", "KR", "common", .65, .014, 2, 0.5, .12, -.02, False),         # Z<1.1 이고 F≤2 → 부도 이중확인 탈락
    ("K09", "KR", "common", .63, .013, None, None, None, None, False),    # 재무 자료 없음 → 펀더 결측 탈락
    ("K10", "KR", "common", .61, .012, 9, 3.5, .33, .12, True),           # 자본잠식 → 순위에 들지 못한다
    ("K11", "KR", "etf", .60, .008, 9, 3.5, .33, .12, False),             # ETF → 순위에서 빠진다
    ("K12", "KR", "common", .72, .016, 6, 2.2, .21, .04, False),
    ("U01", "US", "common", .60, .010, 9, 3.4, .35, .15, False), ("U02", "US", "common", .67, .020, 6, 2.1, .20, .02, False),
    ("U03", "US", "common", .71, .015, 5, 1.9, .16, -.03, False), ("U04", "US", "common", .78, .025, 3, 1.4, .10, -.10, False),
    ("U05", "US", "common", .64, .012, 7, 2.8, .27, .06, False), ("U06", "US", "fund", .60, .008, 9, 3.5, .30, .10, False),
]
# 한국 종목의 가치 지표(이익수익률, PSR, 현금흐름 수익률). 없는 칸은 None
VALUE = {"K01": (.02, 6.0, .01), "K02": (.15, 0.4, .18), "K03": (.12, 0.8, .14), "K04": (.18, 0.3, .20), "K05": (None, 1.5, None),
         "K06": (.05, 2.0, .06), "K07": (.09, 1.0, .08), "K08": (.03, 4.0, .02), "K09": (.10, 1.2, .09), "K12": (None, None, None)}


def make_snapshot(folder: Path, end: str = D1, value: bool = True, skip_sidecar=(), tweak=None) -> Path:
    """folder 에 candidates.parquet + 재무·밸류 사이드카를 쓴다. tweak(ticker, fund_row) 로 재무 값을 바꿀 수 있다."""
    folder.mkdir(parents=True, exist_ok=True)
    cands, fund, val = [], [], []
    for i, (t, mk, kind, drop, vol, f, z, gp, rev, bad) in enumerate(NAMES):
        cands.append(TickerData(ticker=t, market=mk, name=f"종목{t}", prices=_prices(end, drop, vol, seed=i + 1), security_type=kind))
        if t in skip_sidecar:
            continue
        row = {"ticker": t, "available": f is not None, "revenue_yoy": rev, "op_margin": None if f is None else .08,
               "debt_to_equity": None if f is None else 1.2, "four_quarters_all_loss": False, "capital_impairment": bad,
               "periods": 8, "f_score": f, "altman_z": z, "accrual_ratio": None, "gross_profitability": gp,
               "share_change_yoy": None, "audit_qualified": False, "risk_event": None, "period": "2026-09-30", "market": mk,
               **{k: None for k in snapshot._FUND_EXTRA}}
        if tweak:
            tweak(t, row)
        fund.append(row)
        ey, psr, cfo = VALUE.get(t, (None, None, None)) if value else (None, None, None)
        val.append({"ticker": t, "available": True, "per": 12.0, "pbr": 1.1, "roe": .09, "dividend_yield": None,
                    "earnings_yield": ey, "psr": psr, "cfo_yield": cfo})
    path = snapshot.export_candidates(cands, folder / "candidates.parquet")
    pd.DataFrame(fund).to_parquet(folder / snapshot.FUND_NAME, index=False)
    pd.DataFrame(val).to_parquet(folder / snapshot.VAL_NAME, index=False)
    return path


def run_main(*args) -> tuple[int, str]:
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = PA.main([str(a) for a in args])
    return code, out.getvalue()


def files(root: Path) -> dict:
    """root 아래 모든 파일의 (크기, 수정 시각) — 무엇이 새로 생기거나 바뀌었는지 본다."""
    return {str(p.relative_to(root)): (p.stat().st_size, p.stat().st_mtime_ns) for p in sorted(root.rglob("*")) if p.is_file()}


def load(out: Path, day: str) -> dict:
    return json.loads((out / f"{day}.json").read_text(encoding="utf-8"))


@contextlib.contextmanager
def workdir():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
        yield Path(d)


# --------------------------------------------------------------------------- 기록의 모양
def test_file_structure_and_ranks():
    with workdir() as d:
        snap, out = make_snapshot(d / "snap"), d / "out"
        code, said = run_main("--snapshot", snap, "--out", out, "--top", 6)
        assert code == 0 and said.startswith(f"paper arms: recorded {D1} -> ") and said.count("\n") == 1, said
        assert [p.name for p in out.iterdir()] == [f"{D1}.json"]                       # 날짜 파일 하나, 임시 파일 없음
        r = load(out, D1)
        assert (r["schema"], r["kind"], r["date"]) == (PA.SCHEMA, "paper_arms", D1)
        assert r["snapshot"]["price_dates"] == {"KR": D1, "US": D1} and r["snapshot"]["source"] == "local"
        assert r["snapshot"]["tickers"] == len(NAMES) and r["recorded_at_utc"] and set(r["arms"]) == {"A", "B", "C"}
        assert r["ranking"]["signals"] == rec.ALERT_SET and r["ranking"]["top_n"] == 6 and r["ranking"]["stop_mult"] == 2.5
        assert r["ranking"]["base"] == base_filters()[0].defaults() == {"years": 5, "min_drop_pct": 50}
        assert set(r["markets"]) == {"KR", "US"} and "value" in r["markets"]["KR"] and "value" not in r["markets"]["US"]
        kr, us = r["markets"]["KR"], r["markets"]["US"]
        # 한국 12종목: ETF 1개는 유형에서, 자본잠식 1개는 펀더멘털 필터에서 빠져 10개가 순위에 든다
        assert kr["pool"] == {"candidates": 12, "rank_types": 11, "ranked": 10, "dropped_with_flags": 1, "dropped_other": 0,
                              "in_fundamentals_sidecar": 11, "in_valuations_sidecar": 11}, kr["pool"]
        assert us["pool"]["candidates"] == 6 and us["pool"]["ranked"] == 5
        for block in (kr["operating"], kr["value"], us["operating"]):
            assert [e["rank"] for e in block] == list(range(1, len(block) + 1)) and len(block) <= 6
            assert [e["score"] for e in block] == sorted((e["score"] for e in block), reverse=True)
            assert not {"K10", "K11", "U06"} & {e["ticker"] for e in block}
            for e in block:
                assert e["close_date"] == D1 and e["close"] > 0 and e["atr"] > 0 and e["name"] == f"종목{e['ticker']}"
                assert abs(e["stop"] - (e["close"] - 2.5 * e["atr"])) < 1e-3                      # 손절 초안 = 종가 − 2.5×ATR
                assert abs(e["atr_pct"] - e["atr"] / e["close"] * 100) < 1e-3 and e["avg_turnover_20d"] > 0
                parts = e["components"]
                assert {"drawdown", "atr_risk"} <= set(parts) and all(0 <= p["score"] <= 100 for p in parts.values())
                assert abs(sum(p["contrib"] for p in parts.values()) - e["score"]) <= 0.4          # 기여의 합 = 점수(반올림 오차)
                assert e["gates"]["pass"] == (e["gates"]["reason"] is None) and e["flags"] == []
                assert e["fund_period"] == "2026-09-30"                                            # 점수가 본 재무 분기
        assert len(kr["operating"]) == 6 and len(us["operating"]) == 5 and kr["summary"]["recorded"] == 6


def test_gate_flags_are_the_ones_the_funnel_applies():
    with workdir() as d:
        snap, out = make_snapshot(d / "snap"), d / "out"
        run_main("--snapshot", snap, "--out", out)
        by = {e["ticker"]: e for e in load(out, D1)["markets"]["KR"]["operating"]}
        assert len(by) == 10
        g = by["K07"]["gates"]                                           # 변동이 큰 종목: ATR% 상한
        assert not g["pass"] and not g["atr_ok"] and g["fund4_ok"] and "ATR" in g["reason"] and by["K07"]["atr_pct"] > 8
        g = by["K08"]["gates"]                                           # 부도 이중확인
        assert not g["pass"] and g["distress_double"] and g["atr_ok"] and "부도 이중확인" in g["reason"]
        g = by["K09"]["gates"]                                           # 재무 자료 없음
        assert not g["pass"] and not g["fund4_ok"] and g["fund4_missing"] == list(engine.FUND4) and "펀더 결측" in g["reason"]
        assert set(engine.FUND4) <= set(by["K09"]["missing"])
        ok = [t for t, e in by.items() if e["gates"]["pass"]]
        assert sorted(ok) == ["K01", "K02", "K03", "K04", "K05", "K06", "K12"], ok
        assert all(by[t]["gates"] == {"fund4_ok": True, "fund4_missing": [], "atr_ok": True, "distress_double": False,
                                      "pass": True, "reason": None} for t in ok)


def test_operating_ranking_is_the_one_recommend_makes():
    """같은 스냅샷에 recommend.py의 순위 함수를 직접 불러(프로그램으로 돌리지 않는다) 순서·점수·게이트를 맞춰 본다."""
    from screener import fundamentals, valuation

    with workdir() as d:
        snap, out = make_snapshot(d / "snap"), d / "out"
        run_main("--snapshot", snap, "--out", out)
        assert (fundamentals.OFFLINE, valuation.OFFLINE) == (False, False)     # 기록기가 켠 오프라인 표시는 되돌려 놓는다
        rows, px = rec._load_rows(str(snap), 50, 5)                            # 모든 종목이 사이드카에 있어 조회가 없다
        r = load(out, D1)
        for mk in ("KR", "US"):
            mine = [x for x in rows if x["market"] == mk and x.get("_security_type", "common") in {"common", "preferred"}]
            for x in mine:
                rec.twl._attach_atr(x, px[x["ticker"]], 2.5)
            kept, _ = rec.apply_gates([dict(x) for x in mine])
            got = r["markets"][mk]["operating"]
            assert [(x["ticker"], x["점수"]) for x in mine] == [(e["ticker"], e["score"]) for e in got], mk
            assert {x["ticker"] for x in kept} == {e["ticker"] for e in got if e["gates"]["pass"]}, mk
            assert all(abs(x["stop"] - e["stop"]) < 1e-3 and abs(x["atr_pct"] - e["atr_pct"]) < 1e-3 for x, e in zip(mine, got))


# --------------------------------------------------------------------------- A: 가치 포함 순위
def test_value_ranking_equals_operating_without_the_three_indicators():
    with workdir() as d:
        snap, out = make_snapshot(d / "snap", value=False), d / "out"
        run_main("--snapshot", snap, "--out", out)
        kr = load(out, D1)["markets"]["KR"]
        assert [(e["ticker"], e["score"], e["rank"]) for e in kr["value"]] == [(e["ticker"], e["score"], e["rank"]) for e in kr["operating"]]
        assert all(e["value_missing"] == list(PA.VALUE_KEYS) and e["op_rank"] == e["rank"] for e in kr["value"])
        assert all(not set(PA.VALUE_KEYS) & set(e["components"]) for e in kr["value"])
        assert kr["summary"]["value_fill"] == {k: 0.0 for k in PA.VALUE_KEYS} and kr["summary"]["value_top15_overlap"] == 10
        assert all(e["value_rank"] == e["rank"] and e["value_score"] == e["score"] for e in kr["operating"])


def test_value_ranking_differs_only_through_the_three_indicators():
    with workdir() as d:
        snap, out = make_snapshot(d / "snap"), d / "out"
        run_main("--snapshot", snap, "--out", out)
        r = load(out, D1)
        kr = r["markets"]["KR"]
        op, val = {e["ticker"]: e for e in kr["operating"]}, {e["ticker"]: e for e in kr["value"]}
        assert set(op) == set(val) and [e["ticker"] for e in kr["value"]] != [e["ticker"] for e in kr["operating"]]
        w = r["ranking"]["value_weights"]
        assert {k: w[k] for k in PA.VALUE_KEYS} == {k: 0.05 for k in PA.VALUE_KEYS}
        assert {k: v for k, v in w.items() if k not in PA.VALUE_KEYS} == r["ranking"]["weights"]
        for t, v in val.items():
            o, have = op[t], [k for k, x in zip(PA.VALUE_KEYS, VALUE.get(t, (None,) * 3)) if x is not None]
            assert v["value_missing"] == [k for k in PA.VALUE_KEYS if k not in have], t        # 없는 지표를 적는다
            assert sorted(set(v["components"]) - set(o["components"])) == sorted(have), t
            for k, p in o["components"].items():                                               # 운영 요소는 점수·가중치가 그대로
                assert (v["components"][k]["score"], v["components"][k]["weight"]) == (p["score"], p["weight"]), (t, k)
            if not have:
                assert v["score"] == o["score"] and v["components"] == o["components"], t     # 셋 다 없으면 운영 점수 그대로
            assert v["op_rank"] == o["rank"] and o["value_rank"] == v["rank"] and o["value_score"] == v["score"]
        # 점수를 따로 다시 계산: (운영 요소 + 있는 가치 지표)의 가중평균. 없는 지표는 분모에서도 빠진다
        cands = [c for c in snapshot.load_candidates(snap) if c.ticker in val]
        funds, vals = snapshot.load_fundamentals(snap), snapshot.load_valuations(snap)
        for c in cands:
            c.fundamentals, c.valuation = funds[c.ticker], vals[c.ticker]
        for row in engine.apply_filters(cands, None, {k: {} for k in rec.ALERT_SET}, fetch_news=False):
            num = sum(x["가중치"] * _exact(row, x) for x in row["_parts"])
            den = sum(x["가중치"] for x in row["_parts"])
            for k, x in zip(PA.VALUE_KEYS, VALUE.get(row["ticker"], (None,) * 3)):
                if x is not None:
                    num, den = num + 0.05 * scoring.option_score(k, x), den + 0.05
            assert abs(num / den - val[row["ticker"]]["score"]) <= 0.051, (row["ticker"], num / den, val[row["ticker"]]["score"])
        fill = kr["summary"]["value_fill"]
        assert fill == {"earnings_yield": 0.8, "psr": 0.9, "cfo_yield": 0.8}, fill            # 순위에 든 10종목 기준


def _exact(row: dict, part: dict) -> float:
    """요소의 반올림 전 점수: 분해표의 점수는 소수 1자리라, 가중평균을 다시 만들 때는 원래 값을 쓴다."""
    by_label = {get(k).label: k for k in rec.ALERT_SET + ["drawdown"]}
    key, v = by_label[part["요소"]], row["_values"]
    return {"drawdown": lambda: scoring.drawdown_score(v["drawdown"]), "atr_risk": lambda: scoring.atr_risk_score(v["atr_risk"]),
            "fundamental": lambda: v["fundamental"], "altman_z": lambda: scoring.altman_z_score(v["altman_z"]),
            "piotroski": lambda: scoring.piotroski_score(v["piotroski"]),
            "gross_profit": lambda: scoring.gross_profitability_score(v["gross_profit"]),
            "valuation": lambda: part["점수"]}[key]()


def test_weights_come_from_the_registry():
    """가중치를 기록기에 다시 적지 않았다: 레지스트리의 값을 바꾸면 기록의 가중치와 순위 점수가 따라 바뀐다."""
    with workdir() as d:
        snap = make_snapshot(d / "snap")
        run_main("--snapshot", snap, "--out", d / "a")
        a = load(d / "a", D1)
        assert a["ranking"]["weights"] == {"drawdown": get("drawdown").weight, **{k: get(k).weight for k in rec.ALERT_SET}}
        f, old = get("piotroski"), get("piotroski").weight
        f.weight = 0.9
        try:
            run_main("--snapshot", snap, "--out", d / "b")
        finally:
            f.weight = old
        b = load(d / "b", D1)
        assert b["ranking"]["weights"]["piotroski"] == 0.9 and b["ranking"]["value_weights"]["piotroski"] == 0.9
        assert all(e["components"]["piotroski"]["weight"] == 0.9 for e in b["markets"]["US"]["operating"])
        assert [e["score"] for e in a["markets"]["KR"]["operating"]] != [e["score"] for e in b["markets"]["KR"]["operating"]]
    src = (ROOT / "scripts" / "paper_arms.py").read_text(encoding="utf-8")
    assert "rec.ALERT_SET" in src and "get(k).weight" in src and "apply_gates" in src and "_attach_atr" in src


# --------------------------------------------------------------------------- 다시 돌리기
def test_second_run_for_the_same_date_gives_the_same_file():
    with workdir() as d:
        snap, out = make_snapshot(d / "snap"), d / "out"
        run_main("--snapshot", snap, "--out", out)
        first, stamp = (out / f"{D1}.json").read_bytes(), files(out)
        code, said = run_main("--snapshot", snap, "--out", out)
        assert code == 0 and f"{D1} already recorded, unchanged" in said and files(out) == stamp     # 손대지 않았다
        # 같은 날짜의 스냅샷이 다시 발행돼 내용이 달라졌다(늦게 들어온 재무) → 같은 파일을 다시 쓴다
        make_snapshot(d / "snap", tweak=lambda t, row: row.update(f_score=1) if t == "K01" else None)
        code, said = run_main("--snapshot", snap, "--out", out)
        assert code == 0 and f"paper arms: rewritten {D1} -> " in said and [p.name for p in out.iterdir()] == [f"{D1}.json"]
        assert (out / f"{D1}.json").read_bytes() != first
        score = lambda doc: {e["ticker"]: e["score"] for e in doc["markets"]["KR"]["operating"]}      # noqa: E731
        was, now = score(json.loads(first)), score(load(out, D1))
        assert now["K01"] < was["K01"] and {t: s for t, s in now.items() if t != "K01"} == {t: s for t, s in was.items() if t != "K01"}


def test_an_older_date_is_never_overwritten():
    with workdir() as d:
        out = d / "out"
        old = make_snapshot(d / "old", end=D1)
        run_main("--snapshot", old, "--out", out)
        kept = (out / f"{D1}.json").read_bytes()
        new = make_snapshot(d / "new", end=D2)
        code, said = run_main("--snapshot", new, "--out", out)
        assert code == 0 and f"recorded {D2}" in said and sorted(p.name for p in out.iterdir()) == [f"{D1}.json", f"{D2}.json"]
        assert (out / f"{D1}.json").read_bytes() == kept                                 # 새 날짜의 실행은 옛 날짜 파일을 건드리지 않는다
        # 옛 날짜의 스냅샷이 내용이 달라져 다시 들어와도(되돌아간 스냅샷) 이미 적은 옛 날짜는 그대로 둔다
        make_snapshot(d / "old", end=D1, tweak=lambda t, row: row.update(f_score=1) if t == "K01" else None)
        code, said = run_main("--snapshot", old, "--out", out)
        assert code == 0 and f"{D1} is already recorded and a newer date exists - left untouched" in said, said
        assert (out / f"{D1}.json").read_bytes() == kept and load(out, D2)["date"] == D2
        # 가장 새 날짜는 다시 쓸 수 있다
        make_snapshot(d / "new", end=D2, tweak=lambda t, row: row.update(f_score=1) if t == "K01" else None)
        code, said = run_main("--snapshot", new, "--out", out)
        assert code == 0 and f"rewritten {D2}" in said and (out / f"{D1}.json").read_bytes() == kept


def test_dry_run_prints_what_it_would_write_and_writes_nothing():
    with workdir() as d:
        snap, out = make_snapshot(d / "snap"), d / "out"
        before = files(d)
        code, said = run_main("--snapshot", snap, "--out", out, "--dry-run")
        body, _, last = said.rstrip("\n").rpartition("\npaper arms: ")
        assert code == 0 and last.startswith("dry run, would write ") and f"{D1}.json" in last
        assert json.loads(body)["date"] == D1 and files(d) == before and not out.exists()


# --------------------------------------------------------------------------- 실패해도 멈추지 않는다
def test_every_failure_exits_zero_and_writes_nothing_outside_out():
    had_db = (ROOT / "data" / "screener.db").exists()
    real_default = PA.default_out
    PA.default_out = lambda: (_ for _ in ()).throw(AssertionError("--out 을 줬는데 기본 기록 폴더를 찾았습니다"))
    try:
        _failures()
    finally:
        PA.default_out = real_default
    assert (ROOT / "data" / "screener.db").exists() == had_db


def _failures():
    with workdir() as d:
        snap, out = make_snapshot(d / "snap"), d / "out"

        def nothing(*args, expect: str):
            before = files(d)
            code, said = run_main(*args)
            assert code == 0 and expect in said and said.rstrip().endswith("nothing recorded") and said.count("\n") == 1, said
            assert files(d) == before, (args, set(files(d)) ^ set(before))

        nothing("--snapshot", d / "none" / "candidates.parquet", "--out", out, expect="no snapshot at the source")
        (d / "bad").mkdir()
        (d / "bad" / "candidates.parquet").write_bytes(b"this is not a parquet file")
        nothing("--snapshot", d / "bad" / "candidates.parquet", "--out", out, expect="paper arms: failed (")
        nofund = make_snapshot(d / "nofund")
        (d / "nofund" / snapshot.FUND_NAME).unlink()
        nothing("--snapshot", nofund, "--out", out, expect="fundamentals sidecar missing")
        nothing("--snapshot", "https://example.invalid/data/candidates.parquet", "--out", out, expect="only local files are read")
        blocked = d / "a-file"
        blocked.write_text("폴더가 아니라 파일", encoding="utf-8")
        nothing("--snapshot", snap, "--out", blocked, expect="paper arms: cannot write ")
        PA._today = lambda: TODAY + timedelta(days=200)                    # 오래된 스냅샷은 '오늘 밤의 순위'가 아니다
        try:
            nothing("--snapshot", snap, "--out", out, expect=f"snapshot prices end {D1} (202 days old, limit 10)")
            code, said = run_main("--snapshot", snap, "--out", d / "old-ok", "--max-age-days", 0)     # 옛 스냅샷을 일부러 적을 때
            assert code == 0 and f"recorded {D1}" in said
        finally:
            PA._today = lambda: TODAY
        real = engine.apply_filters
        engine.apply_filters = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("순위 계산 고장"))
        try:
            nothing("--snapshot", snap, "--out", out, expect="paper arms: failed (RuntimeError")
        finally:
            engine.apply_filters = real
        assert not out.exists()                                            # 위의 어떤 실패도 기록 폴더를 만들지 않았다

        # 밸류 사이드카만 없으면 운영 순위는 그대로 적는다(밸류에이션의 가중치는 0). 가치 포함 순위는 운영과 같아진다
        noval = make_snapshot(d / "noval")
        (d / "noval" / snapshot.VAL_NAME).unlink()
        before = files(d)
        code, said = run_main("--snapshot", noval, "--out", out)
        assert code == 0 and f"recorded {D1}" in said and "valuations sidecar missing" in said, said
        assert set(files(d)) - set(before) == {str(Path("out") / f"{D1}.json")}
        kr = load(out, D1)["markets"]["KR"]
        assert [e["ticker"] for e in kr["value"]] == [e["ticker"] for e in kr["operating"]] and kr["pool"]["in_valuations_sidecar"] == 0

        # 사이드카에 없는 종목은 다시 조회하지 않고 '자료 없음'으로 둔다
        part = make_snapshot(d / "part", skip_sidecar=("K02",))
        code, said = run_main("--snapshot", part, "--out", d / "out2")
        k02 = next(e for e in load(d / "out2", D1)["markets"]["KR"]["operating"] if e["ticker"] == "K02")
        assert code == 0 and not k02["gates"]["fund4_ok"] and not k02["gates"]["pass"] and k02["fund_period"] is None


PROBE = r"""
import json, socket, sys
calls = []
def blocked(*a, **k):
    calls.append(repr(a[:2]))
    raise OSError("network is off in this test")
socket.socket.connect = socket.socket.connect_ex = blocked
socket.create_connection = socket.getaddrinfo = blocked
sys.path.insert(0, sys.argv[1])
import paper_arms
code = paper_arms.main(sys.argv[2:])
bad = sorted(m for m in sys.modules if m.startswith(("screener.trading", "screener.broker", "screener.notify", "screener.ui"))
             or m in ("trader", "monitor", "review", "decide", "track", "ledger", "equity", "streamlit"))
print("PROBE " + json.dumps({"code": code, "modules": bad, "network": calls}))
"""


def test_the_recorder_imports_no_trading_module_and_makes_no_network_call():
    """새 파이썬에서 소켓을 막아 놓고 돌린다: 연결을 시도하면 기록되고 실패한다."""
    with workdir() as d:
        snap, out = make_snapshot(d / "snap"), d / "out"
        for extra in ([], ["--dry-run"], ["--snapshot", str(d / "none.parquet")]):
            args = ["--snapshot", str(snap), "--out", str(out), "--max-age-days", "0", *extra]
            p = subprocess.run([sys.executable, "-c", PROBE, str(ROOT / "scripts"), *args], capture_output=True, text=True,
                               encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL, timeout=300,
                               env={**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"})
            line = next((ln for ln in p.stdout.splitlines() if ln.startswith("PROBE ")), None)
            assert p.returncode == 0 and line, (p.returncode, p.stdout[-400:], p.stderr[-800:])
            got = json.loads(line[6:])
            assert got == {"code": 0, "modules": [], "network": []}, got
        assert (out / f"{D1}.json").exists()
        # 명령으로 돌려도 종료 코드 0
        p = subprocess.run([sys.executable, str(ROOT / "scripts" / "paper_arms.py"), "--snapshot", str(d / "none.parquet"),
                            "--out", str(out)], capture_output=True, stdin=subprocess.DEVNULL, timeout=300)
        assert p.returncode == 0 and b"nothing recorded" in p.stdout


def test_operating_source_is_off_by_default_and_reads_only_the_published_snapshot():
    """--operating-source 를 줄 때만 운영 스크립트와 같은 주소에서 스냅샷 세 파일을 읽는다. 여기서는 가짜 전송으로 확인한다."""
    import requests

    with workdir() as d:
        snap, out = make_snapshot(d / "snap"), d / "out"
        asked, real_get = [], requests.get
        saved = (socket.socket.connect, socket.create_connection, socket.getaddrinfo)

        class Answer:
            def __init__(self, content):
                self.content = content

            def raise_for_status(self):
                pass

        def fake_get(url, timeout=None, **k):
            asked.append(url)
            return Answer((snap.parent / url.rsplit("/", 1)[1]).read_bytes())

        def blocked(*a, **k):
            raise AssertionError("실제 네트워크 연결을 시도했습니다")

        requests.get = fake_get
        socket.socket.connect = socket.create_connection = socket.getaddrinfo = blocked
        try:
            code, said = run_main("--snapshot", snap, "--out", out)               # 기본: 주소를 읽지 않는다
            assert code == 0 and asked == [] and load(out, D1)["snapshot"]["source"] == "local"
            code, said = run_main("--operating-source", "--out", d / "remote")
        finally:
            requests.get = real_get
            socket.socket.connect, socket.create_connection, socket.getaddrinfo = saved
        url = rec.twl.DEFAULT_SNAPSHOT
        assert code == 0 and f"recorded {D1}" in said, said
        assert sorted(asked) == sorted([url, url.rsplit("/", 1)[0] + "/" + snapshot.FUND_NAME, url.rsplit("/", 1)[0] + "/" + snapshot.VAL_NAME])
        a, b = load(out, D1), load(d / "remote", D1)
        assert b["snapshot"]["source"] == "operating" and a["markets"] == b["markets"]


def test_record_folder_is_the_private_one_next_to_the_repository():
    with workdir() as d:
        real = PA.ROOT
        PA.ROOT = d / "stock-screener"
        try:
            assert PA.default_out() == d / "stock-screener" / "data" / "trading" / "paper_arms"     # 비공개 폴더가 없을 때(.gitignore)
            (d / "stock-investing" / "data").mkdir(parents=True)
            assert PA.default_out() == d / "stock-investing" / "data" / "paper_arms"
        finally:
            PA.ROOT = real
    ignored = (ROOT / ".gitignore").read_text(encoding="utf-8")
    assert "data/trading/" in ignored


def test_daily_job_calls_the_recorder_as_an_extra_not_a_step():
    """밤 점검(daily.ps1): 모든 단계 뒤·바깥 신호 앞에서 부르고, 종료 코드를 단계 결과에 넣지 않는다. 개인 저장소 커밋보다 앞이다."""
    ps = (ROOT / "scripts" / "daily.ps1").read_text(encoding="utf-8")
    call = ps.index("& $py $pa")
    assert ps.index('"monitor.py"') < call < ps.index("$hc $how --note") < ps.index("git -C $inv add -A")
    block = ps[ps.index('$pa = Join-Path $PSScriptRoot "paper_arms.py"'):ps.index("# Every step has returned")]
    assert "if (Test-Path $pa)" in block and "try {" in block and "catch" in block
    assert "$codes[" not in block and "$fail" not in block.replace("$codes/$fail", "") and "--telegram" not in block
    assert all(ord(ch) < 128 for ch in block), "daily.ps1 에 더한 줄은 ASCII여야 한다(BOM 없는 파일)"


# --------------------------------------------------------------------------- 채점
def _bars(ticker: str, start: str, rows) -> pd.DataFrame:
    days = pd.bdate_range(start=start, periods=len(rows))
    return pd.DataFrame([{"ticker": ticker, "date": d, "open": o, "high": h, "low": lo, "close": c}
                         for d, (o, h, lo, c) in zip(days, rows)])


def _entry(ticker: str, rank: int, ok: bool = True, close: float = 100.0, atr: float = 4.0) -> dict:
    return {"rank": rank, "ticker": ticker, "name": ticker, "close": close, "close_date": D1, "atr": atr,
            "gates": {"pass": ok}}


def test_evaluator_replays_each_arm_on_later_prices():
    import paper_arms_eval as E

    op = [_entry("AAA", 1), _entry("BBB", 2), _entry("CCC", 3, ok=False), _entry("DDD", 4), _entry("EEE", 5)]
    record = {"kind": "paper_arms", "date": D1, "ranking": {"stop_mult": 2.5},
              "markets": {"KR": {"price_date": D1, "operating": op, "value": [_entry("BBB", 1), _entry("FFF", 2)]}}}
    flat = (100, 101, 99, 100)
    prices = pd.concat([
        _bars("AAA", D1, [flat, (100, 111, 100, 110), (110, 121, 110, 120)]),            # 신호일 다음 봉 시가 100에 사서 120
        _bars("BBB", D1, [flat, (100, 100, 88, 89), (85, 86, 80, 82), (82, 95, 82, 95)]),  # 종가 89 ≤ 손절가 90 → 다음 봉 시가 85
        _bars("CCC", D1, [flat, (100, 130, 100, 130)]),                                   # 게이트 탈락 — 어느 팔에도 없다
        _bars("DDD", D1, [(50, 50, 50, 50), (50, 56, 50, 55)]),                           # 기록 뒤 2:1 분할: 기록 종가 100, 시세 50
        _bars("FFF", D1, [flat]),                                                         # 신호일 뒤 봉이 아직 없다
    ])
    with workdir() as d:
        (d / "rec").mkdir()
        (d / "rec" / f"{D1}.json").write_text(json.dumps(record), encoding="utf-8")
        prices.to_parquet(d / "px.parquet", index=False)
        px = E.load_prices(d / "px.parquet")
        res = {g["arm"]: g for g in E.evaluate(E.load_records(d / "rec"), px, cost=0.0)}
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            assert E.main(["--records", str(d / "rec"), "--prices", str(d / "px.parquet"), "--csv", str(d / "pos.csv")]) == 0
        assert len(pd.read_csv(d / "pos.csv")) == sum(len(g["rows"]) for g in res.values())
    assert set(res) == {"OP", "A", "B", "C"} and all(g["signal_day"] == D1 for g in res.values())
    rows = {r["ticker"]: r for r in res["OP"]["rows"]}
    assert list(rows) == ["AAA", "BBB", "DDD", "EEE"]                                    # 게이트 탈락(CCC)은 빠진다
    a, b, dd, e = rows["AAA"], rows["BBB"], rows["DDD"], rows["EEE"]
    assert (a["status"], a["entry"], a["bars"]) == ("보유 중", 100.0, 2) and abs(a["ret"] - 0.20) < 1e-12 and abs(a["r"] - 2.0) < 1e-12
    assert abs(a["weight"] - 0.10) < 1e-12                                               # 위험 1% ÷ 손절 거리 10%
    assert (b["status"], b["bars"]) == ("손절", 2) and abs(b["ret"] + 0.15) < 1e-12 and abs(b["r"] + 1.5) < 1e-12
    assert dd["note"].startswith("기준 바뀜") and abs(dd["ret"] - 0.10) < 1e-12 and abs(dd["r"] - 1.0) < 1e-12     # ATR 4 → 2, R = 5
    assert e["status"] == "시세 없음" and e["ret"] is None
    t = res["OP"]["total"]
    assert (t["picked"], t["priced"], t["stopped"]) == (4, 3, 1) and abs(t["mean_ret"] - 0.05) < 1e-12
    assert abs(t["contribution"] - 0.10 * (0.20 - 0.15 + 0.10)) < 1e-12
    # B: 손절이 없어 BBB를 끝까지 들고 간다(95), 종목당 3%
    b2 = {r["ticker"]: r for r in res["B"]["rows"]}["BBB"]
    assert b2["status"] == "보유 중" and abs(b2["ret"] + 0.05) < 1e-12 and b2["weight"] == 0.03 and abs(b2["r"] + 0.5) < 1e-12
    # C: 같은 출구, 위험 0.5% → 비중이 절반
    c = {r["ticker"]: r for r in res["C"]["rows"]}
    assert abs(c["AAA"]["weight"] - 0.05) < 1e-12 and c["BBB"]["status"] == "손절" and c["AAA"]["ret"] == a["ret"]
    # A: 가치 포함 순위의 목록을 같은 출구로
    va = res["A"]["rows"]
    assert [r["ticker"] for r in va] == ["BBB", "FFF"] and va[1]["status"] == "아직 봉 없음" and va[0]["ret"] == b["ret"]
    text = out.getvalue()
    assert "운영 상위 15" in text and "손절 없음" in text and "계좌 제약" in text and "진입 신호일 다음 봉" in text
    assert all(g["entry_from"] is None for g in res.values())          # 기록 시각이 없는 기록: 신호일 다음 봉
    # 기록한 시각 뒤에 처음 열리는 장에서 산다. 1/5 21:00(한국 시각)에 기록했다면 한국은 1/6 시가, 미국은 1/5 시가다
    record["recorded_at_utc"] = "2027-01-05T12:00:00+00:00"
    record["markets"]["US"] = {"price_date": D1, "operating": [_entry("AAA", 1)]}
    late = {(g["market"], g["arm"]): g for g in E.evaluate([record], px, cost=0.0)}
    kr, us = late[("KR", "OP")], late[("US", "OP")]
    assert (kr["entry_from"], us["entry_from"]) == ("2027-01-06", "2027-01-05")
    a2 = kr["rows"][0]
    assert (a2["ticker"], a2["entry_date"], a2["entry"], a2["bars"]) == ("AAA", "2027-01-06", 110.0, 1)
    assert abs(a2["ret"] - (120 / 110 - 1)) < 1e-12 and kr["rows"][2]["status"] == "아직 봉 없음"      # DDD의 봉은 1/5까지뿐
    assert (us["rows"][0]["entry_date"], us["rows"][0]["entry"]) == ("2027-01-05", 100.0)
    old = {(g["market"], g["arm"]): g for g in E.evaluate([record], px, cost=0.0, entry="next-bar")}
    assert old[("KR", "OP")]["entry_from"] is None and old[("KR", "OP")]["rows"][0]["entry_date"] == "2027-01-05"


def test_evaluator_reads_what_the_recorder_writes():
    """기록기의 파일을 그대로 넣는다: 뒤의 시세가 없으면 전부 '아직 봉 없음'이고, 하루치를 더하면 포지션이 생긴다."""
    import paper_arms_eval as E

    with workdir() as d:
        snap, out = make_snapshot(d / "snap"), d / "out"
        run_main("--snapshot", snap, "--out", out)
        records = E.load_records(out)
        assert E.entry_floor(records[0], "KR") is not None                       # 기록기가 적은 시각을 읽는다
        res = E.evaluate(records, E.load_prices(snap), entry="next-bar")         # next-bar: 이 시험이 오늘 날짜에 기대지 않게
        assert {(g["market"], g["arm"]) for g in res} == {("KR", "OP"), ("KR", "A"), ("KR", "B"), ("KR", "C"), ("US", "OP"), ("US", "B"), ("US", "C")}
        assert all(r["status"] == "아직 봉 없음" for g in res for r in g["rows"])
        kr = {g["arm"]: [r["ticker"] for r in g["rows"]] for g in res if g["market"] == "KR"}
        assert len(kr["OP"]) == 7 and not {"K07", "K08", "K09"} & set(kr["OP"])      # 게이트 통과 7종목
        later = make_snapshot(d / "later", end=D2)
        res = E.evaluate(records, E.load_prices(later), entry="next-bar")
        live = [r for g in res for r in g["rows"]]
        assert live and all(r["status"] == "보유 중" and r["bars"] == 1 and r["entry_date"] == D2 for r in live)
        assert len(E.evaluate(records, E.load_prices(later), gated=False, entry="next-bar")[0]["rows"]) == 10


def run(ns: dict, title: str) -> None:
    tests = [(k, v) for k, v in ns.items() if k.startswith("test_") and callable(v)]
    bad = 0
    for name, fn in tests:
        try:
            fn()
        except Exception:  # noqa: BLE001
            bad += 1
            print(f"❌ {name}")
            traceback.print_exc()
    if bad:
        print(f"❌ {title}: {bad}/{len(tests)}건 실패")
        sys.exit(1)
    print(f"✅ {title} 통과 ({len(tests)})")


if __name__ == "__main__":
    run(globals(), "페이퍼 병행 기록")
