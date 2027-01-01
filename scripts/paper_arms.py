"""paper_arms.py — 페이퍼 병행 기록(기록 전용): 오늘 밤의 순위를 그 시점 그대로 파일에 남긴다.

분기 리뷰(docs/분기-리뷰-검증-종합-2027-01-01.md §7-6)가 실계좌 규칙은 그대로 두고 세 가지를 나란히 기록하기로 했다.
판정은 2027년 3월 말. 그날의 순위는 나중에 되살릴 수 없으므로(스냅샷은 매일 덮어쓴다) 매일 밤 적어 둔다.

    A  한국 순위에 가치 지표(이익수익률·PSR·현금흐름 수익률, 각 0.05)를 얹은 목록
    B  운영 순위를 손절 없이 20종목 × 3%
    C  운영 순위를 종목당 위험 0.5% × 12종목

B와 C는 따로 고를 것이 없다. 운영 순위를 충분히 깊게(시장별 상위 40) 적어 두면 된다.

    python scripts/paper_arms.py                      # data/candidates.parquet 과 그 옆 사이드카를 읽어 기록
    python scripts/paper_arms.py --dry-run            # 쓰지 않고, 쓸 내용을 화면에 찍는다
    python scripts/paper_arms.py --snapshot <경로> --out <폴더>

무엇을 하지 않는가
- 주문·텔레그램·거래 상태 변경 없음. 쓰는 곳은 기록 폴더의 날짜 파일 하나뿐이다.
- 네트워크 없음. 재무·밸류는 스냅샷 옆 사이드카에 있는 값만 쓰고, 없는 종목을 다시 조회하지 않는다.
  (--operating-source 를 주면 운영 스크립트가 읽는 공개 스냅샷 주소에서 그 파일들만 내려받는다. 기본은 꺼져 있다.)
- 실패해도 일일 점검을 멈추지 않는다: 스냅샷·사이드카가 없거나 폴더에 쓸 수 없으면 한 줄을 찍고 종료 코드 0.
  (잘못된 명령 인자만 argparse의 종료 코드 2다.)

순위는 운영과 같은 함수·같은 설정으로 만든다: recommend.ALERT_SET, 필터 레지스트리의 가중치, engine.apply_filters,
to_watchlist._attach_atr(ATR·손절 초안), recommend.apply_gates(펀더 4신호·ATR%·부도 이중확인). 숫자를 여기에 다시 적지 않는다.
유동성 게이트는 계좌 크기가 있어야 해서 판정하지 않고 20일 평균 거래대금만 적는다.

파일: <기록 폴더>/YYYY-MM-DD.json — 날짜는 스냅샷의 시세 날짜(시장별 과반 날짜 가운데 늦은 쪽).
같은 날짜를 다시 돌리면 같은 파일을 다시 쓴다(내용이 같으면 그대로 둔다). 더 새 날짜가 이미 기록돼 있으면 옛 날짜 파일은 건드리지 않는다.
기록 폴더: ../stock-investing/data/paper_arms (비공개 저장소). 그 폴더가 없으면 data/trading/paper_arms(.gitignore).
읽는 법과 판정 계획: docs/페이퍼-병행-기록.md, 평가: backtest/paper_arms_eval.py
"""
from __future__ import annotations

import argparse
import inspect
import json
import math
import os
import subprocess
import sys
from datetime import date, datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

SCHEMA = 1
TOP_N = 40                      # 시장별로 적는 깊이: B(20종목)·C(12종목)가 게이트 탈락을 빼고도 채워지게
RANK_TYPES = ("common", "preferred")    # 순위에 드는 종목 유형 — recommend.py·일일 알림의 기본과 같다
# A: 가치 포함 순위. 운영 가중치에 세 지표를 각 0.05(합 0.15)로 얹는다 — docs/점수-질문-검증-2027-01-01.md 의 'V15'
VALUE_KEYS = ("earnings_yield", "psr", "cfo_yield")
VALUE_WEIGHT = 0.05
VALUE_MARKETS = ("KR",)
MAX_AGE_DAYS = 10               # 시세가 이보다 오래된 스냅샷은 '오늘 밤의 순위'가 아니다 — 기록하지 않는다
ARMS = {"A": "KR value-inclusive ranking (operating weights + earnings_yield, psr, cfo_yield at 0.05 each): markets.KR.value",
        "B": "operating ranking, no stop, 20 names x 3%: markets.*.operating",
        "C": "operating ranking, 0.5% risk x 12 names, operating stop: markets.*.operating"}


