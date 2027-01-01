#!/usr/bin/env python3
"""entry_tables.py — 진입 조건 검증(2027-01-01)의 결과 표를 마크다운으로 찍는다(보고서에 붙여 넣는 표). 계산은 하지 않는다.

  python backtest/entry_tables.py > <파일>

읽는 파일: exports/entry_hypo_{stats,levels,verdict,datelevel}.csv · entry_rules_{account,positions}.csv(+ _explore) ·
           entry_premise_{summary,years}.csv · entry_explore_*.csv · entry_targets_summary.csv
"""
from __future__ import annotations

import numpy as np
import pandas as pd

import entry_lib as E

EXP = E.EXP
HNAME = {"H1": "H1 200일선 위", "H2": "H2 50일선 위", "H3": "H3 6개월 수익", "H4": "H4 12-1 모멘텀", "H5": "H5 떨어지는 칼", "H6": "H6 저점 뒤 기간",
         "H7": "H7 낙폭 깊이", "H8": "H8 가치", "H9": "H9 퀄리티×레짐", "H10": "H10 거래대금", "H11": "H11 ATR%", "H12": "H12 1개월 수익",
         "T1": "T1 지수 200일선", "T2": "T2 회복 폭"}
ORDER = ["H1", "H2", "H3", "H4", "H5", "H6", "H7", "H8", "H9", "H10", "H11", "H12", "T1", "T2"]
SIGN = {1: "+", -1: "−", 0: "양측"}
MK = {"KR": "한국", "US": "미국"}
SMP = {"disc": "발견", "hold": "보류", "all": "전체", "hold_fresh": "보류(새 출발)"}


def f(x, d=3, plus=True) -> str:
    if x is None or not np.isfinite(x):
        return "—"
    return f"{x:+.{d}f}" if plus else f"{x:.{d}f}"


def pct(x, d=1, plus=True) -> str:
    if x is None or not np.isfinite(x):
        return "—"
    return f"{x * 100:+.{d}f}%" if plus else f"{x * 100:.{d}f}%"


def ci(lo, hi, d=3, p=False) -> str:
    if not (np.isfinite(lo) and np.isfinite(hi)):
        return "—"
    return f"{pct(lo, 1)} ~ {pct(hi, 1)}" if p else f"{lo:+.{d}f} ~ {hi:+.{d}f}"


def table(head: list[str], rows: list[list[str]]) -> None:
    print("| " + " | ".join(head) + " |")
    print("|" + "|".join(["---"] + ["---:"] * (len(head) - 1)) + "|")
    for r in rows:
        print("| " + " | ".join(r) + " |")
    print()


def hypotheses() -> None:
    v = pd.read_csv(EXP / "entry_hypo_verdict.csv")
    st = pd.read_csv(EXP / "entry_hypo_stats.csv")
    for mk in E.MKS:
        print(f"### 가설 표 — {MK[mk]} (주 목표 `op_R`, 모집단 = 풀)\n")
        rows = []
        for h in ORDER:
            r = v[(v["market"] == mk) & (v["hyp"] == h)].iloc[0]
            sp = {}
            for smp in ("disc", "hold"):
                s = st[(st["market"] == mk) & (st["universe"] == "pool") & (st["hyp"] == h) & (st["sample"] == smp)]
                a = s[s["target"] == "op_R"]
                b = s[s["target"] == "stop60"]
                sp[smp] = (a["spread"].iloc[0] if len(a) else np.nan, b["top"].iloc[0] if len(b) else np.nan, b["bot"].iloc[0] if len(b) else np.nan)
            rows.append([HNAME[h], SIGN[int(r["expected_sign"])], f"{f(r['disc_ic'])} ({f(r['disc_t'], 1)})", ci(r["disc_lo"], r["disc_hi"]),
                         f"{f(r['hold_ic'])} ({f(r['hold_t'], 1)})", pct(r["hold_share_expected"], 0, False) if np.isfinite(r["hold_share_expected"]) else "—",
                         f"{f(sp['disc'][0], 2)} / {f(sp['hold'][0], 2)}",
                         f"{pct(sp['disc'][1], 0, False)} · {pct(sp['disc'][2], 0, False)}" if np.isfinite(sp["disc"][1]) else "—",
                         str(r["label"])])
        table(["가설", "기대", "발견: IC (t)", "발견 95% 구간", "보류: IC (t)", "보류: 기대 부호 날짜", "평균 R 차이(상위 − 하위) 발견 / 보류",
               "60일 안 손절: 상위 · 하위(발견)", "판정"], rows)
        print("H9·T1·T2의 'IC' 칸은 순위상관이 아니라 §4에 적은 통계량이다(H9 = 아래인 달 IC − 위인 달 IC, T1 = 위인 달 − 아래인 달의 상위 15 평균 R, T2 = 달 사이 순위상관).\n")


