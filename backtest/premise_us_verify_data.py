#!/usr/bin/env python3
"""premise_us_verify_data.py — 전제 검증(미국): 새로 만든 자료가 **기존 자료와 겹치는 곳에서 같은가**, 미래 봉을 쓰지 않는가. 네트워크 없음.

  python backtest/premise_us_verify_data.py --data <큰 자료 폴더> [--cuts 2019-06-28 2021-03-31 2024-09-30]

1. 봉: 기존 계좌 연구의 수정 OHLC(exports/exit_ohlc_cache/tmsim/ohlc_US.parquet, 1,324종목)와 새 봉(bars.parquet)이 같은가.
2. 패널: 새 패널에서 **기존 정의의 하락률(dd_old) ≥ 50%** 인 행이 기존 패널(월말 = tmsim/panel_US, 15일 = struct_in/panel_US_d15)의 행과 같은가.
   행의 집합, 종가, 거래대금, 하락률, 종가 ATR%(기존 `_val_atr_risk`), 재무 점수 넷, 그리고 기존 두 순위(L: 운영 ATR / 종가 ATR)의 값.
   다른 것은 전부 세고 까닭을 나눈다.
3. 미래 참조: 시세를 어느 날짜에서 잘라 낸 뒤 같은 코드로 다시 만든 패널(--cuts, premise_us_panel.py --cut 으로 미리 만들어 둔 것)이
   그 날짜까지의 행에서 같은가. 엔진이 살 수 있는지(eng_ok — 신호 뒤 5거래일 안에 봉이 있는가)는 자른 날의 신호일에서만 달라질 수 있다.
4. 옛 종가: 이은 비율이 겹치는 구간에서 일정했는가(premise_us_bars.py 가 이미 0.5% 기준으로 걸렀다), 실제 5년 창이 찬 행의 비율.

출력: exports/premise_us_verify_data.json · premise_us_verify_panel_diff.csv
"""
from __future__ import annotations

import argparse
import json

import numpy as np
import pandas as pd

import premise_us_lib as PL

TM = PL.EXP / "exit_ohlc_cache" / "tmsim"
D15 = PL.EXP / "exit_ohlc_cache" / "struct_in" / "panel_US_d15.parquet"


def check_bars(data) -> dict:
    old = pd.read_parquet(TM / "ohlc_US.parquet")
    old["date"] = pd.to_datetime(old["date"])
    tick = sorted(old["ticker"].unique())
    new = pd.read_parquet(data / "us_panel" / "bars.parquet")
    new = new[new["ticker"].isin(set(tick))].copy()
    new["ticker"] = new["ticker"].astype(str)
    m = old.merge(new, on=["ticker", "date"], how="outer", suffixes=("_o", "_n"), indicator=True)
    both = m[m["_merge"] == "both"]
    out = {"old_tickers": len(tick), "new_has_tickers": int(new["ticker"].nunique()), "old_bars": int(len(old)), "new_bars": int(len(new)),
           "bars_only_old": int((m["_merge"] == "left_only").sum()), "bars_only_new": int((m["_merge"] == "right_only").sum())}
    for c in ("open", "high", "low", "close"):
        a, b = both[f"{c}_o"].to_numpy(float), both[f"{c}_n"].to_numpy(float)
        out[f"{c}_max_rel_diff"] = float(np.nanmax(np.abs(a / b - 1.0)))
        out[f"{c}_identical"] = int((a == b).sum())
    out["kind_same"] = int((both["kind_o"].astype(str) == both["kind_n"].astype(str)).sum())
    out["compared_bars"] = int(len(both))
    return out


