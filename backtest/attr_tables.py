#!/usr/bin/env python3
"""attr_tables.py — 수익 분해의 CSV 를 보고서용 마크다운 표로 찍는다(계산은 하지 않는다).

  python backtest/attr_tables.py            # exports/attr_tables.md
보고서(docs/수익-분해-2027-01-01.md)의 표는 이 출력에서 옮긴 것이다.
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

EXP = Path(__file__).resolve().parent.parent / "exports"
MK = {"KR": "한국", "US": "미국"}
OUT: list[str] = []


def w(s: str = "") -> None:
    OUT.append(s)


def ok(x) -> bool:
    return x is not None and isinstance(x, (int, float, np.floating, np.integer)) and np.isfinite(x)


def pct(x, d=1) -> str:
    return f"{x * 100:+.{d}f}%" if ok(x) else "—"


def pc0(x, d=0) -> str:
    return f"{x * 100:.{d}f}%" if ok(x) else "—"


def pp(x, d=1) -> str:
    return f"{x * 100:+.{d}f}%p" if ok(x) else "—"


def rg(lo, hi, d=1) -> str:
    return f"{lo * 100:+.{d}f} ~ {hi * 100:+.{d}f}" if ok(lo) and ok(hi) else "—"


def ppr(x, lo, hi, d=1) -> str:
    return f"{pp(x, d)} [{rg(lo, hi, d)}]" if ok(lo) and ok(hi) else pp(x, d)


def pcr(x, lo, hi, d=0) -> str:
    return f"{pc0(x, d)} [{lo * 100:.{d}f} ~ {hi * 100:.{d}f}]" if ok(lo) and ok(hi) else pc0(x, d)


def num(x, d=2) -> str:
    return f"{x:.{d}f}" if ok(x) else "—"


def numr(x, lo, hi, d=2) -> str:
    return f"{x:+.{d}f} [{lo:+.{d}f} ~ {hi:+.{d}f}]" if ok(lo) and ok(hi) else (f"{x:+.{d}f}" if ok(x) else "—")


def table(head: list[str], rows: list[list[str]], align: str | None = None) -> None:
    w("| " + " | ".join(head) + " |")
    al = align or ("l" + "r" * (len(head) - 1))
    w("|" + "|".join("---" if a == "l" else "---:" for a in al) + "|")
    for r in rows:
        w("| " + " | ".join(str(x) for x in r) + " |")
    w()


# ---------------------------------------------------------------------- §2 전제
def premise() -> None:
    sm = pd.read_csv(EXP / "attr_premise_summary.csv")
    co = pd.read_csv(EXP / "attr_premise_cohorts.csv")
    w("## 전제 — 코호트 전향수익 (손절 없음, 동일가중)")
    w()
    for mk in ("KR", "US"):
        s = sm[sm["market"] == mk]
        w(f"### {MK[mk]} — 250거래일, 나눠 보기")
        w()
        rows = []
        lv = s[(s["h"] == 250) & (s["kind"] == "level")]
        ct = s[(s["h"] == 250) & (s["kind"] == "contrast")]
        for (st, sn), g in lv.groupby(["slice_type", "slice"], sort=False):
            gi = g.set_index("item")
            if gi.loc["ALL", "n"] == 0:
                continue
            c = ct[(ct["slice_type"] == st) & (ct["slice"] == sn)].set_index("item")

            def cc(name):
                r = c.loc[name]
                return ppr(r["mean"], r["lo"], r["hi"]) if r["n"] > 0 else "—"

            rows.append([f"{st}: {sn}" if st != "전체" else "**전체**", int(gi.loc["ALL", "n"]), pct(gi.loc["IDX", "mean"]), pct(gi.loc["ALL", "mean"]),
                         pct(gi.loc["POOL", "mean"]), pct(gi.loc["TOP15", "mean"]), pct(gi.loc["ACCT", "mean"]) + (f" ({int(gi.loc['ACCT', 'n'])})" if gi.loc["ACCT", "n"] else ""),
                         cc("ALL − IDX"), cc("POOL − ALL"), cc("TOP15 − POOL"), cc("ACCT − TOP15")])
        table(["묶음", "코호트 수", "지수", "폭락주 전체", "게이트 통과 풀", "상위 15", "계좌가 산 것(코호트 수)", "전체 − 지수", "풀 − 전체", "상위 15 − 풀", "계좌 − 상위 15"], rows)
        w(f"### {MK[mk]} — 지평별(전체 코호트)")
        w()
        rows = []
        for h in (60, 120, 250):
            lvh = s[(s["h"] == h) & (s["kind"] == "level") & (s["slice_type"] == "전체")].set_index("item")
            cth = s[(s["h"] == h) & (s["kind"] == "contrast") & (s["slice_type"] == "전체")].set_index("item")
            rows.append([f"{h}거래일", int(lvh.loc["ALL", "n"]), pct(lvh.loc["IDX", "mean"]), pct(lvh.loc["ALL", "mean"]), pct(lvh.loc["FUND4", "mean"]),
                         pct(lvh.loc["POOL", "mean"]), pct(lvh.loc["TOP15", "mean"]), pct(lvh.loc["TOP6", "mean"]), pct(lvh.loc["ACCT", "mean"]),
                         ppr(*cth.loc["ALL − IDX", ["mean", "lo", "hi"]]), f"{cth.loc['ALL − IDX', 'share_pos']:.0%}",
                         ppr(*cth.loc["POOL − ALL", ["mean", "lo", "hi"]]), ppr(*cth.loc["TOP15 − POOL", ["mean", "lo", "hi"]]),
                         f"{cth.loc['TOP15 − POOL', 'share_pos']:.0%}", ppr(*cth.loc["ACCT − TOP15", ["mean", "lo", "hi"]])])
        table(["지평", "코호트 수", "지수", "폭락주 전체", "재무 4신호", "풀", "상위 15", "상위 6", "계좌", "전체 − 지수", "지수를 이긴 코호트", "풀 − 전체",
               "상위 15 − 풀", "풀을 이긴 코호트", "계좌 − 상위 15"], rows)
        g = co[(co["market"] == mk)].groupby("group")["n"].mean()
        w(f"코호트당 평균 종목 수: 전체 {g['ALL']:.0f} · 재무 4신호 {g['FUND4']:.0f} · 풀 {g['POOL']:.0f} · 상위 15 {g['TOP15']:.1f} · 계좌가 산 달의 매수 {g['ACCT']:.1f}")
        w()
    p = EXP / "attr_market_ew_summary.csv"
    if p.exists():
        me = pd.read_csv(p)
        w("### (추가) 지수 → 모든 종목 동일가중 → 폭락주 — 250거래일, 종가 기준")
        w()
        for mk in ("KR", "US"):
            s = me[(me["market"] == mk) & (me["h"] == 250)]
            rows = []
            for (st, sn), g in s.groupby(["slice_type", "slice"], sort=False):
                gi = g.set_index("item")
                if gi.loc["지수", "n"] == 0:
                    continue
                rows.append([f"{st}: {sn}" if st != "전체" else "**전체**", int(gi.loc["지수", "n"]), pct(gi.loc["지수", "mean"]), pct(gi.loc["모든 종목 동일가중", "mean"]),
                             pct(gi.loc["폭락주가 아닌 종목", "mean"]), pct(gi.loc["폭락주(종가 기준)", "mean"]),
                             ppr(*gi.loc["모든 종목 동일가중 − 지수", ["mean", "lo", "hi"]]), ppr(*gi.loc["폭락주 − 모든 종목 동일가중", ["mean", "lo", "hi"]]),
                             ppr(*gi.loc["폭락주 − 폭락주가 아닌 종목", ["mean", "lo", "hi"]]), f"{gi.loc['폭락주 − 폭락주가 아닌 종목', 'share_pos']:.0%}"])
            w(f"**{MK[mk]}**")
            w()
            table(["묶음", "코호트 수", "지수", "모든 종목 동일가중", "폭락주가 아닌 종목", "폭락주", "동일가중 − 지수", "폭락주 − 동일가중", "폭락주 − 아닌 종목", "폭락주가 앞선 코호트"], rows)


# ---------------------------------------------------------------------- §3 폭포
def waterfall() -> None:
    lv = pd.read_csv(EXP / "attr_waterfall_levels.csv")
    st = pd.read_csv(EXP / "attr_waterfall_steps.csv")
    rd = pd.read_csv(EXP / "attr_random_levels.csv")
    cn = pd.read_csv(EXP / "attr_contrasts.csv")
    meta = json.loads((EXP / "attr_waterfall.json").read_text(encoding="utf-8"))["meta"]
    chain = ["W0", "W1", "W2", "W3", "W4", "W5", "W6", "W7", "W8"]
    rchain = ["W0", "W2", "W2", "W2", "W2s", "W5", "W6", "W7", "W8"]
    w("## 폭포 — 지수에서 운영 계좌까지")
    w()
    for mk in ("KR", "US"):
        m = meta[mk]
        L = lv[lv["market"] == mk].set_index("account")
        S = st[st["market"] == mk]
        Rd = rd[rd["market"] == mk].set_index("account")
        w(f"### {MK[mk]} — {m['start']} ~ {m['end']} ({m['years']:.2f}년, {m['n_months']}개월)")
        w()
        rows = []
        for i, a in enumerate(chain):
            l = L.loc[a]
            if i == 0:
                rows.append([f"W0 {l['label']}", pct(l["cagr"]), "—", pc0(l["mdd"]), "—", pc0(l["invested_mean"]), "—", "—", "—", "—"])
                continue
            s = S[S["step"] == i].iloc[0]
            ra = rchain[i]
            rlev = Rd.loc[ra] if ra in Rd.index else None
            rnd_level = pct(rlev["cagr_mean"]) if rlev is not None else pct(L.loc[ra, "cagr"])
            rnd_d = ppr(s.get("rand_d_ret"), s.get("rand_d_ret_lo"), s.get("rand_d_ret_hi")) if rchain[i] != rchain[i - 1] else "(같음)"
            rows.append([f"W{i} {l['label']}", pct(l["cagr"]), ppr(s["d_ret"], s["d_ret_lo"], s["d_ret_hi"]), pc0(l["mdd"]),
                         ppr(s["d_mdd"], s["d_mdd_lo"], s["d_mdd_hi"]), pc0(l["invested_mean"]), pp(s["d_invested"]),
                         f"{int(l['n_pos']):,}" if ok(l.get("n_pos")) else "—", rnd_level, rnd_d])
        table(["단계", "연 수익", "앞 단계 대비(연, 로그) [95% 범위]", "최대 낙폭", "낙폭 변화(+ = 깊어짐) [범위]", "투자 비중", "비중 변화", "포지션 수",
               "무작위 사슬: 연 수익", "무작위 사슬: 앞 단계 대비 [범위]"], rows)
        tot = cn[(cn["market"] == mk) & (cn["contrast"] == "운영 계좌 − 지수")].iloc[0]
        w(f"합계(W8 − W0): {ppr(tot['d_ret'], tot['d_ret_lo'], tot['d_ret_hi'])} · 단계별 차이의 합 = {pp(S[S['step'].between(1, 8)]['d_ret'].sum())}")
        w()
        # 구간별
        pn = m["periods"]
        w(f"**구간별 단계 크기(연 로그수익 차이) — {MK[mk]}** · 구간의 달 수: " + ", ".join(f"{p} {n}개월" for p, n in zip(pn, m["period_months"])))
        w()
        rows = []
        for i, a in enumerate(chain):
            if i == 0:
                rows.append([f"W0 {L.loc[a, 'label']} (수준)"] + [pct(L.loc[a, f"p{j}_ann_log"]) for j in range(len(pn))] + ["—"] * len(pn))
                continue
            s = S[S["step"] == i].iloc[0]
            rows.append([f"W{i} {L.loc[a, 'label']}"] + [ppr(s[f"p{j}_d_ret"], s.get(f"p{j}_lo"), s.get(f"p{j}_hi")) for j in range(len(pn))]
                        + [pp(s.get(f"rand_p{j}_d_ret")) if rchain[i] != rchain[i - 1] else "(같음)" for j in range(len(pn))])
        rows.append(["W8 운영 계좌 (수준)"] + [pct(L.loc["W8", f"p{j}_ann_log"]) for j in range(len(pn))] + [pct(Rd.loc["W8", f"p{j}_ann_log_mean"]) for j in range(len(pn))])
        table(["단계"] + [f"순위 사슬: {p}" for p in pn] + [f"무작위 사슬: {p}" for p in pn], rows)
        # 구간별 낙폭 수준
        rows = [[f"{a} {L.loc[a, 'label']}"] + [pc0(L.loc[a, f"p{j}_mdd"]) for j in range(len(pn))] for a in chain]
        w(f"**구간 안의 최대 낙폭(수준) — {MK[mk]}**")
        w()
        table(["계좌"] + pn, rows)
        # 순위 − 무작위
        rows = []
        for i in range(2, 9):
            s = S[S["step"] == 100 + i].iloc[0]
            a = chain[i]
            pcts = f"{Rd.loc[a, 'ranked_pctile']:.0%}" if a in Rd.index and ok(Rd.loc[a].get("ranked_pctile")) else "—"
            rows.append([f"W{i} {L.loc[a, 'label']}", ppr(s["d_ret"], s["d_ret_lo"], s["d_ret_hi"]), pcts]
                        + [pp(s[f"p{j}_d_ret"]) for j in range(len(pn))])
        w(f"**같은 단계에서 순위 계좌 − 무작위 평균 — {MK[mk]}**")
        w()
        table(["단계", "연 수익 차이 [범위]", "무작위 1,000개 안에서 순위 계좌의 자리"] + pn, rows)
        # 무작위 분포
        rows = []
        for a in ("W5", "W6", "W7", "W8"):
            r = Rd.loc[a]
            rows.append([f"{a} {L.loc[a, 'label']}", pct(L.loc[a, "cagr"]), f"{pct(r['cagr_p05'])} / {pct(r['cagr_p50'])} / {pct(r['cagr_p95'])}",
                         pc0(L.loc[a, "mdd"]), pc0(r["mdd_p50"]), pc0(L.loc[a, "invested_mean"]), pc0(r["invested_mean"]),
                         f"{int(L.loc[a, 'n_pos'])}", f"{r['n_pos_mean']:.0f}", pc0(L.loc[a, "stop_share"]), pc0(r["stop_share_mean"])])
        w(f"**계좌 단계의 무작위 분포 — {MK[mk]}**")
        w()
        table(["단계", "순위: 연 수익", "무작위 5% / 중앙 / 95%", "순위: 낙폭", "무작위 중앙 낙폭", "순위: 투자 비중", "무작위", "순위: 포지션", "무작위",
               "순위: 손절 비율", "무작위"], rows)
        # 참고 행
        rows = []
        for a in ("W1f", "W3_6", "W3_30", "W3_50", "W2s", "W2sx", "W4x", "W3w", "W4w", "W5a", "W6a", "W6b"):
            if a not in L.index:
                continue
            l = L.loc[a]
            rows.append([f"{a} {l['label']}", pct(l["cagr"]), pc0(l["mdd"]), pc0(l["invested_mean"]), f"{int(l['n_pos']):,}" if ok(l.get("n_pos")) else "—"])
        w(f"**참고 계좌(수준) — {MK[mk]}**")
        w()
        table(["계좌", "연 수익", "최대 낙폭", "투자 비중", "포지션 수"], rows)
        rows = []
        for s in S[S["step"] >= 200].itertuples():
            rows.append([s.label, ppr(s.d_ret, s.d_ret_lo, s.d_ret_hi), ppr(s.d_mdd, s.d_mdd_lo, s.d_mdd_hi), pp(s.d_invested),
                         (pp(s.rand_d_ret) + f" ({s.rand_share_pos:.0%})") if ok(getattr(s, "rand_share_pos", np.nan)) else "—"]
                        + [pp(getattr(s, f"p{j}_d_ret")) for j in range(len(pn))])
        w(f"**참고 대비 — {MK[mk]}**")
        w()
        table(["대비(앞 − 뒤)", "연 수익 차이 [범위]", "낙폭 차이 [범위]", "투자 비중 차이", "무작위 계좌 평균 차이(앞선 시드)"] + pn, rows)
        # 하나씩 끈 것·레버
        C_ = cn[cn["market"] == mk]
        rows = []
        for c in C_.itertuples():
            rnd = (pp(c.rand_d_ret) + f" ({c.rand_share_pos:.0%})") if ok(getattr(c, "rand_share_pos", np.nan)) else "—"
            rmd = (pp(c.rand_d_mdd_mean) + f" ({c.rand_share_mdd_deeper:.0%})") if ok(getattr(c, "rand_d_mdd_mean", np.nan)) else "—"
            rows.append([c.contrast, ppr(c.d_ret, c.d_ret_lo, c.d_ret_hi), pp(c.mde), ppr(c.d_mdd, c.d_mdd_lo, c.d_mdd_hi)]
                        + [ppr(getattr(c, f"p{j}_d_ret"), getattr(c, f"p{j}_lo", np.nan), getattr(c, f"p{j}_hi", np.nan)) for j in range(len(pn))]
                        + [rnd] + [pp(getattr(c, f"rand_p{j}_d_ret", np.nan)) for j in range(len(pn))] + [rmd, pp(getattr(c, "d_invested", np.nan))])
        w(f"**운영 계좌에서 하나씩만 바꾼 것 — {MK[mk]}** (바꾼 것 − 운영 계좌)")
        w()
        table(["바꾼 것", "연 수익 차이 [범위]", "잡아낼 수 있는 최소 차이", "낙폭 차이(+ = 깊어짐) [범위]"] + [f"{p} [범위]" for p in pn]
              + ["무작위 계좌 평균 차이(앞선 시드)"] + [f"무작위: {p}" for p in pn] + ["무작위 낙폭 차이(더 깊은 시드)", "투자 비중 차이"], rows)
    # 현금 항등식
    ch = pd.read_csv(EXP / "attr_cash.csv")
    w("## 현금 — 지수와의 차이를 쉬는 돈과 투자된 돈으로 (일별 단순수익의 합, 연 환산)")
    w()
    rows = []
    for c in ch.itertuples():
        rows.append([MK[c.market], c.period, pct(c.index_sum), pct(c.account_sum), pp(c.gap), pp(c.idle_cash_part), pp(c.invested_part),
                     pc0(c.idle_cash_part / c.gap) if abs(c.gap) > 1e-9 else "—", pc0(c.avg_w), pct(c.invested_money_ret_ann), pct(c.index_on_same_days_ann)])
    table(["시장", "구간", "지수", "운영 계좌", "차이", "쉬는 돈 몫", "투자된 돈 몫", "쉬는 돈의 비중", "평균 투자 비중", "투자된 돈 1원의 연 수익", "같은 날·같은 비중의 지수"], rows, "ll" + "r" * 9)
    p = EXP / "attr_invested.csv"
    if p.exists():
        iv = pd.read_csv(p)
        w("## 투자된 돈 1원이 1년에 번 것 (산술: Σ그날 손익 ÷ Σ그날 일한 돈 × 252)")
        w()
        for mk in ("KR", "US"):
            g = iv[(iv["market"] == mk) & (iv["label"] != "차이")]
            pn = [x for x in dict.fromkeys(g["period"]) if x != "전체"]
            rows = []
            for a, x in g.groupby("account", sort=False):
                t = x[x["period"] == "전체"].iloc[0]
                rows.append([f"{a} {t['label']}", pc0(t["invested_share"]), ppr(t["ret_per_invested"], t["lo"], t["hi"]).replace("%p", "%"), pct(t["index_same_exposure"]),
                             ppr(t["excess_vs_index"], t["excess_lo"], t["excess_hi"])]
                            + [pct(x[x["period"] == q]["ret_per_invested"].iloc[0]) for q in pn])
            w(f"**{MK[mk]}**")
            w()
            table(["계좌", "평균 투자 비중", "투자된 돈 1원의 연 수익 [범위]", "같은 날·같은 비중의 지수", "지수 대비 [범위]"] + pn, rows)
            d = iv[(iv["market"] == mk) & (iv["label"] == "차이")]
            rows = [[r.account, ppr(r.ret_per_invested, r.lo, r.hi)] + [pp(getattr(r, f"p{j}")) for j in range(len(pn))] for r in d.itertuples()]
            table(["차이(투자된 돈 1원당)", "전체 [범위]"] + pn, rows)


# ---------------------------------------------------------------------- §4 손절 검시 · §7 재진입
SETN = {"A": "A 운영 계좌의 거래", "M": "M 월말 상위 15 전부", "P": "P 월말 풀 전부", "D": "D 12-29 분기말 상위 30"}


def stops() -> None:
    lg = pd.read_csv(EXP / "attr_stops_long.csv")
    gr = pd.read_csv(EXP / "attr_stop_grid.csv", dtype={"k": str}).rename(columns=lambda c: c.replace("vs_2.5", "vs25"))
    rs = pd.read_csv(EXP / "attr_rank_stop.csv")
    re_ = pd.read_csv(EXP / "attr_reentry.csv")
    w("## 손절 검시")
    w()

    def get(mk, st, stat, h=None):
        d = lg[(lg["market"] == mk) & (lg["set"] == st) & (lg["stat"] == stat)]
        if h is not None:
            d = d[d["h"] == h]
        return d.iloc[0] if len(d) else None

    def v(mk, st, stat, f=pc0, h=None, rng=True):
        r = get(mk, st, stat, h)
        if r is None:
            return "—"
        if rng and ok(r["lo"]):
            return pcr(r["value"], r["lo"], r["hi"]) if f is pc0 else ppr(r["value"], r["lo"], r["hi"])
        return f(r["value"])

    for mk in ("KR", "US"):
        w(f"### {MK[mk]} — 발동률과 걸린 시간")
        w()
        rows = []
        for st in ("A", "M", "P", "D"):
            n, nc = get(mk, st, "n_positions"), get(mk, st, "n_complete")
            if n is None:
                continue
            rows.append([SETN[st], f"{int(n['value']):,} ({int(n['n_cohorts'])})", f"{int(nc['value']):,}", v(mk, st, "stop_rate_250"),
                         pct(get(mk, st, "stop_loss_pct")["value"]), num(get(mk, st, "stop_loss_r")["value"]) + "R",
                         " / ".join(f"{get(mk, st, f'time_to_stop_p{q}')['value']:.0f}" for q in (10, 25, 50, 75, 90)),
                         " / ".join(pc0(get(mk, st, f"stopped_within_{x}")["value"]) for x in (5, 10, 20, 60))])
        table(["집합", "포지션 수(코호트 수)", "창이 끝난 것", "250거래일 안 손절 발동률 [범위]", "손절 1회의 평균 손실", "R 단위",
               "발동까지 봉 수 10/25/50/75/90% 자리", "5 / 10 / 20 / 60봉 안에 발동한 몫"], rows)
        w(f"### {MK[mk]} — 잡음 기준선: 추세가 0인 무작위 행보(그 종목의 실제 일간 변동성)라면 얼마나 나오나")
        w()
        rows = []
        for st in ("A", "M", "P", "D"):
            if get(mk, st, "stop_rate_random_walk") is None:
                continue
            rows.append([SETN[st], pc0(get(mk, st, "sigma_daily_mean")["value"], 1), v(mk, st, "stop_trigger_rate", rng=False), v(mk, st, "stop_rate_random_walk", rng=False),
                         v(mk, st, "stop_minus_random_walk", f=pp), v(mk, st, "winner_share", rng=False), v(mk, st, "winner_share_random_walk", rng=False),
                         v(mk, st, "winner_minus_random_walk", f=pp)]
                        + [x for nm in ("e", "1r", "2r") for x in (v(mk, st, f"back_{nm}_cl_by_time_exit", rng=False), v(mk, st, f"back_{nm}_random_walk", rng=False),
                                                                    v(mk, st, f"back_{nm}_cl_minus_random_walk", f=pp))])
        table(["집합", "일간 변동성(평균)", "손절 발동: 실제", "무작위 행보", "차이 [범위]", "+30% 승자: 실제", "무작위 행보", "차이 [범위]",
               "손절 뒤 진입가 회복(종가): 실제", "무작위 행보", "차이 [범위]", "+1R 회복: 실제", "무작위 행보", "차이 [범위]", "+2R 회복: 실제", "무작위 행보", "차이 [범위]"], rows)
        w(f"### {MK[mk]} — 손절된 뒤의 수익 (체결가 기준)")
        w()
        rows = []
        for st in ("A", "M", "P", "D"):
            for h in (20, 60, 120, 250):
                r = get(mk, st, "post_raw", h)
                if r is None:
                    continue
                rel, ix = get(mk, st, "post_rel", h), get(mk, st, "post_index", h)
                rows.append([SETN[st], f"{h}거래일", f"{int(r['n_pos']):,} ({int(r['n_cohorts'])})", ppr(r["value"], r["lo"], r["hi"]).replace("%p", "%"),
                             pct(r["median"]), v(mk, st, "post_up_share", h=h, rng=False), pct(ix["value"]),
                             ppr(rel["value"], rel["lo"], rel["hi"]), pp(rel["median"]), v(mk, st, "post_beat_index_share", h=h, rng=False),
                             ppr(*get(mk, st, "post_rel_cohort_mean", h)[["value", "lo", "hi"]])])
        table(["집합", "체결 뒤", "건수(코호트)", "평균 [범위]", "중앙", "오른 비율", "같은 기간 지수", "지수 대비 평균 [범위]", "지수 대비 중앙",
               "지수를 이긴 비율", "지수 대비 — 코호트 평균의 평균 [범위]"], rows, "ll" + "r" * 9)
        w(f"### {MK[mk]} — 손절된 뒤 다시 올라온 비율 (고가 기준)")
        w()
        rows = []
        for st in ("A", "M", "P", "D"):
            if get(mk, st, "back_e_hi_by_time_exit") is None:
                continue
            rows.append([SETN[st]] + [v(mk, st, f"back_{nm}_hi_by_time_exit") for nm in ("e", "1r", "2r")]
                        + [v(mk, st, f"back_{nm}_cl_by_time_exit", rng=False) for nm in ("e",)]
                        + [v(mk, st, f"back_{nm}_hi_within_250_after") for nm in ("e", "1r", "2r")])
        table(["집합", "원래 청산일까지: 진입가 위 [범위]", "+1R 위", "+2R 위", "(종가 기준) 진입가 위", "체결 뒤 250거래일 안: 진입가 위", "+1R 위", "+2R 위"], rows)
        w(f"### {MK[mk]} — 승자(손절 없이 들고 있으면 종가가 한 번이라도 +30% 이상)의 역행폭")
        w()
        rows = []
        for st in ("A", "M", "P", "D"):
            if get(mk, st, "winner_share") is None:
                continue
            q = lambda b, p_: (lambda r: numr(r["value"], r["lo"], r["hi"], 1).replace("+", "") if r is not None else "—")(get(mk, st, f"winner_mae_{b}_p{p_}"))  # noqa: E731
            rows.append([SETN[st], v(mk, st, "winner_share"), v(mk, st, "stopped_that_were_winners"), v(mk, st, "winners_cut_by_2.5"),
                         v(mk, st, "winner_never_below_entry", rng=False), q("close", 50), q("close", 80), q("close", 90),
                         " / ".join((lambda r: f"{r['value']:.1f}" if r is not None else "—")(get(mk, st, f"winner_mae_low_p{p_}")) for p_ in (50, 80, 90))])
        table(["집합", "승자의 비율 [범위]", "손절된 것 가운데 승자였던 몫", "승자 가운데 2.5×ATR 손절이 +30% 전에 자른 몫", "한 번도 진입가 아래로 종가가 안 내려간 승자",
               "승자 50%를 지키는 폭(×ATR, 종가) [범위]", "80%", "90%", "저가 기준 50 / 80 / 90%"], rows)
        w(f"### {MK[mk]} — 손절 폭 격자 (창이 끝난 포지션, 고르지 않는다)")
        w()
        for st in ("M", "P", "D", "A"):
            g = gr[(gr["market"] == mk) & (gr["set"] == st)]
            if g.empty:
                continue
            rows = []
            for r in g.itertuples():
                rows.append([("손절 없음" if r.k == "none" else f"{r.k}×ATR"), pcr(r.winners_kept, r.winners_kept_lo, r.winners_kept_hi) if ok(getattr(r, "winners_kept", np.nan)) else "—",
                             pc0(r.stop_rate), pct(r.loss_when_stopped), num(r.loss_when_stopped_r) + "R" if ok(r.loss_when_stopped_r) else "—",
                             pc0(r.size_vs25), pc0(r.cap_share), pct(r.ret_mean), pct(r.ret_median), pct(r.ret_p05),
                             ppr(r.d_ret_vs25, r.d_ret_vs25_lo, r.d_ret_vs25_hi),
                             f"{r.contrib_mean * 100:+.2f}%", ppr(r.d_contrib_vs25, r.d_contrib_vs25_lo, r.d_contrib_vs25_hi, 2),
                             numr(r.r_mean, r.r_mean_lo, r.r_mean_hi)])
            w(f"**{SETN[st]}** — 포지션 {int(g['n_pos'].iloc[0]):,}개, 코호트 {int(g['n_cohorts'].iloc[0])}개, 승자 {int(g['n_winners'].iloc[0]) if 'n_winners' in g and ok(g['n_winners'].iloc[0]) else 0}개")
            w()
            table(["손절 폭", "지킨 승자 [범위]", "발동률", "손절된 것의 평균 손실", "R 단위", "포지션 크기(2.5× 대비, 15% 상한 반영)", "15% 상한에 걸린 몫", "포지션 평균 수익", "중앙",
                   "하위 5%", "2.5× 대비 평균 차이 [범위]", "계좌 기여(자산 대비, 포지션당)", "2.5× 대비 기여 차이 [범위]", "R배수 평균 [범위]"], rows)
        # 순위 × 손절
        w(f"### {MK[mk]} — (탐색) 순위와 손절의 상호작용 — 풀 안, 창이 끝난 포지션")
        w()
        ic = rs[(rs["market"] == mk) & (rs["table"] == "ic")]
        tg = list(dict.fromkeys(ic["target"]))
        rows = []
        for sg, g in ic.groupby("signal", sort=False):
            gi = g.set_index("target")
            rows.append([sg] + [numr(gi.loc[t, "value"], gi.loc[t, "lo"], gi.loc[t, "hi"], 3) for t in tg])
        table(["신호(달별 순위 상관의 평균 [범위])"] + tg, rows)
        for tab, name in (("L 5분위", "L 5분위(5 = 점수가 가장 높은 쪽)"), ("ATR% 3분위", "ATR% 3분위(3 = 변동성이 가장 큰 쪽)"), ("상위 15 대 나머지", "")):
            g = rs[(rs["market"] == mk) & (rs["table"] == tab)]
            rows = [[f"{r.signal}", f"{int(r.n_pos):,}", pcr(r.stop_rate, r.stop_rate_lo, r.stop_rate_hi), pct(r.ret_stop), pct(r.ret_nostop),
                     numr(r.r_mean, r.r_mean_lo, r.r_mean_hi), f"{r.contrib * 100:+.2f}%", num(r.atr_pct, 1) + "%", pc0(r.weight, 1), num(r.tr_ratio),
                     pc0(r.winner), num(r.trig_median, 0), pct(r.stop_loss_pct)] for r in g.itertuples()]
            w(f"**{name or tab}**")
            w()
            table(["묶음", "포지션", "손절 발동률 [범위]", "손절을 둔 평균 수익", "손절 없는 평균 수익", "R배수 [범위]", "계좌 기여(포지션당)", "ATR%", "포지션 비중",
                   "진입 뒤 20봉 변동폭 ÷ ATR", "승자 비율", "발동까지 봉 수(중앙)", "손절 1회 손실"], rows)
        g = rs[(rs["market"] == mk) & (rs["table"] == "상위 15 − 나머지")]
        nm = {"stop_rate": "손절 발동률", "ret_stop": "손절을 둔 수익", "ret_nostop": "손절 없는 수익", "r_mean": "R배수", "contrib": "계좌 기여(손절)",
              "contrib_nostop": "계좌 기여(무손절)", "tr_ratio": "진입 뒤 변동폭 ÷ ATR", "atr_pct": "ATR%(%p가 아니라 % 단위)", "weight": "포지션 비중"}
        rows = []
        for r in g.itertuples():
            if r.signal in ("r_mean", "tr_ratio", "atr_pct"):
                rows.append([nm[r.signal], numr(r.value, r.lo, r.hi, 2)])
            else:
                rows.append([nm[r.signal], ppr(r.value, r.lo, r.hi, 2 if "contrib" in r.signal else 1)])
        w("**상위 15 − 풀의 나머지 (달 군집 범위)**")
        w()
        table(["항목", "차이 [범위]"], rows)
    # 재진입
    w("## 재진입 — 손절 체결 뒤 60거래일 안에 같은 종목을 다시 산 것")
    w()
    for mk in ("KR", "US"):
        rows = []
        for st in ("A", "M", "D"):
            g = re_[(re_["market"] == mk) & (re_["set"] == st) & (re_["base"] == "창이 끝난 것")]
            for r in g.itertuples():
                if r.cat.startswith("차이"):
                    continue
                rows.append([SETN[st], r.cat, f"{int(r.n_pos):,} ({int(r.n_cohorts)})",
                             pcr(r.stop_rate, getattr(r, "stop_rate_lo", np.nan), getattr(r, "stop_rate_hi", np.nan)),
                             ppr(r.ret_mean, getattr(r, "ret_mean_lo", np.nan), getattr(r, "ret_mean_hi", np.nan)).replace("%p", "%"), pct(r.ret_median),
                             numr(r.r_mean, getattr(r, "r_mean_lo", np.nan), getattr(r, "r_mean_hi", np.nan))])
            d = g[g["cat"].str.startswith("차이")].set_index("stat")
            if len(d):
                rows.append([SETN[st], "**차이(재진입 − 그 밖)**", "", ppr(d.loc["stop_rate", "value"], d.loc["stop_rate", "lo"], d.loc["stop_rate", "hi"]),
                             ppr(d.loc["ret_mean", "value"], d.loc["ret_mean", "lo"], d.loc["ret_mean", "hi"]), "",
                             numr(d.loc["r_mean", "value"], d.loc["r_mean", "lo"], d.loc["r_mean", "hi"])])
        w(f"**{MK[mk]}** (끝난 포지션)")
        w()
        table(["집합", "구분", "포지션(코호트)", "손절 발동률 [범위]", "평균 수익 [범위]", "중앙", "R배수 [범위]"], rows, "ll" + "r" * 5)


# ---------------------------------------------------------------------- §5 이익의 출처(탐색)
def profit() -> None:
    cc = pd.read_csv(EXP / "attr_profit_conc.csv")
    ft = pd.read_csv(EXP / "attr_profit_features.csv")
    w("## (탐색) 이익은 어디서 나오나")
    w()
    rows = []
    for r in cc.itertuples():
        if not ok(getattr(r, "mean_all", np.nan)):
            continue
        isamt = "금액" in r.measure
        f = (lambda x: f"{x:+.4f}") if isamt else pct
        rows.append([MK[r.market], {"A": "A 계좌", "M": "M 상위 15", "P": "P 풀", "ALL": "폭락주 전체"}[r.set], r.measure, f"{int(r.n):,}", f(r.mean_all), f(r.median_all),
                     pc0(r.win_share), f"{int(r.n_top10)}", pc0(r.top10_share_of_gross_profit), f(r.mean_top10),
                     (f(r.mean_rest90) + (f" [{r.mean_rest90_lo * 100:+.1f} ~ {r.mean_rest90_hi * 100:+.1f}]" if (not isamt and ok(r.mean_rest90_lo)) else "")),
                     (f"{r.sum_all:+.3f} = {r.sum_top10:+.3f} + {r.sum_rest:+.3f}" if isamt else "—")])
    table(["시장", "집합", "잰 것", "포지션", "평균", "중앙", "이긴 비율", "상위 10% 개수", "상위 10%가 이익 합계에서 차지하는 몫", "상위 10%의 평균", "나머지 90%의 평균 [범위]",
           "손익 합 = 상위 10% + 나머지"], rows, "lll" + "r" * 9)
    p = EXP / "attr_r_stats.csv"
    if p.exists():
        rs = pd.read_csv(p)
        lv = pd.read_csv(EXP / "attr_waterfall_levels.csv")
        meta = json.loads((EXP / "attr_waterfall.json").read_text(encoding="utf-8"))["meta"]
        w("**R배수(수익 ÷ 처음 건 위험)의 분포와 계좌의 산수** — 기대 연 수익 ≈ 연 포지션 수 × 포지션당 위험 1% × 평균 R, 한 해의 흔들림 ≈ √연 포지션 수 × 1% × R의 표준편차")
        w()
        rows = []
        for r in rs.itertuples():
            ppy = float(lv[(lv["market"] == r.market) & (lv["account"] == "W8")]["n_pos"].iloc[0]) / meta[r.market]["years"]
            rows.append([MK[r.market], {"A": "A 계좌", "M": "M 상위 15", "P": "P 풀"}[r.set], r.measure, f"{int(r.n):,}",
                         numr(r.r_mean, r.r_mean_lo, r.r_mean_hi), num(r.r_sd), num(r.r_median), f"{r.r_p05:+.2f} / {r.r_p95:+.2f}", f"{r.r_max:+.1f}",
                         pc0(r.share_pos), pc0(r.share_above_2r), f"{r.n_for_2se:,.0f}" if ok(r.n_for_2se) else "—", f"{ppy:.1f}",
                         pct(ppy * 0.01 * r.r_mean), f"±{np.sqrt(ppy) * 0.01 * r.r_sd * 100:.1f}%p",
                         f"{r.n_for_2se / ppy:,.0f}년" if ok(r.n_for_2se) else "—"])
        table(["시장", "집합", "잰 것", "포지션", "평균 R [범위]", "표준편차", "중앙", "하위 5% / 상위 5%", "최대", "이긴 비율", "+2R 이상", "평균이 0과 구분되는 데 필요한 포지션 수",
               "운영 계좌의 연 포지션 수", "→ 기대 연 수익", "한 해의 흔들림(1 표준편차)", "구분에 걸리는 햇수"], rows, "lll" + "r" * 13)
    for con in list(dict.fromkeys(ft["contrast"])):
        g = ft[ft["contrast"] == con]
        a, b = g[g["market"] == "KR"].set_index("feature"), g[g["market"] == "US"].set_index("feature")
        rows = []
        for f in list(dict.fromkeys(g["feature"])):
            def cell(x):
                if f not in x.index or not ok(x.loc[f, "diff"]):
                    return ["—", "—", "—"]
                r = x.loc[f]
                star = "*" if ok(r["lo"]) and (r["lo"] > 0 or r["hi"] < 0) else ""
                return [f"{r['winners']:.2f} / {r['losers']:.2f}", f"{r['diff']:+.2f} [{r['lo']:+.2f} ~ {r['hi']:+.2f}]{star}" if ok(r["lo"]) else f"{r['diff']:+.2f}",
                        f"{r['diff_in_sd']:+.2f}" if ok(r["diff_in_sd"]) else "—"]
            ca, cb = cell(a), cell(b)
            same = ""
            if f in a.index and f in b.index and ok(a.loc[f, "diff"]) and ok(b.loc[f, "diff"]):
                sa = ok(a.loc[f, "lo"]) and (a.loc[f, "lo"] > 0 or a.loc[f, "hi"] < 0)
                sb = ok(b.loc[f, "lo"]) and (b.loc[f, "lo"] > 0 or b.loc[f, "hi"] < 0)
                if np.sign(a.loc[f, "diff"]) == np.sign(b.loc[f, "diff"]):
                    same = "같음" + ("(둘 다 *)" if sa and sb else "")
                else:
                    same = "반대"
            rows.append([f] + ca + cb + [same])
        w(f"**{con}** — 앞 / 뒤 묶음의 평균, 차이 [달 블록 범위] (* = 범위가 0을 벗어남), 차이 ÷ 횡단면 표준편차")
        w()
        table(["특징", "한국: 앞 / 뒤", "한국: 차이", "한국: 표준편차 단위", "미국: 앞 / 뒤", "미국: 차이", "미국: 표준편차 단위", "두 시장의 부호"], rows, "l" + "r" * 6 + "l")


def main() -> int:
    premise()
    waterfall()
    for name in ("stops", "profit"):
        fn = globals().get(name)
        if fn:
            fn()
    (EXP / "attr_tables.md").write_text("\n".join(OUT) + "\n", encoding="utf-8")
    print(f"→ {EXP / 'attr_tables.md'} ({len(OUT)}줄)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
