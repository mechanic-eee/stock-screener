#!/usr/bin/env python3
"""sigcand — US 검증 패널의 펀더 점수 재현 + `edgar_pit` 태그 선택 한계 수정본(새 파일로만 산출).

배경: `edgar_pit._facts_for`는 계정별로 **회사 단위 첫 태그**만 쓴다. 매출은 ASC 606 태그
(RevenueFromContractWithCustomerExcludingAssessedTax)가 목록 맨 앞이라, 이 태그를 한 번이라도 쓴 회사는
그 이전 기간(Revenues·SalesRevenueNet로 보고)의 매출이 PIT 시점에 전부 비어 버린다(2017~18 코호트 매출 커버 11%).
매출이 비면 revenue_yoy·op_margin·GP(매출−원가)·Piotroski 일부가 같이 비고, `fundamental` 점수는 부채 항목만 남는다.

이 스크립트는 기존 파일을 고치지 않고
  (old) 현행 방식을 사실 테이블로 에뮬레이션 → 패널 저장 점수와 일치하는지 검증
  (fix) 같은 태그 목록에서 **(계정, 기간)별 우선순위 폴백**만 바꿔 production 필터로 다시 채점
한 뒤, 신호별 커버리지·IC와 합성 IC의 변화, 그리고 수정 합성 대비 후보 잔차를 보고한다.
주식수(shares)는 발행/유통 개념이 섞이지 않도록 회사 단위 선택을 그대로 둔다.

출력: exports/sigcand_us_fund_scores_fixed.parquet, exports/sigcand_us_fundfix.md
Usage: python backtest/sigcand_us_fundfix.py
"""
from __future__ import annotations

import json
from datetime import date

import numpy as np
import pandas as pd

import sigcand_common as C

import edgar_pit  # TAGS/FLOW만 참조(네트워크 호출 없음)

FIELDS = edgar_pit.TAGS
FLOW = edgar_pit.FLOW
MULTI_FIX = {"revenue", "op_cash_flow", "cogs", "total_equity"}   # 기간 단위 폴백을 적용할 계정


def build(facts: pd.DataFrame):
    """cik -> tag -> end -> [(filed, val)] (연간 10-K/FY; 흐름은 350~380일) + cik별 존재 태그."""
    tags = {t for ts in FIELDS.values() for t in ts} | {"EntityCommonStockSharesOutstanding"}
    f = facts[facts["tag"].isin(list(tags))]
    # _facts_for의 단위 선택: USD 있으면 USD, 없으면 shares, 없으면 첫 단위
    units = f.groupby(["cik", "tag"], observed=True)["unit"].agg(lambda s: set(s.astype(str)))
    pick = {k: ("USD" if "USD" in u else ("shares" if "shares" in u else sorted(u)[0])) for k, u in units.items()}
    present: dict = {}
    for (cik, tag) in pick:
        present.setdefault(cik, set()).add(tag)
    flow_tags = {t for fld in FLOW for t in FIELDS[fld]}
    idx: dict = {}
    ann = f[f["form"].isin(["10-K", "10-K/A"]) & (f["fp"] == "FY")]
    for r in ann.itertuples(index=False):
        if pick.get((r.cik, r.tag)) != r.unit:
            continue
        if r.tag in flow_tags:
            if not r.start:
                continue
            try:
                dur = (date.fromisoformat(r.end[:10]) - date.fromisoformat(r.start[:10])).days
            except ValueError:
                continue
            if not (350 <= dur <= 380):
                continue
        idx.setdefault(r.cik, {}).setdefault(r.tag, {}).setdefault(r.end, []).append((r.filed, r.val))
    return idx, present


def by_end(ci: dict, tag: str, T: str) -> dict:
    out = {}
    for e, lst in ci.get(tag, {}).items():
        best = None
        for fl, v in lst:
            if fl <= T and (best is None or fl > best[0]):
                best = (fl, v)
        if best is not None:
            out[e] = best[1]
    return out


def pit_rows(ci: dict, pres: set, T: str, fix: bool) -> list[dict]:
    series: dict = {}
    for fld, tags in FIELDS.items():
        if fld == "shares":
            tg = next((t for t in tags if t in pres), None) or "EntityCommonStockSharesOutstanding"
            series[fld] = by_end(ci, tg, T)
        elif fix and fld in MULTI_FIX:
            merged: dict = {}
            for t in reversed(tags):            # 우선순위 낮은 것부터 덮어써서 최우선 태그가 남게
                merged.update(by_end(ci, t, T))
            series[fld] = merged
        else:
            tg = next((t for t in tags if t in pres), None)
            series[fld] = by_end(ci, tg, T) if tg else {}
    ends = sorted(series["total_assets"].keys(), reverse=True) or sorted(series["net_income"].keys(), reverse=True)
    rows = []
    for end in ends[:3]:
        def g(fld):
            return series[fld].get(end)
        rev, gp = g("revenue"), g("gross_profit")
        if gp is None and rev is not None and g("cogs") is not None:
            gp = rev - g("cogs")
        ta, eq = g("total_assets"), g("total_equity")
        rows.append({"period": f"{int(end[:4])}-12-31", "revenue": rev, "op_income": g("op_income"),
                     "net_income": g("net_income"), "total_debt": (ta - eq) if (ta is not None and eq is not None) else None,
                     "total_equity": eq, "shares": g("shares"), "op_cash_flow": g("op_cash_flow"), "gross_profit": gp,
                     "current_assets": g("current_assets"), "current_liabilities": g("current_liabilities"),
                     "total_assets": ta, "retained_earnings": g("retained_earnings")})
    return rows


