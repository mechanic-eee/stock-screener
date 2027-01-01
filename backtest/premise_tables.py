#!/usr/bin/env python3
"""premise_tables.py — 전제 검증(한국 1부)의 표를 마크다운으로 모으고, 사전 등록의 판정 규칙을 글자 그대로 적용한다. 네트워크 없음.

  python backtest/premise_tables.py
입력: exports/premise_*.csv|json   출력: exports/premise_tables.md · exports/premise_verdict.json
"""
from __future__ import annotations

import json

import numpy as np
import pandas as pd

import premise_lib as PL

EXP = PL.EXP
LN = PL.LINE_LABEL
UL = {"U50": "폭락(≥ 50%)", "U30": "30 ~ 50%", "U10": "10 ~ 30%", "U0": "10% 미만", "NC": "덜 빠진 종목(< 30%)", "UALL": "전 종목", "IDX": "KOSPI",
      "U50F": "폭락 + 재무 게이트"}
TZ = {"tz0": "거래대금 하위 3분의 1", "tz1": "거래대금 가운데", "tz2": "거래대금 상위 3분의 1",
      "mz0": "시총(참고) 하위", "mz1": "시총(참고) 가운데", "mz2": "시총(참고) 상위"}


def p(x, d=1, sign=True):
    if x is None or not np.isfinite(x):
        return "—"
    return f"{x * 100:+.{d}f}%" if sign else f"{x * 100:.{d}f}%"


def pp(x, d=1):
    return "—" if x is None or not np.isfinite(x) else f"{x * 100:+.{d}f}"


def rng(lo, hi, d=1):
    if lo is None or hi is None or not (np.isfinite(lo) and np.isfinite(hi)):
        return "—"
    return f"[{lo * 100:+.{d}f} ~ {hi * 100:+.{d}f}]"


def num(x, d=2, sign=True):
    if x is None or not np.isfinite(x):
        return "—"
    return f"{x:+.{d}f}" if sign else f"{x:.{d}f}"


def table(head: list[str], rows: list[list[str]], right_from: int = 1) -> str:
    out = ["| " + " | ".join(head) + " |", "|" + "|".join(["---"] * right_from + ["---:"] * (len(head) - right_from)) + "|"]
    out += ["| " + " | ".join(str(c) for c in r) + " |" for r in rows]
    return "\n".join(out) + "\n"


def sign_cells(vals: list[float]) -> str:
    v = np.array([x for x in vals if np.isfinite(x)])
    if not len(v):
        return "—"
    npos, nneg = int((v > 0).sum()), int((v < 0).sum())
    if npos == len(v):
        return f"{len(v)} / {len(v)} +"
    if nneg == len(v):
        return f"{len(v)} / {len(v)} −"
    return f"갈림({npos} + / {nneg} −)"


