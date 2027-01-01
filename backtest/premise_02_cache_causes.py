#!/usr/bin/env python3
"""premise_02_cache_causes.py — 로컬 재무 캐시에 어떤 (회사, 연도)가 왜 들어 있는가. 읽기만, 네트워크 없음, 수익률을 보지 않는다.

캐시는 과거 연구의 분기말 후보 패널이 "그 날짜의 폭락 후보"에 대해 (회계연도 Y, Y−1) 보고서를 받아서 생겼다.
그래서 어떤 종목의 어떤 연도가 캐시에 있는지는 **그 종목이 언제 폭락 후보였는가**에 달려 있다.
폭락하지 않은 종목(졸업 종목)의 재무를 쓸 때 "나중에 다시 폭락해서 캐시에 들어온 보고서"를 쓰면 미래 참조가 된다.
이 스크립트는 그 구조를 센다: 분기말 패널의 (종목, 날짜)가 캐시의 (회사, 연도)를 얼마나 설명하는지.

  python backtest/premise_02_cache_causes.py --src <운영 exports 폴더(읽기 전용)>
출력: 표준 출력 + exports/premise_cache_causes.json
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
EXP = ROOT / "exports"
sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass


def fy_asof(T: pd.Timestamp) -> int:
    """backtest/dart_pit.fiscal_year_asof 와 같은 규칙: 다음 해 4월 1일부터 그 회계연도 보고서를 쓴다."""
    return T.year - 1 if (T.month, T.day) >= (4, 1) else T.year - 2


def cache_years(src: Path) -> dict[str, dict[int, str]]:
    """corp → {연도: 'ops' | 'own' } (빈 파일 = 자료 없음 표시는 뺀다)."""
    out: dict[str, dict[int, str]] = {}
    for name, tag in (("dart_cache", "ops"), ("wopt_dart_cache", "own")):
        d = src / name
        if not d.exists():
            continue
        for p in d.iterdir():
            m = re.fullmatch(r"(\d{8})_(\d{4})\.json", p.name)
            if not m or p.stat().st_size <= 4:
                continue
            out.setdefault(m.group(1), {}).setdefault(int(m.group(2)), tag)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", required=True)
    args = ap.parse_args()
    src = Path(args.src)
    cmap = json.loads((ROOT / "data" / "dart_corp_map.json").read_text(encoding="utf-8"))
    cy = cache_years(src)
    have = {(c, y) for c, ys in cy.items() for y in ys}
    print(f"캐시: 회사 {len(cy)} · (회사, 연도) {len(have)}")

    panels = {}
    for nm, fp in (("validation_v1(분기말, 표본내)", EXP / "validation_panel_KR_v1.parquet"),
                   ("wopt_oos(분기말, 표본외)", EXP / "wopt_oos_panel_KR.parquet"),
                   ("options(분기말)", EXP / "options_panel_KR.parquet"),
                   ("validation(분기말, 옛)", EXP / "validation_panel_KR.parquet"),
                   ("sigcand(분기말)", EXP / "sigcand_panel_KR.parquet"),
                   ("tmsim 월말", EXP / "exit_ohlc_cache/tmsim/panel_KR.parquet"),
                   ("8일", EXP / "exit_ohlc_cache/struct_in/panel_KR_d08.parquet"),
                   ("15일", EXP / "exit_ohlc_cache/struct_in/panel_KR_d15.parquet"),
                   ("22일", EXP / "exit_ohlc_cache/struct_in/panel_KR_d22.parquet")):
        if not fp.exists():
            continue
        p = pd.read_parquet(fp, columns=["ticker", "date"])
        p["date"] = pd.to_datetime(p["date"])
        panels[nm] = p
        print(f"-- {nm}: {len(p)}행 · 날짜 {p['date'].min().date()} ~ {p['date'].max().date()} ({p['date'].nunique()}개) · 종목 {p['ticker'].nunique()}")

    out = {"cache_companies": len(cy), "cache_company_years": len(have)}
    # 분기말 패널의 행이 요구하는 (회사, Y)·(회사, Y−1)
    def need_of(p: pd.DataFrame) -> set:
        s = set()
        for t, T in zip(p["ticker"], p["date"]):
            c = cmap.get(t)
            if not c:
                continue
            Y = fy_asof(T)
            s.add((c, Y))
            s.add((c, Y - 1))
        return s

    q_names = [n for n in panels if "분기말" in n]
    need_q = set()
    for n in q_names:
        nd = need_of(panels[n])
        need_q |= nd
        print(f"   {n}: 필요한 (회사, 연도) {len(nd)} · 캐시에 있는 것 {len(nd & have)} ({len(nd & have) / max(1, len(nd)):.1%})")
    expl = have & need_q
    print(f"분기말 패널 전체가 설명하는 캐시 (회사, 연도): {len(expl)} / {len(have)} ({len(expl) / len(have):.1%})")
    out["explained_by_quarter_end_panels"] = len(expl)
    rest = have - need_q
    ry = pd.Series([y for _, y in rest]).value_counts().sort_index().to_dict()
    print(f"   설명되지 않는 것 {len(rest)} · 연도별 {ry}")
    out["unexplained_by_year"] = {int(k): int(v) for k, v in ry.items()}
    m_names = [n for n in panels if n not in q_names]
    need_m = set()
    for n in m_names:
        need_m |= need_of(panels[n])
    print(f"월말·옮긴 진입일 패널까지 더하면 설명되는 것: {len(have & (need_q | need_m))} / {len(have)}")
    out["explained_incl_monthly"] = len(have & (need_q | need_m))
    still = have - need_q - need_m
    sy = pd.Series([y for _, y in still]).value_counts().sort_index().to_dict()
    print(f"   그래도 남는 것 {len(still)} · 연도별 {sy}")
    out["still_unexplained_by_year"] = {int(k): int(v) for k, v in sy.items()}
    # 월말 패널의 행 가운데 (Y, Y−1)이 둘 다 캐시에 있는 비율 — 달(月)별
    p = panels["tmsim 월말"].copy()
    p["corp"] = p["ticker"].map(cmap)
    p["Y"] = [fy_asof(T) for T in p["date"]]
    p["hasY"] = [(c, y) in have for c, y in zip(p["corp"], p["Y"])]
    p["hasY1"] = [(c, y - 1) in have for c, y in zip(p["corp"], p["Y"])]
    g = p.groupby(p["date"].dt.month).agg(n=("ticker", "size"), hasY=("hasY", "mean"), hasY1=("hasY1", "mean"),
                                           corp=("corp", lambda s: s.notna().mean()))
    print("월말 패널: 신호 달(月)별 — 행 수 · 그 해 보고서(Y)가 캐시에 있는 비율 · 전년(Y−1) · corp_code 있는 비율")
    print(g.round(3).to_string())
    out["monthend_hasY_by_calendar_month"] = {int(k): round(float(v), 4) for k, v in g["hasY"].items()}
    gy = p.groupby(p["date"].dt.year).agg(n=("ticker", "size"), hasY=("hasY", "mean"), hasY1=("hasY1", "mean"))
    print(gy.round(3).to_string())
    (EXP / "premise_cache_causes.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
