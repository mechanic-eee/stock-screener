#!/usr/bin/env python3
"""struct_tables.py — struct_agg.py·struct_positions.py 가 쓴 표(exports/struct_*.csv, json)를 결과 문서용 마크다운 표로 찍는다.
계산은 하지 않는다.

  python backtest/struct_tables.py > exports/exit_ohlc_cache/struct/tables.md
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

import struct_designs as SD  # noqa: E402

EXP = Path(__file__).resolve().parent.parent / "exports"
MK = {"KR": "한국", "US": "미국"}


def nan(x) -> bool:
    return x is None or (isinstance(x, float) and not np.isfinite(x))


def p(x, sign=True, d=1):
    if nan(x):
        return "—"
    return f"{x * 100:+.{d}f}%" if sign else f"{x * 100:.{d}f}%"


def pp(x, d=1):
    return "—" if nan(x) else f"{x * 100:+.{d}f}%p"


def rng(lo, hi, d=1):
    return "—" if nan(lo) or nan(hi) else f"{lo * 100:+.{d}f} ~ {hi * 100:+.{d}f}"


def sh(x):
    return "—" if nan(x) else f"{x * 100:.0f}%"


def f2(x, d=2, sign=False):
    return "—" if nan(x) else (f"{x:+.{d}f}" if sign else f"{x:.{d}f}")


def table(head: list[str], rows: list[list[str]], right_from: int = 1) -> str:
    out = ["| " + " | ".join(head) + " |", "|" + "|".join(["---"] * right_from + ["---:"] * (len(head) - right_from)) + "|"]
    out += ["| " + " | ".join(str(c) for c in r) + " |" for r in rows]
    return "\n".join(out)


def main() -> int:
    lev = pd.read_csv(EXP / "struct_levels.csv")
    rnd = pd.read_csv(EXP / "struct_random.csv")
    con = pd.read_csv(EXP / "struct_contrasts.csv")
    ver = json.loads((EXP / "struct_verdicts.json").read_text(encoding="utf-8"))
    designs = SD.all_designs()
    names = [n for n in designs if ((lev["design"] == n).any())]
    fams = []
    for n in names:
        if designs[n].family not in fams:
            fams.append(designs[n].family)
    L = {mk: lev[lev["market"] == mk].set_index("design") for mk in MK}
    Rn = {(mk, s): rnd[(rnd["market"] == mk) & (rnd["sampler"] == s)].set_index("design") for mk in MK for s in ("iid", "sticky")}

    def C(mk, kind):
        return con[(con["market"] == mk) & (con["kind"] == kind)].set_index("design")

    def code(n):
        return f"`{n}`"

    def vtext(n, kind="vs_b0"):
        for k, v in ver.items():
            a, b, _ = k.split("|")
            if a == n and b == kind:
                return v["verdict"] + (" · 낙폭을 줄인다" if v["dd_reduce"] else "") + (" · 낙폭을 키운다" if v["dd_increase"] else "")
        return "—"

    # ---------------- 수준
    print("\n## 표 A. 수준 — 순위 계좌\n")
    for mk in MK:
        idx = L[mk].loc["INDEX"]
        print(f"\n**{MK[mk]}** (지수 보유: 연 {p(idx['cagr'])}, 최대 낙폭 {p(-idx['mdd'])}, 수익÷낙폭 {f2(idx['calmar'])})\n")
        rows = []
        for n in names:
            r = L[mk].loc[n]
            rows.append([code(n), designs[n].label, p(r["cagr"]), rng(r["ann_log_lo"], r["ann_log_hi"]), p(-r["mdd"]), f2(r["calmar"], 2, True),
                         p(r["invested_mean"], False, 0), f"{int(r['n_pos'])}", sh(r["stop_share"]), p(r["cost_per_year"], False, 2),
                         pp(r["gap_index"]), pp(r["gap_matched"]), sh(r["pctile_iid"]),
                         f"{p(np.expm1(r['front_ann_log']))} / {p(np.expm1(r['back_ann_log']))}",
                         f"{p(-r['front_mdd'])} / {p(-r['back_mdd'])}"])
        print(table(["설계", "내용", "연 수익", "연 로그수익의 95% 범위", "최대 낙폭", "수익÷낙폭", "투자 비중", "포지션 수", "손절로 끝난 비율",
                     "비용(연)", "지수와의 차이", "지수 노출을 맞춘 차이", "무작위 1,000개 안에서의 자리", "연 수익: 앞 / 뒤 구간",
                     "최대 낙폭: 앞 / 뒤 구간"], rows, right_from=2))

    print("\n## 표 B. 수준 — 무작위 계좌 1,000개(달마다 새로 뽑기)\n")
    for mk in MK:
        print(f"\n**{MK[mk]}**\n")
        rows = []
        for n in names:
            r = Rn[(mk, "iid")].loc[n]
            rows.append([code(n), p(r["cagr_p05"]), p(r["cagr_p50"]), p(r["cagr_p95"]), p(np.expm1(r["ann_front_mean"])),
                         p(np.expm1(r["ann_back_mean"])), p(-r["mdd_p50"]), f"{p(-r['mdd_p95'])} ~ {p(-r['mdd_p05'])}", f2(r["calmar_p50"], 2, True),
                         p(r["invested_mean"], False, 0), f"{r['n_pos_mean']:.0f}", sh(r["stop_share_mean"]), pp(r["gap_index_mean"]),
                         pp(r["gap_matched_mean"])])
        print(table(["설계", "연 수익 5%", "중앙", "95%", "앞 구간(평균)", "뒤 구간(평균)", "최대 낙폭 중앙", "낙폭 90% 범위", "수익÷낙폭 중앙",
                     "투자 비중", "포지션 수", "손절 비율", "지수와의 차이(평균)", "지수 노출을 맞춘 차이(평균)"], rows))

    # ---------------- 차이
    for smp, pre, title in (("iid", "rand", "달마다 새로 뽑는 무작위 계좌 1,000개"), ("sticky", "st", "지속형 무작위 계좌 1,000개")):
        print(f"\n## 표 C-{smp}. `B0` 대비 차이 — {title}\n")
        for mk in MK:
            print(f"\n**{MK[mk]}**\n")
            c = C(mk, "vs_b0")
            rows = []
            for n in names:
                if n == "B0":
                    continue
                r = c.loc[n]
                rows.append([code(n), f"{pp(r[f'{pre}_d_ret_mean'])} ({sh(r[f'{pre}_share_pos'])})",
                             f"{pp(r[f'{pre}_front_mean'])} ({sh(r[f'{pre}_front_share'])})",
                             f"{pp(r[f'{pre}_back_mean'])} ({sh(r[f'{pre}_back_share'])})",
                             f"{pp(r[f'{pre}mean_d_ret'])} [{rng(r[f'{pre}mean_d_ret_lo'], r[f'{pre}mean_d_ret_hi'])}]", pp(r[f"{pre}mean_mde"]),
                             f"{pp(r[f'{pre}_d_mdd_mean'])} ({sh(r[f'{pre}_share_deeper'])})", pp(r[f"{pre}_d_matched_mean"]),
                             pp(r[f"{pre}_d_invested"], 0)])
            print(table(["설계", "연 수익 차이: 시드 평균(앞선 시드)", "앞 구간", "뒤 구간", "시드 평균 곡선의 차이 [95% 범위]", "그 최소 검출 차이",
                         "최대 낙폭 차이: 평균(더 깊어진 시드)", "지수 노출을 맞춘 차이의 변화", "투자 비중 변화"], rows))

    print("\n## 표 D. `B0` 대비 차이 — 순위 계좌\n")
    for mk in MK:
        print(f"\n**{MK[mk]}**\n")
        c = C(mk, "vs_b0")
        rows = []
        for n in names:
            if n == "B0":
                continue
            r = c.loc[n]
            rows.append([code(n), f"{pp(r['d_ret'])} [{rng(r['d_ret_lo'], r['d_ret_hi'])}]", pp(r["mde"]),
                         f"{pp(r['front_d_ret'])} / {pp(r['back_d_ret'])}", f"{pp(r['d_mdd'])} [{rng(r['d_mdd_lo'], r['d_mdd_hi'])}]",
                         f"{pp(r['front_d_mdd'])} / {pp(r['back_d_mdd'])}", f"{int(r['years_pos'])}/{int(r['years_n'])}", pp(r["d_gap_matched"])])
        print(table(["설계", "연 수익 차이 [95% 범위]", "최소 검출 차이", "앞 / 뒤 구간", "최대 낙폭 차이 [95% 범위] (+ = 더 깊다)",
                     "낙폭 차이: 앞 / 뒤", "앞선 해", "지수 노출을 맞춘 차이의 변화"], rows))

    # ---------------- 등급
    print("\n## 표 E. 등급(사전 등록 §6)\n")
    rows = []
    for n in names:
        if n == "B0":
            continue
        for k, v in ver.items():
            a, kind, base = k.split("|")
            if a != n:
                continue
            h = v["help"]
            marks = " ".join(("○" if h[x] else "×") for x in ("R1", "R2_strong", "R2_weak", "R3_strong", "R3_weak", "R4", "R5_strong", "R5_weak", "R6", "R7"))
            hh = v["hurt"]
            hm = " ".join(("○" if hh[x] else "×") for x in ("H1", "H2_strong", "H2_weak", "H3_strong", "H3_weak", "H4", "H5_strong", "H5_weak"))
            rows.append([code(n), designs[n].family, f"`{base}`", "지속형" if v["sampler"] == "sticky" else "달마다", marks, hm,
                         "○" if v["dd_reduce"] else "×", "○" if v["dd_increase"] else "×", v["verdict"]])
    print(table(["설계", "가족", "기준", "무작위", "도움 조건 R1 R2강 R2약 R3강 R3약 R4 R5강 R5약 R6 R7", "해로움 조건 H1 H2강 H2약 H3강 H3약 H4 H5강 H5약",
                 "낙폭을 줄인다", "낙폭을 키운다", "기계 판정"], rows, right_from=9))

    # ---------------- 기준이 B0 가 아닌 대비(레짐 교차, 지수 대비)
    for kind, title in (("vs_base", "자기 기준 대비(레짐 교차 확인 등)"), ("vs_index", "지수 보유 대비")):
        any_ = False
        for mk in MK:
            c = con[(con["market"] == mk) & (con["kind"] == kind)]
            if not len(c):
                continue
            if not any_:
                print(f"\n## 표 F-{kind}. {title}\n")
                any_ = True
            print(f"\n**{MK[mk]}**\n")
            rows = []
            for r in c.itertuples():
                rows.append([code(r.design), f"`{r.base}`", f"{pp(r.d_ret)} [{rng(r.d_ret_lo, r.d_ret_hi)}]", pp(r.mde),
                             f"{pp(r.front_d_ret)} / {pp(r.back_d_ret)}", f"{pp(r.d_mdd)} [{rng(r.d_mdd_lo, r.d_mdd_hi)}]",
                             f"{pp(r.rand_d_ret_mean)} ({sh(r.rand_share_pos)})", f"{pp(r.rand_front_mean)} / {pp(r.rand_back_mean)}",
                             f"{pp(r.randmean_d_ret)} [{rng(r.randmean_d_ret_lo, r.randmean_d_ret_hi)}]",
                             f"{pp(r.rand_d_mdd_mean)} ({sh(r.rand_share_deeper)})", f"{pp(r.st_d_ret_mean)} ({sh(r.st_share_pos)})",
                             vtext(r.design, kind) if kind == "vs_base" else "—"])
            print(table(["설계", "기준", "순위 계좌: 연 수익 차이 [95%]", "최소 검출 차이", "앞 / 뒤", "순위 계좌: 낙폭 차이 [95%]",
                         "무작위: 차이 평균(앞선 시드)", "무작위: 앞 / 뒤", "시드 평균 곡선 차이 [95%]", "무작위: 낙폭 차이(더 깊은 시드)",
                         "지속형: 차이 평균(앞선 시드)", "기계 판정"], rows, right_from=2))

    # ---------------- 무엇이 매수를 멈췄나
    print("\n## 표 G. 진입 날짜마다 무엇이 매수를 멈췄나 — 순위 계좌\n")
    for mk in MK:
        print(f"\n**{MK[mk]}**\n")
        rows = []
        for n in names:
            r = L[mk].loc[n]
            rows.append([code(n), int(r["months_bought"]), int(r["end_regime"]), int(r["end_heat"]), int(r["nobuy_heat"]), int(r["end_full"]),
                         f2(r["heat_mean_when_holding"], 1) + "%", int(r["reentries"]), int(r["reentry_blocked"]),
                         f"{int(r['exit_stop'])} / {int(r['exit_time'])} / {int(r['exit_tstop'])} / {int(r['exit_rank'])} / {int(r['exit_delist'])} / {int(r['still_open'])}",
                         int(r["n_part"]), f2(r["hold_sessions"], 0), f2(r["mean_r_mult"], 2, True)])
        print(table(["설계", "하나라도 산 날짜", "레짐이 막음", "히트가 멈춤", "그중 하나도 못 삼", "자리가 다 참", "보유 중 히트 평균",
                     "같은 종목을 다시 산 횟수", "재진입 금지로 건너뛴 횟수", "끝난 사유: 손절 / 만기 / 시간 손절 / 순위 / 상폐 / 보유 중",
                     "절반 익절 체결", "평균 보유(거래일)", "포지션 평균 R배수"], rows))

    # ---------------- 포지션 단위
    pl = EXP / "struct_positions_levels.csv"
    if pl.exists():
        PL = pd.read_csv(pl)
        PC = pd.read_csv(EXP / "struct_positions_contrasts.csv")
        PR = pd.read_csv(EXP / "struct_positions_reentry.csv")
        PB = pd.read_csv(EXP / "struct_positions_bridge.csv")
        print("\n## 표 H. 포지션 단위(계좌 한도 없음) — 매달 말 순위 상위 15 전부\n")
        for mk in MK:
            for subset, st in (("all", "전부"), ("complete", "창이 끝난 것만")):
                a = PL[(PL["market"] == mk) & (PL["subset"] == subset)].set_index("spec")
                c = PC[(PC["market"] == mk) & (PC["subset"] == subset)].set_index("spec")
                if not len(a):
                    continue
                print(f"\n**{MK[mk]} — {st}** (날짜 {int(a.loc['S25', 'n_dates'])}개, 포지션 {int(a.loc['S25', 'n_pos'])}개)\n")
                rows = []
                for n in SD.POSITION_SPECS:
                    r = a.loc[n]
                    base = [code(n), f2(r["r_mean"], 2, True) + "R", f2(r["r_median"], 2, True) + "R", f2(r["r_p05"], 2, True) + "R",
                            p(r["ret_mean"]), p(r["ret_p05"]), sh(r["win"]), sh(r["stop_share"]), f2(r["slot_mean"], 0),
                            f2(r["slot_eff"], 2, True) + "R"]
                    if n in c.index:
                        q = c.loc[n]
                        base += [f"{f2(q['d_r'], 2, True)}R [{f2(q['d_r_lo'], 2, True)} ~ {f2(q['d_r_hi'], 2, True)}]", f2(q["d_r_t"], 1, True),
                                 f"{f2(q['d_r_front'], 2, True)} / {f2(q['d_r_back'], 2, True)}",
                                 f"{pp(q['d_ret'])} [{rng(q['d_ret_lo'], q['d_ret_hi'])}]",
                                 f"{f2(q['d_slot_eff'], 2, True)}R [{f2(q['d_slot_eff_lo'], 2, True)} ~ {f2(q['d_slot_eff_hi'], 2, True)}]",
                                 f"{int(q['d_r_pos_dates'])}/{int(q['n_dates'])}"]
                    else:
                        base += ["기준", "", "", "", "", ""]
                    rows.append(base)
                print(table(["규칙", "R배수 평균(날짜 평균)", "중앙", "하위 5%", "수익률 평균", "수익률 하위 5%", "이긴 비율", "손절로 끝난 비율",
                             "자리 일수 평균", "자리 효율(한 자리·1년)", "`S25` 대비 R배수 차이 [95% 범위]", "t", "앞 / 뒤 구간",
                             "`S25` 대비 수익률 차이 [95%]", "자리 효율 차이 [95%]", "양(+)인 날짜"], rows))
        print("\n## 표 I. 재진입 — 최근에 손절된 종목을 다시 사면\n")
        rows = []
        for r in PR.itertuples():
            rows.append([MK[r.market], "순위 상위 15" if r.universe == "top15" else "후보 풀 전체(탐색)", f"{r.window}거래일", r.n_reentry, r.n_other,
                         f2(r.r_reentry, 2, True) + "R", f2(r.r_other, 2, True) + "R",
                         f"{f2(r.d_r_date_neutral, 2, True)}R [{f2(r.d_r_lo, 2, True)} ~ {f2(r.d_r_hi, 2, True)}]",
                         f"{r.dates_reentry_worse}/{r.n_dates_both}", f"{f2(r.d_r_front, 2, True)} / {f2(r.d_r_back, 2, True)}",
                         f"{sh(r.stop_share_reentry)} / {sh(r.stop_share_other)}"])
        print(table(["시장", "대상", "창", "재진입 포지션", "그 밖", "재진입의 평균 R배수", "그 밖의 평균", "같은 날짜 안에서의 차이 [95% 범위]",
                     "재진입이 더 나빴던 날짜", "앞 / 뒤 구간", "손절로 끝난 비율: 재진입 / 그 밖"], rows, right_from=3))
        print("\n## 표 J. 12-29 실험과의 대조(분기말, 그 실험의 기간, 한 번에 전량 매수·비용 없음)\n")
        rows = []
        for r in PB.itertuples():
            rows.append([MK[r.market], f"`{r.contrast}`", r.n_dates, r.n_pos, p(r.base_mean), p(r.variant_mean),
                         f"{pp(r.d_mean)} [{rng(r.d_lo, r.d_hi)}]", f"{r.pos_dates}/{r.n_dates}", sh(r.base_stop_within_250)])
        print(table(["시장", "대비", "날짜", "포지션", "`S25` 평균", "변형 평균", "차이 [95% 범위]", "양(+)인 날짜", "`S25` 손절 발동률"], rows, right_from=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
