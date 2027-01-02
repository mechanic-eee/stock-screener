#!/usr/bin/env python3
"""select_fund_us.py — 선별 지표 탐색(미국): **확장 재무 신호**(회사 × 공시일). 결과 변수는 읽지 않는다. 네트워크 없음.

  python backtest/select_fund_us.py [--data <큰 자료 폴더>]
  python backtest/select_fund_us.py --cut 2021-03-31 --tag _cut20210331 [--cut-present]    # 미래 참조 점검(그날 뒤에 공시된 값을 지우고)
  python backtest/select_fund_us.py --verify                                               # 기존 패널·자른 것과 대조

전제 검증의 premise_us_fund.py 와 **같은 행·같은 운영 함수**다: 회사마다 새 연간 보고서가 공시된 날(epoch)에 그날까지 공시된 값으로
기간 행(최근 기준일 3개)을 만들고 → screener.fundamentals._signals_from_rows(market="KR", 연간 값을 그대로 쓰는 경로) → 운영 필터.
달라지는 것은 그 행에 이자비용과 차입금(select_us_facts.py 가 뽑은 계정)을 더해, 같은 함수가 ROIC·이자보상배율까지 내게 하는 것뿐이다.
  · 이자비용·차입금의 시점 규칙은 12월 검증(sigcand_fund_us)과 같다: 10-K(정정 포함)·fp=FY·`filed <= epoch`, (항목, 기준일)마다 우선순위가
    가장 높은 태그의 가장 늦게 공시된 값. 이자비용은 350 ~ 380일 기간만. 차입금 합산은 sigcand_fund_us.total_debt 그대로.
  · 작은 파일(wopt_edgar_cache)만 있는 회사는 이 계정들을 알 수 없다 → 차입금·이자비용 결측(0으로 보지 않는다).
  · 이자가 총자산의 0.1%를 넘는데 찾은 차입금의 15%보다 크면 차입금을 놓친 것으로 보고 결측으로 둔다(운영의 한국 쪽 점검과 같은 문턱).
  · 더하는 것: asset_growth(총자산 ÷ 1년 전 − 1), earn_growth((영업이익 − 1년 전) ÷ 1년 전 총자산), 가치 지표의 재료(매출·영업이익·영업현금흐름·차입금·은행 여부).
출력: <data>/us_select/fundx_epochs[<tag>].parquet · (--verify) exports/select_fund_us_summary.json
"""
from __future__ import annotations

import argparse
import json
import time
from datetime import date

import numpy as np
import pandas as pd

import select_lib as SL

SL.block_network()

FKEYS = ["fundamental", "altman_z", "piotroski", "gross_profit", "accruals", "share_issuance"]
RAW = ["revenue_yoy", "op_margin", "debt_to_equity", "f_score", "altman_z", "accrual_ratio", "gross_profitability", "share_change_yoy"]
OPT = ["roic", "interest_cover", "cfo_assets", "op_margin_chg"]
DEBT_FIELDS = ["debt_combined", "lt_debt_total", "lt_debt_nc", "lt_debt_cur", "debt_cur", "st_borrow", "lt_debt_lease", "lt_debt_lease_cur",
               "notes_lt", "notes_cur", "conv_notes", "loc"]
CUTS = ["2019-06-28", "2021-03-31", "2024-09-30"]
RATE_MAX = 0.15                 # screener.fundamentals._KR_MAX_RATE 와 같은 값


def _dur(start, end) -> int | None:
    try:
        return (date.fromisoformat(end[:10]) - date.fromisoformat(start[:10])).days
    except (ValueError, TypeError):
        return None


def extra_index(X: pd.DataFrame) -> dict:
    """cik → 항목 → 기준일 → [(공시일, 우선순위, 값)]. 10-K·fp=FY. 이자비용은 350 ~ 380일 기간, 차입금은 시점 값만."""
    idx: dict = {}
    X = X[X["form"].isin(["10-K", "10-K/A"]) & (X["fp"] == "FY")]
    for r in X.itertuples(index=False):
        if r.field == "interest_exp":
            if not r.start:
                continue
            d = _dur(r.start, r.end)
            if d is None or not (350 <= d <= 380):
                continue
        elif r.start:
            continue
        idx.setdefault(r.cik, {}).setdefault(r.field, {}).setdefault(r.end, []).append((r.filed, int(r.prio), float(r.val)))
    return idx


def val_at(fi: dict, field: str, end: str, T: str):
    """(항목, 기준일)의 T 시점 값: 우선순위가 가장 높은 태그 → 그 안에서 가장 늦게 공시된 값(sigcand_fund_us.val_at 과 같다)."""
    lst = fi.get(field, {}).get(end)
    if not lst:
        return None
    ok = [x for x in lst if x[0] <= T]
    if not ok:
        return None
    best = min(x[1] for x in ok)
    return max(x for x in ok if x[1] == best)[2]


def total_debt(g) -> tuple:
    """이자부 차입금 합계(sigcand_fund_us.total_debt 를 옮긴 것). 차입금 계정이 하나도 없으면 (0, True)."""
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


