#!/usr/bin/env python3
"""exit_data.py — 출구 규칙 백테스트(2026-12-29)의 자료 층. 결과(수익·발동)는 여기서 만들지 않는다.

1. 진입 후보: 검증 패널(표본내 v1 + 순수 표본외)에서 실전 6신호 합성(L, 현행 가중치)을 다시 계산하고
   펀더 4신호가 모두 있는 종목만 날짜별로 순위를 매긴다(recommend.py 의 '펀더 결측' 게이트와 같다).
2. 수정 OHLC 조립: **패널이 쓴 수정종가 시계열을 기준**으로 삼고, 각 봉의 시가·고가·저가는 OHLC 원천
   (운영 DB 사본 읽기 전용 / 12-22 시세 연장분 / 새로 받은 것)의 **봉 안 비율**(시가÷종가 등)만 가져와 곱한다.
   → 종가 간 수익률은 패널의 전향수익률과 같고, DB 사본의 기업행위 단위 불연속(12-22 문서 §11-7)을 타지 않는다.
   → 전 구간이 분할·병합 수정 기준이다. 미국은 배당도 수정된 값이다(실제 화면의 손절가보다 배당만큼 느슨하다).
3. 캐시(exports/exit_ohlc_cache/, git 제외)를 읽어 종목별 배열로 돌려준다.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
EXP = ROOT / "exports"
CACHE = EXP / "exit_ohlc_cache"
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

L_KEYS = ["drawdown", "atr_risk", "fundamental", "altman_z", "piotroski", "gross_profit"]
FUND4 = ["fundamental", "altman_z", "piotroski", "gross_profit"]
KR_CLEAN_START = pd.Timestamp("2022-06-30")     # 그 전 KR 코호트는 상폐 종목뿐이라 판정에서 뺀다
OOS_START = pd.Timestamp("2025-03-31")
RANK_DEPTH = 80                                  # 날짜별로 OHLC를 준비해 두는 순위 깊이(ATR 게이트 탈락분 여유)
STALE_DAYS = 7                                   # 신호 봉이 분기말보다 이만큼 넘게 낡았으면 진입하지 않는다


def l_weights() -> np.ndarray:
    import wopt_lib as L

    return L.registry_weights(L_KEYS)


def candidates(market: str) -> pd.DataFrame:
    """날짜별 순위표. 열: ticker, date, sample(IS|OOS), L, fund4, rank(펀더 4신호가 있는 종목 안에서, 1 = 최고),
    n_fund4, n_cohort, fwd_60/120/250(패널의 종가 기준 전향수익률 — 대조용)."""
    import wopt_lib as L

    a = pd.read_parquet(EXP / f"validation_panel_{market}_v1.parquet")
    b = pd.read_parquet(EXP / f"wopt_oos_panel_{market}.parquet")
    a["sample"], b["sample"] = "IS", "OOS"
    keep = ["ticker", "date", "sample"] + [f"_score_{k}" for k in L_KEYS] + ["fwd_60", "fwd_120", "fwd_250"]
    df = pd.concat([a[keep], b[keep]], ignore_index=True)
    df["date"] = pd.to_datetime(df["date"])
    if market == "KR":
        df = df[df["date"] >= KR_CLEAN_START]
    S = df[[f"_score_{k}" for k in L_KEYS]].to_numpy(dtype=float)
    df["L"] = L.composite(S, l_weights())
    df["fund4"] = df[[f"_score_{k}" for k in FUND4]].notna().all(axis=1).to_numpy()
    df["n_cohort"] = df.groupby("date")["ticker"].transform("size")
    df["n_fund4"] = df.groupby("date")["fund4"].transform("sum").astype(int)
    df = df[df["fund4"] & df["L"].notna()].sort_values(["date", "L", "ticker"], ascending=[True, False, True])
    df["rank"] = df.groupby("date").cumcount() + 1
    return df.drop(columns=[f"_score_{k}" for k in L_KEYS]).reset_index(drop=True)


def calendar(market: str) -> pd.DatetimeIndex:
    """시장 달력 = 벤치마크(KS11 / ^GSPC) 거래일. 12-22 검증과 같은 파일."""
    b = pd.read_parquet(EXP / "wopt_bench.parquet")
    b = b[b["market"] == market]
    return pd.DatetimeIndex(sorted(pd.to_datetime(b["date"]).unique()))


def bench_close(market: str) -> pd.Series:
    b = pd.read_parquet(EXP / "wopt_bench.parquet")
    b = b[b["market"] == market].sort_values("date")
    return pd.Series(b["close"].astype(float).values, index=pd.to_datetime(b["date"].values))


# --------------------------------------------------------------------------- #
# 수정 OHLC 조립 (순수 함수 — tests/test_exit_sim.py 가 손으로 만든 값으로 확인한다)
# --------------------------------------------------------------------------- #
def assemble(old: pd.DataFrame, raw: pd.DataFrame | None, ext: pd.DataFrame | None = None,
             ext_px: str = "close") -> pd.DataFrame:
    """한 종목의 수정 OHLC.

    old  [date, adj_close, volume]            패널이 쓴 수정종가(기준 시계열)
    raw  [date, open, high, low, close]       같은 날짜들의 OHLC 원천(단위는 날마다 달라도 된다 — 비율만 쓴다)
    ext  [date, open, high, low, close, (adj_close), volume]  기준 시계열이 끝난 뒤의 연장분.
         겹치는 마지막 날짜의 (기준 종가 ÷ ext[ext_px]) 로 이어 붙인다(wopt_oos_panel.load_linked 와 같은 방식).
    반환 [date, open, high, low, close, volume, kind]  kind: ohlc | halt(시가·고가·저가가 0/빈칸 = 거래 없음) |
         closeonly(OHLC 원천에 그 날짜가 없음 → 시가=고가=저가=종가)
    """
    o = old.dropna(subset=["adj_close"]).copy()
    o["date"] = pd.to_datetime(o["date"])
    o = o[o["adj_close"].astype(float) > 0].drop_duplicates("date").sort_values("date")
    out = pd.DataFrame({"date": o["date"].values, "close": o["adj_close"].astype(float).values,
                        "volume": o["volume"].astype(float).values})
    parts = [_with_ratios(out, raw, "close")]
    if ext is not None and len(ext) and len(out):
        e = ext.copy()
        e["date"] = pd.to_datetime(e["date"])
        e = e[np.isfinite(e[ext_px].astype(float)) & (e[ext_px].astype(float) > 0)].drop_duplicates("date").sort_values("date")
        common = np.intersect1d(out["date"].values, e["date"].values)
        if len(common):
            dstar = common.max()
            factor = float(out.loc[out["date"] == dstar, "close"].iloc[0]) / float(e.loc[e["date"] == dstar, ext_px].iloc[0])
            new = e[e["date"] > out["date"].iloc[-1]]
            if len(new) and factor > 0:
                base = pd.DataFrame({"date": new["date"].values, "close": new[ext_px].astype(float).values * factor,
                                     "volume": new["volume"].astype(float).values})
                parts.append(_with_ratios(base, new, "close"))
    return pd.concat(parts, ignore_index=True)


def _with_ratios(base: pd.DataFrame, raw: pd.DataFrame | None, raw_close: str) -> pd.DataFrame:
    out = base.copy()
    c = out["close"].to_numpy(dtype=float)
    if raw is None or not len(raw):
        out["open"], out["high"], out["low"], out["kind"] = c, c, c, "closeonly"
        return out[["date", "open", "high", "low", "close", "volume", "kind"]]
    r = raw.copy()
    r["date"] = pd.to_datetime(r["date"])
    r = r.drop_duplicates("date").set_index("date").reindex(pd.DatetimeIndex(out["date"].values))
    ro, rh, rl, rc = (pd.to_numeric(r[k], errors="coerce").to_numpy(dtype=float) for k in ("open", "high", "low", raw_close))
    have = np.isfinite(rc) & (rc > 0)
    ok = have & np.isfinite(ro) & np.isfinite(rh) & np.isfinite(rl) & (ro > 0) & (rh > 0) & (rl > 0)
    with np.errstate(invalid="ignore", divide="ignore"):
        op = np.where(ok, c * ro / rc, c)
        hi = np.where(ok, c * np.fmax(np.fmax(rh, ro), rc) / rc, c)      # 운영 build_series 와 같이 고가 ≥ 시가·종가
        lo = np.where(ok, c * np.fmin(np.fmin(rl, ro), rc) / rc, c)
    out["open"], out["high"], out["low"] = op, hi, lo
    out["kind"] = np.where(ok, "ohlc", np.where(have, "halt", "closeonly"))
    return out[["date", "open", "high", "low", "close", "volume", "kind"]]


# --------------------------------------------------------------------------- #
# 캐시
# --------------------------------------------------------------------------- #
class Series:
    """한 종목의 거래된 봉(halt 제외)과 ATR. 전부 numpy 배열, 오래된 것부터."""

    __slots__ = ("ticker", "dates", "open", "high", "low", "close", "volume", "closeonly", "atr14", "atr22")

    def __init__(self, ticker: str, g: pd.DataFrame):
        from screener.indicators import atr

        g = g[g["kind"] != "halt"]
        self.ticker = ticker
        self.dates = g["date"].to_numpy(dtype="datetime64[ns]")
        self.open, self.high, self.low, self.close, self.volume = (
            g[k].to_numpy(dtype=float) for k in ("open", "high", "low", "close", "volume"))
        self.closeonly = (g["kind"] == "closeonly").to_numpy()
        h, l, c = (pd.Series(x) for x in (self.high, self.low, self.close))
        self.atr14 = atr(h, l, c, 14).to_numpy(dtype=float)       # 운영 ATR(Wilder 14) — screener.indicators.atr 그대로
        self.atr22 = atr(h, l, c, 22).to_numpy(dtype=float)


def load_cache(market: str) -> tuple[dict[str, Series], dict]:
    path = CACHE / f"ohlc_{market}.parquet"
    if not path.exists():
        raise SystemExit(f"캐시 없음: {path} — 먼저 backtest/exit_fetch_ohlc.py 를 돌린다")
    df = pd.read_parquet(path)
    df["date"] = pd.to_datetime(df["date"])
    series = {t: Series(t, g) for t, g in df.sort_values(["ticker", "date"]).groupby("ticker", sort=False)}
    meta_path = CACHE / f"meta_{market}.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else {}
    return series, meta


# --------------------------------------------------------------------------- #
# 진입 집합 (사전 등록 §1)
# --------------------------------------------------------------------------- #
ATR_GATE_PCT = 8.0        # recommend.py apply_gates 의 ATR% 상한(운영 ATR = OHLC true range, Wilder 14)
ENTRY_WAIT = 5            # 신호 뒤 이 시장 거래일 안에 봉이 없으면(거래정지) 진입하지 않는다
N_MAX = 30


def select_entries(market: str, cand: pd.DataFrame, series: dict[str, Series], cal: pd.DatetimeIndex,
                   n_max: int = N_MAX) -> tuple[pd.DataFrame, pd.DataFrame]:
    """날짜별로 순위를 따라 내려가며 게이트를 통과한 앞의 n_max 종목. 결과(수익)는 보지 않는다.

    반환 (entries, audit). entries 의 sel = 그 날짜에서 뽑힌 순서(1..n_max) → 상위 15 = sel ≤ 15.
    audit = 날짜별로 무엇이 몇 개 빠졌는지(시세 없음·신호 봉 낡음·ATR 게이트·진입 봉 없음)."""
    calv = cal.values
    rows, audit = [], []
    for (T, smp), g in cand.groupby(["date", "sample"], sort=True):
        cp = int(np.searchsorted(calv, np.datetime64(T), side="right")) - 1
        a = {"market": market, "date": T, "sample": smp, "n_cohort": int(g["n_cohort"].iloc[0]),
             "n_fund4": int(g["n_fund4"].iloc[0]), "no_series": 0, "stale": 0, "atr_gate": 0, "no_entry": 0,
             "taken": 0, "depth": 0}
        for r in g.itertuples():
            if a["taken"] >= n_max:
                break
            a["depth"] = int(r.rank)
            s = series.get(r.ticker)
            si = -1 if s is None else int(np.searchsorted(s.dates, np.datetime64(T), side="right")) - 1
            if si < 60:                                   # 시세가 없거나 ATR을 낼 만큼 길지 않다
                a["no_series"] += 1
                continue
            if (T - pd.Timestamp(s.dates[si])).days > STALE_DAYS:
                a["stale"] += 1
                continue
            atr = float(s.atr14[si])
            atr_pct = atr / s.close[si] * 100.0
            if not (atr_pct <= ATR_GATE_PCT):
                a["atr_gate"] += 1
                continue
            ei = si + 1
            if ei >= len(s.dates) or cp + ENTRY_WAIT >= len(calv) or s.dates[ei] > calv[cp + ENTRY_WAIT]:
                a["no_entry"] += 1
                continue
            a["taken"] += 1
            rows.append({"market": market, "date": T, "sample": smp, "ticker": r.ticker, "rank": int(r.rank),
                         "sel": a["taken"], "L": float(r.L), "si": si, "ei": ei, "cp": cp,
                         "signal_date": pd.Timestamp(s.dates[si]), "entry_date": pd.Timestamp(s.dates[ei]),
                         "atr": atr, "atr_pct": atr_pct, "signal_close": float(s.close[si]),
                         "entry_open": float(s.open[ei]), "entry_closeonly": bool(s.closeonly[ei]),
                         "fwd_60": r.fwd_60, "fwd_120": r.fwd_120, "fwd_250": r.fwd_250})
        audit.append(a)
    return pd.DataFrame(rows), pd.DataFrame(audit)
