#!/usr/bin/env python3
"""attr_run_all.py — 수익 분해(2027-01-01) 전체를 순서대로 다시 돌린다. 계획서: exports/attr_plan_2027-01-01.md (보정 1 포함)

  python backtest/attr_run_all.py --db <운영 screener.db(읽기 전용)>      # 보조 OHLC부터 전부 (약 40분)
  python backtest/attr_run_all.py                                        # 보조 OHLC가 이미 있으면 DB 없이 (약 35분)
  python backtest/attr_run_all.py --seeds 200 --seeds-other 100          # 무작위 시드를 줄여 빠르게

순서(한 번에 하나씩 — 겹쳐 돌리지 않는다):
  (attr_ohlc) → attr_verify → attr_waterfall → attr_invested → attr_positions → attr_premise → attr_market_ew → attr_stops → attr_acct_lines → attr_profit → attr_tables
입력
  - 계좌 연구가 만든 exports/exit_ohlc_cache/tmsim/{panel,ohlc}_{KR,US}.parquet
  - 독립 검증이 만든 것(같은 폴더 구조로 복사해 둔다): exports/exit_ohlc_cache/attr/mid/panel_KR_d{08,15,22}.parquet · panel_US_d15.parquet
    (진입일을 옮긴 패널 — audit_15_midmonth.py), exports/exit_ohlc_cache/attr/us_IDX_SP500TR.parquet(S&P 500 총수익지수 — audit_05_fetch_independent.py --what index)
  - 12-29 캐시(exports/exit_ohlc_cache/entries.parquet, ohlc_*.parquet), exports/prices_*.parquet, wopt_px_ext_*.parquet, wopt_bench.parquet, options_panel_*.parquet
  이 스크립트들은 네트워크를 쓰지 않는다.
시뮬레이터(tmsim_*.py)가 고쳐지면 이 한 줄로 전부 다시 나온다. attr_verify 가 불일치를 내면 거기서 멈춘다.
"""
from __future__ import annotations

import argparse
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent


def run(args: list[str]) -> None:
    t0 = time.time()
    print(f"\n=== {' '.join(args)}", flush=True)
    r = subprocess.run([sys.executable, str(HERE / args[0]), *args[1:]], stdin=subprocess.DEVNULL)
    if r.returncode != 0:
        raise SystemExit(f"{args[0]} 실패(종료 코드 {r.returncode}) — 여기서 멈춘다")
    print(f"=== {args[0]} {time.time() - t0:.0f}s", flush=True)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=None, help="운영 screener.db (읽기 전용). 주면 보조 OHLC를 다시 만든다")
    ap.add_argument("--seeds", type=int, default=1000, help="주 줄의 무작위 시드 수")
    ap.add_argument("--seeds-other", type=int, default=300, help="나머지 줄의 무작위 시드 수")
    a = ap.parse_args()
    ext = HERE.parent / "exports" / "exit_ohlc_cache" / "attr"
    if a.db:
        for mk in ("KR", "US"):
            run(["attr_ohlc.py", "--market", mk, "--db", a.db])
    elif not (ext / "ohlc_ext_KR.parquet").exists() or not (ext / "ohlc_ext_US.parquet").exists():
        raise SystemExit("보조 OHLC가 없다 — --db <운영 screener.db> 를 준다")
    run(["attr_verify.py"])
    run(["attr_waterfall.py", "--seeds", str(a.seeds), "--seeds-other", str(a.seeds_other)])
    run(["attr_invested.py"])
    run(["attr_positions.py"])
    run(["attr_premise.py"])
    run(["attr_market_ew.py"])
    run(["attr_stops.py"])
    run(["attr_acct_lines.py"])
    run(["attr_profit.py"])
    run(["attr_tables.py"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