def check_panel(data, line: str, old_fp, uni: pd.DataFrame) -> tuple[dict, pd.DataFrame]:
    import exit_data as D
    import wopt_lib as WL

    old = pd.read_parquet(old_fp)
    old["date"] = pd.to_datetime(old["date"])
    common = set(uni.loc[uni["security_type"] == "common", "ticker"])
    types = dict(zip(uni["ticker"], uni["security_type"]))
    non_common = old[~old["ticker"].isin(common)]
    oc = old[old["ticker"].isin(common)].copy()
    f = PL.load_feat(data, line)
    new = f[f["dd_old"] >= 50.0].copy()
    m = oc.merge(new, on=["ticker", "date"], how="outer", indicator=True)
    both = m[m["_merge"] == "both"]
    lo, ro = m[m["_merge"] == "left_only"], m[m["_merge"] == "right_only"]
    res = {"old_rows": int(len(old)), "old_rows_non_common": int(len(non_common)),
           "old_non_common_by_type": {str(k): int(v) for k, v in non_common["ticker"].map(types).fillna("not_in_price_file").value_counts().items()},
           "old_non_common_with_all_four_fundamentals": int(non_common[[f"_score_{k}" for k in PL.FUND4]].notna().all(axis=1).sum()),
           "old_rows_common": int(len(oc)), "new_rows_dd_old_ge_50": int(len(new)), "rows_both": int(len(both)),
           "rows_only_old": int(len(lo)), "rows_only_new": int(len(ro))}
    # 한쪽에만 있는 행의 까닭
    if len(lo):
        ff = f.set_index(["ticker", "date"])
        why = []
        for t, T, ddo in zip(lo["ticker"], lo["date"], lo["drawdown_pct"]):
            if (t, T) in ff.index:
                why.append(f"new dd_old {float(ff.loc[(t, T), 'dd_old']):.3f} < 50 (old {ddo:.3f})")
            else:
                why.append("not in new panel")
        res["only_old_reasons"] = pd.Series([w.split(" (")[0].split(" dd_old")[0] for w in why]).value_counts().to_dict()
        lo = lo.assign(why=why)
    if len(ro):
        res["only_new_dd_old_range"] = [float(ro["dd_old"].min()), float(ro["dd_old"].max())]
    cmp_ = {}
    pairs = [("close_T_x", "close_T_y", 1e-9), ("turnover20_x", "turnover20_y", 1e-9), ("drawdown_pct", "dd_old", 1e-9),
             ("_val_atr_risk", "atr_pct_close", None), ("_score_atr_risk", "atr_score_close", 1e-9), ("_score_drawdown", "dd_score_old", 1e-9),
             ("pos_x", "pos_y", 0)]
    pairs += [(f"_score_{k}", f"s_{k}", 1e-9) for k in PL.FUND4 + ["accruals", "share_issuance"]]
    pairs += [("_val_altman_z", "v_altman_z", 1e-9), ("_val_piotroski", "v_piotroski", 1e-9)]
    for a, b, tol in pairs:
        x, y = both[a].to_numpy(float), both[b].to_numpy(float)
        if tol is None:                                   # 기존 값은 소수 둘째 자리로 반올림돼 있다
            y = np.round(y, 2)
            tol = 1e-9
        na, nb = np.isnan(x), np.isnan(y)
        rel = np.abs(x - y) / np.maximum(1e-12, np.abs(x))
        same = (na & nb) | (~na & ~nb & ((np.abs(x - y) <= tol) | (rel <= 1e-9)))
        cmp_[a.replace("_x", "")] = {"same": int(same.sum()), "diff": int((~same).sum()),
                                     "max_abs_diff": float(np.nanmax(np.abs(x - y))) if (~na & ~nb).any() else 0.0}
    res["columns"] = cmp_
    # 기존 두 순위의 L
    w = D.l_weights()
    S = both[[f"_score_{k}" for k in D.L_KEYS]].to_numpy(float)
    L_study_old = WL.composite(S, w)
    d = np.abs(L_study_old - both["L_study"].to_numpy(float))
    res["L_study_same"] = int((d < 1e-9).sum() + (np.isnan(L_study_old) & both["L_study"].isna().to_numpy()).sum())
    res["L_study_max_abs_diff"] = float(np.nanmax(d)) if np.isfinite(d).any() else 0.0
    diff_rows = pd.concat([lo.assign(side="only_old")[["ticker", "date", "side", "why", "drawdown_pct"]] if len(lo) else pd.DataFrame(),
                           ro.assign(side="only_new", why="dd_old>=50 in new, absent in old")[["ticker", "date", "side", "why", "dd_old"]] if len(ro) else pd.DataFrame()],
                          ignore_index=True)
    diff_rows.insert(0, "line", line)
    return res, diff_rows


def check_cut(data, cut: str) -> dict:
    tag = "_cut" + cut.replace("-", "")
    fp = data / "us_panel" / f"feat_me{tag}.parquet"
    if not fp.exists():
        return {"cut": cut, "status": "cut panel missing — run premise_us_panel.py --lines me --cut ... --tag " + tag}
    a = pd.read_parquet(fp)
    b = pd.read_parquet(data / "us_panel" / "feat_me.parquet")
    b = b[b["date"] <= pd.Timestamp(cut)]
    m = a.merge(b, on=["ticker", "date"], how="outer", suffixes=("_c", "_f"), indicator=True)
    both = m[m["_merge"] == "both"]
    last = a["date"].max()
    res = {"cut": cut, "dates": int(a["date"].nunique()), "rows_cut": int(len(a)), "rows_full": int(len(b)),
           "rows_only_cut": int((m["_merge"] == "left_only").sum()), "rows_only_full": int((m["_merge"] == "right_only").sum())}
    feats = ["close_T", "turnover20", "dd", "hist5_bars", "dd_old", "atr_pct_close", "atr_pct", "atr_score", "ret_1m", "ret_6m", "ret_12m", "mom_12_1",
             "vs_ma200", "hi52", "vol60", "vol250", "s_fundamental", "s_altman_z", "s_piotroski", "s_gross_profit", "L", "Lx", "fund_age_days"]
    bad = {}
    for c in feats:
        x, y = both[f"{c}_c"].to_numpy(float), both[f"{c}_f"].to_numpy(float)
        same = (np.isnan(x) & np.isnan(y)) | (np.abs(x - y) <= 1e-9 * np.maximum(1.0, np.abs(y)))
        if (~same).any():
            bad[c] = int((~same).sum())
    res["feature_columns_compared"] = len(feats)
    res["feature_columns_with_any_difference"] = bad
    e = both["eng_ok_c"].to_numpy(bool) != both["eng_ok_f"].to_numpy(bool)
    res["eng_ok_differs_total"] = int(e.sum())
    res["eng_ok_differs_before_last_signal"] = int((e & (both["date"] < last).to_numpy()).sum())
    res["last_signal_in_cut"] = str(last.date())
    return res


