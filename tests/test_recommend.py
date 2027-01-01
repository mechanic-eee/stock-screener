"""Unit tests for the recommendation funnel (scripts/recommend.py) + paper-tag
tracking (scripts/track.py).

Guards the 2026-07-17 recommendation-design build:
  1. apply_gates ordering + reasons (결측 → ATR → 부도 이중확인 → 유동성).
  2. The Altman/Piotroski double-confirm is an AND (either alone must pass).
  3. track.py separates paper cohorts from real-money cohorts ([페이퍼] label).

Pure functions + temp files — no network, no snapshot. Invoke directly:
  python tests/test_recommend.py
"""
from __future__ import annotations

import sys
import tempfile
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass


def _row(ticker="TST", market="US", atr=4.0, altman=3.0, pio=6.0,
         turnover=1_000_000.0, pos_value=10_000.0, missing=()):
    vals = {"fundamental": 80.0, "altman_z": altman, "piotroski": pio,
            "gross_profit": 0.3, "valuation": 70.0, "atr_risk": atr}
    for k in missing:
        vals.pop(k, None)
    return {"ticker": ticker, "market": market, "점수": 85.0, "하락률": 60.0,
            "_values": vals, "atr_pct": atr, "avg_turnover": turnover,
            "pos_value": pos_value}


def test_gates() -> None:
    from recommend import apply_gates

    ok = _row("OK")
    miss = _row("MISS", missing=("piotroski",))
    fat_atr = _row("FATATR", atr=9.5)
    zombie = _row("ZOMBIE", altman=0.5, pio=2.0)          # both bad -> drop
    half_bad = _row("HALFBAD", altman=0.5, pio=5.0)       # one bad -> keep
    illiq = _row("ILLIQ", turnover=100_000.0, pos_value=10_000.0)  # 10% > 3%

    kept, dropped = apply_gates([ok, miss, fat_atr, zombie, half_bad, illiq])
    kept_t = {r["ticker"] for r in kept}
    reasons = {r["ticker"]: why for r, why in dropped}

    assert kept_t == {"OK", "HALFBAD"}, kept_t
    assert "결측" in reasons["MISS"], reasons
    assert "ATR" in reasons["FATATR"], reasons
    assert "부도 이중확인" in reasons["ZOMBIE"], reasons
    assert "유동성" in reasons["ILLIQ"], reasons

    # no-turnover-data rows must not be dropped by the liquidity gate, but must
    # be MARKED unchecked (3-state — silent pass was the audit's fail-open find)
    nodata = _row("NODATA")
    nodata.pop("avg_turnover")
    kept2, dropped2 = apply_gates([nodata])
    assert kept2 and not dropped2, dropped2
    assert "미검증" in kept2[0].get("_liquidity", ""), kept2[0]
    print("  gates: ordering + reasons + AND-combo + unchecked-marking OK")


def test_paper_cohorts() -> None:
    import track

    md = "\n".join([
        "## 📌 포지션",
        "| 날짜 | 티커 | 액션 | 진입가 | 손절 | 수량 | 비중 | 논거 | 상태 | 청산 |",
        "|---|---|---|---|---|---|---|---|---|---|",
        "| 2026-07-17 | NVO | 매수 | 49.00 | 42.13 | 20 | 10% | x (점수 93) | 보유(페이퍼) | — |",
        "| 2026-07-17 | PGNY | 매수 | 31.00 | 24.05 | 14 | 9% | x (점수 90) | 보유 | — |",
    ])
    p = Path(tempfile.mkdtemp()) / "DECISIONS.md"
    p.write_text(md, encoding="utf-8")

    recs = track._records_from(p, "decision")
    by = {r["ticker"]: r for r in recs}
    assert by["NVO"]["paper"] is True and by["PGNY"]["paper"] is False, by
    # decide.py writes "(점수 93)" — the old _SCORE regex silently dropped it
    # (2026-07-19 audit: score-efficacy loop broken for every real position)
    assert by["NVO"]["score"] == 93.0 and by["PGNY"]["score"] == 90.0, by

    valid = [{**r, "ret": 5.0, "days": 1} for r in recs]
    lines = track._cohort_summary(valid)
    assert len(lines) == 2, lines                       # same date, split by paper
    assert sum("[페이퍼]" in ln for ln in lines) == 1, lines
    print("  paper: record flag + cohort split + decide-format score OK")


def test_tranche_merge() -> None:
    """2nd tranche must merge (weighted avg), not overwrite tranche 1 (audit 중-9)."""
    import track

    md = "\n".join([
        "## 📌 포지션",
        "| 날짜 | 티커 | 액션 | 진입가 | 손절 | 수량 | 비중 | 논거 | 상태 | 청산 |",
        "|---|---|---|---|---|---|---|---|---|---|",
        "| 2026-07-18 | NVO | 매수 | 49.00 | 42.13 | 20 | 10% | x (점수 93) | 보유(페이퍼) | — |",
        "| 2026-08-10 | NVO | 추가매수 | 51.00 | 44.00 | 10 | 5% | 2차 (점수 91) | 보유(페이퍼) | — |",
        "| 2026-07-18 | TROX | 매수 | 7.55 | 6.00 | 100 | 8% | x (점수 80) | 청산 | 6.10 (-19.2%) |",
    ])
    p = Path(tempfile.mkdtemp()) / "DECISIONS.md"
    p.write_text(md, encoding="utf-8")

    from collections import defaultdict
    by = defaultdict(list)
    for r in track._records_from(p, "decision"):
        by[r["ticker"]].append(r)

    merged = track._merge_tranches([r for r in by["NVO"] if "보유" in r["status"]])
    assert abs(merged["ref_price"] - (49.00 * 20 + 51.00 * 10) / 30) < 1e-9, merged
    assert merged["shares"] == 30 and merged["stop"] == 44.00, merged
    assert merged["date"].isoformat() == "2026-07-18", merged   # holding starts at tranche 1
    assert merged["source"].endswith("×2"), merged
    assert len(by["TROX"]) == 1 and "청산" in by["TROX"][0]["status"]
    print("  tranche merge: weighted avg + latest stop + first date OK")


def test_seed_cohort_survives_decision() -> None:
    """실계좌 결정이 '다른 코호트'의 워치리스트 시드 행을 지우면 안 된다.

    NVO 2026-07-20 실매수가 6/25 시드 코호트를 10→9로 줄였던 회귀
    (같은 사이클 시드(시드일==결정일)만 결정이 대체 — 페이퍼 픽 이중집계 방지는 유지)."""
    import track

    tmp = Path(tempfile.mkdtemp())
    wl = tmp / "WATCHLIST.md"
    dc = tmp / "DECISIONS.md"
    wl.write_text("\n".join([
        "| 종목 (티커) | 논거 | 진입 | 손절선 | 촉매 | 상태 | 갱신일 |",
        "|---|---|---|---|---|---|---|",
        "| Novo (NVO) | 스크리너 93점 시드 | 현재가 $45.88 부근 | $42.13 | 실적 | 보유 | 2026-06-25 |",
        "| Amplus (259630) | 스크리너 85점 | 9,720원 | 7,923원 | 실적 | 보유(페이퍼) | 2026-07-18 |",
    ]), encoding="utf-8")
    dc.write_text("\n".join([
        "## 📌 포지션",
        "| 날짜 | 티커 | 액션 | 진입가 | 손절 | 수량 | 비중 | 논거 | 상태 | 청산 |",
        "|---|---|---|---|---|---|---|---|---|---|",
        "| 2026-07-20 | NVO | 매수 | 50.32 | 47.06 | 29 | 15% | 실계좌 (점수 93) | 보유 | — |",
        "| 2026-07-18 | 259630 | 매수 | 9720 | 7923 | 55 | 5% | 페이퍼 (점수 85) | 보유(페이퍼) | — |",
    ]), encoding="utf-8")

    # 대조군 표는 격리한다: _collect는 모듈 전역 track.CONTROL(실제 저널)을 읽는데,
    # 실저널에 NVO 대조군 행(2026-09-24)이 생긴 뒤로 이 테스트가 로컬에서만 깨졌다
    # (CI에는 저널이 없어 통과 — 테스트가 운영 데이터에 의존하던 격리 누락).
    orig_control = track.CONTROL
    track.CONTROL = tmp / "no-control.md"
    try:
        items = track._collect(wl, dc)
    finally:
        track.CONTROL = orig_control
    nvo = [r for r in items if r["ticker"] == "NVO"]
    amp = [r for r in items if r["ticker"] == "259630"]
    # NVO: 6/25 시드(watchlist)와 7/20 실포지션(decision) 둘 다 살아야 한다
    assert len(nvo) == 2 and {r["source"] for r in nvo} == {"watchlist", "decision"}, nvo
    seed = next(r for r in nvo if r["source"] == "watchlist")
    assert seed["date"].isoformat() == "2026-06-25" and seed["ref_price"] == 45.88, seed
    # 같은 사이클(시드일==결정일) 페이퍼 픽은 여전히 결정 행 하나로 대체(이중집계 방지)
    assert len(amp) == 1 and amp[0]["source"] == "decision", amp
    print("  seed-cohort: older seed survives real decision, same-cycle dedup kept OK")


