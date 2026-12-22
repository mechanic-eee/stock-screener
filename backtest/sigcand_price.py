#!/usr/bin/env python3
"""sigcand 1군 — 가격 파생 후보(모멘텀·52주고가·MAX·변동성·베타·왜도·낙폭기간·Amihud 등)의 PIT IC.

패널(validation_panel_*_v1)의 각 (ticker, T)에 대해 T 이하 종가·거래량만으로 후보 원값을 계산하고
(pos = build_panel이 쓴 정렬 인덱스 — 전향수익률 재계산으로 정렬 일치를 검증), per-date IC와
현행 합성점수·ATR 통제 잔차 IC를 낸다.

출력: exports/sigcand_feat_price_{KR,US}.parquet (ticker, date, 후보 원값)
      exports/sigcand_results_price.csv (시장×표본×후보 통계)
      exports/sigcand_price_results.md (표)

Usage: python backtest/sigcand_price.py
"""
from __future__ import annotations

import numpy as np
import pandas as pd

import sigcand_common as C
from composite_decile_backtest import load_prices  # noqa: E402  (기존 로더 재사용)

FEATS = ["mom_12_1", "mom_6_1", "high52_prox", "rev_1m", "max_1m", "rvol_60", "rvol_250", "dvol_250",
         "beta_250", "ivol_250", "skew_250", "dd_days", "dd_speed", "amihud_250", "turn_trend",
         "ma200_gap", "log_turnover"]
CONTROL_RAW = ["atr_pct"]  # 통제용 원값(후보 아님)


def load_benchmark(market: str) -> pd.Series:
    """지수 종가(US=^GSPC, KR=KS11). 첫 실행 때 받아 exports/sigcand_bench_*.parquet에 캐시."""
    fp = C.EXPORTS / f"sigcand_bench_{market}.parquet"
    if fp.exists():
        b = pd.read_parquet(fp)
        return pd.Series(b["close"].to_numpy(float), index=pd.to_datetime(b["date"]))
    if market == "US":
        import yfinance as yf
        df = yf.download("^GSPC", start="2015-01-01", progress=False, auto_adjust=True)
        s = df["Close"]
        if isinstance(s, pd.DataFrame):
            s = s.iloc[:, 0]
    else:
        import FinanceDataReader as fdr
        s = fdr.DataReader("KS11", "2015-01-01")["Close"]
    s = s.dropna()
    s.index = pd.to_datetime(s.index)
    pd.DataFrame({"date": s.index, "close": s.to_numpy(float)}).to_parquet(fp, index=False)
    return s


