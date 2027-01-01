#!/usr/bin/env python3
"""audit_09_kr_yahoo.py — 한국 B0 거래를 **다른 회사의 자료**(Yahoo .KS/.KQ)로도 대조한다(공개 일봉 페이지는 원 자료와 같은 원천이라서).

받는 것: B0 한국 종목 29개의 Yahoo 일봉(키 없음). exports/exit_ohlc_cache/audit_raw/kry_<code>.parquet 에 둔다.
견주는 것: 진입일 시가, 청산일 가격, 그 사이 수익률, 신호 봉 ATR% — 시뮬레이션 값 대 Yahoo 값.
출력: exports/audit_spotcheck_kr_yahoo.csv
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import audit_replay as A  # noqa: E402

EXP = A.EXP
RAW = EXP / "exit_ohlc_cache" / "audit_raw"
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass
pd.set_option("display.width", 260)
pd.set_option("display.max_columns", 40)
pd.set_option("display.max_rows", 300)


def fetch(code: str) -> pd.DataFrame | None:
    import yfinance as yf

    fp = RAW / f"kry_{code}.parquet"
    if fp.exists():
        d = pd.read_parquet(fp)
        return d if len(d) else None
    out = None
    for suf in (".KS", ".KQ"):
        try:
            h = yf.Ticker(code + suf).history(start="2021-06-01", auto_adjust=False, raise_errors=False)
        except Exception as e:  # noqa: BLE001
            print(f"  {code}{suf}: {type(e).__name__}", flush=True)
            h = None
        time.sleep(0.6)
        if h is not None and len(h) > 200:
            h = h.reset_index()
            out = pd.DataFrame({"date": pd.to_datetime(h["Date"]).dt.tz_localize(None).dt.normalize(), "open": h["Open"], "high": h["High"],
                                "low": h["Low"], "close": h["Close"], "volume": h["Volume"], "suffix": suf})
            break
    (out if out is not None else pd.DataFrame()).to_parquet(fp, index=False)
    return out


tr = pd.read_csv(EXP / "audit_replay_trades_KR.csv", dtype={"ticker": str})
rows = []
for code in sorted(tr["ticker"].unique()):
    d = fetch(code)
    for r in tr[tr["ticker"] == code].itertuples():
        rec = {"signal": r.signal, "ticker": code, "kind": r.kind, "entry_date": r.entry_date, "exit_date": r.exit_date,
               "ret_sim": r.exit / r.entry - 1.0, "stop_pct_sim": (r.entry - r.stop) / r.entry * 100.0}
        if d is None:
            rec["note"] = "no yahoo data"
            rows.append(rec)
            continue
        d = d[(d["open"] > 0) & (d["close"] > 0)].sort_values("date").reset_index(drop=True)
        dates = pd.to_datetime(d["date"]).to_numpy(dtype="datetime64[ns]")
        e = np.datetime64(pd.Timestamp(r.entry_date))
        x = np.datetime64(pd.Timestamp(r.exit_date))
        ei = int(np.searchsorted(dates, e))
        xi = int(np.searchsorted(dates, x))
        si = int(np.searchsorted(dates, np.datetime64(pd.Timestamp(r.signal)), side="right")) - 1
        if ei >= len(d) or xi >= len(d) or dates[ei] != e or dates[xi] != x or si < 20:
            rec["note"] = "date missing in yahoo"
            rows.append(rec)
            continue
        atr = A.wilder_atr(d["high"].to_numpy(dtype=float), d["low"].to_numpy(dtype=float), d["close"].to_numpy(dtype=float), 14)
        entry = float(d["open"].iloc[ei])
        exit_px = float(d["open"].iloc[xi]) if r.kind == "stop" else float(d["close"].iloc[xi])
        rec.update(entry_sim=r.entry, entry_yahoo=entry, exit_sim=r.exit, exit_yahoo=exit_px, ret_yahoo=exit_px / entry - 1.0,
                   stop_pct_yahoo=2.5 * float(atr[si]) / entry * 100.0, note="", suffix=d["suffix"].iloc[0])
        rows.append(rec)
df = pd.DataFrame(rows)
df["ret_diff"] = df["ret_sim"] - df["ret_yahoo"]
df["stop_pct_diff"] = df["stop_pct_sim"] - df["stop_pct_yahoo"]
df.round(6).to_csv(EXP / "audit_spotcheck_kr_yahoo.csv", index=False)
ok = df[df["note"] == ""]
print(f"거래 {len(df)} · 대조한 것 {len(ok)} · 못 한 것 {len(df) - len(ok)} {df.loc[df['note'] != '', ['ticker', 'note']].drop_duplicates().values.tolist()}")
print(f"수익률 차이 |중앙| {ok['ret_diff'].abs().median():.5f} · 최대 {ok['ret_diff'].abs().max():.5f} · 1%p 넘는 것 {(ok['ret_diff'].abs() > 0.01).sum()}")
print(f"손절 거리(%) 차이 |중앙| {ok['stop_pct_diff'].abs().median():.4f} · 최대 {ok['stop_pct_diff'].abs().max():.4f} · 0.5%p 넘는 것 {(ok['stop_pct_diff'].abs() > 0.5).sum()}")
print(f"진입가 비율(시뮬/야후)이 1에서 0.5% 넘게 벗어난 것 {((ok['entry_sim'] / ok['entry_yahoo'] - 1).abs() > 0.005).sum()}")
bad = ok[(ok["ret_diff"].abs() > 0.01) | (ok["stop_pct_diff"].abs() > 0.5) | ((ok["entry_sim"] / ok["entry_yahoo"] - 1).abs() > 0.005)]
if len(bad):
    print(bad.round(4).to_string())