def test_review_verdict() -> None:
    """규율 대시보드 _verdict: 규칙별 태그/플래그 (타이밍 신호 없음, 규칙만)."""
    import datetime as dt

    import review
    today = dt.date(2026, 7, 22)

    def V(h, price, rank=None, distress=None, edgar=None):
        return review._verdict(h, price, rank, distress, edgar, today)

    # 손절 이탈 → 🔴
    r = V({"market": "US", "cost": 50.0, "stop": 47.0}, 46.0)
    assert r["tag"].startswith("🔴") and any("손절이탈" in f for f in r["flags"]), r

    # 손절선 미설정 → 🟠 (규율 갭)
    r = V({"market": "US", "cost": 50.0, "stop": None}, 60.0)
    assert r["tag"].startswith("🟠") and any("손절선 미설정" in f for f in r["flags"]), r

    # 손절 근접 → 🟠
    r = V({"market": "US", "cost": 50.0, "stop": 47.0}, 49.0)
    assert r["tag"].startswith("🟠") and any("손절근접" in f for f in r["flags"]), r

    # 위험공시 → 🔴 (손절 여유 충분해도)
    r = V({"market": "KR", "cost": 100.0, "stop": 50.0}, 90.0, distress=["감사의견 비적정"])
    assert r["tag"].startswith("🔴") and any("감사의견" in f for f in r["flags"]), r

    # 랭킹 하위 50% 강등 → 🟠
    r = V({"market": "US", "cost": 50.0, "stop": 40.0}, 60.0, rank=(400, 600, 70))
    assert r["tag"].startswith("🟠") and any("하위 50%" in f for f in r["flags"]), r

    # 깊은 손실 → 🟠 재평가 (청산 아님)
    r = V({"market": "KR", "cost": 100.0, "stop": 40.0}, 55.0)  # -45%
    assert r["tag"].startswith("🟠") and any("재평가" in f for f in r["flags"]), r

    # 계획된 추가 도래 → adds에 🔵, 태그는 유지(추가는 별개 축)
    r = V({"market": "US", "cost": 50.0, "stop": 45.0,
           "planned_add": {"date": "2026-07-25", "note": "2차 트랜치"}}, 52.0)
    assert r["tag"].startswith("🟢") and any("계획된 추가" in a for a in r["adds"]), r

    # 깨끗 → 🟢
    r = V({"market": "US", "cost": 50.0, "stop": 45.0}, 52.0)
    assert r["tag"].startswith("🟢") and not r["flags"], r

    # 가격 없음 → ⚪
    r = V({"market": "US", "cost": 50.0, "stop": 45.0}, None)
    assert r["tag"].startswith("⚪"), r

    # EDGAR 🔴 신규공시 → 🔴 청산검토 (손절 여유 충분해도)
    r = V({"market": "US", "cost": 50.0, "stop": 40.0}, 60.0, edgar=[("🔴", "424B5", dt.date(2026, 7, 20))])
    assert r["tag"].startswith("🔴") and any("424B5" in f for f in r["flags"]), r
    # EDGAR 🟠 8-K → 🟠
    r = V({"market": "US", "cost": 50.0, "stop": 40.0}, 60.0, edgar=[("🟠", "8-K", dt.date(2026, 7, 20))])
    assert r["tag"].startswith("🟠") and any("8-K" in f for f in r["flags"]), r
    # EDGAR 빈 리스트(점검했으나 신규 없음) → EDGAR 플래그 없음
    r = V({"market": "US", "cost": 50.0, "stop": 45.0}, 52.0, edgar=[])
    assert r["tag"].startswith("🟢") and not any("EDGAR" in f for f in r["flags"]), r

    # stop=0 → 미설정으로 정규화(🟠 손절선 미설정), price<=0 오판 없음
    r = V({"market": "US", "cost": 50.0, "stop": 0}, 60.0)
    assert r["tag"].startswith("🟠") and any("손절선 미설정" in f for f in r["flags"]), r

    # 랭킹 유니버스 밖(None) → 강등 아님 (ETF 오탐 방지)
    r = V({"market": "US", "cost": 50.0, "stop": 45.0}, 52.0, rank=(None, 600, None))
    assert r["tag"].startswith("🟢") and not any("강등" in f for f in r["flags"]), r
    # 랭킹 상위권 → 강등 아님
    r = V({"market": "US", "cost": 50.0, "stop": 45.0}, 52.0, rank=(10, 600, 90))
    assert r["tag"].startswith("🟢"), r

    # 계획된 추가: 창밖(D+20) → adds 없음
    r = V({"market": "US", "cost": 50, "stop": 45, "planned_add": {"date": "2026-08-11", "note": "x"}}, 52.0)
    assert not r["adds"], r
    # 계획된 추가: '지남'(D-2)
    r = V({"market": "US", "cost": 50, "stop": 45, "planned_add": {"date": "2026-07-20", "note": "x"}}, 52.0)
    assert any("지남" in a for a in r["adds"]), r
    # 잘못된 날짜 형식 → 크래시 없이 ⚠️ 플래그로 표면화
    r = V({"market": "US", "cost": 50, "stop": 45, "planned_add": {"date": "2026.08.10", "note": "x"}}, 52.0)
    assert any("planned_add 날짜 형식 오류" in f for f in r["flags"]), r
    # planned_add가 객체 아닌 문자열 → 크래시 없이 무시
    r = V({"market": "US", "cost": 50, "stop": 45, "planned_add": "2026-08-10"}, 52.0)
    assert r["tag"].startswith("🟢") and not r["adds"], r
    # ★ 물타기 방지: 🔴(손절이탈) 있으면 계획된 추가 억제 → adds 없음, soft에 '보류'
    r = V({"market": "US", "cost": 50, "stop": 45, "planned_add": {"date": "2026-07-25", "note": "2차"}}, 44.0)
    assert r["tag"].startswith("🔴") and not r["adds"] and any("보류" in s for s in r["soft"]), r

    print("  review verdict: stop0/edgar/rank-none/rank-top/add-window/add-suppress-on-red/malformed OK")


def test_review_watch_verdict() -> None:
    """워치(재진입 트리거·재상정일): 상방/하방/날짜/오류 전 분기."""
    import datetime as dt

    import review
    today = dt.date(2026, 8, 8)
    W = review._watch_verdict

    # price_above: 도달/미달/가격없음
    assert W({"ticker": "NVO", "type": "price_above", "level": 47.06, "note": "재진입"}, 47.10, today)
    assert W({"ticker": "NVO", "type": "price_above", "level": 47.06}, 46.99, today) is None
    assert W({"ticker": "NVO", "type": "price_above", "level": 47.06}, None, today) is None
    # price_below 도달
    assert W({"ticker": "X", "type": "price_below", "level": 10.0}, 9.5, today)
    # date: D-DAY / D+n / 미도래 / 형식오류
    assert "D-DAY" in W({"ticker": "215200", "type": "date", "date": "2026-08-08", "note": "실적"}, None, today)
    assert "D+2" in W({"ticker": "215200", "type": "date", "date": "2026-08-06", "note": "실적"}, None, today)
    assert W({"ticker": "010780", "type": "date", "date": "2026-08-18"}, None, today) is None
    assert "형식 오류" in W({"ticker": "X", "type": "date", "date": "8/18"}, None, today)
    # 미상 type → 표면화
    assert "미상" in W({"ticker": "X", "type": "pricebelow"}, 1.0, today)
    # level 결측/비숫자 → 블라인드 방지 표면화 (감사 F8)
    assert "미설정" in W({"ticker": "X", "type": "price_above"}, 50.0, today)
    assert "형식 오류" in W({"ticker": "X", "type": "price_above", "level": "사만칠천"}, 50.0, today)
    # 문자열이라도 숫자로 강제 가능하면 정상 판정
    assert W({"ticker": "X", "type": "price_above", "level": "47.06"}, 47.10, today)
    # dict 아닌 항목 → 크래시 없이 표면화 (감사 F2)
    assert "형식 오류" in W("NVO>47", None, today)
    print("  watch verdict: above/below/date/dday/malformed/level-guard OK")


def test_track_exit_price_freeze() -> None:
    """청산 행은 청산가에 동결 — 현재가 재계산으로 기록과 어긋나던 버그(8/7 관찰) 회귀가드."""
    import track

    md = "\n".join([
        "## 📌 포지션",
        "| 날짜 | 티커 | 액션 | 진입가 | 손절 | 수량 | 비중 | 논거 | 상태 | 청산가/수익률 |",
        "|---|---|---|---|---|---|---|---|---|---|",
        "| 2026-07-20 | NVO | 매수 | 50.28 | 47.06 | 31 | 16% | x (점수 93) | 청산 | 45.22 (-10.1%) |",
        "| 2026-08-07 | MNSO | 매수 | 12.29 | 11.39 | 111 | 14% | y (점수 84) | 보유(페이퍼) | — |",
    ])
    p = Path(tempfile.mkdtemp()) / "DECISIONS.md"
    p.write_text(md, encoding="utf-8")
    by = {r["ticker"]: r for r in track._records_from(p, "decision")}
    assert by["NVO"]["exit_price"] == 45.22, by["NVO"]     # 청산가 파싱("45.22 (-10.1%)" → 45.22)
    assert by["MNSO"]["exit_price"] is None, by["MNSO"]    # 열린 포지션은 동결 없음

    # 전액손실 청산 "0 (-100%)" → exit_price 0.0 (falsy지만 유효한 동결값 — 감사 F3)
    md0 = md.replace("| 청산 | 45.22 (-10.1%) |", "| 청산 | 0 (-100%) |")
    p0 = Path(tempfile.mkdtemp()) / "DECISIONS.md"
    p0.write_text(md0, encoding="utf-8")
    by0 = {r["ticker"]: r for r in track._records_from(p0, "decision")}
    assert by0["NVO"]["exit_price"] == 0.0, by0["NVO"]
    print("  exit-price freeze: closed row parses exit(+zero), open row None OK")


