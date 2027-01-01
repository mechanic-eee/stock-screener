#!/usr/bin/env python3
"""premise_p2_tables.py — 전제 검증(한국 2부)의 표와, 사전 등록 부록 §4의 판정 규칙을 글자 그대로 적용한 결과. 네트워크 없음.

  python backtest/premise_p2_tables.py
입력: exports/premise_p2_*.csv|json   출력: exports/premise_p2_tables.md · exports/premise_p2_verdict.json
"""
from __future__ import annotations

import json

import numpy as np
import pandas as pd

import premise_lib as PL
from premise_tables import LN, UL, num, p, pp, rng, sign_cells, table

EXP = PL.EXP
AN = {"U50_L": "폭락주 · L (지금의 방식)", "U50_Lx": "폭락주 · Lx", "U30": "30 ~ 50%", "U10": "10 ~ 30%", "U0": "10% 미만",
      "NC": "후보 (나): 덜 빠진 종목 · Lx", "UALL_L": "전 종목 · L", "UALL_Lx": "후보 (가): 전 종목 · Lx"}
ORDER = ["U50_L", "U50_Lx", "U30", "U10", "U0", "NC", "UALL_L", "UALL_Lx"]
TZ = {"tz0": "거래대금 하위 3분의 1", "tz1": "가운데", "tz2": "상위 3분의 1"}


