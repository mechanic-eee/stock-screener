"""Track + review: how have the seeded / decided names actually done?

Closes the loop. Parses the investing project's WATCHLIST.md (seeds, incl. the
보류 section) and DECISIONS.md (open positions), fetches current prices, and
reports return-since-reference, days held, and distance to stop. Writes a
TRACKING.md snapshot next to them and prints a console table — so "did the
screener's picks work out" becomes visible instead of forgotten.

  python scripts/track.py            # console + writes stock-investing/TRACKING.md
  python scripts/track.py --dry-run  # console only
"""
from __future__ import annotations

import argparse
import re
import sys
from datetime import date, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

INVESTING = Path(__file__).resolve().parents[2] / "stock-investing"
WATCHLIST = INVESTING / "WATCHLIST.md"
CONTROL = INVESTING / "CONTROL.md"      # 대조군: 채택하지 않은 판정(베토/보류/관망/팁)의 결정가 동결 표
DECISIONS = INVESTING / "DECISIONS.md"

_TICKER = re.compile(r"\(([A-Za-z0-9.]{1,7})\)")
_NUM = re.compile(r"-?\d[\d,]*\.?\d*")
_DATE = re.compile(r"(20\d\d)[-.](\d\d)[-.](\d\d)")
# 세 형식 전부: "스크리너 93점"(워치리스트) · "(점수 85)"(decide.py 포지션 행) ·
# "100점". decide 형식 누락으로 실포지션 5행의 점수가 전부 "—"로 소실됐었다
# (감사 2026-07-19 [상-4] — 점수 실효성 루프 단절).
_SCORE = re.compile(r"스크리너\s*([\d.]+)\s*점|점수\s*([\d.]+)|(\d+)\s*점")


def _num(cell: str):
    m = _NUM.search(cell.replace(" ", ""))
    if not m:
        return None
    try:
        return float(m.group(0).replace(",", ""))
    except ValueError:
        return None


def _parse_date(cell: str):
    m = _DATE.search(cell)
    if not m:
        return None
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


def _is_example(cells: list[str]) -> bool:
    joined = " ".join(cells)
    return joined.strip().startswith("_") or "예)" in joined or "_예" in joined


def _tables(text: str):
    """Yield (header_cells, [data_row_cells]) for each markdown table."""
    rows, cur = [], []
    for ln in text.splitlines():
        s = ln.strip()
        if s.startswith("|"):
            cur.append([c.strip() for c in s.strip("|").split("|")])
        elif cur:
            rows.append(cur)
            cur = []
    if cur:
        rows.append(cur)
    for tbl in rows:
        if len(tbl) < 2:
            continue
        header = tbl[0]
        data = [r for r in tbl[1:] if not set("".join(r)) <= set("-: ")]  # drop the |---| separator
        yield header, data


def _col(header: list[str], *names: str, exclude: str | None = None):
    for i, h in enumerate(header):
        if exclude and exclude in h:
            continue
        if any(n in h for n in names):
            return i
    return None


