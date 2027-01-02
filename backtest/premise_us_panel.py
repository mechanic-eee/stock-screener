#!/usr/bin/env python3
"""premise_us_panel.py — 전제 검증(미국): 신호일마다 **유동성 하한을 넘는 모든 보통주**의 패널. 특징만 만든다(수익은 만들지 않는다).

  python backtest/premise_us_panel.py --data <큰 자료 폴더>
  python backtest/premise_us_panel.py --data ... --lines me --cut 2021-03-31 --tag _cut20210331     # 미래 참조 점검용(그 날짜 뒤 봉을 버리고)
  python backtest/premise_us_panel.py --data ... --fund-only                                       # 재무만 다시 붙인다(새 회사 파일이 온 뒤)

네트워크를 쓰지 않는다(소켓 연결을 막아 둔다).

행 = (신호일, 종목). 들어오는 조건은 기존 패널(tmsim_panel.py)과 같다: 이력 252봉 이상 · 신호 봉이 7일 안 ·
종가 ≥ 1달러 · 20봉 중앙 거래대금 ≥ 100만 달러. **폭락 여부로 거르지 않는다.**

열
  dd            5년 고가 대비 하락률(%) — 운영 정의: 신호일 − (5×365+30)일 이후의 봉 가운데 마지막 1,260봉의 최고 종가 대비.
                2016-06-01 앞의 종가는 premise_us_fetch_prices.py 가 받은 것을 이은 것이다.
  hist5_bars    그 창에 실제로 든 봉 수 · hist5_trunc 이력이 시세 파일의 시작에 걸렸는데 옛 종가를 못 받아 창이 잘린 행
  dd_old        기존 패널의 정의: 시세 파일(2016-06-01 이후)의 봉만으로 같은 계산(2017 ~ 2021년에는 1 ~ 5년 고가가 된다) — 대조용
  atr_pct       운영 ATR%(고가·저가를 넣은 true range, Wilder 14, 거래 없는 봉 제외) · atr_score 운영 점수 곡선
  atr_pct_close 종가만으로 계산한 ATR%(기존 패널의 `_val_atr_risk` 와 같은 정의) · atr_score_close
  eng_ok        엔진이 살 수 있는가(봉 60개 이상, 진입 봉이 5거래일 안에 있음) · si/ei 신호 봉·진입 봉 위치 · atr
  ret_1m·3m·6m·12m, mom_12_1, vs_ma50, vs_ma200, hi52(52주 최고 종가 대비 비율), vol60, vol250, turnover20, close_T
  재무(premise_us_fund.py 의 epoch 가운데 신호일 이전 마지막 것): s_<신호> 점수 넷(+accruals, share_issuance), v_altman_z, v_piotroski,
                v_gross_profit, fund_end(재무제표 기준일), fund_epoch(그 값이 처음 공시된 날), fund_age_days, fund_stale(기준일이 18개월 넘게 앞섬),
                fund4(네 신호가 다 있음), pass_fund(운영 fundamental 필터의 통과 여부), distress(부도 재확인에 걸림)
  L / Lx        운영 가중치 합성(drawdown .10 — dd 기준 / atr_risk .20 — 운영 ATR 점수 / 재무 넷) · drawdown 항을 뺀 것
  L_old         dd_old 와 운영 ATR 점수로 만든 L(기존 'ohlc' 순위와 같은 정의 — 대조용) · L_study(dd_old 와 종가 ATR 점수 — 기존 'study' 순위)
  gate / gate_f 엔진이 살 수 있음 & ATR% ≤ 8  /  거기에 재무 네 신호 + 부도 재확인 통과까지
  cik, has_file 회사 번호, 회사 파일이 로컬에 있는가
출력: <data>/us_panel/feat_<줄>[<tag>].parquet · exports/premise_us_panel_counts.csv (신호일 × 모집단의 종목 수 — 수익과 무관)
"""
from __future__ import annotations

import argparse
import socket
import time

import numpy as np
import pandas as pd

import premise_us_lib as PL


def _no_network(*a, **k):
    raise RuntimeError("premise_us_panel: 네트워크 차단(로컬 자료만 읽는다)")


socket.socket.connect = _no_network          # type: ignore[assignment]
socket.create_connection = _no_network       # type: ignore[assignment]

from screener import indicators, scoring  # noqa: E402

FIVE = np.timedelta64(PL.FIVE_Y_DAYS, "D")
FSIG = ["fundamental", "altman_z", "piotroski", "gross_profit", "accruals", "share_issuance"]