def _today() -> date:           # 시험에서 날짜를 바꿔 끼우는 자리
    return date.today()


def default_out() -> Path:
    """기록 폴더. ledger·review·alert_memory와 같은 규칙: 형제 폴더 stock-investing/data(비공개 저장소)가 있으면
    그 아래, 없으면 이 저장소의 data/trading(.gitignore) 아래."""
    private = ROOT.parent / "stock-investing" / "data"
    return (private if private.is_dir() else ROOT / "data" / "trading") / "paper_arms"


def _is_url(s) -> bool:
    return str(s).lower().startswith(("http://", "https://"))


def _num(x, digits: int = 6):
    """JSON에 넣을 숫자: NaN·무한대는 None, 나머지는 반올림한 float."""
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return round(v, digits) if math.isfinite(v) else None


def _commit() -> str | None:
    """이 코드의 커밋(있으면). 읽기만 하는 git 명령 한 번, 실패하면 None."""
    try:
        r = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "HEAD"], capture_output=True, text=True,
                           stdin=subprocess.DEVNULL, timeout=5)
        out = r.stdout.strip()
        return out if r.returncode == 0 and len(out) >= 7 else None
    except Exception:  # noqa: BLE001
        return None


def _gate_defaults(rec) -> dict:
    """recommend.apply_gates 의 기본 문턱(ATR% 상한, Altman·Piotroski 바닥)을 그 함수에서 읽는다."""
    return {k: p.default for k, p in inspect.signature(rec.apply_gates).parameters.items()
            if p.default is not inspect.Parameter.empty}


def _flags(fb) -> list[str]:
    """사이드카가 들고 있는 위험 표시(자본잠식·4분기 연속 적자·감사의견·위험공시)."""
    if fb is None:
        return []
    out = [name for name in ("capital_impairment", "four_quarters_all_loss", "audit_qualified") if getattr(fb, name, False)]
    if getattr(fb, "risk_event", None):
        out.append(f"risk_event:{fb.risk_event}")
    return out


def _components(row: dict, by_label: dict) -> dict:
    """점수 분해(요소별 점수·가중치·기여)를 필터 키로. value는 그 지표의 원래 숫자(낙폭 %, ATR%, Z, F 등)."""
    values = row.get("_values") or {}
    out = {}
    for p in row.get("_parts") or []:
        key = by_label.get(p["요소"], p["요소"])
        out[key] = {"score": _num(p["점수"], 1), "weight": _num(p["가중치"], 3), "contrib": _num(p["기여"], 1),
                    "value": _num(values.get(key), 4), "detail": row.get(p["요소"])}
    return out


def _entry(row: dict, rank: int, cand, ctx: dict) -> dict:
    """순위 한 줄. ATR·손절 초안·게이트는 운영 함수(to_watchlist._attach_atr, recommend.apply_gates)가 계산한다."""
    from screener.engine import fund4_missing

    rec, gate, by_label = ctx["rec"], ctx["gate"], ctx["by_label"]
    prices = cand.prices
    r = dict(row)
    rec.twl._attach_atr(r, prices, ctx["stop_mult"])           # -> atr_pct, stop (자료가 모자라면 붙지 않는다)
    close = prices["close"].dropna()                            # 손절 초안이 기준으로 삼는 종가(마지막으로 값이 있는 날)
    last = float(close.iloc[-1]) if len(close) else None
    atr_pct = r.get("atr_pct")
    try:
        turn = (prices["close"] * prices["volume"]).dropna().tail(20)
        turnover = float(turn.mean()) if len(turn) else None
    except Exception:  # noqa: BLE001 — 거래량이 없는 스냅샷
        turnover = None
    kept, dropped = rec.apply_gates([dict(r)])                # 사본에 돌린다(함수가 _liquidity 를 적는다)
    vals = r.get("_values") or {}
    miss4 = fund4_missing(r)
    both = ("altman_z" in vals and "piotroski" in vals
            and float(vals["altman_z"]) < gate["altman_floor"] and float(vals["piotroski"]) <= gate["pio_floor"])
    return {
        "rank": rank, "ticker": r["ticker"], "name": r.get("name"), "security_type": r.get("_security_type", "common"),
        "score": _num(r.get("점수"), 1), "drawdown_pct": _num(r.get("하락률"), 2),
        "components": _components(r, by_label),
        "missing": [by_label.get(lbl, lbl) for lbl in r.get("_missing") or []],
        "close": _num(last, 4), "close_date": close.index[-1].date().isoformat() if len(close) else None,
        "atr": _num(atr_pct / 100.0 * last, 6) if atr_pct is not None and last else None,
        "atr_pct": _num(atr_pct, 4), "stop": _num(r.get("stop"), 4),
        "avg_turnover_20d": _num(turnover, 0),
        "gates": {"fund4_ok": not miss4, "fund4_missing": list(miss4),
                  "atr_ok": atr_pct is not None and atr_pct <= gate["atr_max"],
                  "distress_double": bool(both),
                  "pass": bool(kept), "reason": dropped[0][1] if dropped else None},
        "flags": _flags(cand.fundamentals),
        "fund_period": getattr(cand.fundamentals, "period", None),     # 점수가 본 재무의 기준 분기말
    }


