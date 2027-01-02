#!/usr/bin/env python3
"""select_tables.py — 선별 지표 탐색: 결과 표(exports/select_tables.md)와 **사전 등록한 판정 규칙을 글자 그대로 적용한 결과**(exports/select_verdict.json).

  python backtest/select_tables.py

읽는 것: exports/select_signals_·select_pass_·select_placebo_·select_comp_positions_·select_comp_lono_·select_pools_·select_acct_hold_·
        select_acct_full_·select_sleeves_·select_variants_·select_explore_*_{KR,US}.csv|json, select_comp_members.json
새로 계산하는 것은 없다(표로 옮기고 규칙을 적용할 뿐이다).
"""
from __future__ import annotations

import json

import numpy as np
import pandas as pd

import select_lib as SL

E = SL.EXP
MK_NAME = {"KR": "한국", "US": "미국"}
OTHER = {"KR": "US", "US": "KR"}


def f2(x, d=2, sign=True) -> str:
    if x is None or not np.isfinite(x):
        return "—"
    return f"{x:+.{d}f}" if sign else f"{x:.{d}f}"


def rng(lo, hi, d=2) -> str:
    if lo is None or hi is None or not (np.isfinite(lo) and np.isfinite(hi)):
        return "—"
    return f"[{lo:+.{d}f} ~ {hi:+.{d}f}]"


def pc(x, d=1, sign=True) -> str:
    if x is None or not np.isfinite(x):
        return "—"
    return f"{x * 100:+.{d}f}" if sign else f"{x * 100:.{d}f}"


def prng(lo, hi, d=1) -> str:
    if lo is None or hi is None or not (np.isfinite(lo) and np.isfinite(hi)):
        return "—"
    return f"[{lo * 100:+.{d}f} ~ {hi * 100:+.{d}f}]"


def md(rows: list[list], head: list[str], align: str | None = None) -> str:
    al = align or ("l" + "r" * (len(head) - 1))
    out = ["| " + " | ".join(head) + " |", "|" + "|".join("---" if a == "l" else "---:" for a in al) + "|"]
    out += ["| " + " | ".join(str(c) for c in r) + " |" for r in rows]
    return "\n".join(out)


def signal_table(sg: pd.DataFrame, pool: str, u: str) -> str:
    x = sg[(sg["pool"] == pool) & (sg["universe"] == u)]
    d, h = x[x["sample"] == "발견"].set_index("signal"), x[x["sample"] == "보류"].set_index("signal")
    rows = []
    for key, sign, src, label in SL.SIGNALS + SL.REF_SIGNALS + SL.EXPLORE_SIGNALS:
        if key not in d.index:
            continue
        a, b = d.loc[key], h.loc[key] if key in h.index else None
        if key in SL.SIG_KEYS:
            verdict = ("발견 통과" if a["disc_pass"] else ("반대 부호" if a["opposite"] else "—"))
            if a["disc_pass"] and b is not None:
                verdict += " → 보류 확인" if b["hold_ok"] else " → 보류에서 사라짐"
            if a["disc_pass"] and key in SL.CONTAMINATED:
                verdict += "(이미 본 신호)"
        else:
            verdict = "참고" if src == "참고" else "탐색"
        cells = [f"`{key}` {label}", "+" if sign > 0 else "−"]
        for r in (a, b):
            if r is None:
                cells += ["—"] * 7
                continue
            cells += [f"{f2(r['S1'])} {rng(r['S1_lo'], r['S1_hi'])}", f2(r.get("S1_pemp", np.nan), 3, False), f2(r["S2"]), f2(r.get("S2x", np.nan)), f2(r["S3"]), f2(r["S4"]),
                      f"{f2(r['IC250'], 3)} ({pc(r['S1_pos'], 0, False)}%)"]
        rows.append(cells + [verdict])
    head = ["신호", "기대", "발견: S1(R10 차이) [범위]", "가짜 신호 기준 p", "S2 평균 R", "큰 승자 5 제외", "S3 중앙값", "S4 wR10", "IC250 (S1이 양인 달)",
            "보류: S1 [범위]", "가짜 신호 기준 p", "S2", "큰 승자 5 제외", "S3", "S4", "IC250 (양인 달)", "판정"]
    return md(rows, head, "lc" + "r" * 14 + "l")