def _records_from(path: Path, source: str) -> list[dict]:
    if not path.exists():
        return []
    out = []
    for header, data in _tables(path.read_text(encoding="utf-8")):
        ci_tkr = _col(header, "티커", "종목")
        ci_px = _col(header, "진입가", "진입", "현재가", "당시")  # "진입 관심구간" 셀의 '현재가 X 부근'
        ci_stop = _col(header, "손절")
        ci_qty = _col(header, "수량")
        ci_date = _col(header, "시드", "갱신", "날짜", exclude="촉매")  # avoid '촉매/이벤트 (날짜)'
        ci_status = _col(header, "상태")
        ci_exit = _col(header, "청산가")  # DECISIONS "청산가/수익률" — 닫힌 포지션 가격 동결용
        ci_verdict = _col(header, "판정")   # CONTROL.md 대조군 전용 열
        ci_src = _col(header, "출처")
        ci_code = _col(header, "사유")
        if ci_tkr is None or ci_px is None:
            continue
        for cells in data:
            if _is_example(cells) or len(cells) <= max(ci_tkr, ci_px):
                continue
            mt = _TICKER.search(cells[ci_tkr]) or re.search(r"\b(\d{6})\b", cells[ci_tkr])
            if mt:
                ticker = mt.group(1)
            else:
                # DECISIONS positions carry a bare ticker cell ("NVO" — no
                # parens); without this fallback US positions silently vanish
                # from tracking/monitoring (latent until the first US buy).
                bare = cells[ci_tkr].strip()
                if not re.fullmatch(r"[A-Za-z][A-Za-z0-9.]{0,6}", bare):
                    continue
                ticker = bare.upper()
            ref = _num(cells[ci_px])
            if ref is None or ref <= 0:
                continue
            sc = _SCORE.search(" ".join(cells))
            status = cells[ci_status] if ci_status is not None and ci_status < len(cells) else ""
            # 청산 행은 청산가에 동결 — 예전엔 닫힌 포지션도 현재가로 재계산되어
            # 기록된 수익률(-10.1%)과 표시(-8.6%)가 어긋났다(2026-08-07 관찰).
            exit_px = None
            if "청산" in status and ci_exit is not None and ci_exit < len(cells):
                exit_px = _num(cells[ci_exit].split("(")[0])  # "45.22 (-10.1%)" → 45.22
            out.append({
                "ticker": ticker,
                "market": "KR" if ticker.isdigit() and len(ticker) == 6 else "US",
                "ref_price": ref,
                "shares": _num(cells[ci_qty]) if ci_qty is not None and ci_qty < len(cells) else None,
                "stop": _num(cells[ci_stop]) if ci_stop is not None and ci_stop < len(cells) else None,
                "date": _parse_date(cells[ci_date]) if ci_date is not None and ci_date < len(cells) else None,
                "status": status,
                "paper": "페이퍼" in status,
                "veto": bool(re.search(r"베토|랭크컷", " ".join(cells))),
                "score": float(sc.group(1) or sc.group(2) or sc.group(3)) if sc else None,
                "source": source,
                "exit_price": exit_px,
                "control": source == "control",
                "verdict": cells[ci_verdict] if ci_verdict is not None and ci_verdict < len(cells) else None,
                "src": cells[ci_src] if ci_src is not None and ci_src < len(cells) else None,
                "code": cells[ci_code] if ci_code is not None and ci_code < len(cells) else None,
            })
    return out


def _merge_tranches(rows: list[dict]) -> dict:
    """같은 티커의 '보유' 트랜치 행들을 포지션 하나로 합성.

    수량 가중평단(수량 없으면 단순평균 폴백) · 진입일=최초 트랜치(보유기간 기준) ·
    손절=가장 최근 결정의 값 · 수량=합. 예전 단일 티커 키는 2차 트랜치가 1차
    기록을 통째로 덮어썼다(감사 2026-07-19 [중-9] — 8/10 2차 집행 전 수정)."""
    rows = sorted(rows, key=lambda r: (r["date"] is None, r["date"] or date.min))
    base = dict(rows[0])
    if len(rows) == 1:
        return base
    ws = [(r["ref_price"], r.get("shares") or 0) for r in rows]
    tot = sum(s for _, s in ws)
    if tot > 0:
        base["ref_price"] = sum(p * s for p, s in ws) / tot
        base["shares"] = tot
    else:
        base["ref_price"] = sum(p for p, _ in ws) / len(ws)
    stops = [r.get("stop") for r in rows if r.get("stop")]
    if stops:
        base["stop"] = stops[-1]
    base["source"] = f"{base.get('source', 'decision')}×{len(rows)}"
    return base


# 시세 캐시 수명(일). 고정 시각 실행(21:00, 구 08:10)이 전날 캐시를 재사용하지 않도록 <1.0(감사 finding 11).
# track/monitor/review가 전부 이 값을 쓴다 — 스크립트마다 달라 같은 런에서 SIRI가
# $28.46/$29.12로 갈리던 비결정성 제거(시스템-평가 2026-09-05 P0-2).
PRICE_MAX_AGE_DAYS = 0.5
# 마지막 봉이 시장의 최종 거래일보다 이만큼(영업일) 넘게 뒤지면 '시세 정지'로 취급해
# 가격을 None으로 돌린다. 거래정지 종목은 피드가 죽지 않고 정지 직전 히스토리를 계속
# 돌려주므로 fetched_at 기준 신선도로는 잡히지 않는다(옛 종가로 매일 🟢).
PRICE_STALE_BIZ_DAYS = 2

_market_last: dict[str, "date | None"] = {}


