#!/usr/bin/env python3
"""premise_us_verify_engine.py — 전제 검증(미국): 새 시세·새 패널을 넣은 엔진이 **앞선 검증의 계좌를 그대로 내는가.** 네트워크 없음.

  python backtest/premise_us_verify_engine.py --data <큰 자료 폴더> --stage old [--seeds 20]
      기존 입력(tmsim/panel_US·ohlc_US, struct_in/panel_US_d15)으로 돌린 앞선 검증의 엔진(attr_lib.AMarket)과,
      새 봉 + 새 패널에서 **기존 패널에 재무 네 신호가 있던 행만** 골라 기존 정의의 순위(L_old = 운영 ATR 순위, L_study = 종가 ATR 순위)로
      만든 후보 목록을 넣은 이 연구의 엔진(premise_us_lib.make_market)을 견준다: 후보 목록(순위 상위·풀), 운영 계좌(B0)의 일별 자산 곡선,
      무작위 계좌 몇 개. 앞선 문서의 숫자(월말·운영 ATR 순위 연 +2.2% 등)도 함께 적는다. **새 결과 변수는 계산하지 않는다**(이미 공개된 계좌의 재현).
  python backtest/premise_us_verify_engine.py --data <큰 자료 폴더> --stage second [--seeds 10]
      (사전 등록 뒤) 두 번째 구현(audit_replay.World, 운영 ATR 순위)으로 새 모집단의 순위 계좌와 무작위 계좌 일부를 다시 돌려 같은지 본다.

출력: exports/premise_us_verify_engine.json
"""
from __future__ import annotations

import argparse
import json
import shutil
import time
from pathlib import Path

import numpy as np
import pandas as pd

import premise_us_lib as PL

TMD = PL.EXP / "exit_ohlc_cache" / "tmsim"
SIN = PL.EXP / "exit_ohlc_cache" / "struct_in"
ATTR = PL.EXP / "exit_ohlc_cache" / "attr"


def prep_attr_inputs() -> None:
    """앞선 엔진(AMarket)이 찾는 자리에 준비된 입력의 사본을 둔다(전부 git 밖의 캐시 폴더)."""
    (ATTR / "mid").mkdir(parents=True, exist_ok=True)
    for src, dst in ((SIN / "us_IDX_SP500TR.parquet", ATTR / "us_IDX_SP500TR.parquet"), (SIN / "panel_US_d15.parquet", ATTR / "mid" / "panel_US_d15.parquet")):
        if src.exists() and not dst.exists():
            shutil.copyfile(src, dst)


def cand_key(lists) -> list:
    return [[(c.ticker, c.rank, c.si, c.ei, round(c.atr, 10)) for c in pl] for pl in lists]