def build_line(line: str, allb: dict, M, deep: dict, trunc: set, cut: str | None) -> pd.DataFrame:
    rdates = PL.signal_dates(line)
    if cut is not None:
        rdates = [T for T in rdates if T <= pd.Timestamp(cut)]
    M.set_dates(rdates)
    rd = np.array(rdates, dtype="datetime64[ns]")
    recs = []
    t0 = time.time()
    for ti, (t, ab) in enumerate(allb.items(), 1):
        da, ca, va = ab.dates, ab.close, ab.volume
        n = len(ca)
        if n < PL.MIN_HISTORY:
            continue
        pos_all = np.searchsorted(da, rd, side="right") - 1
        idx = np.flatnonzero(pos_all >= PL.MIN_HISTORY)
        if not len(idx):
            continue
        tv = pd.Series(ca * va).replace([np.inf, -np.inf], np.nan)
        med20 = tv.rolling(20, min_periods=1).median().to_numpy()
        cs = pd.Series(ca)
        atr_c = indicators.atr(cs, cs, cs, 14).to_numpy(dtype=float)
        lr = np.diff(np.log(ca), prepend=np.nan)
        dp = deep.get(t)
        if dp is not None:
            dfull, cfull, off = np.concatenate([dp[0], da]), np.concatenate([dp[1], ca]), len(dp[0])
        else:
            dfull, cfull, off = da, ca, 0
        is_trunc = t in trunc and dp is None
        s = M.series.get(t)
        for i in idx:
            pos = int(pos_all[i])
            T = rd[i]
            stale = int((T - da[pos]) / np.timedelta64(1, "D"))
            if stale > PL.STALE_DAYS:
                continue
            px = float(ca[pos])
            turn = float(med20[pos])
            if px < PL.FLOOR_PRICE or not (turn >= PL.FLOOR_TURN):
                continue
            pf = pos + off
            i0 = max(int(np.searchsorted(dfull, T - FIVE, side="left")), pf - PL.LOOKBACK_BARS + 1)
            w = cfull[i0:pf + 1]
            hi_i = int(np.argmax(w))
            dd = (1.0 - px / float(w[hi_i])) * 100.0
            j0 = max(0, pos - PL.LOOKBACK_BARS + 1)
            apc = float(atr_c[pos] / px * 100.0)
            rec = {"ticker": t, "date": rdates[i], "k": int(i), "bar_date": pd.Timestamp(da[pos]), "stale_days": stale, "pos": pos, "close_T": px,
                   "turnover20": turn, "dd": dd, "hist5_bars": int(len(w)), "bars_since_high": int(len(w) - 1 - hi_i),
                   "hist5_trunc": bool(is_trunc and dfull[0] > (T - FIVE)),
                   "dd_old": (1.0 - px / float(ca[j0:pos + 1].max())) * 100.0, "old_hist": int(pos - j0 + 1),
                   "atr_pct_close": apc, "atr_score_close": float(scoring.atr_risk_score(apc))}
            for nm, h in (("ret_1m", 21), ("ret_3m", 63), ("ret_6m", 126), ("ret_12m", 252)):
                rec[nm] = float(px / ca[pos - h] - 1.0) if pos >= h else np.nan
            rec["mom_12_1"] = float(ca[pos - 21] / ca[pos - 252] - 1.0) if pos >= 252 else np.nan
            rec["vs_ma50"] = float(px / ca[pos - 49:pos + 1].mean() - 1.0)
            rec["vs_ma200"] = float(px / ca[pos - 199:pos + 1].mean() - 1.0)
            rec["hi52"] = float(px / ca[pos - 251:pos + 1].max())
            rec["vol60"] = float(np.std(lr[pos - 59:pos + 1], ddof=1) * np.sqrt(252.0))
            rec["vol250"] = float(np.std(lr[pos - 249:pos + 1], ddof=1) * np.sqrt(252.0))
            c = M.cand(t, int(i))
            if c is not None:
                rec.update(eng_ok=True, si=c.si, ei=c.ei, atr=c.atr, atr_pct=c.atr_pct, atr_score=float(scoring.atr_risk_score(c.atr_pct)))
            else:
                rec.update(eng_ok=False, si=-1, ei=-1, atr=np.nan, atr_pct=np.nan, atr_score=np.nan)
                if s is not None:                            # 엔진 후보는 못 되지만 ATR 은 있을 수 있다(진입 봉이 없는 경우 등)
                    si = int(np.searchsorted(s.dates, T, side="right")) - 1
                    if si >= 14:
                        ap_ = float(s.atr14[si] / s.close[si] * 100.0)
                        rec.update(atr_pct=ap_, atr_score=float(scoring.atr_risk_score(ap_)))
            recs.append(rec)
        if ti % 1000 == 0:
            print(f"    {ti}/{len(allb)} 종목 · {len(recs)}행 · {time.time() - t0:.0f}s", flush=True)
    df = pd.DataFrame(recs)
    df["line"] = line
    return df.sort_values(["date", "ticker"]).reset_index(drop=True)