def test_ledger_summary() -> None:
    """실현손익 원장: 통산·연도필터·KR 분리·공제 경계 양쪽."""
    import ledger

    trades = [
        {"date": "2026-07-21", "ticker": "A", "market": "US", "qty": 10, "buy": 10.0, "sell": 15.0},   # +50
        {"date": "2026-08-01", "ticker": "B", "market": "US", "qty": 10, "buy": 20.0, "sell": 15.0},   # -50
        # 작년 — 제외. 귀속은 결제일 기준이라 12/31 체결은 올해로 넘어온다(tests/test_tax.py) → 연말에서 먼 날짜로 둔다
        {"date": "2025-12-01", "ticker": "C", "market": "US", "qty": 100, "buy": 1.0, "sell": 9.0},
        {"date": "2026-08-05", "ticker": "440110", "market": "KR", "qty": 10, "buy": 1000, "sell": 2000},  # KR +1만원
    ]
    s = ledger._summary(trades, fx=1000.0, year=2026)
    assert len(s["rows"]) == 3, s["rows"]                      # 2025 거래 제외
    assert abs(s["us_total_usd"] - 0.0) < 1e-9, s              # +50-50 통산 0
    assert s["kr_total_krw"] == 10000, s                       # KR은 분리(비과세)
    assert s["taxable_krw"] == 0 and s["est_tax_krw"] == 0, s
    assert s["exemption_left_krw"] == ledger.EXEMPTION_KRW, s  # 통산 0이면 공제 전액 여유

    # 공제 초과 케이스: +$3,000 × 1000원 = 300만 → 과세표준 50만 → 세 11만
    s2 = ledger._summary([{"date": "2026-01-01", "ticker": "D", "market": "US",
                           "qty": 100, "buy": 10.0, "sell": 40.0}], fx=1000.0, year=2026)
    assert s2["taxable_krw"] == 500_000 and abs(s2["est_tax_krw"] - 110_000) < 1e-6, s2
    assert s2["exemption_left_krw"] < 0, s2
    print("  ledger: netting/year-filter/KR-split/exemption-both-sides OK")


def test_review_theme_concentration() -> None:
    import review

    rows = [
        {"h": {"theme": "NAND"}, "value_usd": 60},
        {"h": {"theme": "leverage"}, "value_usd": 30},
        {"h": {"theme": "pharma"}, "value_usd": 10},
        {"h": {"theme": "NAND"}, "value_usd": None},   # 값 없음 → 스킵
    ]
    themes = {"NAND": {"comfort_max_pct": 40, "label": "낸드"}, "leverage": {"comfort_max_pct": 15}}
    out = review._theme_concentration(rows, themes)
    assert out[0][0] is True and "낸드: 60%" in out[0][1] and "초과" in out[0][1], out  # 내림차순·초과
    labels = [line for _, line in out]
    assert any("leverage: 30%" in l and "초과" in l for l in labels), out
    assert any("pharma: 10%" in l and "초과" not in l for l in labels), out  # cap 없으면 초과 아님
    assert review._theme_concentration([{"h": {"theme": "x"}, "value_usd": None}], {}) == []  # tot 0 → []
    # 테마가 비어 있는 보유(증권사에서 가져오면 theme이 null) — 예전에는 "None: 42%"로 찍혔다.
    out = review._theme_concentration(
        [{"h": {"theme": None}, "value_usd": 30}, {"h": {}, "value_usd": 10}, {"h": {"theme": " "}, "value_usd": 2},
         {"h": {"theme": "NAND"}, "value_usd": 58}], themes)
    labels = [line for _, line in out]
    assert not any("None" in l for l in labels), labels
    assert labels == ["낸드: 58% ⚠️ 초과(한도 40%)", "테마 미지정: 42%"], labels   # null·없음·빈칸이 한 묶음
    assert out[1][0] is False, out                                               # 미지정은 한도가 없다
    print("  review theme_concentration: pct/cap/skip-None/sort/empty/no-theme OK")


def test_review_rank_map() -> None:
    """_rank_map: 점수 키('점수')·유니버스 제외(ETF)·유니버스 밖 None·3-튜플 arity 고정."""
    import sys as _sys
    import types

    import review
    fake = types.ModuleType("recommend")
    fake.twl = types.SimpleNamespace(DEFAULT_SNAPSHOT="x")
    rows = [
        {"ticker": "AAA", "market": "US", "_security_type": "common", "점수": 90},
        {"ticker": "BBB", "market": "US", "_security_type": "common", "점수": 70},
        {"ticker": "ETF", "market": "US", "_security_type": "etf", "점수": 80},
    ]
    fake._load_rows = lambda *a, **k: (rows, {})
    old = _sys.modules.get("recommend")
    _sys.modules["recommend"] = fake
    try:
        m = review._rank_map([{"ticker": "AAA", "market": "US"}, {"ticker": "BBB", "market": "US"},
                              {"ticker": "ZZZ", "market": "US"}, {"ticker": "ETF", "market": "US"}])
    finally:
        if old is not None:
            _sys.modules["recommend"] = old
        else:
            _sys.modules.pop("recommend", None)
    assert m["AAA"] == (1, 2, 90), m       # rank1/2 (ETF 제외), 점수 키로 조회
    assert m["BBB"] == (2, 2, 70), m
    assert m["ZZZ"] == (None, 2, None), m  # 유니버스 밖
    assert m["ETF"] == (None, 2, None), m  # etf는 랭킹 리스트에서 제외
    print("  review rank_map: 점수-key + universe-exclusion + None + 3-tuple OK")


def test_score_regex_formats() -> None:
    import track

    cases = {"5년고가 대비 66% 낙폭, 스크리너 93점, ATR": 93.0,
             "EV캐즘 사이클 낙폭 (1차 트랜치) (점수 84.7)": 84.7,
             "레거시 표기 100점": 100.0}
    for text, want in cases.items():
        m = track._SCORE.search(text)
        assert m, text
        got = float(m.group(1) or m.group(2) or m.group(3))
        assert got == want, (text, got)
    print("  score regex: 3 formats OK")


def test_upcoming_events() -> None:
    """monitor event reminders: watchlist catalyst M/D + DECISIONS tranche/review."""
    import monitor
    import track

    # 날짜는 오늘 기준 상대값 — 고정 날짜(예전 "7/29")는 그날이 지나면 과거 이벤트로
    # 걸러져 테스트가 부패한다(2026-08-05 실제 발생: 파이프가 exit code까지 삼켜 red push).
    from datetime import date, timedelta
    today = date.today()
    wrote = (today - timedelta(days=2)).isoformat()          # 그 줄을 적은 날
    cat = today + timedelta(days=20)
    tr2 = today + timedelta(days=35)
    rev120 = (today + timedelta(days=120)).isoformat()
    # 다섯 달 전에 적었고 그 열흘 뒤였던 일정 — 이미 지났다. 예전에는 "30일 넘게 지났으면 내년"이라고
    # 읽어서 이듬해 일정으로 되살아났다(2026-12-30: 7/29 실적과 8/17 트랜치가 D-211·D-230으로 나옴).
    old_wrote = (today - timedelta(days=150)).isoformat()
    old_ev = today - timedelta(days=140)

    tmp = Path(tempfile.mkdtemp())
    wl = tmp / "WATCHLIST.md"
    wl.write_text("\n".join([
        "| 종목 (티커) | 한줄 논거 | 진입 | 손절선 | 촉매/이벤트 (날짜) | 상태 | 갱신일 |",
        "|---|---|---|---|---|---|---|",
        f"| Boston Scientific (BSX) | x | $43.04 | $39.16 | 2Q 실적 ({cat.month}/{cat.day} 확정) | 보유(페이퍼) | {wrote} |",
        f"| NerdWallet (NRDS) | x | $9.53 | — | 2Q 실적 ({cat.month}/{cat.day} 확정) | 제외 | {wrote} |",
        f"| Old Catalyst (OLDC) | x | $1.00 | $0.80 | 2Q 실적 ({old_ev.month}/{old_ev.day} 확정) | 보유(페이퍼) | {old_wrote} |",
    ]), encoding="utf-8")
    dc = tmp / "DECISIONS.md"
    dc.write_text("\n".join([
        # 지난 약속이 파일의 위쪽에 있다: 예전에는 처음 나온 한 군데만 읽어, 아래의 새 약속을 보지 못했다.
        f"| {old_wrote} | AAA | 추가매수 | 2차 트랜치(지연 집행 {old_ev.month}/{old_ev.day}) | 청산 |",
        f"- [{wrote}] 2차 트랜치 결정 {tr2.month}/{tr2.day}(월), 120d 리뷰 {rev120}.",
    ]), encoding="utf-8")

    old_wl, old_dc = track.WATCHLIST, track.DECISIONS
    track.WATCHLIST, track.DECISIONS = wl, dc
    try:
        events = monitor._upcoming_events({"BSX", "OLDC"})   # NRDS not held -> excluded
    finally:
        track.WATCHLIST, track.DECISIONS = old_wl, old_dc

    labels = [lbl for _, lbl in events]
    assert [ev for ev, lbl in events if "BSX" in lbl] == [cat], events
    assert not any("NRDS" in lbl for lbl in labels), events
    assert not any("OLDC" in lbl for lbl in labels), f"지난 일정이 다가오는 일정으로 나옴: {events}"
    assert [ev for ev, lbl in events if "2차 트랜치" in lbl] == [tr2], f"지난 트랜치가 남았거나 새 약속을 못 봄: {events}"
    assert any("120d 리뷰" in lbl for lbl in labels), events
    assert events == sorted(events, key=lambda e: e[0]), events

    # 연도 없는 M/D는 그 글을 적은 날의 해로 읽는다. 이듬해로 넘기는 것은 연말에 적은 연초 날짜뿐.
    md = monitor._md_date
    assert md(7, 29, date(2026, 7, 18)) == date(2026, 7, 29)      # 적은 뒤 열하루
    assert md(1, 15, date(2026, 12, 20)) == date(2027, 1, 15)     # 12월에 적은 1월
    assert md(7, 29, date(2026, 12, 30)) == date(2026, 7, 29)     # 적은 날을 모르면 오늘 기준 — 내년으로 넘기지 않는다
    assert md(6, 1, date(2026, 7, 18)) == date(2026, 6, 1)        # 적은 날보다 한 달 넘게 앞 = 지난 일
    assert md(7, 10, date(2026, 7, 18)) == date(2026, 7, 10)      # 며칠 앞 = 방금 지난 일
    assert md(2, 30, date(2026, 1, 5)) is None and md(13, 1, date(2026, 1, 5)) is None
    print("  events: held-only catalyst + tranche/review parse + past M/D stays past OK")


