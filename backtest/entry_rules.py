#!/usr/bin/env python3
"""entry_rules.py — 규칙 후보를 계좌 시뮬레이터(tmsim_core)에 넣어 본다. 사전 등록 §5. 네트워크 없음.

  python backtest/entry_rules.py --rules G_H5 S_H11 REF_V             # 고른 규칙만 (시드 1,000개, 규칙당 약 2분)
  python backtest/entry_rules.py --rules G_H5 --seeds 200 --markets KR

규칙의 모양(사전 등록에서 고정):
  G_<가설>  게이트형 — 풀에 조건을 하나 더 건 뒤 그 안에서 L 순위 상위 15
  S_<가설>  점수형 — L′ = 0.8·L + 0.2·P (P = 그 날짜 풀 안에서 특징의 백분위, 기대 부호 쪽이 높게), 풀 안 L′ 상위 15
  REF_V     L + 가치(V15: 이익수익률·PSR·현금흐름 수익률 점수를 .05씩, 있는 신호만 가중평균), 풀 안 상위 15
  D_T1      레짐 규칙 끔 · D_T2 breadth_ma200 이 발견 표본 중앙값 이상인 달에만 신규 진입 · D_H9 지수가 200일선 아래인 달은 quality2 순위
  B0G       대조용: 풀 안에서 L 상위 15 (운영 `B0`은 상위 15를 자른 뒤 게이트를 건다 — 거의 같은 집합이어야 한다)
계좌 설정은 전부 운영 그대로(`B0`: 레짐 켬, 히트 6%, 최대 6종목, R 1%, 손절 2.5×ATR). 바뀌는 것은 후보 목록뿐이다.

출력: exports/entry_rules_account.csv    — 규칙 × 시장 × 기간(전체·발견·보류·보류 새 출발): 연 수익·낙폭·손절 비율·투자 비중, B0·지수·무작위 대비
      exports/entry_rules_positions.csv  — 포지션 단위(계좌 한도 없이): 규칙의 상위 15 대 B0 상위 15 대 규칙 풀 평균
      exports/entry_rules_years.csv · entry_rules_verdict.json · entry_rules_equity_{KR,US}.csv
"""
from __future__ import annotations

import argparse
import json
import time

import numpy as np
import pandas as pd

import entry_lib as E
import exit_data as D

C = E.C
SPLIT = np.datetime64(E.SPLIT)
GATES = {"H1": ("px_ma200", lambda x: x > 0), "H2": ("px_ma50", lambda x: x > 0), "H3": ("ret_6m", lambda x: x > 0),
         "H5": ("days_since_low", lambda x: x > 20), "H6": ("days_since_low", lambda x: x >= 60),
         "H7": ("drawdown_pct", lambda x: x <= 60)}
SCORES = {"H4": ("mom_12_1", +1), "H11": ("atr_pct", -1), "H12": ("ret_1m", +1), "H10": ("log_turn20", None)}
V15 = {"drawdown": .10, "atr_risk": .20, "fundamental": .25, "altman_z": .18, "piotroski": .20, "gross_profit": .10,
       "earnings_yield": .05, "psr": .05, "cfo_yield": .05}