def terciles() -> None:
    lv = pd.read_csv(EXP / "entry_hypo_levels.csv")
    for mk in E.MKS:
        print(f"### 3분위 묶음의 수준 — {MK[mk]} (풀, 날짜 평균. 상위 = 특징 값이 큰 쪽)\n")
        rows = []
        for h in [x for x in ORDER if x.startswith("H") and x != "H9"]:
            for smp in ("disc", "hold"):
                g = lv[(lv["market"] == mk) & (lv["universe"] == "pool") & (lv["hyp"] == h) & (lv["sample"] == smp)].set_index("target")
                if g.empty:
                    continue
                rows.append([HNAME[h], SMP[smp], f"{f(g.loc['op_R', 'top'], 2)} / {f(g.loc['op_R', 'bot'], 2)}",
                             f"{pct(g.loc['stop60', 'top'], 0, False)} / {pct(g.loc['stop60', 'bot'], 0, False)}",
                             f"{pct(g.loc['stop250', 'top'], 0, False)} / {pct(g.loc['stop250', 'bot'], 0, False)}",
                             f"{pct(g.loc['xs_250', 'top'])} / {pct(g.loc['xs_250', 'bot'])}",
                             f"{pct(g.loc['op_xs', 'top'])} / {pct(g.loc['op_xs', 'bot'])}"])
        table(["가설", "표본", "평균 R: 상위 / 하위", "60일 안 손절", "250일 안 손절", "250일 지수 대비(손절 없음)", "운영 출구의 지수 대비"], rows)


def datelevel() -> None:
    d = pd.read_csv(EXP / "entry_hypo_datelevel.csv")
    print("### T1 — 지수가 200일선 위인 달과 아래인 달\n")
    rows = []
    for mk in E.MKS:
        for smp in ("disc", "hold"):
            for tg, name in (("top_op_R", "상위 15의 평균 R"), ("pool_op_R", "풀의 평균 R"), ("pool_stop60", "풀의 60일 안 손절 비율"),
                             ("pool_xs_250", "풀의 250일 지수 대비"), ("pool_op_xs", "풀의 운영 출구 지수 대비")):
                r = d[(d["market"] == mk) & (d["sample"] == smp) & (d["hyp"] == "T1") & (d["target"] == tg)]
                if r.empty:
                    continue
                r = r.iloc[0]
                rows.append([MK[mk], SMP[smp], name, f"{int(r['n_a'])} / {int(r['n_b'])}", f(r["mean_a"], 2), f(r["mean_b"], 2), f(r["value"], 2),
                             f(r["t_nw"], 1), ci(r["lo"], r["hi"], 2)])
    table(["시장", "표본", "목표", "달 수(위 / 아래)", "위인 달", "아래인 달", "차이(위 − 아래)", "t", "95% 구간"], rows)


