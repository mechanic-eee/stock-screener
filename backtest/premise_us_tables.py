#!/usr/bin/env python3
"""premise_us_tables.py — 전제 검증(미국): 결과 표(마크다운)와 사전 등록 §6의 판정. 산출물(csv)만 읽는다. 네트워크 없음.

  python backtest/premise_us_tables.py

출력: exports/premise_us_tables.md · exports/premise_us_verdict.json · exports/premise_us_breakeven.csv
"""
from __future__ import annotations

import json

import numpy as np
import pandas as pd

import premise_us_lib as PL

E = PL.EXP
LINES = list(PL.LINES)
LL = PL.LINE_LABEL
UL = {"U50": "폭락 (50% 이상)", "U30": "30 ~ 50%", "U10": "10 ~ 30%", "U0": "10% 미만", "NC": "덜 빠진 종목 (30% 미만)", "UALL": "전 종목", "INDEX_TR": "S&P 500 총수익"}
AN = {"U50_L": "폭락주 · 운영 점수 (기준)", "U50_Lx": "폭락주 · 하락률 항 제외", "U30_L": "30 ~ 50%", "U10_L": "10 ~ 30%", "U0_L": "10% 미만",
      "NC_Lx": "후보 (나): 덜 빠진 종목", "UALL_Lx": "후보 (가): 전 종목 · 하락률 항 제외", "UALL_L": "전 종목 · 운영 점수"}
PN = {"all": "전체", "front": "앞(2017-07 ~ 2021-12)", "back": "뒤(2022-01 ~)", "y2020": "2020년", "ex2020": "2020년 제외"}


def p(x, d=1, sign=True):
    if x is None or not np.isfinite(x):
        return "—"
    return f"{x * 100:+.{d}f}" if sign else f"{x * 100:.{d}f}"


def n(x, d=2, sign=True):
    if x is None or not np.isfinite(x):
        return "—"
    return f"{x:+.{d}f}" if sign else f"{x:.{d}f}"


def rng(lo, hi, d=1, pct=True):
    if lo is None or hi is None or not (np.isfinite(lo) and np.isfinite(hi)):
        return "—"
    return f"{p(lo, d)} ~ {p(hi, d)}" if pct else f"{n(lo, d)} ~ {n(hi, d)}"


def table(head: list[str], rows: list[list], align: str | None = None) -> str:
    al = align or ("l" + "r" * (len(head) - 1))
    out = ["| " + " | ".join(head) + " |", "|" + "|".join("---" if a == "l" else "---:" for a in al) + "|"]
    out += ["| " + " | ".join(str(c) for c in r) + " |" for r in rows]
    return "\n".join(out)


def signs(vals) -> str:
    v = np.array([x for x in vals if x is not None and np.isfinite(x)], dtype=float)
    return f"양 {int((v > 0).sum())} / 음 {int((v < 0).sum())}"


