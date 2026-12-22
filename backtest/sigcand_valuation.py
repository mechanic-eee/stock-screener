#!/usr/bin/env python3
"""sigcand — production `valuation` 필터(가중 0.15)의 PIT 판정 (US).

채점 정의: **연간 순이익**(EDGAR 10-K, `filed <= T`)과 PIT 시가총액(T 무수정 종가 × T 이전 공시 주식수)으로
PER = 시총/순이익(흑자만), PBR = 시총/자본(자본>0), ROE = 순이익/자본 → `scoring.valuation_score`
(= 하위점수 `_val_per`·`_val_pbr`·`_val_roe`의 가용분 평균, 배당은 운영 경로에서 None).
즉 US 연환산 버그 수정 후의 정의(연간/TTM 순이익)와 같다. 시총이 없는 행은 운영과 같이 ROE만으로 채점.

질문: (1) 올바르게 계산한 valuation 점수가 이 유니버스에서 예측력이 있는가
      (2) 있다면 '싼 것'(PER·PBR) 때문인가 '수익성'(ROE) 때문인가
      (3) 가중 0.15로 합성에 넣으면 좋아지는가

입력: 기존 산출물(sigcand_feat_fund_US_{clean,extra}.parquet). 출력: exports/sigcand_valuation.md
KR은 과거 시가총액 무료 경로가 없어 검증 불가(문서 참조).
Usage: python backtest/sigcand_valuation.py
"""
from __future__ import annotations

import numpy as np
import pandas as pd

import sigcand_common as C
from sigcand_fund_cluster import ic2, load


def main() -> int:
    from screener import scoring
    L: list[str] = []

    def emit(s=""):
        print(s, flush=True)
        L.append(s)

    W = C.registry_weights()
    keys_all = C.PRICE_KEYS + C.FUND_KEYS
    d = load("US").copy()
    d["_v_per"] = d["per"].map(lambda x: scoring._val_per(x) if x == x else np.nan)
    d["_v_pbr"] = d["pbr"].map(lambda x: scoring._val_pbr(x) if x == x else np.nan)
    d["_v_roe"] = d["roe"].map(lambda x: scoring._val_roe(x) if x == x else np.nan)
    sub = d[["_v_per", "_v_pbr", "_v_roe"]]
    d["val_fixed"] = sub.mean(axis=1, skipna=True)                 # valuation_score와 동일(가용 하위점수 평균)
    d["val_cheap"] = d[["_v_per", "_v_pbr"]].mean(axis=1, skipna=True)  # '싼 것'만
    chk = d.dropna(subset=["val_prod", "val_fixed"])
    emit("## production `valuation` 필터 PIT 판정 (US, 31날짜)")
    emit("")
    emit(f"- 정합성: `_bundle_from`+`valuation_score`로 채점한 val_prod와 하위점수 평균(val_fixed)의 최대 차이 "
         f"{float((chk['val_prod'] - chk['val_fixed']).abs().max()):.4f} (n={len(chk)}) — 같은 정의.")
    emit(f"- 커버리지: PER 점수 {d['_v_per'].notna().mean():.0%}(흑자·시총 있는 행만) · PBR 점수 {d['_v_pbr'].notna().mean():.0%} · "
         f"ROE 점수 {d['_v_roe'].notna().mean():.0%} · 합(val_fixed) {d['val_fixed'].notna().mean():.0%}")
    emit("")
    emit("| 점수 | 120d IC (t) / 250d IC (t) | 잔차[합성] | 잔차[ROA 원값] | 잔차[rvol_250] |")
    emit("|---|---:|---:|---:|---:|")
    for nm, c in (("valuation 전체(PER+PBR+ROE)", "val_fixed"), ("'싼 것'만(PER+PBR)", "val_cheap"),
                  ("PER 점수", "_v_per"), ("PBR 점수", "_v_pbr"), ("ROE 점수", "_v_roe")):
        emit(f"| {nm} | {ic2(d, c)} | {ic2(d, c, 'composite_now')} | {ic2(d, c, 'roa')} | {ic2(d, c, 'rvol_250')} |")
    emit("")
    dates = sorted(d["date"].unique())
    half = dates[len(dates) // 2]
    cells = []
    for nm, c in (("전체", "val_fixed"), ("싼 것만", "val_cheap"), ("ROE", "_v_roe")):
        s = C.ic_series(d, c, "fwd_250")
        a, b = s[s.index < half], s[s.index >= half]
        cells.append(f"{nm} 전반 {C.fmt_ic(a.mean(), C.tstat(a.values))} / 후반 {C.fmt_ic(b.mean(), C.tstat(b.values))} / +날짜 {float((s > 0).mean()):.0%}")
    emit(f"하위기간(250d IC, 분기점 {pd.Timestamp(half).date()}): " + " · ".join(cells))
    emit("")
    emit("| 합성 (현행 레지스트리 가중치) | 120d IC (t) | 250d IC (t) | 상위10 엣지 120d | 상위10 엣지 250d | 상위 20% − 코호트 250d |")
    emit("|---|---:|---:|---:|---:|---:|")
    wv = W.get("valuation", 0.15)
    for name, extra in (("현행(밸류 제외 — 백테스트 기준선)", {}),
                        (f"+ valuation 전체 {wv:.2f} (운영과 같은 구성)", {"v": ("val_fixed", wv)}),
                        (f"+ '싼 것'만 {wv:.2f}", {"v": ("val_cheap", wv)}),
                        (f"+ ROE 점수만 {wv:.2f}", {"v": ("_v_roe", wv)})):
        d["_c"] = C.weighted_composite(d, W, keys_all, extra)
        e1, e2 = C.topn_edge(d, "_c", 120), C.topn_edge(d, "_c", 250)
        q = []
        for _, g in d.dropna(subset=["_c", "fwd_250"]).groupby("date"):
            if len(g) >= 25:
                top = g[g["_c"] >= g["_c"].quantile(0.8)]
                q.append(top["fwd_250"].mean() - g["fwd_250"].mean())
        emit(f"| {name} | {ic2(d, '_c').replace(' / ', ' | ')} | {e1['edge']:+.1f}%p (t{e1['t']:+.1f}) | "
             f"{e2['edge']:+.1f}%p (t{e2['t']:+.1f}) | {np.mean(q):+.1f}%p (t{C.tstat(q):+.1f}) |")
    emit("")
    # 싼 정도의 5분위별 평균(날짜중립 초과수익) — 단조성 확인
    emit("PBR 5분위별 250d 날짜중립 초과수익(1=가장 쌈): " + " · ".join(
        f"Q{q + 1} {v:+.1f}%p" for q, v in enumerate(_quintile_excess(d, "pbr"))))
    emit("PER 5분위별(흑자만): " + " · ".join(f"Q{q + 1} {v:+.1f}%p" for q, v in enumerate(_quintile_excess(d, "per"))))
    emit("")
    (C.EXPORTS / "sigcand_valuation.md").write_text("\n".join(L) + "\n", encoding="utf-8")
    return 0


def _quintile_excess(d: pd.DataFrame, col: str) -> list[float]:
    acc = [[] for _ in range(5)]
    for _, g in d.dropna(subset=["fwd_250"]).groupby("date"):
        s = g.dropna(subset=[col])
        if len(s) < 40:
            continue
        b = pd.qcut(s[col].rank(method="first"), 5, labels=False)
        m = g["fwd_250"].mean()
        for q in range(5):
            acc[q].append(s.loc[b == q, "fwd_250"].mean() - m)
    return [float(np.mean(a)) if a else float("nan") for a in acc]


if __name__ == "__main__":
    raise SystemExit(main())
