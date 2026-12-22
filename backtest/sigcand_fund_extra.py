#!/usr/bin/env python3
"""sigcand 3군 보강 — 가격이 필요 없는(시총 무관) 퀄리티 후보를 두 시장에서 같은 정의로 PIT 생성.

US: EDGAR 사실 테이블(sigcand_edgar_facts.parquet)에서 추가 컬럼만 계산 → exports/sigcand_feat_fund_US_extra.parquet
    (sigcand_feat_fund_US.parquet은 다시 만들지 않는다.)
KR: 이미 받아 둔 DART 사업보고서 캐시(exports/dart_cache/{corp}_{year}.json)만 읽는다 — **네트워크·API 키 사용 없음**.
    PIT 규칙은 dart_pit과 동일(T ≥ 다음해 4/1인 FY). → exports/sigcand_feat_fund_KR.parquet

공통 후보: roa, roe, opm(영업이익률), asset_turn(매출/총자산), cfo_ta, lev_ta(총부채/총자산), cur_ratio,
          cash_ta, runway, asset_growth, int_cov, oscore(FFO 대용 = CFO), gm_trend
Usage: python backtest/sigcand_fund_extra.py
"""
from __future__ import annotations

import json

import numpy as np
import pandas as pd

import sigcand_common as C


def ratios(cur: dict, prev: dict | None) -> dict:
    """정규화된 연간 행(cur/prev) → 가격 무관 후보. 키: revenue, op_income, net_income, cfo, gross_profit,
    total_assets, total_liab, equity, current_assets, current_liab, cash_sti, interest."""
    o: dict = {}

    def r(a, b, pos=True):
        if a is None or b is None:
            return np.nan
        if pos and b <= 0:
            return np.nan
        return a / b if b != 0 else np.nan
    ta, tl, eq = cur.get("total_assets"), cur.get("total_liab"), cur.get("equity")
    rev, opi, ni, cfo = cur.get("revenue"), cur.get("op_income"), cur.get("net_income"), cur.get("cfo")
    ca, cl, cash, intr = cur.get("current_assets"), cur.get("current_liab"), cur.get("cash_sti"), cur.get("interest")
    o["roa"] = r(ni, ta)
    o["roe"] = r(ni, eq)
    o["opm"] = r(opi, rev)
    o["asset_turn"] = r(rev, ta)
    o["cfo_ta"] = r(cfo, ta)
    o["lev_ta"] = r(tl, ta)
    o["cur_ratio"] = r(ca, cl)
    o["cash_ta"] = r(cash, ta)
    o["int_cov"] = r(opi, intr)
    if cfo is not None and cash is not None:
        o["runway"] = 99.0 if cfo >= 0 else min(99.0, cash / (-cfo))
    o["cfo_pos"] = (1.0 if cfo > 0 else 0.0) if cfo is not None else np.nan
    if prev:
        ta1 = prev.get("total_assets")
        o["asset_growth"] = (ta / ta1 - 1.0) if (ta is not None and ta1 and ta1 > 0) else np.nan
        gp, gp1, rev1 = cur.get("gross_profit"), prev.get("gross_profit"), prev.get("revenue")
        if gp is not None and rev and rev > 0 and gp1 is not None and rev1 and rev1 > 0:
            o["gm_trend"] = gp / rev - gp1 / rev1
        ni1 = prev.get("net_income")
        if (ta and ta > 0 and tl is not None and tl > 0 and ca is not None and cl is not None and ca > 0
                and ni is not None and ni1 is not None and cfo is not None):
            chin = (ni - ni1) / (abs(ni) + abs(ni1)) if (abs(ni) + abs(ni1)) > 0 else 0.0
            o["oscore"] = (-1.32 - 0.407 * np.log(ta) + 6.03 * (tl / ta) - 1.43 * ((ca - cl) / ta)
                           + 0.0757 * (cl / ca) - 1.72 * (1.0 if tl > ta else 0.0) - 2.37 * (ni / ta)
                           - 1.83 * (cfo / tl) + 0.285 * (1.0 if (ni < 0 and ni1 < 0) else 0.0) - 0.521 * chin)
    return o


# --------------------------------------------------------------------------- US
def build_us() -> pd.DataFrame:
    import sigcand_fund_us as U
    panel = pd.read_parquet(C.EXPORTS / "validation_panel_US_v1.parquet", columns=["ticker", "date"])
    cmap = json.loads((C.EXPORTS / "edgar_cache" / "_cik_map.json").read_text(encoding="utf-8"))
    t2c = {t: cmap.get(t.upper()) for t in panel["ticker"].unique()}
    facts = pd.read_parquet(C.EXPORTS / "sigcand_edgar_facts.parquet")
    facts = facts[facts["cik"].isin({c for c in t2c.values() if c})]
    idx, *_ = U.build_index(facts)
    del facts
    recs = []
    for r in panel.itertuples(index=False):
        row = {"ticker": r.ticker, "date": r.date}
        cik = t2c.get(r.ticker)
        fi = idx.get(cik) if cik else None
        if fi:
            T = pd.Timestamp(r.date).strftime("%Y-%m-%d")
            e0, e1 = U.pick_ends(fi, T)
            if e0 is not None and (U._d(T) - U._d(e0)).days <= U.STALE_FIN_DAYS:
                def norm(end):
                    def g(f):
                        return U.val_at(fi, f, end, T)
                    ta, eq = g("total_assets"), g("equity")
                    tl = g("total_liab")
                    if tl is None and ta is not None and eq is not None:
                        tl = ta - eq
                    rev, gp = g("revenue"), g("gross_profit")
                    if gp is None and rev is not None and g("cogs") is not None:
                        gp = rev - g("cogs")
                    cash, sti = g("cash"), g("st_inv")
                    return {"revenue": rev, "op_income": g("op_income"), "net_income": g("net_income"),
                            "cfo": g("cfo"), "gross_profit": gp, "total_assets": ta, "total_liab": tl,
                            "equity": eq, "current_assets": g("current_assets"), "current_liab": g("current_liab"),
                            "cash_sti": (cash + (sti or 0.0)) if cash is not None else None,
                            "interest": g("interest_exp")}
                row.update(ratios(norm(e0), norm(e1) if e1 else None))
        recs.append(row)
    return pd.DataFrame(recs)