def test_edgar_filter() -> None:
    """EDGAR watch: severity map, seen-skip, lookback window (pure function)."""
    from datetime import date

    import monitor

    assert monitor._classify_filing("424B5") == "🔴"
    assert monitor._classify_filing("S-1/A") == "🔴"
    assert monitor._classify_filing("NT 10-Q") == "🔴"
    assert monitor._classify_filing("8-K") == "🟠"
    assert monitor._classify_filing("10-Q") is None
    assert monitor._classify_filing("4") is None

    forms = ["8-K", "424B5", "10-Q", "8-K", "S-1"]
    dates = ["2026-07-18", "2026-07-15", "2026-07-14", "2026-05-01", "2026-07-10"]
    accs = ["a1", "a2", "a3", "a4", "a5"]
    got = monitor._filter_new_filings(forms, dates, accs, seen={"a5"},
                                      today=date(2026, 7, 19))
    got_accs = [g[3] for g in got]
    assert got_accs == ["a1", "a2"], got       # 10-Q ignored, a4 out of window, a5 seen
    assert got[1][0] == "🔴" and got[0][0] == "🟠", got
    print("  edgar: severity + seen + lookback OK")


def test_weekly_cohort_lines() -> None:
    """Weekly report pulls cohort bullets from TRACKING.md."""
    import monitor
    import track

    tmp = Path(tempfile.mkdtemp())
    (tmp / "TRACKING.md").write_text("\n".join([
        "# TRACKING", "",
        "**코호트별** (시드일 기준):",
        "- 2026-06-25 (24d, 10종목): 평균 +2.9%, 승률 60% (vs KOSPI -23.6%)",
        "- 2026-07-18 [페이퍼] (1d, 5종목): 평균 +0.3%, 승률 60%",
        "", "| 표 |",
    ]), encoding="utf-8")
    old = track.INVESTING
    track.INVESTING = tmp
    try:
        lines = monitor._tracking_cohort_lines()
    finally:
        track.INVESTING = old
    assert len(lines) == 2 and "[페이퍼]" in lines[1], lines
    print("  weekly: TRACKING cohort bullets parse OK")


def test_biz_days_behind() -> None:
    from datetime import date

    from recommend import _biz_days_behind

    assert _biz_days_behind(date(2026, 7, 17), date(2026, 7, 18)) == 0   # Fri data, Sat run
    assert _biz_days_behind(date(2026, 7, 17), date(2026, 7, 20)) == 1   # Fri data, Mon run
    assert _biz_days_behind(date(2026, 7, 15), date(2026, 7, 17)) == 2   # the 7/16 incident shape
    assert _biz_days_behind(date(2026, 7, 17), date(2026, 7, 17)) == 0
    print("  biz-days-behind: boundary cases OK")


def test_fundamentals_period_calendar():
    """P0-1 (2026-09-05): KR report candidates follow the filing calendar, cache
    staleness knows the expected latest period, bundles carry their as-of period,
    and the KR 4-quarter-loss flag is inert in code (not just by row count)."""
    from screener import fundamentals as f

    # expected latest period by filing calendar (45d quarterly / 90d annual)
    assert f.expected_latest_period("KR", date(2026, 9, 5)) == date(2026, 6, 30)
    assert f.expected_latest_period("KR", date(2026, 8, 13)) == date(2026, 3, 31)   # 반기 due 8/14
    assert f.expected_latest_period("KR", date(2026, 8, 14)) == date(2026, 6, 30)
    assert f.expected_latest_period("US", date(2026, 4, 1)) == date(2025, 12, 31)   # 10-K 90d
    assert f.expected_latest_period("US", date(2026, 3, 30)) == date(2025, 9, 30)
    assert f._period_stale("2026-03-31", "KR", date(2026, 9, 5)) is True
    assert f._period_stale("2026-06-30", "KR", date(2026, 9, 5)) is False
    assert f._period_stale(None, "KR", date(2026, 9, 5)) is True

    # KR candidates: newest-first, current-year 반기 before last year's FY,
    # and a report whose period hasn't ended is never requested.
    c = f._kr_report_candidates(date(2026, 9, 5))
    assert c[0] == (2026, "11012") and (2026, "11014") not in c
    assert c.index((2026, "11012")) < c.index((2025, "11011"))
    c = f._kr_report_candidates(date(2026, 11, 20))
    assert c[0] == (2026, "11014")
    c = f._kr_report_candidates(date(2026, 2, 10))
    assert c[0] == (2025, "11011") and all(yr < 2026 for yr, _ in c)

    # bundle carries its as-of period; KR 4Q-loss inert, US fires
    rows = [{"period": p, "net_income": -1.0, "revenue": 10.0, "total_equity": 5.0}
            for p in ("2026-06-30", "2026-03-31", "2025-12-31", "2025-06-30")]
    kr = f._signals_from_rows(rows, "KR")
    us = f._signals_from_rows(rows, "US")
    assert kr.period == "2026-06-30" and us.period == "2026-06-30"
    assert kr.four_quarters_all_loss is False and us.four_quarters_all_loss is True
    print("  fundamentals period calendar: expected/stale/candidates/4Q-KR-inert OK")


def test_price_freshness_by_bar_date():
    """P0-2 (2026-09-05): a feed that keeps returning the pre-suspension bar must
    come back as price=None with a reason, judged against the market's last
    session (holiday-proof), and the ⚪ verdict must show that reason."""
    import pandas as pd
    import track
    from screener.data import prices as prices_mod

    calls = []
    fresh_bars = {}          # ticker -> extra bar returned only on a forced refetch
    def fake_get_prices(market, ticker, years=1, max_age_days=1.0, **kw):
        calls.append(max_age_days)
        if ticker == "EMPTY":
            return pd.DataFrame()
        forced = (max_age_days == 0.0) or (kw.get("use_cache") is False)
        if forced and ticker in fresh_bars:
            idx = pd.to_datetime(["2026-08-28", "2026-09-01", fresh_bars[ticker]])
            return pd.DataFrame({"close": [10.0, 11.0, 12.0]}, index=idx)
        idx = pd.to_datetime(["2026-08-28", "2026-09-01"])
        return pd.DataFrame({"close": [10.0, 11.0]}, index=idx)
    orig = prices_mod.get_prices
    prices_mod.get_prices = fake_get_prices
    try:
        # bar 9/1, market last session 9/4 -> 3 biz days behind -> stale (None + reason)
        px, bar, why = track._current_quote("US", "X", ref_date=date(2026, 9, 4))
        assert px is None and bar == date(2026, 9, 1) and "시세 정지 3영업일" in why
        # market last session 9/3 -> 2 biz days -> still acceptable
        px, _, why = track._current_quote("US", "X", ref_date=date(2026, 9, 3))
        assert px == 11.0 and why is None
        # market itself closed since 9/1 (long holiday) -> not stale
        assert track._current_quote("KR", "X", ref_date=date(2026, 9, 1))[0] == 11.0
        # empty frame -> explicit fetch failure
        assert track._current_quote("US", "EMPTY", ref_date=date(2026, 9, 4)) == (None, None, "가격조회 실패")
        # single cache max-age for every consumer (<1.0 so 08:10 never reuses yesterday)
        calls.clear()
        track._current_price("US", "X", )
        assert calls[0] == track.PRICE_MAX_AGE_DAYS < 1.0

        # 2026-09-09: a cached bar behind the market session triggers ONE forced
        # refetch before judging (12h cache served a 2-day-old close after the bell).
        calls.clear()
        fresh_bars["Y"] = "2026-09-04"
        px, bar, why = track._current_quote("US", "Y", ref_date=date(2026, 9, 4))
        assert px == 12.0 and bar == date(2026, 9, 4) and why is None, (px, bar, why)
        assert 0.0 in calls, calls          # the forced refetch happened
        # refetch that brings nothing newer -> still judged stale, no infinite retry
        calls.clear()
        px, bar, why = track._current_quote("US", "X", ref_date=date(2026, 9, 4))
        assert px is None and "시세 정지" in why and calls.count(0.0) == 1, calls
    finally:
        prices_mod.get_prices = orig

    assert track.biz_days_behind(date(2026, 9, 4), date(2026, 9, 7)) == 1   # Fri -> Mon
    assert track.biz_days_behind(date(2026, 9, 1), date(2026, 9, 1)) == 0

    import review
    h = {"ticker": "X", "market": "US", "shares": 1, "cost": 10.0, "stop": 9.0}
    v = review._verdict(h, None, None, None, None, date(2026, 9, 5), price_note="시세 정지 3영업일(마지막 봉 2026-09-01)")
    assert v["tag"].startswith("⚪") and "시세 정지 3영업일" in v["flags"][0]
    v = review._verdict(h, None, None, None, None, date(2026, 9, 5))
    assert "가격조회 실패" in v["flags"][0]
    print("  price freshness: bar-date vs market session / reason / single max-age OK")