def biz_days_behind(last: date, today: date) -> int:
    """last 이후 today까지의 주중 일수(휴일 미고려). 시장 최종 거래일을 기준으로
    쓰면 휴장은 자동 상쇄된다."""
    from datetime import timedelta

    n, cur = 0, last
    while cur < today:
        cur += timedelta(days=1)
        if cur.weekday() < 5:
            n += 1
    return n


def _bar_date(x) -> "date | None":
    try:
        return x.date()
    except Exception:  # noqa: BLE001
        try:
            return date.fromisoformat(str(x)[:10])
        except Exception:  # noqa: BLE001
            return None


def _market_last_date(market: str) -> "date | None":
    """시장 벤치마크(KS11/^GSPC)의 마지막 봉 날짜 — 휴장일에 강건한 '오늘의 기준 거래일'.
    프로세스당 1회 조회. 실패 시 None(호출자는 달력 오늘로 폴백)."""
    if market in _market_last:
        return _market_last[market]
    out = None
    try:
        from screener import benchmark
        from screener.data import prices as prices_mod
        sym = getattr(benchmark, "_BENCH", {}).get(market)
        if sym:
            df = prices_mod.get_prices(market, sym, years=1, max_age_days=PRICE_MAX_AGE_DAYS)
            out = _bar_date(df.index.max()) if (df is not None and not df.empty) else None
            # 캐시가 12시간까지 유효해서 '장 마감 후 첫 실행'이 어제(또는 그제) 봉을 그대로
            # 돌려주던 갭(2026-09-09: NVO 9/8 종가 $45.16이 있는데 9/4 $46.60으로 판정될 뻔).
            # 기준 시계열이 달력상 1영업일 넘게 뒤지면 한 번만 강제 재조회한다.
            if out is not None and biz_days_behind(out, date.today()) > 1:
                fresh = prices_mod.get_prices(market, sym, years=1, max_age_days=0.0, use_cache=False)
                if fresh is not None and not fresh.empty:
                    out = max(out, _bar_date(fresh.index.max()) or out)
    except Exception:  # noqa: BLE001
        out = None
    _market_last[market] = out
    return out


def _current_quote(market: str, ticker: str, max_age_days: float = PRICE_MAX_AGE_DAYS,
                   ref_date: "date | None" = None):
    """(price, bar_date, stale_reason). price=None이면 stale_reason에 이유가 들어 있다.

    마지막 봉이 시장 최종 거래일(ref_date, 기본=벤치마크 마지막 봉)보다
    PRICE_STALE_BIZ_DAYS 영업일 넘게 뒤지면 '시세 정지'로 판정한다 — 이 유니버스의
    파국(거래정지→상폐)을 fail-closed로 잡는 유일한 방법이다."""
    from screener.data import prices as prices_mod
    df = prices_mod.get_prices(market, ticker, years=1, max_age_days=max_age_days)
    if df is None or df.empty:
        return None, None, "가격조회 실패"
    bar = _bar_date(df.index.max())
    ref = ref_date or _market_last_date(market) or date.today()
    # 캐시된 봉이 시장 최종 거래일보다 뒤지면 '정지'로 단정하기 전에 한 번 재조회한다.
    # 12시간 캐시가 장 마감 직후 실행에서 옛 종가를 그대로 주는 경우가 있다(2026-09-09).
    if bar is not None and ref is not None and bar < ref:
        fresh = prices_mod.get_prices(market, ticker, years=1, max_age_days=0.0, use_cache=False)
        if fresh is not None and not fresh.empty:
            fbar = _bar_date(fresh.index.max())
            if fbar is not None and (bar is None or fbar > bar):
                df, bar = fresh, fbar
    price = float(df["close"].iloc[-1])
    if bar is not None:
        behind = biz_days_behind(bar, ref)
        if behind > PRICE_STALE_BIZ_DAYS:
            return None, bar, (f"시세 정지 {behind}영업일(마지막 봉 {bar.isoformat()}, "
                               f"시장 기준일 {ref.isoformat()})")
    return price, bar, None


def _current_price(market: str, ticker: str, max_age_days: float = PRICE_MAX_AGE_DAYS):
    """현재가 또는 None(조회 실패·시세 정지). 이유가 필요하면 _current_quote."""
    return _current_quote(market, ticker, max_age_days)[0]


