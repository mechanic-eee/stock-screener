#!/usr/bin/env python3
"""attr_invested.py — (계획서 §3·§6의 참고 행을 보강) "투자된 돈 1원이 1년에 번 것"을 산술 평균으로 잰다.

  값 = Σ(그날 손익) ÷ Σ(그날 일한 돈) × 252   — 일한 돈 = 그날 주식에 들어가 있던 금액(전날 자산 대비)
  이어 붙인 곡선(W4x 등)은 투자 비중이 작을 때 남은 몇 종목의 흔들림이 그대로 복리로 깎이므로, 산술 평균을 함께 본다.
  대상: 묶음 계좌 W2(풀)·W2s(풀 + 손절)·W3(상위 15)·W4(상위 15 + 손절), 계좌 W5~W8(순위 계좌), 지수.
  범위: 달 블록 부트스트랩(같은 달을 두 계좌에 적용).

출력: exports/attr_invested.csv
  python backtest/attr_invested.py
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

import attr_lib as A  # noqa: E402
import attr_waterfall as W  # noqa: E402
import tmsim_core as C  # noqa: E402


def ratio(pnl: np.ndarray, base: np.ndarray, ix=None) -> float:
    if ix is not None:
        pnl, base = pnl[ix], base[ix]
    s = base.sum()
    return float(pnl.sum() / s * 252.0) if s > 1e-12 else float("nan")


def main() -> int:
    rows = []
    for mk in ("KR", "US"):
        M = A.AMarket(mk, with_all=False)
        d0 = M.cp[0]
        dates = M.cal[d0:]
        days = M.boot_days(B=2000)
        idx = M.bench[d0:] / M.bench[d0]
        ri = idx[1:] / idx[:-1] - 1.0
        acc: dict[str, tuple[np.ndarray, np.ndarray]] = {}
        for nm, lists, sk in (("W2", M.pool, None), ("W2s", M.pool, C.STOP_K), ("W3", M.top, None), ("W4", M.top, C.STOP_K)):
            s = M.sleeves(lists, sk)
            acc[nm] = (s["pnl"][1:], s["base"][1:])
        for nm in ("W5", "W6", "W7", "W8", "L_NOSTOP"):
            r = M.run_x(W.ENGINE[nm], M.ranked(), detail=True)
            eq, inv, buy = r["equity"], r["inv_val"], r["buy_val"]
            acc[nm] = (eq[1:] / eq[:-1] - 1.0, np.minimum((inv[:-1] + buy[1:]) / eq[:-1], 1.0))
        periods = [("전체", str(pd.Timestamp(dates[0]).date()), "2027-01-01")] + list(A.PERIODS[mk])
        for nm, (pnl, base) in acc.items():
            for pn, lo, hi in periods:
                m = A.sub_mask(dates, lo, hi)
                rec = {"market": mk, "account": nm, "label": W.LABEL.get(nm, {"L_NOSTOP": "운영 계좌에서 손절만 끔"}.get(nm, nm)), "period": pn,
                       "invested_share": float(base[m].mean()), "ret_per_invested": ratio(pnl[m], base[m]),
                       "index_same_exposure": ratio(base[m] * ri[m], base[m]),
                       "excess_vs_index": ratio(pnl[m] - base[m] * ri[m], base[m])}
                if pn == "전체":
                    bs = np.array([ratio(pnl, base, ix) for ix in days])
                    be = np.array([ratio(pnl - base * ri, base, ix) for ix in days])
                    rec.update(lo=float(np.nanquantile(bs, 0.025)), hi=float(np.nanquantile(bs, 0.975)),
                               excess_lo=float(np.nanquantile(be, 0.025)), excess_hi=float(np.nanquantile(be, 0.975)))
                rows.append(rec)
        for a, b in (("W4", "W3"), ("W2s", "W2"), ("W3", "W2"), ("W4", "W2s"), ("W8", "W4"), ("L_NOSTOP", "W8")):
            (pa, ba), (pb, bb) = acc[a], acc[b]
            d = ratio(pa, ba) - ratio(pb, bb)
            bs = np.array([ratio(pa, ba, ix) - ratio(pb, bb, ix) for ix in days])
            rec = {"market": mk, "account": f"{a} − {b}", "label": "차이", "period": "전체", "ret_per_invested": d,
                   "lo": float(np.nanquantile(bs, 0.025)), "hi": float(np.nanquantile(bs, 0.975))}
            for i, (pn, lo, hi) in enumerate(A.PERIODS[mk]):
                m = A.sub_mask(dates, lo, hi)
                rec[f"p{i}"] = ratio(pa[m], ba[m]) - ratio(pb[m], bb[m])
            rows.append(rec)
        print(f"[{mk}] 끝", flush=True)
    df = pd.DataFrame(rows)
    df.round(5).to_csv(A.EXP / "attr_invested.csv", index=False)
    pd.set_option("display.width", 220)
    pd.set_option("display.max_rows", 200)
    print(df[df["period"] == "전체"].round(3).to_string())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