class Rule:
    """날짜 k → (사는 후보 목록, 무작위 풀). 후보는 tmsim_core.Cand."""

    def __init__(self, name: str, M: C.Market, feat: pd.DataFrame, dts: pd.DataFrame):
        self.name, self.M = name, M
        self.cfg = C.Cfg(name)
        nk = len(M.dates)
        cand = {(k, c.ticker): c for k in range(nk) for c in M.pool[k]}
        f = feat[feat["pool"]].copy()
        self.top: list[list] = [[] for _ in range(nk)]
        self.pool: list[list] = [[] for _ in range(nk)]
        kind, _, key = name.partition("_")
        if name == "B0":
            self.top, self.pool = M.top, M.pool
            return
        if name == "B0G":
            f["_s"] = f["L"]
        elif kind == "G":
            col, fn = GATES[key]
            f = f[fn(f[col]).fillna(False)]
            f["_s"] = f["L"]
        elif kind == "S":
            col, sign = SCORES[key]
            if sign is None:                    # 양측 가설: 발견 표본의 IC 부호(entry_hypo_verdict.json)
                v = json.loads((E.EXP / "entry_hypo_verdict.json").read_text(encoding="utf-8"))["verdict"][M.mk][key]
                sign = int(np.sign(v["disc_ic"]))
            pct = f.groupby("date")[col].rank(pct=True) * 100.0
            P = pct if sign > 0 else 100.0 - pct
            f["_s"] = 0.8 * f["L"] + 0.2 * P.fillna(50.0)
        elif name == "REF_V":
            cols = [f"_score_{k}" if f"_score_{k}" in f.columns else f"_opt_{k}" for k in V15]
            f["_s"] = E.WL.composite(f[cols].to_numpy(float), np.array(list(V15.values())))
        elif name == "D_T1":
            self.top, self.pool = M.top, M.pool
            self.cfg = C.Cfg(name, regime="off")
            return
        elif name == "D_T2":
            med = float(dts.loc[dts["sample"] == "disc", "breadth_ma200"].median())
            ok = set(dts.loc[dts["breadth_ma200"] >= med, "k"])
            self.top = [M.top[k] if k in ok else [] for k in range(nk)]
            self.pool = [M.pool[k] if k in ok else [] for k in range(nk)]
            return
        elif name == "D_H9":
            below = set(dts.loc[~dts["idx_above200"], "k"])
            f["_s"] = np.where(f["k"].isin(below), f["quality2"], f["L"])
            self.cfg = C.Cfg(name, regime="off")
        elif name == "X_H7_T1":                 # 탐색용 조합(사전 등록에 없음): 낙폭 60% 이하 게이트 + 레짐 규칙 끔
            col, fn = GATES["H7"]
            f = f[fn(f[col]).fillna(False)]
            f["_s"] = f["L"]
            self.cfg = C.Cfg(name, regime="off")
        else:
            raise SystemExit(f"모르는 규칙: {name}")
        f = f.sort_values(["k", "_s", "ticker"], ascending=[True, False, True])
        for k, g in f.groupby("k", sort=True):
            lst = [cand[(int(k), t)] for t in g["ticker"]]
            self.pool[int(k)] = lst
            self.top[int(k)] = lst[:C.RANK_CUT]

    def ranked(self):
        return lambda k: self.top[k]

    def random(self, seed: int):
        top, pool = self.top, self.pool

        def f(k: int):
            n = len(top[k])
            if not n:
                return []
            pl = pool[k]
            idx = np.random.default_rng([seed, k]).permutation(len(pl))[:n]
            return [pl[i] for i in idx]
        return f

    def fresh(self, picks):
        """보류 기간 새 출발: 발견 표본의 신호 날짜에는 아무것도 사지 않는다."""
        dates = self.M.dates
        return lambda k: picks(k) if dates[k] > E.SPLIT else []


# --------------------------------------------------------------------------- 집계
def seg_metrics(r: np.ndarray, dates: np.ndarray, lo, hi) -> dict:
    m = (dates[1:] > lo) & (dates[1:] <= hi)
    rr = r[m]
    if m.sum() < 20:
        return {"ann_log": np.nan, "cagr": np.nan, "mdd": np.nan, "vol": np.nan}
    yrs = m.sum() / 252.0
    cal_years = float((dates[1:][m][-1] - dates[:-1][m][0]) / np.timedelta64(1, "D")) / 365.25      # 연 수익은 계좌 시뮬레이션 문서와 같이 달력 기준
    return {"ann_log": float(rr.sum() / yrs), "cagr": float(np.exp(rr.sum()) ** (1.0 / cal_years) - 1.0), "mdd": C.mdd_from_logret(rr),
            "vol": float(rr.std(ddof=1) * np.sqrt(252.0))}


def trade_stats(res: dict, lo: pd.Timestamp, hi: pd.Timestamp) -> dict:
    tr = pd.DataFrame(res["trades"])
    if not len(tr):
        return {"n_pos": 0, "stop_share": np.nan, "mean_ret": np.nan, "median_ret": np.nan}
    s = pd.to_datetime(tr["signal"])
    g = tr[(s > lo) & (s <= hi)]
    closed = g[g["kind"] != "open"]
    return {"n_pos": int(len(g)), "stop_share": float((closed["kind"] == "stop").mean()) if len(closed) else np.nan,
            "mean_ret": float(g["ret"].mean()) if len(g) else np.nan, "median_ret": float(g["ret"].median()) if len(g) else np.nan,
            "n_open": int((g["kind"] == "open").sum())}


PERIODS = {"all": (None, None), "disc": (None, SPLIT), "hold": (SPLIT, None)}