def rules(tag: str = "") -> None:
    a = pd.read_csv(EXP / f"entry_rules_account{tag}.csv")
    p = pd.read_csv(EXP / f"entry_rules_positions{tag}.csv")
    for mk in E.MKS:
        print(f"### 규칙의 계좌 결과 — {MK[mk]}{' (탐색)' if tag else ''}\n")
        rows = []
        for n in a.loc[a["market"] == mk, "rule"].unique():
            g = a[(a["market"] == mk) & (a["rule"] == n)].set_index("period")
            al = g.loc["all"]
            rows.append([f"`{n}`", pct(al["cagr"]), f"{pct(al['d_b0'])}p", ci(al["d_b0_lo"], al["d_b0_hi"], p=True) if n != "B0" else "—",
                         f"{pct(g.loc['disc', 'd_b0'])}p / {pct(g.loc['hold', 'd_b0'])}p", pct(-al["mdd"]), pct(al["stop_share"], 0, False),
                         pct(al["invested"], 0, False), f"{int(al['n_pos'])}", pct(al["pctile_in_rand"], 0, False),
                         f"{pct(al['randpool_d_mean'])}p ({pct(al['randpool_share_pos'], 0, False)})" if n != "B0" else "—",
                         f"{pct(al['d_idx'])}p", f"{pct(g.loc['disc', 'd_idx'])}p / {pct(g.loc['hold', 'd_idx'])}p",
                         f"{al['n_pool_mean']:.0f}"])
        table(["규칙", "연 수익", "운영 순위(`B0`) 대비(연, 로그)", "95% 구간", "발견 / 보류 기간의 차이", "최대 낙폭", "손절로 끝난 비율", "투자 비중",
               "포지션 수", "자기 풀 무작위 계좌 안의 자리", "풀을 바꾼 효과: 무작위 계좌 평균 차이(앞선 시드)", "지수 대비(연)", "발견 / 보류", "풀 크기(날짜 평균)"], rows)
        print(f"### 포지션 단위(계좌 한도 없이) — {MK[mk]}{' (탐색)' if tag else ''}\n")
        rows = []
        for n in p.loc[p["market"] == mk, "rule"].unique():
            for smp in ("disc", "hold"):
                g = p[(p["market"] == mk) & (p["rule"] == n) & (p["sample"] == smp)].set_index("target")
                r = g.loc["op_R"]
                rows.append([f"`{n}`", SMP[smp], f(r["top"], 2), f(r["b0_top"], 2), f(r["pool"], 2), f"{f(r['d_b0'], 2)} [{ci(r['d_b0_lo'], r['d_b0_hi'], 2)}]",
                             f"{f(r['d_pool'], 2)} [{ci(r['d_pool_lo'], r['d_pool_hi'], 2)}]", f(g.loc["op_R_2t", "top"], 2),
                             pct(g.loc["stop250", "top"], 0, False), pct(g.loc["op_xs", "top"]), f"{r['n_top']:.1f} / {r['n_pool']:.0f}"])
        table(["규칙", "표본", "규칙 상위 15의 평균 R", "`B0` 상위 15", "규칙 풀 평균", "규칙 − `B0` [95% 구간]", "규칙 상위 15 − 규칙 풀 [95% 구간]",
               "2트랜치 기준 R", "250일 안 손절", "운영 출구의 지수 대비", "후보 수 / 풀 크기"], rows)


def premise() -> None:
    s = pd.read_csv(EXP / "entry_premise_summary.csv")
    y = pd.read_csv(EXP / "entry_premise_years.csv")
    print("### 전제 점검 — 묶음별 지수 대비 이후 수익(날짜 평균)\n")
    rows = []
    for mk in E.MKS:
        for smp in ("disc", "hold", "all"):
            for h in (60, 120, 250):
                r = s[(s["market"] == mk) & (s["sample"] == smp) & (s["h"] == h)].iloc[0]
                rows.append([MK[mk], SMP[smp], f"{h}일", f"{int(r['n_dates'])}", f"{r['n_crash']:.0f} / {r['n_mid']:.0f} / {r['n_rest']:.0f}",
                             f"{pct(r['crash_xs'])} / {pct(r['mid_xs'])} / {pct(r['rest_xs'])}", f"{pct(r['d_cr'])}p", ci(r["d_cr_lo"], r["d_cr_hi"], p=True),
                             pct(r["d_cr_pos"], 0, False), f"{pct(r['m_cr'])}p", ci(r["m_cr_lo"], r["m_cr_hi"], p=True), f"{pct(r['d_cm'])}p",
                             f"{pct(r['dmed_cr'])}p", f"{pct(r['liq_cr'])}p"])
    table(["시장", "기간", "창", "날짜 수", "종목 수(폭락 / 중간 / 나머지)", "지수 대비 평균(폭락 / 중간 / 나머지)", "폭락 − 나머지", "95% 구간",
           "폭락이 앞선 날짜", "비슷한 종목끼리(거래대금·변동성 9칸)", "95% 구간", "폭락 − 중간", "중앙값 차이", "거래대금 상위 3분의 1만"], rows)
    print("### 전제 점검 — 연도별(250일 창, 신호 연도 기준)\n")
    rows = []
    for mk in E.MKS:
        for r in y[(y["market"] == mk) & (y["h"] == 250)].itertuples():
            rows.append([MK[mk], str(r.year), str(r.n_dates), pct(r.crash_share, 0, False), pct(r.crash_xs), pct(r.mid_xs), pct(r.rest_xs),
                         f"{pct(r.d_cr)}p", f"{pct(r.m_cr)}p"])
    table(["시장", "연도", "날짜 수", "폭락 묶음의 비중", "폭락", "중간", "나머지", "폭락 − 나머지", "비슷한 종목끼리"], rows)


