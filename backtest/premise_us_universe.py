#!/usr/bin/env python3
"""premise_us_universe.py — 전제 검증(미국)의 모집단: 저장소의 미국 시세 파일에 있는 **보통주 전부**.

  python backtest/premise_us_universe.py --data <큰 자료 폴더> --db <운영 DB(읽기 전용)> --src <재무 캐시가 있는 exports 폴더(읽기 전용)>
         [--no-listing]   # 지금의 공개 상장 목록을 받지 않는다(네트워크 없음)

무엇을 읽나
  · exports/prices_us.parquet — 2026-05 ~ 06에 운영 DB에서 내보낸 수정종가·거래량(2016-06-01부터). **그때 상장돼 있던 종목만** 있다
    (상장폐지 종목 없음). ETF·펀드·스팩·워런트도 섞여 있다.
  · 운영 DB의 tickers 표(읽기 전용, `mode=ro&immutable=1`): 종목 유형(security_type). 운영의 분류 함수
    (screener.data.universe._classify_us)가 2026-06-28에 매긴 값이다. **보통주(common)만** 모집단에 넣는다.
  · exports/wopt_px_ext_us.parquet — 2026-12-21까지의 연장분(12-22 검증이 받은 것). 연장분이 없는 종목은 2026-06-26 뒤에 원천에서 사라진 종목이다.
  · <src>/edgar_cache/_cik_map.json — 종목코드 → SEC 회사 번호(CIK). 2026-08에 저장된 표. 이름만 읽는다.
  · (네트워크, 키·개인정보 없음) 거래소 공개 상장 목록 — screener.data.universe.list_us(). 지금도 상장돼 있는지 표시하는 데만 쓴다.
    받은 원본은 <data>/us_universe/listing_raw.parquet 에 두고 다시 부르면 그것을 읽는다.

출력: <data>/us_universe/universe.parquet (종목별: 유형·첫 봉·마지막 봉·봉 수·연장분·CIK·지금 상장 여부)
      exports/premise_us_universe_summary.json (개수 요약만)
"""
from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path

import pandas as pd

import premise_us_lib as PL


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=None)
    ap.add_argument("--db", required=True)
    ap.add_argument("--src", required=True)
    ap.add_argument("--no-listing", action="store_true")
    args = ap.parse_args()
    data = PL.data_dir(args.data)
    udir = data / "us_universe"
    udir.mkdir(parents=True, exist_ok=True)

    px = pd.read_parquet(PL.EXP / "prices_us.parquet", columns=["ticker", "date"])
    px["date"] = pd.to_datetime(px["date"])
    g = px.groupby("ticker")["date"].agg(first_bar="min", last_bar="max", n_bars="size").reset_index()
    file_end = px["date"].max()
    del px
    ext = pd.read_parquet(PL.EXP / "wopt_px_ext_us.parquet", columns=["ticker", "date"])
    ext["date"] = pd.to_datetime(ext["date"])
    e = ext.groupby("ticker")["date"].agg(ext_last="max", ext_rows="size").reset_index()
    ext_end = ext["date"].max()
    del ext

    con = sqlite3.connect(f"file:{Path(args.db).as_posix()}?mode=ro&immutable=1", uri=True)
    tk = pd.read_sql_query("SELECT ticker, name, security_type FROM tickers WHERE market='US'", con)
    con.close()
    uni = g.merge(tk, on="ticker", how="left").merge(e, on="ticker", how="left")
    uni["security_type"] = uni["security_type"].fillna("unknown")
    uni["ext_rows"] = uni["ext_rows"].fillna(0).astype(int)
    uni["truncated"] = uni["first_bar"] <= (PL.OLD_START + pd.Timedelta(days=4))       # 파일의 시작에 걸려 이력이 잘린 종목
    uni["to_file_end"] = uni["last_bar"] == file_end
    uni["vanished"] = uni["to_file_end"] & (uni["ext_rows"] == 0)                       # 2026-06-26 뒤 원천에서 사라짐
    cmap = json.loads((Path(args.src) / "edgar_cache" / "_cik_map.json").read_text(encoding="utf-8"))
    uni["cik"] = [cmap.get(str(t).upper()) for t in uni["ticker"]]

    listed = None
    lp = udir / "listing_raw.parquet"
    if lp.exists():
        listed = pd.read_parquet(lp)
    elif not args.no_listing:
        try:
            from screener.data.universe import list_us

            listed = pd.DataFrame(list_us())[["ticker", "name", "security_type"]]
            listed.to_parquet(lp, index=False)
        except Exception as ex:  # noqa: BLE001 — 목록을 못 받아도 모집단은 만든다
            print(f"  공개 상장 목록을 받지 못했다: {type(ex).__name__}", flush=True)
    if listed is not None:
        now = dict(zip(listed["ticker"], listed["security_type"]))
        uni["listed_now"] = uni["ticker"].isin(now.keys())
        uni["type_now"] = uni["ticker"].map(now)
    else:
        uni["listed_now"], uni["type_now"] = pd.NA, None
    uni = uni.sort_values("ticker").reset_index(drop=True)
    uni.to_parquet(udir / "universe.parquet", index=False)

    c = uni[uni["security_type"] == "common"]
    summary = {
        "price_file": {"tickers": int(len(uni)), "first_bar": str(uni["first_bar"].min().date()), "last_bar": str(file_end.date()),
                       "by_security_type": {str(k): int(v) for k, v in uni["security_type"].value_counts().items()}},
        "common": {
            "tickers": int(len(c)), "to_file_end": int(c["to_file_end"].sum()),
            "truncated_at_file_start": int(c["truncated"].sum()),
            "first_bar_year": {int(k): int(v) for k, v in c["first_bar"].dt.year.value_counts().sort_index().items()},
            "with_extension_to": str(ext_end.date()), "with_extension": int((c["ext_rows"] > 0).sum()),
            "extension_to_end": int((c["ext_last"] == ext_end).sum()),
            "vanished_after_file_end": int(c["vanished"].sum()),
            "with_cik": int(c["cik"].notna().sum()), "without_cik": int(c["cik"].isna().sum()),
            "distinct_cik": int(c["cik"].nunique()),
        },
        "delisted_names_in_source": 0,
        "note": "시세 파일은 2026-05 ~ 06에 상장돼 있던 종목만 담는다. 그 전에 상장폐지된 종목은 없다.",
    }
    if listed is not None:
        summary["listing_now"] = {"rows": int(len(listed)), "common_in_universe_still_listed": int(c["listed_now"].sum()),
                                  "common_in_universe_not_listed_now": int((~c["listed_now"].astype(bool)).sum()),
                                  "common_type_changed": int((c["listed_now"].astype(bool) & (c["type_now"] != "common")).sum())}
    (PL.EXP / "premise_us_universe_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=1), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