def main() -> int:
    from screener import fundamentals as fund
    from screener.filters import base as fbase
    from screener.models import TickerData
    fbase.load_all()
    L: list[str] = []

    def emit(s=""):
        print(s, flush=True)
        L.append(s)

    fund_keys = [f.key for f in fbase.optional_filters() if f.needs_fundamentals]
    panel = C.load_panel("US")
    cmap = json.loads((C.EXPORTS / "edgar_cache" / "_cik_map.json").read_text(encoding="utf-8"))
    t2c = {t: cmap.get(t.upper()) for t in panel["ticker"].unique()}
    facts = pd.read_parquet(C.EXPORTS / "sigcand_edgar_facts.parquet",
                            columns=["cik", "tag", "unit", "start", "end", "val", "filed", "form", "fp"])
    facts = facts[facts["cik"].isin({c for c in t2c.values() if c})]
    idx, present = build(facts)
    del facts
    empty = pd.DataFrame({"open": [], "high": [], "low": [], "close": [], "volume": []})
    recs = []
    for r in panel.itertuples(index=False):
        row = {"ticker": r.ticker, "date": r.date}
        cik = t2c.get(r.ticker)
        if cik and cik in idx:
            T = pd.Timestamp(r.date).strftime("%Y-%m-%d")
            for mode, fix in (("old", False), ("fix", True)):
                rows = pit_rows(idx[cik], present.get(cik, set()), T, fix)
                if not rows:
                    continue
                data = TickerData(ticker=r.ticker, market="US", name=r.ticker, prices=empty)
                data.fundamentals = fund._signals_from_rows(rows, market="KR")
                for k in fund_keys:
                    out = fbase.get(k).apply(data)
                    row[f"{mode}_{k}"] = float(out.score) if out.available else np.nan
                row[f"{mode}_has_rev"] = rows[0]["revenue"] is not None
        recs.append(row)
    sc = pd.DataFrame(recs)
    d = panel.merge(sc, on=["ticker", "date"], how="left")
    emit("## US 패널 펀더 점수 — 현행 방식 재현 vs 태그 폴백 수정")
    emit("")
    emit(f"- 최신 회계연도 매출이 잡히는 행(재무 있는 행 기준): 현행 {d['old_has_rev'].mean():.1%} → 수정 {d['fix_has_rev'].mean():.1%}")
    emit("")
    emit("### 신호별 커버리지·IC (패널 저장값 / 현행 재현 / 수정)")
    emit("")
    emit("| 신호 | 가중 | 재현 일치율 | 커버: 저장 / 재현 / 수정 | 120d IC: 저장 / 재현 / 수정 | 250d IC: 저장 / 재현 / 수정 |")
    emit("|---|---:|---:|---:|---:|---:|")
    W = C.registry_weights()
    for k in fund_keys:
        a, b, c = d[f"_score_{k}"], d[f"old_{k}"], d[f"fix_{k}"]
        both = a.notna() & b.notna()
        agree = float(((a - b).abs() < 0.01)[both].mean()) if both.any() else float("nan")
        same_av = float((a.notna() == b.notna()).mean())
        cells = []
        for h in (120, 250):
            cells.append(" / ".join(C.fmt_ic(*[C.summarize(C.ic_series(d, col, f"fwd_{h}"))[x] for x in ("ic", "t")])
                                    for col in (f"_score_{k}", f"old_{k}", f"fix_{k}")))
        emit(f"| {k} | {W.get(k, float('nan')):.2f} | 점수 {agree:.1%} · 가용 {same_av:.1%} | "
             f"{a.notna().mean():.0%} / {b.notna().mean():.0%} / {c.notna().mean():.0%} | {cells[0]} | {cells[1]} |")
    emit("")
    # 합성: 저장 점수 vs 수정 점수
    fx = d.copy()
    for k in fund_keys:
        fx[f"_score_{k}"] = fx[f"fix_{k}"]
    d["composite_fix"] = C.weighted_composite(fx, W, C.PRICE_KEYS + C.FUND_KEYS)
    d["fund_fix"] = C.weighted_composite(fx, W, C.FUND_KEYS)
    d["fund_now"] = C.weighted_composite(d, W, C.FUND_KEYS)
    emit("### 합성점수 (현행 레지스트리 가중치)")
    emit("")
    emit("| 합성 | 120d IC (t) | 250d IC (t) | 상위10 엣지 120d | 상위10 엣지 250d | 상위 20% − 코호트 250d |")
    emit("|---|---:|---:|---:|---:|---:|")
    for nm, col in (("가격+펀더 — 패널 저장 점수", "composite_now"), ("가격+펀더 — 수정 점수", "composite_fix"),
                    ("펀더만 — 패널 저장 점수", "fund_now"), ("펀더만 — 수정 점수", "fund_fix")):
        ic = [C.summarize(C.ic_series(d, col, f"fwd_{h}")) for h in (120, 250)]
        e1, e2 = C.topn_edge(d, col, 120), C.topn_edge(d, col, 250)
        q = []
        for _, g in d.dropna(subset=[col, "fwd_250"]).groupby("date"):
            if len(g) >= 25:
                q.append(g.loc[g[col] >= g[col].quantile(0.8), "fwd_250"].mean() - g["fwd_250"].mean())
        emit(f"| {nm} | {C.fmt_ic(ic[0]['ic'], ic[0]['t'])} | {C.fmt_ic(ic[1]['ic'], ic[1]['t'])} | {e1['edge']:+.1f}%p (t{e1['t']:+.1f}) | "
             f"{e2['edge']:+.1f}%p (t{e2['t']:+.1f}) | {np.mean(q):+.1f}%p (t{C.tstat(q):+.1f}) |")
    emit("")
    early = d[d["date"] <= pd.Timestamp("2018-12-31")]
    late = d[d["date"] > pd.Timestamp("2018-12-31")]
    for k in ("fundamental", "gross_profit", "piotroski"):
        cells = []
        for nm, sub in (("2017-06~2018-12(7날짜)", early), ("2019-03~(24날짜)", late)):
            a = C.summarize(C.ic_series(sub, f"_score_{k}", "fwd_250"))
            b = C.summarize(C.ic_series(sub, f"fix_{k}", "fwd_250"))
            cells.append(f"{nm} 저장 {C.fmt_ic(a['ic'], a['t'])} → 수정 {C.fmt_ic(b['ic'], b['t'])}")
        emit(f"- {k} 250d IC: " + " · ".join(cells))
    emit(f"- 횡단면 상관(수정 전→후): fundamental 점수×ROA는 아래 잔차표 스크립트 참조 · 저장 합성×수정 합성 ρ {C.cross_corr(d, 'composite_now', 'composite_fix'):+.2f}")
    emit("")
    # 수정 합성 대비 후보 잔차
    px = pd.read_parquet(C.EXPORTS / "sigcand_feat_price_US.parquet")[["ticker", "date", "rvol_250", "atr_pct", "skew_250", "high52_prox"]]
    ex = pd.read_parquet(C.EXPORTS / "sigcand_feat_fund_US_extra.parquet")
    cl = pd.read_parquet(C.EXPORTS / "sigcand_feat_fund_US_clean.parquet")[["ticker", "date", "sp", "size", "bm", "cfp", "net_payout_p"]]
    z = d.merge(px, on=["ticker", "date"], how="left").merge(ex, on=["ticker", "date"], how="left").merge(cl, on=["ticker", "date"], how="left")
    emit("### 수정 합성 대비 후보 잔차 (5분위 내 IC, 120d / 250d) — '저장 합성 대비'와 비교")
    emit("")
    emit("| 후보 | 원 IC | 잔차[저장 합성] | 잔차[수정 합성] | 잔차[수정 펀더 합성] | ρ(후보, 수정 fundamental 점수) |")
    emit("|---|---:|---:|---:|---:|---:|")

    def cell(col, ctl=None):
        out = []
        for h in (120, 250):
            s = C.within_bin_ic_series(z, col, f"fwd_{h}", ctl) if ctl else C.ic_series(z, col, f"fwd_{h}")
            r = C.summarize(s)
            out.append(C.fmt_ic(r["ic"], r["t"]))
        return " / ".join(out)
    for c in ("roa", "cfo_ta", "opm", "oscore", "int_cov", "asset_turn", "sp", "size", "cfp", "net_payout_p", "bm",
              "rvol_250", "skew_250", "high52_prox"):
        emit(f"| {c} | {cell(c)} | {cell(c, 'composite_now')} | {cell(c, 'composite_fix')} | {cell(c, 'fund_fix')} | "
             f"{C.cross_corr(z, c, 'fix_fundamental'):+.2f} |")
    emit("")
    out_cols = ["ticker", "date", "composite_fix"] + [f"fix_{k}" for k in fund_keys] + [f"old_{k}" for k in fund_keys]
    d[out_cols].to_parquet(C.EXPORTS / "sigcand_us_fund_scores_fixed.parquet", index=False)
    (C.EXPORTS / "sigcand_us_fundfix.md").write_text("\n".join(L) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
