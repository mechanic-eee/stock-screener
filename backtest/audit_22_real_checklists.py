#!/usr/bin/env python3
"""audit_22_real_checklists.py — 저장소에 있는 실제 주간 체크리스트(exports/recommend-2026-*.md)와 시뮬레이션 패널을 견준다.

  1. 체크리스트에 찍힌 ATR%(운영 값)는 패널의 종가 ATR%와 OHLC ATR% 가운데 어느 쪽인가.
  2. 실제 상위 15(통과 + 탈락)와 가장 가까운 월말 패널의 상위 15가 얼마나 겹치는가 — 종가 ATR 순위 대 OHLC ATR 순위.
     (그때의 운영 순위에는 밸류에이션 .15가 들어 있었고 한국 분기 손익 오류가 고쳐지기 전이라 겹침은 어차피 제한적이다.)
  3. 실제 상위 15에서 게이트별로 몇 개가 빠졌는가.
출력: exports/audit_real_checklists.json
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass
import audit_replay as A  # noqa: E402

EXP = A.EXP
HEAD = re.compile(r"^## (?:⭐ )?(\S+) — .*\((KR|US)\) · 점수 ([\d.]+)(?: · (?:KR|US) (\d+)/(\d+)위)?.*ATR ([\d.]+)%")
DROP = re.compile(r"^- (\S+) \((KR|US), 점수 ([\d.]+)\): (.*)$")
ASOF = re.compile(r"시세 기준일: (\d{4}-\d{2}-\d{2})")

out: dict = {"files": {}}
worlds = {mk: A.World(mk, EXP / "exit_ohlc_cache" / "tmsim_shipped") for mk in ("KR", "US")}
rows_atr, rows_ov = [], []
for fp in sorted(EXP.glob("recommend-2026-*.md")):
    txt = fp.read_text(encoding="utf-8").splitlines()
    asof = next((ASOF.search(x).group(1) for x in txt if ASOF.search(x)), None)
    items, drops = [], []
    for line in txt:
        m = HEAD.match(line)
        if m:
            items.append({"ticker": m.group(1), "market": m.group(2), "score": float(m.group(3)), "rank": int(m.group(4)) if m.group(4) else None, "atr_ops": float(m.group(6))})
            continue
        m = DROP.match(line)
        if m:
            why = m.group(4)
            kind = "fund_missing" if "펀더 결측" in why else ("atr" if why.startswith("ATR") else ("distress" if "부도" in why else ("liquidity" if "유동성" in why else "other")))
            drops.append({"ticker": m.group(1), "market": m.group(2), "kind": kind})
    rec = {"asof": asof, "finalists": len(items), "dropped": len(drops), "drop_kinds": pd.Series([d["kind"] for d in drops]).value_counts().to_dict() if drops else {}}
    if asof is None:
        out["files"][fp.name] = rec
        continue
    Tn = np.datetime64(pd.Timestamp(asof))
    for mk, W in worlds.items():
        real = [x["ticker"] for x in items if x["market"] == mk] + [d["ticker"] for d in drops if d["market"] == mk]
        if not real:
            continue
        # 1. ATR 정의
        for x in (i for i in items if i["market"] == mk):
            s = W.stocks.get(x["ticker"])
            if s is None:
                continue
            si = int(np.searchsorted(s.dates, Tn, side="right")) - 1
            if si < 20 or (pd.Timestamp(asof) - pd.Timestamp(s.dates[si])).days > 5:
                continue
            c = s.c[: si + 1]
            tr = np.abs(np.diff(c))
            a = tr[0]
            for v in tr[1:]:
                a += (v - a) / 14.0
            rows_atr.append({"file": fp.name, "market": mk, "ticker": x["ticker"], "atr_ops": x["atr_ops"], "atr_ohlc": float(s.atr[si] / s.c[si] * 100.0),
                             "atr_closeonly": float(a / c[-1] * 100.0)})
        # 2. 가장 가까운 월말 패널의 상위 15(결측을 먼저 뺀 연구의 순위)와의 겹침
        k = int(np.argmin([abs((T - pd.Timestamp(asof)).days) for T in W.months]))
        ov = {}
        for mode in ("panel", "ohlc"):
            W.recandidate(atr_score=mode)
            ov[mode] = len(set(real) & {c.ticker for c in W.top[k]})
        W.recandidate()
        rows_ov.append({"file": fp.name, "market": mk, "asof": asof, "panel_month": str(W.months[k].date()), "real_top15": len(real),
                        "common_with_closeonly_rank": ov["panel"], "common_with_ohlc_rank": ov["ohlc"],
                        "real_in_ohlc_cache": int(sum(t in W.stocks for t in real))})
    out["files"][fp.name] = rec
da, do = pd.DataFrame(rows_atr), pd.DataFrame(rows_ov)
out["atr_definition"] = {mk: {"n": int(len(g)), "ops_over_ohlc_median": float((g["atr_ops"] / g["atr_ohlc"]).median()),
                              "ops_over_closeonly_median": float((g["atr_ops"] / g["atr_closeonly"]).median()),
                              "abs_diff_vs_ohlc_median": float((g["atr_ops"] - g["atr_ohlc"]).abs().median()),
                              "abs_diff_vs_closeonly_median": float((g["atr_ops"] - g["atr_closeonly"]).abs().median())} for mk, g in da.groupby("market")}
out["overlap"] = do.to_dict(orient="records")
out["overlap_mean"] = {mk: {"closeonly": float(g["common_with_closeonly_rank"].mean()), "ohlc": float(g["common_with_ohlc_rank"].mean()),
                            "real_top15_mean": float(g["real_top15"].mean())} for mk, g in do.groupby("market")}
print(json.dumps(out["atr_definition"], ensure_ascii=False))
print(do.to_string(index=False))
print(json.dumps(out["overlap_mean"], ensure_ascii=False))
print(json.dumps({k: v for k, v in out["files"].items()}, ensure_ascii=False)[:1500])
(EXP / "audit_real_checklists.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
