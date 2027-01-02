#!/usr/bin/env python3
"""select_price.py — 선별 지표 탐색: **가격 신호**. 신호 봉까지의 종가·거래량만 쓴다. 결과 변수는 읽지 않는다. 네트워크 없음.

  python backtest/select_price.py --market KR|US [--data <큰 자료 폴더>] [--lines me d08 d15 d22]
  python backtest/select_price.py --market KR --cut 2024-03-29 --tag _cut20240329 --lines me     # 미래 참조 점검(그 날짜 뒤 봉을 버리고)
  python backtest/select_price.py --market KR --verify                                          # 기존 패널의 열·자른 패널·운영 필터와 대조

전제 검증 패널(feat_<줄>.parquet)의 모든 행(신호일 × 종목)에 붙인다.
  새로 만드는 것   macd_hist, rsi14, bb_pctb, vol_surge, obv_30, rs_63, beta250(탐색용)
                   — screener.indicators 의 함수(macd·rsi·bollinger·obv)를 그 종목의 봉 전체에 그대로 부른 값이다(전부 과거만 보는 계산).
  다시 만드는 것   p_dd, p_atr_pct, p_ret_1m·3m·6m, p_mom_12_1, p_vs_ma200, p_hi52, p_vol250, p_turnover20
                   — 기존 패널의 같은 열을 이 스크립트가 따로 계산한 값(대조용: 전 행에서 같아야 한다).
출력: <data>/<kr|us>_select/price_<줄>[<tag>].parquet · (--verify) exports/select_verify_price_<시장>.json
"""
from __future__ import annotations

import argparse
import json
import time

import numpy as np
import pandas as pd

import select_lib as SL

SL.block_network()

from screener import indicators  # noqa: E402

NEW = ["macd_hist", "rsi14", "bb_pctb", "vol_surge", "obv_30", "rs_63", "beta250"]
RE = ["ret_1m", "ret_3m", "ret_6m", "mom_12_1", "vs_ma200", "hi52", "vol250", "turnover20"]
CUTS = {"KR": ["2022-12-29", "2024-03-29", "2025-06-30"], "US": ["2019-06-28", "2021-03-31", "2024-09-30"]}


def bar_arrays(da: np.ndarray, ca: np.ndarray, va: np.ndarray, bd: np.ndarray, bc: np.ndarray) -> dict:
    """한 종목의 봉 전체에 대한 신호 배열(봉마다 그 봉까지의 자료만 쓴 값)."""
    c, v = pd.Series(ca), pd.Series(va)
    out = {}
    macd_line, signal_line, _ = indicators.macd(c, 12, 26, 9)
    out["macd_hist"] = ((macd_line - signal_line) / c).to_numpy(dtype=float)
    out["rsi14"] = pd.to_numeric(indicators.rsi(c, 14), errors="coerce").to_numpy(dtype=float)
    _mid, up, lo = indicators.bollinger(c, 20, 2.0)
    w = (up - lo).to_numpy(dtype=float)
    with np.errstate(invalid="ignore", divide="ignore"):
        out["bb_pctb"] = np.where(w > 0, (ca - lo.to_numpy(dtype=float)) / w, np.nan)
        s5, s60 = v.rolling(5).mean().to_numpy(dtype=float), v.rolling(60).mean().to_numpy(dtype=float)
        out["vol_surge"] = np.where(s60 > 0, s5 / s60, np.nan)
        obv = indicators.obv(c, v.fillna(0.0))
        vs30 = v.fillna(0.0).rolling(30).sum().to_numpy(dtype=float)
        out["obv_30"] = np.where(vs30 > 0, (obv - obv.shift(30)).to_numpy(dtype=float) / vs30, np.nan)
        # 상대강도: 종목의 63봉 수익 − 같은 날짜 구간의 지수 수익(레지스트리: 구간 안의 첫 지수 값 → 마지막 지수 값)
        n = len(ca)
        rs = np.full(n, np.nan)
        if n > 63:
            i0 = np.searchsorted(bd, da[:-63], side="left")
            i1 = np.searchsorted(bd, da[63:], side="right") - 1
            ok = (i1 - i0) >= 1
            sr = ca[63:] / ca[:-63] - 1.0
            br = np.where(ok, bc[np.minimum(i1, len(bc) - 1)] / bc[np.minimum(i0, len(bc) - 1)] - 1.0, np.nan)
            rs[63:] = sr - br
        out["rs_63"] = rs
        # 베타(탐색): 일간 로그수익을 그날까지 알려진 지수의 로그수익에 회귀한 기울기, 250봉(유효 150봉 이상)
        at = np.searchsorted(bd, da, side="right") - 1
        b = np.where(at >= 0, bc[np.maximum(at, 0)], np.nan)
        y = pd.Series(np.diff(np.log(ca), prepend=np.nan))
        x = pd.Series(np.diff(np.log(b), prepend=np.nan)).replace([np.inf, -np.inf], np.nan)
        y = y.where(x.notna())
        x = x.where(y.notna())
        cov = y.rolling(250, min_periods=150).cov(x)
        var = x.rolling(250, min_periods=150).var()
        out["beta250"] = np.where(var.to_numpy(dtype=float) > 0, (cov / var).to_numpy(dtype=float), np.nan)
        # 기존 패널의 열을 따로 계산(대조용)
        for nm, h in (("ret_1m", 21), ("ret_3m", 63), ("ret_6m", 126)):
            r = np.full(n, np.nan)
            if n > h:
                r[h:] = ca[h:] / ca[:-h] - 1.0
            out[nm] = r
        m = np.full(n, np.nan)
        if n > 252:
            m[252:] = ca[231:n - 21] / ca[:n - 252] - 1.0
        out["mom_12_1"] = m
        out["vs_ma200"] = (c / c.rolling(200).mean() - 1.0).to_numpy(dtype=float)
        out["hi52"] = (c / c.rolling(252).max()).to_numpy(dtype=float)
        lr = pd.Series(np.diff(np.log(ca), prepend=np.nan))
        out["vol250"] = (lr.rolling(250).std(ddof=1) * np.sqrt(252.0)).to_numpy(dtype=float)
        tv = pd.Series(ca * va).replace([np.inf, -np.inf], np.nan)
        out["turnover20"] = tv.rolling(20, min_periods=1).median().to_numpy(dtype=float)
    return out


