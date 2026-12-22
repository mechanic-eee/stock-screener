#!/usr/bin/env python3
"""sigcand — share_issuance의 분할·병합(역분할) 오염 점검 (US 패널, PIT).

production `share_change_yoy = (주식수 − 전년 주식수)/전년 주식수`에는 분할 보정이 없다. 폭락주에 흔한
상장유지용 병합(1:10 등)은 −90% = '대규모 자사주 매입'으로 읽혀 share_issuance 100점을 받는다.

방법
  1. 백테스트 패널이 쓴 경로(edgar_pit.pit_rows → _signals_from_rows)를 EDGAR 사실 테이블로 **그대로 에뮬레이션**해
     share_change_yoy 원값을 복원(패널 `_score_share_issuance`와 일치하는지 검증).
  2. Yahoo 분할 이력(exports/sigcand_yahoo_US.json — 이미 받아 둔 것)으로 '진짜 분할·병합'(비율 ≤0.7 또는 ≥1.4) 여부 판정.
  3. ①≤−35% 비율 ②그 관측의 전향수익률 ③결측 처리 시 IC 변화 ④+100% 이상 쪽(분할 vs 진짜 희석) ⑤가드 임계 X 제안.
  4. 참고: 운영 DB(yfinance 재무)의 주식수 YoY 분포.

출력: exports/sigcand_share_split.md, exports/sigcand_share_change_US.parquet
Usage: python backtest/sigcand_share_split.py
"""
from __future__ import annotations

import json
import sqlite3
from datetime import date

import numpy as np
import pandas as pd

import sigcand_common as C

SH_TAGS = ["CommonStockSharesOutstanding", "CommonStockSharesIssued"]   # = edgar_pit.TAGS["shares"]


def _d(s: str) -> date:
    return date.fromisoformat(s[:10])


def emulate(panel: pd.DataFrame, facts: pd.DataFrame, t2c: dict) -> pd.DataFrame:
    """edgar_pit.pit_rows + fundamentals._signals_from_rows의 주식수 YoY를 그대로 재현."""
    ann = facts[facts["form"].isin(["10-K", "10-K/A"]) & (facts["fp"] == "FY")]
    # 회사별 shares 태그 = us-gaap에서 처음 '존재'하는 태그(_facts_for와 동일), 없으면 dei
    pres = facts[facts["tag"].isin(SH_TAGS)].groupby("cik")["tag"].agg(lambda s: set(s.astype(str)))
    sh_tag = {cik: next((t for t in SH_TAGS if t in tags), None) for cik, tags in pres.items()}
    ta: dict = {}
    sh: dict = {}
    for r in ann.itertuples(index=False):
        if r.tag == "Assets" and r.unit == "USD":
            ta.setdefault(r.cik, {}).setdefault(r.end, []).append(r.filed)
        elif r.tag in SH_TAGS or r.tag == "EntityCommonStockSharesOutstanding":
            want = sh_tag.get(r.cik) or "EntityCommonStockSharesOutstanding"
            if r.tag == want:
                sh.setdefault(r.cik, {}).setdefault(r.end, []).append((r.filed, r.val, r.accn))
    recs = []
    for r in panel.itertuples(index=False):
        row = {"ticker": r.ticker, "date": r.date}
        cik = t2c.get(r.ticker)
        T = pd.Timestamp(r.date).strftime("%Y-%m-%d")
        if cik and cik in ta:
            ends = sorted((e for e, fl in ta[cik].items() if any(x <= T for x in fl)), reverse=True)[:3]
            rows = []
            for e in ends:
                cand = [x for x in sh.get(cik, {}).get(e, []) if x[0] <= T]
                best = None
                for x in cand:                      # _annual_by_end: filed가 더 큰 것만 교체(동일 filed는 먼저 본 것)
                    if best is None or x[0] > best[0]:
                        best = x
                rows.append({"end": e, "period": f"{int(e[:4])}-12-31", "sh": best})
            rows = sorted(rows, key=lambda x: x["period"], reverse=True)
            if rows:
                cur = rows[0]
                cd = _d(cur["period"])
                prev, gap = None, 10 ** 9
                for x in rows[1:]:
                    g = abs((cd - _d(x["period"])).days - 365)
                    if g < gap:
                        prev, gap = x, g
                if gap > 60:
                    prev = None
                if cur["sh"] is not None and prev is not None and prev["sh"] is not None and prev["sh"][1] > 0:
                    row["chg"] = (cur["sh"][1] - prev["sh"][1]) / prev["sh"][1]
                    row.update({"e0": cur["end"], "e1": prev["end"], "f0": cur["sh"][0], "f1": prev["sh"][0],
                                "same_accn": cur["sh"][2] == prev["sh"][2], "sh0": cur["sh"][1], "sh1": prev["sh"][1]})
        recs.append(row)
    return pd.DataFrame(recs)


