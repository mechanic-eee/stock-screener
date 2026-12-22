#!/usr/bin/env python3
"""sigcand 2·3군(US) — PIT 밸류·퀄리티 후보 원값 생성 (SEC EDGAR companyfacts, `filed <= T`).

입력: exports/sigcand_edgar_facts.parquet (sigcand_edgar_extract.py)
      exports/sigcand_yahoo_US.json      (sigcand_fetch_yahoo.py — 월말 분할수정 종가 + 분할 이력)
      exports/validation_panel_US_v1.parquet
출력: exports/sigcand_feat_fund_US.parquet  (ticker, date, 후보 원값 + 진단 컬럼)

PIT 규칙
  - 연간 재무: form 10-K/10-K/A & fp=FY, `filed <= T` 중 `end`가 가장 최근인 회계연도(E0). 흐름 계정은
    350~380일 기간만. `end` 기준 그룹핑(edgar_pit과 동일 — fy 그룹핑 버그 회피). T−E0 > 640일이면 stale로 결측.
  - 계정 태그는 (field, end)별로 우선순위 첫 가용 태그(회사 단위가 아니라 기간 단위 폴백).
  - 주식수: ① dei:EntityCommonStockSharesOutstanding(표지, as-of일 기준) ② us-gaap 대차대조표 주식수
    ③ 가중평균 기본주식수 — 모두 `filed <= T` 중 최신. 기준일(basis) 이후~T 사이 분할은 Yahoo 분할 이력으로 보정.
  - 시가총액(T) = raw_close(T) × shares(T),  raw_close(T) = Yahoo 분할수정 월말 종가 × Π(T 이후 분할비율).

Usage: python backtest/sigcand_fund_us.py [--spot]
"""
from __future__ import annotations

import argparse
import json
from datetime import date

import numpy as np
import pandas as pd

import sigcand_common as C
from sigcand_edgar_extract import TAGS

FLOW = {"revenue", "cogs", "gross_profit", "op_income", "pretax", "net_income", "interest_exp", "tax",
        "da", "rd", "cfo", "capex", "dividends", "buyback", "issuance", "wavg_shares"}
STALE_FIN_DAYS = 640
STALE_SHARES_DAYS = 400


def _d(s: str) -> date:
    return date.fromisoformat(s[:10])


def build_index(facts: pd.DataFrame):
    """cik -> field -> end -> [(filed, prio, val)]  (연간) + 주식수 인덱스."""
    tag2 = {}
    for field, tags in TAGS.items():
        for i, t in enumerate(tags):
            tag2[t] = (field, i)
    f = facts[facts["unit"].isin(["USD", "shares"])]
    ann = f[f["form"].isin(["10-K", "10-K/A"]) & (f["fp"] == "FY") & f["tag"].isin(list(tag2))]
    idx: dict = {}
    for r in ann.itertuples(index=False):
        field, prio = tag2[r.tag]
        if field in FLOW:
            if not r.start:
                continue
            try:
                dur = (_d(r.end) - _d(r.start)).days
            except ValueError:
                continue
            if not (350 <= dur <= 380):
                continue
        elif r.start:
            continue
        idx.setdefault(r.cik, {}).setdefault(field, {}).setdefault(r.end, []).append((r.filed, prio, r.val))
    # shares
    cover: dict = {}
    for r in f[f["tag"] == "EntityCommonStockSharesOutstanding"].itertuples(index=False):
        if r.val and r.val > 0:
            cover.setdefault(r.cik, []).append((r.end, r.filed, r.val))
    bs: dict = {}
    for r in f[f["tag"].isin(TAGS["shares_bs"])].itertuples(index=False):
        if r.val and r.val > 0 and not r.start:
            prio = TAGS["shares_bs"].index(r.tag)
            bs.setdefault(r.cik, []).append((r.end, r.filed, prio, r.val))
    wav: dict = {}
    for r in f[f["tag"] == "WeightedAverageNumberOfSharesOutstandingBasic"].itertuples(index=False):
        if r.val and r.val > 0 and r.start:
            wav.setdefault(r.cik, []).append((r.end, r.filed, r.val))
    flt: dict = {}
    for r in f[f["tag"] == "EntityPublicFloat"].itertuples(index=False):
        if r.val and r.val > 0:
            flt.setdefault(r.cik, []).append((r.end, r.filed, r.val))
    return idx, cover, bs, wav, flt


