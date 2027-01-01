#!/usr/bin/env python3
"""scoreq_fresh.py — "새 칸"의 수익률: 12월 22일에 창이 끝나지 않아 평가되지 못한 코호트·지평을 가진 만큼으로 잰다.

사전 등록 §1.3·§6. 로컬 시세(KR ~2026-12-22, US ~2026-12-21)만 쓴다 — 네트워크 없음.
  KR 2026-09-30 코호트 60일 창 · KR 2026-06-30 코호트 120일 창 · KR 2025-12-31 코호트 250일 창
  US 2026-09-30 코호트 60일 창 · US 2025-12-31 코호트 250일 창
실제 거래일 수(h_actual)는 시장 달력에서 T 뒤에 남은 날 수(명목 지평보다 작을 때만 새 칸이다).
규칙은 wopt_oos_panel 과 같다: 종목 시세가 창 끝까지 있으면 그 값, 먼저 끊겼으면(ended) 마지막 체결가까지 보유, 그 밖은 결측.

  python backtest/scoreq_fresh.py      → exports/scoreq_fresh_returns.csv, exports/scoreq_fresh_meta.json
검산: 이미 끝난 칸(2026-06-30 코호트 60일)을 같은 함수로 다시 계산해 패널의 fwd_60 과 비교한다.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import scoreq_lib as Q  # noqa: E402
from wopt_oos_panel import load_linked  # noqa: E402


def fwd(series: dict, meta: pd.DataFrame, rows: pd.DataFrame, h: int) -> tuple[np.ndarray, np.ndarray, int]:
    ended = dict(zip(meta["ticker"], meta["ended"]))
    out, trunc, bad = np.full(len(rows), np.nan), np.zeros(len(rows), bool), 0
    for k, (t, pos, bar) in enumerate(zip(rows["ticker"], rows["pos"], pd.to_datetime(rows["bar_date"]))):
        s = series.get(t)
        pos = int(pos)
        if s is None or pos >= len(s) or pd.Timestamp(s["date"].iloc[pos]) != bar:
            bad += 1
            continue
        c = s["close"].to_numpy(float)
        j = pos + h
        if j < len(c):
            out[k] = (c[j] - c[pos]) / c[pos] * 100.0
        elif ended.get(t, False):
            out[k] = (c[-1] - c[pos]) / c[pos] * 100.0
            trunc[k] = True
    return out, trunc, bad


def main() -> int:
    recs, info = [], {}
    for mk in ("KR", "US"):
        series, meta, cal = load_linked(mk)
        panel = pd.read_parquet(Q.data_path(f"wopt_oos_panel_{mk}.parquet"))
        panel["date"] = pd.to_datetime(panel["date"])
        cal_vals = cal.values
        # 검산: 끝난 칸을 다시 계산
        chk = panel[panel["date"] == "2026-06-30"]
        v, _, bad = fwd(series, meta, chk, 60)
        ref = chk["fwd_60"].to_numpy(float)
        both = np.isfinite(v) & np.isfinite(ref)
        print(f"[{mk}] 검산(2026-06-30 코호트 60일): 비교 {int(both.sum())}행 · 최대 차이 {np.nanmax(np.abs(v[both] - ref[both])):.2e} · "
              f"한쪽만 값 {int((np.isfinite(v) != np.isfinite(ref)).sum())} · 정렬 불일치 {bad}", flush=True)
        for T, h_nom in Q.FRESH_CELLS[mk].items():
            Tts = pd.Timestamp(T)
            cp = int(np.searchsorted(cal_vals, np.datetime64(Tts), side="right")) - 1
            h_act = len(cal_vals) - 1 - cp
            rows = panel[panel["date"] == Tts]
            if h_act >= h_nom:
                print(f"[{mk}] {T} {h_nom}일 창은 이미 끝났다(남은 거래일 {h_act}) — 새 칸이 아니다", flush=True)
                continue
            already = int(rows[f"fwd_{h_nom}"].notna().sum())
            v, tr, bad = fwd(series, meta, rows, h_act)
            print(f"[{mk}] {T} 코호트 {len(rows)}종목 · 명목 {h_nom}일 → 실제 {h_act}거래일({h_act / h_nom:.0%}) · 달력 끝 {pd.Timestamp(cal_vals[-1]).date()} · "
                  f"값 {int(np.isfinite(v).sum())} (마지막 체결가까지 보유 {int(tr.sum())}) · 결측 {int(np.isnan(v).sum())} · "
                  f"정렬 불일치 {bad} · 패널에 이미 값이 있던 행 {already}", flush=True)
            info[f"{mk}_{T}_{h_nom}"] = {"h_actual": int(h_act), "n": int(len(rows)), "n_value": int(np.isfinite(v).sum()),
                                         "n_trunc": int(tr.sum()), "calendar_end": str(pd.Timestamp(cal_vals[-1]).date()),
                                         "cohort_mean": float(np.nanmean(v)), "cohort_median": float(np.nanmedian(v))}
            for t, x, z in zip(rows["ticker"], v, tr):
                recs.append({"market": mk, "ticker": t, "date": T, "h_nominal": h_nom, "h_actual": h_act,
                             "fwd": x, "trunc": bool(z)})
    out = pd.DataFrame(recs)
    out.to_csv(Q.EXP / "scoreq_fresh_returns.csv", index=False)
    (Q.EXP / "scoreq_fresh_meta.json").write_text(json.dumps(info, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"→ exports/scoreq_fresh_returns.csv ({len(out)}행)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
