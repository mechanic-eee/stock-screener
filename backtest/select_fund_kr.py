#!/usr/bin/env python3
"""select_fund_kr.py — 선별 지표 탐색(한국): **확장 재무 신호**(종목 × 회계연도). 결과 변수는 읽지 않는다. 네트워크 없음.

  python backtest/select_fund_kr.py --src <기존 재무 캐시가 있는 exports 폴더(읽기 전용)> [--data <큰 자료 폴더>]

기존 패널(premise_panel.build_fund → wopt_oos_panel.add_fundamentals)과 **같은 입력 행·같은 운영 함수**다:
  회계연도 Y 와 Y−1 의 사업보고서(캐시 세 폴더, 앞의 것이 우선) → screener.fundamentals._row_from_report → _signals_from_rows(market="KR") → 운영 필터.
달라지는 것은 그 함수가 이미 계산해 주는 선택 지표까지 받아 두고, 같은 보고서의 당기·전기 값으로 몇 가지를 더하는 것뿐이다.

  기존과 같은 것(대조용)   _score_·_val_ (fundamental, altman_z, piotroski, gross_profit, accruals), raw_ 일곱 가지
  함수가 주는 선택 지표    roic, interest_cover, cfo_assets, op_margin_chg
  이 연구가 더하는 것      asset_growth(총자산 당기 ÷ 전기 − 1), earn_growth((영업이익 당기 − 전기) ÷ 전기 총자산),
                           share_chg((당기 순이익 ÷ 당기 EPS) ÷ (전기 순이익 ÷ 전기 EPS) − 1, 두 해 모두 |EPS| ≥ 10원, −35% 이하는 결측)
  가치 지표의 재료         revenue, op_income, op_cash_flow, borrowings, bank(유동자산을 나누어 적지 않는 회사),
                           n_eps(그해 주식수 = 순이익 ÷ EPS), n_adj(그 뒤의 분할·병합·무상증자를 다음 보고서의 고쳐 적은 전기 주식수로 맞춘 값 —
                           options_panel.Dart.shares 와 같은 규칙), n_fin(거기에 마지막 보고서 뒤의 단위 변화까지 맞춘 값 — 수정주가와 곱하면
                           시가총액이 된다), n_ok(지금의 상장주식수의 0.2 ~ 2배 안인가)
출력: <data>/kr_select/fundx.parquet · exports/select_fund_kr_summary.json(가용률, 기존 패널과의 대조, 주식수 대조)
"""
from __future__ import annotations

import argparse
import json
import re
import time
from pathlib import Path

import numpy as np
import pandas as pd

import select_lib as SL

SL.block_network()

from screener import fundamentals as fund  # noqa: E402
from screener.filters import base as fbase  # noqa: E402
from screener.models import FundamentalsBundle, TickerData  # noqa: E402

FKEYS = ["fundamental", "altman_z", "piotroski", "gross_profit", "accruals", "share_issuance"]
RAW = ["revenue_yoy", "op_margin", "debt_to_equity", "f_score", "altman_z", "accrual_ratio", "gross_profitability"]
OPT = ["roic", "interest_cover", "cfo_assets", "op_margin_chg"]
OWNERS = ("ifrs-full_ProfitLossAttributableToOwnersOfParent", "ifrs_ProfitLossAttributableToOwnersOfParent",
          "ifrs-full_ProfitLoss", "ifrs_ProfitLoss")
EPS = ("ifrs-full_BasicEarningsLossPerShare", "ifrs_BasicEarningsLossPerShare")
LAST_FY = 2025                      # 캐시에 있는 마지막 회계연도(단위 맞추기의 끝)


