#!/usr/bin/env python3
"""audit_15_midmonth.py — 같은 규칙·같은 기간을 **진입 날짜만 보름 옮겨서**(매달 15일) 다시 돌린다.

원 연구의 계좌 곡선은 "월말 진입"이라는 한 가지 날짜 선택에서 나온 한 줄이다. 무작위 기준선은 종목 운을 보여 주지만
날짜 운은 보여 주지 않는다. 같은 함수(tmsim_panel.build_price_panel + wopt_oos_panel.add_fundamentals, 캐시 전용)로
매달 15일의 후보 패널을 만들어 두 번째 구현으로 돌린다. 네트워크 없음.

  python backtest/audit_15_midmonth.py --market KR [--seeds 1000]
출력: exports/exit_ohlc_cache/audit_mid/panel_{KR,US}.parquet(git 제외), exports/audit_midmonth.json
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass
import tmsim_panel as TP  # noqa: E402  (소켓 차단)
import audit_replay as A  # noqa: E402

EXP = A.EXP
OPS = Path(os.environ.get("AUDIT_OPS_EXPORTS", str(EXP)))      # 재무 캐시 4개가 있는 exports 폴더(읽기 전용)
MID = EXP / "exit_ohlc_cache" / "audit_mid"
OUT = EXP / "audit_midmonth.json"


def build(mk: str, day: int) -> pd.DataFrame:
    fp = MID / f"panel_{mk}_d{day:02d}.parquet"
    if fp.exists():
        return pd.read_parquet(fp)
    TP.W.OPS_EDGAR, TP.W.OPS_DART = OPS / "edgar_cache", OPS / "dart_cache"
    TP.W.OWN_EDGAR, TP.W.OWN_DART = OPS / "wopt_edgar_cache", OPS / "wopt_dart_cache"
    start = pd.Timestamp("2022-07-01" if mk == "KR" else "2017-07-01")
    rdates = [pd.Timestamp(year=d.year, month=d.month, day=day) for d in pd.date_range(start, "2026-11-30", freq="MS")]
    series, meta, cal = TP.load_series(mk)
    panel = TP.build_price_panel(mk, series, meta, rdates)
    added = TP.W.add_fundamentals(panel, mk, "cache")
    new = [c for c in added.columns if c not in panel.columns]
    panel = panel.join(added[new])
    for c in new:
        if c == "fund_period":
            panel[c] = panel[c].astype(object).where(panel[c].notna(), None)
        elif panel[c].dtype == object:
            panel[c] = panel[c].astype(float)
    panel = panel.sort_values(["date", "ticker"]).reset_index(drop=True)
    MID.mkdir(parents=True, exist_ok=True)
    panel.to_parquet(fp, index=False)
    return panel


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--market", required=True, choices=["KR", "US"])
    ap.add_argument("--seeds", type=int, default=1000)
    ap.add_argument("--days", type=int, nargs="+", default=[15])
    args = ap.parse_args()
    mk = args.market
    out = json.loads(OUT.read_text(encoding="utf-8")) if OUT.exists() else {}
    W = A.World(mk, EXP / "exit_ohlc_cache" / "tmsim_shipped")
    month_end_panel = W.panel.copy()
    for day in args.days:
        t0 = time.time()
        panel = build(mk, day)
        f4 = panel[[f"_score_{k}" for k in A.FUND4]].notna().all(axis=1)
        have = panel["ticker"].isin(W.stocks.keys())
        key = f"{mk}_day{day:02d}"
        out[key] = {"rows": int(len(panel)), "dates": int(panel["date"].nunique()), "fund4_share": float(f4.mean()),
                    "fund4_rows_without_ohlc": int((f4 & ~have).sum()), "fund4_rows": int(f4.sum())}
        print(f"[{mk} {day}일] 패널 {len(panel)}행 · {panel['date'].nunique()}날짜 · 펀더 4신호 {f4.mean():.0%} · OHLC 없는 4신호 행 {int((f4 & ~have).sum())}/{int(f4.sum())} ({time.time() - t0:.0f}s)", flush=True)
        for mode in ("panel", "ohlc"):
            W.recandidate(atr_score=mode, panel=panel)
            dates = W.cal[W.cp[0]:]
            r = W.run(A.Rules("B0"), W.ranked())
            m = A.metrics(r["equity"], dates)
            kinds = pd.Series([t["kind"] for t in r["trades"]]).value_counts().to_dict()
            closed = sum(v for k, v in kinds.items() if k != "open")
            idx = W.index[W.cp[0]:] / W.index[W.cp[0]]
            rec = {"start": str(pd.Timestamp(dates[0]).date()), "cagr": m["cagr"], "mdd": m["mdd"], "n_pos": len(r["trades"]),
                   "stop_share": kinds.get("stop", 0) / closed if closed else np.nan, "invested": float(r["invested"].mean()),
                   "index_cagr": A.metrics(idx, dates)["cagr"], "pool_mean": float(np.mean([len(x) for x in W.pool])),
                   "months_regime_blocked": int(sum(x["why"] == "regime" for x in r["log"])), "months_bought": int(sum(x["bought"] > 0 for x in r["log"]))}
            if args.seeds:
                cg = np.empty(args.seeds)
                for seed in range(args.seeds):
                    cg[seed] = A.metrics(W.run(A.Rules("B0"), W.random(seed))["equity"], dates)["cagr"]
                rec.update(rand_p05=float(np.quantile(cg, .05)), rand_p50=float(np.quantile(cg, .5)), rand_p95=float(np.quantile(cg, .95)),
                           pctile=float((cg < m["cagr"]).mean()))
            out[key][f"rank_atr_{mode}"] = rec
            print(f"    순위 ATR = {mode}: B0 연 {m['cagr']:+.4f} 낙폭 {m['mdd']:.4f} 포지션 {len(r['trades'])} 손절 {rec['stop_share']:.2f} 투자 {rec['invested']:.3f} 지수 {rec['index_cagr']:+.4f}"
                  + (f" | 무작위 5% {rec['rand_p05']:+.4f} 중앙 {rec['rand_p50']:+.4f} 95% {rec['rand_p95']:+.4f} · 자리 {rec['pctile']:.3f}" if args.seeds else "") + f" ({time.time() - t0:.0f}s)", flush=True)
        OUT.write_text(json.dumps(out, ensure_ascii=False, indent=1, default=float), encoding="utf-8")
    W.recandidate(panel=month_end_panel)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