def build(mk: str, data, lines: list[str], cut: str | None, tag: str) -> None:
    PL = SL.lib(mk)
    t0 = time.time()
    allb, ser = PL.load_series(data, cut=cut)
    bd, bc = PL.calendar()
    if cut is not None:
        keep = bd <= np.datetime64(pd.Timestamp(cut))
        bd, bc = bd[keep], bc[keep]
    deep = PL.load_deep(data) if mk == "US" else {}
    five = np.timedelta64(PL.FIVE_Y_DAYS, "D")
    sub = "kr_panel" if mk == "KR" else "us_panel"
    feats, cols = {}, {}
    for line in lines:
        f = pd.read_parquet(data / sub / f"feat_{line}.parquet", columns=["ticker", "date", "bar_date"])
        if cut is not None:
            f = f[f["date"] <= pd.Timestamp(cut)].reset_index(drop=True)
        feats[line] = f
        cols[line] = {k: np.full(len(f), np.nan) for k in NEW + [f"p_{x}" for x in RE] + ["p_dd", "p_atr_pct"]}
    idx = {line: feats[line].groupby("ticker", sort=False).indices for line in lines}
    print(f"[{mk}] 시세 {len(allb)}종목 · {time.time() - t0:.0f}s", flush=True)
    for ti, (t, ab) in enumerate(allb.items(), 1):
        if not any(t in idx[line] for line in lines):
            continue
        da, ca, va = ab.dates, ab.close, ab.volume
        A = bar_arrays(da, ca, va, bd, bc)
        s = ser.get(t)
        use_atr = s is not None and not (mk == "KR" and bool(s.closeonly.all()))
        dp = deep.get(t)
        if dp is not None:
            dfull, cfull, off = np.concatenate([dp[0], da]), np.concatenate([dp[1], ca]), len(dp[0])
        else:
            dfull, cfull, off = da, ca, 0
        for line in lines:
            ix = idx[line].get(t)
            if ix is None:
                continue
            f = feats[line]
            bar = f["bar_date"].to_numpy(dtype="datetime64[ns]")[ix]
            T = f["date"].to_numpy(dtype="datetime64[ns]")[ix]
            pos = np.searchsorted(da, bar)
            if not (da[pos] == bar).all():
                raise SystemExit(f"{t}: 패널의 신호 봉이 시세에 없다")
            C = cols[line]
            for k in NEW:
                C[k][ix] = A[k][pos]
            for k in RE:
                C[f"p_{k}"][ix] = A[k][pos]
            # 하락률(운영 정의): 신호일 − (5×365+30)일 이후의 봉 가운데 마지막 1,260봉의 최고 종가 대비
            for j, (p, Tj) in enumerate(zip(pos, T)):
                pf = int(p) + off
                i0 = max(int(np.searchsorted(dfull, Tj - five, side="left")), pf - PL.LOOKBACK_BARS + 1)
                C["p_dd"][ix[j]] = (1.0 - ca[p] / float(cfull[i0:pf + 1].max())) * 100.0
            if use_atr:
                si = np.searchsorted(s.dates, T, side="right") - 1
                ok = si >= 14
                if ok.any():
                    C["p_atr_pct"][ix[ok]] = s.atr14[si[ok]] / s.close[si[ok]] * 100.0
        if ti % 1000 == 0:
            print(f"    {ti}/{len(allb)} · {time.time() - t0:.0f}s", flush=True)
    out = SL.sel_dir(data, mk)
    for line in lines:
        df = feats[line][["ticker", "date"]].copy()
        for k, v in cols[line].items():
            df[k] = v
        df.to_parquet(out / f"price_{line}{tag}.parquet", index=False)
        print(f"  [{mk} {line}] {len(df)}행 → price_{line}{tag}.parquet · {time.time() - t0:.0f}s", flush=True)


