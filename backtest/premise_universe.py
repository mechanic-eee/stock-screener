#!/usr/bin/env python3
"""premise_universe.py — 전제 검증(한국 1부)의 모집단: 지금 상장된 코스피·코스닥 전 종목 + 2021년 이후 상장폐지 종목.

네트워크: 거래소 공개 목록 두 개뿐이다(FinanceDataReader `StockListing("KRX")`, `StockListing("KRX-DELISTING")`).
키·개인정보 없음. 받은 원본 목록은 --data 폴더(git 밖)에 저장하고, 다시 부르면 저장된 것을 읽는다(--refresh 로만 다시 받는다).

  python backtest/premise_universe.py --data <큰 자료 폴더>

종목 유형은 운영과 같은 함수(screener.data.universe._classify_kr)로 나누고 두 가지를 더한다(아래 share_type).
보통주만 남기고 ETF·ETN·스팩·우선주는 뺀다. 시가총액 하한은 두지 않는다
(기존 시세 파일은 2026년 시총 1,000억 원 이상만 담아 미래 참조였다).

출력: <data>/universe/listing_raw.parquet · delisting_raw.parquet · universe.parquet
      exports/premise_universe_summary.json (개수 요약만 — 종목별 표는 premise_bars.py 가 만든다)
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
sys.path.insert(0, str(ROOT / "src"))
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

from screener.data.universe import _classify_kr  # noqa: E402

DELIST_FROM = "2021-01-01"      # 이 날짜 뒤에 폐지된 종목만 본다(연구 창은 2022-06-30부터)
_CODE = re.compile(r"\d{4}[0-9A-HJ-NP-TV-Z][0-9KLMN]$")   # screener.data.prices._KR_STOCK 과 같은 식


def share_type(code: str, name: str) -> str:
    """운영의 이름 기준 분류(_classify_kr)에 두 가지를 더한다(운영 분류가 놓치는 경우).
    · 이름에 '기업인수목적'이 있으면 스팩('스팩'이라는 말이 없는 스팩).
    · 종목코드 끝자리가 0이 아니면 우선주(거래소 규칙: 보통주 코드는 0으로 끝난다). 예: '○○우(전환)'"""
    t = _classify_kr(name)
    if t != "common":
        return t
    if "기업인수목적" in (name or ""):
        return "spac"
    if not str(code).endswith("0"):
        return "preferred"
    return "common"


def fetch_listings(udir: Path, refresh: bool) -> tuple[pd.DataFrame, pd.DataFrame]:
    lp, dp = udir / "listing_raw.parquet", udir / "delisting_raw.parquet"
    if lp.exists() and dp.exists() and not refresh:
        return pd.read_parquet(lp), pd.read_parquet(dp)
    import FinanceDataReader as fdr

    lst = fdr.StockListing("KRX")
    de = fdr.StockListing("KRX-DELISTING")
    udir.mkdir(parents=True, exist_ok=True)
    for df, fp in ((lst, lp), (de, dp)):
        out = df.copy()
        for c in out.columns:                     # parquet 저장용: 섞인 형은 문자열로
            if out[c].dtype == object:
                out[c] = out[c].astype(str)
        out.to_parquet(fp, index=False)
    return pd.read_parquet(lp), pd.read_parquet(dp)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True, help="큰 자료 폴더(git 밖)")
    ap.add_argument("--refresh", action="store_true")
    args = ap.parse_args()
    udir = Path(args.data) / "universe"
    lst, de = fetch_listings(udir, args.refresh)
    print(f"상장 목록 {len(lst)}행 · 열 {list(lst.columns)}", flush=True)
    print(f"폐지 목록 {len(de)}행 · 열 {list(de.columns)}", flush=True)

    # ---- 지금 상장된 종목
    lst = lst[lst["Market"].isin(["KOSPI", "KOSDAQ", "KOSDAQ GLOBAL"])].copy()
    live = pd.DataFrame({"ticker": lst["Code"].astype(str).str.zfill(6), "name": lst["Name"].fillna("").astype(str),
                         "market": lst["Market"].astype(str)})
    for src, dst in (("Marcap", "marcap_now"), ("Stocks", "shares_now"), ("Dept", "dept"), ("ListingDate", "listing_date")):
        if src in lst.columns:
            live[dst] = lst[src].values
    live["share_type"] = [share_type(c, n) for c, n in zip(live["ticker"], live["name"])]
    live["share_type_ops"] = [_classify_kr(n) for n in live["name"]]
    live["status"] = "listed"
    live["delisting_date"] = pd.NaT
    live["delist_reason"] = None

    # ---- 폐지 종목
    de = de.copy()
    de["DelistingDate"] = pd.to_datetime(de["DelistingDate"], errors="coerce")
    de["ListingDate"] = pd.to_datetime(de.get("ListingDate"), errors="coerce")
    de["Symbol"] = de["Symbol"].astype(str).str.zfill(6)
    win = de[(de["DelistingDate"] >= DELIST_FROM) & de["Market"].isin(["KOSPI", "KOSDAQ"])].copy()
    n_all_types = len(win)
    if "SecuGroup" in win.columns:
        win = win[win["SecuGroup"] == "주권"]
    win = win[win["Symbol"].map(lambda c: bool(_CODE.match(c)))]
    win = win.sort_values("DelistingDate").drop_duplicates("Symbol", keep="last")
    relisted = win["Symbol"].isin(set(live["ticker"]))          # 이전상장 등: 지금도 같은 코드로 거래된다
    dead = win[~relisted]
    gone = pd.DataFrame({"ticker": dead["Symbol"].values, "name": dead["Name"].fillna("").astype(str).values,
                         "market": dead["Market"].astype(str).values, "listing_date": dead["ListingDate"].values,
                         "delisting_date": dead["DelistingDate"].values,
                         "delist_reason": dead["Reason"].astype(str).values if "Reason" in dead.columns else None})
    gone["share_type"] = [share_type(c, n) for c, n in zip(gone["ticker"], gone["name"])]
    gone["share_type_ops"] = [_classify_kr(n) for n in gone["name"]]
    gone["status"] = "delisted"

    uni = pd.concat([live, gone], ignore_index=True)
    uni["listing_date"] = pd.to_datetime(uni["listing_date"], errors="coerce")
    # ---- 기존 파일에 있는가
    old_live = set(pd.read_parquet(EXP / "prices_kr.parquet", columns=["ticker"])["ticker"].unique())
    old_deli = set(pd.read_parquet(EXP / "prices_kr_delisted.parquet", columns=["ticker"])["ticker"].unique())
    uni["in_old_live"] = uni["ticker"].isin(old_live)
    uni["in_old_delisted"] = uni["ticker"].isin(old_deli)
    uni.to_parquet(udir / "universe.parquet", index=False)

    com = uni[uni["share_type"] == "common"]
    by_year = (com[com["status"] == "delisted"].assign(y=lambda d: pd.to_datetime(d["delisting_date"]).dt.year)
               .groupby("y").agg(n=("ticker", "size"), in_old=("in_old_delisted", "sum")))
    summary = {
        "listed_rows": int(len(live)), "listed_by_type": live["share_type"].value_counts().to_dict(),
        "listed_common_by_market": live[live["share_type"] == "common"]["market"].value_counts().to_dict(),
        "delisted_since": DELIST_FROM, "delisting_rows_in_window_all_types": int(n_all_types),
        "delisted_stock_rows": int(len(win)), "still_listed_under_same_code": int(relisted.sum()),
        "delisted_by_type": gone["share_type"].value_counts().to_dict(),
        "delisted_common_by_year": {int(y): {"n": int(r.n), "in_old_file": int(r.in_old)} for y, r in by_year.iterrows()},
        "old_live_file_tickers": len(old_live), "old_live_not_in_listing_now": int(len(old_live - set(live["ticker"]))),
        "old_live_not_common_now": int(len(old_live - set(com["ticker"]))),
        "old_delisted_file_tickers": len(old_deli), "old_delisted_not_common_delisted_now": int(len(old_deli - set(com["ticker"]))),
        "reclassified_vs_ops_name_rule": int((uni["share_type"] != uni["share_type_ops"]).sum()),
        "common_total": int(len(com)), "common_listed": int((com["status"] == "listed").sum()),
        "common_delisted": int((com["status"] == "delisted").sum()),
    }
    (EXP / "premise_universe_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=1), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