# 기업행위(액면분할·병합·감자) 보정. 기준가는 기록 시점의 가격(옛 단위)으로 얼어 있는데
# 시세 소스(FDR 전수정주가 / yfinance 수정주가)는 분할·병합 뒤 과거 봉을 새 단위로 다시
# 쓴다 → 옛 단위 기준가를 새 단위 현재가와 비교하게 된다. 2026-12 실측: 002780(10:1 병합)이
# 기준가 1,101원 → +377.7%로 표시됐지만 실제는 약 −52%, 025560(분할)은 −88.1%로 표시됐다.
# 분할·병합은 최소 2:1이고 하루 등락은 이 유니버스에서도 ±50% 안쪽이라, 기록일 주변의
# 모든 봉이 같은 방향으로 1.5배 넘게 어긋날 때만 기업행위로 본다(배당 조정은 수 %라 무관).
CORP_ACTION_RATIO = 1.5
CORP_ACTION_WINDOW_DAYS = 7


def _corp_action_factor(ref_price, closes_near_date) -> "float | None":
    """(순수 함수 — 테스트 대상) 기록 기준가와 기록일 주변 종가들(현재 수정 단위, 기록일에
    가까운 순)을 받아 단위 환산 계수를 돌려준다. 정상 범위의 봉이 하나라도 있으면 None.

    계수 = (기록일에 가장 가까운 봉의 종가) / 기준가 — 예: 10:1 병합이면 ≈10."""
    try:
        ref = float(ref_price)
    except (TypeError, ValueError):
        return None
    vals = [float(c) for c in (closes_near_date or []) if c is not None and float(c) > 0]
    if ref <= 0 or not vals:
        return None
    ratios = [c / ref for c in vals]
    if all(r > CORP_ACTION_RATIO for r in ratios) or all(r < 1.0 / CORP_ACTION_RATIO for r in ratios):
        return ratios[0]
    return None


def _corp_action(market: str, ticker: str, on_date, ref_price,
                 max_age_days: float = PRICE_MAX_AGE_DAYS) -> "dict | None":
    """기록일(on_date) 기준가가 현재 시세 단위와 어긋나면 {"factor", "adj_ref", "bar"}.

    _current_quote가 같은 실행에서 이미 받아 둔 캐시를 읽으므로 추가 네트워크는 없다.
    판단 불가(시세 없음·기록일이 시세 범위 밖)면 None — 보정하지 않고 기존 동작 유지."""
    if on_date is None or not ref_price:
        return None
    try:
        from datetime import timedelta
        from screener.data import prices as prices_mod
        df = prices_mod.get_prices(market, ticker, years=2, max_age_days=max_age_days)
        if df is None or df.empty:
            return None
        near: list[tuple] = []
        lo = on_date - timedelta(days=CORP_ACTION_WINDOW_DAYS)
        hi = on_date + timedelta(days=1)
        for ts, close in df["close"].items():
            d = _bar_date(ts)
            if d is not None and lo <= d <= hi:
                near.append((abs((on_date - d).days), d, float(close)))
        if not near:
            return None
        near.sort(key=lambda x: (x[0], x[1]))
        factor = _corp_action_factor(ref_price, [c for _, _, c in near])
        if factor is None:
            return None
        return {"factor": factor, "adj_ref": float(ref_price) * factor, "bar": near[0][1]}
    except Exception:  # noqa: BLE001 — 보정은 best-effort, 추적 자체를 죽이지 않는다
        return None


def _fmt(market: str, v) -> str:
    if v is None:
        return "—"
    return f"{v:,.0f}원" if market == "KR" else f"${v:,.2f}"


def _bench_return(market: str, since) -> float | None:
    """벤치마크(코스피/S&P) 동기간 수익률 — '코호트 +4%'가 시장 베타인지 엣지인지
    구분하는 외부 기준(감사 §2-2: 판정 기준 부재). 실패는 None(라인 생략)."""
    try:
        import pandas as pd

        from screener import benchmark
        s = benchmark.get_benchmark(market)
        if s is None or s.empty:
            return None
        s2 = s[s.index >= pd.Timestamp(since)]
        if len(s2) < 2:
            return None
        return float((s2.iloc[-1] / s2.iloc[0] - 1) * 100.0)
    except Exception:  # noqa: BLE001
        return None