def condensed(sgs: dict, u: str) -> str:
    """두 시장 × 두 표본의 S1 을 한 줄에(보고서 본문용). 괄호 = 가짜 신호 분포 기준 유의확률."""
    rows = []
    for key, sign, _src, label in SL.SIGNALS + SL.REF_SIGNALS:
        cells = [f"`{key}` {label}", "+" if sign > 0 else "−"]
        verd = []
        for mk in ("KR", "US"):
            x = sgs[mk][(sgs[mk]["pool"] == "F") & (sgs[mk]["universe"] == u) & (sgs[mk]["signal"] == key)].set_index("sample")
            for smp in ("발견", "보류"):
                r = x.loc[smp]
                cells.append(f"{f2(r['S1'])} {rng(r['S1_lo'], r['S1_hi'])} ({f2(r.get('S1_pemp', np.nan), 3, False)})")
            a, b = x.loc["발견"], x.loc["보류"]
            if key in SL.SIG_KEYS:
                v = "통과" if a["disc_pass"] else ("반대" if a["opposite"] else "—")
                if a["disc_pass"]:
                    v += "→확인" if b["hold_ok"] else "→사라짐"
                verd.append(v)
        cells.append(" / ".join(verd) if verd else "참고")
        rows.append(cells)
    return md(rows, ["신호", "기대", "한국 발견: S1 [범위] (p)", "한국 보류", "미국 발견", "미국 보류", "판정(한국 / 미국)"], "lc" + "r" * 4 + "l")


def inter_table(sgs: dict) -> str:
    rows = []
    for key, sign, _src, label in SL.SIGNALS + SL.REF_SIGNALS:
        cells = [f"`{key}`"]
        for mk in ("KR", "US"):
            for u in ("U50", "U30", "NC"):
                x = sgs[mk][(sgs[mk]["pool"] == "F") & (sgs[mk]["universe"] == u) & (sgs[mk]["signal"] == key)].set_index("sample")
                if "발견" not in x.index:
                    cells.append("—")
                    continue

                def star(r):
                    p = r.get("S1_pemp", np.nan)
                    return "*" if (np.isfinite(p) and p <= 0.05) else ""
                a, b = x.loc["발견"], x.loc["보류"]
                cells.append(f"{f2(a['S1'])}{star(a)} / {f2(b['S1'])}{star(b)}")
        rows.append(cells)
    return md(rows, ["신호", "한국 `U50`", "한국 `U30`", "한국 `NC`", "미국 `U50`", "미국 `U30`", "미국 `NC`"])


def comp_table(cp: pd.DataFrame, arms: list[str]) -> str:
    rows = []
    for arm in arms:
        for smp in ("발견", "보류"):
            x = cp[(cp["arm"] == arm) & (cp["sample"] == smp)]
            if not len(x):
                continue
            r = x.iloc[0]
            rows.append([arm, smp, int(r["months"]), f"{r['n_top']:.1f} / {r['n_pool']:.0f}", f"{f2(r['top_R10'])} / {f2(r['pool_R10'])}",
                         f"{f2(r['d_R10'])} {rng(r['d_R10_lo'], r['d_R10_hi'])}", f"{pc(r['d_R10_pos'], 0, False)}%",
                         f"{f2(r['d_medR'])} {rng(r['d_medR_lo'], r['d_medR_hi'])}", f"{f2(r['d_R'])} {rng(r['d_R_lo'], r['d_R_hi'])}",
                         f"{f2(r['d_wR10'])} {rng(r['d_wR10_lo'], r['d_wR10_hi'])}", f"{pc(r['d_stop250'])}%p", f"{pc(r['d_xidx'])}%p",
                         f"{f2(r.get('ex1_d_R10', np.nan))} / {f2(r.get('ex3_d_R10', np.nan))}",
                         f"{f2(r.get('lono_R10_min', np.nan))} ~ {f2(r.get('lono_R10_max', np.nan))}"])
    head = ["목록", "표본", "달", "상위 / 풀(신호일 평균 종목 수)", "평균 R10: 상위 / 풀", "R10 차이 [범위]", "상위가 앞선 달", "중앙값 R 차이 [범위]", "평균 R 차이 [범위]",
            "wR10 차이 [범위]", "손절 비율 차이", "ret250 지수 대비 차이", "R10 차이: 1종목 / 3종목 제외", "한 종목 빼기 최소 ~ 최대"]
    return md(rows, head, "ll" + "r" * 12)