def _cmp(a: np.ndarray, b: np.ndarray, tol: float = 1e-9) -> dict:
    both = np.isfinite(a) & np.isfinite(b)
    d = np.abs(a[both] - b[both])
    scale = np.maximum(1.0, np.abs(b[both]))
    return {"rows_both": int(both.sum()), "only_new": int((np.isfinite(a) & ~np.isfinite(b)).sum()),
            "only_old": int((~np.isfinite(a) & np.isfinite(b)).sum()),
            "max_abs_diff": float(d.max()) if len(d) else 0.0, "share_equal": float((d <= tol * scale).mean()) if len(d) else float("nan")}


def verify(mk: str, data, n_reg: int = 1500) -> None:
    """① 기존 패널의 열 재현 ② 자른 시세로 만든 값과의 일치 ③ 운영 필터를 그대로 부른 값과의 일치."""
    PL = SL.lib(mk)
    out = SL.sel_dir(data, mk)
    sub = "kr_panel" if mk == "KR" else "us_panel"
    res: dict = {"market": mk, "reproduce_panel_columns": {}, "truncation": {}, "registry": {}}
    for line in SL.LINES:
        p = pd.read_parquet(out / f"price_{line}.parquet")
        f = pd.read_parquet(data / sub / f"feat_{line}.parquet", columns=["ticker", "date", "dd", "atr_pct"] + RE)
        m = p.merge(f, on=["ticker", "date"], how="inner", validate="one_to_one")
        rec = {"rows": int(len(m)), "rows_panel": int(len(f))}
        for k in ["dd", "atr_pct"] + RE:
            rec[k] = _cmp(m[f"p_{k}"].to_numpy(float), m[k].to_numpy(float))
        res["reproduce_panel_columns"][line] = rec
        print(f"[{mk} {line}] 기존 열 재현: " + " · ".join(f"{k} {rec[k]['share_equal']:.5f}({rec[k]['max_abs_diff']:.1e})" for k in ["dd", "atr_pct"] + RE), flush=True)
    full = pd.read_parquet(out / "price_me.parquet")
    for cut in CUTS[mk]:
        fp = out / f"price_me_cut{cut.replace('-', '')}.parquet"
        if not fp.exists():
            continue
        c = pd.read_parquet(fp)
        m = c.merge(full, on=["ticker", "date"], how="left", suffixes=("", "_full"), validate="one_to_one")
        rec = {"rows": int(len(c))}
        worst = 0.0
        for k in [x for x in c.columns if x not in ("ticker", "date")]:
            a, b = m[k].to_numpy(float), m[f"{k}_full"].to_numpy(float)
            same_nan = (np.isnan(a) == np.isnan(b)).all()
            both = np.isfinite(a) & np.isfinite(b)
            d = float(np.abs(a[both] - b[both]).max()) if both.any() else 0.0
            rec[k] = {"nan_pattern_same": bool(same_nan), "max_abs_diff": d}
            worst = max(worst, d)
        rec["max_abs_diff"] = worst
        rec["all_identical"] = bool(worst == 0.0 and all(v["nan_pattern_same"] for k, v in rec.items() if isinstance(v, dict)))
        res["truncation"][cut] = rec
        print(f"[{mk}] 자르기 {cut}: {rec['rows']}행 · 최대 차이 {worst:.2e} · 전부 같음 {rec['all_identical']}", flush=True)
    # ③ 운영 필터 대조(무작위 행). 지수는 연구 달력의 가격지수를 넣어 둔다(레지스트리의 상대강도·베타가 쓴다).
    from screener import benchmark
    from screener.filters import base as fbase
    from screener.models import TickerData

    fbase.load_all()
    bd, bc = PL.calendar()
    benchmark.prime({mk: pd.Series(bc, index=pd.DatetimeIndex(bd))})
    allb, _ser = PL.load_series(data, engine=False) if mk == "US" else PL.load_series(data)
    f = pd.read_parquet(data / sub / "feat_me.parquet", columns=["ticker", "date", "bar_date"])
    p = pd.read_parquet(out / "price_me.parquet")
    m = f.merge(p, on=["ticker", "date"], validate="one_to_one")
    pick = m.sample(n=min(n_reg, len(m)), random_state=20270102)
    chk = {"rsi": "rsi14", "bollinger": "bb_pctb", "volume_surge": "vol_surge", "obv_accumulation": "obv_30", "relative_strength": "rs_63",
           "mom_12_1": "p_mom_12_1", "high52": "p_hi52", "beta": "beta250"}
    diffs = {k: [] for k in chk}
    diffs["macd_hist"] = []
    miss = {k: 0 for k in diffs}
    for r in pick.itertuples():
        ab = allb[r.ticker]
        pos = int(np.searchsorted(ab.dates, np.datetime64(r.bar_date)))
        px = pd.DataFrame({"close": ab.close[:pos + 1], "volume": ab.volume[:pos + 1]}, index=pd.DatetimeIndex(ab.dates[:pos + 1]))
        d = TickerData(ticker=r.ticker, market=mk, name=r.ticker, prices=px)
        for k, col in chk.items():
            o = fbase.get(k).apply(d)
            mine = getattr(r, col)
            if o.value is None or not o.available or (k in ("rsi", "bollinger", "volume_surge", "obv_accumulation") and o.detail in ("—", "짧은 시계열", "거래량 없음")):
                miss[k] += int(np.isfinite(mine))
                continue
            if not np.isfinite(mine):
                miss[k] += 1
                continue
            ref = float(o.value)
            diffs[k].append(abs(round(mine, 3) - ref) if k == "high52" else abs(mine - ref))
        ml, sl, _h = indicators.macd(px["close"], 12, 26, 9)
        ref = float((ml.iloc[-1] - sl.iloc[-1]) / px["close"].iloc[-1])
        if np.isfinite(r.macd_hist):
            diffs["macd_hist"].append(abs(r.macd_hist - ref))
    for k, v in diffs.items():
        v = np.array(v, dtype=float)
        res["registry"][k] = {"rows_compared": int(len(v)), "max_abs_diff": float(v.max()) if len(v) else None,
                              "share_within_1e-9": float((v <= 1e-9).mean()) if len(v) else None, "one_side_missing": int(miss[k])}
        print(f"[{mk}] 운영 필터 대조 {k}: {len(v)}행 · 최대 차이 {v.max() if len(v) else float('nan'):.2e} · 한쪽만 값 {miss[k]}", flush=True)
    (SL.EXP / f"select_verify_price_{mk}.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--market", required=True, choices=SL.MARKETS)
    ap.add_argument("--data", default=None)
    ap.add_argument("--lines", nargs="+", default=list(SL.LINES))
    ap.add_argument("--cut", default=None)
    ap.add_argument("--tag", default="")
    ap.add_argument("--verify", action="store_true")
    args = ap.parse_args()
    data = SL.data_dir(args.data)
    if args.verify:
        verify(args.market, data)
    else:
        build(args.market, data, args.lines, args.cut, args.tag)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