def run_market(mk: str, names: list[str], n_seeds: int, tag: str = "") -> dict:
    t0 = time.time()
    M = C.Market(mk)
    feat = pd.read_parquet(E.OUT / f"feat_{mk}.parquet")
    tgt = pd.read_parquet(E.OUT / f"tgt_{mk}.parquet")
    dts = pd.read_parquet(E.OUT / f"dates_{mk}.parquet")
    d0 = M.cp[0]
    dates = M.cal[d0:]
    days = M.boot_days()
    first, last = dates[0] - np.timedelta64(1, "D"), dates[-1]
    bounds = {"all": (first, last), "disc": (first, SPLIT), "hold": (SPLIT, last)}
    idx_eq = M.bench[d0:] / M.bench[d0]
    r_idx = C.logret(idx_eq)
    rules = {n: Rule(n, M, feat, dts) for n in ["B0"] + [x for x in names if x != "B0"]}
    acct, years, eqcols, verdict = [], [], {"date": pd.DatetimeIndex(dates).strftime("%Y-%m-%d"), "INDEX": idx_eq}, {}
    ranked, r_rank, r_fresh, rand = {}, {}, {}, {}
    for n, R in rules.items():
        res = M.run(R.cfg, R.ranked(), detail=True)
        ranked[n], r_rank[n] = res, C.logret(res["equity"])
        r_fresh[n] = C.logret(M.run(R.cfg, R.fresh(R.ranked()))["equity"])
        eqcols[n] = res["equity"]
        A = np.empty((n_seeds, len(dates) - 1), dtype=np.float32)
        Af = np.empty((n_seeds, len(dates) - 1), dtype=np.float32)
        for seed in range(n_seeds):
            pk = R.random(seed)
            A[seed] = C.logret(M.run(R.cfg, pk)["equity"])
            Af[seed] = C.logret(M.run(R.cfg, R.fresh(pk))["equity"])
        rand[n] = (A, Af)
        print(f"  [{mk}] {n}: 계좌 + 무작위 {n_seeds}개 · {time.time() - t0:.0f}s", flush=True)

    def rand_seg(A: np.ndarray, lo, hi) -> tuple[np.ndarray, np.ndarray]:
        m = (dates[1:] > lo) & (dates[1:] <= hi)
        X = A[:, m].astype(np.float64)
        ann = X.sum(axis=1) / (m.sum() / 252.0)
        cum = np.concatenate([np.zeros((len(X), 1)), np.cumsum(X, axis=1)], axis=1)
        mdd = 1.0 - np.exp(-(np.maximum.accumulate(cum, axis=1) - cum).max(axis=1))
        return ann, mdd

    for n, R in rules.items():
        res = ranked[n]
        inv = res["invested"]
        for per, (lo, hi) in bounds.items():
            mt = seg_metrics(r_rank[n], dates, lo, hi)
            b0 = seg_metrics(r_rank["B0"], dates, lo, hi)
            ix = seg_metrics(r_idx, dates, lo, hi)
            m = (dates > lo) & (dates <= hi)
            ts = trade_stats(res, pd.Timestamp(lo), pd.Timestamp(hi))
            ann, mdd = rand_seg(rand[n][0], lo, hi)
            ann0, _ = rand_seg(rand["B0"][0], lo, hi)
            rec = {"market": mk, "rule": n, "period": per, **mt, "invested": float(inv[m].mean()), **ts,
                   "d_b0": mt["ann_log"] - b0["ann_log"], "d_mdd_b0": mt["mdd"] - b0["mdd"], "idx_ann_log": ix["ann_log"],
                   "d_idx": mt["ann_log"] - ix["ann_log"], "idx_mdd": ix["mdd"],
                   "rand_p05": float(np.quantile(ann, .05)), "rand_p50": float(np.quantile(ann, .5)), "rand_p95": float(np.quantile(ann, .95)),
                   "rand_mean": float(ann.mean()), "pctile_in_rand": float((ann < mt["ann_log"]).mean()),
                   "rand_mdd_p50": float(np.quantile(mdd, .5)),
                   "randpool_d_mean": float((ann - ann0).mean()), "randpool_share_pos": float((ann - ann0 > 0).mean()),
                   "n_top_mean": float(np.mean([len(x) for x in R.top])), "n_pool_mean": float(np.mean([len(x) for x in R.pool]))}
            if per == "all":
                bc = C.boot_contrast(r_rank[n], r_rank["B0"], days)
                bi = C.boot_contrast(r_rank[n], r_idx, days)
                rec.update(d_b0_lo=bc["d_ret_lo"], d_b0_hi=bc["d_ret_hi"], d_b0_mde=bc["mde"], d_mdd_lo=bc["d_mdd_lo"], d_mdd_hi=bc["d_mdd_hi"],
                           d_idx_lo=bi["d_ret_lo"], d_idx_hi=bi["d_ret_hi"])
            acct.append(rec)
        # 보류 기간 새 출발 계좌
        lo, hi = bounds["hold"]
        mt = seg_metrics(r_fresh[n], dates, lo, hi)
        b0 = seg_metrics(r_fresh["B0"], dates, lo, hi)
        ix = seg_metrics(r_idx, dates, lo, hi)
        ann, mdd = rand_seg(rand[n][1], lo, hi)
        ann0, _ = rand_seg(rand["B0"][1], lo, hi)
        acct.append({"market": mk, "rule": n, "period": "hold_fresh", **mt, "d_b0": mt["ann_log"] - b0["ann_log"],
                     "d_mdd_b0": mt["mdd"] - b0["mdd"], "idx_ann_log": ix["ann_log"], "d_idx": mt["ann_log"] - ix["ann_log"],
                     "rand_p05": float(np.quantile(ann, .05)), "rand_p50": float(np.quantile(ann, .5)), "rand_p95": float(np.quantile(ann, .95)),
                     "rand_mean": float(ann.mean()), "pctile_in_rand": float((ann < mt["ann_log"]).mean()),
                     "rand_mdd_p50": float(np.quantile(mdd, .5)),
                     "randpool_d_mean": float((ann - ann0).mean()), "randpool_share_pos": float((ann - ann0 > 0).mean())})
        s = pd.Series(res["equity"], index=pd.DatetimeIndex(dates))
        lastv = s.groupby(s.index.year).last()
        prev = lastv.shift(1)
        prev.iloc[0] = s.iloc[0]
        for y, v in (lastv / prev - 1.0).items():
            years.append({"market": mk, "rule": n, "year": int(y), "ret": float(v)})
    s = pd.Series(idx_eq, index=pd.DatetimeIndex(dates))
    lastv = s.groupby(s.index.year).last()
    prev = lastv.shift(1)
    prev.iloc[0] = s.iloc[0]
    for y, v in (lastv / prev - 1.0).items():
        years.append({"market": mk, "rule": "INDEX", "year": int(y), "ret": float(v)})
    pd.DataFrame(eqcols).round(5).to_csv(E.EXP / f"entry_rules_equity{tag}_{mk}.csv", index=False)

    # ---- 포지션 단위(계좌 한도 없이)
    pos = positions(M, rules, feat.merge(tgt, on=["ticker", "date"], how="left"))
    return {"acct": acct, "years": years, "pos": pos}