def attach_fund(f: pd.DataFrame, data) -> pd.DataFrame:
    """신호일 이전 마지막 epoch 의 재무 신호를 붙이고 L·게이트를 만든다."""
    import exit_data as D
    import wopt_lib as WL

    drop = [c for c in f.columns if c.startswith(("s_", "v_")) or c in ("cik", "has_file", "fund_end", "fund_epoch", "fund_age_days", "fund_stale",
                                                                          "fund4", "pass_fund", "distress", "dd_score", "dd_score_old", "L", "Lx",
                                                                          "L_old", "L_study", "gate", "gate_f", "fund_available")]
    f = f.drop(columns=drop).reset_index(drop=True)
    tc = pd.read_parquet(data / "us_panel" / "ticker_cik.parquet")
    t2c = {t: c for t, c in zip(tc["ticker"], tc["cik"]) if isinstance(c, str)}
    ep = pd.read_parquet(data / "us_panel" / "fund_epochs.parquet").sort_values(["cik", "epoch"])
    files = set(pd.read_parquet(data / "us_panel" / "facts_present.parquet", columns=["cik"])["cik"])
    ep["epoch_dt"] = pd.to_datetime(ep["epoch"])
    by = {c: g for c, g in ep.groupby("cik", sort=False)}
    n = len(f)
    cols = {f"s_{k}": np.full(n, np.nan) for k in FSIG}
    cols.update({"v_altman_z": np.full(n, np.nan), "v_piotroski": np.full(n, np.nan), "v_gross_profit": np.full(n, np.nan)})
    passf = np.ones(n, dtype=bool)
    avail = np.zeros(n, dtype=bool)
    fend = np.full(n, np.datetime64("NaT"), dtype="datetime64[ns]")
    fep = np.full(n, np.datetime64("NaT"), dtype="datetime64[ns]")
    ciks = f["ticker"].map(t2c)
    T = f["date"].to_numpy(dtype="datetime64[ns]")
    for cik, ix in f.groupby(ciks, sort=False).indices.items():
        g = by.get(cik)
        if g is None:
            continue
        e = g["epoch_dt"].to_numpy(dtype="datetime64[ns]")
        j = np.searchsorted(e, T[ix], side="right") - 1
        ok = j >= 0
        if not ok.any():
            continue
        ii, jj = ix[ok], j[ok]
        for k in FSIG:
            cols[f"s_{k}"][ii] = g[f"_score_{k}"].to_numpy(dtype=float)[jj]
        cols["v_altman_z"][ii] = g["_val_altman_z"].to_numpy(dtype=float)[jj]
        cols["v_piotroski"][ii] = g["_val_piotroski"].to_numpy(dtype=float)[jj]
        cols["v_gross_profit"][ii] = g["_val_gross_profit"].to_numpy(dtype=float)[jj]
        passf[ii] = g["_pass_fundamental"].to_numpy(dtype=bool)[jj]
        avail[ii] = g["fund_available"].to_numpy(dtype=bool)[jj]
        fend[ii] = pd.to_datetime(g["end_latest"]).to_numpy(dtype="datetime64[ns]")[jj]
        fep[ii] = e[jj]
    f["cik"] = ciks
    f["has_file"] = f["cik"].isin(files)
    for c, v in cols.items():
        f[c] = v
    f["fund_available"], f["pass_fund"] = avail, passf
    f["fund_end"] = pd.Series(pd.to_datetime(fend)).dt.strftime("%Y-%m-%d")
    f["fund_epoch"] = pd.Series(pd.to_datetime(fep)).dt.strftime("%Y-%m-%d")
    f["fund_age_days"] = (T - fend) / np.timedelta64(1, "D")
    f["fund_stale"] = f["fund_age_days"] > PL.STALE_FUND_DAYS
    f["fund4"] = f[[f"s_{k}" for k in PL.FUND4]].notna().all(axis=1)
    f["distress"] = (f["v_altman_z"] < PL.ALT_FLOOR) & (f["v_piotroski"] <= PL.PIO_FLOOR)
    f["dd_score"] = [float(scoring.drawdown_score(x)) for x in f["dd"]]
    f["dd_score_old"] = [float(scoring.drawdown_score(x)) for x in f["dd_old"]]
    w = D.l_weights()
    F4 = [f[f"s_{k}"].to_numpy(float) for k in PL.FUND4]
    S = np.column_stack([f["dd_score"].to_numpy(float), f["atr_score"].to_numpy(float)] + F4)
    f["L"] = WL.composite(S, w)
    f["Lx"] = WL.composite(S[:, 1:], w[1:])
    f["L_old"] = WL.composite(np.column_stack([f["dd_score_old"].to_numpy(float), f["atr_score"].to_numpy(float)] + F4), w)
    f["L_study"] = WL.composite(np.column_stack([f["dd_score_old"].to_numpy(float), f["atr_score_close"].to_numpy(float)] + F4), w)
    f["gate"] = f["eng_ok"] & (f["atr_pct"] <= PL.ATR_GATE)
    f["gate_f"] = f["gate"] & f["fund4"] & ~f["distress"]
    return f


