#!/usr/bin/env python3
"""premise_01_cache_inventory.py — 로컬 재무 캐시(DART 연간 보고서)의 모양: 어떤 회사의 어떤 연도가 있는가. 읽기만, 네트워크 없음.

  python backtest/premise_01_cache_inventory.py --src <운영 exports 폴더(읽기 전용)>

파일 이름(<corp_code>_<연도>.json 등)만 세고 내용은 몇 개만 열어 형식을 확인한다. 아무것도 쓰지 않는다(표준 출력만).
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", required=True)
    args = ap.parse_args()
    src = Path(args.src)
    cmap = json.loads((ROOT / "data" / "dart_corp_map.json").read_text(encoding="utf-8"))
    print(f"dart_corp_map: 종목 {len(cmap)}개")
    inv = {v: k for k, v in cmap.items()}
    for name in ("dart_cache", "wopt_dart_cache"):
        d = src / name
        if not d.exists():
            print(f"-- {name}: 없음")
            continue
        files = [p.name for p in d.iterdir() if p.is_file()]
        pat = Counter()
        years = defaultdict(set)
        other = []
        sizes = Counter()
        for f in files:
            m = re.fullmatch(r"(\d{8})_(\d{4})\.json", f)
            if m:
                pat["corp_year"] += 1
                years[m.group(1)].add(int(m.group(2)))
                continue
            m = re.fullmatch(r"(\d{8})_(\d{4})_(\d{5})\.json", f)
            if m:
                pat[f"corp_year_{m.group(3)}"] += 1
                continue
            other.append(f)
        print(f"-- {name}: 파일 {len(files)} · 형식 {dict(pat)} · 그 밖 {len(other)} {other[:8]}")
        if years:
            ycount = Counter(y for ys in years.values() for y in ys)
            print(f"   연간(corp_year) 회사 {len(years)} · 연도별 파일 수 {dict(sorted(ycount.items()))}")
            nper = Counter(len(ys) for ys in years.values())
            print(f"   회사당 연도 수 분포 {dict(sorted(nper.items()))}")
            mapped = sum(1 for c in years if c in inv)
            print(f"   corp_map 에 있는 회사 {mapped} / {len(years)}")
            # 빈 파일([] = 자료 없음) 비율
            empty = 0
            tot = 0
            for f in files[:4000]:
                if re.fullmatch(r"\d{8}_\d{4}\.json", f):
                    tot += 1
                    if (d / f).stat().st_size <= 4:
                        empty += 1
            print(f"   앞 {tot}개 가운데 빈 파일([] 등) {empty}")
            ex = next(f for f in files if re.fullmatch(r"\d{8}_\d{4}\.json", f) and (d / f).stat().st_size > 100)
            rep = json.loads((d / ex).read_text(encoding="utf-8"))
            print(f"   예: {ex[:3]}…json · 형 {type(rep).__name__} · 길이 {len(rep)} · 첫 항목 키 {list(rep[0].keys()) if isinstance(rep, list) and rep else None}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