def _of_market(rows: list[dict], market: str) -> list[dict]:
    """그 시장의 순위 — recommend.py와 같은 순서: 유형을 먼저 거른 뒤 위에서부터 센다."""
    return [r for r in rows if r.get("market") == market and r.get("_security_type", "common") in RANK_TYPES]


def build(source=None, top_n: int = TOP_N, max_age_days: int = 0) -> tuple[dict | None, str]:
    """스냅샷 → (기록할 내용, 설명). 기록할 수 없으면 (None, 이유). source=None 이면 screener.snapshot 의 기본 경로."""
    from screener import fundamentals, valuation

    was = fundamentals.OFFLINE, valuation.OFFLINE
    fundamentals.set_offline(True)                             # 혹시 조회 경로를 타더라도 네트워크로 나가지 않게
    valuation.set_offline(True)
    try:
        return _build(source, top_n, max_age_days)
    finally:
        fundamentals.set_offline(was[0])
        valuation.set_offline(was[1])


def _build(source, top_n: int, max_age_days: int) -> tuple[dict | None, str]:
    import recommend as rec                                    # ALERT_SET · apply_gates · to_watchlist (거래·증권사 모듈은 없다)
    from screener import engine, snapshot
    from screener.filters.base import all_filters, base_filters, get
    from screener.models import FundamentalsBundle, ValuationBundle

    engine.ensure_filters_loaded()

    cands = snapshot.load_candidates(source)
    if not cands:
        return None, "no snapshot at the source (or it is empty)"
    markets = sorted({c.market for c in cands})
    days = snapshot.price_dates(cands, markets)
    if not days:
        return None, "the snapshot holds no prices"
    day = max(days.values())
    age = (_today() - day).days
    if max_age_days and age > max_age_days:
        return None, f"snapshot prices end {day.isoformat()} ({age} days old, limit {max_age_days})"
    funds = snapshot.load_fundamentals(source)
    vals = snapshot.load_valuations(source)
    if not funds:
        return None, "fundamentals sidecar missing next to the snapshot (the ranking would not be the operating one)"
    for c in cands:                                            # 사이드카 값만 쓴다: 비어 있으면 '자료 없음'이지 재조회가 아니다
        c.fundamentals = funds.get(c.ticker) or FundamentalsBundle(available=False)
        c.valuation = vals.get(c.ticker) or ValuationBundle(available=False)
    by_ticker = {c.ticker: c for c in cands}

    base = base_filters()[0]
    base_params = base.defaults()                              # 기본 스크린: 5년 고가 대비 −50% (레지스트리 기본값)
    op_keys = list(rec.ALERT_SET)
    weights = {base.key: base.weight, **{k: get(k).weight for k in op_keys}}
    value_weights = {k: VALUE_WEIGHT for k in VALUE_KEYS}
    ctx = {"rec": rec, "gate": _gate_defaults(rec), "by_label": {f.label: f.key for f in all_filters()},
           "stop_mult": float(get("atr_risk").defaults()["stop_mult"])}

    def entries(rows: list[dict]) -> list[dict]:
        return [_entry(r, i + 1, by_ticker[r["ticker"]], ctx) for i, r in enumerate(rows[:top_n])]

    rows = engine.apply_filters(cands, base_params=base_params, selected={k: {} for k in op_keys}, fetch_news=False)
    out_markets: dict[str, dict] = {}
    notes = []
    for mk in markets:
        mine = _of_market(rows, mk)
        op_rank = {r["ticker"]: i + 1 for i, r in enumerate(mine)}
        pool = [c for c in cands if c.market == mk and c.security_type in RANK_TYPES]
        flagged = sum(1 for c in pool if c.ticker not in op_rank and _flags(c.fundamentals))
        op = entries(mine)
        block = {
            "price_date": days[mk].isoformat() if mk in days else None,
            "pool": {"candidates": sum(1 for c in cands if c.market == mk), "rank_types": len(pool), "ranked": len(mine),
                     "dropped_with_flags": flagged, "dropped_other": len(pool) - len(mine) - flagged,
                     "in_fundamentals_sidecar": sum(1 for c in pool if c.ticker in funds),
                     "in_valuations_sidecar": sum(1 for c in pool if c.ticker in vals)},
            "operating": op,
            "summary": {"recorded": len(op), "gate_pass": sum(1 for e in op if e["gates"]["pass"]),
                        "fund4_ok": sum(1 for e in op if e["gates"]["fund4_ok"]),
                        "atr_ok": sum(1 for e in op if e["gates"]["atr_ok"])},
        }
        note = f"{mk} {len(op)} of {len(mine)} ranked, {block['summary']['gate_pass']} pass gates"
        if mk in VALUE_MARKETS:
            vmine = _of_market(engine.apply_filters(
                [c for c in cands if c.market == mk], base_params=base_params, fetch_news=False, weights=value_weights,
                selected={k: {} for k in op_keys + list(VALUE_KEYS)}), mk)
            v_rank = {r["ticker"]: i + 1 for i, r in enumerate(vmine)}
            v_score = {r["ticker"]: r.get("점수") for r in vmine}
            val = entries(vmine)
            for e in val:
                e["value_missing"] = [k for k in VALUE_KEYS if k in e["missing"]]
                e["op_rank"] = op_rank.get(e["ticker"])
            for e in op:
                e["value_rank"], e["value_score"] = v_rank.get(e["ticker"]), _num(v_score.get(e["ticker"]), 1)
            fill = {k: _num(sum(1 for r in vmine if k in (r.get("_values") or {})) / len(vmine), 3) if vmine else None
                    for k in VALUE_KEYS}
            block["value"] = val
            block["summary"]["value_fill"] = fill
            block["summary"]["value_top15_overlap"] = len({e["ticker"] for e in val[:15]} & {e["ticker"] for e in op[:15]})
            note += f", value fill {min(fill.values()):.0%}" if vmine else ", value fill n/a"
        out_markets[mk] = block
        notes.append(note)
    if not any(b["operating"] for b in out_markets.values()):
        return None, "nothing was ranked"
    if not vals:
        notes.append("valuations sidecar missing: the value ranking equals the operating one")

    payload = {
        "schema": SCHEMA, "kind": "paper_arms", "date": day.isoformat(),
        "recorded_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "code_commit": _commit(),
        "snapshot": {"source": "operating" if _is_url(source) else "local",
                     "price_dates": {m: d.isoformat() for m, d in days.items()}, "tickers": len(cands),
                     "sidecars": {"fundamentals": len(funds), "valuations": len(vals)}},
        "ranking": {"signals": op_keys, "base": base_params, "types": list(RANK_TYPES), "top_n": top_n,
                    "weights": weights, "value_weights": {**weights, **value_weights}, "value_markets": list(VALUE_MARKETS),
                    "stop_mult": ctx["stop_mult"],
                    "gates": {**ctx["gate"], "liquidity": "not evaluated here (needs the account size); avg_turnover_20d is recorded"}},
        "arms": ARMS,
        "markets": out_markets,
    }
    return payload, "; ".join(notes)