def test_heartbeat_only_after_send():
    """P0-3 (2026-09-05): the heartbeat file exists only when Telegram accepted the
    message; a failed send leaves no heartbeat (so the watchdog alerts) and the
    run label marks off-hours executions as catch-up."""
    import datetime as dt
    import json
    import review

    tmp = Path(tempfile.mkdtemp()) / "hb.json"
    orig_path, orig_send = review._HEARTBEAT_PATH, review._send
    review._HEARTBEAT_PATH = tmp
    try:
        review._send = lambda text: False
        assert review._send_heartbeat("x") is False and not tmp.exists()
        review._send = lambda text: True
        assert review._send_heartbeat("x", kind="test") is True and tmp.exists()
        d = json.loads(tmp.read_text(encoding="utf-8"))
        assert d["date"] == dt.date.today().isoformat() and d["kind"] == "test"
    finally:
        review._HEARTBEAT_PATH, review._send = orig_path, orig_send

    lab = review._run_label(date(2026, 9, 7), dt.datetime(2026, 9, 7, 21, 5))
    assert lab == "2026-09-07 21:05"
    lab = review._run_label(date(2026, 9, 7), dt.datetime(2026, 9, 7, 13, 2))
    assert lab.endswith("catch-up")
    print("  heartbeat: written only after send / catch-up label OK")


def test_fund4_gate_shared_and_fundamental_unavailable():
    """P0-4 (2026-09-05): one FUND4 gate definition for recommend / daily alert /
    to_watchlist, gated only on selected keys; the fundamental filter reports
    value=None when unavailable or unscorable so the gate can see it."""
    import pandas as pd
    from screener import engine
    from screener.models import FundamentalsBundle, TickerData
    from screener.filters import fundamental as ff

    # helper: only selected FUND4 keys are required
    r = _row("A", missing=("piotroski",))
    assert engine.fund4_missing(r) == ["piotroski"]
    assert engine.fund4_missing(r, ["fundamental", "altman_z"]) == []
    kept, n = engine.drop_fund4_missing([_row("OK"), r], ["fundamental", "piotroski", "atr_risk"])
    assert [x["ticker"] for x in kept] == ["OK"] and n == 1
    kept, n = engine.drop_fund4_missing([_row("OK"), r], ["atr_risk"])   # no FUND4 selected -> no-op
    assert len(kept) == 2 and n == 0

    # recommend's gate now sees a missing `fundamental` (it never could before)
    from recommend import apply_gates
    kept, dropped = apply_gates([_row("NOFUND", missing=("fundamental",))])
    assert not kept and "fundamental" in dropped[0][1]

    # fundamental filter: unavailable bundle -> value None / available False
    px = pd.DataFrame({"open": [1.0], "high": [1.0], "low": [1.0], "close": [1.0], "volume": [1]},
                      index=pd.to_datetime(["2026-09-01"]))
    params = {"drop_lethal": True, "min_violations": 2, "rev_yoy_floor": -30.0, "max_d2e": 300.0}
    td = TickerData("X", "US", "x", px, fundamentals=FundamentalsBundle(available=False))
    out = ff._apply(td, params)
    assert out.value is None and out.available is False and out.passed
    # available but all three inputs None -> unscored (not neutral 50)
    td.fundamentals = FundamentalsBundle(available=True)
    out = ff._apply(td, params)
    assert out.value is None and out.available is False and out.passed
    # lethal with no P&L inputs is still excluded
    td.fundamentals = FundamentalsBundle(available=True, capital_impairment=True)
    assert ff._apply(td, params).passed is False
    # normal case unchanged
    td.fundamentals = FundamentalsBundle(available=True, revenue_yoy=0.1, op_margin=0.1, debt_to_equity=1.0)
    out = ff._apply(td, params)
    assert out.available and out.value is not None and out.passed
    print("  fund4 gate shared / fundamental unavailable=None OK")


def test_account_heat():
    """P1 (2026-09-06): portfolio heat = open risk / total assets in USD, no-stop
    holdings count fully, missing prices are skipped, block flag on cap/count."""
    import review

    def row(tkr, mk, price, sh, stop):
        return {"h": {"ticker": tkr, "market": mk, "shares": sh, "stop": stop}, "price": price}
    fx = 1460.0
    rows = [row("KRX", "KR", 50000.0, 150, 36500),   # (13,500×150)/1460 = $1,387 risk, $5,137 value
            row("BIGP", "US", 1700.0, 1, 1425.0),      # $275 risk
            row("NOSTOP", "US", 100.0, 10, None),      # no stop -> $1,000 risk (=value)
            row("NOPX", "US", None, 5, 50.0)]          # skipped
    st, line = review._account_heat(rows, fx, cash_krw=73000, cash_usd=4000.0)
    total = 50000 * 150 / fx + 1700 + 1000 + 73000 / fx + 4000
    risk = 13500 * 150 / fx + 275 + 1000
    assert abs(st["total_usd"] - round(total)) <= 1 and abs(st["open_risk_usd"] - round(risk)) <= 1
    assert abs(st["heat_pct"] - risk / total * 100) < 0.05
    assert st["n_positions"] == 3 and st["skipped"] == ["NOPX"]
    assert st["block_new"] is True and any("히트" in r for r in st["reasons"]) and "⛔" in line
    assert st["worst"]["ticker"] == "KRX"

    # a stop that was already crossed protects nothing -> full value, not zero (2026-12-22)
    st, _ = review._account_heat([row("B", "US", 40.0, 10, 60.0), row("C", "US", 50.0, 2, 50.0)], fx, cash_usd=500.0)
    assert st["open_risk_usd"] == 500 and abs(st["heat_pct"] - 50.0) < 0.05, st

    # small book -> no block; six positions -> block by count
    st, line = review._account_heat([row("A", "US", 100.0, 1, 95.0)], fx, cash_usd=10_000.0)
    assert st["block_new"] is False and "여력" in line
    six = [row(f"T{i}", "US", 100.0, 1, 99.0) for i in range(6)]
    st, _ = review._account_heat(six, fx, cash_usd=10_000.0)
    assert st["block_new"] is True and any("보유 6" in r for r in st["reasons"])
    # nothing priced -> no crash
    st, line = review._account_heat([row("Z", "US", None, 1, 1.0)], fx)
    assert st["heat_pct"] is None and "산출 불가" in line
    print("  account heat: open-risk/total, no-stop=full, skip, block flags OK")


