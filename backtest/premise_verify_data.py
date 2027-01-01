#!/usr/bin/env python3
"""premise_verify_data.py — 전제 검증(한국 1부)의 자료 점검. 수익률을 계산하지 않는다. 네트워크 없음.

  python backtest/premise_verify_data.py --data <큰 자료 폴더> [--cuts 2022-12-29 2024-03-29 2025-06-30]

A. 가격 단위: 기존 파일(prices_kr.parquet 2026-05 기준 수정종가 / 상폐 파일 / 12-22 연장분)과 새로 받은 봉의 종가 비율이
   종목 안에서 일정한가. 일정하지 않은 종목을 센다(그 사이의 수정주가 재계산).
B. 기존 패널과의 대조: 새 패널에서 기존 정의의 하락률(dd_old)이 50% 이상인 행 ↔ 기존 패널(월말·8·15·22일)의 행.
   같은 종목·같은 종가·같은 거래대금·같은 종가 ATR인가. 한쪽에만 있는 행은 까닭별로 센다.
C. 미래 참조: 시세를 어느 날짜에서 잘라 낸 뒤 같은 코드로 다시 만든 패널이, 그 날짜까지의 신호일에서 전체 패널과 같은가.
   (자른 패널은 이 스크립트가 premise_panel 의 함수를 불러 메모리에서 만든다.)

출력: exports/premise_verify_data.json · exports/premise_verify_panel_diff.csv(한쪽에만 있는 행의 까닭별 개수)
"""
from __future__ import annotations

import argparse
import json

import numpy as np
import pandas as pd

import premise_lib as PL

OLD_PANELS = {"me": PL.EXP / "exit_ohlc_cache/tmsim/panel_KR.parquet", "d08": PL.EXP / "exit_ohlc_cache/struct_in/panel_KR_d08.parquet",
              "d15": PL.EXP / "exit_ohlc_cache/struct_in/panel_KR_d15.parquet", "d22": PL.EXP / "exit_ohlc_cache/struct_in/panel_KR_d22.parquet"}


def unit_check(data) -> dict:
    new = PL.load_bars(data, columns=["ticker", "date", "close"])
    new["ticker"] = new["ticker"].astype(str)
    new = new.rename(columns={"close": "close_new"})
    out = {}
    for nm, fp, col in (("old_live(prices_kr, 2026-05 기준)", "prices_kr.parquet", "adj_close"),
                        ("old_delisted(prices_kr_delisted)", "prices_kr_delisted.parquet", "adj_close"),
                        ("ext(wopt_px_ext_kr, 2026-12-22 기준)", "wopt_px_ext_kr.parquet", "close")):
        old = pd.read_parquet(PL.EXP / fp, columns=["ticker", "date", col])
        old["date"] = pd.to_datetime(old["date"])
        m = old.merge(new, on=["ticker", "date"], how="inner")
        m = m[(m[col] > 0) & (m["close_new"] > 0)].copy()
        m["ratio"] = m["close_new"] / m[col]
        g = m.groupby("ticker")["ratio"].agg(["median", "min", "max", "size"])
        g["spread"] = g["max"] / g["min"] - 1.0
        const = g["spread"] <= 0.005
        one = (g["median"] - 1.0).abs() <= 0.005
        # 일정하지 않은 종목: 비율이 바뀌는 날이 몇 번인가(수정주가 재계산 횟수의 어림)
        bad = g.index[~const]
        steps = []
        for t in bad[:400]:
            r = m.loc[m["ticker"] == t].sort_values("date")["ratio"].to_numpy()
            steps.append(int((np.abs(r[1:] / r[:-1] - 1.0) > 0.005).sum()))
        out[nm] = {"tickers_old": int(old["ticker"].nunique()), "tickers_compared": int(len(g)), "bars_compared": int(len(m)),
                   "ratio_constant_within_ticker": int(const.sum()), "of_which_ratio_1": int((const & one).sum()),
                   "constant_but_rescaled": int((const & ~one).sum()), "not_constant": int((~const).sum()),
                   "not_constant_median_steps": float(np.median(steps)) if steps else 0.0,
                   "not_constant_max_spread_median": float(g.loc[~const, "spread"].median()) if (~const).any() else 0.0,
                   "bars_within_0.5pct_of_ticker_median": float(((m["ratio"] / m["ticker"].map(g["median"]) - 1.0).abs() <= 0.005).mean())}
    return out


