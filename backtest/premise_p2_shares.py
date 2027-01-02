#!/usr/bin/env python3
"""premise_p2_shares.py — 전제 검증(한국 2부): 받은 주식수가 패널의 얼마를 덮는가(개수만). 네트워크 없음.

  python backtest/premise_p2_shares.py --data <큰 자료 폴더> --new-cache <새 재무 캐시 폴더>

주식수(사업보고서의 '주식의 총수 현황')는 가치 지표와 시점 고정 시가총액에 필요하다. 수집이 끝나지 않았으므로(하루 요청 한도)
이번에는 **있는 비율만** 센다: (종목, 회계연도) 기준, 풀의 행 기준(모집단별), 어떤 종목이 먼저 받아졌는지.

출력: exports/premise_p2_shares.json
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

import numpy as np
import pandas as pd

import premise_lib as PL


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=None)
    ap.add_argument("--new-cache", required=True)
    args = ap.parse_args()
    data = PL.data_dir(args.data)
    sh = Path(args.new_cache) / "shares"
    cmap = json.loads((PL.ROOT / "data" / "dart_corp_map.json").read_text(encoding="utf-8"))
    have, empty = set(), set()
    fields = None
    for p in sh.iterdir():
        m = re.fullmatch(r"(\d{8})_(\d{4})\.json", p.name)
        if not m:
            continue
        k = (m.group(1), int(m.group(2)))
        if p.stat().st_size > 4:
            have.add(k)
            if fields is None:
                rows = json.loads(p.read_text(encoding="utf-8"))
                fields = sorted(rows[0].keys()) if rows else []
                kinds = [r.get("se") for r in rows]
        else:
            empty.add(k)
    out = {"share_files_saved": len(have), "share_files_no_data": len(empty), "companies": len({c for c, _ in have}),
           "by_year": {int(y): int(n) for y, n in pd.Series([y for _, y in have]).value_counts().sort_index().items()},
           "fields_in_file": fields, "row_kinds_example": kinds}
    plan = pd.read_csv(data / "universe" / "fetch_universe.csv", dtype={"ticker": str, "corp_code": str})
    need = sum(len(str(x).split()) for x in plan["share_years"].fillna("")) + sum(len(str(x).split()) for x in plan["share_years_prev"].fillna(""))
    out["planned_share_company_years"] = int(need)
    out["fetched_share_of_plan"] = round(len(have | empty) / need, 4)
    rows = {}
    for line in PL.LINES:
        f = PL.load_feat(data, line, with_fund=False)
        f["corp"] = f["ticker"].map(cmap)
        f["has_sh"] = [(c, int(y)) in have for c, y in zip(f["corp"], f["Y"])]
        g = f[f["gate"]]
        rec = {"gated_rows_with_share_count": round(float(g["has_sh"].mean()), 4), "tickers_with_any": int(g.loc[g["has_sh"], "ticker"].nunique()),
               "tickers": int(g["ticker"].nunique())}
        for u in PL.UNIVERSES:
            m = PL.universe_mask(g["dd"].to_numpy(), u)
            rec[u] = round(float(g.loc[m, "has_sh"].mean()), 4)
        rec["turnover_median_with_bn"] = round(float(g.loc[g["has_sh"], "turnover20"].median() / 1e9), 2)
        rec["turnover_median_without_bn"] = round(float(g.loc[~g["has_sh"], "turnover20"].median() / 1e9), 2)
        rows[line] = rec
    out["panel_coverage"] = rows
    (PL.EXP / "premise_p2_shares.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