def main() -> int:
    md: list[str] = ["# 전제 검증(한국 1부) — 표 전체\n", "`backtest/premise_tables.py` 가 `exports/premise_*.csv|json` 에서 만든다. 수익은 연 로그수익 기준의 차이(%p)이고 수준은 기하 수익(%)이다.\n"]
    verdict: dict = {}

    # ------------------------------------------------------------------ Q1b 무작위 계좌
    ac = pd.read_csv(EXP / "premise_q1b_accounts.csv")
    cc = pd.read_csv(EXP / "premise_q1b_contrasts.csv")
    md.append("## Q1(b) 운영 규칙 전체로 돌린 무작위 계좌 1,000개 — 수준\n")
    for line in PL.LINES:
        a = ac[ac["line"] == line].set_index("set")
        rows = []
        for u in ["U50", "U30", "U10", "U0", "NC", "UALL", "U50F"]:
            r = a.loc[u]
            rows.append([f"`{u}` {UL[u]}", p(np.expm1(r.ann_mean)), p(np.expm1(r.ann_med)), f"{p(np.expm1(r.ann_p05))} ~ {p(np.expm1(r.ann_p95))}",
                         p(np.expm1(r.ann_front)), p(np.expm1(r.ann_back)), p(r.mdd_mean, 1, False), p(r.stop_share, 0, False), p(r.invested, 0, False),
                         num(r.pos_per_year, 1, False), f"{r.pool_mean:.0f} ({int(r.pool_min)})", int(r.small_dates)])
        md.append(f"**{LN[line]} 진입** (KOSPI 연 {p(np.expm1(a['idx_ann'].iloc[0]))})\n")
        md.append(table(["모집단", "연 수익(시드 평균)", "중앙", "5 ~ 95%", "앞 구간", "뒤 구간", "최대 낙폭(평균)", "손절로 끝난 비율", "평균 투자 비중",
                         "한 해 포지션 수", "풀 평균(최소)", "작은 풀 신호일"], rows))
    md.append("## Q1(b) 무작위 계좌 — `U50`과의 차이(시드 평균 연 로그수익, %p)\n")
    rows = []
    for u in ["U30", "U10", "U0", "NC", "UALL", "U50F"]:
        for line in PL.LINES:
            r = cc[(cc["line"] == line) & (cc["a"] == u) & (cc["b"] == "U50") & (cc["within"] == "전체 풀")].iloc[0]
            rows.append([f"`{u}` − `U50`", LN[line], f"{pp(r.d)} {rng(r.d_lo, r.d_hi)}", f"{pp(r.d_front)} {rng(r.d_front_lo, r.d_front_hi)}",
                         f"{pp(r.d_back)} {rng(r.d_back_lo, r.d_back_hi)}", pp(r.mde), p(r.seeds_ahead_paired, 0, False), p(r.seeds_ahead_all_pairs, 0, False),
                         f"{pp(r.d_mdd)} {rng(r.d_mdd_lo, r.d_mdd_hi)}"])
    md.append(table(["대비", "줄", "전체 기간 [범위]", "앞 구간 [범위]", "뒤 구간 [범위]", "잡아낼 수 있는 최소 차이", "앞선 시드(같은 번호)", "앞선 시드(모든 쌍)",
                     "낙폭 차이 [범위]"], rows, 2))
    # 부호 요약
    rows = []
    for u in ["U30", "U10", "U0", "NC", "UALL", "U50F"]:
        x = cc[(cc["a"] == u) & (cc["b"] == "U50") & (cc["within"] == "전체 풀")]
        cells = list(x["d_front"]) + list(x["d_back"])
        rows.append([f"`{u}` − `U50`", sign_cells(list(x["d"])), sign_cells(cells), f"{pp(x['d'].min())} ~ {pp(x['d'].max())}", f"{pp(min(cells))} ~ {pp(max(cells))}",
                     int(((x["d_lo"] > 0) | (x["d_hi"] < 0)).sum()), sign_cells(list(x["d_mdd"]))])
    md.append(table(["대비", "전체 기간(4줄)", "줄 × 구간(8칸)", "전체 기간 최소 ~ 최대", "8칸 최소 ~ 최대", "범위가 0을 벗어난 줄 수", "낙폭 차이(4줄)"], rows))

    # ------------------------------------------------------------------ 규모 통제
    md.append("## 규모 통제 — 거래대금 3등분 안에서의 무작위 계좌(연 수익, 시드 평균)와 `U50`과의 차이\n")
    for zc, title in (("tz", "20봉 중앙 거래대금(판정에 쓰는 통제)"), ("mz", "수정종가 × 지금의 주식수(참고 — 시점 고정 아님, 상장 종목만)")):
        md.append(f"**{title}**\n")
        rows = []
        for z in range(3):
            for line in PL.LINES:
                a = ac[ac["line"] == line].set_index("set")
                r = [TZ[f"{zc}{z}"], LN[line]]
                for u in ("U50", "U30", "NC"):
                    s = a.loc[f"{u}_{zc}{z}"]
                    r.append(f"{p(np.expm1(s.ann_mean))} (풀 {s.pool_mean:.0f}, 작은 날 {int(s.small_dates)})")
                for u in ("NC", "U30"):
                    c = cc[(cc["line"] == line) & (cc["a"] == u) & (cc["within"] == f"{zc}{z}")].iloc[0]
                    r.append(f"{pp(c.d)} {rng(c.d_lo, c.d_hi)}")
                    r.append(f"{pp(c.d_front)} / {pp(c.d_back)}")
                rows.append(r)
        md.append(table(["구간", "줄", "`U50`", "`U30`", "`NC`", "`NC` − `U50` [범위]", "앞 / 뒤", "`U30` − `U50` [범위]", "앞 / 뒤"], rows, 2))

    # ------------------------------------------------------------------ 판정(사전 등록 §6)
    def judge(u: str) -> dict:
        w = cc[(cc["a"] == u) & (cc["b"] == "U50") & (cc["within"] == "전체 풀")]
        cells8 = list(w["d_front"]) + list(w["d_back"])
        t = cc[(cc["a"] == u) & (cc["b"] == "U50") & (cc["within"].isin(["tz0", "tz1", "tz2"]))]
        cells24 = list(t["d_front"]) + list(t["d_back"])
        pos8, neg8 = int(sum(x > 0 for x in cells8)), int(sum(x < 0 for x in cells8))
        pos24 = int(sum(x > 0 for x in cells24))
        if pos8 == 8 and pos24 == 24:
            v = "가격 증거가 전제를 바꾸는 쪽을 지지한다"
        elif neg8 == 8:
            v = "지지하지 않는다"
        else:
            v = "가릴 수 없다"
        out_of_zero = int(((w["d_lo"] > 0) | (w["d_hi"] < 0)).sum())
        strength = "강함" if out_of_zero == 4 else ("중간" if out_of_zero >= 1 else "약함")
        per_t = {z: {"pos": int(sum(x > 0 for x in list(t[t["within"] == z]["d_front"]) + list(t[t["within"] == z]["d_back"]))), "n": 8,
                     "min": float(min(list(t[t["within"] == z]["d_front"]) + list(t[t["within"] == z]["d_back"]))),
                     "max": float(max(list(t[t["within"] == z]["d_front"]) + list(t[t["within"] == z]["d_back"])))} for z in ("tz0", "tz1", "tz2")}
        return {"universe": u, "verdict": v, "whole_pool_cells_positive": pos8, "whole_pool_cells_negative": neg8, "tercile_cells_positive": pos24,
                "tercile_cells": 24, "lines_range_excludes_zero": out_of_zero, "strength": strength,
                "d_whole_min": float(w["d"].min()), "d_whole_max": float(w["d"].max()), "d_whole_mean": float(w["d"].mean()),
                "cells8_min": float(min(cells8)), "cells8_max": float(max(cells8)), "cells24_min": float(min(cells24)), "cells24_max": float(max(cells24)),
                "mde_min": float(w["mde"].min()), "mde_max": float(w["mde"].max()), "by_tercile": per_t,
                "seeds_ahead_paired_min": float(w["seeds_ahead_paired"].min()), "seeds_ahead_paired_max": float(w["seeds_ahead_paired"].max())}

    verdict["NC"], verdict["U30"] = judge("NC"), judge("U30")
    md.append("## 판정(사전 등록 §6을 글자 그대로)\n")
    rows = []
    for u in ("NC", "U30"):
        v = verdict[u]
        rows.append([f"`{u}` − `U50`", f"{v['whole_pool_cells_positive']} / 8", f"{v['tercile_cells_positive']} / 24",
                     " · ".join(f"{TZ[z]} {v['by_tercile'][z]['pos']} / 8" for z in ("tz0", "tz1", "tz2")),
                     f"{pp(v['d_whole_min'])} ~ {pp(v['d_whole_max'])}", f"{v['lines_range_excludes_zero']} / 4", f"{pp(v['mde_min'])} ~ {pp(v['mde_max'])}",
                     v["verdict"], v["strength"]])
    md.append(table(["대비", "전체 풀: 양(+)인 칸(줄 × 구간)", "3등분 안: 양(+)인 칸", "3등분별", "전체 기간 차이(4줄)", "범위가 0을 벗어난 줄", "잡아낼 수 있는 최소 차이",
                     "판정", "증거의 세기"], rows))

    # ------------------------------------------------------------------ Q1a 묶음 계좌
    sl = pd.read_csv(EXP / "premise_q1a_sleeves.csv")
    sc = pd.read_csv(EXP / "premise_q1a_contrasts.csv")
    md.append("## Q1(a) 묶음 계좌(전액 투자·동일가중·손절 없음·비용 0) — 수준\n")
    for pool, title in (("gated", "풀(유동성 하한 + ATR% ≤ 8)"), ("ungated", "ATR 게이트 없이(유동성 하한만)")):
        rows = []
        for u in ["IDX", "UALL", "U50", "U30", "U10", "U0", "NC"]:
            r = [f"`{u}` {UL[u]}"]
            for line in PL.LINES:
                x = sl[(sl["pool"] == pool) & (sl["line"] == line) & (sl["universe"] == u)].iloc[0]
                r.append(f"{p(x.cagr)} / {p(x.mdd, 0, False)}")
            x = sl[(sl["pool"] == pool) & (sl["universe"] == u)]
            r.append(f"{p(np.expm1(x['ann_front'].mean()))} / {p(np.expm1(x['ann_back'].mean()))}")
            rows.append(r)
        md.append(f"**{title}** — 연 수익 / 최대 낙폭\n")
        md.append(table(["모집단"] + [LN[x] for x in PL.LINES] + ["앞 / 뒤 구간(네 줄 평균)"], rows))
    md.append("## Q1(a) 묶음 계좌 — 대비(연 로그수익 차이 %p, 풀)\n")
    rows = []
    pairs = [("UALL", "IDX"), ("U50", "IDX"), ("NC", "IDX"), ("U50", "UALL"), ("U30", "UALL"), ("U10", "UALL"), ("U0", "UALL"), ("NC", "UALL"),
             ("U30", "U50"), ("U10", "U50"), ("U0", "U50"), ("NC", "U50")]
    for a, b in pairs:
        x = sc[(sc["pool"] == "gated") & (sc["a"] == a) & (sc["b"] == b)]
        m = x[x["line"] == "me"].iloc[0]
        cells = list(x["d_front"]) + list(x["d_back"])
        rows.append([f"`{a}` − `{b}`", f"{pp(m.d)} {rng(m.d_lo, m.d_hi)}", sign_cells(list(x["d"])), f"{pp(x['d'].min())} ~ {pp(x['d'].max())}",
                     f"{pp(x['d_front'].mean())} / {pp(x['d_back'].mean())}", sign_cells(cells), int(((x["d_lo"] > 0) | (x["d_hi"] < 0)).sum()),
                     f"{pp(m.d_mdd)} {rng(m.d_mdd_lo, m.d_mdd_hi)}"])
    md.append(table(["대비", "월말 줄 [범위]", "네 줄의 부호", "네 줄 최소 ~ 최대", "앞 / 뒤(네 줄 평균)", "줄 × 구간(8칸)", "범위가 0을 벗어난 줄", "낙폭 차이(월말) [범위]"], rows))

    # ------------------------------------------------------------------ 코호트 전향수익
    co = pd.read_csv(EXP / "premise_q1a_cohorts.csv")
    md.append("## Q1(a) 보조 — 신호일 종가에서 250거래일 뒤 종가까지(동일가중, 신호일 평균)\n")
    for pool, title in (("gated", "풀"), ("panel", "ATR 게이트 없이(패널 전체)")):
        rows = []
        for sl_name in ("전체", "앞", "뒤"):
            for line in PL.LINES:
                x = co[(co["pool"] == pool) & (co["h"] == 250) & (co["slice"] == sl_name) & (co["line"] == line)]
                lv = x[x["kind"] == "level"].set_index("item")
                ct = x[x["kind"] == "contrast"].set_index("item")
                r = [sl_name, LN[line], int(lv.loc["U50", "n"])] + [p(lv.loc[u, "mean"]) for u in ("IDX", "UALL", "U50", "U30", "U10", "U0", "NC")]
                for it in ("NC − U50", "U30 − U50", "U50 − UALL", "UALL − IDX"):
                    c = ct.loc[it]
                    r.append(f"{pp(c['mean'])} {rng(c['lo'], c['hi'])} ({p(c['share_pos'], 0, False)})")
                rows.append(r)
        md.append(f"**{title}**\n")
        md.append(table(["구간", "줄", "신호일 수", "지수", "전 종목", "`U50`", "`U30`", "`U10`", "`U0`", "`NC`", "`NC` − `U50` [범위] (앞선 신호일)",
                         "`U30` − `U50`", "`U50` − 전 종목", "전 종목 − 지수"], rows, 2))
    md.append("**거래대금 3등분 안에서: `NC` − `U50`, `U30` − `U50` (250거래일, 풀, 네 줄)**\n")
    rows = []
    for zc in ("tz", "mz"):
        for z in range(3):
            for sl_name in ("전체", "앞", "뒤"):
                r = [TZ[f"{zc}{z}"], sl_name]
                for it in ("NC − U50", "U30 − U50"):
                    x = co[(co["pool"] == f"{zc}{z}") & (co["h"] == 250) & (co["slice"] == sl_name) & (co["item"] == it)]
                    m = x[x["line"] == "me"].iloc[0]
                    r += [f"{pp(m['mean'])} {rng(m['lo'], m['hi'])}", sign_cells(list(x["mean"])), f"{pp(x['mean'].min())} ~ {pp(x['mean'].max())}"]
                rows.append(r)
    md.append(table(["구간", "기간", "`NC` − `U50` 월말 [범위]", "네 줄 부호", "최소 ~ 최대", "`U30` − `U50` 월말 [범위]", "네 줄 부호", "최소 ~ 최대"], rows, 2))

    # ------------------------------------------------------------------ Q4
    st = pd.read_csv(EXP / "premise_q4_stops.csv")
    sq = pd.read_csv(EXP / "premise_q4_contrasts.csv")
    md.append("## Q4 모집단별 손절(풀의 모든 포지션을 하나씩 재생, 창이 끝난 신호일, 네 줄을 합쳐 달 단위)\n")
    names = [("stop250", "250거래일 안 손절", "pct"), ("rw_stop", "추세 없는 무작위 주가라면", "pct"), ("stop_minus_rw", "실제 − 무작위 [범위]", "pp"),
             ("op_R", "평균 R(손절 둠) [범위]", "R"), ("hold_R", "평균 R(손절 없음) [범위]", "R"), ("R_cost_of_stop", "손절 없음 − 둠(R)", "R1"),
             ("loss_R", "손절 1회 손실(R)", "R1"), ("ret_stop", "평균 수익(손절 둠)", "pct"), ("ret_hold", "평균 수익(손절 없음)", "pct"),
             ("winner", "+30% 승자 비율", "pct"), ("atr_pct", "ATR%", "raw")]
    for per in ("전체", "앞", "뒤"):
        rows = []
        for u in ["U50", "U30", "U10", "U0", "NC", "UALL"]:
            x = st[(st["line"] == "all") & (st["period"] == per) & (st["universe"] == u)].set_index("stat")
            r = [f"`{u}`", int(x.loc["stop250", "positions"])]
            for key, _lab, kind in names:
                v = x.loc[key]
                if kind == "pct":
                    r.append(p(v["mean"], 1, key.startswith("ret")))
                elif kind == "pp":
                    r.append(f"{pp(v['mean'])} {rng(v['lo'], v['hi'])}")
                elif kind == "R":
                    r.append(f"{num(v['mean'])} [{num(v['lo'])} ~ {num(v['hi'])}]")
                elif kind == "R1":
                    r.append(num(v["mean"]))
                else:
                    r.append(f"{v['mean']:.2f}")
            rows.append(r)
        md.append(f"**{per}**\n")
        md.append(table(["모집단", "포지션 수"] + [n[1] for n in names], rows))
    md.append("**손절된 뒤(손절된 포지션만)**\n")
    rows = []
    for per in ("전체", "앞", "뒤"):
        for u in ["U50", "U30", "U10", "U0", "NC", "UALL"]:
            x = st[(st["line"] == "all") & (st["period"] == per) & (st["universe"] == u)].set_index("stat")
            rows.append([per, f"`{u}`"] + [f"{pp(x.loc[k, 'mean'])} {rng(x.loc[k, 'lo'], x.loc[k, 'hi'])}" for k in ("post20_xs", "post60_xs", "post120_xs", "post250_xs")]
                        + [p(x.loc["post250", "mean"]), p(x.loc["back_entry", "mean"], 0, False), p(x.loc["rw_back_entry", "mean"], 0, False),
                           f"{pp(x.loc['back_minus_rw', 'mean'])} {rng(x.loc['back_minus_rw', 'lo'], x.loc['back_minus_rw', 'hi'])}"])
    md.append(table(["기간", "모집단", "지수 대비 20거래일 [범위]", "60거래일", "120거래일", "250거래일", "250거래일 수익", "종가가 진입가 위로", "무작위 주가라면",
                     "차이 [범위]"], rows, 2))
    md.append("**`U50`과의 차이(달 단위, 네 줄 합침 / 줄마다의 부호)**\n")
    rows = []
    for stn, lab, unit in (("stop250", "250거래일 안 손절", "pp"), ("op_R", "평균 R(손절 둠)", "R"), ("hold_R", "평균 R(손절 없음)", "R"),
                           ("stop_minus_rw", "손절 비율 − 무작위 기준선", "pp")):
        for u in ["U30", "U10", "U0", "NC"]:
            r = [lab, f"`{u}` − `U50`"]
            for per in ("전체", "앞", "뒤"):
                x = sq[(sq["line"] == "all") & (sq["period"] == per) & (sq["a"] == u) & (sq["stat"] == stn)].iloc[0]
                r.append(f"{pp(x['mean'])} {rng(x['lo'], x['hi'])}" if unit == "pp" else f"{num(x['mean'])} [{num(x['lo'])} ~ {num(x['hi'])}]")
            y = sq[(sq["line"] != "all") & (sq["period"].isin(["앞", "뒤"])) & (sq["a"] == u) & (sq["stat"] == stn)]
            r.append(sign_cells(list(y["mean"])))
            x = sq[(sq["line"] == "all") & (sq["period"] == "전체") & (sq["a"] == u) & (sq["stat"] == stn)].iloc[0]
            r.append(p(x["share_pos"], 0, False))
            rows.append(r)
    md.append(table(["통계", "대비", "전체 [범위]", "앞", "뒤", "줄 × 구간(8칸)", "양(+)인 달"], rows, 2))
    rd = pd.read_csv(EXP / "premise_q4_rdist.csv")
    rows = []
    for u in ["U50", "U30", "U10", "U0", "NC", "UALL"]:
        for kind, lab in (("op_R", "손절 둠"), ("hold_R", "손절 없음")):
            x = rd[(rd["universe"] == u) & (rd["period"] == "전체") & (rd["kind"] == kind)].iloc[0]
            rows.append([f"`{u}`", lab, int(x.n), num(x["mean"]), num(x["median"]), num(x["sd"], 2, False), p(x["share_pos"], 0, False), num(x["p05"]), num(x["p95"]),
                         num(x["top10_mean"]), num(x["rest90_mean"])])
    md.append("**R의 분포(포지션을 모은 것, 네 줄)**\n")
    md.append(table(["모집단", "", "포지션", "평균", "중앙", "표준편차", "이긴 비율", "5%", "95%", "상위 10% 평균", "나머지 90% 평균"], rows, 2))

    # ------------------------------------------------------------------ Q2-lite
    qa = pd.read_csv(EXP / "premise_q2_accounts.csv")
    qi = pd.read_csv(EXP / "premise_q2_ic.csv")
    qp = pd.read_csv(EXP / "premise_q2_pools.csv")
    md.append("## Q2-lite 졸업 종목(재무가 있는 부분집합)\n")
    rows = []
    for s in ["G", "G30", "G0", "C50", "G_fresh", "G30_fresh", "G0_fresh", "C50_fresh"]:
        x = qp[qp["set"] == s]
        rows.append([f"`{s}`", f"{x['pool_mean'].mean():.0f}", int(x["pool_min"].min()), f"{x['small_dates'].sum()} / {x['dates'].sum()}", int(x["tickers"].max()),
                     p(x["stale1_share"].mean(), 0, False), p(x["delisted_share"].mean(), 1, False)])
    md.append(table(["집합", "풀(신호일 평균)", "최소", "45종목 미만인 신호일", "종목 수(줄 최대)", "한 해 묵은 재무의 비중", "나중에 상폐된 종목"], rows))
    md.append("**순위상관(신호일마다, 풀 20종목 이상, 네 줄을 합쳐 달 단위)**\n")
    rows = []
    for s in ["G", "G30", "G0", "C50", "G_fresh", "C50_fresh"]:
        for sc_, lab in (("c_L", "L"), ("c_Lx", "Lx(drawdown 항 제외)")):
            r = [f"`{s}`", lab]
            for tg in ("hold250", "op_R", "stop250"):
                for per in ("전체", "앞", "뒤"):
                    x = qi[(qi["line"] == "all") & (qi["period"] == per) & (qi["set"] == s) & (qi["score"] == sc_) & (qi["target"] == tg)]
                    if x.empty:
                        r.append("—")
                        continue
                    x = x.iloc[0]
                    r.append(f"{num(x['mean'], 3)} [{num(x['lo'], 3)} ~ {num(x['hi'], 3)}] (달 {int(x['n'])})" if per == "전체" else num(x["mean"], 3))
            rows.append(r)
    md.append(table(["집합", "점수", "손절 없는 250일 수익: 전체 [범위]", "앞", "뒤", "운영 출구 R: 전체 [범위]", "앞", "뒤", "손절 여부: 전체 [범위]", "앞", "뒤"], rows, 2))
    md.append("**순위 계좌(L 상위 15)와 같은 풀의 무작위 계좌**\n")
    rows = []
    for s in ["G", "G30", "G0", "C50", "G_fresh", "G30_fresh", "C50_fresh"]:
        for line in PL.LINES:
            x = qa[(qa["set"] == s) & (qa["line"] == line)]
            if x.empty:
                continue
            x = x.iloc[0]
            rows.append([f"`{s}`", LN[line], p(x.ranked_cagr), p(x.ranked_mdd, 0, False), int(x.n_pos), p(x.stop_share, 0, False), p(x.invested, 0, False),
                         f"{p(np.expm1(x.rand_mean))} ({p(np.expm1(x.rand_p05))} ~ {p(np.expm1(x.rand_p95))})", p(x.place, 0, False),
                         f"{pp(x.d_rand)} {rng(x.d_rand_lo, x.d_rand_hi)}", f"{pp(x.d_rand_front)} / {pp(x.d_rand_back)}", f"{x.top_mean:.1f}"])
    md.append(table(["집합", "줄", "순위 계좌 연 수익", "낙폭", "포지션", "손절 비율", "투자 비중", "무작위 평균(5 ~ 95%)", "자리", "순위 − 무작위 평균 [범위]", "앞 / 뒤",
                     "상위 목록 평균 개수"], rows, 2))
    rows = []
    for s in sorted(x for x in qa["set"].unique() if " − " in x):
        x = qa[qa["set"] == s]
        rows.append([s, sign_cells(list(x["d_rand"])), " · ".join(f"{LN[l_]} {pp(v)} {rng(lo, hi)}" for l_, v, lo, hi in zip(x["line"], x["d_rand"], x["d_rand_lo"], x["d_rand_hi"])),
                     sign_cells(list(x["d_rand_front"]) + list(x["d_rand_back"]))])
    md.append("**순위 계좌끼리의 차이(연 로그수익, %p)**\n")
    md.append(table(["대비", "네 줄의 부호", "줄마다 [범위]", "줄 × 구간(8칸)"], rows))

    # ------------------------------------------------------------------ 선택 효과
    se = pd.read_csv(EXP / "premise_select.csv")
    md.append("## 선택 효과(측정 — 판정에 쓰지 않는다)\n")
    rows = []
    for _, x in se[se["period"] == "전체"].iterrows():
        unit = "R" if "R" in x["target"] else "pct"
        f_ = (lambda v: num(v)) if unit == "R" else (lambda v: p(v))
        d_ = f"{num(x['mean'])} [{num(x['lo'])} ~ {num(x['hi'])}]" if unit == "R" else f"{pp(x['mean'])} {rng(x['lo'], x['hi'])}"
        rows.append([x["compare"], f"`{x['universe']}`", x["target"], f_(x["a_mean"]), f_(x["b_mean"]), d_, p(x["share_pos"], 0, False), f"{x['a_names_per_date']:.0f}"])
    md.append(table(["비교(앞 − 뒤)", "모집단", "목표", "앞 묶음", "뒤 묶음", "차이 [범위]", "앞 묶음이 높은 달", "앞 묶음 종목 수(신호일 평균)"], rows, 3))

    # ------------------------------------------------------------------ 탐색
    ex = pd.read_csv(EXP / "premise_explore_rankings.csv")
    md.append("## 탐색 — 가격만의 순위 상위 15 계좌(64개). 확정 분석이 아니다\n")
    rows = []
    RL = {"mom_12_1": "12-1 모멘텀", "low_atr": "낮은 ATR%", "hi52": "52주 고가 근접", "ret_6m": "6개월 수익"}
    for u in ("U50", "U30", "NC", "UALL"):
        for rk in RL:
            x = ex[(ex["universe"] == u) & (ex["ranking"] == rk)].set_index("line")
            rows.append([f"`{u}`", RL[rk]] + [f"{p(x.loc[l_, 'cagr'])} (자리 {p(x.loc[l_, 'place'], 0, False)})" for l_ in PL.LINES]
                        + [sign_cells(list(x["d"])), f"{pp(x['d'].min())} ~ {pp(x['d'].max())}", sign_cells(list(x["ann_front"] - x["rand_front"]) + list(x["ann_back"] - x["rand_back"])),
                           f"{p(x['mdd'].mean(), 0, False)} / {p(x['rand_mdd'].mean(), 0, False)}", p(x["stop_share"].mean(), 0, False)])
    md.append(table(["모집단", "순위"] + [f"{LN[x]}: 연 수익(무작위 속 자리)" for x in PL.LINES] + ["순위 − 무작위(4줄)", "최소 ~ 최대", "줄 × 구간(8칸)", "낙폭: 순위 / 무작위", "손절 비율"], rows, 2))

    (EXP / "premise_tables.md").write_text("\n".join(md), encoding="utf-8")
    (EXP / "premise_verdict.json").write_text(json.dumps(verdict, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({u: {k: v for k, v in d.items() if k != "by_tercile"} for u, d in verdict.items()}, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
