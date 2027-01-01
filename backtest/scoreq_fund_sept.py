#!/usr/bin/env python3
"""scoreq_fund_sept.py — 2026-09-30 코호트에 재무 신호를 붙인다(로컬 캐시만, 네트워크 없음).

12월의 표본외 패널(wopt_oos_panel)은 수익률이 하나도 없던 날짜(2026-09-30)의 재무를 받지 않았다. 그래서 그 코호트는
`_score_fundamental`·`altman_z`·`piotroski`·`gross_profit` 이 전부 비어 있고, 그대로 쓰면 "L"이 낙폭과 ATR만의 합성이 된다.
(이 작업의 첫 실행에서 그 상태로 새 칸을 쟀다가, 상위 15 겹침 점검에서 발견했다 — 결과 문서 §6 참조.)

같은 함수(wopt_oos_panel.add_fundamentals, 캐시 전용 모드)로 2026-09-30 코호트의 재무 신호를 만든다. 캐시에 없는 회사는 결측으로 남는다.
검산: 2026-06-30 코호트를 같은 방법으로 다시 만들어 패널에 저장된 값과 비교한다.

  python backtest/scoreq_fund_sept.py   → exports/scoreq_fund_2026-09-30.csv
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import scoreq_lib as Q  # noqa: E402
import wopt_oos_panel as OP  # noqa: E402

# 캐시 폴더는 읽기만 한다(캐시 전용 모드는 아무것도 쓰지 않는다)
OP.OPS_EDGAR, OP.OWN_EDGAR = Q.data_path("edgar_cache"), Q.data_path("wopt_edgar_cache")
OP.OPS_DART, OP.OWN_DART = Q.data_path("dart_cache"), Q.data_path("wopt_dart_cache")
SCORES = [f"_score_{k}" for k in OP.FKEYS]


def main() -> int:
    out = []
    for mk in ("KR", "US"):
        panel = pd.read_parquet(Q.data_path(f"wopt_oos_panel_{mk}.parquet"))
        panel["date"] = pd.to_datetime(panel["date"])
        chk = panel[panel["date"] == "2026-06-30"].reset_index(drop=True)
        if mk == "US":
            chk = chk.iloc[::4].reset_index(drop=True)          # 미국은 파일이 커서 4분의 1만 검산
        re = OP.add_fundamentals(chk[["ticker", "date"]], mk, "cache")
        worst, nav = 0.0, 0
        for c in SCORES:
            a, b = chk[c].to_numpy(float), re[c].to_numpy(float)
            nav += int((np.isfinite(a) != np.isfinite(b)).sum())
            both = np.isfinite(a) & np.isfinite(b)
            if both.any():
                worst = max(worst, float(np.abs(a[both] - b[both]).max()))
        print(f"[{mk}] 검산(2026-06-30 코호트 {len(chk)}행 다시 계산): 저장값과의 최대 차이 {worst:.2e} · 가용 여부가 다른 칸 {nav}", flush=True)
        todo = panel[panel["date"] == "2026-09-30"][["ticker", "date"]].reset_index(drop=True)
        add = OP.add_fundamentals(todo, mk, "cache")
        add.insert(0, "market", mk)
        cov = {c.replace("_score_", ""): round(float(add[c].notna().mean()), 2) for c in SCORES}
        ref = {c.replace("_score_", ""): round(float(panel.loc[panel["date"] == "2026-06-30", c].notna().mean()), 2) for c in SCORES}
        print(f"[{mk}] 2026-09-30 코호트 {len(add)}행 · 재무 신호 가용률 {cov}\n      (비교: 2026-06-30 코호트 {ref}) · 재무 기준 {add['fund_period'].value_counts().head(3).to_dict()}", flush=True)
        out.append(add[["market", "ticker", "date", "fund_available", "fund_period", *SCORES]])
    res = pd.concat(out, ignore_index=True)
    res["date"] = pd.to_datetime(res["date"]).dt.strftime("%Y-%m-%d")
    res.to_csv(Q.EXP / "scoreq_fund_2026-09-30.csv", index=False)
    print(f"→ exports/scoreq_fund_2026-09-30.csv ({len(res)}행)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