def acct_table(h: pd.DataFrame, arms: list[str]) -> str:
    rows = []
    for arm in arms:
        for line in SL.LINES:
            x = h[(h["arm"] == arm) & (h["line"] == line)]
            if not len(x):
                continue
            r = x.iloc[0]
            rows.append([arm, SL.LINE_LABEL[line], f"{pc(r['ann'])}%", f"{pc(r['mdd'], 1, False)}%", int(r["n_pos"]), f"{pc(r['invested'], 0, False)}%",
                         f"{pc(r['rnd_mean'])}% / {pc(r['rnd_median'])}%", f"{pc(r['rnd_p05'])} ~ {pc(r['rnd_p95'])}%", f"{pc(r['place'], 0, False)}%",
                         f"{pc(r['d_rnd'])} {prng(r['d_rnd_lo'], r['d_rnd_hi'])}", pc(r["d_rnd_mde"], 1, False),
                         f"{pc(r.get('ex1_ann', np.nan))}% ({pc(r.get('ex1_place', np.nan), 0, False)}%)", f"{pc(r.get('ex3_ann', np.nan))}% ({pc(r.get('ex3_place', np.nan), 0, False)}%)",
                         f"{pc(r['d_base'])} {prng(r['d_base_lo'], r['d_base_hi'])}", f"{pc(r['rnd_mdd_mean'], 1, False)}%", f"{pc(r['idx_ann'])}%"])
    head = ["계좌", "줄", "연 수익", "최대 낙폭", "포지션", "투자 비중", "같은 풀 무작위: 평균 / 중앙", "무작위 5 ~ 95%", "무작위 속 자리", "순위 − 무작위 평균 [범위] (%p)",
            "잡아낼 수 있는 최소 차이", "1종목 제외(자리)", "3종목 제외(자리)", "지금의 방식과의 차이 [범위] (%p)", "무작위 평균 낙폭", "지수"]
    return md(rows, head, "ll" + "r" * 14)


def sleeve_table(s: pd.DataFrame, names: list[str]) -> str:
    rows = []
    for nm in names:
        x = s[s["sleeve"] == nm].set_index("line")
        if not len(x):
            continue
        rows.append([nm, " / ".join(pc(x.loc[l, "ann"]) for l in SL.LINES if l in x.index), " / ".join(pc(x.loc[l, "mdd"], 0, False) for l in SL.LINES if l in x.index),
                     " / ".join(pc(x.loc[l, "d_idx"]) for l in SL.LINES if l in x.index),
                     " / ".join(f"{pc(x.loc[l, 'd_allP'])}{'*' if (x.loc[l, 'd_allP_lo'] > 0 or x.loc[l, 'd_allP_hi'] < 0) else ''}" for l in SL.LINES if l in x.index),
                     " / ".join((f"{pc(x.loc[l, 'd_pool'])}{'*' if (x.loc[l, 'd_pool_lo'] > 0 or x.loc[l, 'd_pool_hi'] < 0) else ''}" if np.isfinite(x.loc[l, "d_pool"]) else "—")
                                for l in SL.LINES if l in x.index)])
    head = ["묶음 계좌", "연 수익(월말 / 8 / 15 / 22일, %)", "최대 낙폭(%)", "지수와의 차이(%p)", "전 종목 동일가중과의 차이(%p)", "그 모집단 풀과의 차이(%p)"]
    return md(rows, head)