def main() -> int:
    acc = pd.read_csv(EXP / "premise_p2_accounts.csv")
    rnd = pd.read_csv(EXP / "premise_p2_random.csv")
    ctr = pd.read_csv(EXP / "premise_p2_contrasts.csv")
    ic = pd.read_csv(EXP / "premise_p2_ic.csv")
    cov = pd.read_csv(EXP / "premise_p2_coverage.csv")
    md = ["# 전제 검증(한국 2부) — 표 전체\n", "`backtest/premise_p2_tables.py` 가 `exports/premise_p2_*.csv` 에서 만든다. 수준은 기하 수익(%), 차이는 연 로그수익의 차이(%p).\n"]

    # ---------------------------------------------------------------- 재무가 붙은 비율
    md.append("## 재무 네 신호가 붙은 비율(풀의 게이트 가운데 재무를 뺀 것을 통과한 행, 월말 줄)\n")
    m = cov[(cov["line"] == "me") & (cov["year"] >= 0)]
    rows = []
    for u in ["U50", "U30", "U10", "U0", "NC", "UALL"]:
        x = m[m["universe"] == u].set_index("year")
        rows.append([f"`{u}`"] + [f"{p(x.loc[y, 'fund4_share'], 0, False)} ({x.loc[y, 'fund4_per_date']:.0f})" for y in (0, 2022, 2023, 2024, 2025, 2026)]
                    + [p(x.loc[0, "not_in_old_files_fund4_share"], 0, False)])
    md.append(table(["모집단", "전체(신호일 평균 종목 수)", "2022", "2023", "2024", "2025", "2026", "기존 시세 파일에 없던 종목에서"], rows))

    # ---------------------------------------------------------------- 무작위(재무 게이트)
    md.append("## P2-Q1 재무 게이트를 건 무작위 계좌 1,000개 — 수준\n")
    for line in PL.LINES:
        a = rnd[rnd["line"] == line].set_index("set")
        rows = []
        for u in ["U50", "U30", "U10", "U0", "NC", "UALL"]:
            r = a.loc[u]
            rows.append([f"`{u}` {UL[u]}", p(np.expm1(r.ann_mean)), p(np.expm1(r.ann_med)), f"{p(np.expm1(r.ann_p05))} ~ {p(np.expm1(r.ann_p95))}",
                         p(np.expm1(r.ann_front)), p(np.expm1(r.ann_back)), p(r.mdd_mean, 1, False), p(r.stop_share, 0, False), p(r.invested, 0, False),
                         num(r.pos_per_year, 1, False), p(r.loss_share, 0, False), p(r.beat_index_share, 0, False)])
        md.append(f"**{LN[line]} 진입** (KOSPI 연 {p(np.expm1(a['idx_ann'].iloc[0]))})\n")
        md.append(table(["모집단", "연 수익(시드 평균)", "중앙", "5 ~ 95%", "앞 구간", "뒤 구간", "최대 낙폭(평균)", "손절로 끝난 비율", "평균 투자 비중",
                         "한 해 포지션 수", "손해 본 시드", "지수를 넘은 시드"], rows))
    md.append("## P2-Q1 무작위 계좌(재무 게이트) — `U50`과의 차이(%p)\n")
    rr = ctr[(ctr["kind"] == "무작위(재무 게이트)") & (ctr["within"] == "전체 풀")]
    rows = []
    for u in ["U30", "U10", "U0", "NC", "UALL"]:
        for line in PL.LINES:
            r = rr[(rr["line"] == line) & (rr["a"] == u)].iloc[0]
            rows.append([f"`{u}` − `U50`", LN[line], f"{pp(r.d)} {rng(r.d_lo, r.d_hi)}", f"{pp(r.d_front)} {rng(r.d_front_lo, r.d_front_hi)}",
                         f"{pp(r.d_back)} {rng(r.d_back_lo, r.d_back_hi)}", pp(r.mde), p(r.seeds_ahead_paired, 0, False),
                         f"{pp(r.d_mdd)} {rng(r.get('d_mdd_lo', np.nan), r.get('d_mdd_hi', np.nan))}"])
    md.append(table(["대비", "줄", "전체 기간 [범위]", "앞 [범위]", "뒤 [범위]", "잡아낼 수 있는 최소 차이", "앞선 시드", "낙폭 차이 [범위]"], rows, 2))
    rows = []
    for u in ["U30", "U10", "U0", "NC", "UALL"]:
        x = rr[rr["a"] == u]
        cells = list(x["d_front"]) + list(x["d_back"])
        rows.append([f"`{u}` − `U50`", sign_cells(list(x["d"])), sign_cells(cells), f"{pp(x['d'].min())} ~ {pp(x['d'].max())}",
                     f"{pp(min(cells))} ~ {pp(max(cells))}", int(((x["d_lo"] > 0) | (x["d_hi"] < 0)).sum())])
    md.append(table(["대비", "전체 기간(4줄)", "줄 × 구간(8칸)", "전체 기간 최소 ~ 최대", "8칸 최소 ~ 최대", "범위가 0을 벗어난 줄"], rows))
    md.append("**규모 통제(재무 게이트를 건 풀의 거래대금 3등분 안에서)**\n")
    rows = []
    tz = ctr[(ctr["kind"] == "무작위(재무 게이트)") & (ctr["within"].isin(list(TZ)))]
    for z in TZ:
        for line in PL.LINES:
            a = rnd[rnd["line"] == line].set_index("set")
            r = [TZ[z], LN[line]]
            for u in ("U50", "U30", "NC"):
                s = a.loc[f"{u}_{z}"]
                r.append(f"{p(np.expm1(s.ann_mean))} (풀 {s.pool_mean:.0f}, 작은 날 {int(s.small_dates)})")
            for u in ("NC", "U30"):
                c = tz[(tz["line"] == line) & (tz["a"] == u) & (tz["within"] == z)].iloc[0]
                r += [f"{pp(c.d)} {rng(c.d_lo, c.d_hi)}", f"{pp(c.d_front)} / {pp(c.d_back)}"]
            rows.append(r)
    md.append(table(["묶음", "줄", "`U50`", "`U30`", "`NC`", "`NC` − `U50` [범위]", "앞 / 뒤", "`U30` − `U50` [범위]", "앞 / 뒤"], rows, 2))

    # ---------------------------------------------------------------- 순위 계좌
    md.append("## P2-Q2·Q3 순위 계좌(상위 15)와 같은 풀의 무작위 계좌\n")
    rows = []
    for name in ORDER:
        for line in PL.LINES:
            x = acc[(acc["account"] == name) & (acc["line"] == line)].iloc[0]
            rows.append([AN[name], LN[line], p(x.cagr), p(np.expm1(x.ann_front)), p(np.expm1(x.ann_back)), p(x.mdd, 0, False), int(x.n_pos),
                         p(x.stop_share, 0, False), p(x.invested, 0, False), num(x.mean_r_mult),
                         f"{p(np.expm1(x.rand_mean))} / {p(np.expm1(x.rand_med))}", p(x.place, 0, False),
                         f"{pp(x.d_rand)} {rng(x.d_rand_lo, x.d_rand_hi)}", f"{pp(x.d_rand_front)} / {pp(x.d_rand_back)}", f"{x.list_mean:.1f}"])
    md.append(table(["계좌", "줄", "연 수익", "앞", "뒤", "최대 낙폭", "포지션", "손절 비율", "투자 비중", "거래 평균 R", "무작위 평균 / 중앙", "무작위 속 자리",
                     "순위 − 무작위 평균 [범위]", "앞 / 뒤", "목록 평균 개수"], rows, 2))
    rows = []
    for name in ORDER:
        x = acc[acc["account"] == name]
        cells = list(x["d_rand_front"]) + list(x["d_rand_back"])
        rows.append([AN[name], sign_cells(list(x["d_rand"])), sign_cells(cells), f"{pp(x['d_rand'].min())} ~ {pp(x['d_rand'].max())}",
                     f"{p(x['place'].min(), 0, False)} ~ {p(x['place'].max(), 0, False)}", int((x["place"] > 0.5).sum()),
                     int(((x["d_rand_lo"] > 0) | (x["d_rand_hi"] < 0)).sum()), f"{pp(x['d_rand_mde'].min())} ~ {pp(x['d_rand_mde'].max())}"])
    md.append("**순위가 보탰나(순위 계좌 − 같은 풀의 무작위 평균)**\n")
    md.append(table(["계좌", "네 줄의 부호", "줄 × 구간(8칸)", "최소 ~ 최대", "무작위 속 자리", "중앙값 위인 줄", "범위가 0을 벗어난 줄", "잡아낼 수 있는 최소 차이"], rows))
    for ref, title in (("U50_L", "지금의 방식(폭락주를 L로 줄 세운 순위 계좌, 새 패널)"), ("기존 운영 계좌(B0)", "앞선 검증의 운영 계좌(기존 패널)"), ("KOSPI", "KOSPI")):
        md.append(f"**순위 계좌 − {title}**\n")
        rows = []
        rk = ctr[(ctr["kind"] == "순위 계좌") & (ctr["b"] == ref)]
        for name in ORDER:
            x = rk[rk["a"] == name]
            if x.empty:
                continue
            x = x.set_index("line")
            cells = list(x["d_front"]) + list(x["d_back"])
            rows.append([AN[name]] + [f"{pp(x.loc[l_, 'd'])} {rng(x.loc[l_, 'd_lo'], x.loc[l_, 'd_hi'])}" for l_ in PL.LINES]
                        + [sign_cells(list(x["d"])), sign_cells(cells), f"{pp(x['d_front'].mean())} / {pp(x['d_back'].mean())}",
                           f"{pp(x['mde'].min())} ~ {pp(x['mde'].max())}", sign_cells(list(x["d_mdd"]))])
        md.append(table(["계좌"] + [LN[x] for x in PL.LINES] + ["네 줄의 부호", "줄 × 구간(8칸)", "앞 / 뒤(네 줄 평균)", "잡아낼 수 있는 최소 차이", "낙폭 차이(네 줄)"], rows))

    # ---------------------------------------------------------------- 순위상관
    md.append("## P2-Q2 순위상관(풀, 창이 끝난 신호일, 네 줄을 합쳐 달 단위)\n")
    rows = []
    TG = {"hold250": "손절 없는 250일 수익", "op_R": "운영 출구 R", "stop250": "손절 여부"}
    for u in ["U50", "U30", "U10", "U0", "NC", "UALL"]:
        for sc, lab in (("f_L", "L"), ("f_Lx", "Lx")):
            if sc == "f_Lx" and u not in ("U50", "UALL"):
                continue
            r = [f"`{u}`", lab if u in ("U50", "UALL") else "L(= Lx)"]
            for tg in TG:
                x = ic[(ic["line"] == "all") & (ic["universe"] == u) & (ic["score"] == sc) & (ic["target"] == tg)].set_index("period")
                y = ic[(ic["line"] != "all") & (ic["period"].isin(["앞", "뒤"])) & (ic["universe"] == u) & (ic["score"] == sc) & (ic["target"] == tg)]
                r += [f"{num(x.loc['전체', 'mean'], 3)} [{num(x.loc['전체', 'lo'], 3)} ~ {num(x.loc['전체', 'hi'], 3)}]",
                      f"{num(x.loc['앞', 'mean'], 3)} / {num(x.loc['뒤', 'mean'], 3)}", sign_cells(list(y["mean"]))]
            r.append(f"{ic[(ic['line'] == 'all') & (ic['period'] == '전체') & (ic['universe'] == u) & (ic['score'] == sc)]['n_names_mean'].mean():.0f}")
            rows.append(r)
    md.append(table(["모집단", "점수", "손절 없는 250일 수익: 전체 [범위]", "앞 / 뒤", "줄 × 구간", "운영 출구 R: 전체 [범위]", "앞 / 뒤", "줄 × 구간",
                     "손절 여부: 전체 [범위]", "앞 / 뒤", "줄 × 구간", "신호일 평균 종목 수"], rows, 2))

    # ---------------------------------------------------------------- 판정(부록 §4)
    def judge(name: str, u: str) -> dict:
        r1 = rr[rr["a"] == u]
        cells8 = list(r1["d_front"]) + list(r1["d_back"])
        r2 = ctr[(ctr["kind"] == "순위 계좌") & (ctr["a"] == name) & (ctr["b"] == "U50_L")]
        a = acc[acc["account"] == name]
        c1, c2 = all(x > 0 for x in cells8), all(x > 0 for x in r2["d"])
        above = int((a["place"] > 0.5).sum())
        c3 = above >= 3
        if c1 and c2 and c3:
            v = "전제를 바꿔야 한다"
        elif all(x < 0 for x in cells8) or all(x < 0 for x in r2["d"]):
            v = "유지"
        else:
            v = "가릴 수 없다"
        t = tz[tz["a"] == u] if u in ("NC", "U30") else None
        tcells = (list(t["d_front"]) + list(t["d_back"])) if t is not None else []
        return {"account": name, "universe": u, "verdict": v, "cond1_random_cells_positive": int(sum(x > 0 for x in cells8)), "cond1": bool(c1),
                "cond1_min": float(min(cells8)), "cond1_max": float(max(cells8)), "cond1_whole_min": float(r1["d"].min()), "cond1_whole_max": float(r1["d"].max()),
                "cond1_mde_min": float(r1["mde"].min()), "cond1_mde_max": float(r1["mde"].max()),
                "cond1_lines_range_excludes_zero": int(((r1["d_lo"] > 0) | (r1["d_hi"] < 0)).sum()),
                "cond2_lines_positive": int((r2["d"] > 0).sum()), "cond2": bool(c2), "cond2_min": float(r2["d"].min()), "cond2_max": float(r2["d"].max()),
                "cond2_mde_min": float(r2["mde"].min()), "cond2_mde_max": float(r2["mde"].max()),
                "cond2_lines_range_excludes_zero": int(((r2["d_lo"] > 0) | (r2["d_hi"] < 0)).sum()),
                "cond3_lines_above_random_median": above, "cond3": bool(c3), "place_min": float(a["place"].min()), "place_max": float(a["place"].max()),
                "tercile_cells_positive": int(sum(x > 0 for x in tcells)) if tcells else None, "tercile_cells": len(tcells) if tcells else None}

    verdict = {"NC(후보 나)": judge("NC", "NC"), "UALL(후보 가)": judge("UALL_Lx", "UALL"), "U30": judge("U30", "U30")}
    md.append("## 판정(사전 등록 부록 §4를 글자 그대로)\n")
    rows = []
    for k, v in verdict.items():
        rows.append([k, f"{v['cond1_random_cells_positive']} / 8 ({pp(v['cond1_min'])} ~ {pp(v['cond1_max'])})",
                     f"{v['cond2_lines_positive']} / 4 ({pp(v['cond2_min'])} ~ {pp(v['cond2_max'])})",
                     f"{v['cond3_lines_above_random_median']} / 4 (자리 {p(v['place_min'], 0, False)} ~ {p(v['place_max'], 0, False)})",
                     f"{pp(v['cond1_mde_min'])} ~ {pp(v['cond1_mde_max'])} / {pp(v['cond2_mde_min'])} ~ {pp(v['cond2_mde_max'])}",
                     f"{v['tercile_cells_positive']} / {v['tercile_cells']}" if v["tercile_cells"] else "—", v["verdict"]])
    md.append(table(["모집단", "① 무작위 평균이 `U50`보다 높은 칸(줄 × 구간)", "② 순위 계좌가 `U50` 순위 계좌보다 높은 줄", "③ 자기 풀의 무작위 중앙값 위인 줄",
                     "잡아낼 수 있는 최소 차이(① / ②)", "참고: 규모 3등분 안에서 ①이 양인 칸", "판정"], rows))
    (EXP / "premise_p2_tables.md").write_text("\n".join(md), encoding="utf-8")
    (EXP / "premise_p2_verdict.json").write_text(json.dumps(verdict, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(verdict, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