def test_paper_auto_exit_and_close_position():
    """P1 (2026-09-06): breach/exit bar selection honours the stop's effective
    date and the next-close rule; close_position closes every tranche row,
    appends a trailer-tagged bullet and a jsonl record."""
    import monitor
    import decide

    bars = [(date(2026, 8, 25), 12.0), (date(2026, 8, 26), 11.5), (date(2026, 8, 27), 10.81),
            (date(2026, 8, 28), 10.33), (date(2026, 8, 31), 10.9)]
    assert monitor._breach_exit(bars, 11.39, since=date(2026, 8, 7)) == \
        (date(2026, 8, 27), 10.81, date(2026, 8, 28), 10.33)
    # breach on the last bar -> pending (no exit close yet)
    assert monitor._breach_exit(bars[:3], 11.39) == (date(2026, 8, 27), 10.81, None, None)
    # bars on/before the stop's effective date are ignored (raised stop must not re-read history)
    assert monitor._breach_exit(bars, 10.5) == (date(2026, 8, 28), 10.33, date(2026, 8, 31), 10.9)
    assert monitor._breach_exit(bars, 10.5, since=date(2026, 8, 28)) is None
    assert monitor._breach_exit(bars, 9.0) is None

    tmp = Path(tempfile.mkdtemp())
    dec = tmp / "DECISIONS.md"
    dec.write_text("\n".join([
        "# D", "", "## 📌 포지션 (보유·청산)", "",
        "| 날짜 | 티커 | 액션 | 진입가 | 손절 | 수량 | 비중% | 논거 (점수) | 상태 | 청산가/수익률 |",
        "|---|---|---|---|---|---|---|---|---|---|",
        "| _예) 2026-06-25_ | _005930_ | _매수_ | _58,400_ | _52,000_ | _17_ | _10%_ | _x_ | _보유_ | _—_ |",
        "| 2026-07-18 | 259630 | 매수 | 9,720 | 7,923 | 55 | 5% | a (점수 85) | 보유(페이퍼) | — |",
        "| 2026-08-17 | 259630 | 추가매수 | 10,170 | 8,727 | 51 | 7% | b (점수 85) | 보유(페이퍼) | — |",
        "| 2026-08-11 | DEMO | 매수 | 60.00 | 55.00 | 10 | 10% | c | 보유 | — |",
        "", "## 🗒 결정 로그 (관망·보류 포함, append-only, 최신 위)", "> note", "",
        "- [2026-09-05] older bullet", ""]), encoding="utf-8")
    jl = tmp / "decisions.jsonl"
    od, oj = decide.DECISIONS, decide.JSONL
    decide.DECISIONS, decide.JSONL = dec, jl
    try:
        res = decide.close_position("259630", 8500.0, note="[페이퍼 손절 자동집행] test",
                                    date_str="2026-09-04", src="auto-stop", code="손절")
        assert res and len(res["rows"]) == 2 and res["paper"] is True
        txt = dec.read_text(encoding="utf-8")
        assert txt.count("| 청산(페이퍼) |") == 2 and "| 보유 | — |" in txt      # both tranches closed, DEMO untouched
        assert "8,500 (-12.6%)" in txt and "8,500 (-16.4%)" in txt
        bl = [ln for ln in txt.splitlines() if ln.startswith("- [2026-09-04] 259630 청산(페이퍼)")]
        assert bl and "| verdict=청산 | src=auto-stop | px=8500 | code=손절" in bl[0]
        assert txt.index(bl[0]) < txt.index("- [2026-09-05] older bullet")   # 최신 위
        import json
        rec = json.loads(jl.read_text(encoding="utf-8").strip().splitlines()[-1])
        assert rec["ticker"] == "259630" and rec["verdict"] == "청산" and rec["rows"] == 2 and rec["paper"]
        assert decide.close_position("ZZZ", 1.0) is None
        # same ticker paper + real: only_paper=True closes the paper row only
        dec.write_text(dec.read_text(encoding="utf-8").replace(
            "| 2026-08-11 | DEMO | 매수 | 60.00 | 55.00 | 10 | 10% | c | 보유 | — |",
            "| 2026-08-17 | EXMP | 매수 | 20.10 | 18.00 | 50 | 10% | p | 보유(페이퍼) | — |\n"
            "| 2026-08-17 | EXMP | 매수 | 20.00 | 18.00 | 50 | 10% | r | 보유 | — |"), encoding="utf-8")
        res = decide.close_position("EXMP", 17.5, note="auto", date_str="2026-09-10", only_paper=True)
        assert res and len(res["rows"]) == 1 and res["paper"] is True
        t2 = dec.read_text(encoding="utf-8")
        assert "| r | 보유 | — |" in t2 and "| p | 청산(페이퍼) |" in t2
        assert decide._trailer("관망", "tip", 4.57, "ATR", "2026-12-10") == \
            " | verdict=관망 | src=tip | px=4.57 | code=ATR | recheck=2026-12-10"
        assert decide._trailer() == ""
    finally:
        decide.DECISIONS, decide.JSONL = od, oj
    print("  paper auto-exit: breach/exit bars, close all tranches, trailer+jsonl OK")


def test_control_cohort_and_verdict_summary():
    """P1 (2026-09-06): CONTROL.md rows parse as control episodes (never pooled
    with picks), and the verdict summary separates 채택 vs 대조군 by verdict/source."""
    import track

    tmp = Path(tempfile.mkdtemp())
    ctl = tmp / "CONTROL.md"
    ctl.write_text("\n".join([
        "# C", "", "## 📋 대조군", "",
        "| 결정 날짜 | 티커 | 판정 | 출처 | 당시 결정가 | 사유코드 | 재검토 | 상태 | 메모 |",
        "|---|---|---|---|---|---|---|---|---|",
        "| 2026-08-14 | GEVO | 관망 | tip | 1.40 | 소멸 | — | 대조군 | x |",
        "| 2026-07-18 | 260970 | 베토 | funnel | 12,340 | 고객집중 | — | 대조군 | y |",
        "| 2026-07-18 | OLD | 베토 | funnel | 5.00 | 딜 | — | 종료 | z |", ""]), encoding="utf-8")
    recs = track._records_from(ctl, "control")
    assert [r["ticker"] for r in recs] == ["GEVO", "260970", "OLD"]
    g = recs[0]
    assert g["control"] and g["verdict"] == "관망" and g["src"] == "tip" and g["ref_price"] == 1.4
    assert g["date"] == date(2026, 8, 14) and recs[1]["market"] == "KR" and recs[1]["ref_price"] == 12340

    # _collect skips 종료 rows and keeps control episodes apart from picks
    orig = track.CONTROL
    track.CONTROL = ctl
    try:
        items = track._collect(tmp / "nowl.md", tmp / "nodec.md")
    finally:
        track.CONTROL = orig
    assert sorted(r["ticker"] for r in items) == ["260970", "GEVO"]
    # paper + real rows of one ticker stay separate positions (never merged)
    dec2 = tmp / "D2.md"
    dec2.write_text("\n".join([
        "## 📌 포지션", "",
        "| 날짜 | 티커 | 액션 | 진입가 | 손절 | 수량 | 비중% | 논거 (점수) | 상태 | 청산가/수익률 |",
        "|---|---|---|---|---|---|---|---|---|---|",
        "| 2026-08-17 | EXMP | 매수 | 20.10 | 18.00 | 50 | 10% | p | 보유(페이퍼) | — |",
        "| 2026-08-17 | EXMP | 매수 | 20.00 | 18.00 | 50 | 10% | r | 보유 | — |", ""]), encoding="utf-8")
    track.CONTROL = tmp / "none.md"
    try:
        pos = track._collect(tmp / "nowl.md", dec2)
    finally:
        track.CONTROL = orig
    assert sorted((r["ticker"], bool(r.get("paper"))) for r in pos) == [("EXMP", False), ("EXMP", True)]

    valid = [
        {"date": date(2026, 7, 18), "paper": True, "control": False, "source": "decision", "ret": 8.0,
         "days": 50, "score": 85, "status": "보유(페이퍼)", "market": "KR"},
        {"date": date(2026, 7, 18), "paper": True, "control": False, "source": "decision", "ret": -2.0,
         "days": 50, "score": 84, "status": "보유(페이퍼)", "market": "US"},
        {"date": date(2026, 7, 18), "paper": False, "control": True, "source": "control", "ret": -20.0,
         "days": 50, "score": None, "status": "대조군", "market": "US", "verdict": "베토", "src": "funnel"},
        {"date": date(2026, 8, 14), "paper": False, "control": True, "source": "control", "ret": -40.0,
         "days": 23, "score": None, "status": "대조군", "market": "US", "verdict": "관망", "src": "tip"},
    ]
    lines = track._cohort_summary(valid)
    assert any("[페이퍼]" in ln and "2종목" in ln for ln in lines)
    assert any("[대조군]" in ln for ln in lines) and not any("[페이퍼] [대조군]" in ln for ln in lines)
    vs = track._verdict_summary(valid)
    assert vs[0].startswith("채택·페이퍼 n=2: 평균 +3.0%")
    assert any(ln.startswith("대조군·전체 n=2: 평균 -30.0%") for ln in vs)
    assert any(ln.startswith("대조군·베토·funnel n=1") for ln in vs)
    assert any("= +33.0%p" in ln for ln in vs)
    print("  control cohort: parse/collect/summary split OK")


def test_compliance_summary():
    """P1 (2026-09-06): on-time/execution rates exclude waived, late is judged
    against due (planned + grace), overdue/upcoming lists drive the daily line."""
    import compliance as c

    evs = [
        {"id": "a", "action": "x", "planned": "2026-08-10", "status": "done", "executed": "2026-08-10"},
        {"id": "b", "action": "x", "planned": "2026-08-10", "status": "late", "executed": "2026-08-17"},
        {"id": "c", "action": "x", "planned": "2026-08-01", "status": "missed"},
        {"id": "d", "action": "x", "planned": "2026-08-01", "status": "waived"},
        {"id": "e", "ticker": "NVO", "action": "2차", "planned": "2026-08-25", "due": "2026-09-08", "status": "pending"},
        {"id": "f", "action": "old", "planned": "2026-09-01", "status": "pending"},          # due 9/3 < today
    ]
    today = date(2026, 9, 6)
    s = c.summarize(evs, today)
    assert s["denominator"] == 3 and abs(s["on_time_rate"] - 1 / 3) < 1e-9 and abs(s["execution_rate"] - 2 / 3) < 1e-9
    assert s["avg_late_days"] == 7 and [e["id"] for e in s["overdue"]] == ["f"] and [e["id"] for e in s["upcoming"]] == ["e"]
    assert c.judge({"planned": "2026-08-10"}, date(2026, 8, 12)) == "done"
    assert c.judge({"planned": "2026-08-10"}, date(2026, 8, 13)) == "late"
    assert c.judge({"planned": "2026-08-10", "due": "2026-08-20"}, date(2026, 8, 19)) == "done"
    od, up = c.alert_lines(today, evs)
    assert od and od[0].startswith("⏰ 기한 경과 3일") and up and up[0].startswith("📅 D-2: NVO 2차")
    txt = c.render(evs, today)
    assert "정시율 33%" in txt and "집행률 67%" in txt
    print("  compliance: rates/judge/overdue/upcoming OK")