def variant_tables(v: pd.DataFrame) -> tuple[str, str]:
    lv = v[v["kind"] == "level"]
    rows = []
    for u in ("U50", "D30", "U5075", "NC"):
        x = lv[lv["a"] == u].set_index("line")
        rows.append([f"`{u}` {SL.U_LABEL[u]}", f"{x['pool_mean'].mean():.0f}", " / ".join(pc(x.loc[l, "ann_mean"]) for l in SL.LINES),
                     " / ".join(pc(x.loc[l, "ann_front"]) for l in SL.LINES), " / ".join(pc(x.loc[l, "ann_back"]) for l in SL.LINES),
                     f"{pc(x['mdd_mean'].min(), 0, False)} ~ {pc(x['mdd_mean'].max(), 0, False)}%", f"{pc(x['stop_share'].mean(), 0, False)}%", f"{pc(x['invested'].mean(), 0, False)}%"])
    t1 = md(rows, ["모집단(풀 F)", "풀(신호일 평균)", "무작위 계좌 평균 연 수익: 월말 / 8 / 15 / 22일 (%)", "발견 기간", "보류 기간", "최대 낙폭(평균)", "손절 비율", "투자 비중"])
    ct = v[v["kind"] == "contrast"]
    rows = []
    for u in ("D30", "U5075", "NC"):
        for line in SL.LINES:
            x = ct[(ct["a"] == u) & (ct["line"] == line)]
            if not len(x):
                continue
            r = x.iloc[0]
            rows.append([f"`{u}` − `U50`", SL.LINE_LABEL[line], f"{pc(r['d'], 2)} {prng(r['d_lo'], r['d_hi'], 2)}", f"{pc(r['d_front'], 2)} {prng(r['d_front_lo'], r['d_front_hi'], 2)}",
                         f"{pc(r['d_back'], 2)} {prng(r['d_back_lo'], r['d_back_hi'], 2)}", pc(r["mde"], 2, False), f"{pc(r['seeds_ahead_paired'], 0, False)}%",
                         f"{pc(r['d_mdd'], 1)} {prng(r['d_mdd_lo'], r['d_mdd_hi'])}"])
    t2 = md(rows, ["대비", "줄", "전체 기간 [범위] (%p)", "발견 기간 [범위]", "보류 기간 [범위]", "잡아낼 수 있는 최소 차이", "앞선 시드(같은 번호)", "낙폭 차이 [범위] (%p)"], "ll" + "r" * 6)
    return t1, t2


def verdict(cp: dict, ah: dict, var: dict, members: dict) -> dict:
    out: dict = {"composites": {}, "filters": {}}
    own = {"K_KR": ["KR"], "K_US": ["US"], "K_BOTH": ["KR", "US"]}
    for name in members:
        arm = f"{name}_NC"
        pos = {}
        for mk in ("KR", "US"):
            x = cp[mk][(cp[mk]["arm"] == arm) & (cp[mk]["sample"] == "보류")]
            if not len(x):
                continue
            r = x.iloc[0]
            pos[mk] = {"d_R10": float(r["d_R10"]), "d_R10_lo": float(r["d_R10_lo"]), "d_R10_hi": float(r["d_R10_hi"]), "d_medR": float(r["d_medR"]),
                       "d_medR_lo": float(r["d_medR_lo"]), "d_medR_hi": float(r["d_medR_hi"]), "share_months_ahead_R10": float(r["d_R10_pos"]),
                       "both_positive": bool(r["d_R10"] > 0 and r["d_medR"] > 0),
                       "both_ranges_exclude_zero_positive": bool(r["d_R10_lo"] > 0 and r["d_medR_lo"] > 0)}
        strong = [mk for mk, p in pos.items() if p["both_ranges_exclude_zero_positive"]]
        c1 = bool(strong) and all(pos[OTHER[mk]]["both_positive"] for mk in strong[:1] if OTHER[mk] in pos)
        c2d, c3d = {}, {}
        for mk in own[name]:
            h = ah[mk]
            x = h[h["arm"] == arm].set_index("line")
            b = h[h["arm"] == "REF_U50_L"].set_index("line")
            c2d[mk] = {"lines_above_random_median_after_removing_best_name": int(sum(bool(x.loc[l, "ex1_above_rnd_median"]) for l in x.index)),
                       "lines_above_random_median_as_is": int(sum(bool(x.loc[l, "above_rnd_median"]) for l in x.index)),
                       "place_as_is": {l: float(x.loc[l, "place"]) for l in x.index}, "place_after_removing_best": {l: float(x.loc[l, "ex1_place"]) for l in x.index}}
            c3d[mk] = {"lines_not_deeper_than_current_method": int(sum(bool(x.loc[l, "mdd"] <= b.loc[l, "mdd"] + 1e-12) for l in x.index)),
                       "mdd": {l: float(x.loc[l, "mdd"]) for l in x.index}, "mdd_current_method": {l: float(b.loc[l, "mdd"]) for l in x.index}}
        c2 = all(v["lines_above_random_median_after_removing_best_name"] >= 3 for v in c2d.values())
        c3 = all(v["lines_not_deeper_than_current_method"] >= 3 for v in c3d.values())
        out["composites"][name] = {"members": members[name], "condition_1_position": {"pass": c1, "markets_with_both_ranges_excluding_zero": strong, "by_market": pos},
                                   "condition_2_accounts": {"pass": c2, "by_market": c2d}, "condition_3_drawdown": {"pass": c3, "by_market": c3d},
                                   "verdict": "페이퍼 병행 가치 있음" if (c1 and c2 and c3) else "페이퍼 병행의 근거 없음"}
    for u in ("D30", "U5075"):
        k = var["KR"][(var["KR"]["kind"] == "contrast") & (var["KR"]["a"] == u)]
        s = var["US"][(var["US"]["kind"] == "contrast") & (var["US"]["a"] == u)]
        cells = [float(x) for x in list(k["d_front"]) + list(k["d_back"])]
        kr_ok = len(cells) == 8 and all(c > 0 for c in cells)
        us_mean = float(s["d"].mean()) if len(s) else float("nan")
        us_ok = bool(len(s) == 4 and us_mean >= 0 and not (s["d_hi"] < 0).any())
        out["filters"][u] = {"KR_cells_positive": int(sum(c > 0 for c in cells)), "KR_cells": cells, "KR_pass": bool(kr_ok),
                             "KR_full_period_d": [float(x) for x in k["d"]], "KR_lines_range_excludes_zero": int((k["d_lo"] > 0).sum()),
                             "KR_mde": [float(x) for x in k["mde"]], "KR_d_mdd": [float(x) for x in k["d_mdd"]],
                             "US_mean_d": us_mean, "US_d": [float(x) for x in s["d"]], "US_lines_range_entirely_below_zero": int((s["d_hi"] < 0).sum()),
                             "US_front_back": [float(x) for x in list(s["d_front"]) + list(s["d_back"])], "US_pass": us_ok,
                             "verdict": "지지됨" if (kr_ok and us_ok) else "지지되지 않음"}
    return out