def counts(data) -> None:
    rows = []
    for line in PL.LINES:
        fp = data / "us_panel" / f"feat_{line}.parquet"
        if not fp.exists():
            continue
        f = pd.read_parquet(fp)
        for T, g in f.groupby("date"):
            r = {"line": line, "date": T.strftime("%Y-%m-%d"), "n_panel": len(g), "n_gate": int(g["gate"].sum()), "n_gate_f": int(g["gate_f"].sum()),
                 "hist5_bars_median": float(g["hist5_bars"].median()), "hist5_full_share": float((g["hist5_bars"] >= 1200).mean()),
                 "hist5_trunc": int(g["hist5_trunc"].sum()), "has_file_share": float(g["has_file"].mean()), "fund4_share": float(g["fund4"].mean()),
                 "fund_stale_in_fund4": int((g["fund4"] & g["fund_stale"]).sum())}
            dd = g["dd"].to_numpy()
            for u in PL.UNIVERSES:
                m = PL.universe_mask(dd, u)
                r[f"n_{u}"] = int(m.sum())
                r[f"g_{u}"] = int((m & g["gate"].to_numpy()).sum())
                r[f"gf_{u}"] = int((m & g["gate_f"].to_numpy()).sum())
                r[f"f4_{u}"] = float(g["fund4"].to_numpy()[m & g["gate"].to_numpy()].mean()) if (m & g["gate"].to_numpy()).any() else np.nan
            r["n_old_crashed"] = int((g["dd_old"] >= 50).sum())
            r["old_not_crashed_but_true_crashed"] = int(((g["dd_old"] < 50) & (g["dd"] >= 50)).sum())
            rows.append(r)
    pd.DataFrame(rows).to_csv(PL.EXP / "premise_us_panel_counts.csv", index=False)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=None)
    ap.add_argument("--lines", nargs="+", default=list(PL.LINES))
    ap.add_argument("--cut", default=None, help="이 날짜 뒤의 봉을 버리고 만든다(미래 참조 점검)")
    ap.add_argument("--tag", default="")
    ap.add_argument("--fund-only", action="store_true")
    args = ap.parse_args()
    data = PL.data_dir(args.data)
    out = data / "us_panel"
    if not args.fund_only:
        t0 = time.time()
        allb, series = PL.load_series(data, cut=args.cut)
        deep = PL.load_deep(data)
        uni = PL.load_universe(data)
        trunc = set(uni.loc[uni["truncated"], "ticker"])
        print(f"종목 {len(allb)} (엔진 시계열 {len(series)}, 옛 종가 {len(deep)}) · {time.time() - t0:.0f}s", flush=True)
        M = PL.make_market(series)
        for line in args.lines:
            df = build_line(line, allb, M, deep, trunc, args.cut)
            df = attach_fund(df, data)
            df.to_parquet(out / f"feat_{line}{args.tag}.parquet", index=False)
            print(f"  [{line}] {len(df)}행 · 신호일 {df['date'].nunique()} · 종목 {df['ticker'].nunique()} · {time.time() - t0:.0f}s", flush=True)
        del allb, series, M
    else:
        for line in args.lines:
            fp = out / f"feat_{line}{args.tag}.parquet"
            df = attach_fund(pd.read_parquet(fp), data)
            df.to_parquet(fp, index=False)
            print(f"  [{line}] 재무 다시 붙임: fund4 {int(df['fund4'].sum())}행", flush=True)
    if not args.cut:
        counts(data)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