class Reports:
    """(회사 고유번호, 회계연도) → 사업보고서 행들. 폴더를 차례로 보고 파일이 처음 나오는 곳의 것을 쓴다(기존 패널과 같은 순서)."""

    def __init__(self, dirs: list[Path]):
        self.dirs = dirs
        self._mem: dict = {}
        self._cnt: dict = {}

    def get(self, corp: str, year: int):
        k = (corp, year)
        if k in self._mem:
            return self._mem[k]
        rep = None
        for d in self.dirs:
            fp = d / f"{corp}_{year}.json"
            if fp.exists():
                try:
                    rep = json.loads(fp.read_text(encoding="utf-8"))
                except Exception:  # noqa: BLE001
                    rep = None
                break
        self._mem[k] = rep
        return rep

    def counts(self, corp: str, year: int) -> tuple:
        """(당기 순이익 ÷ 당기 EPS, 전기 순이익 ÷ 전기 EPS) — 12월 검증의 options_panel.Dart.report 와 같은 규칙."""
        k = (corp, year)
        if k not in self._cnt:
            rep = self.get(corp, year)
            out = (None, None)
            if rep:
                inc = [x for x in rep if x.get("sj") in ("IS", "CIS") and x.get("thstrm")]
                eps = (next((x for x in inc if x.get("account_id") in EPS), None)
                       or next((x for x in inc if "기본" in (x.get("account") or "") and "주당" in (x.get("account") or "")), None))
                ni = next((x for i in OWNERS for x in inc if x.get("account_id") == i), None)

                def count(f):
                    a, b = (ni or {}).get(f), (eps or {}).get(f)
                    return a / b if a and b and abs(b) >= 10 and a / b > 0 else None
                out = (count("thstrm"), count("frmtrm"))
            self._cnt[k] = out
        return self._cnt[k]

    def shares_adj(self, corp: str, year: int):
        """year 회계연도의 주식수를 수정주가와 같은 단위로(그 뒤의 분할·병합을 반영). 되살리지 못하면 None."""
        n = self.counts(corp, year)[0]
        if not n:
            return None
        for y in range(year, LAST_FY):
            was, (now, again) = self.counts(corp, y)[0], self.counts(corp, y + 1)
            if was and now and again and not 0.77 < again / was < 1.3 and 0.7 < now / again < 1.43:
                n *= again / was                # 다음 해 보고서가 전기 주식수를 고쳐 적었고(분할·병합·무상증자), 그해 주식수도 그 단위다
        return n


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=None)
    ap.add_argument("--src", required=True, help="기존 재무 캐시(dart_cache, wopt_dart_cache)가 있는 exports 폴더 — 읽기만 한다")
    args = ap.parse_args()
    data = SL.data_dir(args.data)
    src = Path(args.src)
    dirs = [src / "dart_cache", src / "wopt_dart_cache", data / "dart_cache_part2"]
    R = Reports(dirs)
    cmap = json.loads((SL.ROOT / "data" / "dart_corp_map.json").read_text(encoding="utf-8"))
    fbase.load_all()
    pairs: set = set()
    for line in SL.LINES:
        f = pd.read_parquet(data / "kr_panel" / f"feat_{line}.parquet", columns=["ticker", "Y"])
        pairs |= set(zip(f["ticker"], f["Y"].astype(int)))
    empty = pd.DataFrame({"open": [], "high": [], "low": [], "close": [], "volume": []})
    recs, t0 = [], time.time()
    last_corp = None
    for i, (t, Y) in enumerate(sorted(pairs), 1):
        corp = cmap.get(t)
        if not corp:
            continue
        if corp != last_corp:               # 읽은 보고서는 회사가 바뀌면 버린다(메모리). 주식수 계산값(_cnt)은 작아서 둔다
            R._mem.clear()
            last_corp = corp
        rep_y, rep_p = R.get(corp, Y), R.get(corp, Y - 1)
        if not rep_y and not rep_p:
            continue
        rows = [fund._row_from_report(rep, yr, "11011") for yr, rep in ((Y, rep_y), (Y - 1, rep_p)) if rep]
        fb = fund._signals_from_rows(rows, market="KR") if rows else FundamentalsBundle(available=False)
        d = TickerData(ticker=t, market="KR", name=t, prices=empty)
        d.fundamentals = fb
        rec = {"ticker": t, "Y": int(Y), "has_Y": bool(rep_y), "has_Y1": bool(rep_p), "fund_available": bool(fb.available)}
        for k in RAW + OPT:
            v = getattr(fb, k, None)
            rec[f"raw_{k}" if k in RAW else k] = float(v) if v is not None else np.nan
        for k in FKEYS:
            o = fbase.get(k).apply(d)
            rec[f"_score_{k}"] = float(o.score) if o.available else np.nan
            rec[f"_val_{k}"] = float(o.value) if (o.available and o.value is not None) else np.nan
        if rep_y:
            cur = rows[0]
            ta, oi = fund._pick(rep_y, "total_assets"), fund._pick(rep_y, "op_income")
            ta_c, ta_p = (ta or {}).get("thstrm"), (ta or {}).get("frmtrm")
            oi_c, oi_p = (oi or {}).get("thstrm"), (oi or {}).get("frmtrm")
            if ta_c is not None and ta_p and ta_p > 0:
                rec["asset_growth"] = ta_c / ta_p - 1.0
                if oi_c is not None and oi_p is not None:
                    rec["earn_growth"] = (oi_c - oi_p) / ta_p
            n_c, n_p = R.counts(corp, Y)
            if n_c and n_p:
                ch = n_c / n_p - 1.0
                rec["share_chg"] = ch if ch > fund.SHARE_DROP_SUSPECT else np.nan
            rec["n_eps"] = n_c if n_c else np.nan
            n_adj = R.shares_adj(corp, Y)
            rec["n_adj"] = n_adj if n_adj else np.nan
            for k in ("revenue", "op_income", "op_cash_flow", "borrowings", "net_income", "total_equity"):
                v = cur.get(k)
                rec[f"v_{k}"] = float(v) if v is not None else np.nan
            rec["bank"] = cur.get("current_assets") is None
        recs.append(rec)
        if i % 3000 == 0:
            print(f"  {i}/{len(pairs)} · {len(recs)}줄 · {time.time() - t0:.0f}s", flush=True)
    out = pd.DataFrame(recs)
    for c in ("asset_growth", "earn_growth", "share_chg", "n_eps", "n_adj", "v_revenue", "v_op_income", "v_op_cash_flow", "v_borrowings",
              "v_net_income", "v_total_equity"):
        if c not in out:
            out[c] = np.nan
        out[c] = out[c].astype(float)
    out["bank"] = out["bank"].fillna(False).astype(bool)
    # ---- 마지막 보고서 뒤의 분할·병합(2026년): 보고서로는 볼 수 없다. 수정주가는 오늘 단위이므로, 상장 종목은 마지막으로 되살린 주식수(그해 보고서
    #      단위)를 지금의 상장주식수와 견줘 0.77 ~ 1.3배 밖이면 단위가 바뀐 것으로 보고 그 비율을 전 회계연도에 곱한다(위의 연쇄 규칙과 같은 문턱).
    #      그러고도 지금의 상장주식수의 0.2 ~ 2배 밖이면(보고서가 비어 연쇄가 끊긴 경우 등) 시가총액을 만들지 않는다. 수정주가와 같은 종류의
    #      단위 환산이지만 2026년의 상장주식수를 쓴다는 점은 한계에 적는다.
    uni = SL.lib("KR").load_universe(data).set_index("ticker")
    now = out["ticker"].map(uni["shares_now"]).to_numpy(float)
    listed = (out["ticker"].map(uni["status"]) == "listed").to_numpy()
    last = out[out["n_adj"].notna()].sort_values("Y").groupby("ticker").tail(1).set_index("ticker")
    n_last = out["ticker"].map(last["n_adj"]).to_numpy(float)
    y_last = out["ticker"].map(last["Y"]).to_numpy(float)
    with np.errstate(invalid="ignore", divide="ignore"):
        r = now / n_last
    link = np.where(listed & np.isfinite(r) & ~((r > 0.77) & (r < 1.3)), r, 1.0)
    out["unit_link"] = link
    out["n_last_year"] = y_last
    out["n_fin"] = out["n_adj"].to_numpy(float) * link
    with np.errstate(invalid="ignore", divide="ignore"):
        rel = out["n_fin"].to_numpy(float) / now
    out["n_rel_now"] = rel
    out["n_ok"] = np.isfinite(out["n_fin"].to_numpy(float)) & (~listed | ~np.isfinite(now) | ((rel >= 0.2) & (rel <= 2.0)))
    out.to_parquet(SL.sel_dir(data, "KR") / "fundx.parquet", index=False)
    # ---- 기존 패널(fund_p2)과의 대조
    old = pd.read_parquet(data / "kr_panel" / "fund_p2.parquet")
    m = old.merge(out, on=["ticker", "Y"], how="outer", suffixes=("_old", ""), indicator=True)
    both = m[m["_merge"] == "both"]
    cmp_ = {}
    for c in [f"_score_{k}" for k in FKEYS[:5]] + [f"_val_{k}" for k in FKEYS[:5]] + [f"raw_{k}" for k in RAW]:
        a, b = both[c].to_numpy(float), both[f"{c}_old"].to_numpy(float)
        ok = np.isfinite(a) & np.isfinite(b)
        cmp_[c] = {"rows_both": int(ok.sum()), "nan_pattern_same": bool((np.isnan(a) == np.isnan(b)).all()),
                   "max_abs_diff": float(np.abs(a[ok] - b[ok]).max()) if ok.any() else 0.0}
    # ---- 받은 주식수 파일과의 대조(있는 회사만)
    shdir = data / "dart_cache_part2" / "shares"
    chk = []
    if shdir.exists():
        inv = {}
        for t, c in cmap.items():
            inv.setdefault(c, t)
        key = {(cmap.get(t), int(y)): n for t, y, n in zip(out["ticker"], out["Y"], out["n_eps"]) if np.isfinite(n)}
        for p in shdir.iterdir():
            mm = re.fullmatch(r"(\d{8})_(\d{4})\.json", p.name)
            if not mm or p.stat().st_size <= 4:
                continue
            k = (mm.group(1), int(mm.group(2)))
            if k not in key:
                continue
            try:
                rows = json.loads(p.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001
                continue
            tot = next((x for x in rows if x.get("se") == "합계"), None) or next((x for x in rows if x.get("se") == "보통주"), None)
            if not tot:
                continue
            try:
                issued = float(str(tot.get("istc_totqy")).replace(",", ""))
            except ValueError:
                continue
            if issued > 0:
                chk.append(key[k] / issued)
    chk = np.array(chk, dtype=float)
    f4 = out[[f"_score_{k}" for k in FKEYS[:4]]].notna().all(axis=1)
    summary = {
        "pairs_in_panel": int(len(pairs)), "rows": int(len(out)), "tickers": int(out["ticker"].nunique()),
        "rows_four_signals": int(f4.sum()),
        "old_panel_rows": int(len(old)), "rows_both": int(len(both)), "only_old": int((m["_merge"] == "left_only").sum()),
        "only_new": int((m["_merge"] == "right_only").sum()),
        "compare_with_old_panel": cmp_,
        "coverage_of_rows_with_four_signals": {c: round(float(out.loc[f4, c].notna().mean()), 4) for c in
                                               OPT + ["asset_growth", "earn_growth", "share_chg", "n_eps", "n_adj", "v_revenue", "v_borrowings"]},
        "bank_rows_share": round(float(out["bank"].mean()), 4),
        "share_count_check": {"pairs_compared": int(len(chk)), "median_ratio_eps_count_over_issued": float(np.median(chk)) if len(chk) else None,
                              "within_10pct": float((np.abs(chk - 1) <= 0.10).mean()) if len(chk) else None,
                              "within_25pct": float((np.abs(chk - 1) <= 0.25).mean()) if len(chk) else None,
                              "p05": float(np.quantile(chk, 0.05)) if len(chk) else None, "p95": float(np.quantile(chk, 0.95)) if len(chk) else None},
        "unit_adjusted_rows": int(((out["n_adj"] / out["n_eps"] - 1).abs() > 1e-9).sum()),
        "final_link": {"tickers_with_count": int(len(last)), "tickers_linked": int(out.loc[out["unit_link"] != 1.0, "ticker"].nunique()),
                       "tickers_linked_up(more_shares_now)": int(out.loc[out["unit_link"] >= 1.3, "ticker"].nunique()),
                       "tickers_linked_down(fewer_shares_now)": int(out.loc[out["unit_link"] <= 0.77, "ticker"].nunique()),
                       "rows_with_count": int(out["n_adj"].notna().sum()), "rows_dropped_by_guard": int((out["n_adj"].notna() & ~out["n_ok"]).sum()),
                       "last_count_year": {str(int(k)): int(v) for k, v in last["Y"].value_counts().sort_index().items()}},
    }
    (SL.EXP / "select_fund_kr_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=1), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