def panel_compare(data, uni: pd.DataFrame) -> tuple[dict, pd.DataFrame]:
    info = uni.set_index("ticker")
    allu = PL.load_universe(data).set_index("ticker")
    res, diffs = {}, []
    for line, fp in OLD_PANELS.items():
        old = pd.read_parquet(fp, columns=["ticker", "date", "close_T", "turnover20", "drawdown_pct", "_val_atr_risk", "delisted_file"])
        old["date"] = pd.to_datetime(old["date"])
        new = pd.read_parquet(data / "kr_panel" / f"feat_{line}.parquet")
        cand = new[new["dd_old"] >= 50.0]
        m = old.merge(new, on=["ticker", "date"], how="outer", indicator=True, suffixes=("_o", ""))
        both = m[m["_merge"] == "both"]
        both_c = both[both["dd_old"] >= 50.0]
        only_old = m[m["_merge"] == "left_only"]
        old_but_not_crashed_new = both[~(both["dd_old"] >= 50.0)]
        k = cand.merge(old[["ticker", "date"]], on=["ticker", "date"], how="left", indicator=True)
        only_new = k[k["_merge"] == "left_only"]
        px_ratio = both_c["close_T"] / both_c["close_T_o"]
        turn_ratio = both_c["turnover20"] / both_c["turnover20_o"]
        dd_diff = (both_c["dd_old"] - both_c["drawdown_pct"]).abs()
        atr_diff = (both_c["atr_pct_close"].round(2) - both_c["_val_atr_risk"]).abs()
        res[line] = {
            "old_rows": int(len(old)), "new_rows_dd_old_ge50": int(len(cand)), "matched": int(len(both_c)),
            "matched_share_of_old": round(len(both_c) / len(old), 4),
            "only_in_old": int(len(only_old)) + int(len(old_but_not_crashed_new)), "only_in_new": int(len(only_new)),
            "close_equal_0.5pct": float((px_ratio.sub(1).abs() <= 0.005).mean()), "close_rescaled": int((px_ratio.sub(1).abs() > 0.005).sum()),
            "turnover_equal_1pct": float((turn_ratio.sub(1).abs() <= 0.01).mean()),
            "dd_abs_diff_le_0.05pp": float((dd_diff <= 0.05).mean()), "dd_abs_diff_max": float(dd_diff.max()),
            "atr_close_equal_0.02": float((atr_diff <= 0.02).mean()), "atr_close_diff_p99": float(atr_diff.quantile(0.99)),
        }
        # 한쪽에만 있는 행의 까닭
        why = []
        for r in only_old.itertuples():
            t = r.ticker
            if t not in info.index:
                why.append("기존에만: 새 모집단의 보통주가 아님(우선주·스팩 등 또는 폐지 목록에 없음)" if t in allu.index else "기존에만: 새 목록에 없는 종목코드")
            else:
                why.append("기존에만: 새 패널의 유동성·이력 조건에 들지 않음(수정주가·거래량 차이)")
        for r in old_but_not_crashed_new.itertuples():
            why.append("기존에만: 새 시세로는 기존 정의 하락률이 50% 미만" if r.dd_old == r.dd_old else "기존에만: 기존 정의 하락률을 낼 이력이 모자람")
        for r in only_new.itertuples():
            why.append("새것에만: 기존 정의로도 폭락인데 기존 패널에 없음")
        d = pd.Series(why).value_counts().rename_axis("why").reset_index(name="rows")
        d.insert(0, "line", line)
        diffs.append(d)
        # 새것에만 있는 행을 더 나눈다: 하락률이 50% 근처인가, 가격·거래대금이 하한 근처인가
        if len(only_new):
            res[line]["only_new_dd_old_lt_51"] = int((only_new["dd_old"] < 51.0).sum())
            res[line]["only_new_turnover_lt_6e8"] = int((only_new["turnover20"] < 6e8).sum())
            res[line]["only_new_close_lt_1100"] = int((only_new["close_T"] < 1100).sum())
            res[line]["only_new_tickers"] = int(only_new["ticker"].nunique())
    return res, pd.concat(diffs, ignore_index=True)


