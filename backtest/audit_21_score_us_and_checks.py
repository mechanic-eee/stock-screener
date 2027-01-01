#!/usr/bin/env python3
"""audit_21_score_us_and_checks.py — 점수 질문 검증의 나머지 대조(내 함수로).

  1. 미국 V15: 표본내·표본외(12월분) 헤드라인 Δ.
  2. 한국 V15의 지평별 부트스트랩 구간(사전 등록 기준 A)과 2분기 블록.
  3. 날짜가 겹치는 창을 고려한 보수적 읽기: 표본내 11날짜를 겹치지 않는 해(250일 지평은 4분기마다 하나)로 솎았을 때의 Δ.
  4. 한국 가치 지표의 시점: 시가총액을 되살릴 때 쓴 주식수의 회계연도가 T에서 볼 수 있던 것인가(options_panel의 _raw_psr 와
     사업보고서 매출로 역산한 시총 ÷ 당시 주가 = 주식수 → 그 값이 **나중 해** 보고서의 주식수와 더 가까운 행이 있는가는
     보고서 원본이 필요해 하지 않는다. 대신 분기 사이 PSR 점프로 단위 오류의 빈도를 잰다).
  5. 2026-09-30 코호트 재무 신호 csv: 기준 회계연도와 가용률.
출력: exports/audit_score_checks.json
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import audit_20_score_v15 as S  # noqa: E402

EXP = S.EXP
out: dict = {}
V15 = {**S.LIVE, **{k: .05 for k in S.VAL3}}
rets = {h: f"fwd_{h}" for h in S.H}

# 1. 미국
p = pd.read_parquet(EXP / "options_panel_US.parquet")
p["date"] = pd.to_datetime(p["date"])
p = p.sort_values(["date", "ticker"]).reset_index(drop=True)
ins = p[(p["sample"] == "in") & p["clean"]].reset_index(drop=True)
oos = p[(p["sample"] == "oos") & (p["date"] <= "2026-06-30")].reset_index(drop=True)
out["US"] = {}
for name, df in (("in", ins), ("oos", oos)):
    d = S.delta_table(df, S.composite(df, S.LIVE), S.composite(df, V15), rets)
    out["US"][name] = {k: v for k, v in d.items() if k != "head_by_date"}
    print(f"[US {name}] L IC " + " / ".join(f"{d[str(h)]['base_ic']:+.3f}" for h in S.H) + " | V15 Δ " + " / ".join(f"{d[str(h)]['d']:+.4f} ({d[str(h)]['win']}/{d[str(h)]['n']})" for h in S.H)
          + f" | 헤드라인 {d['head']:+.4f} CI {d.get('head_ci_block4')}")

# 2·3. 한국: 지평별 구간, 겹치지 않게 솎기
k = pd.read_parquet(EXP / "options_panel_KR.parquet")
k["date"] = pd.to_datetime(k["date"])
k = k.sort_values(["date", "ticker"]).reset_index(drop=True)
kin = k[(k["sample"] == "in") & k["clean"]].reset_index(drop=True)
base, var = S.composite(kin, S.LIVE), S.composite(kin, V15)
out["KR"] = {"by_horizon": {}}
for h in S.H:
    d = (S.per_date(kin, var, f"fwd_{h}") - S.per_date(kin, base, f"fwd_{h}")).dropna()
    lo4, hi4 = S.block_boot(d.to_numpy(), block=4)
    lo2, hi2 = S.block_boot(d.to_numpy(), block=2)
    step = {60: 1, 120: 2, 250: 4}[h]          # 이 지평의 창이 서로 겹치지 않게 하는 간격(분기 수)
    thin = [float(d.iloc[s::step].mean()) for s in range(step)]
    out["KR"]["by_horizon"][h] = {"d": float(d.mean()), "ci_block4": [lo4, hi4], "ci_block2": [lo2, hi2], "win": int((d > 0).sum()), "n": int(len(d)),
                                  "non_overlapping_subsets_mean": thin, "non_overlapping_n": [int(len(d.iloc[s::step])) for s in range(step)],
                                  "by_date": {str(x.date()): round(float(v), 4) for x, v in d.items()}}
    print(f"[KR 표본내 {h}일] Δ {d.mean():+.4f} 블록4 [{lo4:+.4f}, {hi4:+.4f}] 블록2 [{lo2:+.4f}, {hi2:+.4f}] 이긴 날짜 {(d > 0).sum()}/{len(d)} · 겹치지 않게 솎은 부분표본 평균 {[round(x, 4) for x in thin]}")
# 부호 검정(날짜 독립 가정 — 참고)
from math import comb
hd = pd.concat({h: (S.per_date(kin, var, f"fwd_{h}") - S.per_date(kin, base, f"fwd_{h}")) for h in S.H}, axis=1).mean(axis=1)
w, n = int((hd > 0).sum()), int(len(hd))
out["KR"]["sign_test_p_one_sided"] = float(sum(comb(n, i) for i in range(w, n + 1)) / 2 ** n)
print(f"[KR 표본내] 헤드라인 Δ 이긴 날짜 {w}/{n} → 부호 검정 한쪽 p = {out['KR']['sign_test_p_one_sided']:.4f} (날짜가 독립이라는 가정)")

# 4. PSR 점프(단위 오류의 빈도): 같은 종목의 이웃 분기 사이 PSR ÷ 주가 변화
k2 = k[k["_raw_psr"].notna()].sort_values(["ticker", "date"]).copy()
px = pd.concat([pd.read_parquet(EXP / "sigcand_panel_KR.parquet", columns=["ticker", "date", "close_T"]) if "close_T" in pd.read_parquet(EXP / "sigcand_panel_KR.parquet").columns else pd.DataFrame(columns=["ticker", "date", "close_T"]),
                pd.read_parquet(EXP / "wopt_oos_panel_KR.parquet", columns=["ticker", "date", "close_T"])], ignore_index=True)
px["date"] = pd.to_datetime(px["date"])
k2 = k2.merge(px, on=["ticker", "date"], how="left")
k2["prev_psr"] = k2.groupby("ticker")["_raw_psr"].shift(1)
k2["prev_px"] = k2.groupby("ticker")["close_T"].shift(1)
k2["prev_date"] = k2.groupby("ticker")["date"].shift(1)
adj = k2[(k2["date"] - k2["prev_date"]).dt.days.between(80, 100) & k2["prev_px"].notna() & k2["close_T"].notna()].copy()
adj["ratio"] = (adj["_raw_psr"] / adj["prev_psr"]) / (adj["close_T"] / adj["prev_px"])
adj["fy_change"] = adj["date"].dt.month == 6          # 6월 말 코호트에서 회계연도가 바뀐다(4월 1일 규칙)
jump = (adj["ratio"] > 2.5) | (adj["ratio"] < 0.4)
out["KR"]["psr_unit_jumps"] = {"pairs": int(len(adj)), "pairs_with_price_in_both": int(len(adj)),
                               "jump_share_same_fy": float(jump[~adj["fy_change"]].mean()) if (~adj["fy_change"]).any() else None,
                               "jump_share_fy_change": float(jump[adj["fy_change"]].mean()) if adj["fy_change"].any() else None,
                               "jump_share_by_year_fy_change": {int(y): float(v) for y, v in jump[adj["fy_change"]].groupby(adj.loc[adj["fy_change"], "date"].dt.year).mean().items()}}
print("[KR PSR 단위 점프] " + json.dumps(out["KR"]["psr_unit_jumps"], ensure_ascii=False))

# 5. 9월 코호트 재무 csv
fs = pd.read_csv(EXP / "scoreq_fund_2026-09-30.csv", dtype={"ticker": str})
out["sept_fund"] = {}
for mk, g in fs.groupby("market"):
    f4 = g[[f"_score_{x}" for x in ("fundamental", "altman_z", "piotroski", "gross_profit")]].notna().all(axis=1)
    out["sept_fund"][mk] = {"rows": int(len(g)), "fund_available": float(g["fund_available"].mean()), "fund4": float(f4.mean()),
                            "fund_period_counts": g["fund_period"].value_counts().head(6).to_dict(),
                            "periods_after_T": int((pd.to_datetime(g["fund_period"], errors="coerce") > pd.Timestamp("2026-09-30")).sum())}
print("[9월 코호트 재무] " + json.dumps(out["sept_fund"], ensure_ascii=False))
(EXP / "audit_score_checks.json").write_text(json.dumps(out, ensure_ascii=False, indent=1, default=float), encoding="utf-8")
