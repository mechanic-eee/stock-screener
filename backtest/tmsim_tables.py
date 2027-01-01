#!/usr/bin/env python3
"""tmsim_tables.py — tmsim_run.py 가 쓴 표(exports/tmsim_*.csv, json)를 결과 문서용 마크다운 표로 찍는다. 계산은 하지 않는다.

  python backtest/tmsim_tables.py > exports/exit_ohlc_cache/tmsim/tables.md
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

EXP = Path(__file__).resolve().parent.parent / "exports"
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

NAME = {"B0": "`B0` 운영 그대로", "REG_OFF": "`REG_OFF` 레짐 끔", "REG_HALF": "`REG_HALF` 레짐 아래 반액",
        "HEAT_OFF": "`HEAT_OFF` 히트 한도 없음", "MAX10": "`MAX10` 최대 10종목", "MAX10_R06": "`MAX10_R06` 10종목·R 0.6%",
        "QTR": "`QTR` 분기말만", "NOSTOP": "`NOSTOP` 손절 없음", "INDEX": "지수 보유", "RANDOM_MEAN": "무작위 1,000개의 평균 곡선"}
MK = {"KR": "한국", "US": "미국"}


def p(x, sign=True, d=1):
    if x is None or (isinstance(x, float) and not np.isfinite(x)):
        return "—"
    return f"{x * 100:+.{d}f}%" if sign else f"{x * 100:.{d}f}%"


def pp(x, d=1):
    if x is None or (isinstance(x, float) and not np.isfinite(x)):
        return "—"
    return f"{x * 100:+.{d}f}%p"


def table(head: list[str], rows: list[list[str]], right_from: int = 1) -> str:
    out = ["| " + " | ".join(head) + " |", "|" + "|".join(["---"] * right_from + ["---:"] * (len(head) - right_from)) + "|"]
    out += ["| " + " | ".join(str(c) for c in r) + " |" for r in rows]
    return "\n".join(out)


def main() -> int:
    lev = pd.read_csv(EXP / "tmsim_levels.csv")
    con = pd.read_csv(EXP / "tmsim_contrasts.csv")
    rnd = pd.read_csv(EXP / "tmsim_random.csv")
    yrs = pd.read_csv(EXP / "tmsim_years.csv")
    aud = pd.read_csv(EXP / "tmsim_audit_dates.csv")
    summ = json.loads((EXP / "tmsim_summary.json").read_text(encoding="utf-8"))
    chk = json.loads((EXP / "tmsim_checks.json").read_text(encoding="utf-8"))
    mks = [m for m in ("KR", "US") if (lev["market"] == m).any()]

    for mk in mks:
        L = lev[lev["market"] == mk].set_index("variant")
        Rn = rnd[rnd["market"] == mk].set_index("variant")
        print(f"\n### 수준 — {MK[mk]} ({L.loc['B0', 'years']:.2f}년)\n")
        rows = []
        for v in ["B0", "INDEX", "RANDOM_MEAN", "NOSTOP", "REG_OFF", "REG_HALF", "HEAT_OFF", "MAX10", "MAX10_R06", "QTR"]:
            r = L.loc[v]
            rows.append([NAME[v], p(r["cagr"]), f"{p(r['ann_log_lo'])} ~ {p(r['ann_log_hi'])}", p(r["vol"], False), p(-r["mdd"]),
                         f"{p(-r['mdd_hi'])} ~ {p(-r['mdd_lo'])}",
                         p(r.get("invested_mean"), False), p(r.get("days_invested"), False, 0),
                         "—" if not np.isfinite(r.get("n_pos", np.nan)) else f"{int(r['n_pos'])} ({r['pos_per_year']:.1f}/년)",
                         p(r.get("stop_share"), False, 0), p(r.get("t2_share"), False, 0),
                         "—" if not np.isfinite(r.get("hold_sessions", np.nan)) else f"{r['hold_sessions']:.0f}",
                         p(r.get("cost_per_year"), False, 2)])
        print(table(["계좌", "연 수익", "연 수익(로그)의 95% 구간", "변동성", "최대 낙폭", "최대 낙폭의 95% 구간", "투자 비중(일평균)",
                     "보유가 있던 날", "포지션 수", "손절로 끝난 비율", "2차 트랜치 집행", "평균 보유(거래일)", "비용(연, 자산 대비)"], rows))
        print(f"\n### 무작위 뽑기 1,000개 — {MK[mk]}\n")
        rows = []
        for v in ["B0", "NOSTOP", "REG_OFF", "REG_HALF", "HEAT_OFF", "MAX10", "MAX10_R06", "QTR"]:
            r = Rn.loc[v]
            rows.append([NAME[v].split(" ")[0] + " 규칙", p(r["ranked_cagr"]), p(r["cagr_p05"]), p(r["cagr_p50"]), p(r["cagr_p95"]),
                         f"{r['ranked_pctile'] * 100:.0f}%", p(-r["ranked_mdd"]), p(-r["mdd_p50"]),
                         f"{p(-r['mdd_p95'])} ~ {p(-r['mdd_p05'])}"])
        print(table(["규칙", "순위 계좌의 연 수익", "무작위 5%", "무작위 중앙", "무작위 95%", "순위 계좌의 자리(연 수익 백분위)",
                     "순위 계좌의 최대 낙폭", "무작위 중앙 낙폭", "무작위 낙폭 90% 범위"], rows))
        b = Rn.loc["B0"]
        print(f"\n무작위 계좌(B0 규칙) 평균: 포지션 {b['rand_n_pos_mean']:.0f}개, 손절로 끝난 비율 {b['rand_stop_share_mean'] * 100:.0f}%, "
              f"투자 비중 {b['rand_invested_mean'] * 100:.0f}%")

        Cn = con[con["market"] == mk].set_index("contrast")
        print(f"\n### 대비 — {MK[mk]}\n")
        rows = []
        for c in Cn.index:
            r = Cn.loc[c]
            rows.append([f"`{c}`" if "RANDOM" not in c and "INDEX" not in c else c, pp(r["d_ret"]),
                         f"{pp(r['d_ret_lo'])} ~ {pp(r['d_ret_hi'])}", pp(r["mde"]).replace("+", ""), pp(r["d_mdd"]),
                         f"{pp(r['d_mdd_lo'])} ~ {pp(r['d_mdd_hi'])}", f"{pp(r['front_d_ret'])} / {pp(r['back_d_ret'])}",
                         f"{int(r['years_pos'])}/{int(r['years_n'])}",
                         "—" if not np.isfinite(r.get("rand_d_ret_mean", np.nan)) else
                         f"{pp(r['rand_d_ret_mean'])} ({r['rand_share_pos'] * 100:.0f}%)",
                         "—" if not np.isfinite(r.get("rand_d_mdd_mean", np.nan)) else
                         f"{pp(r['rand_d_mdd_mean'])} ({r['rand_share_mdd_deeper'] * 100:.0f}%)"])
        print(table(["대비(앞 − 뒤)", "연 수익 차이", "95% 구간", "잡아낼 수 있는 최소 차이", "최대 낙폭 차이(+ = 더 깊다)", "95% 구간",
                     "앞 구간 / 뒤 구간", "앞선 해", "무작위 계좌 평균 차이(앞선 시드)", "무작위 낙폭 차이(더 깊은 시드)"], rows))

        Y = yrs[yrs["market"] == mk].pivot(index="year", columns="variant", values="ret")
        print(f"\n### 달력 연도별 수익 — {MK[mk]}\n")
        cols = ["B0", "INDEX", "RANDOM_MEAN", "NOSTOP", "REG_OFF", "REG_HALF", "QTR"]
        print(table(["연도"] + [NAME[c].split(" ")[0] if c not in ("INDEX", "RANDOM_MEAN") else NAME[c] for c in cols],
                    [[str(y)] + [p(Y.loc[y, c]) for c in cols] for y in Y.index]))

        print(f"\n### 진입 날짜마다 무엇이 매수를 멈췄나 — {MK[mk]}\n")
        rows = []
        for v in ["B0", "REG_OFF", "REG_HALF", "HEAT_OFF", "MAX10", "MAX10_R06", "QTR", "NOSTOP"]:
            r = L.loc[v]
            rows.append([NAME[v], int(r["sig_months"]), int(r["months_bought"]), int(r["end_regime"]), int(r["end_heat"]),
                         int(r["nobuy_heat"]), int(r["end_full"]), int(r["end_other"]), f"{r['heat_mean_when_holding']:.1f}%"])
        print(table(["계좌", "진입 날짜 수", "하나라도 산 날짜", "레짐이 막음", "히트가 멈춤", "그중 하나도 못 삼", "자리가 다 참", "후보가 다함",
                     "보유 중일 때 히트 평균"], rows))

        A = aud[aud["market"] == mk].copy()
        A["date"] = pd.to_datetime(A["date"])
        A["q"] = A["date"].dt.month.isin([3, 6, 9, 12])
        A["cov"] = A["n_fund4"] / A["n_cohort"]
        print(f"\n### 자료 — {MK[mk]}\n")
        print(table(["", "날짜 수", "코호트 평균 크기", "펀더 4신호 가용률", "게이트 통과 후보(무작위 풀) 평균", "상위 15 중 ATR 게이트 탈락(합)",
                     "부도 이중확인 탈락(합)", "낡음·진입 불가(합)", "상위 15 후보 평균", "200일선 아래인 날짜"],
                    [[lab, len(g), f"{g['n_cohort'].mean():.0f}", f"{g['cov'].mean() * 100:.0f}%", f"{g['n_pool'].mean():.0f}",
                      int(g["top_atr_gate"].sum()), int(g["top_distress"].sum()),
                      int(g["top_stale"].sum() + g["top_no_entry"].sum() + g["top_no_series"].sum()), f"{g['n_top'].mean():.1f}",
                      int((~g["regime_above"]).sum())]
                     for lab, g in (("분기말", A[A["q"]]), ("그 밖의 월말", A[~A["q"]]), ("전체", A))]))
        rs = summ["regime_split"][mk]
        print(f"\n레짐: 200일선 아래 {rs['months_below']}/{rs['months_total']}개월. `REG_OFF` 계좌의 포지션을 신호 달로 나누면 — "
              + " · ".join(f"{'위' if k == 'above' else '아래'}에서 산 {v['n']}개: 손절 {v['stop_share'] * 100:.0f}%, 평균 {p(v['mean_ret'])}, 중앙 {p(v['median_ret'])}"
                           for k, v in rs.items() if isinstance(v, dict)))
        c = chk[mk]
        d, o = c["december"], c.get("overlap") or {}
        print(f"\n대조 — {MK[mk]}: ① 12-29 진입 집합 재현(날짜 {d['n_dates']}개, 포지션 {d['n_positions']}개): 250거래일 안 손절 발동 "
              f"{d['stop_within_250'] * 100:.1f}%, 평균 수익 손절 {p(d['mean_ret_stop'], d=2)} · 무손절 {p(d['mean_ret_nostop'], d=2)}, "
              f"배열 연산과 운영 규칙 함수의 불일치 {d['fast_vs_rules_mismatch']}건. ② 순위 상위 후보 경로 {c['paths_stop']['compared']}개(손절) · "
              f"{c['paths_nostop']['compared']}개(무손절) 대조, 불일치 {c['paths_stop']['mismatch']} · {c['paths_nostop']['mismatch']}건. "
              f"③ 분기말 {o.get('n_dates')}개 날짜에서 새 패널과 기존 패널의 상위 15가 평균 {o.get('top15_common_mean', float('nan')):.1f}개 겹침"
              f"(전부 같은 날짜 {o.get('dates_identical_top15')}개, 가장 적게 겹친 날 {o.get('top15_common_min')}개). "
              f"④ 회계 항등식 최대 오차 {c['identity_max_gap']:.1e}(무작위 {c['random_identity_max_gap']:.1e}), "
              f"현금 최저 {c['min_cash']:.2f}(처음 자산 = 1. 무작위 계좌 가운데 최저 {c['random_min_cash']:.2f}) — 음수가 된 적 없음.")

    print("\n### 사전 등록 §6 판정(기계 판정)\n")
    rows = []
    for v, x in summ["verdicts"].items():
        ch, kp = x["change"], x["keep"]
        f = lambda d: " ".join("○" if d[k] else "×" for k in ("c1_kr_ci", "c2_kr_mdd", "c3_kr_halves", "c4_kr_random", "c5_us_sign"))  # noqa: E731
        rows.append([NAME[v], f(ch), f(kp), "○" if x["keep_defensive"] else "×", x["verdict"]])
    print(table(["변형", "바꾸자 조건 1~5", "지금이 낫다 조건 1~5(부호 반대)", "방어 규칙 유지 조건", "판정"], rows, right_from=5))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