def test_watch_tranche2_and_rank_check():
    """2026-09-06: tranche2 judges price+rank on/after the date and drafts R-sized 2nd
    tranche; rank_check reports top-N retention. Before the date both stay silent."""
    import review
    w = {"ticker": "NVO", "market": "US", "type": "tranche2", "date": "2026-09-09", "level": 47.59,
         "stop": 43.10, "shares_1st": 20, "note": "n"}
    ctx = {"rank": (3, 15), "account": 9810.0, "risk": 1.0, "max_pos": 15.0, "block_new": True}
    assert review._watch_verdict(w, 48.0, date(2026, 9, 8), ctx) is None            # before date
    m = review._watch_verdict(w, 48.0, date(2026, 9, 9), ctx)
    assert m.startswith("✅ NVO 2차 트랜치 조건 충족") and "제안 2차" in m and "⛔" in m
    # R1% on $9,810 with stop 43.10 @48 = $98.1/4.9 = 20 shares; cap 15% = $1,471.5 - 20*48 = $511.5 -> 10 shares
    assert "제안 2차 10주" in m
    m = review._watch_verdict(w, 46.6, date(2026, 9, 9), ctx)
    assert m.startswith("❌ NVO 2차 트랜치 소멸 확정") and "1차 20주" in m
    m = review._watch_verdict(w, 48.0, date(2026, 9, 10), {**ctx, "rank": (9, 15)})
    assert "상위 25% 조건 미충족" in m and "D+1" in m
    m = review._watch_verdict(w, None, date(2026, 9, 9), ctx)
    assert m.startswith("⚪")
    w2 = {"ticker": "AMN", "market": "US", "type": "rank_check", "date": "2026-09-09", "top": 15, "note": "r"}
    assert review._watch_verdict(w2, None, date(2026, 9, 8), {"rank": (12, 15)}) is None
    assert review._watch_verdict(w2, None, date(2026, 9, 9), {"rank": (12, 15)}).startswith("✅ AMN 재랭킹 12/15")
    assert review._watch_verdict(w2, None, date(2026, 9, 9), {"rank": (18, 20)}).startswith("❌ AMN 재랭킹 18/20")
    assert "보류 종료 후보" in review._watch_verdict(w2, None, date(2026, 9, 9), {"rank": None})
    print("  watch tranche2/rank_check: date gate, sizing, rank rule, expiry OK")


def test_alert_memory_rules():
    """2026-12-31: a warning that stays on is told on its first day and then once a week
    (the week's first run), not every night. Anything that needs action today is never held back."""
    import alert_memory as am
    import review

    tmp = Path(tempfile.mkdtemp()) / "sub" / "alert_memory.json"
    thu, fri, mon, tue = date(2026, 12, 31), date(2027, 1, 1), date(2027, 1, 4), date(2027, 1, 5)

    m = am.Memory(tmp, today=thu)
    assert m.see("k") is True and m.days("k") == 1
    m.save()                                        # 보내지 못했다(mark_sent 없음)
    m = am.Memory(tmp, today=fri)
    assert m.see("k") is True, "보내지 못한 것은 다음 날 다시 차례여야 한다"
    assert m.days("k") == 2
    m.mark_sent(["k", "없는 이름표"])
    m.save()
    assert am.Memory(tmp, today=fri).see("k") is False                 # 같은 날 다시 돌려도 조용
    m = am.Memory(tmp, today=date(2027, 1, 2))
    assert m.see("k") is False and m.days("k") == 3                    # 같은 주 — 조용
    m.save()
    m = am.Memory(tmp, today=mon)
    assert m.see("k") is True and m.days("k") == 5                     # 새 주의 첫 점검 — 다시 알림
    m.mark_sent(["k"])
    m.save()
    m = am.Memory(tmp, today=tue)
    assert m.see("k") is False
    m.save()
    # 월요일에 PC가 꺼져 있었다 — 그 주에 처음 돈 날이 차례
    assert am.Memory(tmp, today=date(2027, 1, 13)).see("k") is True    # 8일 만에 다시 보임 = 새것
    m = am.Memory(tmp, today=date(2027, 1, 12))
    assert m.see("k") is True and m.days("k") == 13                    # 7일 안에 다시 보임 = 이어진 것, 새 주라서 차례
    # 사라졌다가 같은 주에 돌아온 것(경계에서 오락가락)은 다시 울리지 않는다
    m = am.Memory(tmp, today=date(2027, 1, 7))
    assert m.see("k") is False and m.days("k") == 8
    # 기억 없이 도는 실행(콘솔): 전부 차례이고 파일을 만들지 않는다
    nomem = am.Memory(None, today=thu)
    assert nomem.see("x") is True and nomem.see("x") is True
    nomem.mark_sent(["x"])
    nomem.save()
    # 깨진 파일 = 빈 기억(한 번 더 알리는 쪽으로 틀린다)
    bad = tmp.parent / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    assert am.Memory(bad, today=thu).see("k") is True
    # 오래 안 보인 기억은 지운다
    m = am.Memory(tmp, today=date(2027, 6, 1))
    m.see("new")
    m.save()
    assert set(am.Memory(tmp, today=date(2027, 6, 1)).items) == {"new"}

    # 어떤 경고가 '이어지는 것'인가 — 실제로 만들어지는 flag 글로 확인한다(글이 바뀌면 여기서 걸린다)
    h = {"ticker": "T", "market": "US", "cost": 100.0, "stop": 10.0}
    kinds = lambda v: [am.lasting_kind(f) for f in v["flags"]]          # noqa: E731
    assert kinds(review._verdict(h, 60.0, None, [], None, thu)) == ["loss40"]
    assert kinds(review._verdict(h, 51.0, None, [], None, thu)) == ["loss40"]
    assert kinds(review._verdict(h, 49.0, None, [], None, thu)) == ["loss50"]          # 10%p 더 깊어지면 새 경고
    assert kinds(review._verdict({**h, "stop": None}, 90.0, None, [], None, thu)) == ["nostop"]
    assert kinds(review._verdict(h, 90.0, (60, 100, 50.0), ["자본잠식", "위험공시:부도"], None, thu)) == \
        [None, None, "rank"]                                                          # 🔴는 전부 매일
    assert am.lasting_kind("🔴 손실 -80%") is None and am.lasting_kind("🔴 4분기 연속적자") is None
    daily = review._verdict({**h, "stop": 95.0}, 96.0, None, [], [("🔴", "424B5", thu)], thu)["flags"]
    daily += review._verdict({**h, "stop": 95.0}, 94.0, None, [], None, thu)["flags"]
    daily += review._verdict(h, None, None, None, None, thu)["flags"]
    assert len(daily) == 4 and [am.lasting_kind(f) for f in daily] == [None] * 4, daily   # 근접·새 공시·이탈·시세 끊김 = 매일
    assert am.lasting_kind("🟠 손실 -31%") == "loss30"                                   # monitor의 글
    assert am.lasting_kind("🟠 랭킹 하위 50% 강등(396/693) — thesis 재평가") == "rank"
    assert am.lasting_kind("처음 보는 종류의 경고") is None                              # 모르는 것은 매일

    # judge: 매일 알릴 flag가 섞이면 그 종목 줄은 통째로 나가고, 이어지는 flag에는 며칠째인지 붙는다
    m = am.Memory(tmp.parent / "j.json", today=thu)
    due, texts, keys = am.judge(m, "p", ["🟠 손실 -40%"])
    assert due and texts == ["🟠 손실 -40%"] and keys == ["p:loss40"]
    m.mark_sent(keys)
    m.save()
    m = am.Memory(tmp.parent / "j.json", today=fri)
    assert am.judge(m, "p", ["🟠 손실 -41%"])[0] is False
    due, texts, _ = am.judge(m, "p", ["🔴 손절이탈(현재 $1 ≤ 손절 $2)", "🟠 손실 -41%"])
    assert due and texts == ["🔴 손절이탈(현재 $1 ≤ 손절 $2)", "🟠 손실 -41% (2일째)"], texts
    assert am.judge(m, "p", ["🟠 손실 -55%"])[0] is True                # 더 깊어진 손실은 바로
    assert am.judge(m, "q", ["🟠 손실 -41%"])[0] is True                # 다른 종목은 따로
    print("  alert memory: first day + weekly, unsent stays due, flap/expire, daily kinds untouched OK")