def neutral_diff(d: pd.DataFrame, mask: pd.Series, ret: str, min_n: int = 2) -> tuple[float, float, int]:
    """날짜중립: 날짜별 (그룹 평균 − 나머지 평균)의 평균·t."""
    v = []
    dd = d[[ret, "date"]].assign(m=mask.values).dropna(subset=[ret])
    for _, g in dd.groupby("date"):
        a, b = g.loc[g["m"], ret], g.loc[~g["m"], ret]
        if len(a) >= min_n and len(b) >= 5:
            v.append(a.mean() - b.mean())
    return (float(np.mean(v)) if v else np.nan, C.tstat(v), len(v))


def main() -> int:
    from screener import scoring
    L: list[str] = []

    def emit(s=""):
        print(s, flush=True)
        L.append(s)

    panel = C.load_panel("US")
    cmap = json.loads((C.EXPORTS / "edgar_cache" / "_cik_map.json").read_text(encoding="utf-8"))
    t2c = {t: cmap.get(t.upper()) for t in panel["ticker"].unique()}
    facts = pd.read_parquet(C.EXPORTS / "sigcand_edgar_facts.parquet",
                            columns=["cik", "tag", "unit", "start", "end", "val", "filed", "form", "fp", "accn"])
    facts = facts[facts["cik"].isin({c for c in t2c.values() if c})
                  & facts["tag"].isin(SH_TAGS + ["EntityCommonStockSharesOutstanding", "Assets"])]
    em = emulate(panel, facts, t2c)
    del facts
    yh = json.loads((C.EXPORTS / "sigcand_yahoo_US.json").read_text(encoding="utf-8"))

    def fac(tk, a, b, real=True):
        f = 1.0
        for dt, num, den in yh.get(tk, {}).get("splits", []):
            if a < dt <= b:
                r = num / den
                if real and 0.7 < r < 1.4:
                    continue
                f *= r
        return f

    d = panel.merge(em, on=["ticker", "date"], how="left")
    has = d["chg"].notna()
    d["s_emu"] = d["chg"].map(lambda x: scoring.share_issuance_score(x) if x == x else np.nan)
    both = d.dropna(subset=["s_emu", "_score_share_issuance"])
    emit("## share_issuance — 분할·병합 오염 점검 (US 패널 18,271행 · 31날짜)")
    emit("")
    emit(f"- 에뮬레이션 검증: 패널 `_score_share_issuance` 가용 {d['_score_share_issuance'].notna().mean():.1%} vs 재현 {has.mean():.1%} · "
         f"둘 다 있는 {len(both)}행 중 점수 일치(|차|<0.01) {float(((both['s_emu'] - both['_score_share_issuance']).abs() < 0.01).mean()):.1%} · "
         f"한쪽만 있음: 패널만 {int((d['_score_share_issuance'].notna() & ~has).sum())} / 재현만 {int((~d['_score_share_issuance'].notna() & has).sum())}")
    # 분할 판정: 전년 회계연도 말(e1) 이후 ~ 당해 값이 실린 공시일(f0)까지의 진짜 분할·병합 누적비율
    d["F_e"] = [fac(t, e1, f0) if isinstance(e1, str) else np.nan for t, e1, f0 in zip(d["ticker"], d["e1"], d["f0"])]
    # 기계적 오염 계수: 전년 값의 공시일(f1) 이후 ~ 당해 값 공시일(f0) (같은 공시에서 나온 두 값이면 1)
    d["F_m"] = [1.0 if sa is True else (fac(t, f1, f0) if isinstance(f1, str) else np.nan)
                for t, f1, f0, sa in zip(d["ticker"], d["f1"], d["f0"], d["same_accn"])]
    d["chg_adj"] = (1.0 + d["chg"]) / d["F_m"] - 1.0
    d["s_adj"] = d["chg_adj"].map(lambda x: scoring.share_issuance_score(x) if x == x else np.nan)
    d["rs"] = d["F_e"] <= 0.7          # 병합(역분할) 있음
    d["fs"] = d["F_e"] >= 1.4          # 분할 있음
    A = d[has].copy()
    emit(f"- 주식수 YoY 가용 {len(A)}행. 전년·당해 값이 **같은 공시(accn)** 에서 나온 비율 {float(A['same_accn'].mean()):.1%} "
         "(같은 10-K의 비교표시 열 = 분할 소급 반영 → 오염 없음; 다른 공시면 그 사이 분할·병합이 그대로 YoY에 섞인다)")
    emit(f"- 창(전년 FY말~당해 공시일) 안에 Yahoo 기준 병합(비율≤0.7) 있음 {float(A['rs'].mean()):.1%} · 분할(≥1.4) 있음 {float(A['fs'].mean()):.1%}")
    emit("")
    emit("### ① 분포 — share_change_yoy 구간별 비율과 '병합/분할 확인' 비율")
    emit("")
    emit("| 구간 | 관측수 | 가용 대비 | 점수 | 창 안에 병합 확인 | 창 안에 분할 확인 | 같은 공시 비율 | 250d 날짜중립 초과(구간−나머지) | 120d 〃 |")
    emit("|---|---:|---:|---:|---:|---:|---:|---:|---:|")
    bins = [("≤ −80%", A["chg"] <= -0.80), ("−80 ~ −50%", (A["chg"] > -0.80) & (A["chg"] <= -0.50)),
            ("−50 ~ −35%", (A["chg"] > -0.50) & (A["chg"] <= -0.35)), ("−35 ~ −20%", (A["chg"] > -0.35) & (A["chg"] <= -0.20)),
            ("−20 ~ −10%", (A["chg"] > -0.20) & (A["chg"] <= -0.10)), ("−10 ~ 0%", (A["chg"] > -0.10) & (A["chg"] <= 0.0)),
            ("0 ~ +20%", (A["chg"] > 0.0) & (A["chg"] < 0.20)), ("+20 ~ +100%", (A["chg"] >= 0.20) & (A["chg"] < 1.0)),
            ("+100 ~ +300%", (A["chg"] >= 1.0) & (A["chg"] < 3.0)), ("≥ +300%", A["chg"] >= 3.0)]
    for nm, m in bins:
        g = A[m]
        if len(g) == 0:
            continue
        e250, t250, _ = neutral_diff(A, m, "fwd_250")
        e120, t120, _ = neutral_diff(A, m, "fwd_120")
        emit(f"| {nm} | {len(g)} | {len(g) / len(A):.1%} | {g['s_emu'].mean():.0f} | {float(g['rs'].mean()):.0%} | {float(g['fs'].mean()):.0%} | "
             f"{float(g['same_accn'].mean()):.0%} | {e250:+.1f}%p (t{t250:+.1f}) | {e120:+.1f}%p (t{t120:+.1f}) |")
    emit("")
    lo = A["chg"] <= -0.35
    emit(f"**요청 ①** share_change_yoy ≤ −35%: {int(lo.sum())}행 = 가용의 {lo.mean():.2%} (전체 패널의 {lo.sum() / len(d):.2%}), "
         f"종목 {A.loc[lo, 'ticker'].nunique()}개. 그중 창 안에 병합이 확인되는 것 {float(A.loc[lo, 'rs'].mean()):.0%}.")
    for h in (60, 120, 250):
        e, t, nd = neutral_diff(A, lo, f"fwd_{h}")
        emit(f"**요청 ②** ≤ −35% 관측의 {h}d 전향수익률: 평균 {A.loc[lo, f'fwd_{h}'].mean():+.1f}% (중앙 {A.loc[lo, f'fwd_{h}'].median():+.1f}%) vs "
             f"나머지 {A.loc[~lo, f'fwd_{h}'].mean():+.1f}% (중앙 {A.loc[~lo, f'fwd_{h}'].median():+.1f}%) · 날짜중립 차이 {e:+.1f}%p (t{t:+.1f}, {nd}날짜)")
    ex = A[lo].sort_values("chg").drop_duplicates("ticker").head(12)
    emit("예시(≤ −35%, 종목당 1건): " + " · ".join(
        f"{r.ticker} {pd.Timestamp(r.date).date()} {r.chg:+.0%} (병합계수 {r.F_e:.3g})" for r in ex.itertuples()))
    emit("")
    # ---- ③ IC 변화 ----
    emit("### ③ 결측 처리·보정 시 share_issuance의 per-date IC")
    emit("")
    emit("| 처리 | 가용 | 60d IC (t) | 120d IC (t) | 250d IC (t) | 합성(composite_now) 120d / 250d |")
    emit("|---|---:|---:|---:|---:|---:|")
    W = C.registry_weights()

    def comp_with(col):
        p2 = d.copy()
        p2["_score_share_issuance"] = p2[col]
        return C.weighted_composite(p2, W, C.PRICE_KEYS + C.FUND_KEYS)

    variants = [("현행(패널 점수)", d["_score_share_issuance"])]
    for X in (0.20, 0.35, 0.50, 0.80):
        variants.append((f"chg ≤ −{X:.0%} 결측", d["s_emu"].where(~(d["chg"] <= -X))))
    variants.append(("chg ≤ −35% → 중립 60점(변화 없음과 같은 점수)", d["s_emu"].where(~(d["chg"] <= -0.35), 60.0)))
    variants.append(("병합 확인분만 결측(정답지)", d["s_emu"].where(~d["rs"])))
    variants.append(("분할·병합 확인분 모두 결측", d["s_emu"].where(~(d["rs"] | d["fs"]))))
    variants.append(("분할 이력으로 보정(chg_adj)", d["s_adj"]))
    variants.append(("보정 + |chg_adj| 극단(≤−35%) 결측", d["s_adj"].where(~(d["chg_adj"] <= -0.35))))
    for nm, s in variants:
        d["_v"] = s
        cells = []
        for h in (60, 120, 250):
            r = C.summarize(C.ic_series(d, "_v", f"fwd_{h}"))
            cells.append(C.fmt_ic(r["ic"], r["t"]))
        d["_cc"] = comp_with("_v")
        cc = " / ".join(C.fmt_ic(*[C.summarize(C.ic_series(d, "_cc", f"fwd_{h}"))[k] for k in ("ic", "t")]) for h in (120, 250))
        emit(f"| {nm} | {s.notna().mean():.1%} | " + " | ".join(cells) + f" | {cc} |")
    emit("")
    # ---- ④ +100% 이상 ----
    hi = A["chg"] >= 1.0
    emit("### ④ 반대편 — share_change_yoy ≥ +100% (분할인가 진짜 희석인가)")
    emit("")
    emit(f"- {int(hi.sum())}행 = 가용의 {hi.mean():.2%}. 창 안에 분할(≥1.4) 확인 {float(A.loc[hi, 'fs'].mean()):.0%} · "
         f"병합 확인(병합 뒤에도 주식수 급증 = 극심한 희석) {float(A.loc[hi, 'rs'].mean()):.0%} · 둘 다 없음 {float((~A.loc[hi, 'fs'] & ~A.loc[hi, 'rs']).mean()):.0%}")
    for nm, m in (("분할 확인", hi & A["fs"]), ("분할 없음(진짜 희석)", hi & ~A["fs"])):
        if m.sum() >= 5:
            e, t, nd = neutral_diff(A, m, "fwd_250")
            emit(f"  - {nm}: n={int(m.sum())} · 250d 평균 {A.loc[m, 'fwd_250'].mean():+.1f}% (중앙 {A.loc[m, 'fwd_250'].median():+.1f}%) · "
                 f"날짜중립 초과 {e:+.1f}%p (t{t:+.1f}, {nd}날짜) · 보정 후 chg_adj 중앙 {A.loc[m, 'chg_adj'].median():+.0%}")
    sp = A[A["fs"] | A["rs"]]
    resid = np.log((1.0 + sp["chg"]).clip(lower=1e-6) / sp["F_e"])
    emit(f"- 구분 방법 검증: 창 안에 분할·병합이 있는 {len(sp)}행에서 (1+chg)/누적비율의 로그 잔차 — |잔차|<0.25(=±28% 이내로 설명됨) "
         f"{float((resid.abs() < 0.25).mean()):.0%}, 같은 공시(이미 소급 반영)라 chg가 분할과 무관한 행 {float(sp['same_accn'].mean()):.0%}")
    rs_rows = A[A["rs"]]
    emit(f"- 병합이 있었던 {len(rs_rows)}행의 chg 분포: ≤−35% {float((rs_rows['chg'] <= -0.35).mean()):.0%} · −35~+20% {float(((rs_rows['chg'] > -0.35) & (rs_rows['chg'] < 0.20)).mean()):.0%} · "
         f"≥+20% {float((rs_rows['chg'] >= 0.20).mean()):.0%} → 병합 종목의 250d 날짜중립 초과 {neutral_diff(A, A['rs'], 'fwd_250')[0]:+.1f}%p (t{neutral_diff(A, A['rs'], 'fwd_250')[1]:+.1f})")
    emit("")
    # ---- ⑤ 임계 X ----
    emit("### ⑤ 가드 임계 X — 'chg ≤ −X이면 병합 의심'의 정밀도")
    emit("")
    emit("| X | chg ≤ −X 관측 | 그중 병합 확인(정밀도) | 병합 없이 감소(진짜 매입·소각 추정) | 병합 관측 중 잡히는 비율(재현율: chg≤−X ∩ 병합 / 병합∩chg<0) |")
    emit("|---:|---:|---:|---:|---:|")
    rs_neg = A["rs"] & (A["chg"] < 0)
    for X in (0.10, 0.15, 0.20, 0.25, 0.30, 0.35, 0.50):
        m = A["chg"] <= -X
        emit(f"| {X:.0%} | {int(m.sum())} | {float(A.loc[m, 'rs'].mean()):.0%} | {int((m & ~A['rs']).sum())} | "
             f"{(m & A['rs']).sum() / max(1, rs_neg.sum()):.0%} |")
    nb = A[~A["rs"] & ~A["fs"]]
    q = nb["chg"].quantile([.001, .005, .01, .05, .5, .95, .99])
    emit("")
    emit(f"분할·병합이 없는 관측({len(nb)}행)의 chg 분위: 0.1% {q[.001]:+.0%} · 0.5% {q[.005]:+.0%} · 1% {q[.01]:+.0%} · 5% {q[.05]:+.0%} · "
         f"중앙 {q[.5]:+.1%} · 95% {q[.95]:+.0%} · 99% {q[.99]:+.0%}")
    emit("")
    d[["ticker", "date", "chg", "chg_adj", "F_e", "F_m", "same_accn", "rs", "fs", "s_emu", "s_adj"]].to_parquet(
        C.EXPORTS / "sigcand_share_change_US.parquet", index=False)

    # ---- 참고: 운영 DB(yfinance)의 주식수 YoY ----
    emit("### 참고 — 운영 캐시(yfinance 재무, data/screener.db)의 US 주식수 YoY")
    emit("")
    try:
        con = sqlite3.connect(f"file:{(C.ROOT / 'data' / 'screener.db').as_posix()}?mode=ro", uri=True)
        fx = pd.read_sql_query(
            "SELECT f.ticker, f.period, f.shares FROM fundamentals f JOIN tickers t ON t.ticker=f.ticker "
            "WHERE t.market='US' AND f.shares IS NOT NULL ORDER BY f.ticker, f.period DESC", con)
        con.close()
        rows = []
        for tk, g in fx.groupby("ticker"):
            g = g.sort_values("period", ascending=False)
            cur = g.iloc[0]
            cd = _d(cur["period"])
            best, gap = None, 10 ** 9
            for x in g.iloc[1:].itertuples():
                gg = abs((cd - _d(x.period)).days - 365)
                if gg < gap:
                    best, gap = x, gg
            if best is not None and gap <= 60 and best.shares > 0:
                rows.append({"ticker": tk, "cur": cur["period"], "prev": best.period,
                             "chg": (cur["shares"] - best.shares) / best.shares,
                             "F": fac(tk, best.period, cur["period"]) if tk in yh else np.nan})
        z = pd.DataFrame(rows)
        if len(z):
            emit(f"- US 종목 {fx['ticker'].nunique()}개 중 YoY 계산 가능 {len(z)}개: ≤−35% {int((z['chg'] <= -0.35).sum())}개 · "
                 f"−35~−10% {int(((z['chg'] > -0.35) & (z['chg'] <= -0.10)).sum())}개 · ≥+100% {int((z['chg'] >= 1.0).sum())}개")
            zz = z[(z["chg"] <= -0.35) | (z["chg"] >= 1.0)].sort_values("chg")
            emit("- 극단값: " + (" · ".join(f"{r.ticker} {r.prev}→{r.cur} {r.chg:+.0%}" + (f" (Yahoo 분할계수 {r.F:.3g})" if r.F == r.F else "")
                                         for r in zz.itertuples()) if len(zz) else "없음"))
        else:
            emit(f"- US 종목 {fx['ticker'].nunique()}개 — YoY를 만들 1년 전 행이 없음(분기 4~5개만 캐시).")
    except Exception as e:  # noqa: BLE001
        emit(f"- DB 조회 실패: {type(e).__name__}")
    emit("")
    (C.EXPORTS / "sigcand_share_split.md").write_text("\n".join(L) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