def stage_old(data, seeds: int) -> dict:
    import attr_lib as AL

    prep_attr_inputs()
    allb, series = PL.load_series(data)
    del allb
    M = PL.make_market(series)
    out = {}
    A = None
    for day, line in (("me", "me"), (15, "d15")):
        old = pd.read_parquet(TMD / "panel_US.parquet" if day == "me" else SIN / "panel_US_d15.parquet")
        old["date"] = pd.to_datetime(old["date"])
        old["f4_old"] = old[[f"_score_{k}" for k in PL.FUND4]].notna().all(axis=1)
        f = PL.load_feat(data, line)
        f = f.merge(old[["ticker", "date", "f4_old"]], on=["ticker", "date"], how="left")
        f["f4_old"] = f["f4_old"].fillna(False).astype(bool)
        base = (f["dd_old"] >= 50.0) & f["f4_old"] & f["fund4"]
        f["gate_old"] = f["gate"] & ~f["distress"]
        for rank in ("ohlc", "study"):
            t0 = time.time()
            if A is None:
                A = AL.AMarket("US", day=day, rank=rank, load_ext=False)
            else:
                A.set_line(day, rank)
            M.set_line(line)
            score = "L_old" if rank == "ohlc" else "L_study"
            top = PL.ranked_lists(f, base.to_numpy(), score, len(M.dates), gate="gate_old")
            # 풀 = 그 조건의 행 전부에 순위를 매겨 게이트를 통과한 것(순위 번호는 앞선 엔진과 같게 붙인다)
            sub = f[base & f[score].notna()].sort_values(["k", score, "ticker"], ascending=[True, False, True]).copy()
            sub["rk"] = sub.groupby("k").cumcount() + 1
            pool = [[] for _ in M.dates]
            import tmsim_core as C
            for k, g in sub[sub["gate_old"]].groupby("k"):
                pool[int(k)] = [C.Cand(r.ticker, int(r.rk), float(getattr(r, score)), int(r.si), int(r.ei), float(r.atr), float(r.atr_pct))
                                for r in g.itertuples()]
            same_dates = [d for d in A.dates] == [d for d in M.dates]
            kt_a, kt_m = cand_key(A.top), cand_key(top)
            kp_a, kp_m = cand_key(A.pool), cand_key(pool)
            n_top_diff = sum(1 for a, b in zip(kt_a, kt_m) if a != b)
            n_pool_diff = sum(1 for a, b in zip(kp_a, kp_m) if sorted(a) != sorted(b))
            detail = []
            for k, (a, b) in enumerate(zip(kt_a, kt_m)):
                if a != b:
                    detail.append({"date": str(M.dates[k].date()), "only_old": sorted({x[0] for x in a} - {x[0] for x in b}),
                                   "only_new": sorted({x[0] for x in b} - {x[0] for x in a})})
            M.top, M.pool = top, pool
            ra = A.run_x(AL.B0, A.ranked(), detail=True)
            rm = M.run_x(AL.B0, PL.list_picks(top), detail=True)
            ea, em = ra["equity"], rm["equity"]
            la = AL.level_metrics(ea, A.ddates, A.spy)
            lm = AL.level_metrics(em, M.ddates, M.spy)
            rnd_max, t_rand = 0.0, time.time()
            ann_a, ann_m = [], []
            for s in range(seeds):
                xa = A.run_x(AL.B0, A.random(s))["equity"]
                xm = M.run_x(AL.B0, M.random(s))["equity"]
                rnd_max = max(rnd_max, float(np.abs(xa - xm).max()))
                ann_a.append(float(np.log(xa[-1]) / A.years))
                ann_m.append(float(np.log(xm[-1]) / M.years))
            t_rand = time.time() - t_rand
            key = f"{line}_{rank}"
            out[key] = {
                "dates_same": bool(same_dates), "signal_dates": len(M.dates), "dates_with_top_list_differing": n_top_diff,
                "dates_with_pool_differing": n_pool_diff, "top_diff_detail": detail[:10],
                "old_engine": {"cagr": la["cagr"], "ann_log": la["ann_log"], "mdd": la["mdd"], "n_pos": ra["n_pos"], "n_stop": ra["n_stop"],
                               "n_closed": ra["n_closed"], "invested": ra["invested_mean"]},
                "new_engine": {"cagr": lm["cagr"], "ann_log": lm["ann_log"], "mdd": lm["mdd"], "n_pos": rm["n_pos"], "n_stop": rm["n_stop"],
                               "n_closed": rm["n_closed"], "invested": rm["invested_mean"]},
                "equity_max_abs_diff": float(np.abs(ea - em).max()),
                "trades_same": [(t["ticker"], t["entry_date"], t["exit_date"], t["kind"]) for t in ra["trades"]]
                == [(t["ticker"], t["entry_date"], t["exit_date"], t["kind"]) for t in rm["trades"]],
                "random_seeds": seeds, "random_equity_max_abs_diff": rnd_max,
                "random_ann_log_mean_old_new": [float(np.mean(ann_a)), float(np.mean(ann_m))] if seeds else None,
                "seconds_per_random_account_new_engine": round(t_rand / max(1, 2 * seeds), 4), "seconds_total": round(time.time() - t0, 1),
                "spy": M.spy, "years": M.years,
            }
            print(key, json.dumps({k: v for k, v in out[key].items() if k != "top_diff_detail"}, ensure_ascii=False), flush=True)
    out["published_reference"] = {"me_ohlc": "독립 검증 §F: 연 +2.2%, 최대 낙폭 −26.4%, 포지션 87, 손절 82%, 투자 비중 32.8%",
                                  "me_study": "연 +3.3%, 최대 낙폭 −39.6%, 포지션 88, 손절 82%, 투자 비중 33.1%",
                                  "d15_ohlc": "독립 검증 §I: 연 +3.0%, 최대 낙폭 −28.9%, 손절 82%", "d15_study": "연 −2.0%, 최대 낙폭 −42.0%, 손절 87%"}
    return out


def world_panel(f: pd.DataFrame, mask: np.ndarray, use_dd: bool) -> pd.DataFrame:
    """두 번째 구현이 읽는 모양의 패널(열 이름만 바꾼다). use_dd=False 면 drawdown 점수를 비워 Lx 와 같은 합성이 되게 한다."""
    g = f[mask]
    p = pd.DataFrame({"ticker": g["ticker"].to_numpy(), "date": g["date"].to_numpy(),
                      "_score_drawdown": g["dd_score"].to_numpy(float) if use_dd else np.full(len(g), np.nan),
                      "_score_atr_risk": g["atr_score_close"].to_numpy(float), "_val_atr_risk": np.round(g["atr_pct_close"].to_numpy(float), 2),
                      "_val_altman_z": g["v_altman_z"].to_numpy(float), "_val_piotroski": g["v_piotroski"].to_numpy(float),
                      "_pass_fundamental": g["pass_fund"].to_numpy(bool)})
    for k in PL.FUND4:
        p[f"_score_{k}"] = g[f"s_{k}"].to_numpy(float)
    return p


