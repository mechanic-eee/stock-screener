#!/usr/bin/env python3
"""premise_p2_diag.py — 전제 검증(한국 2부)의 **사후 점검**(사전 등록에 없던 것 — 보고서에 그렇게 적는다). 네트워크 없음.

  python backtest/premise_p2_diag.py --data <큰 자료 폴더> [--seeds 1000]

순위 계좌는 줄마다 하나뿐이고 한 해에 예닐곱 종목을 산다. 그 성적이 몇 종목에 달려 있는지, 순위의 힘인지 운인지를 본다.
  1. 거래 목록: 순위 계좌(U50_L·U30·U10·NC·UALL_Lx)가 산 종목, 손익(R), 이익이 몇 거래에 몰려 있는가.
  2. 가장 많이 번 종목 1개·3개를 목록에서 지우고 다시 돌리면(그 자리는 다음 순위가 채운다) 연 수익이 얼마가 되는가.
  3. 시세 점검: 크게 이긴 거래의 보유 기간에 하루 등락이 가격제한폭(±30%)을 넘는 봉이 있는가(수정주가 오류의 흔적).
  4. 포지션 단위: 신호일마다 순위 상위 15(게이트 통과)의 평균 R과 풀 평균 R의 차이 — 계좌 한도·경로와 무관한 비교.
     평균, 중앙값, 10R에서 자른 평균, 앞선 달의 비율.
  5. 끈질긴 무작위: 종목마다 고정된 난수 순위로 뽑아 순위 목록처럼 달마다 같은 종목이 남는 무작위 계좌. 그 안에서의 자리.

출력: exports/premise_p2_trades.csv · premise_p2_diag.json · premise_p2_diag_positions.csv
"""
from __future__ import annotations

import argparse
import json
import time

import numpy as np
import pandas as pd

import premise_lib as PL
import premise_part2 as P2
from premise_lib import AL

ACCTS = ["U50_L", "U30", "U10", "NC", "UALL_Lx"]
STICKY_SALT = 999_983
LIMIT = 0.305


