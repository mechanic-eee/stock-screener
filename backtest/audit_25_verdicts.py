#!/usr/bin/env python3
"""audit_25_verdicts.py — 사전 등록 §6의 판정을 대비 표(tmsim_contrasts.csv)에서 내 손으로 다시 내고, 저장된 판정(tmsim_summary.json)과 견준다.

사전 등록의 글을 그대로 옮긴다(원 코드의 verdicts 를 보지 않고 다시 적었다):
  바꾸자 = ① KR Δ수익 > 0 이고 구간이 0을 벗어남 ② KR Δ낙폭 ≤ +3%p ③ KR 앞·뒤 구간 부호 같음(둘 다 > 0)
           ④ KR 무작위 평균 Δ수익 > 0 이고 시드의 75% 이상이 > 0 ⑤ US Δ수익 > 0 — 전부
  지금이 낫다 = 위를 부호를 뒤집어 전부, 또는 방어 규칙(레짐·히트·손절)이 KR 낙폭을 5%p 이상 줄이고(구간이 0을 벗어남)
           무작위·미국에서도 같은 방향이면서 Δ수익 구간이 0을 품을 때
  순위: B0 연 수익이 무작위 95% 자리보다 높고 (B0 − 무작위 평균) 구간이 0을 벗어나면 "더했다", 5% 자리보다 낮으면 "깎았다"
출력: exports/audit_verdicts.json
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
EXP = ROOT / "exports"
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

con = pd.read_csv(EXP / "tmsim_contrasts.csv")
rnd = pd.read_csv(EXP / "tmsim_random.csv")
summ = json.loads((EXP / "tmsim_summary.json").read_text(encoding="utf-8"))
out = {"variants": {}, "ranking": {}}
for v in ("REG_OFF", "REG_HALF", "HEAT_OFF", "MAX10", "MAX10_R06", "QTR", "NOSTOP"):
    k = con[(con["market"] == "KR") & (con["contrast"] == f"{v} − B0")].iloc[0]
    u = con[(con["market"] == "US") & (con["contrast"] == f"{v} − B0")].iloc[0]

    def conds(sign: int) -> list[bool]:
        c1 = (sign * k["d_ret"] > 0) and ((k["d_ret_lo"] > 0) if sign > 0 else (k["d_ret_hi"] < 0))
        c2 = sign * k["d_mdd"] <= 0.03
        c3 = (sign * k["front_d_ret"] > 0) and (sign * k["back_d_ret"] > 0)
        share = k["rand_share_pos"] if sign > 0 else 1 - k["rand_share_pos"]
        c4 = (sign * k["rand_d_ret_mean"] > 0) and (share >= 0.75)
        c5 = sign * u["d_ret"] > 0
        return [bool(x) for x in (c1, c2, c3, c4, c5)]

    change, keep = conds(+1), conds(-1)
    defensive = v in ("REG_OFF", "REG_HALF", "HEAT_OFF", "NOSTOP")
    keep_def = bool(defensive and k["d_mdd"] >= 0.05 and k["d_mdd_lo"] > 0 and k["rand_d_mdd_mean"] > 0 and u["d_mdd"] > 0
                    and k["d_ret_lo"] <= 0 <= k["d_ret_hi"])
    mine = "바꾸자" if all(change) else ("지금 규칙이 낫다" if (all(keep) or keep_def) else "못 가렸다")
    theirs = summ["verdicts"][v]
    t_change = [theirs["change"][x] for x in ("c1_kr_ci", "c2_kr_mdd", "c3_kr_halves", "c4_kr_random", "c5_us_sign")]
    t_keep = [theirs["keep"][x] for x in ("c1_kr_ci", "c2_kr_mdd", "c3_kr_halves", "c4_kr_random", "c5_us_sign")]
    same = (mine == theirs["verdict"]) and (change == t_change) and (keep == t_keep)
    out["variants"][v] = {"mine": mine, "theirs": theirs["verdict"], "change": change, "keep": keep, "keep_defensive": keep_def, "identical": bool(same)}
    print(f"{v:10s} 내 판정 {mine} · 저쪽 {theirs['verdict']} · 바꾸자 {['○' if x else '×' for x in change]} · 지금이 낫다 {['○' if x else '×' for x in keep]} · 방어 유지 {keep_def} · 같음 {same}")
for mk in ("KR", "US"):
    r = rnd[(rnd["market"] == mk) & (rnd["variant"] == "B0")].iloc[0]
    c = con[(con["market"] == mk) & (con["contrast"] == "B0 − RANDOM_MEAN")].iloc[0]
    if r["ranked_cagr"] > r["cagr_p95"] and (c["d_ret_lo"] > 0 or c["d_ret_hi"] < 0):
        verdict = "더했다"
    elif r["ranked_cagr"] < r["cagr_p05"]:
        verdict = "깎았다"
    else:
        verdict = "못 가렸다"
    out["ranking"][mk] = {"ranked_cagr": float(r["ranked_cagr"]), "p05": float(r["cagr_p05"]), "p95": float(r["cagr_p95"]), "pctile": float(r["ranked_pctile"]),
                          "verdict": verdict}
    print(f"순위 [{mk}] B0 {r['ranked_cagr']:+.4f} · 무작위 5% {r['cagr_p05']:+.4f} · 95% {r['cagr_p95']:+.4f} · 자리 {r['ranked_pctile']:.3f} → {verdict}")
(EXP / "audit_verdicts.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