POS_COLS = ["op_R", "op_R_2t", "op_ret", "op_xs", "stop60", "stop250", "xs_250"]


def positions(M: C.Market, rules: dict, df: pd.DataFrame) -> list[dict]:
    key = {(int(k), t): i for i, (k, t) in enumerate(zip(df["k"], df["ticker"]))}
    vals = {c: df[c].to_numpy(float) for c in POS_COLS}
    nk = len(M.dates)
    smp = E.sample_of(M.dates)

    def date_means(lists) -> dict[str, np.ndarray]:
        out = {c: np.full(nk, np.nan) for c in POS_COLS}
        for k in range(nk):
            ix = [key[(k, c.ticker)] for c in lists[k]]
            if ix:
                for c in POS_COLS:
                    v = vals[c][ix]
                    if np.isfinite(v).any():
                        out[c][k] = np.nanmean(v)
        return out

    b0 = date_means(rules["B0"].top)
    rows = []
    for n, R in rules.items():
        top, pool = date_means(R.top), date_means(R.pool)
        for s in ("disc", "hold"):
            m = smp == s
            for c in POS_COLS:
                lag = 2 if c == "stop60" else 11
                a = E.summarize(top[c][m], lag)
                d0 = E.summarize((top[c] - b0[c])[m], lag)
                dp = E.summarize((top[c] - pool[c])[m], lag)
                rows.append({"market": M.mk, "rule": n, "sample": s, "target": c, "n_dates": a["n_dates"], "top": a["mean"],
                             "top_lo": a["lo"], "top_hi": a["hi"], "b0_top": float(np.nanmean(b0[c][m])), "pool": float(np.nanmean(pool[c][m])),
                             "d_b0": d0["mean"], "d_b0_t": d0["t_nw"], "d_b0_lo": d0["lo"], "d_b0_hi": d0["hi"], "d_b0_pos": d0["share_pos"],
                             "d_pool": dp["mean"], "d_pool_t": dp["t_nw"], "d_pool_lo": dp["lo"], "d_pool_hi": dp["hi"],
                             "n_top": float(np.mean([len(R.top[k]) for k in range(nk) if m[k]])),
                             "n_pool": float(np.mean([len(R.pool[k]) for k in range(nk) if m[k]]))})
    return rows


