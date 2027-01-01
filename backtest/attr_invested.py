#!/usr/bin/env python3
"""attr_invested.py — (계획서 §3·§6의 참고 행을 보강) "투자된 돈 1원이 1년에 번 것"을 산술 평균으로 잰다. 줄마다.

  값 = Σ(그날 손익) ÷ Σ(그날 일한 돈) × 연 거래일 수   — 일한 돈 = 그날 주식에 들어가 있던 금액(전날 자산 대비)
  이어 붙인 곡선(W4x 등)은 투자 비중이 작을 때 남은 몇 종목의 흔들림이 그대로 복리로 깎이므로, 산술 평균을 본다.
  대상: 묶음 계좌 W2(풀)·W2s(풀 + 손절)·W3(상위 15)·W4(상위 15 + 손절), 계좌 W5~W8·손절만 끈 계좌, 지수(같은 날·같은 비중).
  범위(달 블록 부트스트랩, 같은 달을 두 계좌에 적용)는 시장별 주 줄에만 붙인다.

출력: exports/attr_invested.csv
  python backtest/attr_invested.py
"""
from __future__ import annotations

import gc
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

DIFFS = [("W4", "W3"), ("W2s", "W2"), ("W3", "W2"), ("W4", "W2s"), ("W8", "W4"), ("W7", "W6"), ("L_NOSTOP", "W8")]


def ratio(pnl: np.ndarray, base: np.ndarray, spy: float) -> float:
    s = base.sum()
    return float(pnl.sum() / s * spy) if s > 1e-12 else float("nan")


def main() -> int:
    rows = []
    for mk in ("KR", "US"):
        M = A.AMarket(mk)
        for li, (day, rank) in enumerate(A.LINES[mk]):
            M.set_line(day, rank)
            primary = li == 0
            tag = {"market": mk, "line": A.line_key(day, rank), "line_name": A.line_name(day, rank), "primary": primary}
            dates, spy = M.ddates, M.spy
            bm = M.boot_mat(2000) if primary else None
            idx = M.bench_tr[M.d0:] / M.bench_tr[M.d0]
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
                    rec = {**tag, "account": nm, "label": W.LABEL.get(nm, nm), "period": pn, "invested_share": float(base[m].mean()),
                           "ret_per_invested": ratio(pnl[m], base[m], spy), "index_same_exposure": ratio(base[m] * ri[m], base[m], spy),
                           "excess_vs_index": ratio(pnl[m] - base[m] * ri[m], base[m], spy)}
                    if pn == "전체" and bm is not None:
                        rec["lo"], rec["hi"] = A.boot_ratio_days(pnl, base, bm, spy)
                        rec["excess_lo"], rec["excess_hi"] = A.boot_ratio_days(pnl - base * ri, base, bm, spy)
                    rows.append(rec)
            for a, b in DIFFS:
                (pa, ba), (pb, bb) = acc[a], acc[b]
                rec = {**tag, "account": f"{a} − {b}", "label": "차이", "period": "전체",
                       "ret_per_invested": ratio(pa, ba, spy) - ratio(pb, bb, spy)}
                if bm is not None:
                    mat, lens = bm
                    a0, a1, b0_, b1 = (np.append(x, 0.0) for x in (pa, ba, pb, bb))
                    v = np.empty(len(lens))
                    for i in range(0, len(lens), 400):
                        ix = mat[i:i + 400]
                        with np.errstate(invalid="ignore", divide="ignore"):
                            v[i:i + 400] = (a0[ix].sum(axis=1) / a1[ix].sum(axis=1) - b0_[ix].sum(axis=1) / b1[ix].sum(axis=1)) * spy
                    v = v[np.isfinite(v)]
                    rec["lo"], rec["hi"] = float(np.quantile(v, 0.025)), float(np.quantile(v, 0.975))
                for i, (pn, lo, hi) in enumerate(A.PERIODS[mk]):
                    m = A.sub_mask(dates, lo, hi)
                    rec[f"p{i}"] = ratio(pa[m], ba[m], spy) - ratio(pb[m], bb[m], spy)
                rows.append(rec)
        print(f"[{mk}] 끝", flush=True)
        del M
        gc.collect()
    df = pd.DataFrame(rows)
    df.round(5).to_csv(A.EXP / "attr_invested.csv", index=False)
    pd.set_option("display.width", 240)
    pd.set_option("display.max_rows", 300)
    d = df[(df["period"] == "전체") & (df["label"] == "차이")]
    print(d.pivot_table(index=["market", "line"], columns="account", values="ret_per_invested", sort=False).round(3).to_string())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