def features(dates: np.ndarray, close: np.ndarray, vol: np.ndarray, atr: np.ndarray, p: int,
             bench_dates: np.ndarray, bench_log: np.ndarray, dd_pct: float) -> dict:
    """T(=index p) 이하 데이터만 사용."""
    out: dict = {}
    last = close[p]

    def back(k):
        return close[p - k] if p - k >= 0 and close[p - k] > 0 else np.nan

    b21, b126, b252 = back(21), back(126), back(252)
    out["mom_12_1"] = b21 / b252 - 1.0 if (b21 == b21 and b252 == b252) else np.nan
    out["mom_6_1"] = b21 / b126 - 1.0 if (b21 == b21 and b126 == b126) else np.nan
    out["rev_1m"] = last / b21 - 1.0 if b21 == b21 else np.nan
    w252 = close[max(0, p - 251):p + 1]
    out["high52_prox"] = last / float(np.max(w252)) if len(w252) >= 200 else np.nan

    seg = close[max(0, p - 250):p + 1]          # 251 종가 -> 250 수익률
    with np.errstate(divide="ignore", invalid="ignore"):
        sr = seg[1:] / seg[:-1] - 1.0            # 단순 일수익률
        lr = np.log(seg[1:] / seg[:-1])
    ok = np.isfinite(sr) & np.isfinite(lr)
    sr, lr = sr[ok], lr[ok]
    n = len(lr)
    out["max_1m"] = float(np.max(sr[-21:])) if n >= 21 else np.nan
    out["rvol_60"] = float(np.std(lr[-60:], ddof=1) * np.sqrt(252)) if n >= 60 else np.nan
    if n >= 200:
        out["rvol_250"] = float(np.std(lr, ddof=1) * np.sqrt(252))
        neg = np.minimum(lr, 0.0)
        out["dvol_250"] = float(np.sqrt(np.mean(neg * neg)) * np.sqrt(252))
        sd = sr.std()
        out["skew_250"] = float(np.mean((sr - sr.mean()) ** 3) / sd ** 3) if sd > 0 else np.nan
        # 시장모형: 종목 수익률 구간과 같은 날짜 쌍의 지수 로그수익률(정확 정렬 — 거래정지 구간 포함)
        dseg = dates[max(0, p - 250):p + 1]
        idx = np.searchsorted(bench_dates, dseg, side="right") - 1
        valid = idx >= 0
        bl = np.where(valid, bench_log[np.clip(idx, 0, len(bench_log) - 1)], np.nan)
        br = (bl[1:] - bl[:-1])[ok]
        m = np.isfinite(br)
        if m.sum() >= 150 and np.var(br[m]) > 0:
            x, y = br[m], lr[m]
            beta = float(np.cov(x, y, ddof=1)[0, 1] / np.var(x, ddof=1))
            resid = y - y.mean() - beta * (x - x.mean())
            out["beta_250"] = beta
            out["ivol_250"] = float(np.std(resid, ddof=1) * np.sqrt(252))
        else:
            out["beta_250"] = out["ivol_250"] = np.nan
    else:
        out["rvol_250"] = out["dvol_250"] = out["skew_250"] = out["beta_250"] = out["ivol_250"] = np.nan

    lo_i = max(0, p - 1259)
    win = close[lo_i:p + 1]
    ih = int(np.argmax(win))
    dd_days = p - (lo_i + ih)
    out["dd_days"] = float(dd_days)
    out["dd_speed"] = float(dd_pct / dd_days) if dd_days > 0 else np.nan

    tv = close[max(0, p - 249):p + 1] * vol[max(0, p - 249):p + 1]
    if len(tv) >= 200:
        cseg = close[max(0, p - 250):p + 1]
        with np.errstate(divide="ignore", invalid="ignore"):
            aret = np.abs(cseg[1:] / cseg[:-1] - 1.0)
        tvv = tv[-len(aret):]
        mm = np.isfinite(aret) & (tvv > 0)
        out["amihud_250"] = float(np.log(np.mean(aret[mm] / tvv[mm]))) if mm.sum() >= 100 else np.nan
        m250 = float(np.mean(tv))
        out["turn_trend"] = float(np.mean(tv[-20:]) / m250) if m250 > 0 else np.nan
    else:
        out["amihud_250"] = out["turn_trend"] = np.nan
    tv20 = tv[-20:]
    tv20 = tv20[np.isfinite(tv20)]
    med = float(np.median(tv20)) if len(tv20) else np.nan
    out["log_turnover"] = float(np.log(med)) if med == med and med > 0 else np.nan
    w200 = close[max(0, p - 199):p + 1]
    out["ma200_gap"] = last / float(np.mean(w200)) - 1.0 if len(w200) >= 200 else np.nan
    out["atr_pct"] = float(atr[p] / last * 100.0) if last > 0 and atr[p] == atr[p] else np.nan
    return out


def build_features(market: str, panel: pd.DataFrame) -> pd.DataFrame:
    df_l, _ = load_prices(market)
    bench = load_benchmark(market)
    bench_dates = bench.index.to_numpy(dtype="datetime64[ns]")
    bench_log = np.log(bench.to_numpy(float))
    arrs = {}
    need = set(panel["ticker"].unique())
    for tk, g in df_l.groupby("ticker", sort=False):
        if tk not in need:
            continue
        g = g.sort_values("date")
        close = g["adj_close"].to_numpy(float)
        vol = g["volume"].to_numpy(float)
        dates = g["date"].to_numpy(dtype="datetime64[ns]")
        # production ATR(14): 종가만 있을 때 TR=|Δclose|, Wilder EWM(alpha=1/14, adjust=False)
        tr = pd.Series(close).diff().abs()
        atr = tr.ewm(alpha=1 / 14, adjust=False).mean().to_numpy(float)
        arrs[tk] = (dates, close, vol, atr)
    recs, miss, bad_align = [], 0, 0
    for r in panel.itertuples(index=False):
        a = arrs.get(r.ticker)
        p = int(r.pos)
        if a is None or p >= len(a[1]):
            miss += 1
            continue
        dates, close, vol, atr = a
        # 정렬 검증: pos의 날짜가 T 이하이고, 패널의 fwd_120과 재계산값이 일치(상폐 클램프 제외)
        if dates[p] > np.datetime64(r.date):
            bad_align += 1
        j = p + 120
        if j < len(close) and r.fwd_120 == r.fwd_120:
            chk = (close[j] - close[p]) / close[p] * 100.0
            if abs(chk - r.fwd_120) > 1e-6 * max(1.0, abs(chk)):
                bad_align += 1
        row = {"ticker": r.ticker, "date": r.date}
        row.update(features(dates, close, vol, atr, p, bench_dates, bench_log, float(r.drawdown_pct)))
        recs.append(row)
    print(f"  [{market}] features: {len(recs)} rows, 시세 누락 {miss}, 정렬 불일치 {bad_align}", flush=True)
    return pd.DataFrame(recs)