def val_at(fi: dict, field: str, end: str, T: str):
    """(field, end)의 T 시점 값: 최우선 태그 → 그 안에서 최신 filed."""
    lst = fi.get(field, {}).get(end)
    if not lst:
        return None
    ok = [x for x in lst if x[0] <= T]
    if not ok:
        return None
    best_prio = min(x[1] for x in ok)
    cand = [x for x in ok if x[1] == best_prio]
    return max(cand)[2]


def pick_ends(fi: dict, T: str):
    ta = fi.get("total_assets", {})
    ends = sorted(e for e, lst in ta.items() if any(x[0] <= T for x in lst))
    if not ends:
        return None, None
    e0 = ends[-1]
    d0 = _d(e0)
    best, gap = None, 10 ** 9
    for e in ends[:-1]:
        g = abs((d0 - _d(e)).days - 365)
        if g < gap:
            best, gap = e, g
    return e0, (best if gap <= 60 else None)


def split_factor(splits: list, after: str, upto: str | None = None, shares: bool = False) -> float:
    """Π(num/den) for after < split_date (<= upto).

    shares=True(주식수 보정용): Yahoo는 스핀오프 가격조정도 'split'으로 준다(GE 1281:1000 등). 스핀오프는
    주가만 조정하고 주식수는 그대로이므로, 비율이 1 근처(0.7~1.4)인 이벤트는 주식수 보정에서 제외한다
    (진짜 분할·역분할은 대부분 ≥1.5 또는 ≤0.67). 가격 복원(shares=False)에는 모든 이벤트를 적용한다.
    """
    f = 1.0
    for d, num, den in splits:
        if d > after and (upto is None or d <= upto):
            r = num / den
            if shares and 0.7 < r < 1.4:
                continue
            f *= r
    return f


def shares_asof(cik: str, T: str, cover, bs, wav, splits):
    """(shares at T, source, basis_date). 분할 보정 포함."""
    lim = (_d(T) - pd.Timedelta(days=STALE_SHARES_DAYS).to_pytimedelta()).isoformat()
    c = [x for x in cover.get(cik, []) if x[1] <= T and x[0] <= T]
    if c:
        end, filed, val = max(c)
        if end >= lim:
            return val * split_factor(splits, end, T, shares=True), "dei", end
    b = [x for x in bs.get(cik, []) if x[1] <= T]
    if b:
        end = max(x[0] for x in b)
        cand = [x for x in b if x[0] == end]
        prio = min(x[2] for x in cand)
        end, filed, _, val = max(x for x in cand if x[2] == prio)
        if end >= lim:
            return val * split_factor(splits, filed, T, shares=True), "bs", filed
    w = [x for x in wav.get(cik, []) if x[1] <= T]
    if w:
        end, filed, val = max(w)
        if end >= lim:
            return val * split_factor(splits, filed, T, shares=True), "wavg", filed
    return None, None, None


def raw_close(y: dict, T: str):
    """T가 속한 달(없으면 직전 2개월)의 Yahoo 분할수정 월말 종가 × T 이후 분할비율."""
    m = y.get("_m")
    if m is None:
        m = y["_m"] = dict(y["m"])
    ts = pd.Timestamp(T)
    for k in range(0, 3):
        key = (ts - pd.DateOffset(months=k)).strftime("%Y-%m")
        if key in m:
            return m[key] * split_factor(y["splits"], T), k
    return None, None