def _same(a: dict, b: dict) -> bool:
    """기록한 시각과 코드 커밋을 빼고 같은 내용인가."""
    drop = ("recorded_at_utc", "code_commit")
    return {k: v for k, v in a.items() if k not in drop} == {k: v for k, v in b.items() if k not in drop}


def write(payload: dict, out_dir: Path) -> tuple[str, Path]:
    """날짜 파일에 쓴다 → ("recorded" | "rewritten" | "unchanged" | "kept", 경로).

    kept: 그 날짜가 이미 기록돼 있고 더 새 날짜의 기록도 있다 — 옛 날짜는 건드리지 않는다."""
    out_dir = Path(out_dir)
    path = out_dir / f"{payload['date']}.json"
    payload = json.loads(json.dumps(payload, ensure_ascii=False, allow_nan=False))    # 파일에 들어갈 모양 그대로 비교한다
    how = "recorded"
    if path.exists():
        try:
            if _same(json.loads(path.read_text(encoding="utf-8")), payload):
                return "unchanged", path
        except Exception:  # noqa: BLE001 — 깨진 파일: 아래 규칙대로 다시 쓰거나 둔다
            pass
        if any(p.stem > payload["date"] for p in out_dir.glob("[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9].json")):
            return "kept", path
        how = "rewritten"
    out_dir.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    try:
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1, allow_nan=False), encoding="utf-8")
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()
    return how, path