def _cohort_summary(valid: list[dict], with_bench: bool = False) -> list[str]:
    """One line per seed-date cohort (n, avg return, win, days) — a fair
    base-only vs enrichment comparison needs equal holding time, so we never
    pool across dates for the headline. with_bench=True appends the same-period
    KOSPI/S&P return (network; off by default so tests stay hermetic)."""
    from collections import defaultdict

    cohorts: dict[object, list] = defaultdict(list)
    for r in valid:
        # paper trades aggregate separately: the 8-week paper-first phase must
        # never blend into the real-money cohort stats (recommendation-design §3).
        # control rows (대조군) are a third bucket — never pooled with picks.
        cohorts[(r["date"], bool(r.get("paper")), bool(r.get("control")))].append(r)
    lines = []
    for d, paper, control in sorted(cohorts, key=lambda x: (x[0] is None, x[0] or date.min, x[1], x[2])):
        cr = cohorts[(d, paper, control)]
        avg = sum(x["ret"] for x in cr) / len(cr)
        win = sum(1 for x in cr if x["ret"] > 0) / len(cr)
        days = next((x["days"] for x in cr if x["days"] is not None), None)
        scores = sorted({round(x["score"]) for x in cr if x["score"] is not None})
        stag = (f" · 점수 {scores[0]}~{scores[-1]}" if len(scores) > 1
                else (f" · 점수 {scores[0]}" if scores else ""))
        label = (d.isoformat() if d else "날짜없음") + (" [페이퍼]" if paper else "") + (" [대조군]" if control else "")
        dd = f"{days}d" if days is not None else "—"
        line = f"{label} ({dd}, {len(cr)}종목{stag}): 평균 {avg:+.1f}%, 승률 {win:.0%}"
        # 베토군 라벨은 '베토/랭크컷' 표기가 실제로 있는 제외 코호트만 — 상태만
        # 보면 5/25 미큐레이션 폐기(base) 코호트가 오탐된다
        statuses = [x.get("status") or "" for x in cr]
        if (not control and statuses and all("제외" in s for s in statuses)
                and any(x.get("veto") for x in cr)):
            line += " · 베토군(관망 사후추적)"
        if with_bench and d is not None:
            bts = []
            for mk, nm in (("KR", "KOSPI"), ("US", "S&P")):
                if any(x.get("market") == mk for x in cr):
                    br = _bench_return(mk, d)
                    if br is not None:
                        bts.append(f"{nm} {br:+.1f}%")
            if bts:
                line += " (vs " + " · ".join(bts) + ")"
        lines.append(line)
    return lines


def _verdict_summary(valid: list[dict]) -> list[str]:
    """판정별 사후 성과 — 사람·에이전트 레이어의 반증 데이터(P1, 2026-09-06).

    채택(페이퍼/실계좌)은 DECISIONS 포지션(열린 것은 현재가, 닫힌 것은 청산가 동결),
    대조군은 CONTROL.md 행(결정가 대비 현재가). 보유기간이 섞이므로 방향과 순서만 읽는다
    — n<20 구간에서 규칙을 바꾸는 근거로 쓰지 않는다(설계 §3)."""
    from collections import defaultdict
    from statistics import median

    groups: dict[str, list[float]] = defaultdict(list)
    for r in valid:
        if r.get("control"):
            v = (r.get("verdict") or "판정").strip()
            src = (r.get("src") or "?").strip()
            groups[f"대조군·{v}·{src}"].append(r["ret"])
            groups["대조군·전체"].append(r["ret"])
        elif str(r.get("source", "")).startswith("decision"):
            groups["채택·페이퍼" if r.get("paper") else "채택·실계좌"].append(r["ret"])
        elif r.get("veto") and "제외" in (r.get("status") or ""):
            groups["베토군(7/18 큐레이션)"].append(r["ret"])
    if not groups:
        return []
    order = ["채택·페이퍼", "채택·실계좌", "대조군·전체"]
    keys = order[:] + sorted(k for k in groups if k not in order)
    lines = []
    for k in keys:
        rs = groups.get(k)
        if not rs:
            continue
        avg = sum(rs) / len(rs)
        win = sum(1 for x in rs if x > 0) / len(rs)
        lines.append(f"{k} n={len(rs)}: 평균 {avg:+.1f}% · 중앙 {median(rs):+.1f}% · 승률 {win:.0%}")
    pk, ct = groups.get("채택·페이퍼"), groups.get("대조군·전체")
    if pk and ct:
        gap = sum(pk) / len(pk) - sum(ct) / len(ct)
        lines.append(f"→ 채택(페이퍼) − 대조군 = {gap:+.1f}%p (양수면 사람·에이전트 레이어가 값을 더한 방향; 기간 혼재)")
    return lines