def explore() -> None:
    print("### 탐색 — 순위(L)와 실현 손익\n")
    L = pd.read_csv(EXP / "entry_explore_L.csv")
    rows = []
    for mk in E.MKS:
        for smp in ("disc", "hold"):
            for feat, name in (("L", "L(합성)"), ("_score_atr_risk", "ATR 점수"), ("_score_fundamental", "펀더멘털"), ("_score_piotroski", "피오트로스키"),
                               ("_score_altman_z", "알트만 Z"), ("_score_gross_profit", "매출총이익"), ("_score_drawdown", "낙폭 점수")):
                g = L[(L["market"] == mk) & (L["sample"] == smp) & (L["feature"] == feat)].set_index("target")
                rows.append([MK[mk], SMP[smp], name, f"{f(g.loc['fwd_250', 'ic'])} ({f(g.loc['fwd_250', 't_nw'], 1)})",
                             f"{f(g.loc['op_R', 'ic'])} ({f(g.loc['op_R', 't_nw'], 1)})",
                             f"{f(g.loc['op_R', 'spread'], 2)} [{ci(g.loc['op_R', 'spread_lo'], g.loc['op_R', 'spread_hi'], 2)}]",
                             f"{f(g.loc['stop250', 'ic'])} ({f(g.loc['stop250', 't_nw'], 1)})",
                             f"{pct(g.loc['stop250', 'top'], 0, False)} · {pct(g.loc['stop250', 'bot'], 0, False)}" if np.isfinite(g.loc["stop250", "top"]) else "—"])
    table(["시장", "표본", "신호", "손절 없는 250일 수익과의 IC (t)", "`op_R`과의 IC (t)", "평균 R 차이(상위 − 하위 3분위) [95% 구간]",
           "250일 안 손절과의 IC (t)", "250일 안 손절: 상위 · 하위"], rows)
    print("### 탐색 — L 순위 구간별 수준(풀 안 순위, 날짜 평균)\n")
    b = pd.read_csv(EXP / "entry_explore_Lbuckets.csv")
    rows = [[MK[r.market], SMP[r.sample], r.bucket, f"{r.n_names:.0f}", f(r.op_R, 2), f(r.op_R_2t, 2), pct(r.stop60, 0, False), pct(r.stop250, 0, False),
             pct(r.xs_250), pct(r.op_xs)] for r in b.itertuples()]
    table(["시장", "표본", "L 순위", "종목 수", "평균 R", "2트랜치 R", "60일 안 손절", "250일 안 손절", "250일 지수 대비", "운영 출구 지수 대비"], rows)
    print("### 탐색 — 진입 방식(신호 뒤 기다렸다 사기)\n")
    t = pd.read_csv(EXP / "entry_explore_timing.csv")
    nm = {"BASE": "바로 산다(운영)", "DELAY": "10봉 뒤에 산다", "BRK1": "+1 ATR 돌파 확인", "HI20": "20일 고가 돌파 확인", "DIP1": "−1 ATR 눌림에 산다"}
    rows = [[MK[r.market], SMP[r.sample], {"pool": "풀", "top15": "상위 15"}[r.group], nm[r.entry], pct(r.fill_share, 0, False), f(r.R_per_trade, 2),
             pct(r.stop_share, 0, False), f(r.R_per_signal, 2), f"{f(r.d_vs_base, 2)} [{ci(r.d_lo, r.d_hi, 2)}]"] for r in t.itertuples()]
    table(["시장", "표본", "대상", "진입 방식", "체결 비율", "산 포지션의 평균 R", "손절 비율", "신호 하나당 평균 R(안 산 것 = 0)", "운영 대비 차이 [95% 구간]"], rows)
    print("### 탐색 — 지난달에 샀다면 이미 손절됐을 종목을 다시 사면\n")
    m = pd.read_csv(EXP / "entry_explore_misc.csv")
    rows = [[MK[r.market], SMP[r.sample], {"pool": "풀", "top15": "상위 15"}[r.group], f"{r.n_yes:.0f} / {r.n_no:.0f}", f(r.op_R_yes, 2), f(r.op_R_no, 2),
             f"{f(r.d_op_R, 2)} [{ci(r.d_lo, r.d_hi, 2)}]", f"{pct(r.stop250_yes, 0, False)} · {pct(r.stop250_no, 0, False)}"] for r in m.itertuples()]
    table(["시장", "표본", "대상", "종목 수(다시 사는 것 / 그 밖)", "다시 산 것의 평균 R", "그 밖의 평균 R", "차이 [95% 구간]", "250일 안 손절"], rows)
    print("### 탐색 — 발견 표본에서 한 번 맞춘 합성 순위 모형\n")
    md = pd.read_csv(EXP / "entry_explore_model.csv")
    md = md[md["apply"].isin(["KR", "US"])]
    rows = [[MK[r.fit], MK[r.apply], SMP[r.sample] + ("(맞춘 표본)" if r.in_sample else ""), f"{f(r.ic)} ({f(r.t_nw, 1)})", f(r.top15_op_R, 2), f(r.L_top15_op_R, 2),
             f(r.pool_op_R, 2), f"{f(r.d_vs_L, 2)} [{ci(r.d_vs_L_lo, r.d_vs_L_hi, 2)}]", pct(r.top15_stop250, 0, False)] for r in md.itertuples()]
    table(["맞춘 시장", "적용한 시장", "표본", "`op_R`과의 IC (t)", "모형 상위 15의 평균 R", "L 상위 15", "풀 평균", "모형 − L [95% 구간]", "모형 상위 15의 250일 안 손절"], rows)
    fp = EXP / "entry_explore_premise.csv"
    if fp.exists():
        print("### 탐색 — 같은 손절·시간 청산을 폭락하지 않은 종목에(종가 근사)\n")
        e = pd.read_csv(fp)
        rows = [[MK[r.market], SMP[r.sample], {"crash": "폭락(≥ 50%)", "mid": "중간(30 ~ 50%)", "rest": "나머지(< 30%)"}.get(r.group, r.group.replace("crash", "폭락").replace("mid", "중간").replace("rest", "나머지")),
                 f"{r.n_names:.0f}" if np.isfinite(r.n_names) else "—", f(r.R, 2) + (f" [{ci(r.R_lo, r.R_hi, 2)}]" if np.isfinite(r.R_lo) else ""),
                 (pct(r.stop_share, 0, False) if "−" not in r.group else f"{pct(r.stop_share)}p"), pct(r.ret) + ("p" if "−" in r.group else "")] for r in e.itertuples()]
        table(["시장", "표본", "묶음", "종목 수", "평균 R [차이의 95% 구간]", "손절 비율", "평균 수익"], rows)
    fp = EXP / "entry_explore_capbias.csv"
    if fp.exists():
        print("### 탐색 — 한국: 신호 시점 시가총액 구간별(자료의 미래 참조 점검)\n")
        c = pd.read_csv(fp)
        rows = [[SMP[r.sample], r.cap_at_signal, f"{r.n_names:.0f}", pct(r.delisted_share, 1, False), pct(r.fwd_60), pct(r.fwd_250), pct(r.xs_250), f(r.op_R, 2),
                 pct(r.stop250, 0, False)] for r in c.itertuples()]
        table(["표본", "신호 시점 시총", "종목 수(날짜 평균)", "상폐 파일 종목 비율", "60일 수익", "250일 수익", "250일 지수 대비", "평균 R", "250일 안 손절"], rows)


def main() -> int:
    ts = pd.read_csv(EXP / "entry_targets_summary.csv")
    print("### 후보의 기본 수준(날짜 평균)\n")
    rows = [[MK[r.market], SMP[r.sample], {"pool": "풀", "top15": "상위 15"}[r.group], f"{int(r.dates_op_R)}", f"{r.rows / r.dates:.0f}", f(r.op_R, 2), f(r.op_R_median, 2),
             pct(r.op_ret), pct(r.stop20, 0, False), pct(r.stop60, 0, False), pct(r.stop250, 0, False), pct(r.xs_60), pct(r.xs_250), pct(r.op_xs)] for r in ts.itertuples()]
    table(["시장", "표본", "대상", "날짜 수", "날짜당 종목 수", "평균 R", "R 중앙값", "운영 출구 평균 수익", "20봉 안 손절", "60봉 안 손절", "250일 안 손절",
           "60일 지수 대비", "250일 지수 대비", "운영 출구의 지수 대비"], rows)
    hypotheses()
    terciles()
    datelevel()
    rules()
    if (EXP / "entry_rules_account_explore.csv").exists():
        rules("_explore")
    premise()
    explore()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