def total_debt(g) -> tuple[float | None, bool]:
    """이자부 차입금 합계(없으면 0으로 보고 debt_missing=True)."""
    comb = g("debt_combined")
    if comb is not None:
        return comb, False

    def z(x):
        return 0.0 if x is None else x
    cands = []
    if g("lt_debt_total") is not None:
        cands.append(g("lt_debt_total") + z(g("st_borrow")))
    if g("lt_debt_nc") is not None or g("debt_cur") is not None or g("lt_debt_cur") is not None:
        cands.append(z(g("lt_debt_nc")) + max(z(g("debt_cur")), z(g("lt_debt_cur")) + z(g("st_borrow"))))
    if g("lt_debt_lease") is not None:
        cands.append(g("lt_debt_lease") + z(g("lt_debt_lease_cur")) + z(g("st_borrow")))
    other = z(g("notes_lt")) + z(g("notes_cur")) + z(g("conv_notes")) + z(g("loc"))
    if cands:
        return max(cands), False
    if other > 0 or g("st_borrow") is not None:
        return other + z(g("st_borrow")), False
    return 0.0, True


def features_row(fi: dict, cik: str, T: str, cover, bs, wav, flt, y: dict | None,
                 med_turnover: float | None) -> dict:
    from screener import scoring, valuation
    out: dict = {}
    e0, e1 = pick_ends(fi, T)
    if e0 is None or (_d(T) - _d(e0)).days > STALE_FIN_DAYS:
        e0 = None
    out["fin_end"] = e0

    def g(field, end=None):
        end = end or e0
        return val_at(fi, field, end, T) if end else None

    # ---- market cap ----
    mcap = None
    if y and y.get("m"):
        px, lag = raw_close(y, T)
        sh, src, basis = shares_asof(cik, T, cover, bs, wav, y["splits"])
        out["raw_close"], out["sh_src"], out["shares_T"] = px, src, sh
        if px and sh:
            mcap = px * sh
    out["mcap"] = mcap
    fl = [x for x in flt.get(cik, []) if x[1] <= T]
    out["public_float"] = max(fl)[2] if fl else None

    if e0 is None:
        return out
    ta, eq = g("total_assets"), g("equity")
    tl = g("total_liab")
    if tl is None and ta is not None and eq is not None:
        tl = ta - eq
    rev, ni, cfo, opi = g("revenue"), g("net_income"), g("cfo"), g("op_income")
    gp = g("gross_profit")
    if gp is None and rev is not None and g("cogs") is not None:
        gp = rev - g("cogs")
    ca, cl = g("current_assets"), g("current_liab")
    cash = g("cash")
    sti = g("st_inv")
    cash_sti = (cash + (sti or 0.0)) if cash is not None else None
    debt, debt_missing = total_debt(g)
    capex, da, rd, intexp = g("capex"), g("da"), g("rd"), g("interest_exp")
    div = g("dividends")
    out["debt_missing"] = debt_missing

    def ratio(a, b, pos_den=True):
        if a is None or b is None:
            return np.nan
        if pos_den and b <= 0:
            return np.nan
        return a / b if b != 0 else np.nan

    # ---- 2군: 밸류 ----
    if mcap and mcap > 0:
        out["bm"] = ratio(eq, mcap)                       # 자본잠식(eq<=0)은 음수 → 최하위
        out["bm_pos"] = out["bm"] if (eq is not None and eq > 0) else np.nan
        out["ep"] = ratio(ni, mcap)                       # 적자 = 음수 그대로
        out["ep_pos"] = out["ep"] if (ni is not None and ni > 0) else np.nan
        out["sp"] = ratio(rev, mcap)
        out["cfp"] = ratio(cfo, mcap)
        out["fcfp"] = ratio((cfo - capex) if (cfo is not None and capex is not None) else None, mcap)
        out["netcash_p"] = ratio((cash_sti - debt) if cash_sti is not None else None, mcap)
        out["ncav_p"] = ratio((ca - tl) if (ca is not None and tl is not None) else None, mcap)
        out["div_yield"] = ratio(div if div is not None else (0.0 if cfo is not None else None), mcap)
        npay = None
        if cfo is not None:
            npay = (div or 0.0) + (g("buyback") or 0.0) - (g("issuance") or 0.0)
        out["net_payout_p"] = ratio(npay, mcap)
        out["size"] = float(np.log(mcap))
        out["rd_mv"] = ratio(rd, mcap)
        if cash_sti is not None:
            ev = mcap + debt - cash_sti
            out["ev"] = ev
            out["ebit_ev"] = ratio(opi, ev)               # EV<=0 → 결측
            out["s_ev"] = ratio(rev, ev)
            out["neg_ev_sales"] = (-ev / rev) if (rev is not None and rev > 0) else np.nan  # EV<=0 포함 순위용
        if med_turnover and med_turnover > 0:
            out["turn_rate"] = float(np.log(med_turnover / mcap))
        # production valuation 필터(PER/PBR/ROE) PIT 재현 — _bundle_from 그대로 호출(연간 NI)
        vb = valuation._bundle_from({"total_equity": eq}, mcap, ni)
        if vb.available:
            out["val_prod"] = scoring.valuation_score(vb.per, vb.pbr, vb.roe, vb.dividend_yield)
            out["per"], out["pbr"] = vb.per, vb.pbr
    # ---- 3군: 퀄리티·재무안전 ----
    out["roa"] = ratio(ni, ta)
    out["roe"] = ratio(ni, eq)
    out["int_cov"] = ratio(opi, intexp)
    ebitda = (opi + (da or 0.0)) if opi is not None else None
    nd = (debt - cash_sti) if cash_sti is not None else None
    out["nd_ebitda"] = ratio(nd, ebitda)                  # EBITDA>0만
    if cfo is not None and cash_sti is not None:
        out["runway"] = 99.0 if cfo >= 0 else min(99.0, cash_sti / (-cfo))
    out["cur_ratio"] = ratio(ca, cl)
    out["cash_ta"] = ratio(cash_sti, ta)
    out["rd_sales"] = ratio(rd, rev)
    if e1:
        ta1 = g("total_assets", e1)
        out["asset_growth"] = (ta / ta1 - 1.0) if (ta is not None and ta1 and ta1 > 0) else np.nan
        rev1, gp1 = g("revenue", e1), g("gross_profit", e1)
        if gp1 is None and rev1 is not None and g("cogs", e1) is not None:
            gp1 = rev1 - g("cogs", e1)
        if gp is not None and rev and rev > 0 and gp1 is not None and rev1 and rev1 > 0:
            out["gm_trend"] = gp / rev - gp1 / rev1
        ni1 = g("net_income", e1)
    else:
        ni1 = None
    # Ohlson O-score (규모항의 GNP 디플레이터·단위는 날짜 내 상수라 순위에 무영향 → ln(TA) 사용)
    if (ta and ta > 0 and tl is not None and tl > 0 and ca is not None and cl is not None and ca > 0
            and ni is not None and ni1 is not None):
        ffo = (ni + da) if da is not None else cfo
        if ffo is not None:
            chin = (ni - ni1) / (abs(ni) + abs(ni1)) if (abs(ni) + abs(ni1)) > 0 else 0.0
            out["oscore"] = (-1.32 - 0.407 * np.log(ta) + 6.03 * (tl / ta) - 1.43 * ((ca - cl) / ta)
                             + 0.0757 * (cl / ca) - 1.72 * (1.0 if tl > ta else 0.0) - 2.37 * (ni / ta)
                             - 1.83 * (ffo / tl) + 0.285 * (1.0 if (ni < 0 and ni1 < 0) else 0.0) - 0.521 * chin)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--spot", action="store_true", help="스폿체크만 출력")
    args = ap.parse_args()

    panel = C.load_panel("US")
    cmap = json.loads((C.EXPORTS / "edgar_cache" / "_cik_map.json").read_text(encoding="utf-8"))
    yh = json.loads((C.EXPORTS / "sigcand_yahoo_US.json").read_text(encoding="utf-8"))
    facts = pd.read_parquet(C.EXPORTS / "sigcand_edgar_facts.parquet")
    tick2cik = {t: cmap.get(t.upper()) for t in panel["ticker"].unique()}
    spot = ["AAPL", "GE", "F", "MSFT", "GME", "AMC", "CVNA"]
    for t in spot:
        tick2cik.setdefault(t, cmap.get(t))
    facts = facts[facts["cik"].isin({c for c in tick2cik.values() if c})]
    idx, cover, bs, wav, flt = build_index(facts)
    del facts
    print(f"index: {len(idx)} CIKs (annual), cover-shares {len(cover)}, bs-shares {len(bs)}, wavg {len(wav)}", flush=True)

    # ---- 스폿체크: 상식적인 값인지 ----
    print("\n== 스폿체크 (시총 $bn · B/M · E/P · PER · PBR · 주식수 출처) ==")
    import sigcand_fetch_yahoo as Y
    import requests
    sess = requests.Session()
    for t in spot:
        cik = tick2cik.get(t)
        y = yh.get(t) or Y.fetch_one(t, sess)
        for T in ("2018-06-30", "2020-06-30", "2022-06-30", "2024-06-30"):
            if not cik or cik not in idx:
                print(f"  {t} @ {T}: EDGAR 없음")
                continue
            o = features_row(idx[cik], cik, T, cover, bs, wav, flt, y, None)
            mc = o.get("mcap")
            print(f"  {t:5s} @ {T}: FY말 {o.get('fin_end')} · raw종가 {o.get('raw_close') or float('nan'):9.2f} · "
                  f"주식수 {((o.get('shares_T') or float('nan')) / 1e6):10.1f}M({o.get('sh_src')}) · "
                  f"시총 {(mc or float('nan')) / 1e9:8.1f}bn · float {(o.get('public_float') or float('nan')) / 1e9:8.1f}bn · "
                  f"B/M {o.get('bm', float('nan')):.3f} · E/P {o.get('ep', float('nan')):+.3f} · "
                  f"PER {o.get('per') or float('nan'):.1f} · PBR {o.get('pbr') or float('nan'):.2f} · "
                  f"val {o.get('val_prod', float('nan')):.0f} · ROA {o.get('roa', float('nan')):+.3f} · "
                  f"O {o.get('oscore', float('nan')):+.2f}")
    if args.spot:
        return 0

    # 20일 중앙 거래대금(회전율 분해용) — 1군 산출물 재사용
    pf = pd.read_parquet(C.EXPORTS / "sigcand_feat_price_US.parquet", columns=["ticker", "date", "log_turnover"])
    lt = {(r.ticker, r.date): r.log_turnover for r in pf.itertuples(index=False)}

    recs = []
    for r in panel.itertuples(index=False):
        cik = tick2cik.get(r.ticker)
        T = pd.Timestamp(r.date).strftime("%Y-%m-%d")
        row = {"ticker": r.ticker, "date": r.date}
        if cik and cik in idx:
            v = lt.get((r.ticker, r.date))
            row.update(features_row(idx[cik], cik, T, cover, bs, wav, flt, yh.get(r.ticker),
                                    float(np.exp(v)) if v == v and v is not None else None))
        recs.append(row)
    df = pd.DataFrame(recs)
    for c in ("mcap", "public_float", "raw_close", "shares_T", "ev"):
        if c in df:
            df[c] = pd.to_numeric(df[c], errors="coerce")
    df.to_parquet(C.EXPORTS / "sigcand_feat_fund_US.parquet", index=False)

    # ---- 진단 ----
    print(f"\nrows {len(df)} · 재무(E0) {df['fin_end'].notna().mean():.1%} · 시총 {df['mcap'].notna().mean():.1%}")
    print("주식수 출처:", df["sh_src"].value_counts(dropna=False).to_dict())
    both = df.dropna(subset=["mcap", "public_float"])
    lr = np.log10(both["mcap"] / both["public_float"])
    print(f"시총/public float 로그10비: 중앙 {lr.median():+.2f}, 5~95% [{lr.quantile(.05):+.2f}, {lr.quantile(.95):+.2f}], "
          f"|log10|>1.5 비율 {(lr.abs() > 1.5).mean():.2%} (n={len(lr)})")
    print(f"시총 분포($M): {(df['mcap'] / 1e6).describe(percentiles=[.01, .05, .25, .5, .75, .95, .99]).round(1).to_dict()}")
    print("EV<=0 비율:", round(float((df["ev"] <= 0).mean()), 3), "· debt_missing 비율:",
          round(float(df["debt_missing"].fillna(False).mean()), 3))
    cols = [c for c in df.columns if c not in ("ticker", "date", "fin_end", "sh_src")]
    print("커버리지:", {c: round(float(df[c].notna().mean()), 2) for c in cols})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