def run_detail(M: PL.PMarket, top: list[list]) -> tuple[np.ndarray, pd.DataFrame]:
    r = M.run_x(AL.B0, PL.list_picks(top), detail=True)
    return np.diff(np.log(r["equity"])), pd.DataFrame(r["trades"])


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=None)
    ap.add_argument("--fund-tag", default="p2")
    ap.add_argument("--seeds", type=int, default=1000)
    args = ap.parse_args()
    data = PL.data_dir(args.data)
    t0 = time.time()
    names = PL.load_universe(data).set_index("ticker")["name"].to_dict()
    _a, series = PL.load_series(data)
    del _a
    M = PL.PMarket(series)
    out: dict = {}
    trades_all, pos_rows = [], []
    for line in PL.LINES:
        f = PL.load_feat(data, line, with_fund=True, with_tgt=True, fund_name=f"fund_{args.fund_tag}.parquet").reset_index(drop=True)
        M.set_line(line)
        nk = len(M.dates)
        dd = f["dd"].to_numpy()
        f4 = f["f_fund4"].to_numpy()
        ok = f["gate"].to_numpy() & f4 & ~f["f_distress"].to_numpy()
        rec_line = {}
        for name in ACCTS:
            u, sc = P2.RANKED[name]
            um = PL.universe_mask(dd, u)
            top = P2.ranked_study(f, um & f4, ok, sc, nk)
            rr, tr = run_detail(M, top)
            tr["account"], tr["line"] = name, line
            tr["name"] = tr["ticker"].map(names)
            trades_all.append(tr)
            by_t = tr.groupby("ticker")["pnl"].sum().sort_values(ascending=False)
            tot = float(tr["pnl"].sum())
            gain = float(tr.loc[tr["pnl"] > 0, "pnl"].sum())
            rec = {"ann": AL.ann(rr, M.spy), "cagr": float(np.expm1(AL.ann(rr, M.spy))), "trades": int(len(tr)), "tickers": int(tr["ticker"].nunique()),
                   "win_share": float((tr["pnl"] > 0).mean()), "mean_R": float(tr["r_mult"].mean()), "median_R": float(tr["r_mult"].median()),
                   "max_R": float(tr["r_mult"].max()), "pnl_total": tot, "top1_ticker_pnl": float(by_t.iloc[0]), "top3_tickers_pnl": float(by_t.iloc[:3].sum()),
                   "top1_share_of_gains": float(by_t.iloc[0] / gain) if gain > 0 else np.nan,
                   "top3_share_of_gains": float(by_t.iloc[:3].sum() / gain) if gain > 0 else np.nan,
                   "distinct_in_lists": int(len({c.ticker for t in top for c in t})),
                   "list_overlap_next": float(np.mean([len({c.ticker for c in top[k]} & {c.ticker for c in top[k + 1]}) / max(1, len(top[k]))
                                                       for k in range(nk - 1) if top[k]]))}
            # 2. 가장 많이 번 종목을 지우고 다시
            for nban in (1, 3, 5):
                ban = set(by_t.index[:nban])
                top2 = [[c for c in t if c.ticker not in ban] for t in top]
                r2, _ = run_detail(M, top2)
                rec[f"cagr_without_top{nban}"] = float(np.expm1(AL.ann(r2, M.spy)))
            # 3. 시세 점검: 5R 넘게 이긴 거래의 보유 기간
            big = tr[tr["r_mult"] > 5]
            viol = 0
            for x in big.itertuples():
                s = series[x.ticker]
                i0 = int(np.searchsorted(s.dates, np.datetime64(x.entry_date)))
                i1 = int(np.searchsorted(s.dates, np.datetime64(x.exit_date)))
                c = s.close[max(i0 - 1, 0):i1 + 1]
                dr = c[1:] / c[:-1] - 1.0
                viol += int((np.abs(dr) > LIMIT).sum())
            rec["big_wins"] = int(len(big))
            rec["big_win_bars_beyond_price_limit"] = viol
            rec_line[name] = rec
        # 4. 포지션 단위: 상위 15 대 풀(창이 끝난 신호일)
        comp = (f["p_complete"] == 1.0).to_numpy()
        for name in ACCTS:
            u, sc = P2.RANKED[name]
            um = PL.universe_mask(dd, u)
            top = P2.ranked_study(f, um & f4, ok, sc, nk)
            pool = f[ok & um & comp]
            tset = {(k, c.ticker) for k, t in enumerate(top) for c in t}
            in_top = np.array([(int(k), t) in tset for k, t in zip(pool["k"], pool["ticker"])])
            for k, g in pool.groupby("k"):
                it = in_top[pool.index.get_indexer(g.index)]
                if it.sum() < 5:
                    continue
                a, b = g.loc[it, "op_R"].to_numpy(float), g["op_R"].to_numpy(float)
                h_a, h_b = g.loc[it, "hold_R"].to_numpy(float), g["hold_R"].to_numpy(float)
                pos_rows.append({"line": line, "account": name, "date": g["date"].iloc[0], "n_top": int(it.sum()), "n_pool": len(g),
                                 "top_mean": float(a.mean()), "pool_mean": float(b.mean()), "top_median": float(np.median(a)), "pool_median": float(np.median(b)),
                                 "top_cap10": float(np.minimum(a, 10).mean()), "pool_cap10": float(np.minimum(b, 10).mean()),
                                 "top_hold": float(h_a.mean()), "pool_hold": float(h_b.mean()),
                                 "top_stop": float(g.loc[it, "p_stop_2.5"].mean()), "pool_stop": float(g["p_stop_2.5"].mean()),
                                 "top_win": float((a > 0).mean()), "pool_win": float((b > 0).mean())})
        # 5. 끈질긴 무작위(NC, UALL, U50)
        ticks = sorted(series.keys())
        for name in ("NC", "UALL_Lx", "U50_L", "U10"):
            u, sc = P2.RANKED[name]
            um = PL.universe_mask(dd, u)
            top = P2.ranked_study(f, um & f4, ok, sc, nk)
            pools = PL.pools_by_date(f, ok & um, nk)
            rr, _ = run_detail(M, top)
            ann_r = AL.ann(rr, M.spy)
            anns = np.empty(args.seeds)
            for s in range(args.seeds):
                perm = np.random.default_rng([s, STICKY_SALT]).permutation(len(ticks))
                score = dict(zip(ticks, perm.tolist()))
                lists = [sorted(pools[k], key=lambda c: score[c.ticker])[:len(top[k])] if top[k] else [] for k in range(nk)]
                e = M.run_x(AL.B0, PL.list_picks(lists))["equity"]
                anns[s] = np.log(e[-1]) / M.years
            rec_line[name].update(sticky_mean=float(anns.mean()), sticky_med=float(np.median(anns)), sticky_p05=float(np.quantile(anns, 0.05)),
                                  sticky_p95=float(np.quantile(anns, 0.95)), sticky_p99=float(np.quantile(anns, 0.99)),
                                  sticky_place=float((anns < ann_r).mean()))
        out[line] = rec_line
        M._paths.clear()
        print(f"[{line}] " + " · ".join(f"{n}: {out[line][n]['cagr'] * 100:+.1f}% → 상위1 제외 {out[line][n]['cagr_without_top1'] * 100:+.1f}% / 상위3 제외 {out[line][n]['cagr_without_top3'] * 100:+.1f}%"
                                         for n in ACCTS) + f" · {time.time() - t0:.0f}s", flush=True)
    T = pd.concat(trades_all, ignore_index=True)
    cols = ["account", "line", "signal", "ticker", "name", "rank", "L", "atr_pct", "entry_date", "exit_date", "kind", "entry", "exit", "ret", "r_mult", "pnl",
            "weight1", "weight2", "t2"]
    T[cols].round(6).to_csv(PL.EXP / "premise_p2_trades.csv", index=False, encoding="utf-8")
    P = pd.DataFrame(pos_rows)
    P["month"] = PL.month_key(P["date"])
    P["front"] = P["date"] <= pd.Timestamp("2024-12-31")
    prow = []
    for name in ACCTS:
        for per, m in (("전체", np.ones(len(P), dtype=bool)), ("앞", P["front"].to_numpy()), ("뒤", ~P["front"].to_numpy())):
            x = P[(P["account"] == name) & m]
            g = x.groupby("month")[["top_mean", "pool_mean", "top_median", "pool_median", "top_cap10", "pool_cap10", "top_hold", "pool_hold",
                                    "top_stop", "pool_stop", "top_win", "pool_win"]].mean().sort_index()
            rec = {"account": name, "period": per, "months": int(len(g)), "top_mean": float(g["top_mean"].mean()), "pool_mean": float(g["pool_mean"].mean())}
            for key, a, b in (("d_mean", "top_mean", "pool_mean"), ("d_median", "top_median", "pool_median"), ("d_cap10", "top_cap10", "pool_cap10"),
                              ("d_hold", "top_hold", "pool_hold"), ("d_stop", "top_stop", "pool_stop"), ("d_win", "top_win", "pool_win")):
                d = (g[a] - g[b]).to_numpy(dtype=float)
                bm = AL.boot_mean(d)
                rec.update({key: bm["mean"], f"{key}_lo": bm["lo"], f"{key}_hi": bm["hi"], f"{key}_pos": float((d > 0).mean())})
            prow.append(rec)
    pd.DataFrame(prow).round(5).to_csv(PL.EXP / "premise_p2_diag_positions.csv", index=False)
    (PL.EXP / "premise_p2_diag.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    pd.set_option("display.width", 250)
    print(pd.DataFrame(prow)[["account", "period", "months", "top_mean", "pool_mean", "d_mean", "d_mean_lo", "d_mean_hi", "d_mean_pos", "d_median", "d_cap10",
                              "d_cap10_lo", "d_cap10_hi", "d_stop", "d_win"]].round(3).to_string(index=False))
    for line in PL.LINES:
        for n in ("NC", "UALL_Lx", "U10", "U50_L"):
            r = out[line][n]
            print(line, n, {k: (round(v, 3) if isinstance(v, float) else v) for k, v in r.items() if k in (
                "cagr", "trades", "tickers", "win_share", "mean_R", "median_R", "max_R", "top1_share_of_gains", "top3_share_of_gains", "cagr_without_top1",
                "cagr_without_top3", "cagr_without_top5", "big_wins", "big_win_bars_beyond_price_limit", "sticky_mean", "sticky_p95", "sticky_p99",
                "sticky_place", "distinct_in_lists", "list_overlap_next")})
    top_tr = T[T["account"].isin(["NC", "UALL_Lx"])].sort_values("pnl", ascending=False).head(25)
    print(top_tr[["account", "line", "ticker", "name", "signal", "entry_date", "exit_date", "kind", "ret", "r_mult", "pnl"]].round(3).to_string(index=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