def engine_check(af: dict) -> dict:
    """전제 검증이 이미 공개한 순위 계좌(지금의 방식, 덜 빠진 종목 · Lx, 전 종목 · Lx)와 그 풀의 무작위 평균을 이 연구의 실행과 견준다."""
    out = {}
    kr = pd.read_csv(E / "premise_p2_accounts.csv")
    us = pd.read_csv(E / "premise_us_q3_accounts.csv")
    us = us[us["variant"] == "main"]
    pairs = {"REF_U50_L": ("U50_L", "U50_L"), "REF_NC_Lx": ("NC", "NC_Lx"), "REF_UALL_Lx": ("UALL_Lx", "UALL_Lx")}
    for mk, old, key, cols in (("KR", kr, "account", {"ann": "ann", "mdd": "mdd", "n_pos": "n_pos", "rnd_mean": "rand_mean"}),
                               ("US", us, "acct", {"ann": "ann_log", "mdd": "mdd", "n_pos": "n_pos", "rnd_mean": "rnd_mean"})):
        rec = {}
        for arm, (a_kr, a_us) in pairs.items():
            nm = a_kr if mk == "KR" else a_us
            x = af[mk][af[mk]["arm"] == arm].set_index("line")
            y = old[old[key] == nm].set_index("line")
            d = {c: float(max(abs(float(x.loc[l, c]) - float(y.loc[l, oc])) for l in SL.LINES)) for c, oc in cols.items()}
            rec[arm] = {"premise_account": nm, "max_abs_diff": d, "ann_here": [float(x.loc[l, "ann"]) for l in SL.LINES],
                        "ann_premise": [float(y.loc[l, cols["ann"]]) for l in SL.LINES]}
        out[mk] = rec
    return out


