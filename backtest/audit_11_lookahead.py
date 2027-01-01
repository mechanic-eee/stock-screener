#!/usr/bin/env python3
"""audit_11_lookahead.py — 월말 패널에 미래 정보가 섞였는지 직접 시험한다. 네트워크 없음(패널 모듈이 소켓을 막는다).

  A. 자르기 시험: 시세를 T에서 잘라 낸 뒤 같은 함수로 가격 패널을 다시 만들면 넘겨받은 패널의 그 날짜 행과 같은가
     (T 뒤의 봉이 한 줄이라도 영향을 주면 달라진다).
  B. 미국 재무: 패널의 fund_period(회계연도)가 T까지 실제로 공시돼 있었는가 — EDGAR 원본 캐시에서 그 연도 10-K의
     가장 이른 filed 날짜를 찾아 T와 견준다(B0 거래 전부 + 무작위 행).
  C. 한국 재무: fund_period 가 "다음 해 4월 1일부터" 규칙을 지키는가(전 행).
  D. 수정주가의 하한 통과: 패널의 close_T(오늘 기준 수정주가)와 당시 실제 거래 가격이 다른 종목에서,
     유동성 하한(1달러)이 당시 가격으로는 걸렸을 행이 있는가 — B0 미국 종목의 Yahoo 분할 이력으로 어림한다.
출력: exports/audit_lookahead.json
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
EXP = ROOT / "exports"
OPS = Path(os.environ.get("AUDIT_OPS_EXPORTS", str(EXP)))      # 재무 캐시 4개가 있는 exports 폴더(읽기 전용)
TM = EXP / "exit_ohlc_cache" / "tmsim_shipped"
RAW = EXP / "exit_ohlc_cache" / "audit_raw"
sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

import tmsim_panel as TP  # noqa: E402  (가져오면 소켓 연결이 막힌다)

out: dict = {}

# ------------------------------------------------------------------ A. 자르기 시험
COLS = ["pos", "bar_date", "stale_days", "close_T", "turnover20", "drawdown_pct", "_score_drawdown", "_score_atr_risk", "_val_atr_risk"]
for mk, picks in (("KR", ["2022-06-30", "2024-02-29", "2025-08-31", "2026-11-30"]), ("US", ["2017-06-30", "2020-03-31", "2023-10-31", "2026-11-30"])):
    series, meta, cal = TP.load_series(mk)
    shipped = pd.read_parquet(TM / f"panel_{mk}.parquet")
    shipped["date"] = pd.to_datetime(shipped["date"])
    rec = {}
    for Ts in picks:
        T = pd.Timestamp(Ts)
        cut = {t: s[s["date"] <= T].reset_index(drop=True) for t, s in series.items()}
        cut = {t: s for t, s in cut.items() if len(s)}
        re = TP.build_price_panel(mk, cut, meta, [T])
        a = shipped[shipped["date"] == T].sort_values("ticker").reset_index(drop=True)
        b = re.sort_values("ticker").reset_index(drop=True)
        same_keys = list(a["ticker"]) == list(b["ticker"])
        worst = {}
        if same_keys:
            for c in COLS:
                x, y = a[c], b[c]
                if pd.api.types.is_float_dtype(x):
                    xv, yv = x.to_numpy(dtype=float), y.to_numpy(dtype=float)
                    bad = ~((xv == yv) | (np.isnan(xv) & np.isnan(yv)))
                else:
                    bad = (x.astype(str) != y.astype(str)).to_numpy()
                if bad.any():
                    worst[c] = int(bad.sum())
        rec[Ts] = {"rows_shipped": int(len(a)), "rows_truncated_rebuild": int(len(b)), "same_tickers": bool(same_keys), "columns_differing": worst}
        print(f"[A {mk} {Ts}] 넘겨받은 {len(a)}행 · 자른 시세로 다시 만든 {len(b)}행 · 종목 같음 {same_keys} · 다른 열 {worst}", flush=True)
    out[f"A_truncation_{mk}"] = rec
    del series

# ------------------------------------------------------------------ B. 미국 재무의 공시일
p = pd.read_parquet(TM / "panel_US.parquet")
p["date"] = pd.to_datetime(p["date"])
f4 = p[[f"_score_{k}" for k in ("fundamental", "altman_z", "piotroski", "gross_profit")]].notna().all(axis=1)
tr = pd.read_csv(EXP / "tmsim_trades_US.csv", dtype={"ticker": str})
tr["date"] = pd.to_datetime(tr["signal"])
rows = tr[["ticker", "date"]].merge(p[["ticker", "date", "fund_period"]], on=["ticker", "date"], how="left").assign(src="B0")
rnd = p[f4].sample(400, random_state=3)[["ticker", "date", "fund_period"]].assign(src="random")
rows = pd.concat([rows, rnd], ignore_index=True)
cmap = json.loads((OPS / "edgar_cache" / "_cik_map.json").read_text(encoding="utf-8"))
memo: dict = {}


def facts(ticker: str):
    cik = cmap.get(ticker.upper())
    if not cik:
        return None
    if cik not in memo:
        cf = None
        for d in (OPS / "edgar_cache", OPS / "wopt_edgar_cache"):
            fp = d / f"CIK{cik}.json"
            if fp.exists():
                try:
                    cf = json.loads(fp.read_text(encoding="utf-8"))
                except Exception:  # noqa: BLE001
                    cf = None
                break
        memo[cik] = cf
    return memo[cik]


res = []
for r in rows.itertuples():
    cf = facts(r.ticker)
    if not cf or not isinstance(r.fund_period, str):
        res.append({"src": r.src, "ticker": r.ticker, "T": r.date, "status": "no_cache_or_period"})
        continue
    yr = r.fund_period[:4]
    node = (cf.get("facts", {}).get("us-gaap", {}) or {}).get("Assets")
    filed = []
    if node:
        for unit_rows in node["units"].values():
            for f in unit_rows:
                if f.get("fp") == "FY" and f.get("form") in ("10-K", "10-K/A") and str(f.get("end", ""))[:4] == yr and f.get("filed"):
                    filed.append(f["filed"])
    if not filed:
        res.append({"src": r.src, "ticker": r.ticker, "T": r.date, "status": "no_assets_fact_for_year"})
        continue
    first = pd.Timestamp(min(filed))
    res.append({"src": r.src, "ticker": r.ticker, "T": r.date, "status": "ok" if first <= r.date else "FILED_AFTER_T",
                "first_filed": first, "lag_days": int((r.date - first).days)})
rb = pd.DataFrame(res)
out["B_us_filing_dates"] = {s: {"n": int(len(g)), "status": g["status"].value_counts().to_dict(),
                                "lag_days_min": int(g["lag_days"].min()) if g["lag_days"].notna().any() else None,
                                "lag_days_median": float(g["lag_days"].median()) if g["lag_days"].notna().any() else None,
                                "lag_days_max": int(g["lag_days"].max()) if g["lag_days"].notna().any() else None,
                                "filed_within_3_days_before_T": int((g["lag_days"] <= 3).sum())} for s, g in rb.groupby("src")}
print("[B 미국 공시일] " + json.dumps(out["B_us_filing_dates"], ensure_ascii=False, default=str), flush=True)
bad = rb[rb["status"] == "FILED_AFTER_T"]
if len(bad):
    print(bad.to_string())

# ------------------------------------------------------------------ C. 한국 재무의 회계연도
k = pd.read_parquet(TM / "panel_KR.parquet")
k["date"] = pd.to_datetime(k["date"])
kk = k[k["fund_period"].notna()].copy()
py = pd.to_datetime(kk["fund_period"]).dt.year
allowed = np.where((kk["date"].dt.month >= 4), kk["date"].dt.year - 1, kk["date"].dt.year - 2)
out["C_kr_fiscal_year"] = {"rows_with_fundamentals": int(len(kk)), "period_after_allowed_year": int((py.to_numpy() > allowed).sum()),
                           "period_older_than_allowed": int((py.to_numpy() < allowed).sum()),
                           "lag_years_counts": pd.Series(allowed - py.to_numpy()).value_counts().sort_index().to_dict(),
                           "period_month_counts": pd.to_datetime(kk["fund_period"]).dt.month.value_counts().to_dict()}
print("[C 한국 회계연도] " + json.dumps(out["C_kr_fiscal_year"], ensure_ascii=False, default=str), flush=True)

# ------------------------------------------------------------------ D. 수정주가와 당시 가격(B0 미국 종목)
rows = []
for r in tr.itertuples():
    fp = RAW / f"us_{r.ticker}.parquet"
    if not fp.exists():
        continue
    d = pd.read_parquet(fp)
    if d.empty:
        continue
    d["date"] = pd.to_datetime(d["date"])
    T = pd.Timestamp(r.signal)
    before = d[d["date"] <= T]
    if before.empty:
        continue
    later = d[(d["date"] > T) & (d["splits"] > 0)]
    factor = float(np.prod(later["splits"])) if len(later) else 1.0      # 신호 뒤 분할의 누적(1주 → factor주)
    close_split_adj = float(before["close"].iloc[-1])                    # Yahoo Close = 분할만 수정
    actual = close_split_adj * factor                                    # 당시 실제 거래 가격(어림)
    rows.append({"ticker": r.ticker, "signal": r.signal, "split_factor_after": factor, "close_split_adjusted": close_split_adj,
                 "actual_price_then": actual, "adj_close_then": float(before["adj_close"].iloc[-1])})
dd = pd.DataFrame(rows)
out["D_us_price_floor"] = {"trades_checked": int(len(dd)), "with_split_after_signal": int((dd["split_factor_after"] != 1.0).sum()),
                           "reverse_split_after_signal": int((dd["split_factor_after"] < 1.0).sum()),
                           "actual_price_below_1usd": int((dd["actual_price_then"] < 1.0).sum()),
                           "adj_below_1_but_actual_above": int(((dd["adj_close_then"] < 1.0) & (dd["actual_price_then"] >= 1.0)).sum()),
                           "examples": dd[dd["split_factor_after"] != 1.0].round(4).to_dict(orient="records")[:12]}
print("[D 미국 가격 하한] " + json.dumps({k2: v for k2, v in out["D_us_price_floor"].items() if k2 != "examples"}, ensure_ascii=False), flush=True)
print(dd[dd["split_factor_after"] != 1.0].round(4).to_string())
(EXP / "audit_lookahead.json").write_text(json.dumps(out, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
