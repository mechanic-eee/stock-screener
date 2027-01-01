#!/usr/bin/env python3
"""tmsim_run.py — 매매법 계좌 시뮬레이션 실행·집계(2027-01-01). 네트워크 없음, 캐시만 읽는다.

  python backtest/tmsim_run.py                    # KR + US, 무작위 시드 1,000개 (약 10분)
  python backtest/tmsim_run.py --markets KR --seeds 200
  python backtest/tmsim_run.py --checks-only      # 대조 4가지만(결과는 내지 않는다)

출력(exports/): tmsim_levels.csv · tmsim_contrasts.csv · tmsim_random.csv · tmsim_years.csv · tmsim_audit_dates.csv ·
  tmsim_equity_{KR,US}.csv · tmsim_trades_{KR,US}.csv · tmsim_checks.json · tmsim_summary.json
사전 등록: exports/trading_method_prereg_2027-01-01.md
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

import exit_data as D  # noqa: E402
import exit_sim as X  # noqa: E402
import tmsim_core as C  # noqa: E402
from screener.trading import rules as R  # noqa: E402

EXP = C.EXP
SPLIT = np.datetime64("2024-12-31")           # 앞 구간(가중치를 정할 때 쓴 기간) / 뒤 구간
CONTRASTS = ["REG_OFF", "REG_HALF", "HEAT_OFF", "MAX10", "MAX10_R06", "QTR", "NOSTOP"]


# --------------------------------------------------------------------------- 대조
def check_december(mk: str) -> dict:
    """12-29 실험의 진입 집합(분기말·상위 30·게이트 2개)을 재투자 없이 포지션 하나씩 다시 돌린다."""
    series, _ = D.load_cache(mk)
    cal = D.calendar(mk).values
    ent = pd.read_parquet(D.CACHE / "entries.parquet")
    ent = ent[(ent["market"] == mk) & (ent["sample"] == "IS") & (ent["sel"] <= 30)]
    full = ent.groupby("date")["sel"].max()
    ent = ent[ent["date"].isin(full[full >= 30].index)]
    rows, fast_bad = [], 0
    for e in ent.itertuples():
        s, cp, ei = series[e.ticker], int(e.cp), int(e.ei)
        if cp + 250 > len(cal) - 1:
            continue
        last = int(np.searchsorted(s.dates, cal[cp + 250], side="right")) - 1
        sl = slice(ei, last + 1)
        bars = [R.Bar(pd.Timestamp(d).date(), float(o), float(h), float(l), float(c)) for d, o, h, l, c in
                zip(s.dates[sl], s.open[sl], s.high[sl], s.low[sl], s.close[sl])]
        s25 = X.simulate(bars, float(e.atr), X.ExitSpec(stop_k=2.5), market=mk, ticker=e.ticker)
        h0 = X.simulate(bars, float(e.atr), X.ExitSpec(stop_k=None), market=mk, ticker=e.ticker)
        # 이 시뮬레이터의 배열 연산과 같은 답인가
        closes, stop = s.close[sl], float(s.open[ei]) - 2.5 * float(e.atr)
        hit = np.flatnonzero(closes <= stop) if stop > 0 else np.array([], dtype=int)
        trig = int(hit[0]) if len(hit) else -1
        px = float(s.open[ei + trig + 1]) if 0 <= trig < len(closes) - 1 else float(closes[-1])
        fast = px / float(s.open[ei]) - 1.0
        fast_bad += 0 if (abs(fast - s25.ret()) < 1e-12 and (trig >= 0) == (s25.trigger_i is not None)) else 1
        rows.append({"date": e.date, "trig": s25.trigger_i is not None, "s25": s25.ret(), "h0": h0.ret()})
    df = pd.DataFrame(rows)
    by = df.groupby("date").mean()
    return {"n_dates": int(df["date"].nunique()), "n_positions": int(len(df)), "stop_within_250": float(by["trig"].mean()),
            "mean_ret_stop": float(df["s25"].mean()), "mean_ret_nostop": float(df["h0"].mean()), "fast_vs_rules_mismatch": int(fast_bad)}


def check_overlap(M: C.Market) -> dict:
    """분기말 날짜에서 새 월말 패널의 순위(펀더 4신호가 있는 종목 안) 상위 15와 기존 패널의 상위 15가 겹치는 정도."""
    old = D.candidates(M.mk)
    p = pd.read_parquet(C.TM / f"panel_{M.mk}.parquet")
    p["date"] = pd.to_datetime(p["date"])
    S = p[[f"_score_{k}" for k in D.L_KEYS]].to_numpy(dtype=float)
    p["L"] = C.WL.composite(S, D.l_weights())
    p = p[p[[f"_score_{k}" for k in D.FUND4]].notna().all(axis=1) & p["L"].notna()]
    p = p.sort_values(["date", "L", "ticker"], ascending=[True, False, True])
    p["rank"] = p.groupby("date").cumcount() + 1
    out = []
    for T, g in old.groupby("date"):
        new = p[p["date"] == T]
        if new.empty:
            continue
        a, b = set(g.loc[g["rank"] <= 15, "ticker"]), set(new.loc[new["rank"] <= 15, "ticker"])
        m = g.merge(new[["ticker", "L"]], on="ticker", suffixes=("_old", "_new"))
        out.append({"date": str(pd.Timestamp(T).date()), "top15_common": len(a & b), "n_old": len(g), "n_new": len(new),
                    "L_maxdiff": float((m["L_old"] - m["L_new"]).abs().max()) if len(m) else None})
    df = pd.DataFrame(out)
    return {"n_dates": len(df), "top15_common_mean": float(df["top15_common"].mean()), "top15_common_min": int(df["top15_common"].min()),
            "dates_identical_top15": int((df["top15_common"] == 15).sum()), "L_maxdiff_median": float(df["L_maxdiff"].median()),
            "by_date": out}


# --------------------------------------------------------------------------- 집계
def sub_ann(r: np.ndarray, dates: np.ndarray, lo, hi) -> float:
    m = (dates[1:] > lo) & (dates[1:] <= hi)
    return float(r[m].sum() / (m.sum() / 252.0)) if m.sum() > 20 else float("nan")


def year_rets(eq: np.ndarray, dates: np.ndarray) -> dict:
    s = pd.Series(eq, index=pd.DatetimeIndex(dates))
    last = s.groupby(s.index.year).last()
    prev = last.shift(1)
    prev.iloc[0] = s.iloc[0]
    return {int(y): float(v) for y, v in (last / prev - 1.0).items()}


def run_market(mk: str, n_seeds: int) -> dict:
    t0 = time.time()
    M = C.Market(mk)
    d0 = M.cp[0]
    dates = M.cal[d0:]
    days = M.boot_days()
    print(f"[{mk}] 신호 월말 {len(M.dates)}개 {M.dates[0].date()} ~ {M.dates[-1].date()} · 계좌 {pd.Timestamp(dates[0]).date()} ~ "
          f"{pd.Timestamp(dates[-1]).date()} ({len(dates)}거래일) · 적재 {time.time() - t0:.0f}s", flush=True)
    checks = {"paths_stop": M.verify_paths(True), "paths_nostop": M.verify_paths(False), "overlap": check_overlap(M)}
    print(f"  경로 대조: {checks}", flush=True)

    # ---- 순위 계좌
    ranked, r_rank = {}, {}
    for cfg in C.VARIANTS:
        res = M.run(cfg, M.ranked(), detail=True)
        ranked[cfg.name] = res
        r_rank[cfg.name] = C.logret(res["equity"])
    checks["identity_max_gap"] = float(max(abs(v["identity_gap"]) for v in ranked.values()))
    checks["min_cash"] = float(min(v["min_cash"] for v in ranked.values()))
    idx_eq = M.bench[d0:] / M.bench[d0]
    r_idx = C.logret(idx_eq)

    # ---- 무작위 계좌(모든 변형, 같은 시드)
    nr = len(dates) - 1
    r_rand = {cfg.name: np.empty((n_seeds, nr), dtype=np.float32) for cfg in C.VARIANTS}
    rand_stats = []
    t1 = time.time()
    for seed in range(n_seeds):
        pk = M.random(seed)
        for cfg in C.VARIANTS:
            res = M.run(cfg, pk, detail=(cfg.name == "B0"))
            r_rand[cfg.name][seed] = C.logret(res["equity"])
            if cfg.name == "B0":
                k = res["kinds"]
                closed = sum(v for kk, v in k.items() if kk != "open")
                rand_stats.append({"n_pos": res["n_pos"], "stop_share": k.get("stop", 0) / closed if closed else np.nan,
                                   "invested": float(res["invested"].mean()), "min_cash": res["min_cash"],
                                   "gap": abs(res["identity_gap"])})
        if (seed + 1) % 200 == 0:
            print(f"  무작위 {seed + 1}/{n_seeds}  {time.time() - t1:.0f}s", flush=True)
    rs = pd.DataFrame(rand_stats)
    checks["random_identity_max_gap"] = float(rs["gap"].max()) if len(rs) else None
    checks["random_min_cash"] = float(rs["min_cash"].min()) if len(rs) else None

    # ---- 수준
    years = float((dates[-1] - dates[0]) / np.timedelta64(1, "D")) / 365.25
    levels = []

    def add_level(name: str, kind: str, eq: np.ndarray, res: dict | None = None, boot: bool = True):
        m = C.level_metrics(eq, dates)
        rec = {"market": mk, "variant": name, "kind": kind, **m}
        if boot:
            rec.update(C.boot_level(C.logret(eq), days))
        rec["front_ann_log"] = sub_ann(C.logret(eq), dates, dates[0], SPLIT)
        rec["back_ann_log"] = sub_ann(C.logret(eq), dates, SPLIT, dates[-1])
        if res is not None:
            k = res["kinds"]
            closed = sum(v for kk, v in k.items() if kk != "open")
            rec.update(n_pos=res["n_pos"], pos_per_year=res["n_pos"] / years, t2_share=res["n_t2"] / res["n_pos"] if res["n_pos"] else np.nan,
                       exit_stop=k.get("stop", 0), exit_time=k.get("time", 0), exit_delist=k.get("delist", 0), still_open=k.get("open", 0),
                       stop_share=k.get("stop", 0) / closed if closed else np.nan, hold_days=res["hold_days"], hold_sessions=res["hold_sessions"],
                       invested_mean=float(res["invested"].mean()), days_invested=float((res["invested"] > 1e-9).mean()),
                       cost_per_year=res["cost_paid"] / years)
            t = pd.DataFrame(res["trace"])
            vc = t["why"].value_counts()
            rec.update(sig_months=len(t), months_bought=int((t["bought"] > 0).sum()), end_regime=int(vc.get("regime", 0)),
                       end_heat=int(vc.get("heat", 0)), end_full=int(vc.get("full", 0)),
                       end_other=int(len(t) - vc.get("regime", 0) - vc.get("heat", 0) - vc.get("full", 0)),
                       nobuy_heat=int(((t["why"] == "heat") & (t["bought"] == 0)).sum()),
                       heat_mean_when_holding=float(t.loc[t["n_hold"] > 0, "heat"].mean()) if (t["n_hold"] > 0).any() else np.nan)
        levels.append(rec)

    for name, res in ranked.items():
        add_level(name, "ranked", res["equity"], res)
    add_level("INDEX", "index", idx_eq)

    # ---- 무작위 분포
    random_rows = []
    rand_ann, rand_mdd, rand_cagr = {}, {}, {}
    for name, A in r_rand.items():
        A64 = A.astype(np.float64)
        tot = A64.sum(axis=1)
        rand_ann[name] = tot / (nr / 252.0)
        rand_cagr[name] = np.exp(tot) ** (1.0 / years) - 1.0
        cum = np.concatenate([np.zeros((n_seeds, 1)), np.cumsum(A64, axis=1)], axis=1)
        rand_mdd[name] = 1.0 - np.exp(-(np.maximum.accumulate(cum, axis=1) - cum).max(axis=1))
        b_cagr, b_mdd = levels[[x["variant"] for x in levels].index(name)]["cagr"], levels[[x["variant"] for x in levels].index(name)]["mdd"]
        random_rows.append({"market": mk, "variant": name, "n_seeds": n_seeds,
                            **{f"cagr_p{q:02d}": float(np.quantile(rand_cagr[name], q / 100)) for q in (5, 25, 50, 75, 95)},
                            "cagr_mean": float(rand_cagr[name].mean()),
                            **{f"mdd_p{q:02d}": float(np.quantile(rand_mdd[name], q / 100)) for q in (5, 50, 95)},
                            "ranked_cagr": b_cagr, "ranked_pctile": float((rand_cagr[name] < b_cagr).mean()),
                            "ranked_mdd": b_mdd, "ranked_mdd_pctile": float((rand_mdd[name] < b_mdd).mean())})
    rmean = {name: A.astype(np.float64).mean(axis=0) for name, A in r_rand.items()}
    add_level("RANDOM_MEAN", "random_mean", np.exp(np.concatenate([[0.0], np.cumsum(rmean["B0"])])))
    if len(rs):
        random_rows[0].update(rand_n_pos_mean=float(rs["n_pos"].mean()), rand_stop_share_mean=float(rs["stop_share"].mean()),
                              rand_invested_mean=float(rs["invested"].mean()))

    # ---- 대비
    contrasts = []

    def add_contrast(label: str, ra: np.ndarray, rb: np.ndarray, vname: str | None = None, base: str = "B0"):
        rec = {"market": mk, "contrast": label, **C.boot_contrast(ra, rb, days)}
        d = ra - rb
        rec["front_d_ret"] = sub_ann(d, dates, dates[0], SPLIT)
        rec["back_d_ret"] = sub_ann(d, dates, SPLIT, dates[-1])
        yrs = pd.Series(d, index=pd.DatetimeIndex(dates[1:])).groupby(lambda x: x.year).sum()
        rec["years_pos"], rec["years_n"] = int((yrs > 0).sum()), int(len(yrs))
        if vname is not None:
            dd = rand_ann[vname] - rand_ann[base]
            rec.update(rand_d_ret_mean=float(dd.mean()), rand_share_pos=float((dd > 0).mean()), rand_d_ret_p05=float(np.quantile(dd, 0.05)),
                       rand_d_ret_p95=float(np.quantile(dd, 0.95)), rand_d_mdd_mean=float((rand_mdd[vname] - rand_mdd[base]).mean()),
                       rand_share_mdd_deeper=float((rand_mdd[vname] > rand_mdd[base]).mean()))
            rb_mean = C.boot_contrast(rmean[vname], rmean[base], days)
            rec.update(randmean_d_ret=rb_mean["d_ret"], randmean_d_ret_lo=rb_mean["d_ret_lo"], randmean_d_ret_hi=rb_mean["d_ret_hi"])
        contrasts.append(rec)

    for v in CONTRASTS:
        add_contrast(f"{v} − B0", r_rank[v], r_rank["B0"], v)
    add_contrast("B0 − INDEX", r_rank["B0"], r_idx)
    add_contrast("B0 − RANDOM_MEAN", r_rank["B0"], rmean["B0"])
    add_contrast("NOSTOP − RANDOM_MEAN(NOSTOP)", r_rank["NOSTOP"], rmean["NOSTOP"])
    add_contrast("RANDOM_MEAN − INDEX", rmean["B0"], r_idx)

    # ---- 연도별
    yrows = []
    for name in ["B0", "REG_OFF", "REG_HALF", "NOSTOP", "QTR"]:
        for y, v in year_rets(ranked[name]["equity"], dates).items():
            yrows.append({"market": mk, "variant": name, "year": y, "ret": v})
    for y, v in year_rets(idx_eq, dates).items():
        yrows.append({"market": mk, "variant": "INDEX", "year": y, "ret": v})
    for y, v in year_rets(np.exp(np.concatenate([[0.0], np.cumsum(rmean["B0"])])), dates).items():
        yrows.append({"market": mk, "variant": "RANDOM_MEAN", "year": y, "ret": v})

    # ---- 곡선·거래 내역
    cumB0 = np.exp(np.concatenate([np.zeros((n_seeds, 1)), np.cumsum(r_rand["B0"].astype(np.float64), axis=1)], axis=1))
    eqdf = pd.DataFrame({"date": pd.DatetimeIndex(dates).strftime("%Y-%m-%d"), "INDEX": idx_eq,
                         **{n: ranked[n]["equity"] for n in ranked},
                         "RAND_p05": np.quantile(cumB0, 0.05, axis=0), "RAND_p50": np.quantile(cumB0, 0.50, axis=0),
                         "RAND_p95": np.quantile(cumB0, 0.95, axis=0),
                         "B0_invested": ranked["B0"]["invested"], "regime_above": M.regime[d0:].astype(int)})
    eqdf.round(5).to_csv(EXP / f"tmsim_equity_{mk}.csv", index=False)
    tr = pd.DataFrame(ranked["B0"]["trades"])
    tr.round(5).to_csv(EXP / f"tmsim_trades_{mk}.csv", index=False)
    pd.DataFrame(ranked["B0"]["trace"]).round(3).to_csv(EXP / f"tmsim_signals_{mk}.csv", index=False)
    # 레짐이 막은 달에 들어갔다면(REG_OFF 계좌의 거래를 신호 달의 레짐으로 나눈다 — 설명용)
    above = {str(pd.Timestamp(d).date()): bool(a) for d, a in zip(M.audit["date"], M.audit["regime_above"])}
    ro = pd.DataFrame(ranked["REG_OFF"]["trades"])
    ro["above"] = ro["signal"].map(above)
    ro["stopped"] = ro["kind"] == "stop"
    reg = {("above" if a else "below"): {"n": int(len(g)), "stop_share": float(g.loc[g["kind"] != "open", "stopped"].mean()),
                                         "mean_ret": float(g["ret"].mean()), "median_ret": float(g["ret"].median())}
           for a, g in ro.groupby("above")}
    reg["months_below"] = int((~M.audit["regime_above"]).sum())
    reg["months_total"] = int(len(M.audit))
    print(f"[{mk}] 끝 {time.time() - t0:.0f}s", flush=True)
    return {"levels": levels, "contrasts": contrasts, "random": random_rows, "years": yrows, "checks": checks,
            "audit": M.audit, "trades": tr, "n_months": len(M.dates), "regime_split": reg}


def verdicts(levels: pd.DataFrame, con: pd.DataFrame) -> dict:
    """사전 등록 §6의 다섯 조건을 변형마다 기계적으로 판정한다."""
    out = {}
    kr = con[con["market"] == "KR"].set_index("contrast")
    us = con[con["market"] == "US"].set_index("contrast") if (con["market"] == "US").any() else None
    for v in CONTRASTS:
        key = f"{v} − B0"
        if key not in kr.index:
            continue
        k = kr.loc[key]
        u = us.loc[key] if us is not None and key in us.index else None

        def five(sign: float) -> dict:
            c1 = bool(sign * k["d_ret"] > 0 and (k["d_ret_lo"] > 0 if sign > 0 else k["d_ret_hi"] < 0))
            c2 = bool(sign * k["d_mdd"] <= 0.03)
            c3 = bool(sign * k["front_d_ret"] > 0 and sign * k["back_d_ret"] > 0)
            share = k["rand_share_pos"] if sign > 0 else 1 - k["rand_share_pos"]
            c4 = bool(sign * k["rand_d_ret_mean"] > 0 and share >= 0.75)
            c5 = bool(u is not None and sign * u["d_ret"] > 0)
            return {"c1_kr_ci": c1, "c2_kr_mdd": c2, "c3_kr_halves": c3, "c4_kr_random": c4, "c5_us_sign": c5,
                    "all": bool(c1 and c2 and c3 and c4 and c5)}

        change, keep = five(+1.0), five(-1.0)
        defensive = v in ("REG_OFF", "HEAT_OFF", "NOSTOP")
        keep_def = bool(defensive and k["d_mdd"] >= 0.05 and k["d_mdd_lo"] > 0 and k["rand_d_mdd_mean"] > 0
                        and (u is not None and u["d_mdd"] > 0) and k["d_ret_lo"] <= 0 <= k["d_ret_hi"])
        verdict = "바꾸자" if change["all"] else ("지금 규칙이 낫다" if (keep["all"] or keep_def) else "못 가렸다")
        out[v] = {"verdict": verdict, "change": change, "keep": keep, "keep_defensive": keep_def}
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--markets", nargs="+", default=["KR", "US"])
    ap.add_argument("--seeds", type=int, default=1000)
    ap.add_argument("--checks-only", action="store_true")
    args = ap.parse_args()

    checks = {}
    for mk in args.markets:
        checks[mk] = {"december": check_december(mk)}
        print(f"[{mk}] 12-29 재현: {checks[mk]['december']}", flush=True)
    if args.checks_only:
        for mk in args.markets:
            M = C.Market(mk)
            checks[mk]["overlap"] = check_overlap(M)
            checks[mk]["paths_stop"], checks[mk]["paths_nostop"] = M.verify_paths(True), M.verify_paths(False)
            print(f"[{mk}] 겹침: { {k: v for k, v in checks[mk]['overlap'].items() if k != 'by_date'} } · 경로 {checks[mk]['paths_stop']} {checks[mk]['paths_nostop']}", flush=True)
        (EXP / "tmsim_checks.json").write_text(json.dumps(checks, ensure_ascii=False, indent=1), encoding="utf-8")
        return 0

    res = {mk: run_market(mk, args.seeds) for mk in args.markets}
    for mk in args.markets:
        checks[mk].update(res[mk]["checks"])
    (EXP / "tmsim_checks.json").write_text(json.dumps(checks, ensure_ascii=False, indent=1), encoding="utf-8")

    levels = pd.DataFrame([r for mk in args.markets for r in res[mk]["levels"]])
    con = pd.DataFrame([r for mk in args.markets for r in res[mk]["contrasts"]])
    rnd = pd.DataFrame([r for mk in args.markets for r in res[mk]["random"]])
    yrs = pd.DataFrame([r for mk in args.markets for r in res[mk]["years"]])
    aud = pd.concat([res[mk]["audit"] for mk in args.markets], ignore_index=True)
    levels.round(5).to_csv(EXP / "tmsim_levels.csv", index=False)
    con.round(5).to_csv(EXP / "tmsim_contrasts.csv", index=False)
    rnd.round(5).to_csv(EXP / "tmsim_random.csv", index=False)
    yrs.round(5).to_csv(EXP / "tmsim_years.csv", index=False)
    aud.to_csv(EXP / "tmsim_audit_dates.csv", index=False)
    v = verdicts(levels, con)
    summary = {"generated": "2027-01-01", "prereg": "exports/trading_method_prereg_2027-01-01.md", "seeds": args.seeds,
               "bootstrap": {"B": C.BOOT_B, "block_months": C.BOOT_BLOCK, "seed": C.BOOT_SEED},
               "verdicts": v, "checks": {mk: {k: x for k, x in checks[mk].items() if k != "overlap"} for mk in args.markets},
               "regime_split": {mk: res[mk]["regime_split"] for mk in args.markets},
               "levels": json.loads(levels.round(5).to_json(orient="records")),
               "contrasts": json.loads(con.round(5).to_json(orient="records")),
               "random": json.loads(rnd.round(5).to_json(orient="records"))}
    (EXP / "tmsim_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    pd.set_option("display.width", 250)
    pd.set_option("display.max_columns", 40)
    print(levels[["market", "variant", "cagr", "vol", "mdd", "n_pos", "stop_share", "invested_mean"]].round(3).to_string())
    print(con[["market", "contrast", "d_ret", "d_ret_lo", "d_ret_hi", "mde", "d_mdd", "d_mdd_lo", "d_mdd_hi", "front_d_ret", "back_d_ret",
               "rand_d_ret_mean", "rand_share_pos"]].round(3).to_string())
    print(json.dumps({k: x["verdict"] for k, x in v.items()}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