def build(data, cut: str | None, tag: str, cut_present: bool) -> None:
    import premise_us_fund as PF
    import premise_us_lib as PL
    from screener import fundamentals as fund

    F = pd.read_parquet(data / "us_panel" / "facts.parquet")
    for c in ("tag", "form", "fp"):
        F[c] = F[c].astype(str)
    X = pd.read_parquet(SL.sel_dir(data, "US") / "facts_extra.parquet")
    if cut is not None:
        F, X = F[F["filed"] <= cut], X[X["filed"] <= cut]
    idx = PF.build_index(F)
    P = pd.read_parquet(data / "us_panel" / "facts_present.parquet")
    present: dict = {}
    if cut is not None and cut_present:             # 태그 고르기(회사 단위의 첫 태그)까지 그날 알려진 것으로 제한한 경우
        for cik, tg in zip(F["cik"], F["tag"]):
            present.setdefault(cik, set()).add(tg)
    else:
        for cik, tg in zip(P["cik"], P["tag"]):
            present.setdefault(cik, set()).add(tg)
    del F
    xi = extra_index(X)
    del X
    folder = dict(pd.read_parquet(SL.sel_dir(data, "US") / "facts_extra_files.parquet").itertuples(index=False, name=None))
    sc = PF.Scorer()
    last = cut or max(T for ln in PL.LINES for T in PL.signal_dates(ln)).strftime("%Y-%m-%d")
    recs, t0 = [], time.time()
    for i, (cik, ci) in enumerate(sorted(idx.items()), 1):
        pres = present.get(cik, set())
        fx = xi.get(cik, {})
        slim = folder.get(cik) == "wopt_edgar_cache"
        tg_ta = next((t for t in PL.SEC_TAGS["total_assets"] if t in pres), None)
        tg_ni = next((t for t in PL.SEC_TAGS["net_income"] if t in pres), None)
        prev_key = None
        for E in PF.epochs_of(ci, last):
            rows, end_latest = PF.pit_rows(ci, pres, E)
            if not rows:
                continue
            key = json.dumps(rows, sort_keys=True)
            if key == prev_key:                     # 기존 패널과 같은 줄임(기간 행이 같으면 새 줄을 만들지 않는다)
                continue
            prev_key = key
            ends = sorted(PF.by_end(ci, tg_ta, E).keys(), reverse=True) or sorted(PF.by_end(ci, tg_ni, E).keys(), reverse=True)
            ends = ends[:3]
            miss0, unk0 = True, False
            for r, e in zip(rows, ends):
                g = lambda fld, e=e: val_at(fx, fld, e, E)       # noqa: E731
                if slim:
                    r["interest_expense"], r["borrowings"] = None, None
                else:
                    r["interest_expense"] = g("interest_exp")
                    debt, missing = total_debt(g)
                    # 운영의 한국 쪽 점검(fundamentals._kr_extra_lines)과 같은 문턱: 이자가 총자산의 0.1%를 넘는데 찾은 차입금의 15%보다도 크면
                    # 차입금을 놓친 것이다(목록 밖의 태그를 쓰는 회사) → 0으로 두지 않고 '알 수 없음'
                    ie, ta = r["interest_expense"], r.get("total_assets")
                    unknown = bool(ie and ta and ie > 0.001 * ta and ie > RATE_MAX * debt)
                    r["borrowings"] = None if unknown else debt
                    if e == ends[0]:
                        miss0, unk0 = missing, unknown
            fb = sc.fund._signals_from_rows(rows, market="KR")
            d = sc.TickerData(ticker="X", market="US", name="X", prices=sc.empty)
            d.fundamentals = fb
            rec = {"cik": cik, "epoch": E, "end_latest": end_latest, "fund_available": bool(fb.available), "slim": bool(slim), "debt_missing": bool(miss0),
                   "debt_unknown": bool(unk0)}
            for k in RAW + OPT:
                v = getattr(fb, k, None)
                rec[f"raw_{k}" if k in RAW else k] = float(v) if v is not None else np.nan
            for k in FKEYS:
                o = sc.fbase.get(k).apply(d)
                rec[f"_score_{k}"] = float(o.score) if o.available else np.nan
                rec[f"_val_{k}"] = float(o.value) if (o.available and o.value is not None) else np.nan
            srt = sorted(rows, key=lambda r: r["period"], reverse=True)
            cur = srt[0]
            prev = fund._yoy_row(srt, fund._to_date(cur["period"]))
            if prev is not None and prev.get("total_assets") and prev["total_assets"] > 0 and cur.get("total_assets") is not None:
                rec["asset_growth"] = cur["total_assets"] / prev["total_assets"] - 1.0
                if cur.get("op_income") is not None and prev.get("op_income") is not None:
                    rec["earn_growth"] = (cur["op_income"] - prev["op_income"]) / prev["total_assets"]
            for k in ("revenue", "op_income", "op_cash_flow", "borrowings", "interest_expense"):
                v = cur.get(k)
                rec[f"v_{k}"] = float(v) if v is not None else np.nan
            rec["bank"] = cur.get("current_assets") is None
            recs.append(rec)
        if i % 1000 == 0:
            print(f"  {i}/{len(idx)} 회사 · {len(recs)}줄 · {time.time() - t0:.0f}s", flush=True)
    out = pd.DataFrame(recs)
    for c in ("asset_growth", "earn_growth", "v_revenue", "v_op_income", "v_op_cash_flow", "v_borrowings", "v_interest_expense"):
        if c not in out:
            out[c] = np.nan
        out[c] = out[c].astype(float)
    out.to_parquet(SL.sel_dir(data, "US") / f"fundx_epochs{tag}.parquet", index=False)
    print(f"[US] (회사, 공시일) {len(out)}줄 · 회사 {out['cik'].nunique()} → fundx_epochs{tag}.parquet · {time.time() - t0:.0f}s", flush=True)


