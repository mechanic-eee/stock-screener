#!/usr/bin/env python3
"""premise_p2_verify.py — 전제 검증(한국 2부)의 자료 점검. **수익을 계산하지 않는다.** 네트워크 없음.

  python backtest/premise_p2_verify.py --data <큰 자료 폴더> --new-cache <새 재무 캐시 폴더>

A. 폭락주 부분집합에서 새 패널의 재무 신호와 L이 기존 패널의 것과 같은가(둘 다 있는 행).
   · 재무 네 신호의 점수, Altman·Piotroski 원값
   · L: 기존 패널의 L(운영 ATR 점수) 대 새 패널에서 **기존 정의의 하락률**로 만든 L. 그리고 주 정의(실제 5년)의 L과는 얼마나 다른가.
   · 기존 패널에 재무가 없던 행 가운데 새 캐시로 채워진 행의 수.
B. 재무가 붙은 비율: 모집단 × 신호 연도(풀 기준, 네 신호가 다 있는 종목의 비율과 종목 수).
C. "자료 없음"으로 답이 온 (회사, 연도)는 어떤 것들인가: 연도, 상장 전·폐지 무렵·그 밖, 그 밖의 종목 이름 몇 개.

출력: exports/premise_p2_verify.json · premise_p2_coverage.csv · premise_p2_nodata.csv
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

import numpy as np
import pandas as pd

import premise_lib as PL
from premise_lib import C, D

OLD_PANELS = {"me": PL.EXP / "exit_ohlc_cache/tmsim/panel_KR.parquet", "d08": PL.EXP / "exit_ohlc_cache/struct_in/panel_KR_d08.parquet",
              "d15": PL.EXP / "exit_ohlc_cache/struct_in/panel_KR_d15.parquet", "d22": PL.EXP / "exit_ohlc_cache/struct_in/panel_KR_d22.parquet"}
FUND4 = PL.FUND4


def reproduce(data: Path, fund_name: str) -> dict:
    from screener import scoring

    w = D.l_weights()
    out = {}
    for line, fp in OLD_PANELS.items():
        old = pd.read_parquet(fp)
        old["date"] = pd.to_datetime(old["date"])
        old["o_fund4"] = old[[f"_score_{k}" for k in FUND4]].notna().all(axis=1)
        new = PL.load_feat(data, line, with_fund=True, fund_name=fund_name)
        m = old.merge(new, on=["ticker", "date"], how="inner", suffixes=("_o", ""))
        both = m[m["o_fund4"] & m["f_fund4"]]
        rec = {"old_rows": int(len(old)), "matched_rows": int(len(m)), "old_fund4": int(m["o_fund4"].sum()), "new_fund4": int(m["f_fund4"].sum()),
               "both_fund4": int(len(both)), "old_has_new_lacks": int((m["o_fund4"] & ~m["f_fund4"]).sum()),
               "old_lacks_new_has": int((~m["o_fund4"] & m["f_fund4"]).sum())}
        for k in FUND4:
            d = (both[f"_score_{k}"] - both[f"f_s_{k}"]).abs()
            rec[f"score_{k}_equal_1e-9"] = float((d <= 1e-9).mean())
            rec[f"score_{k}_max_abs_diff"] = float(d.max())
        rec["altman_equal"] = float(((both["_val_altman_z"] - both["f_v_altman_z"]).abs() <= 1e-9).mean())
        rec["piotroski_equal"] = float(((both["_val_piotroski"] - both["f_v_piotroski"]).abs() <= 1e-9).mean())
        # L: 기존 패널(기존 하락률 점수, 새 ATR 점수 — 운영 ATR 은 §1부 검증에서 99.9% 같았다) 대 새 패널
        S_old = np.column_stack([both["_score_drawdown"].to_numpy(float), both["atr_score"].to_numpy(float)]
                                + [both[f"_score_{k}"].to_numpy(float) for k in FUND4])
        L_old = C.WL.composite(S_old, w)
        dd_old_score = np.array([float(scoring.drawdown_score(x)) if np.isfinite(x) else np.nan for x in both["dd_old"]])
        S_new_olddef = np.column_stack([dd_old_score, both["atr_score"].to_numpy(float)] + [both[f"f_s_{k}"].to_numpy(float) for k in FUND4])
        L_new_olddef = C.WL.composite(S_new_olddef, w)
        ok = np.isfinite(L_old) & np.isfinite(L_new_olddef)
        d1 = np.abs(L_old - L_new_olddef)[ok]
        rec.update(L_olddef_equal_1e_6=float((d1 <= 1e-6).mean()), L_olddef_within_0_1=float((d1 <= 0.1).mean()), L_olddef_max_abs_diff=float(d1.max()),
                   L_olddef_rows=int(ok.sum()))
        d2 = np.abs(L_old - both["f_L"].to_numpy(float))
        ok2 = np.isfinite(d2)
        rec.update(L_true5y_equal_1e_6=float((d2[ok2] <= 1e-6).mean()), L_true5y_mean_abs_diff=float(d2[ok2].mean()),
                   L_true5y_p95_abs_diff=float(np.quantile(d2[ok2], 0.95)),
                   rank_corr_old_vs_true5y=PL.spearman(L_old[ok2], both["f_L"].to_numpy(float)[ok2]))
        out[line] = rec
    return out


def coverage(data: Path, fund_name: str) -> pd.DataFrame:
    rows = []
    for line in PL.LINES:
        f = PL.load_feat(data, line, with_fund=True, fund_name=fund_name)
        dd, gate = f["dd"].to_numpy(), f["gate"].to_numpy()
        per_year = pd.to_datetime(f["f_period"], errors="coerce").dt.year
        f["f_stale"] = f["Y"] - per_year
        nk = int(f["k"].max()) + 1
        ok = gate & f["f_fund4"].to_numpy() & ~f["f_distress"].to_numpy()
        for u in PL.UNIVERSES:
            um = PL.universe_mask(dd, u)
            g = f[gate & um]
            for y, x in list(g.groupby(g["date"].dt.year)) + [(0, g)]:
                n_dates = x["date"].nunique()
                rows.append({"line": line, "universe": u, "year": int(y), "gated_rows": len(x), "gated_per_date": len(x) / max(1, n_dates),
                             "fund4_share": float(x["f_fund4"].mean()), "fund4_per_date": float(x["f_fund4"].sum() / max(1, n_dates)),
                             "any_report_share": float(x["f_period"].notna().mean()),
                             "stale_share_of_fund4": float((x.loc[x["f_fund4"], "f_stale"] > 0).mean()) if x["f_fund4"].any() else np.nan,
                             "distress_share_of_fund4": float(x.loc[x["f_fund4"], "f_distress"].mean()) if x["f_fund4"].any() else np.nan,
                             "not_in_old_files_fund4_share": float(x.loc[~(x["in_old_live"] | x["in_old_delisted"]), "f_fund4"].mean())
                             if (~(x["in_old_live"] | x["in_old_delisted"])).any() else np.nan})
            n_pool = f[ok & um].groupby("k").size().reindex(range(nk), fill_value=0)
            rows.append({"line": line, "universe": u, "year": -1, "pool_mean": float(n_pool.mean()), "pool_min": int(n_pool.min()),
                         "small_dates": int((n_pool < PL.SMALL_POOL).sum()), "dates": nk})
    return pd.DataFrame(rows)


def nodata(data: Path, new_cache: Path) -> tuple[dict, pd.DataFrame]:
    cmap = json.loads((PL.ROOT / "data" / "dart_corp_map.json").read_text(encoding="utf-8"))
    inv = {}
    for t, c in cmap.items():
        inv.setdefault(c, t)
    tk = pd.read_csv(PL.EXP / "premise_tickers.csv", dtype={"ticker": str}).set_index("ticker")
    rows = []
    saved = 0
    for p in new_cache.iterdir():
        m = re.fullmatch(r"(\d{8})_(\d{4})\.json", p.name)
        if not m:
            continue
        if p.stat().st_size > 4:
            saved += 1
            continue
        corp, y = m.group(1), int(m.group(2))
        # 같은 회사 고유번호에 종목코드가 여럿이면(우선주 등) 모집단에 있는 보통주 코드를 고른다
        cands = [t for t, c in cmap.items() if c == corp and t in tk.index]
        t = cands[0] if cands else inv.get(corp)
        r = {"corp": corp, "year": y, "ticker": t}
        if t in tk.index:
            x = tk.loc[t]
            fb, lb = pd.Timestamp(x["first_bar"]), pd.Timestamp(x["last_bar"])
            r.update(name=x["name"], market=x["market"], status=x["status"], first_bar=str(fb.date()), last_bar=str(lb.date()), capped=bool(x["capped"]))
            if not x["capped"] and y < fb.year:
                r["kind"] = "상장 전 회계연도"
            elif not x["capped"] and y == fb.year:
                r["kind"] = "상장한 해의 회계연도"
            elif x["status"] == "delisted" and y >= lb.year - 1:
                r["kind"] = "상장폐지 무렵(마지막 해와 그 전 해)"
            else:
                r["kind"] = "그 밖"
        else:
            r["kind"] = "모집단 밖"
        rows.append(r)
    df = pd.DataFrame(rows)
    summ = {"saved": saved, "no_data": int(len(df)), "by_year": {int(k): int(v) for k, v in df["year"].value_counts().sort_index().items()},
            "by_kind": df["kind"].value_counts().to_dict(),
            "other_by_market": df[df["kind"] == "그 밖"]["market"].value_counts().to_dict() if (df["kind"] == "그 밖").any() else {},
            "other_companies": int(df[df["kind"] == "그 밖"]["corp"].nunique()),
            "other_examples": sorted(df[df["kind"] == "그 밖"].groupby("name")["year"].count().sort_values(ascending=False).head(25).index.tolist())}
    return summ, df


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=None)
    ap.add_argument("--new-cache", required=True)
    ap.add_argument("--fund-tag", default="p2")
    args = ap.parse_args()
    data = PL.data_dir(args.data)
    fund_name = f"fund_{args.fund_tag}.parquet"
    out = {}
    out["A_reproduce_existing_panel"] = reproduce(data, fund_name)
    print(json.dumps(out["A_reproduce_existing_panel"], ensure_ascii=False, indent=1), flush=True)
    cov = coverage(data, fund_name)
    cov.round(4).to_csv(PL.EXP / "premise_p2_coverage.csv", index=False)
    me = cov[(cov["line"] == "me")]
    pd.set_option("display.width", 220)
    print(me[me["year"] >= 0].pivot_table(index="universe", columns="year", values="fund4_share").round(3).to_string())
    print(me[me["year"] >= 0].pivot_table(index="universe", columns="year", values="fund4_per_date").round(0).to_string())
    print(cov[cov["year"] == -1][["line", "universe", "pool_mean", "pool_min", "small_dates"]].to_string(index=False))
    summ, df = nodata(data, Path(args.new_cache))
    out["C_no_data"] = summ
    df.to_csv(PL.EXP / "premise_p2_nodata.csv", index=False, encoding="utf-8")
    print(json.dumps(summ, ensure_ascii=False, indent=1), flush=True)
    f = pd.read_parquet(data / "kr_panel" / fund_name)
    f4 = f[[f"_score_{k}" for k in FUND4]].notna().all(axis=1)
    out["fund_table"] = {"ticker_years": int(len(f)), "fund4": int(f4.sum()), "tickers": int(f["ticker"].nunique()),
                         "by_year_fund4_share": {int(y): round(float(f4[g.index].mean()), 4) for y, g in f.groupby("Y")}}
    (PL.EXP / "premise_p2_verify.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