def main() -> int:
    L: list[str] = []
    verdict: dict = {}

    def emit(s=""):
        L.append(s)

    # ------------------------------------------------------------------ Q1 (a)
    sl = pd.read_csv(E / "premise_us_q1a_sleeves.csv")
    ca = pd.read_csv(E / "premise_us_q1a_contrasts.csv")
    emit("## Q1 (a) — 전액 투자·동일가중 묶음 계좌 (비용 0, 손절 없음)")
    for gate, gl in (("G1", "가격 게이트"), ("G2", "재무 게이트")):
        emit(f"\n### {gl} ({gate}) — 연 로그수익 %, 줄마다")
        rows = []
        for u in ["INDEX_TR", "U50", "U30", "U10", "U0", "NC", "UALL"]:
            x = sl[(sl["gate"] == gate) & (sl["universe"] == u)].set_index("line")
            rows.append([UL[u]] + [p(x.loc[ln, "ann_log"]) for ln in LINES] + [p(x["ann_log"].mean()), p(x["mdd"].mean(), 1, False), p(x["ann_front"].mean()),
                                                                                p(x["ann_back"].mean()), p(x["ann_2020"].mean()), p(x["ann_ex2020"].mean())])
        emit(table(["모집단"] + [LL[ln] for ln in LINES] + ["네 줄 평균", "최대 낙폭(평균)", "앞", "뒤", "2020년", "2020년 제외"], rows))
        emit(f"\n### {gl} ({gate}) — 묶음 계좌의 차이 (연 %p, 네 줄의 평균 · 월말 줄의 95% 범위 · 부호)")
        rows = []
        for a, b in [("U30", "U50"), ("U10", "U50"), ("U0", "U50"), ("NC", "U50"), ("UALL", "U50"), ("U50", "UALL"), ("NC", "UALL"), ("U50", "INDEX_TR"),
                     ("NC", "INDEX_TR"), ("UALL", "INDEX_TR")]:
            x = ca[(ca["gate"] == gate) & (ca["a"] == a) & (ca["b"] == b)]
            g = {pn: x[x["period"] == pn].set_index("line")["d"] for pn in PN}
            me = x[(x["period"] == "all") & (x["line"] == "me")].iloc[0]
            cells8 = list(g["front"].values) + list(g["back"].values)
            rows.append([f"{UL[a]} − {UL[b]}", p(g["all"].mean()), f"{p(g['all'].min())} ~ {p(g['all'].max())}", rng(me["lo"], me["hi"]), p(g["front"].mean()),
                         p(g["back"].mean()), signs(cells8), p(g["y2020"].mean()), p(g["ex2020"].mean())])
        emit(table(["차이", "전체", "줄별 최소 ~ 최대", "월말 줄 95% 범위", "앞", "뒤", "8칸(줄 × 앞뒤)의 부호", "2020년", "2020년 제외"], rows))

    # ------------------------------------------------------------------ cohorts
    co = pd.read_csv(E / "premise_us_q1a_cohorts.csv")
    cc = pd.read_csv(E / "premise_us_q1a_cohort_contrasts.csv")
    emit("\n## Q1 (a) 보조 — 신호일 종가에서 250 시장 거래일 뒤까지 (네 줄의 평균, %)")
    for setname, sn in (("G1", "가격 게이트 풀"), ("panel", "ATR 게이트를 걸지 않은 패널"), ("G2", "재무 게이트 풀")):
        rows = []
        for u in ["U50", "U30", "U10", "U0", "NC", "UALL"]:
            r = [UL[u]]
            for pn in ("all", "front", "back", "y2020", "ex2020"):
                x = co[(co["set"] == setname) & (co["universe"] == u) & (co["h"] == 250) & (co["period"] == pn)]
                r.append(f"{p(x['mean'].mean())} / {p(x['median'].mean())} / {p(x['mean_vs_index'].mean())}")
            x = co[(co["set"] == setname) & (co["universe"] == u) & (co["h"] == 250) & (co["period"] == "all")]
            r.append(f"{x['avg_n'].mean():.0f}")
            rows.append(r)
        emit(f"\n### {sn} — 평균 / 중앙값 / 평균의 지수 대비")
        emit(table(["모집단"] + [PN[k] for k in ("all", "front", "back", "y2020", "ex2020")] + ["신호일 평균 종목 수"], rows))
        rows = []
        for a in ["U30", "U10", "U0", "NC", "UALL"]:
            for h in (60, 120, 250):
                x = cc[(cc["set"] == setname) & (cc["a"] == a) & (cc["h"] == h)]
                g = {pn: x[x["period"] == pn].set_index("line") for pn in PN}
                me = g["all"].loc["me"]
                rows.append([f"{UL[a]} − 폭락", h, p(g["all"]["d_mean"].mean()), rng(me["lo"], me["hi"]), p(g["all"]["d_median"].mean()),
                             p(g["all"]["share_dates_a_ahead"].mean(), 0, False), p(g["front"]["d_mean"].mean()), p(g["back"]["d_mean"].mean()),
                             p(g["y2020"]["d_mean"].mean()), p(g["ex2020"]["d_mean"].mean()), p(g["ex2020"]["d_median"].mean())])
        emit(f"\n### {sn} — 폭락주와의 차이 (%p)")
        emit(table(["차이", "창(거래일)", "평균의 차이", "월말 줄 95% 범위", "중앙값의 차이", "앞선 신호일 %", "앞", "뒤", "2020년", "2020년 제외", "2020년 제외(중앙값)"], rows))

    # ------------------------------------------------------------------ Q1 (b)
    ac = pd.read_csv(E / "premise_us_q1b_accounts.csv")
    cb = pd.read_csv(E / "premise_us_q1b_contrasts.csv")
    emit("\n## Q1 (b) — 운영 규칙 전체로 돌린 무작위 계좌 1,000개")
    for gate, gl in (("G1", "가격 게이트"), ("G2", "재무 게이트")):
        rows = []
        for u in ["U50", "U30", "U10", "U0", "NC", "UALL"]:
            x = ac[(ac["gate"] == gate) & (ac["universe"] == u)].set_index("line")
            rows.append([UL[u]] + [p(x.loc[ln, "ann_mean"], 2) for ln in LINES] + [p(x["ann_mean"].mean(), 2), f"{p(x['ann_p05'].mean())} ~ {p(x['ann_p95'].mean())}",
                                                                                 p(x["mdd_mean"].mean(), 1, False), p(x["stop_share"].mean(), 0, False),
                                                                                 p(x["invested"].mean(), 0, False), f"{x['pos_per_year'].mean():.1f}",
                                                                                 f"{x['pool_mean'].mean():.0f}", f"{int(x['pool_min'].min())}",
                                                                                 f"{int(x['small_pool_dates'].sum())}"])
        emit(f"\n### {gl} ({gate}) — 수준 (연 로그수익 %, 시드 평균)")
        emit(table(["모집단"] + [LL[ln] for ln in LINES] + ["네 줄 평균", "시드 5 ~ 95%", "최대 낙폭", "손절 %", "투자 비중 %", "한 해 포지션", "풀 평균", "풀 최소",
                                                          "작은 풀 신호일(네 줄 합)"], rows))
        rows = []
        for a in ["U30", "U10", "U0", "NC", "UALL"]:
            for ln in LINES:
                x = cb[(cb["gate"] == gate) & (cb["a"] == a) & (cb["line"] == ln)].iloc[0]
                rows.append([f"{UL[a]} − 폭락", LL[ln], p(x["d"], 2), rng(x["d_lo"], x["d_hi"], 2), p(x["mde"], 1, False), p(x["d_front"], 2),
                             rng(x["d_front_lo"], x["d_front_hi"]), p(x["d_back"], 2), rng(x["d_back_lo"], x["d_back_hi"]), p(x["d_2020"], 1), p(x["d_ex2020"], 2),
                             p(x["seeds_ahead_paired"], 0, False), p(x["seeds_ahead_all_pairs"], 0, False), p(x["d_mdd"], 1), rng(x["d_mdd_lo"], x["d_mdd_hi"])])
        emit(f"\n### {gl} ({gate}) — 폭락주와의 차이 D (연 %p)")
        emit(table(["차이", "줄", "D", "95% 범위", "잡아낼 수 있는 최소 차이", "앞", "범위", "뒤", "범위", "2020년", "2020년 제외", "앞선 시드(짝) %",
                    "앞선 시드(모든 쌍) %", "낙폭 차이 %p", "범위"], rows, "ll" + "r" * 13))
        for a in ["NC", "U30", "UALL"]:
            x = cb[(cb["gate"] == gate) & (cb["a"] == a)].set_index("line")
            cells = list(x["d_front"].values) + list(x["d_back"].values)
            excl = int(((x["d_lo"] > 0) | (x["d_hi"] < 0)).sum())
            verdict.setdefault("q1b", {})[f"{gate}_{a}"] = {
                "d_by_line": {ln: float(x.loc[ln, "d"]) for ln in LINES}, "d_mean": float(x["d"].mean()),
                "range_by_line": {ln: [float(x.loc[ln, "d_lo"]), float(x.loc[ln, "d_hi"])] for ln in LINES},
                "mde_by_line": {ln: float(x.loc[ln, "mde"]) for ln in LINES},
                "front": {ln: float(x.loc[ln, "d_front"]) for ln in LINES}, "back": {ln: float(x.loc[ln, "d_back"]) for ln in LINES},
                "y2020": {ln: float(x.loc[ln, "d_2020"]) for ln in LINES}, "ex2020": {ln: float(x.loc[ln, "d_ex2020"]) for ln in LINES},
                "cells_positive": int(sum(1 for c in cells if c > 0)), "cells_negative": int(sum(1 for c in cells if c < 0)),
                "lines_range_excludes_zero": excl, "strength": "강함" if excl == 4 else ("중간" if excl >= 1 else "약함")}

    # ------------------------------------------------------------------ Q4
    q4 = pd.read_csv(E / "premise_us_q4_stops.csv")
    q4c = pd.read_csv(E / "premise_us_q4_contrasts.csv")
    emit("\n## Q4 — 모집단별 손절 (가격 게이트 풀, 250거래일 창이 끝난 신호일, 네 줄을 합쳐 달 단위)")
    rows = []
    for u in ["U50", "U30", "U10", "U0", "NC", "UALL"]:
        for pn in ("all", "front", "back", "y2020", "ex2020"):
            x = q4[(q4["scope"] == "all_lines") & (q4["universe"] == u) & (q4["period"] == pn)].iloc[0]
            rows.append([UL[u], PN[pn], int(x["months"]), f"{x['n']:.0f}", p(x["stop_rate"], 1, False), p(x["rw_stop"], 1, False), p(x["stop_minus_rw"], 1),
                         f"{n(x['R_stop'])} [{rng(x['R_stop_lo'], x['R_stop_hi'], 2, False)}]", n(x["R_hold"]), n(x["R_stop_minus_hold"]), n(x["loss_r"]),
                         p(x["post_60"], 1), p(x["post_250"], 1), p(x["post_vs_idx_250"], 1), p(x["back_e"], 0, False), p(x["rw_e"], 0, False)])
    emit(table(["모집단", "구간", "달", "신호일당 종목", "손절 %", "무작위 주가 기준 %", "차이 %p", "평균 R(손절 있음) [범위]", "평균 R(손절 없음)", "손절의 효과 R",
                "손절 한 번의 손실 R", "손절 뒤 60일 %", "손절 뒤 250일 %", "같은 창 지수 대비 %p", "진입가 회복 %", "그 기준선 %"], rows, "ll" + "r" * 14))
    rows = []
    for a in ["U30", "U10", "U0", "NC", "UALL"]:
        for pn in ("all", "front", "back", "y2020", "ex2020"):
            x = q4c[(q4c["scope"] == "all_lines") & (q4c["a"] == a) & (q4c["period"] == pn)].iloc[0]
            rows.append([f"{UL[a]} − 폭락", PN[pn], f"{p(x['stop_rate'], 1)} [{rng(x['stop_rate_lo'], x['stop_rate_hi'])}]",
                         f"{n(x['R_stop'])} [{rng(x['R_stop_lo'], x['R_stop_hi'], 2, False)}]", f"{n(x['R_hold'])} [{rng(x['R_hold_lo'], x['R_hold_hi'], 2, False)}]",
                         p(x["R_stop_share_pos"], 0, False), f"{n(x['loss_r'])}", f"{p(x['r_unit'], 1)}"])
    emit("\n### 폭락주와의 차이")
    emit(table(["차이", "구간", "손절 비율 %p [범위]", "평균 R(손절 있음) [범위]", "평균 R(손절 없음) [범위]", "앞선 달 %", "손절 손실 R", "1R의 크기(가격 대비 %p)"], rows, "ll" + "r" * 6))
    rows = []
    for a in ["NC", "U30"]:
        for sc in LINES:
            for pn in ("all", "front", "back"):
                x = q4c[(q4c["scope"] == sc) & (q4c["a"] == a) & (q4c["period"] == pn)].iloc[0]
                rows.append([f"{UL[a]} − 폭락", LL[sc], PN[pn], n(x["R_stop"]), rng(x["R_stop_lo"], x["R_stop_hi"], 2, False), p(x["stop_rate"], 1)])
    emit("\n### 줄마다")
    emit(table(["차이", "줄", "구간", "평균 R 차이", "범위", "손절 비율 차이 %p"], rows, "lll" + "r" * 3))

    # ------------------------------------------------------------------ Q2 IC · positions
    ic = pd.read_csv(E / "premise_us_q2_ic.csv")
    emit("\n## Q2 — 순위상관 (재무 게이트 풀, 풀 20종목 이상, 250거래일 창이 끝난 신호일, 네 줄을 합쳐 달 단위)")
    rows = []
    for u in ["U50", "U30", "U10", "U0", "NC", "UALL"]:
        for pn in ("all", "front", "back", "y2020", "ex2020"):
            x = ic[(ic["universe"] == u) & (ic["scope"] == "all_lines") & (ic["period"] == pn)].iloc[0]
            rows.append([UL[u], PN[pn], int(x["months"]), f"{x['avg_pool']:.0f}", f"{n(x['ic_L_hold'], 3)} [{rng(x['ic_L_hold_lo'], x['ic_L_hold_hi'], 3, False)}]",
                         f"{n(x['ic_L_R'], 3)} [{rng(x['ic_L_R_lo'], x['ic_L_R_hi'], 3, False)}]",
                         f"{n(x['ic_Lx_hold'], 3)} [{rng(x['ic_Lx_hold_lo'], x['ic_Lx_hold_hi'], 3, False)}]",
                         f"{n(x['ic_Lx_R'], 3)} [{rng(x['ic_Lx_R_lo'], x['ic_Lx_R_hi'], 3, False)}]", p(x["ic_L_hold_share_pos"], 0, False)])
    emit(table(["모집단", "구간", "달", "풀 평균", "L 대 250일 수익 [범위]", "L 대 실현 R [범위]", "Lx 대 250일 수익 [범위]", "Lx 대 실현 R [범위]", "L·250일이 양인 달 %"], rows,
               "ll" + "r" * 7))
    rows = []
    for u in ["U50", "NC", "UALL"]:
        for sc in LINES:
            x = ic[(ic["universe"] == u) & (ic["scope"] == sc)].set_index("period")
            rows.append([UL[u], LL[sc], n(x.loc["all", "ic_L_hold"], 3), n(x.loc["front", "ic_L_hold"], 3), n(x.loc["back", "ic_L_hold"], 3),
                         n(x.loc["all", "ic_L_R"], 3), n(x.loc["front", "ic_L_R"], 3), n(x.loc["back", "ic_L_R"], 3),
                         n(x.loc["all", "ic_Lx_hold"], 3), n(x.loc["all", "ic_Lx_R"], 3)])
    emit("\n### 줄마다")
    emit(table(["모집단", "줄", "L·250일 전체", "앞", "뒤", "L·실현 R 전체", "앞", "뒤", "Lx·250일", "Lx·실현 R"], rows, "ll" + "r" * 8))
    ps = pd.read_csv(E / "premise_us_q2_positions.csv")
    emit("\n## Q2 — 포지션 단위: 순위 상위 15 대 풀 (운영 출구의 실현 R, 네 줄을 합침)")
    rows = []
    for u, sc in [("U50", "L"), ("U50", "Lx"), ("U30", "L"), ("U10", "L"), ("U0", "L"), ("NC", "L"), ("UALL", "Lx"), ("UALL", "L")]:
        for pn in ("all", "front", "back", "y2020", "ex2020"):
            x = ps[(ps["universe"] == u) & (ps["score"] == sc) & (ps["scope"] == "all_lines") & (ps["period"] == pn)].iloc[0]
            rows.append([UL[u], sc, PN[pn], int(x["top_n"]), f"{n(x['top_mean'])} / {n(x['pool_mean'])}", f"{n(x['top_median'])} / {n(x['pool_median'])}",
                         f"{n(x['top_mean_cap10'])} / {n(x['pool_mean_cap10'])}", f"{p(x['top_stop_share'], 0, False)} / {p(x['pool_stop_share'], 0, False)}",
                         f"{n(x['d_mean'])} [{rng(x['d_mean_lo'], x['d_mean_hi'], 2, False)}]",
                         f"{n(x['d_mean_cap10'])} [{rng(x['d_mean_cap10_lo'], x['d_mean_cap10_hi'], 2, False)}]", n(x["d_median"]),
                         f"{p(x['top_share_above_10R'], 1, False)} / {p(x['pool_share_above_10R'], 1, False)}"])
    emit(table(["모집단", "점수", "구간", "상위 15 포지션 수", "평균 R: 상위 / 풀", "중앙값: 상위 / 풀", "10R 절단 평균: 상위 / 풀", "손절 %: 상위 / 풀", "평균의 차이 [범위]",
                "10R 절단 평균의 차이 [범위]", "중앙값의 차이", "10R 넘는 비율 %: 상위 / 풀"], rows, "lll" + "r" * 9))
    rows = []
    for u, sc in [("U50", "L"), ("NC", "L"), ("UALL", "Lx")]:
        for ln in LINES:
            x = ps[(ps["universe"] == u) & (ps["score"] == sc) & (ps["scope"] == ln)].set_index("period")
            rows.append([UL[u], sc, LL[ln], n(x.loc["all", "d_mean"]), n(x.loc["all", "d_mean_cap10"]), n(x.loc["front", "d_mean_cap10"]), n(x.loc["back", "d_mean_cap10"]),
                         n(x.loc["all", "d_median"])])
    emit("\n### 줄마다 (상위 15 − 풀)")
    emit(table(["모집단", "점수", "줄", "평균 R", "10R 절단 평균", "앞", "뒤", "중앙값"], rows, "lll" + "r" * 5))

    # ------------------------------------------------------------------ accounts
    A = pd.read_csv(E / "premise_us_q3_accounts.csv")
    Cn = pd.read_csv(E / "premise_us_q3_contrasts.csv")
    Am = A[A["variant"] == "main"]
    emit("\n## Q2·Q3 — 순위 계좌 (재무 게이트, 운영 규칙 전체)")
    rows = []
    for name in AN:
        for ln in LINES:
            x = Am[(Am["acct"] == name) & (Am["line"] == ln)].iloc[0]
            rows.append([AN[name], LL[ln], p(x["ann_log"], 2), p(x["cagr"], 2), p(x["mdd"], 1, False), int(x["n_pos"]), p(x["stop_share"], 0, False),
                         p(x["invested"], 0, False), p(x["ann_front"], 1), p(x["ann_back"], 1), p(x["ann_2020"], 1), p(x["ann_ex2020"], 1),
                         f"{p(x['rnd_mean'], 2)} / {p(x['rnd_median'], 2)}", f"{p(x['rnd_p05'], 1)} ~ {p(x['rnd_p95'], 1)}", p(x["pctile"], 0, False),
                         f"{p(x['d_rnd'], 2)} [{rng(x['d_rnd_lo'], x['d_rnd_hi'])}]", f"{p(x['d_rnd_front'], 1)} / {p(x['d_rnd_back'], 1)}",
                         p(x.get("pctile_sticky", np.nan), 0, False)])
    emit(table(["계좌", "줄", "연 로그수익 %", "기하 %", "최대 낙폭 %", "포지션", "손절 %", "투자 비중 %", "앞", "뒤", "2020년", "2020년 제외", "무작위 평균 / 중앙", "무작위 5 ~ 95%",
                "무작위 속 자리 %", "순위 − 무작위 평균 [범위]", "앞 / 뒤", "재진입 맞춘 무작위 속 자리 %"], rows, "ll" + "r" * 16))
    emit(f"\n참고: S&P 500 총수익지수 연 로그수익 {p(Am['index_ann_log'].mean(), 2)}%.")
    rows = []
    for name in AN:
        x = Am[Am["acct"] == name].set_index("line")
        rows.append([AN[name], p(x["ann_log"].mean(), 2), f"{p(x['ann_log'].min(), 2)} ~ {p(x['ann_log'].max(), 2)}", p(x["mdd"].mean(), 1, False),
                     p(x["rnd_mean"].mean(), 2), f"{p(x['pctile'].min(), 0, False)} ~ {p(x['pctile'].max(), 0, False)}", int(x["above_rnd_median"].sum()),
                     signs(list(x["d_rnd_front"].values) + list(x["d_rnd_back"].values)), f"{x['tr_R_mean'].mean():+.2f}", f"{x['tr_R_median'].mean():+.2f}",
                     f"{x['tr_R_mean_cap10'].mean():+.2f}", p(x["tr_best_trade_share_of_gross_profit"].mean(), 0, False),
                     p(x["tr_best_ticker_share_of_gross_profit"].mean(), 0, False)])
    emit("\n### 계좌별 요약 (네 줄)")
    emit(table(["계좌", "연 수익 평균 %", "줄별 최소 ~ 최대", "낙폭 평균 %", "무작위 평균 %", "자리 최소 ~ 최대 %", "무작위 중앙값 위인 줄", "순위 − 무작위: 8칸의 부호",
                "거래 평균 R", "거래 중앙 R", "10R 절단 평균", "가장 큰 거래가 총이익에서 차지 %", "가장 번 종목이 총이익에서 차지 %"], rows))
    rows = []
    for name in [k for k in AN if k != "U50_L"]:
        for ln in LINES:
            x = Cn[(Cn["a"] == name) & (Cn["b"] == "U50_L") & (Cn["variant"] == "main") & (Cn["line"] == ln)].set_index("period")
            rows.append([f"{AN[name]} − 기준", LL[ln], p(x.loc["all", "d"], 2), rng(x.loc["all", "lo"], x.loc["all", "hi"]), p(x.loc["all", "mde"], 1, False),
                         p(x.loc["front", "d"], 1), rng(x.loc["front", "lo"], x.loc["front", "hi"]), p(x.loc["back", "d"], 1), rng(x.loc["back", "lo"], x.loc["back", "hi"]),
                         p(x.loc["y2020", "d"], 1), p(x.loc["ex2020", "d"], 2), p(x.loc["all", "d_mdd"], 1)])
    emit("\n### 기준(폭락주의 순위 계좌)과의 차이 (연 %p)")
    emit(table(["차이", "줄", "전체", "95% 범위", "잡아낼 수 있는 최소 차이", "앞", "범위", "뒤", "범위", "2020년", "2020년 제외", "낙폭 차이 %p"], rows, "ll" + "r" * 10))
    rows = []
    for name in AN:
        x = Cn[(Cn["a"] == name) & (Cn["b"] == "INDEX_TR") & (Cn["variant"] == "main") & (Cn["period"] == "all")].set_index("line")
        rows.append([AN[name]] + [f"{p(x.loc[ln, 'd'], 1)} [{rng(x.loc[ln, 'lo'], x.loc[ln, 'hi'])}]" for ln in LINES])
    emit("\n### 지수(총수익)와의 차이 (연 %p [95% 범위])")
    emit(table(["계좌"] + [LL[ln] for ln in LINES], rows))

    # ---- 한 종목 빼기
    ls = pd.read_csv(E / "premise_us_q3_loo_summary.csv")
    rows = []
    for name in ["U50_L", "NC_Lx", "UALL_Lx", "U30_L"]:
        for ln in LINES:
            x = ls[(ls["acct"] == name) & (ls["line"] == ln)].iloc[0]
            rows.append([AN[name], LL[ln], p(x["full_ann"], 2), int(x["tickers_bought"]), x["best_ticker"], p(x["ann_without_best"], 2),
                         f"{p(x['loo_min'], 2)} ~ {p(x['loo_max'], 2)}", p(x["rnd_median"], 2), "위" if x["without_best_above_rnd_median"] else "아래",
                         p(x["pctile_without_best"], 0, False)])
    emit("\n### 한 종목 빼기 (그 종목을 후보에서 빼고 다시 돌림, 연 로그수익 %)")
    emit(table(["계좌", "줄", "전체", "산 종목 수", "가장 번 종목", "그 종목을 뺀 계좌", "하나씩 뺀 재실행의 최소 ~ 최대", "무작위 중앙값", "가장 번 종목을 뺀 뒤 중앙값 대비",
                "그때의 자리 %"], rows, "ll" + "r" * 8))
    rows = []
    for name in ["NC_Lx", "UALL_Lx", "U30_L"]:
        for ln in LINES:
            x = Cn[(Cn["a"] == name) & (Cn["b"] == "U50_L") & (Cn["variant"] == "each_without_its_best_ticker") & (Cn["line"] == ln)].set_index("period")
            y = Cn[(Cn["a"] == name) & (Cn["b"] == "U50_L") & (Cn["variant"] == "main") & (Cn["line"] == ln)].set_index("period")
            rows.append([f"{AN[name]} − 기준", LL[ln], p(y.loc["all", "d"], 2), p(x.loc["all", "d"], 2), rng(x.loc["all", "lo"], x.loc["all", "hi"]),
                         p(x.loc["front", "d"], 1), p(x.loc["back", "d"], 1)])
    emit("\n### 양쪽에서 가장 번 종목을 하나씩 뺀 뒤의 차이 (연 %p)")
    emit(table(["차이", "줄", "그대로", "각자 가장 번 종목을 뺀 뒤", "95% 범위", "앞", "뒤"], rows, "ll" + "r" * 5))

    # ---- 민감도 S2·S3
    rows = []
    for var, vn in (("S2_pass_fund", "S2: 운영 fundamental 필터의 탈락 판정 적용"), ("S3_ops_cut_order", "S3: 운영의 컷 순서")):
        for name in ["U50_L", "NC_Lx", "UALL_Lx"]:
            x = A[(A["variant"] == var) & (A["acct"] == name)].set_index("line")
            y = Am[Am["acct"] == name].set_index("line")
            r = [vn, AN[name]] + [f"{p(x.loc[ln, 'ann_log'], 2)} ({p(y.loc[ln, 'ann_log'], 2)})" for ln in LINES] + [f"{x['n_pos'].mean():.0f}", f"{x['avg_list'].mean():.1f}"]
            if name != "U50_L":
                d = Cn[(Cn["a"] == name) & (Cn["b"] == "U50_L") & (Cn["variant"] == var) & (Cn["period"] == "all")].set_index("line")["d"]
                r.append(" / ".join(p(d[ln], 1) for ln in LINES))
            else:
                r.append("—")
            rows.append(r)
    emit("\n### 민감도 S2·S3 (연 로그수익 %, 괄호 = 본 분석)")
    emit(table(["민감도", "계좌"] + [LL[ln] for ln in LINES] + ["포지션(평균)", "신호일당 후보", "기준과의 차이 %p (월말 / 8 / 15 / 22일)"], rows, "ll" + "r" * 7))

    # ------------------------------------------------------------------ size
    sa = pd.read_csv(E / "premise_us_size_accounts.csv")
    sc_ = pd.read_csv(E / "premise_us_size_contrasts.csv")
    sco = pd.read_csv(E / "premise_us_size_cohorts.csv")
    emit("\n## 규모 통제 — 거래대금 3등분 안에서 (T1 = 작은 쪽)")
    for gate, gl in (("G1", "가격 게이트"), ("G2", "재무 게이트")):
        rows = []
        for t in ("T1_small", "T2_mid", "T3_large"):
            for a in ("NC", "U30"):
                x = sc_[(sc_["gate"] == gate) & (sc_["tercile"] == t) & (sc_["a"] == a)].set_index("line")
                lv = sa[(sa["gate"] == gate) & (sa["tercile"] == t)]
                la = lv[lv["universe"] == a]
                lb = lv[lv["universe"] == "U50"]
                cells = list(x["d_front"].values) + list(x["d_back"].values)
                rows.append([t, f"{UL[a]} − 폭락", f"{p(la['ann_mean'].mean(), 2)} / {p(lb['ann_mean'].mean(), 2)}"] + [f"{p(x.loc[ln, 'd'], 2)} [{rng(x.loc[ln, 'd_lo'], x.loc[ln, 'd_hi'])}]" for ln in LINES]
                            + [signs(cells), p(x["d_2020"].mean(), 1), p(x["d_ex2020"].mean(), 2), f"{la['pool_mean'].mean():.0f} / {lb['pool_mean'].mean():.0f}",
                               f"{int(la['small_pool_dates'].sum())} / {int(lb['small_pool_dates'].sum())}",
                               f"{la['turnover_median_musd'].mean():.1f} / {lb['turnover_median_musd'].mean():.1f}"])
        emit(f"\n### {gl} ({gate}) — 무작위 계좌 1,000개의 차이 D (연 %p [95% 범위])")
        emit(table(["3등분", "차이", "수준(연 %): 그 모집단 / 폭락"] + [LL[ln] for ln in LINES] + ["8칸의 부호", "2020년", "2020년 제외", "풀 평균", "작은 풀 신호일(네 줄 합)",
                                                                                      "거래대금 중앙값(백만 달러)"], rows, "ll" + "r" * 11))
        rows = []
        for t in ("T1_small", "T2_mid", "T3_large"):
            for u in ("U50", "U30", "NC"):
                x = sco[(sco["gate"] == gate) & (sco["tercile"] == t) & (sco["universe"] == u)]
                g = {pn: x[x["period"] == pn] for pn in PN}
                rows.append([t, UL[u], f"{p(g['all']['mean_250'].mean())} / {p(g['all']['median_250'].mean())}", p(g["all"]["mean_vs_index"].mean()),
                             n(g["all"]["R_stop"].mean()), n(g["front"]["R_stop"].mean()), n(g["back"]["R_stop"].mean()), n(g["ex2020"]["R_stop"].mean()),
                             p(g["all"]["stop_rate"].mean(), 0, False)])
        emit(f"\n### {gl} ({gate}) — 코호트 (네 줄 평균)")
        emit(table(["3등분", "모집단", "250일 수익 평균 / 중앙 %", "지수 대비 %p", "평균 R", "앞", "뒤", "2020년 제외", "손절 %"], rows, "ll" + "r" * 7))
        x = sc_[(sc_["gate"] == gate) & (sc_["a"] == "NC")]
        cells = list(x["d_front"].values) + list(x["d_back"].values)
        verdict.setdefault("size", {})[gate] = {"NC_cells_positive": int(sum(1 for c in cells if c > 0)), "NC_cells_negative": int(sum(1 for c in cells if c < 0)),
                                                "cells": int(len(cells)),
                                                "d_by_tercile": {t: float(x[x["tercile"] == t]["d"].mean()) for t in ("T1_small", "T2_mid", "T3_large")}}

    # ---- 보조: 시점 고정 시가총액 3등분
    try:
        ma = pd.read_csv(E / "premise_us_size_mcap_accounts.csv")
        mc = pd.read_csv(E / "premise_us_size_mcap_contrasts.csv")
        ms = json.loads((E / "premise_us_mcap_summary.json").read_text(encoding="utf-8"))
        emit("\n### 보조 — 시점 고정 시가총액 3등분 (판정에 쓰지 않는다. 주식수가 붙는 종목만)")
        me_ = ms["lines"]["me"]
        emit(f"\n주식수가 붙는 비율(월말 줄): 패널 전체 {p(me_['mcap_share_all'], 0, False)}%, 가격 게이트 {p(me_['mcap_share_G1'], 0, False)}%, 재무 게이트 {p(me_['mcap_share_G2'], 0, False)}% "
             f"(재무 게이트 안에서 폭락주 {p(me_['mcap_share_G2_by_universe']['U50'], 0, False)}%, 30 ~ 50% {p(me_['mcap_share_G2_by_universe']['U30'], 0, False)}%, "
             f"덜 빠진 종목 {p(me_['mcap_share_G2_by_universe']['NC'], 0, False)}%). 시가총액 중앙값(재무 게이트, 백만 달러): 폭락주 {me_['median_mcap_musd_G2_by_universe']['U50']:,.0f}, "
             f"30 ~ 50% {me_['median_mcap_musd_G2_by_universe']['U30']:,.0f}, 덜 빠진 종목 {me_['median_mcap_musd_G2_by_universe']['NC']:,.0f}.")
        rows = []
        for gate in ("G1", "G2"):
            for t in ("T1_small", "T2_mid", "T3_large"):
                for a_ in ("NC", "U30"):
                    x = mc[(mc["gate"] == gate) & (mc["tercile"] == t) & (mc["a"] == a_)].set_index("line")
                    lv = ma[(ma["gate"] == gate) & (ma["tercile"] == t)]
                    la, lb = lv[lv["universe"] == a_], lv[lv["universe"] == "U50"]
                    cells = list(x["d_front"].values) + list(x["d_back"].values)
                    rows.append([gate, t, f"{UL[a_]} − 폭락", f"{p(la['ann_mean'].mean(), 2)} / {p(lb['ann_mean'].mean(), 2)}"]
                                + [f"{p(x.loc[ln, 'd'], 2)} [{rng(x.loc[ln, 'd_lo'], x.loc[ln, 'd_hi'])}]" for ln in LINES]
                                + [signs(cells), p(x["d_2020"].mean(), 1), p(x["d_ex2020"].mean(), 2), f"{la['pool_mean'].mean():.0f} / {lb['pool_mean'].mean():.0f}",
                                   f"{int(la['small_pool_dates'].sum())} / {int(lb['small_pool_dates'].sum())}"])
            x = mc[(mc["gate"] == gate) & (mc["a"] == "NC")]
            cells = list(x["d_front"].values) + list(x["d_back"].values)
            verdict.setdefault("size_mcap", {})[gate] = {"NC_cells_positive": int(sum(1 for c in cells if c > 0)), "NC_cells_negative": int(sum(1 for c in cells if c < 0)),
                                                         "d_by_tercile": {t: float(x[x["tercile"] == t]["d"].mean()) for t in ("T1_small", "T2_mid", "T3_large")}}
        emit(table(["게이트", "3등분", "차이", "수준(연 %): 그 모집단 / 폭락"] + [LL[ln] for ln in LINES] + ["8칸의 부호", "2020년", "2020년 제외", "풀 평균", "작은 풀 신호일(네 줄 합)"],
                   rows, "lll" + "r" * 10))
    except FileNotFoundError:
        pass

    # ------------------------------------------------------------------ sensitivities · survivorship
    se = pd.read_csv(E / "premise_us_sens.csv")
    at = pd.read_csv(E / "premise_us_attrition.csv")
    emit("\n## 민감도 S1·S4와 생존 편향")
    rows = []
    for _, x in se.iterrows():
        rows.append([x["test"], LL.get(x["line"], x["line"]), x["gate"], int(x["seeds"]), p(x["a_ann"], 2), p(x["b_ann"], 2), p(x["d"], 2), rng(x["d_lo"], x["d_hi"]),
                     p(x["d_front"], 2), p(x["d_back"], 2), p(x["d_2020"], 1), p(x["d_ex2020"], 2)])
    emit(table(["시험", "줄", "게이트", "시드", "덜 빠진 종목 연 %", "폭락주 연 %", "D %p", "95% 범위", "앞", "뒤", "2020년", "2020년 제외"], rows, "lll" + "r" * 9))
    rows = []
    for _, x in at.iterrows():
        rows.append([x["set"], UL[x["universe"]], int(x["n"]), int(x["gone_by_2026-12-21"]), p(x["gone_share_6m"], 1, False), p(x["gone_share_annualised"], 1, False),
                     p(x["gone_ret_mean"], 1), p(x["gone_ret_median"], 1), p(x["gone_share_with_gain"], 0, False), p(x["gone_share_loss_over_30pct"], 0, False),
                     p(x["not_listed_share"], 1, False)])
    emit("\n### 자료 안에서 보이는 소멸률 (2026-05-31의 패널 종목이 2026-12-21 전에 원천에서 사라진 비율)")
    emit(table(["범위", "모집단", "종목", "사라진 종목", "약 7개월 %", "연 환산 %", "사라진 종목의 마지막 종가까지 수익(평균) %", "중앙값 %", "이익으로 끝난 비율 %",
                "30% 넘는 손실 %", "2027-01-02 상장 목록에 없는 비율 %"], rows, "ll" + "r" * 9))
    # 뒤집는 데 필요한 소멸 비율
    be = []
    q4a = q4[(q4["scope"] == "all_lines") & (q4["period"] == "all")].set_index("universe")
    for gate in ("G1", "G2"):
        x = cb[(cb["gate"] == gate) & (cb["a"] == "NC")]
        D = float(x["d"].mean())
        lv = ac[ac["gate"] == gate].groupby("universe")[["pos_per_year"]].mean()
        side = "NC" if D > 0 else "U50"
        for lab, rdead in (("평균 손절 손실", float(q4a.loc[side, "loss_r"])), ("−2R", -2.0), ("−3R", -3.0)):
            ppy, rbar = float(lv.loc[side, "pos_per_year"]), float(q4a.loc[side, "R_stop"])
            q = abs(D) / (ppy * 0.01 * (rbar - rdead))
            be.append({"gate": gate, "D_observed": D, "side_that_must_hide_dead_names": side, "dead_outcome": lab, "R_dead": rdead, "pool_mean_R": rbar,
                       "positions_per_year": ppy, "required_share_of_picks": q})
        # 반대로: 폭락주 쪽에 죽은 종목이 q만큼 숨어 있었다면 D 가 얼마나 더 커지는가(연 소멸률 관측값을 넣어 본다)
        for qq in (0.05, 0.10, 0.20):
            ppy, rbar, rdead = float(lv.loc["U50", "pos_per_year"]), float(q4a.loc["U50", "R_stop"]), float(q4a.loc["U50", "loss_r"])
            be.append({"gate": gate, "D_observed": D, "side_that_must_hide_dead_names": "U50 (가정)", "dead_outcome": f"폭락주 포지션의 {int(qq * 100)}%가 죽은 종목(평균 손절 손실)",
                       "R_dead": rdead, "pool_mean_R": rbar, "positions_per_year": ppy, "required_share_of_picks": qq, "D_shift": ppy * 0.01 * qq * (rbar - rdead)})
    B = pd.DataFrame(be)
    B.to_csv(E / "premise_us_breakeven.csv", index=False)
    rows = [[x["gate"], p(x["D_observed"], 2), UL.get(x["side_that_must_hide_dead_names"], x["side_that_must_hide_dead_names"]), x["dead_outcome"], n(x["R_dead"]),
             n(x["pool_mean_R"]), f"{x['positions_per_year']:.1f}", p(x["required_share_of_picks"], 0, False), p(x.get("D_shift", np.nan), 2)] for _, x in B.iterrows()]
    emit("\n### 뒤집는 데 필요한 소멸 비율 (D = 덜 빠진 종목 − 폭락주, 네 줄 평균)")
    emit(table(["게이트", "관측된 D %p", "죽은 종목이 숨어 있어야 하는 쪽", "죽은 종목 한 건의 결과", "그 R", "풀의 평균 R", "한 해 포지션", "필요한(또는 가정한) 비율 %",
                "그 가정에서 D 의 이동 %p"], rows, "llll" + "r" * 5))

    # ------------------------------------------------------------------ exploration
    try:
        ex = pd.read_csv(E / "premise_us_explore_rankings.csv")
        eb = pd.read_csv(E / "premise_us_explore_ddbins.csv")
        emit("\n## 탐색 (사전 등록 §8 — 권고의 근거가 아니다)")
        rows = []
        rn = {"mom_12_1": "12-1 모멘텀", "low_vol": "낮은 변동성", "hi52": "52주 고가 근접", "ret_6m": "6개월 수익"}
        for u in ("U50", "U30", "NC", "UALL"):
            for r_ in rn:
                x = ex[(ex["universe"] == u) & (ex["ranking"] == r_)].set_index("line")
                rows.append([UL[u], rn[r_]] + [f"{p(x.loc[ln, 'ann_log'], 1)} ({p(x.loc[ln, 'pctile'], 0, False)})" for ln in LINES]
                            + [p(x["ann_log"].mean(), 2), p(x["rnd_mean"].mean(), 2), p(x["mdd"].mean(), 0, False), signs(list(x["ann_front"] - x["rnd_mean"]) + list(x["ann_back"] - x["rnd_mean"])),
                               p(x["ann_ex2020"].mean(), 1)])
        emit("\n### 가격만으로 만든 순위 64개 계좌 — 연 로그수익 % (같은 풀의 무작위 속 자리 %)")
        emit(table(["모집단", "순위"] + [LL[ln] for ln in LINES] + ["네 줄 평균", "무작위 평균", "낙폭 평균 %", "앞·뒤 − 무작위 전체 평균(8칸, 참고)", "2020년 제외"], rows, "ll" + "r" * 9))
        rows = []
        for b in eb["bin"].unique():
            x = eb[eb["bin"] == b].set_index("period")
            rows.append([b, f"{x.loc['all', 'avg_n']:.0f}", f"{p(x.loc['all', 'mean_250'])} / {p(x.loc['all', 'median_250'])}",
                         f"{p(x.loc['all', 'mean_vs_index'])} [{rng(x.loc['all', 'mvi_lo'], x.loc['all', 'mvi_hi'])}]", p(x.loc["all", "median_vs_index"]),
                         f"{n(x.loc['all', 'R_stop'])} [{rng(x.loc['all', 'R_stop_lo'], x.loc['all', 'R_stop_hi'], 2, False)}]", n(x.loc["front", "R_stop"]), n(x.loc["back", "R_stop"]),
                         n(x.loc["y2020", "R_stop"]), n(x.loc["ex2020", "R_stop"]), n(x.loc["all", "R_hold"]), p(x.loc["all", "stop_rate"], 0, False)])
        emit("\n### 하락률 8구간 (가격 게이트 풀, 네 줄을 합쳐 달 단위)")
        emit(table(["하락률 %", "신호일당 종목", "250일 수익 평균 / 중앙 %", "평균의 지수 대비 [범위]", "중앙값의 지수 대비", "평균 R [범위]", "앞", "뒤", "2020년", "2020년 제외", "손절 없는 R",
                    "손절 %"], rows))
    except FileNotFoundError:
        pass

    # ------------------------------------------------------------------ verdict
    def three(universe: str, acct: str) -> dict:
        v1 = verdict["q1b"][f"G2_{universe}"]
        c1 = v1["cells_positive"] == 8
        d2 = {ln: float(Cn[(Cn["a"] == acct) & (Cn["b"] == "U50_L") & (Cn["variant"] == "main") & (Cn["line"] == ln) & (Cn["period"] == "all")]["d"].iloc[0]) for ln in LINES}
        mde2 = {ln: float(Cn[(Cn["a"] == acct) & (Cn["b"] == "U50_L") & (Cn["variant"] == "main") & (Cn["line"] == ln) & (Cn["period"] == "all")]["mde"].iloc[0]) for ln in LINES}
        c2 = all(v > 0 for v in d2.values())
        x = Am[Am["acct"] == acct].set_index("line")
        n3 = int(x["above_rnd_median"].sum())
        c3 = n3 >= 3
        keep = (v1["cells_negative"] == 8) or all(v < 0 for v in d2.values())
        res = "전제를 바꿔야 한다" if (c1 and c2 and c3) else ("유지" if keep else "가릴 수 없다")
        loo = {ln: float(Cn[(Cn["a"] == acct) & (Cn["b"] == "U50_L") & (Cn["variant"] == "each_without_its_best_ticker") & (Cn["line"] == ln) & (Cn["period"] == "all")]["d"].iloc[0])
               for ln in LINES} if acct in ("NC_Lx", "UALL_Lx", "U30_L") else {}
        l3 = ls[ls["acct"] == acct].set_index("line")["without_best_above_rnd_median"] if acct in set(ls["acct"]) else pd.Series(dtype=bool)
        return {"cond1_random_mean_8_cells_positive": bool(c1), "cond1_cells_positive": v1["cells_positive"], "cond1_cells_negative": v1["cells_negative"],
                "cond1_d_mean": v1["d_mean"], "cond1_mde_by_line": v1["mde_by_line"], "cond1_strength": v1["strength"],
                "cond2_ranked_minus_U50_ranked_by_line": d2, "cond2_all_positive": bool(c2), "cond2_mde_by_line": mde2,
                "cond3_lines_above_own_random_median": n3, "cond3_met": bool(c3), "pctile_by_line": {ln: float(x.loc[ln, "pctile"]) for ln in LINES},
                "verdict": res, "beside_cond2_each_without_best_ticker": loo, "beside_cond3_lines_above_median_without_best_ticker": int(l3.sum()) if len(l3) else None}
    verdict["rule"] = {"NC (후보 나)": three("NC", "NC_Lx"), "UALL (후보 가)": three("UALL", "UALL_Lx"), "U30": three("U30", "U30_L")}
    g1 = verdict["q1b"]["G1_NC"]
    sz = verdict["size"]["G1"]
    verdict["price_only"] = {"cells8_positive": g1["cells_positive"], "cells8_negative": g1["cells_negative"], "tercile_cells24_positive": sz["NC_cells_positive"],
                             "tercile_cells24_negative": sz["NC_cells_negative"], "strength": g1["strength"],
                             "verdict": "가격 증거가 전제를 바꾸는 쪽을 지지한다" if (g1["cells_positive"] == 8 and sz["NC_cells_positive"] == 24)
                             else ("지지하지 않는다" if g1["cells_negative"] == 8 else "가릴 수 없다")}
    emit("\n## 판정 (사전 등록 §6)")
    rows = []
    for k, v in verdict["rule"].items():
        rows.append([k, f"{v['cond1_cells_positive']} / 8 (평균 D {p(v['cond1_d_mean'], 2)}%p, 세기 {v['cond1_strength']})",
                     " / ".join(p(v["cond2_ranked_minus_U50_ranked_by_line"][ln], 1) for ln in LINES), f"{v['cond3_lines_above_own_random_median']} / 4", f"**{v['verdict']}**",
                     " / ".join(p(v["beside_cond2_each_without_best_ticker"].get(ln, np.nan), 1) for ln in LINES) if v["beside_cond2_each_without_best_ticker"] else "—",
                     f"{v['beside_cond3_lines_above_median_without_best_ticker']} / 4" if v["beside_cond3_lines_above_median_without_best_ticker"] is not None else "—"])
    emit(table(["비교 대상", "조건 1: 무작위 평균이 폭락주보다 높은 칸", "조건 2: 순위 계좌 − 폭락주 순위 계좌 %p (월말 / 8 / 15 / 22일)", "조건 3: 무작위 중앙값 위인 줄", "판정",
                "(옆) 가장 번 종목을 뺀 조건 2", "(옆) 가장 번 종목을 뺀 조건 3"], rows, "l" * 7))
    po = verdict["price_only"]
    emit(f"\n가격만 본 판정: 8칸 가운데 양 {po['cells8_positive']} · 음 {po['cells8_negative']}, 거래대금 3등분 24칸 가운데 양 {po['tercile_cells24_positive']} · 음 {po['tercile_cells24_negative']} "
         f"→ **{po['verdict']}** (증거의 세기: {po['strength']}).")
    (E / "premise_us_tables.md").write_text("\n".join(L) + "\n", encoding="utf-8")
    (E / "premise_us_verdict.json").write_text(json.dumps(verdict, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({"rule": {k: v["verdict"] for k, v in verdict["rule"].items()}, "price_only": verdict["price_only"]}, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
