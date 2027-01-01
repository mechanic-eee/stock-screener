#!/usr/bin/env python3
"""premise_00_inventory.py — 전제 검증(한국 1부)의 출발점: 이미 있는 자료의 모양만 적는다. 네트워크 없음.

  python backtest/premise_00_inventory.py
"""
from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
EXP = ROOT / "exports"
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass


def show(path: Path, by: str = "ticker") -> None:
    if not path.exists():
        print(f"-- {path.name}: 없음")
        return
    df = pd.read_parquet(path)
    print(f"-- {path.relative_to(ROOT)}: {len(df):,}행 · 열 {list(df.columns)[:30]}")
    if "date" in df.columns:
        d = pd.to_datetime(df["date"])
        print(f"   날짜 {d.min().date()} ~ {d.max().date()}", end="")
        if by in df.columns:
            print(f" · 종목 {df[by].nunique():,}", end="")
        print()


def main() -> int:
    for rel in ("prices_kr.parquet", "prices_kr_delisted.parquet", "wopt_px_ext_kr.parquet", "wopt_bench.parquet",
                "options_panel_KR.parquet", "exit_ohlc_cache/tmsim/panel_KR.parquet", "exit_ohlc_cache/tmsim/ohlc_KR.parquet",
                "exit_ohlc_cache/struct_in/panel_KR_d08.parquet", "exit_ohlc_cache/struct_in/panel_KR_d15.parquet",
                "exit_ohlc_cache/struct_in/panel_KR_d22.parquet", "exit_ohlc_cache/ohlc_KR.parquet"):
        show(EXP / rel)
    p = pd.read_parquet(EXP / "exit_ohlc_cache/tmsim/panel_KR.parquet")
    print(p.dtypes.to_string())
    print(p.head(3).T.to_string())
    b = pd.read_parquet(EXP / "wopt_bench.parquet")
    print(b.groupby("market")["date"].agg(["min", "max", "size"]).to_string())
    o = pd.read_parquet(EXP / "exit_ohlc_cache/tmsim/ohlc_KR.parquet")
    print(o["kind"].value_counts().to_string())
    d = pd.read_parquet(EXP / "prices_kr_delisted.parquet")
    dd = d.groupby("ticker").agg(first=("date", "min"), last=("date", "max"), deli=("delisting_date", "first"))
    print("상폐 파일: 상폐 연도별 종목 수", pd.to_datetime(dd["deli"]).dt.year.value_counts().sort_index().to_dict())
    k = pd.read_parquet(EXP / "prices_kr.parquet")
    kk = k.groupby("ticker").agg(first=("date", "min"), last=("date", "max"), n=("date", "size"))
    print("prices_kr: 첫 봉 분포", pd.to_datetime(kk["first"]).dt.year.value_counts().sort_index().to_dict(),
          "마지막 봉", pd.to_datetime(kk["last"]).max())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