def verdicts(acct: pd.DataFrame, pos: pd.DataFrame, names: list[str]) -> dict:
    """사전 등록 §5의 여섯 조건."""
    out = {}
    for mk in acct["market"].unique():
        for n in names:
            a = acct[(acct["market"] == mk) & (acct["rule"] == n)].set_index("period")
            if "all" not in a.index:
                continue
            p = pos[(pos["market"] == mk) & (pos["rule"] == n) & (pos["target"] == "op_R")].set_index("sample")
            other = acct[(acct["market"] != mk) & (acct["rule"] == n) & (acct["period"] == "all")]
            gate = n.startswith("G_") or n in ("D_T2",)
            c1 = bool(a.loc["disc", "d_b0"] > 0 and a.loc["hold", "d_b0"] > 0)
            c2 = bool(a.loc["all", "d_b0_lo"] > 0)
            c3 = bool(a.loc["all", "d_mdd_b0"] <= 0.03)
            c4 = bool(a.loc["all", "randpool_d_mean"] > 0 and a.loc["all", "randpool_share_pos"] >= 0.75) if gate \
                else bool(a.loc["all", "pctile_in_rand"] >= 0.75)
            c5 = bool(p.loc["disc", "d_b0"] > 0 and p.loc["hold", "d_b0"] > 0)
            c6 = bool(len(other) and np.sign(other["d_b0"].iloc[0]) == np.sign(a.loc["all", "d_b0"]))
            beats_idx = bool(a.loc["disc", "d_idx"] > 0 and a.loc["hold", "d_idx"] > 0 and a.loc["all", "d_idx_lo"] > 0)
            out[f"{mk}:{n}"] = {"c1_both_periods": c1, "c2_ci": c2, "c3_mdd": c3, "c4_random": c4, "c5_positions": c5,
                                "c6_other_market_sign": c6, "change_now": bool(c1 and c2 and c3 and c4 and c5),
                                "paper_if_hypothesis_passed": bool(c1 and c5), "beats_index": beats_idx}
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--rules", nargs="+", required=True)
    ap.add_argument("--markets", nargs="+", default=list(E.MKS))
    ap.add_argument("--seeds", type=int, default=1000)
    ap.add_argument("--tag", default="", help="출력 파일 이름 꼬리표(탐색 실행을 확정 실행과 섞지 않기 위해)")
    args = ap.parse_args()
    tag = f"_{args.tag}" if args.tag else ""
    res = {mk: run_market(mk, args.rules, args.seeds, tag) for mk in args.markets}
    acct = pd.DataFrame([r for mk in args.markets for r in res[mk]["acct"]])
    pos = pd.DataFrame([r for mk in args.markets for r in res[mk]["pos"]])
    yrs = pd.DataFrame([r for mk in args.markets for r in res[mk]["years"]])
    acct.round(5).to_csv(E.EXP / f"entry_rules_account{tag}.csv", index=False)
    pos.round(5).to_csv(E.EXP / f"entry_rules_positions{tag}.csv", index=False)
    yrs.round(5).to_csv(E.EXP / f"entry_rules_years{tag}.csv", index=False)
    v = verdicts(acct, pos, [n for n in args.rules if n != "B0"])
    (E.EXP / f"entry_rules_verdict{tag}.json").write_text(json.dumps({"seeds": args.seeds, "rules": args.rules, "verdict": v},
                                                                     ensure_ascii=False, indent=1), encoding="utf-8")
    pd.set_option("display.width", 260)
    pd.set_option("display.max_columns", 50)
    pd.set_option("display.max_rows", 300)
    print(acct[["market", "rule", "period", "ann_log", "mdd", "invested", "n_pos", "stop_share", "d_b0", "d_b0_lo", "d_b0_hi", "d_idx",
                "rand_p50", "pctile_in_rand", "randpool_d_mean", "randpool_share_pos", "n_top_mean", "n_pool_mean"]].round(3).to_string(index=False))
    print(pos[pos["target"].isin(["op_R", "op_R_2t", "stop250", "op_xs"])][["market", "rule", "sample", "target", "n_dates", "top", "b0_top", "pool", "d_b0",
              "d_b0_lo", "d_b0_hi", "d_pool", "d_pool_lo", "d_pool_hi", "n_top", "n_pool"]].round(3).to_string(index=False))
    print(json.dumps(v, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