def main() -> int:
    lines: list[str] = []
    all_rows: list[dict] = []

    def emit(s=""):
        print(s, flush=True)
        lines.append(s)

    controls = {"합성": "composite_now", "ATR": "_score_atr_risk"}
    for market in ("KR", "US"):
        panel = C.load_panel(market)
        feat = build_features(market, panel)
        feat.to_parquet(C.EXPORTS / f"sigcand_feat_price_{market}.parquet", index=False)
        df = panel.merge(feat, on=["ticker", "date"], how="left")
        samples = [("US 전체(31날짜, 생존자-only)", df)] if market == "US" else \
            [("KR 클린(2022-06~, 11날짜)", df[df["clean"]]), ("KR 전체(28날짜, 참고)", df)]
        for label, d in samples:
            emit(f"### {label} — n={len(d)}, 날짜 {d['date'].nunique()}")
            emit("")
            base = {h: C.summarize(C.ic_series(d, "composite_now", f"fwd_{h}")) for h in (120, 250)}
            atr = {h: C.summarize(C.ic_series(d, "_score_atr_risk", f"fwd_{h}")) for h in (120, 250)}
            raw = {h: C.summarize(C.ic_series(d, "atr_pct", f"fwd_{h}")) for h in (120, 250)}
            emit(f"- 기준: composite_now 120d {C.fmt_ic(base[120]['ic'], base[120]['t'])} · 250d {C.fmt_ic(base[250]['ic'], base[250]['t'])}"
                 f" / atr_risk 점수 120d {C.fmt_ic(atr[120]['ic'], atr[120]['t'])} · 250d {C.fmt_ic(atr[250]['ic'], atr[250]['t'])}"
                 f" / ATR% 원값 120d {C.fmt_ic(raw[120]['ic'], raw[120]['t'])} · 250d {C.fmt_ic(raw[250]['ic'], raw[250]['t'])}")
            emit("")
            rows = []
            for f in FEATS:
                r = C.evaluate(d, f, controls)
                # ATR% 원값(연속) 5분위 내 잔차도 병기 — 점수는 2% 이하에서 100으로 포화
                for h in (120, 250):
                    rr = C.summarize(C.within_bin_ic_series(d, f, f"fwd_{h}", "atr_pct"))
                    r[f"res_ATRraw_ic_{h}"], r[f"res_ATRraw_t_{h}"] = rr["ic"], rr["t"]
                r["corr_ATRraw"] = C.cross_corr(d, f, "atr_pct")
                r["market"], r["sample"] = market, label
                rows.append(r)
                all_rows.append(r)
            for ln in C.results_table(rows, controls):
                emit(ln)
            emit("")
            emit("ATR% 원값 5분위 내 잔차(점수 포화 보정):")
            emit("")
            emit("| 후보 | 잔차[ATR%] 120d | 잔차[ATR%] 250d | ρ·ATR% | 부분IC[합성] 120d | 부분IC[합성] 250d | 60d IC (t) |")
            emit("|---|---:|---:|---:|---:|---:|---:|")
            for r in rows:
                emit(f"| {r['feature']} | {C.fmt_ic(r['res_ATRraw_ic_120'], r['res_ATRraw_t_120'])} | "
                     f"{C.fmt_ic(r['res_ATRraw_ic_250'], r['res_ATRraw_t_250'])} | {r['corr_ATRraw']:+.2f} | "
                     f"{C.fmt_ic(r['par_ic_120'], r['par_t_120'])} | {C.fmt_ic(r['par_ic_250'], r['par_t_250'])} | "
                     f"{C.fmt_ic(r['ic_60'], r['t_60'])} |")
            emit("")
    pd.DataFrame(all_rows).to_csv(C.EXPORTS / "sigcand_results_price.csv", index=False, encoding="utf-8-sig")
    (C.EXPORTS / "sigcand_price_results.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