def stage_second(data, seeds: int, lines: list[str]) -> dict:
    import attr_lib as AL
    import audit_replay as AR

    allb, series = PL.load_series(data)
    del allb
    M = PL.make_market(series)
    tmp = data / "us_panel" / "_world_tmp"
    tmp.mkdir(exist_ok=True)
    out = {}
    for line in lines:
        f = PL.load_feat(data, line)
        M.set_line(line)
        dd = f["dd"].to_numpy()
        for name, u, score, use_dd in (("U50_L", "U50", "L", True), ("NC_Lx", "NC", "Lx", False), ("UALL_Lx", "UALL", "Lx", False)):
            um = PL.universe_mask(dd, u)
            base = um & f["fund4"].to_numpy()
            top = PL.ranked_lists(f, base, score, len(M.dates), gate="gate_f")
            pool = PL.pools_by_date(f, um & f["gate_f"].to_numpy(), len(M.dates))
            tick = sorted(set(f.loc[base, "ticker"]))
            bars = pd.read_parquet(data / "us_panel" / "bars.parquet")
            bars = bars[bars["ticker"].isin(set(tick))]
            bars["ticker"] = bars["ticker"].astype(str)
            bars.to_parquet(tmp / "ohlc_US.parquet", index=False)
            del bars
            W = AR.World("US", tmp, rank_mode="study", atr_score="ohlc", panel=world_panel(f, base, use_dd))
            same_dates = [pd.Timestamp(x) for x in W.months] == list(M.dates)
            n_top = sum(1 for a, b in zip(W.top, top) if [c.ticker for c in a] != [c.ticker for c in b])
            n_pool = sum(1 for a, b in zip(W.pool, pool) if sorted(c.ticker for c in a) != sorted(c.ticker for c in b))
            rw = W.run(AR.Rules("B0"), W.ranked(), want_detail=False)
            rm = M.run_x(AL.B0, PL.list_picks(top))
            d_rank = float(np.abs(rw["equity"] - rm["equity"]).max())
            d_rand = 0.0
            n_fn = [len(x) for x in top]
            # 무작위 뽑기는 풀의 순서에 달려 있다: 두 번째 구현은 풀을 순위 순으로 두므로, 같은 순서로 맞춘 뒤 같은 난수로 뽑는다
            by_t = [{c.ticker: c for c in pl} for pl in pool]
            pool = [[by_t[k][c.ticker] for c in W.pool[k]] if n_pool == 0 else pool[k] for k in range(len(pool))]
            for s in range(seeds):
                xw = W.run(AR.Rules("B0"), W.random(s), want_detail=False)["equity"]

                def pk(k, s=s):
                    pl = pool[k]
                    m = min(n_fn[k], len(pl))
                    if not pl or m <= 0:
                        return []
                    idx = np.random.default_rng([s, k]).permutation(len(pl))[:m]
                    return [pl[i] for i in idx]
                xm = M.run_x(AL.B0, pk)["equity"]
                d_rand = max(d_rand, float(np.abs(xw - xm).max()))
            out[f"{line}_{name}"] = {"dates_same": bool(same_dates), "dates_top_differ": n_top, "dates_pool_differ": n_pool,
                                     "ranked_equity_max_abs_diff": d_rank, "random_seeds": seeds, "random_equity_max_abs_diff": d_rand,
                                     "tickers": len(tick)}
            print(line, name, json.dumps(out[f"{line}_{name}"]), flush=True)
            del W
    try:
        (tmp / "ohlc_US.parquet").unlink()
        tmp.rmdir()
    except OSError:
        pass
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=None)
    ap.add_argument("--stage", choices=["old", "second"], required=True)
    ap.add_argument("--seeds", type=int, default=20)
    ap.add_argument("--lines", nargs="+", default=["me", "d15"])
    args = ap.parse_args()
    data = PL.data_dir(args.data)
    fp = PL.EXP / "premise_us_verify_engine.json"
    res = json.loads(fp.read_text(encoding="utf-8")) if fp.exists() else {}
    if args.stage == "old":
        res["reproduce_old_accounts"] = stage_old(data, args.seeds)
    else:
        res["second_implementation"] = stage_second(data, args.seeds, args.lines)
    fp.write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