def check_fwd(data) -> dict:
    """이후 수익: 분기말 신호일에서 종가 기준 60·120·250봉 수익(b2b)이 기존 검증 패널의 값과 같은가(사전 등록 §7-7, 결과 계산 뒤에 돌린다)."""
    f = PL.load_feat(data, "me", with_tgt=True)[["ticker", "date", "b2b_60", "b2b_120", "b2b_250"]]
    out = {}
    for nm in ("validation_panel_US_v1", "wopt_oos_panel_US"):
        fp = PL.EXP / f"{nm}.parquet"
        if not fp.exists():
            continue
        o = pd.read_parquet(fp, columns=["ticker", "date", "fwd_60", "fwd_120", "fwd_250"])
        o["date"] = pd.to_datetime(o["date"])
        m = o.merge(f, on=["ticker", "date"], how="inner")
        r = {"old_rows": int(len(o)), "matched_rows": int(len(m)), "dates": int(m["date"].nunique())}
        for h in (60, 120, 250):
            x, y = m[f"fwd_{h}"].to_numpy(float), m[f"b2b_{h}"].to_numpy(float) * 100.0
            both = np.isfinite(x) & np.isfinite(y)
            d = np.abs(x[both] - y[both])
            r[f"h{h}"] = {"both": int(both.sum()), "same_within_1e-6": int((d < 1e-6).sum()), "max_abs_diff_pct_points": float(d.max()) if len(d) else 0.0,
                          "diff_rows": int((d >= 1e-6).sum()), "only_old": int((np.isfinite(x) & ~np.isfinite(y)).sum()),
                          "only_new": int((~np.isfinite(x) & np.isfinite(y)).sum())}
            if (d >= 1e-6).any():
                bad = m[both][d >= 1e-6]
                r[f"h{h}"]["diff_tickers"] = sorted(bad["ticker"].unique().tolist())[:20]
                r[f"h{h}"]["diff_dates"] = sorted({str(x.date()) for x in bad["date"]})[:12]
        out[nm] = r
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=None)
    ap.add_argument("--cuts", nargs="*", default=["2019-06-28", "2021-03-31", "2024-09-30"])
    ap.add_argument("--fwd", action="store_true", help="이후 수익만 기존 검증 패널과 대조해 결과 파일에 더한다(결과 변수를 만든 뒤)")
    args = ap.parse_args()
    data = PL.data_dir(args.data)
    if args.fwd:
        fp = PL.EXP / "premise_us_verify_data.json"
        out = json.loads(fp.read_text(encoding="utf-8")) if fp.exists() else {}
        out["forward_returns_vs_old_panels"] = check_fwd(data)
        fp.write_text(json.dumps(out, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
        print(json.dumps(out["forward_returns_vs_old_panels"], ensure_ascii=False, indent=1), flush=True)
        return 0
    uni = PL.load_universe(data)
    out = {"bars_vs_old_ohlc": check_bars(data)}
    diffs = []
    for line, fp in (("me", TM / "panel_US.parquet"), ("d15", D15)):
        if not fp.exists():
            continue
        r, d = check_panel(data, line, fp, uni)
        out[f"panel_{line}_vs_old"] = r
        diffs.append(d)
    if diffs:
        pd.concat(diffs, ignore_index=True).to_csv(PL.EXP / "premise_us_verify_panel_diff.csv", index=False)
    out["lookahead_cut"] = [check_cut(data, c) for c in args.cuts]
    f = PL.load_feat(data, "me")
    f["year"] = f["date"].dt.year
    g = f.groupby("year").agg(rows=("ticker", "size"), hist5_full=("hist5_bars", lambda s: float((s >= 1200).mean())),
                              hist5_trunc=("hist5_trunc", "mean"),
                              old_crashed=("dd_old", lambda s: float((s >= 50).mean())), true_crashed=("dd", lambda s: float((s >= 50).mean())))
    g["not_crashed_old_but_crashed_true"] = f.groupby("year").apply(lambda x: float(((x["dd_old"] < 50) & (x["dd"] >= 50)).mean()))
    g["crashed_old_but_not_true"] = f.groupby("year").apply(lambda x: float(((x["dd_old"] >= 50) & (x["dd"] < 50)).mean()))
    out["window_by_year_month_end"] = {int(y): {k: (round(float(v), 4) if k != "rows" else int(v)) for k, v in r.items()} for y, r in g.iterrows()}
    (PL.EXP / "premise_us_verify_data.json").write_text(json.dumps(out, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False, indent=1, default=str), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