def test_monitor_alert_goes_once_then_weekly():
    """2026-12-31: monitor sent the same '랭킹 하위 50% 강등' line every night (5 nights in a row).
    Now: the first night, then the week's first run; a stop breach still goes the same night."""
    import contextlib
    import datetime as dt
    import io

    import monitor
    import track
    from screener.notify import telegram as tg

    am = getattr(monitor, "amem", None)
    tmp = Path(tempfile.mkdtemp())
    sent: list[str] = []
    world = {"price": 9.0, "ok": True}
    held = [{"market": "US", "ticker": "AAA", "ref_price": 10.0, "stop": 8.0, "paper": False}]
    saved = (monitor._held_positions, monitor._upcoming_events, monitor._rank_check, monitor._EDGAR_SEEN_PATH,
             track._current_quote, tg.send_message, sys.argv, am.PATH if am else None, am._today if am else None)
    monitor._held_positions = lambda: [dict(x) for x in held]
    monitor._upcoming_events = lambda held_tickers: []
    monitor._rank_check = lambda h: {"AAA": (60, 100)}
    monitor._EDGAR_SEEN_PATH = tmp / "edgar_seen.json"
    track._current_quote = lambda mkt, tkr: (world["price"], None, None)

    def fake_send(text, parse_mode=None):
        if world["ok"] and text.startswith("🚨"):
            sent.append(text)
        return world["ok"]

    tg.send_message = fake_send

    def night(day, *extra, path="mem.json"):
        if am:
            am.PATH = tmp / path
            am._today = lambda: day
        sent.clear()
        sys.argv = ["monitor.py", "--no-distress", "--no-edgar", "--no-heartbeat", *extra]
        with contextlib.redirect_stdout(io.StringIO()):
            code = monitor.main()
        return code, list(sent)

    try:
        thu, fri, mon = dt.date(2026, 12, 31), dt.date(2027, 1, 1), dt.date(2027, 1, 4)
        code, got = night(thu, "--telegram")
        assert code == 0 and len(got) == 1 and "AAA" in got[0] and "랭킹 하위 50% 강등(60/100)" in got[0], got
        assert "일째" not in got[0], got
        code, got = night(fri, "--telegram")
        assert code == 0 and got == [], f"이튿날 밤에 같은 경고를 또 보냄: {got}"
        world["price"] = 7.5                                   # 같은 날, 손절 아래로 — 바로 알린다
        code, got = night(fri, "--telegram")
        assert len(got) == 1 and "손절이탈" in got[0] and "thesis 재평가 (2일째)" in got[0], got
        world["price"] = 9.0
        code, got = night(mon, "--telegram")                   # 새 주의 첫 점검 — 다시 알린다
        assert len(got) == 1 and "thesis 재평가 (5일째)" in got[0] and "손절이탈" not in got[0], got
        code, got = night(dt.date(2027, 1, 5), "--telegram")
        assert got == [], got
        # 보내지 못했으면 알린 것이 아니다: 종료 코드 2, 다음 날 다시 보낸다
        world["ok"] = False
        code, got = night(thu, "--telegram", path="fail.json")
        assert code == 2 and got == [], (code, got)
        world["ok"] = True
        code, got = night(fri, "--telegram", path="fail.json")
        assert code == 0 and len(got) == 1, (code, got)
        # 손으로 돌린 콘솔 실행은 기억을 읽지도 쓰지도 않는다
        code, got = night(thu, path="console.json")
        assert code == 0 and got == [] and not (tmp / "console.json").exists()
    finally:
        (monitor._held_positions, monitor._upcoming_events, monitor._rank_check, monitor._EDGAR_SEEN_PATH,
         track._current_quote, tg.send_message, sys.argv) = saved[:7]
        if am:
            am.PATH, am._today = saved[7], saved[8]
    print("  monitor: lasting warning once + weekly, stop breach same night, unsent stays due OK")


def test_review_message_folds_what_was_already_told():
    """2026-12-31: the nightly review message carried 17 overdue plans, 4 past-date watches and a
    months-old loss warning every single night. Now those go out on their first day and on the week's
    first run; in between one line gives the counts. What needs action today still goes every night."""
    import argparse
    import contextlib
    import datetime as dt
    import io

    import compliance
    import position_size
    import review
    import track

    am = getattr(review, "amem", None)
    tmp = Path(tempfile.mkdtemp())
    out: list[str] = []
    world = {"ok": True}
    holdings = [
        {"ticker": "AAA", "market": "US", "name": "에이", "shares": 10, "cost": 100.0, "stop": 25.0, "theme": None},
        {"ticker": "BBB", "market": "US", "name": "비", "shares": 10, "cost": 10.0, "stop": 9.5, "theme": "x"},
    ]
    prices = {"AAA": 30.0, "BBB": 10.0}          # AAA -70%(이어지는 경고) · BBB 손절 여유 5%(매일)
    watch = [{"type": "date", "ticker": "CCC", "date": "2026-12-01", "note": "재검토"}]
    events = [
        {"id": "old-1", "action": "분기 리뷰", "planned": "2026-10-10", "status": "pending"},
        {"id": "old-2", "ticker": "DDD", "action": "재심", "planned": "2026-12-20", "status": "pending"},
        {"id": "new-1", "ticker": "EEE", "action": "판정", "planned": "2026-12-29", "status": "pending"},  # 기한 12/31
    ]
    args = argparse.Namespace(telegram=True, no_distress=True, no_edgar=True, no_rank=True,
                              loss_alert=35.0, stop_near=8.0)
    saved = (track._current_quote, position_size._load_portfolio, compliance.load, review._send,
             review._HEARTBEAT_PATH, review._STATE_PATH, review._SEEN_PATH, am.PATH if am else None)
    track._current_quote = lambda mkt, tkr: (prices[tkr], None, None)
    position_size._load_portfolio = lambda: {}
    compliance.load = lambda *a, **k: [dict(e) for e in events]

    def fake_send(text):
        if world["ok"]:
            out.append(text)
        return world["ok"]

    review._send = fake_send
    review._HEARTBEAT_PATH, review._STATE_PATH, review._SEEN_PATH = tmp / "hb.json", tmp / "st.json", tmp / "seen.json"

    def night(day, path="mem.json"):
        if am:
            am.PATH = tmp / path
        out.clear()
        with contextlib.redirect_stdout(io.StringIO()):
            ok = review._run(holdings, {}, 1400.0, day, args, watch=watch)
        return ok, (out[0] if out else "")

    try:
        thu, fri, mon = dt.date(2026, 12, 31), dt.date(2027, 1, 1), dt.date(2027, 1, 4)
        ok, msg = night(thu)                                    # 첫날: 전부 그대로
        assert ok is True
        assert "에이(AAA) — 🟠 손실 -70% — thesis 재평가" in msg and "일째" not in msg, msg
        assert "비(BBB) — 🟠 손절근접(여유 +5%)" in msg, msg
        assert "🗓 D+30 CCC — 재검토" in msg, msg
        assert msg.count("⏰ 기한 경과") == 2 and "📅 D-0: EEE 판정" in msg, msg
        assert "⏳" not in msg and "None" not in msg, msg

        ok, msg = night(fri)                                    # 이튿날: 이미 알린 것은 한 줄로
        assert "에이(AAA)" not in msg and "CCC" not in msg, f"어제 알린 것이 그대로 다시 감: {msg}"
        assert "비(BBB) — 🟠 손절근접(여유 +5%)" in msg, msg                     # 지금 볼 것은 매일
        assert msg.count("⏰ 기한 경과") == 1 and "⏰ 기한 경과 1일: EEE 판정" in msg, msg   # 오늘 새로 지난 것만
        assert ("⏳ 이미 알렸고 그대로인 것: 보유 경고 1건 · 워치 1건 · 기한 지난 계획 2건(가장 오래된 것 81일)"
                in msg), msg
        assert "🟢" not in msg and "🔥 계좌 히트" in msg, msg

        prices["AAA"] = 24.9                                    # 같은 날 손절 아래로: 그 종목 줄이 통째로 다시
        ok, msg = night(fri)
        assert "에이(AAA) — 🔴 손절이탈" in msg and "(2일째)" in msg, msg
        prices["AAA"] = 30.0

        ok, msg = night(mon)                                    # 새 주의 첫 점검: 전체 목록 다시
        assert "에이(AAA) — 🟠 손실 -70% — thesis 재평가 (5일째)" in msg, msg
        assert "🗓 D+34 CCC — 재검토" in msg and msg.count("⏰ 기한 경과") == 3 and "⏳" not in msg, msg
        ok, msg = night(dt.date(2027, 1, 5))
        assert "에이(AAA)" not in msg and msg.count("⏰ 기한 경과") == 0 and "기한 지난 계획 3건" in msg, msg

        world["ok"] = False                                     # 보내지 못한 밤은 알린 것이 아니다
        ok, msg = night(thu, path="fail.json")
        assert ok is False
        world["ok"] = True
        ok, msg = night(fri, path="fail.json")
        assert "에이(AAA)" in msg and "CCC" in msg and msg.count("⏰ 기한 경과") == 3 and "⏳" not in msg, msg
    finally:
        (track._current_quote, position_size._load_portfolio, compliance.load, review._send,
         review._HEARTBEAT_PATH, review._STATE_PATH, review._SEEN_PATH) = saved[:7]
        if am:
            am.PATH = saved[7]
    print("  review message: first day full, then one count line, weekly full list, daily kinds stay OK")


def main() -> int:
    test_gates()
    test_paper_cohorts()
    test_tranche_merge()
    test_upcoming_events()
    test_seed_cohort_survives_decision()
    test_review_verdict()
    test_review_watch_verdict()
    test_track_exit_price_freeze()
    test_ledger_summary()
    test_review_theme_concentration()
    test_review_rank_map()
    test_edgar_filter()
    test_weekly_cohort_lines()
    test_score_regex_formats()
    test_biz_days_behind()
    test_fundamentals_period_calendar()
    test_price_freshness_by_bar_date()
    test_heartbeat_only_after_send()
    test_fund4_gate_shared_and_fundamental_unavailable()
    test_account_heat()
    test_paper_auto_exit_and_close_position()
    test_control_cohort_and_verdict_summary()
    test_compliance_summary()
    test_watch_tranche2_and_rank_check()
    test_alert_memory_rules()
    test_monitor_alert_goes_once_then_weekly()
    test_review_message_folds_what_was_already_told()
    print("✅ test_recommend: all passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