def main() -> int:
    members = json.loads((E / "select_comp_members.json").read_text(encoding="utf-8"))["members"]
    sg = {mk: pd.read_csv(E / f"select_signals_{mk}.csv") for mk in SL.MARKETS}
    cp = {mk: pd.read_csv(E / f"select_comp_positions_{mk}.csv") for mk in SL.MARKETS}
    ah = {mk: pd.read_csv(E / f"select_acct_hold_{mk}.csv") for mk in SL.MARKETS}
    af = {mk: pd.read_csv(E / f"select_acct_full_{mk}.csv") for mk in SL.MARKETS}
    sl = {mk: pd.read_csv(E / f"select_sleeves_{mk}.csv") for mk in SL.MARKETS}
    var = {mk: pd.read_csv(E / f"select_variants_{mk}.csv") for mk in SL.MARKETS}
    pools = {mk: pd.read_csv(E / f"select_pools_{mk}.csv") for mk in SL.MARKETS}
    V = verdict(cp, ah, var, members)
    (E / "select_verdict.json").write_text(json.dumps(V, ensure_ascii=False, indent=1), encoding="utf-8")
    EC = engine_check(af)
    (E / "select_verify_engine.json").write_text(json.dumps(EC, ensure_ascii=False, indent=1), encoding="utf-8")
    arms = [f"{n}_{u}" for n in members for u in ("NC", "UALL")] + ["REF_U50_L", "REF_NC_Lx", "REF_UALL_Lx"]
    o = ["# 선별 지표 탐색 — 표 전체 (2027-01-02)", "",
         "`backtest/select_tables.py`가 `exports/select_*.csv|json`에서 만든 표다. 읽는 법은 `docs/선별-지표-탐색-2027-01-02.md` §0.", ""]
    o += ["## 1. 합성의 구성원(발견 표본에서 정해진 것)", "", "```", json.dumps(members, ensure_ascii=False), "```", ""]
    o += ["## 2. 가짜 신호 500개의 통과 비율", ""]
    rows = []
    for mk in SL.MARKETS:
        pl = json.loads((E / f"select_placebo_{mk}.json").read_text(encoding="utf-8"))
        ps = json.loads((E / f"select_pass_{mk}.json").read_text(encoding="utf-8"))
        for u in ("NC", "UALL"):
            p = pl[u]
            rows.append([MK_NAME[mk], f"`{u}`", f"{p['months_discovery']} / {p['months_holdout']}", f"{p['discovery_range_excludes_zero_either_side_rate'] * 100:.1f}%",
                         f"{p['discovery_pass_rate'] * 100:.1f}%", f"{p['expected_chance_passes_of_30']:.1f}", len(ps[u]["discovery_pass"]),
                         f"{p['expected_chance_held_of_30']:.2f}", len(ps[u]["holdout_confirmed"]), f"{p['sd_of_S1_discovery']:.2f} / {p['sd_of_S1_holdout']:.2f}",
                         f"{p['abs_S1_q95_discovery']:.2f} / {p['abs_S1_q95_holdout']:.2f}"])
    o += [md(rows, ["시장", "모집단", "달(발견 / 보류)", "가짜 신호의 범위가 0을 벗어난 비율(명목 5%)", "가짜 신호의 발견 통과 비율(명목 2.5%)", "우연히 통과할 개수(30개 중)",
                    "실제 발견 통과", "우연히 발견 + 보류를 넘을 개수", "실제 보류 확인", "가짜 신호 S1의 표준편차(발견 / 보류)", "|S1|의 95% 분위(발견 / 보류)"], "ll" + "r" * 9), ""]
    o += ["## 3. 신호 표 — 풀 F(운영 게이트)", ""]
    for u in ("NC", "UALL"):
        o += [f"### 한눈에 — `{u}` {SL.U_LABEL[u]} (S1 = R10의 방향을 맞춘 3등분 차이, 괄호 = 가짜 신호 분포 기준 유의확률)", "", condensed(sg, u), ""]
    for mk in SL.MARKETS:
        for u in ("NC", "UALL"):
            o += [f"### {MK_NAME[mk]} · `{u}` {SL.U_LABEL[u]}", "", signal_table(sg[mk], "F", u), ""]
    o += ["## 4. 통과 목록", "", "```"]
    for mk in SL.MARKETS:
        o.append(mk + " " + json.dumps({k: v for k, v in json.loads((E / f"select_pass_{mk}.json").read_text(encoding='utf-8')).items() if k in ("NC", "UALL")}, ensure_ascii=False))
    o += ["```", ""]
    o += ["## 5. 합성과 참고 목록 — 포지션 단위(상위 15 대 풀)", ""]
    for mk in SL.MARKETS:
        o += [f"### {MK_NAME[mk]}", "", comp_table(cp[mk], arms), ""]
    o += ["## 6. 보류 기간에 새로 시작한 계좌", ""]
    for mk in SL.MARKETS:
        o += [f"### {MK_NAME[mk]}", "", acct_table(ah[mk], arms), ""]
    o += ["## 7. 묶음 계좌(전액 투자 · 동일가중 · 손절 없음, 보류 기간). `*` = 범위가 0을 벗어남", ""]
    for mk in SL.MARKETS:
        o += [f"### {MK_NAME[mk]}", "", sleeve_table(sl[mk], arms + ["POOL_F_NC", "POOL_F_U50", "POOL_F_UALL", "POOL_P_UALL"]), ""]
    o += ["## 8. 필터 변형 — 무작위 계좌(전체 기간을 이어 돌림)", ""]
    for mk in SL.MARKETS:
        t1, t2 = variant_tables(var[mk])
        o += [f"### {MK_NAME[mk]}", "", t1, "", t2, ""]
        f = af[mk]
        rows = []
        for arm in ("REF_U50_L", "VAR_D30_L", "VAR_D30_Lx", "VAR_U5075_L", "VAR_U5075_Lx"):
            x = f[f["arm"] == arm].set_index("line")
            rows.append([arm, " / ".join(pc(x.loc[l, "ann"]) for l in SL.LINES), " / ".join(pc(x.loc[l, "ann_front"]) for l in SL.LINES),
                         " / ".join(pc(x.loc[l, "ann_back"]) for l in SL.LINES), " / ".join(pc(x.loc[l, "mdd"], 0, False) for l in SL.LINES),
                         " / ".join(f"{pc(x.loc[l, 'd_base'])}{'*' if (x.loc[l, 'd_base_lo'] > 0 or x.loc[l, 'd_base_hi'] < 0) else ''}" for l in SL.LINES)])
        o += ["순위 계좌(참고): 변형의 풀에서 지금의 점수 L / 하락률 항을 뺀 Lx 로 줄 세운 것", "",
              md(rows, ["계좌", "연 수익: 월말 / 8 / 15 / 22일 (%)", "발견 기간", "보류 기간", "최대 낙폭(%)", "지금의 방식과의 차이(%p)"]), ""]
        p = pools[mk]
        rows = []
        for u in ("U50", "U30", "NC", "UALL", "D30", "U5075"):
            cells = [f"`{u}`"]
            for smp in ("발견", "보류"):
                r = p[(p["universe"] == u) & (p["sample"] == smp)].iloc[0]
                cells += [f"{r['names_per_date']:.0f}", f2(r["R"]), f2(r["R10"]), f2(r["medR"]), f"{pc(r['stop250'], 0, False)}%", f"{f2(r['d_R10'])} {rng(r['d_R10_lo'], r['d_R10_hi'])}"]
            rows.append(cells)
        o += ["풀의 포지션 단위 수준(풀 F, 달 평균)", "",
              md(rows, ["모집단", "발견: 종목 수", "평균 R", "평균 R10", "중앙값 R", "손절", "R10: U50 대비 [범위]", "보류: 종목 수", "평균 R", "평균 R10", "중앙값 R", "손절", "R10: U50 대비 [범위]"]), ""]
    o += ["## 9. 전체 기간 계좌(참고 — 발견 구간은 맞춘 구간이다)", ""]
    for mk in SL.MARKETS:
        f = af[mk]
        rows = []
        for arm in arms:
            x = f[f["arm"] == arm].set_index("line")
            if not len(x):
                continue
            rows.append([arm, " / ".join(pc(x.loc[l, "ann"]) for l in SL.LINES), " / ".join(pc(x.loc[l, "ann_front"]) for l in SL.LINES),
                         " / ".join(pc(x.loc[l, "ann_back"]) for l in SL.LINES), " / ".join(pc(x.loc[l, "mdd"], 0, False) for l in SL.LINES),
                         " / ".join(pc(x.loc[l, "rnd_mean"]) for l in SL.LINES), " / ".join(pc(x.loc[l, "place"], 0, False) for l in SL.LINES),
                         " / ".join(pc(x.loc[l, "place_front"], 0, False) for l in SL.LINES), " / ".join(pc(x.loc[l, "place_back"], 0, False) for l in SL.LINES)])
        o += [f"### {MK_NAME[mk]}", "",
              md(rows, ["계좌", "연 수익: 월말 / 8 / 15 / 22일 (%)", "발견 기간", "보류 기간", "최대 낙폭(%)", "같은 풀 무작위 평균(%)", "무작위 속 자리(%)", "발견 기간 자리", "보류 기간 자리"]), ""]
    o += ["## 10. 탐색 — 모집단과의 상호작용(풀 F, S1: 발견 / 보류. `*` = 가짜 신호 분포 기준 유의확률 0.05 이하)", "", inter_table(sg), ""]
    o += ["## 11. 탐색 — 풀 P(가격 게이트)에서의 신호 표", ""]
    for mk in SL.MARKETS:
        for u in ("NC", "UALL"):
            o += [f"### {MK_NAME[mk]} · `{u}` · 풀 P", "", signal_table(sg[mk], "P", u), ""]
    o += ["## 12. 탐색 — 두 신호로 나눈 표(풀 F, 평균 R10. G = 기대 부호로 좋은 쪽 절반, B = 나쁜 쪽 절반)", ""]
    for mk in SL.MARKETS:
        pr = pd.read_csv(E / f"select_explore_pairs_{mk}.csv")
        rows = [[MK_NAME[mk], f"`{r.universe}`", f"`{r.a}` × `{r.b}`", r["sample"], int(r.months), f2(r.R10_GG), f2(r.R10_GB), f2(r.R10_BG), f2(r.R10_BB),
                 f"{f2(r.GG_minus_BB)} {rng(r.GG_minus_BB_lo, r.GG_minus_BB_hi)}", f2(r.a_effect), f2(r.b_effect), f2(r.interaction)] for _i, r in pr.iterrows()]
        o += [md(rows, ["시장", "모집단", "쌍(a × b)", "표본", "달", "GG", "GB", "BG", "BB", "GG − BB [범위]", "a의 효과", "b의 효과", "상호작용"], "llll" + "r" * 9), ""]
    o += ["## 13. 탐색 — 보유 기간(덜 빠진 종목 풀 F, 발견 통과한 신호의 손절 없는 수익: 좋은 쪽 − 나쁜 쪽 3분의 1, %p)", ""]
    for mk in SL.MARKETS:
        hz = pd.read_csv(E / f"select_explore_horizon_{mk}.csv")
        rows = []
        for s in list(dict.fromkeys(hz["signal"])):
            cells = [MK_NAME[mk], f"`{s}`"]
            for smp in ("발견", "보류"):
                for h in (60, 120, 250):
                    r = hz[(hz["signal"] == s) & (hz["sample"] == smp) & (hz["horizon"] == h)].iloc[0]
                    cells.append(f"{pc(r['spread'])}{'*' if (r['spread_lo'] > 0 or r['spread_hi'] < 0) else ''}")
            rows.append(cells)
        o += [md(rows, ["시장", "신호", "발견: 60일", "120일", "250일", "보류: 60일", "120일", "250일"], "ll" + "r" * 6), ""]
    o += ["## 14. 탐색 — 연도별 S1(덜 빠진 종목 풀 F, 신호 연도)", ""]
    for mk in SL.MARKETS:
        by = pd.read_csv(E / f"select_explore_byyear_{mk}.csv")
        t = by[by["universe"] == "NC"].pivot_table(index="signal", columns="year", values="S1").reindex(SL.SIG_KEYS)
        rows = [[f"`{k}`"] + [f2(v) for v in t.loc[k]] for k in t.index]
        o += [f"### {MK_NAME[mk]}", "", md(rows, ["신호"] + [str(c) for c in t.columns]), ""]
        fp = E / f"select_explore_comp_byyear_{mk}.csv"
        if fp.exists():
            cy = pd.read_csv(fp)
            t = cy.pivot_table(index="arm", columns="year", values="d_R10")
            rows = [[k] + [f2(v) for v in t.loc[k]] for k in t.index]
            o += ["상위 15 − 풀(평균 R10)", "", md(rows, ["목록"] + [str(c) for c in t.columns]), ""]
    o += ["## 15. 판정(사전 등록 §9.4를 글자 그대로)", "", "```", json.dumps(V, ensure_ascii=False, indent=1), "```", ""]
    (E / "select_tables.md").write_text("\n".join(o), encoding="utf-8")
    print(json.dumps(V, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