def record(args) -> str:
    """한 번 실행. 돌려주는 값은 화면에 찍을 한 줄이다."""
    source = args.snapshot
    if args.operating_source:
        import recommend as rec

        source = rec.twl.DEFAULT_SNAPSHOT                      # 운영 스크립트(recommend·review)가 읽는 공개 스냅샷
    elif source is not None and _is_url(source):
        return ("paper arms: the snapshot is a network address and only local files are read "
                "(see --operating-source) - nothing recorded")
    payload, note = build(source, top_n=args.top, max_age_days=args.max_age_days)
    if payload is None:
        return f"paper arms: {note} - nothing recorded"
    out_dir = Path(args.out) if args.out else default_out()
    path = out_dir / f"{payload['date']}.json"
    if args.dry_run:
        print(json.dumps(payload, ensure_ascii=False, indent=1))
        return f"paper arms: dry run, would write {path} ({note})"
    try:
        how, path = write(payload, out_dir)
    except Exception as e:  # noqa: BLE001 — 폴더를 만들 수 없거나 쓸 수 없다
        return f"paper arms: cannot write {path} ({type(e).__name__}) - nothing recorded"
    if how == "kept":
        return f"paper arms: {payload['date']} is already recorded and a newer date exists - left untouched"
    if how == "unchanged":
        return f"paper arms: {payload['date']} already recorded, unchanged ({note})"
    return f"paper arms: {how} {payload['date']} -> {path} ({note})"


def main(argv=None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass
    ap = argparse.ArgumentParser(description="페이퍼 병행 기록(기록 전용): 오늘 밤의 운영 순위와 한국 가치 포함 순위를 날짜 파일로 남긴다")
    ap.add_argument("--snapshot", default=None,
                    help="후보 스냅샷(로컬 경로, 기본 data/candidates.parquet). 재무·밸류 사이드카는 같은 폴더에서 읽는다")
    ap.add_argument("--operating-source", action="store_true",
                    help="운영 스크립트가 읽는 공개 스냅샷 주소에서 읽는다(네트워크). 기본은 로컬 파일만")
    ap.add_argument("--out", default=None, help="기록 폴더(기본: ../stock-investing/data/paper_arms)")
    ap.add_argument("--top", type=int, default=TOP_N, help=f"시장별로 적는 깊이(기본 {TOP_N})")
    ap.add_argument("--max-age-days", type=int, default=MAX_AGE_DAYS,
                    help=f"시세가 이보다 오래된 스냅샷은 기록하지 않는다(기본 {MAX_AGE_DAYS}, 0 = 확인 안 함)")
    ap.add_argument("--dry-run", action="store_true", help="쓰지 않고, 쓸 내용을 찍는다")
    args = ap.parse_args(argv)
    try:
        line = record(args)
    except Exception as e:  # noqa: BLE001 — 기록은 부가 기능이다: 무엇이 잘못돼도 일일 점검을 멈추지 않는다
        line = f"paper arms: failed ({type(e).__name__}: {' '.join(str(e).split())[:160]}) - nothing recorded"
    try:
        print(line, flush=True)
    except Exception:  # noqa: BLE001
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