def _collect(watchlist: Path, decisions: Path) -> list[dict]:
    """WATCHLIST 시드 + DECISIONS 결정을 추적 레코드로 수집.

    DECISIONS positions take priority over watchlist seeds for the same ticker
    — but only within the same cycle (seed date == a decision date). An
    older-cohort seed row must survive a later real decision, or buying a
    cohort member silently shrinks its seed cohort (NVO 2026-07-20: 6/25
    cohort went 10→9). Within DECISIONS, held tranche rows of one ticker
    merge into a single position (weighted-average entry); closed rows stay
    separate episodes, keyed (ticker, date, status) so nothing silently
    overwrites anything."""
    from collections import defaultdict

    recs: dict[object, dict] = {}
    for r in _records_from(watchlist, "watchlist"):
        recs.setdefault(r["ticker"], r)
    by_ticker: dict[str, list[dict]] = defaultdict(list)
    for r in _records_from(decisions, "decision"):
        by_ticker[r["ticker"]].append(r)
    for tkr, drows in by_ticker.items():
        ddates = {r.get("date") for r in drows}
        wl = recs.get(tkr)
        if wl is not None and wl.get("date") in ddates:
            recs.pop(tkr, None)  # same-cycle seed row — decision supersedes it
        held = [r for r in drows if "보유" in (r.get("status") or "")]
        # 페이퍼와 실계좌가 같은 티커(SIRI 8/17)면 별개 포지션 — 합치면 실계좌 성과가 페이퍼로
        # 분류되고 페이퍼 자동 손절이 실계좌 행까지 닫는다(2026-09-06 발견).
        for paper_flag in (True, False):
            grp = [r for r in held if bool(r.get("paper")) == paper_flag]
            if grp:
                recs[(tkr, "position", paper_flag)] = _merge_tranches(grp)
        for r in drows:
            if r not in held:
                recs[(tkr, r.get("date"), r.get("status"))] = r
    # 대조군: 판정 1건 = 에피소드 1개(같은 티커의 재상정도 별도 행) — 채택군과 절대 합치지 않는다
    for r in _records_from(CONTROL, "control"):
        if "종료" in (r.get("status") or ""):
            continue
        recs[(r["ticker"], r.get("date"), "control", r.get("verdict"))] = r
    return list(recs.values())


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true", help="콘솔만, TRACKING.md 안 씀")
    args = ap.parse_args()

    items = _collect(WATCHLIST, DECISIONS)
    if not items:
        print("추적할 항목이 없습니다 (WATCHLIST/DECISIONS에 티커+가격 행 필요).")
        return 0

    print(f"추적 {len(items)}종목 — 현재가 조회 중...", flush=True)
    today = date.today()
    rows = []
    for it in items:
        # 닫힌 에피소드는 청산가에 동결(네트워크 조회 금지) — 산 역사는 변하지 않는다.
        # `or` 폴백 금지: 청산가 0(전액손실)도 유효한 동결값이고(감사 F3), 파싱 실패
        # (exit_price None)면 라이브 재계산 대신 '가격없음'으로 표면화한다(감사 F9).
        closed = "청산" in (it.get("status") or "")
        corp = None
        if closed:
            cur = it.get("exit_price")
        else:
            cur = _current_price(it["market"], it["ticker"])
            # 열린 행만 보정한다: 닫힌 행은 기준가·청산가가 같은 옛 단위로 함께 얼어 있다.
            if cur:
                corp = _corp_action(it["market"], it["ticker"], it.get("date"), it["ref_price"])
        if corp:
            # 기준가·손절가를 현재 시세 단위로 환산(기록 원본은 건드리지 않는다 — 표시·계산만).
            it = {**it, "ref_price": corp["adj_ref"],
                  "stop": (it["stop"] * corp["factor"]) if it.get("stop") else it.get("stop"),
                  "source": f"{it.get('source', '')} ⚠기업행위×{corp['factor']:.3g}"}
        ret = ((cur - it["ref_price"]) / it["ref_price"] * 100.0) if cur else None
        # 닫힌 행은 보유일도 동결('—') — 가격만 얼리고 기간은 늙는 부분 동결 방지(감사 F4)
        days = None if closed else ((today - it["date"]).days if it["date"] else None)
        vs_stop = ((cur - it["stop"]) / cur * 100.0) if (cur and it["stop"]) else None
        rows.append({**it, "current": cur, "ret": ret, "days": days, "vs_stop": vs_stop, "corp": corp})

    rows.sort(key=lambda r: (r["ret"] is None, -(r["ret"] or 0)))

    # console
    print(f"\n{'티커':<8}{'시장':<5}{'기준가':>12}{'현재가':>12}{'수익률':>9}{'손절여유':>9}{'보유일':>7}  소스")
    for r in rows:
        ret = f"{r['ret']:+.1f}%" if r["ret"] is not None else "—"
        vs = f"{r['vs_stop']:+.1f}%" if r["vs_stop"] is not None else "—"
        dd = f"{r['days']}d" if r["days"] is not None else "—"
        print(f"{r['ticker']:<8}{r['market']:<5}{_fmt(r['market'], r['ref_price']):>12}"
              f"{_fmt(r['market'], r['current']):>12}{ret:>9}{vs:>9}{dd:>7}  {r['source']}")

    valid = [r for r in rows if r["ret"] is not None]
    cohort_lines = _cohort_summary(valid, with_bench=True)
    avg = (sum(r["ret"] for r in valid) / len(valid)) if valid else 0.0
    win = (sum(1 for r in valid if r["ret"] > 0) / len(valid)) if valid else 0.0
    if cohort_lines:
        print("\n코호트별 (시드일 — 보유기간이 다르면 직접 비교는 시간이 지나야 공정):")
        for ln in cohort_lines:
            print("  " + ln)
        print(f"  전체 {len(valid)}종목 평균 {avg:+.1f}% (보유기간 혼재 — 참고용)")
    verdict_lines = _verdict_summary(valid)
    if verdict_lines:
        print("\n판정별 사후 성과 (채택 vs 대조군 — 방향만, n<20이면 규칙 근거 아님):")
        for ln in verdict_lines:
            print("  " + ln)

    if not args.dry_run:
        out = [f"# TRACKING — 시드/포지션 사후 추적", "",
               f"_생성: {datetime.now().isoformat(timespec='minutes')} · `scripts/track.py`_",
               "_**가격 수익률** — 거래비용·세금(해외주식 양도세 22%)·환율·배당 미반영. "
               "기준가=기록 시점(시드/결정) 가격이며 워치리스트 시드는 산 적 없는 가상 기준._", ""]
        corp_rows = [r for r in rows if r.get("corp")]
        if corp_rows:
            out.insert(-1, "_⚠ 기업행위(분할·병합) 보정 " + str(len(corp_rows)) + "건 — 기준가·손절가를 현재 시세 단위로 "
                       "환산해 계산: " + ", ".join(f"{r['ticker']}(×{r['corp']['factor']:.3g})" for r in corp_rows) + "_")
        if cohort_lines:
            out.append("**코호트별** (시드일 기준 — 보유기간 다르면 비교는 시간 필요):")
            out += [f"- {ln}" for ln in cohort_lines]
            out.append(f"- 전체 {len(valid)}종목 평균 {avg:+.1f}% _(보유기간 혼재, 참고용)_")
            out.append("")
        if verdict_lines:
            out.append("**판정별 사후 성과** (채택 vs 대조군 `CONTROL.md` — 사람·에이전트 레이어의 반증 데이터; 기간 혼재라 방향만):")
            out += [f"- {ln}" for ln in verdict_lines]
            out.append("")
        out += [
               "| 티커 | 시장 | 기준가 | 현재가 | 수익률 | 손절여유 | 보유일 | 점수 | 상태 | 소스 |",
               "|---|---|---|---|---|---|---|---|---|---|"]
        for r in rows:
            out.append("| " + " | ".join([
                r["ticker"], r["market"], _fmt(r["market"], r["ref_price"]),
                _fmt(r["market"], r["current"]),
                f"{r['ret']:+.1f}%" if r["ret"] is not None else "—",
                f"{r['vs_stop']:+.1f}%" if r["vs_stop"] is not None else "—",
                f"{r['days']}d" if r["days"] is not None else "—",
                f"{r['score']:.0f}" if r["score"] is not None else "—",
                r["status"] or "—", r["source"]]) + " |")
        (INVESTING / "TRACKING.md").write_text("\n".join(out) + "\n", encoding="utf-8")
        print(f"\n✅ {INVESTING / 'TRACKING.md'} 갱신.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