# --------------------------------------------------------------------------- KR
_EXTRA_IDS = {
    "cash": (("ifrs-full_CashAndCashEquivalents",), ("현금및현금성자산",)),
    "stfin": (("dart_ShortTermDepositsNotClassifiedAsCashEquivalents",
               "ifrs-full_ShorttermDepositsNotClassifiedAsCashEquivalents"), ("단기금융상품",)),
    "fin_cost": (("ifrs-full_FinanceCosts",), ("금융비용", "금융원가")),
    "int_paid": (("ifrs-full_InterestPaidClassifiedAsOperatingActivities",), ("이자의 지급", "이자지급", "이자의지급")),
}


def _pick_extra(rep: list[dict], key: str):
    ids, names = _EXTRA_IDS[key]
    for it in rep:
        if it.get("account_id") in ids and it.get("thstrm") is not None:
            return it["thstrm"]
    for it in rep:
        if it.get("account") in names and it.get("thstrm") is not None:
            return it["thstrm"]
    return None


def build_kr() -> pd.DataFrame:
    import dart_pit
    from screener import fundamentals as fund
    panel = pd.read_parquet(C.EXPORTS / "validation_panel_KR_v1.parquet", columns=["ticker", "date"])
    corp_map = json.loads((C.ROOT / "data" / "dart_corp_map.json").read_text(encoding="utf-8"))
    cache = C.EXPORTS / "dart_cache"
    memo: dict = {}

    def rep(corp, yr):
        k = (corp, yr)
        if k not in memo:
            fp = cache / f"{corp}_{yr}.json"
            try:
                memo[k] = json.loads(fp.read_text(encoding="utf-8")) if fp.exists() else None
            except Exception:
                memo[k] = None
        return memo[k]

    def norm(corp, yr):
        rp = rep(corp, yr)
        if not rp:
            return None
        b = fund._row_from_report(rp, yr, "11011")
        cash = _pick_extra(rp, "cash")
        stf = _pick_extra(rp, "stfin")
        fc = _pick_extra(rp, "fin_cost")
        ip = _pick_extra(rp, "int_paid")
        return {"revenue": b["revenue"], "op_income": b["op_income"], "net_income": b["net_income"],
                "cfo": b["op_cash_flow"], "gross_profit": b["gross_profit"], "total_assets": b["total_assets"],
                "total_liab": b["total_debt"], "equity": b["total_equity"], "current_assets": b["current_assets"],
                "current_liab": b["current_liabilities"],
                "cash_sti": (cash + (stf or 0.0)) if cash is not None else None,
                "interest": fc if (fc is not None and fc > 0) else (abs(ip) if ip else None)}

    recs, n_nocorp, n_norep = [], 0, 0
    for r in panel.itertuples(index=False):
        row = {"ticker": r.ticker, "date": r.date}
        corp = corp_map.get(r.ticker)
        if not corp:
            n_nocorp += 1
        else:
            Y = dart_pit.fiscal_year_asof(pd.Timestamp(r.date).strftime("%Y-%m-%d"))
            cur = norm(corp, Y)
            yc = Y
            if cur is None:               # dart_pit.pit_rows와 동일: Y가 없으면 Y-1을 현재행으로
                cur, yc = norm(corp, Y - 1), Y - 1
            if cur is None:
                n_norep += 1
            else:
                row["fin_year"] = yc
                row.update(ratios(cur, norm(corp, yc - 1)))
        recs.append(row)
    print(f"  [KR] rows {len(recs)}, corp_code 없음 {n_nocorp}, 캐시 보고서 없음 {n_norep}", flush=True)
    return pd.DataFrame(recs)


def main() -> int:
    kr = build_kr()
    kr.to_parquet(C.EXPORTS / "sigcand_feat_fund_KR.parquet", index=False)
    print("  KR 커버리지:", {c: round(float(kr[c].notna().mean()), 2) for c in kr.columns if c not in ("ticker", "date")}, flush=True)
    us = build_us()
    us.to_parquet(C.EXPORTS / "sigcand_feat_fund_US_extra.parquet", index=False)
    print("  US 커버리지:", {c: round(float(us[c].notna().mean()), 2) for c in us.columns if c not in ("ticker", "date")}, flush=True)
    # 스폿체크: 삼성전자·SK하이닉스 ROA/영업이익률이 상식적인가 (패널에 없을 수 있어 캐시에서 직접)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