def truncation(data, uni: pd.DataFrame, cuts: list[str]) -> dict:
    import premise_panel as PP

    qc = PP.old_q_candidates()
    out = {}
    skip = {"mcap_proxy"}
    for cut in cuts:
        allb, series = PL.load_series(data, cut=cut)
        M = PL.PMarket(series)
        rec = {}
        for line in PL.LINES:
            full = pd.read_parquet(data / "kr_panel" / f"feat_{line}.parquet")
            part = PP.build_line(line, allb, M, uni, qc, cut)
            if part.empty:
                continue
            last = part["date"].max()
            full = full[full["date"] <= pd.Timestamp(cut)]
            a = full.set_index(["ticker", "date"]).sort_index()
            b = part.set_index(["ticker", "date"]).sort_index()
            same_rows = a.index.equals(b.index)
            bad_cols = {}
            if same_rows:
                for c in a.columns:
                    if c in skip:
                        continue
                    x, y = a[c], b[c]
                    if c in ("eng_ok", "si", "ei", "atr", "atr_pct", "atr_score"):      # 마지막 신호일은 진입 봉이 아직 없다(정상)
                        keep = a.index.get_level_values("date") < last
                        x, y = x[keep], y[keep]
                    if x.dtype.kind in "fc":
                        ok = np.isclose(x.to_numpy(float), y.to_numpy(float), rtol=1e-9, atol=1e-9, equal_nan=True)
                    else:
                        ok = (x.astype(str).to_numpy() == y.astype(str).to_numpy())
                    if not ok.all():
                        bad_cols[c] = int((~ok).sum())
            rec[line] = {"dates": int(part["date"].nunique()), "rows_full": int(len(a)), "rows_cut": int(len(b)), "same_rows": bool(same_rows),
                         "columns_different": bad_cols}
        out[cut] = rec
        del allb, series, M
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=None)
    ap.add_argument("--cuts", nargs="*", default=["2022-12-29", "2024-03-29", "2025-06-30"])
    ap.add_argument("--skip", nargs="*", default=[])
    args = ap.parse_args()
    data = PL.data_dir(args.data)
    uni = PL.load_universe(data)
    uni = uni[uni["share_type"] == "common"].reset_index(drop=True)
    fp = PL.EXP / "premise_verify_data.json"
    out = json.loads(fp.read_text(encoding="utf-8")) if fp.exists() else {}
    if "units" not in args.skip:
        out["A_price_units"] = unit_check(data)
        print(json.dumps(out["A_price_units"], ensure_ascii=False, indent=1), flush=True)
    if "panel" not in args.skip:
        res, diffs = panel_compare(data, uni)
        out["B_panel_vs_existing"] = res
        diffs.to_csv(PL.EXP / "premise_verify_panel_diff.csv", index=False, encoding="utf-8")
        print(json.dumps(res, ensure_ascii=False, indent=1), flush=True)
        print(diffs.to_string(index=False), flush=True)
    if "cut" not in args.skip and args.cuts:
        out["C_truncation"] = truncation(data, uni, args.cuts)
        print(json.dumps(out["C_truncation"], ensure_ascii=False, indent=1), flush=True)
    fp.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
