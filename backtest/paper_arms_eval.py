#!/usr/bin/env python3
"""paper_arms_eval.py — 페이퍼 병행 기록(scripts/paper_arms.py)을 나중의 시세로 채점한다. 오프라인, 읽기만.

    python backtest/paper_arms_eval.py --records <기록 폴더> --prices <시세 파일 또는 폴더>
    python backtest/paper_arms_eval.py --records … --prices … --dates 2027-01-04 2027-02-01 --market KR --csv out.csv

무엇을 보여 주나 (기록 날짜 × 시장마다)
    OP  운영 순위 상위 15, 운영 출구(진입가 − 2.5×ATR 종가 손절), 종목당 위험 1%      ← 비교 기준
    A   한국 가치 포함 순위 상위 15, 같은 출구·같은 위험                            (OP와 나란히)
    B   운영 순위 상위 20, 손절 없음, 종목당 3%
    C   운영 순위 상위 12, 운영 출구, 종목당 위험 0.5%
  팔마다 들어간 종목, 포지션별 지금까지의 결과(수익률·R·손절 여부·보유 봉 수), 그리고 단순 합계.

어떻게 계산하나
- 신호일 = 기록에 적힌 그 시장의 시세 날짜. 진입 = 기록한 시각 뒤에 처음 열리는 정규장의 시가(운영 달력
  screener.trading.market_hours.next_session). 야간 스냅샷은 한국 장이 이미 열린 뒤에 나오므로, 한국은 보통 신호일의
  다음다음 거래일이고 미국은 다음 거래일이다. --entry next-bar 는 1월 검증처럼 신호일 다음 봉의 시가에 산다(한국에서는
  순위를 보기 전의 가격이다). 기록 시각을 못 읽는 기록은 다음 봉으로 계산하고 머리줄에 적는다. 뒤의 봉이 없으면 '아직 봉 없음'.
- 포지션 재생은 backtest/exit_sim.simulate (운영 엔진의 screener.trading.rules.evaluate 를 그대로 부르는, 검증된 재생기).
  ATR은 기록된 값(운영 정의)을 쓴다. 기록 뒤에 수정주가 기준이 바뀌었으면(기록 종가 ≠ 시세 파일의 같은 날 종가)
  그 비율로 ATR을 맞추고 '기준 바뀜'으로 표시한다.
- 종목 고르기: 순위로 N개를 자른 뒤 기록된 게이트(펀더 4신호·ATR%·부도 이중확인)를 통과한 것만 — 운영 깔때기와 같은 순서.
  --no-gates 면 자르기만 한다.
- 합계: 모든 종목을 그 팔의 비중으로 샀다고 칠 때 계좌 수익에 보탠 몫(비중 × 수익률의 합)과 포지션 평균.
  비중 = min(위험 ÷ 손절 거리, 상한). 상한은 OP 15%, C 7.5%, B는 3% 고정 (backtest/struct_designs.py 의 B0·R05_N12·NS_EQ20).

이 첫 판이 아직 하지 않는 것 (docs/페이퍼-병행-기록.md 에도 적었다)
- 계좌 제약이 없다: 동시 보유 상한(6·12·20), 계좌 히트 한도, 현금, 날짜가 겹치는 포지션의 자리 다툼. 날짜마다 따로 본다.
- 200일선 규칙, 유동성 게이트, 진입 전 위험공시 재점검, 사람 체크리스트는 적용하지 않는다.
- 절반씩 두 번 사는 진입이 아니라 한 번에 산다. 비용은 편도 --cost 하나(기본 0.15%)뿐이고 세금·환율은 없다.
- 무작위 계좌와의 비교·신뢰구간이 없다. 판정 기준과 함께 쓰려면 struct_core 의 계좌 재생에 이 기록을 넣어야 한다.
- 상장폐지·거래정지로 시세가 끊긴 종목은 마지막 봉 종가로 평가한다(−100%로 치지 않는다). 목록에 '봉 끊김'으로 표시한다.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "src"))

import exit_sim as X  # noqa: E402
from screener.trading import market_hours as mh  # noqa: E402
from screener.trading import rules as R  # noqa: E402

# 팔의 정의: (기록의 어느 순위, 자르는 깊이, 손절 여부, 종목당 위험, 비중 상한). 숫자는 backtest/struct_designs.py 와 같다.
ARMS = {
    "OP": ("operating", 15, True, 0.01, 0.15),
    "A": ("value", 15, True, 0.01, 0.15),
    "B": ("operating", 20, False, None, 0.03),
    "C": ("operating", 12, True, 0.005, 0.075),
}
LABEL = {"OP": "운영 상위 15 · 운영 출구 · 위험 1%", "A": "가치 포함 상위 15 · 운영 출구 · 위험 1%",
         "B": "운영 상위 20 · 손절 없음 · 3%씩", "C": "운영 상위 12 · 운영 출구 · 위험 0.5%"}
SAME_BASIS = 0.005          # 기록 종가와 시세 파일 종가가 이 안이면 같은 수정주가 기준으로 본다


def load_records(folder: Path, dates=None) -> list[dict]:
    out = []
    for p in sorted(Path(folder).glob("[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9].json")):
        if dates and p.stem not in dates:
            continue
        d = json.loads(p.read_text(encoding="utf-8"))
        if d.get("kind") == "paper_arms":
            out.append(d)
    return out


def load_prices(src: Path) -> dict[str, pd.DataFrame]:
    """긴 형식(ticker, date, open, high, low, close) 파일 하나 또는 폴더 → {ticker: 날짜순 OHLC}.

    후보 스냅샷(candidates.parquet)과 출구 백테스트의 캐시(exports/exit_ohlc_cache/ohlc_*.parquet)가 이 형식이다.
    폴더면 이름순으로 읽고, 같은 (종목, 날짜)는 나중 파일이 이긴다. kind 열이 있으면 거래정지 봉(halt)은 뺀다."""
    src = Path(src)
    files = sorted(p for p in src.iterdir() if p.suffix in (".parquet", ".csv")) if src.is_dir() else [src]
    frames = []
    for p in files:
        df = pd.read_parquet(p) if p.suffix == ".parquet" else pd.read_csv(p, dtype={"ticker": str})
        if {"ticker", "date", "open", "high", "low", "close"} <= set(df.columns):
            if "kind" in df.columns:
                df = df[df["kind"] != "halt"]
            frames.append(df[["ticker", "date", "open", "high", "low", "close"]])
    if not frames:
        return {}
    df = pd.concat(frames, ignore_index=True)
    df["ticker"] = df["ticker"].astype(str)
    df["date"] = pd.to_datetime(df["date"]).dt.date
    df = df.dropna(subset=["open", "high", "low", "close"]).drop_duplicates(["ticker", "date"], keep="last")
    return {t: g.sort_values("date").reset_index(drop=True) for t, g in df.groupby("ticker", sort=False)}


def pick(block: dict, arm: str, gated: bool = True) -> list[dict]:
    """그 팔에 드는 기록 줄: 순위로 자른 뒤 게이트(운영 깔때기와 같은 순서)."""
    which, n = ARMS[arm][0], ARMS[arm][1]
    rows = (block.get(which) or [])[:n]
    return [e for e in rows if e["gates"]["pass"]] if gated else rows


def entry_floor(record: dict, market: str):
    """기록한 시각 뒤에 처음 열리는 정규장의 날짜(운영 달력 market_hours.next_session). 기록 시각을 못 읽으면 None.

    야간 스냅샷은 한국 장이 이미 열린 뒤에 발행된다. 신호일 바로 다음 봉의 시가는 한국에서는 순위를 보기 전의 가격이다."""
    try:
        return mh.next_session(market, datetime.fromisoformat(record["recorded_at_utc"])).date
    except Exception:  # noqa: BLE001 — 옛 기록·손으로 만든 기록
        return None


def replay(entry: dict, px: pd.DataFrame | None, signal_day, arm: str, market: str, stop_mult: float,
           max_bars: int = 250, cost: float = 0.0015, latest=None, floor=None) -> dict:
    """기록 한 줄을 시세로 재생 → 포지션 결과. 봉이 없으면 status 만 채운다.

    ``floor``: 이 날짜부터의 봉에서만 산다(기록 뒤 첫 장). None 이면 신호일 다음 봉.
    ``latest``: 시세 자료 전체의 마지막 날. 보유 중인데 그 종목의 봉이 이보다 7일 넘게 일찍 끝났으면 '봉 끊김'으로 적는다."""
    _, _, with_stop, risk, cap = ARMS[arm]
    out = {"arm": arm, "market": market, "ticker": entry["ticker"], "name": entry.get("name"), "rank": entry["rank"],
           "status": "시세 없음", "ret": None, "r": None, "weight": None, "bars": 0, "entry_date": None, "entry": None,
           "last_date": None, "note": ""}
    atr = entry.get("atr")
    if px is None or px.empty:
        return out
    if not atr or atr <= 0 or not entry.get("close"):
        out["status"] = "ATR 없음"
        return out
    at = px[px["date"] == pd.Timestamp(entry["close_date"]).date()] if entry.get("close_date") else px.iloc[0:0]
    if len(at):
        ratio = float(at["close"].iloc[-1]) / float(entry["close"])
        if abs(ratio - 1.0) > SAME_BASIS:                       # 분할·배당 조정으로 시세 기준이 바뀌었다
            atr, out["note"] = atr * ratio, f"기준 바뀜 ×{ratio:.4f}"
    else:
        out["note"] = "기록일 시세 없음(기준 미확인)"
    after = px[px["date"] > signal_day]
    if floor is not None:
        after = after[after["date"] >= floor]
    after = after.head(max_bars)
    if after.empty:
        out["status"] = "아직 봉 없음"
        return out
    bars = [R.Bar(r.date, float(r.open), float(r.high), float(r.low), float(r.close)) for r in after.itertuples(index=False)]
    spec = X.ExitSpec(stop_k=stop_mult if with_stop else None, r_k=stop_mult)       # R = 운영 손절 거리(손절이 없는 팔도 같은 단위)
    res = X.simulate(bars, float(atr), spec, market=market, ticker=entry["ticker"])
    stop = res.stop_fill()
    last = res.fills[-1]
    ret = res.ret(cost)
    dist = res.r / res.entry                                    # 손절 거리(진입가 대비)
    cut = latest is not None and (latest - bars[-1].date).days > 7
    out.update(
        status="손절" if stop else "기간 끝" if len(bars) >= max_bars else "봉 끊김" if cut else "보유 중",
        ret=ret, r=ret / dist if dist > 0 else None,
        weight=cap if risk is None else min(risk / dist, cap) if dist > 0 else None,
        bars=last.i + 1, entry_date=bars[0].date.isoformat(), entry=res.entry, last_date=last.date.isoformat())
    return out


def total(rows: list[dict]) -> dict:
    """팔 하나의 단순 합계. 계좌 제약은 없다: 목록의 모든 종목을 그 팔의 비중으로 샀다고 친다."""
    live = [r for r in rows if r["ret"] is not None]
    n = len(live)
    return {"picked": len(rows), "priced": n,
            "stopped": sum(1 for r in live if r["status"] == "손절"),
            "mean_ret": sum(r["ret"] for r in live) / n if n else None,
            "mean_r": sum(r["r"] for r in live) / n if n else None,
            "invested": sum(r["weight"] for r in live) if n else None,
            "contribution": sum(r["weight"] * r["ret"] for r in live) if n else None}


def evaluate(records: list[dict], prices: dict, markets=None, gated: bool = True, max_bars: int = 250,
             cost: float = 0.0015, entry: str = "after-record") -> list[dict]:
    """기록마다 시장마다 팔마다 → [{"date", "market", "arm", "signal_day", "entry_from", "rows", "total"}].

    ``entry``: "after-record" = 기록한 시각 뒤에 처음 열리는 장의 시가(기본), "next-bar" = 신호일 다음 봉의 시가(1월 검증의 방식)."""
    out = []
    latest = max((g["date"].iloc[-1] for g in prices.values() if len(g)), default=None)
    for rec in records:
        stop_mult = float(rec["ranking"]["stop_mult"])
        for mk, block in rec["markets"].items():
            if markets and mk not in markets:
                continue
            signal = pd.Timestamp(block["price_date"]).date()
            floor = entry_floor(rec, mk) if entry == "after-record" else None
            for arm in ARMS:
                if ARMS[arm][0] not in block:
                    continue
                rows = [replay(e, prices.get(e["ticker"]), signal, arm, mk, stop_mult, max_bars, cost, latest, floor)
                        for e in pick(block, arm, gated)]
                out.append({"date": rec["date"], "market": mk, "arm": arm, "signal_day": signal.isoformat(),
                            "entry_from": floor.isoformat() if floor else None, "rows": rows, "total": total(rows)})
    return out


def _pct(v, digits=1) -> str:
    return "—" if v is None else f"{v * 100:+.{digits}f}%"


def report(results: list[dict]) -> str:
    lines = []
    for g in results:
        t = g["total"]
        when = f"진입 {g['entry_from']}부터(기록 뒤 첫 장)" if g["entry_from"] else "진입 신호일 다음 봉"
        lines.append(f"\n== {g['date']} {g['market']} · {g['arm']} ({LABEL[g['arm']]}) · 신호일 {g['signal_day']} · {when}")
        for r in g["rows"]:
            rr = "" if r["r"] is None else f" {r['r']:+.2f}R"
            lines.append(f"  {r['rank']:>2} {r['ticker']:<8} {str(r['name'] or '')[:18]:<18} {r['status']:<8} "
                         f"{_pct(r['ret']):>8}{rr:>8}  {r['bars']:>3}봉  {r['entry_date'] or ''} → {r['last_date'] or ''} {r['note']}")
        lines.append(f"  합계: {t['picked']}종목 중 시세 {t['priced']} · 손절 {t['stopped']} · 평균 {_pct(t['mean_ret'])} · "
                     f"평균 R {'—' if t['mean_r'] is None else format(t['mean_r'], '+.2f')} · "
                     f"투자 비중 {_pct(t['invested'], 0).lstrip('+')} · 계좌 기여 {_pct(t['contribution'], 2)}")
    by_arm: dict[tuple, list[dict]] = {}
    for g in results:
        by_arm.setdefault((g["market"], g["arm"]), []).extend(r for r in g["rows"] if r["ret"] is not None)
    lines.append("\n== 전체 (기록 날짜를 모두 합친 포지션 평균 — 같은 종목이 여러 날짜에 들어 있으면 여러 번 센다)")
    for (mk, arm), rows in sorted(by_arm.items()):
        if rows:
            lines.append(f"  {mk} {arm:<2} {len(rows):>4}포지션 · 평균 {_pct(sum(r['ret'] for r in rows) / len(rows))} · "
                         f"손절 {sum(1 for r in rows if r['status'] == '손절') / len(rows):.0%}")
    lines.append("\n계좌 제약·200일선·유동성·사람 확인·무작위 비교는 이 표에 없다(파일 머리말 참고).")
    return "\n".join(lines)


def main(argv=None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass
    ap = argparse.ArgumentParser(description="페이퍼 병행 기록을 나중의 시세로 채점한다(오프라인)")
    ap.add_argument("--records", required=True, help="scripts/paper_arms.py 가 쓴 기록 폴더")
    ap.add_argument("--prices", required=True, help="긴 형식 시세(ticker,date,open,high,low,close) 파일 또는 폴더. 후보 스냅샷도 된다")
    ap.add_argument("--dates", nargs="*", help="볼 기록 날짜(파일 이름). 없으면 전부")
    ap.add_argument("--market", nargs="*", choices=["KR", "US"])
    ap.add_argument("--max-bars", type=int, default=250, help="보유 상한(거래일, 기본 250)")
    ap.add_argument("--cost", type=float, default=0.0015, help="편도 비용(기본 0.0015 = 0.15%%)")
    ap.add_argument("--no-gates", action="store_true", help="기록된 게이트를 적용하지 않고 순위로만 자른다")
    ap.add_argument("--entry", choices=["after-record", "next-bar"], default="after-record",
                    help="after-record: 기록한 시각 뒤 첫 정규장의 시가(기본). next-bar: 신호일 다음 봉의 시가(1월 검증의 방식)")
    ap.add_argument("--csv", help="포지션별 결과를 이 파일에도 쓴다")
    a = ap.parse_args(argv)
    records = load_records(Path(a.records), set(a.dates) if a.dates else None)
    if not records:
        print("기록이 없습니다.")
        return 1
    results = evaluate(records, load_prices(Path(a.prices)), a.market, not a.no_gates, a.max_bars, a.cost, a.entry)
    print(report(results))
    if a.csv:
        flat = [{"date": g["date"], "signal_day": g["signal_day"], "entry_from": g["entry_from"], **r}
                for g in results for r in g["rows"]]
        pd.DataFrame(flat).to_csv(a.csv, index=False, encoding="utf-8-sig")
        print(f"\n포지션 {len(flat)}줄 → {a.csv}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