def verify(data) -> None:
    sd = SL.sel_dir(data, "US")
    new = pd.read_parquet(sd / "fundx_epochs.parquet")
    old = pd.read_parquet(data / "us_panel" / "fund_epochs.parquet")
    m = old.merge(new, on=["cik", "epoch"], how="outer", suffixes=("_old", ""), indicator=True)
    both = m[m["_merge"] == "both"]
    cmp_ = {}
    for c in [f"_score_{k}" for k in FKEYS] + [f"_val_{k}" for k in FKEYS] + [f"raw_{k}" for k in RAW]:
        a, b = both[c].to_numpy(float), both[f"{c}_old"].to_numpy(float)
        ok = np.isfinite(a) & np.isfinite(b)
        cmp_[c] = {"rows_both": int(ok.sum()), "nan_pattern_same": bool((np.isnan(a) == np.isnan(b)).all()),
                   "max_abs_diff": float(np.abs(a[ok] - b[ok]).max()) if ok.any() else 0.0}
    f4 = new[[f"_score_{k}" for k in FKEYS[:4]]].notna().all(axis=1)
    res = {"epochs_old": int(len(old)), "epochs_new": int(len(new)), "both": int(len(both)), "only_old": int((m["_merge"] == "left_only").sum()),
           "only_new": int((m["_merge"] == "right_only").sum()), "compare_with_old_panel": cmp_,
           "coverage_of_epochs_with_four_signals": {c: round(float(new.loc[f4, c].notna().mean()), 4) for c in
                                                    OPT + ["asset_growth", "earn_growth", "raw_share_change_yoy", "v_borrowings", "v_interest_expense"]},
           "slim_share_of_epochs": round(float(new["slim"].mean()), 4), "debt_tags_absent_share(non-slim)": round(float(new.loc[~new["slim"], "debt_missing"].mean()), 4),
           "debt_set_unknown_by_interest_check_share(non-slim)": round(float(new.loc[~new["slim"], "debt_unknown"].mean()), 4),
           "truncation": {}}
    val_cols = [c for c in new.columns if c not in ("cik", "epoch", "end_latest")]
    for cut in CUTS:
        for tg, label in ((f"_cut{cut.replace('-', '')}", "facts_cut"), (f"_cut{cut.replace('-', '')}p", "facts_and_tag_choice_cut")):
            fp = sd / f"fundx_epochs{tg}.parquet"
            if not fp.exists():
                continue
            c = pd.read_parquet(fp)
            full = new[new["epoch"] <= cut]
            mm = c.merge(full, on=["cik", "epoch"], how="outer", suffixes=("", "_full"), indicator=True)
            b = mm[mm["_merge"] == "both"]
            diff_rows = np.zeros(len(b), dtype=bool)
            for col in val_cols:
                x, y = b[col], b[f"{col}_full"]
                if x.dtype == bool or y.dtype == bool:
                    diff_rows |= (x.astype(bool).to_numpy() != y.astype(bool).to_numpy())
                else:
                    xa, ya = x.to_numpy(float), y.to_numpy(float)
                    diff_rows |= ~((np.isnan(xa) & np.isnan(ya)) | (xa == ya))
            res["truncation"].setdefault(cut, {})[label] = {
                "epochs_cut": int(len(c)), "epochs_full_upto_cut": int(len(full)), "both": int(len(b)),
                "only_cut": int((mm["_merge"] == "left_only").sum()), "only_full": int((mm["_merge"] == "right_only").sum()),
                "rows_with_any_difference": int(diff_rows.sum())}
            print(f"[US] 자르기 {cut} ({label}): {res['truncation'][cut][label]}", flush=True)
    (SL.EXP / "select_fund_us_summary.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({k: v for k, v in res.items() if k != "truncation"}, ensure_ascii=False, indent=1), flush=True)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=None)
    ap.add_argument("--cut", default=None)
    ap.add_argument("--tag", default="")
    ap.add_argument("--cut-present", action="store_true")
    ap.add_argument("--verify", action="store_true")
    args = ap.parse_args()
    data = SL.data_dir(args.data)
    SL.lib("US")
    if args.verify:
        verify(data)
    else:
        build(data, args.cut, args.tag, args.cut_present)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
