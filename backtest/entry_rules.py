#!/usr/bin/env python3
"""entry_rules.py — 규칙 후보를 계좌 시뮬레이터(tmsim_core)에 넣어 본다. 사전 등록 §5와 수정 A1 ~ A4. 네트워크 없음.

  python backtest/entry_rules.py --rules G_H7 D_T1                     # 고른 규칙만 (시드 1,000개, 약 5분)
  python backtest/entry_rules.py --rules REF_V G_H1 --tag explore      # 탐색 실행은 꼬리표를 붙여 따로 둔다

**한 줄은 결과가 아니다.** 규칙마다 (진입일 줄) × (순위의 ATR 정의)에서 따로 계좌를 돌린다: 한국 = 월말·8일·15일·22일 × 운영 ATR·종가 ATR = 8줄,
미국 = 월말·15일 × 2 = 4줄. 같은 줄의 운영 순위 계좌(`B0`)·지수·무작위 계좌 1,000개와 견주고, 부호가 줄 묶음 전체에서 같은지를 본다.

규칙의 모양(사전 등록에서 고정):
  G_<가설>  게이트형 — 풀에 조건을 하나 더 건 뒤 그 안에서 L 순위 상위 15
  S_<가설>  점수형 — L′ = 0.8·L + 0.2·P (P = 그 날짜 풀 안에서 특징의 백분위, 기대 부호 쪽이 높게), 풀 안 L′ 상위 15
  REF_V     L + 가치(V15: 이익수익률·PSR·현금흐름 수익률 점수를 .05씩, 있는 신호만 가중평균), 풀 안 상위 15
  D_T1      레짐 규칙 끔 · D_T2 breadth_ma200 이 발견 표본 중앙값 이상인 달에만 신규 진입 · D_H9 지수가 200일선 아래인 달은 quality2 순위
  B0G       대조용: 풀 안에서 L 상위 15 (운영 `B0`은 상위 15를 자른 뒤 게이트를 건다 — 거의 같은 집합이어야 한다)
계좌 설정은 전부 운영 그대로(`B0`: 레짐 켬, 히트 6%, 최대 6종목, R 1%, 손절 2.5×ATR). 바뀌는 것은 후보 목록뿐이다.
연 수익·차이는 달력 햇수로 환산한다. 미국의 지수 비교는 총수익지수다.

출력(꼬리표가 있으면 이름 끝에 붙는다):
  exports/entry_rules_account.csv    — 규칙 × 시장 × 줄 × 순위 정의 × 기간(전체·발견·보류·보류 새 출발)
  exports/entry_rules_summary.csv    — 규칙 × 시장: 줄 묶음에서 부호가 같은 줄 수, 줄 평균, 줄 평균 곡선의 구간, 무작위 확인
  exports/entry_rules_positions.csv  — 포지션 단위(계좌 한도 없이, 줄을 합친 표본): 규칙의 상위 15 대 B0 상위 15 대 규칙 풀 평균
  exports/entry_rules_reentry.csv    — 재진입(다시 산 종목): 순위 계좌와 무작위 계좌
  exports/entry_rules_verdict.json · entry_rules_equity_{KR,US}.csv
"""
from __future__ import annotations

import argparse
import json
import time

import numpy as np
import pandas as pd

import entry_lib as E

C = E.C
SPLIT = np.datetime64(E.SPLIT)
GATES = {"H1": ("px_ma200", lambda x: x > 0), "H2": ("px_ma50", lambda x: x > 0), "H3": ("ret_6m", lambda x: x > 0),
         "H5": ("days_since_low", lambda x: x > 20), "H6": ("days_since_low", lambda x: x >= 60),
         "H7": ("drawdown_pct", lambda x: x <= 60)}
SCORES = {"H4": ("mom_12_1", +1), "H11": ("atr_pct", -1), "H12": ("ret_1m", +1), "H10": ("log_turn20", None)}
V15 = {"drawdown": .10, "atr_risk": .20, "fundamental": .25, "altman_z": .18, "piotroski": .20, "gross_profit": .10,
       "earnings_yield": .05, "psr": .05, "cfo_yield": .05}
HYP_OF = {"REF_V": "H8", "D_T1": "T1", "D_T2": "T2", "D_H9": "H9", "X_H7_T1": None, "B0G": None}
N_REENTRY_SEEDS = 200


def hyp_of(name: str) -> str | None:
    if name in HYP_OF:
        return HYP_OF[name]
    return name.split("_", 1)[1] if name[:2] in ("G_", "S_") else None


class Rule:
    """날짜 k → (사는 후보 목록, 무작위 풀). 후보는 tmsim_core.Cand. M 은 이 줄·이 순위 정의의 패널로 지어져 있어야 한다."""

    def __init__(self, name: str, M: C.Market, feat: pd.DataFrame, dts: pd.DataFrame, atr: str):
        self.name, self.M = name, M
        self.cfg = C.Cfg(name)
        nk = len(M.dates)
        cand = {(k, c.ticker): c for k in range(nk) for c in M.pool[k]}
        f = feat[feat["pool"]].copy()
        f["Lr"] = f["L_ohlc"] if atr == "ohlc" else f["L"]
        self.top: list[list] = [[] for _ in range(nk)]
        self.pool: list[list] = [[] for _ in range(nk)]
        self.eligible = dts.sort_values("k")["idx_above200"].to_numpy(bool).copy()      # 이 규칙이 살 수 있는 신호일(레짐)
        kind, _, key = name.partition("_")
        if name == "B0":
            self.top, self.pool = M.top, M.pool
            return
        if name == "B0G":
            f["_s"] = f["Lr"]
        elif kind == "G":
            col, fn = GATES[key]
            f = f[fn(f[col]).fillna(False)]
            f["_s"] = f["Lr"]
        elif kind == "S":
            col, sign = SCORES[key]
            if sign is None:                    # 양측 가설: 발견 표본의 부호(entry_hypo_verdict.json)
                v = json.loads((E.EXP / "entry_hypo_verdict.json").read_text(encoding="utf-8"))["verdict"][M.mk][key]
                sign = int(np.sign(v["disc_ic"]))
            pct = f.groupby("date")[col].rank(pct=True) * 100.0
            P = pct if sign > 0 else 100.0 - pct
            f["_s"] = 0.8 * f["Lr"] + 0.2 * P.fillna(50.0)
        elif name == "REF_V":
            f["_score_atr_risk_r"] = f["atr_score_ohlc"] if atr == "ohlc" else f["_score_atr_risk"]
            cols = ["_score_atr_risk_r" if k == "atr_risk" else (f"_score_{k}" if f"_score_{k}" in f.columns else f"_opt_{k}") for k in V15]
            f["_s"] = E.WL.composite(f[cols].to_numpy(float), np.array(list(V15.values())))
        elif name == "D_T1":
            self.top, self.pool = M.top, M.pool
            self.cfg = C.Cfg(name, regime="off")
            self.eligible[:] = True
            return
        elif name == "D_T2":
            med = float(dts.loc[dts["sample"] == "disc", "breadth_ma200"].median())
            ok = set(dts.loc[dts["breadth_ma200"] >= med, "k"])
            self.top = [M.top[k] if k in ok else [] for k in range(nk)]
            self.pool = [M.pool[k] if k in ok else [] for k in range(nk)]
            self.eligible &= np.array([k in ok for k in range(nk)])
            return
        elif name == "D_H9":
            below = set(dts.loc[~dts["idx_above200"], "k"])
            f["_s"] = np.where(f["k"].isin(below), f["quality2"], f["Lr"])
            self.cfg = C.Cfg(name, regime="off")
            self.eligible[:] = True
        elif name == "X_H7_T1":                 # 탐색용 조합(사전 등록에 없음): 낙폭 60% 이하 게이트 + 레짐 규칙 끔
            col, fn = GATES["H7"]
            f = f[fn(f[col]).fillna(False)]
            f["_s"] = f["Lr"]
            self.cfg = C.Cfg(name, regime="off")
            self.eligible[:] = True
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

    def small_pool_dates(self) -> list[int]:
        """풀이 뽑는 개수의 3배 미만인 신호일(무작위 뽑기가 순위 상위와 거의 같은 집합이 되는 날)."""
        return [k for k in range(len(self.top)) if self.top[k] and len(self.pool[k]) < 3 * len(self.top[k])]


# --------------------------------------------------------------------------- 집계
def seg(r: np.ndarray, dates: np.ndarray, lo, hi) -> dict:
    """구간 (lo, hi] 의 연 로그수익(달력 햇수 기준)·연 수익·최대 낙폭."""
    m = (dates[1:] > lo) & (dates[1:] <= hi)
    if m.sum() < 20:
        return {"ann_log": np.nan, "cagr": np.nan, "mdd": np.nan, "years": np.nan}
    rr = r[m]
    yrs = float((dates[1:][m][-1] - dates[:-1][m][0]) / np.timedelta64(1, "D")) / 365.25
    a = float(rr.sum() / yrs)
    return {"ann_log": a, "cagr": float(np.exp(a) - 1.0), "mdd": C.mdd_from_logret(rr), "years": yrs}


def trade_stats(trades: list[dict], lo: pd.Timestamp, hi: pd.Timestamp) -> dict:
    tr = pd.DataFrame(trades)
    if not len(tr):
        return {"n_pos": 0, "stop_share": np.nan, "n_open": 0}
    s = pd.to_datetime(tr["signal"])
    g = tr[(s > lo) & (s <= hi)]
    closed = g[g["kind"] != "open"]
    return {"n_pos": int(len(g)), "stop_share": float((closed["kind"] == "stop").mean()) if len(closed) else np.nan,
            "n_open": int((g["kind"] == "open").sum())}


def reentry(trades: list[dict]) -> tuple[int, int, float]:
    """(포지션 수, 그중 전에 들었던 종목을 다시 산 것, 다시 산 것의 손절 비율)."""
    seen, n_re, re_stop, re_closed = set(), 0, 0, 0
    for t in sorted(trades, key=lambda x: x["entry_date"]):
        if t["ticker"] in seen:
            n_re += 1
            if t["kind"] != "open":
                re_closed += 1
                re_stop += t["kind"] == "stop"
        seen.add(t["ticker"])
    return len(trades), n_re, (re_stop / re_closed if re_closed else np.nan)


POS_COLS = ["op_R", "op_R_2t", "op_ret", "op_xs", "stop60", "stop250", "xs_250"]


def run_market(mk: str, names: list[str], n_seeds: int, tag: str) -> dict:
    t0 = time.time()
    M = C.Market(mk)
    bench = E.bench_tr(M)
    names = ["B0"] + [x for x in names if x != "B0"]
    acct, eqcols, re_rows = [], {}, []
    diff_full: dict[str, dict] = {n: {} for n in names}            # 규칙 → 줄 → 달력 위치에 놓은 일별 로그수익 차이(규칙 − B0)
    rand_d: dict[str, dict] = {n: {} for n in names}               # 규칙 → 줄 → 시드별 (규칙 풀 무작위 − B0 풀 무작위) 연 로그수익
    pos_store: dict = {}                                           # (atr, 규칙, 종류) → 날짜별 값
    for line in E.LINES[mk]:
        p = E.panel_df(mk, line)
        feat = pd.read_parquet(E.OUT / f"feat_{mk}_{line}.parquet")
        tgt = pd.read_parquet(E.OUT / f"tgt_{mk}_{line}.parquet")
        dts = pd.read_parquet(E.OUT / f"dates_{mk}_{line}.parquet")
        ft = feat.merge(tgt, on=["ticker", "date"], how="left")
        key = {(int(k), t): i for i, (k, t) in enumerate(zip(ft["k"], ft["ticker"]))}
        vals = {c: ft[c].to_numpy(float) for c in POS_COLS}
        for atr in E.ATR_DEFS:
            E.relist(M, E.ohlc_atr_panel(M, p) if atr == "ohlc" else p)
            d0 = M.cp[0]
            dates = M.cal[d0:]
            first, last = dates[0] - np.timedelta64(1, "D"), dates[-1]
            bounds = {"all": (first, last), "disc": (first, SPLIT), "hold": (SPLIT, last)}
            idx_eq = bench[d0:] / bench[d0]
            r_idx = C.logret(idx_eq)
            lk = f"{line}|{atr}"
            rules = {n: Rule(n, M, feat, dts, atr) for n in names}
            r_rank, rand_ann = {}, {}
            for n, R in rules.items():
                res = M.run(R.cfg, R.ranked(), detail=True)
                rr = C.logret(res["equity"])
                r_rank[n] = rr
                r_fresh = C.logret(M.run(R.cfg, R.fresh(R.ranked()))["equity"])
                eqcols[f"{lk}|{n}"] = pd.Series(res["equity"], index=pd.DatetimeIndex(dates))
                small = R.small_pool_dates()
                big_lo = M.cal[M.cp[max(small) + 1]] if small and max(small) + 1 < len(M.cp) else first      # 작은 풀이 끝난 뒤부터
                ann = {per: np.empty(n_seeds) for per in ("all", "disc", "hold", "big")}
                mdd = np.empty(n_seeds)
                re_share = []
                for seed in range(n_seeds):
                    detail = n == "B0" and seed < N_REENTRY_SEEDS
                    rs = M.run(R.cfg, R.random(seed), detail=detail)
                    x = C.logret(rs["equity"])
                    for per, (lo, hi) in bounds.items():
                        ann[per][seed] = seg(x, dates, lo, hi)["ann_log"]
                    ann["big"][seed] = seg(x, dates, big_lo, last)["ann_log"]
                    mdd[seed] = C.mdd_from_logret(x)
                    if detail:
                        npos, nre, _ = reentry(rs["trades"])
                        re_share.append(nre / npos if npos else np.nan)
                rand_ann[n] = ann
                inv = res["invested"]
                for per, (lo, hi) in bounds.items():
                    mt, b0, ix = seg(rr, dates, lo, hi), seg(r_rank["B0"], dates, lo, hi), seg(r_idx, dates, lo, hi)
                    m = (dates > lo) & (dates <= hi)
                    a, a0 = ann[per], rand_ann["B0"][per]
                    rec = {"market": mk, "rule": n, "line": line, "atr": atr, "period": per, **mt, "invested": float(inv[m].mean()),
                           **trade_stats(res["trades"], pd.Timestamp(lo), pd.Timestamp(hi)),
                           "d_b0": mt["ann_log"] - b0["ann_log"], "d_mdd_b0": mt["mdd"] - b0["mdd"], "idx_ann_log": ix["ann_log"],
                           "idx_cagr": ix["cagr"], "d_idx": mt["ann_log"] - ix["ann_log"], "idx_mdd": ix["mdd"],
                           "rand_p05": float(np.exp(np.quantile(a, .05)) - 1), "rand_p50": float(np.exp(np.quantile(a, .5)) - 1),
                           "rand_p95": float(np.exp(np.quantile(a, .95)) - 1), "pctile_in_rand": float((a < mt["ann_log"]).mean()),
                           "randpool_d_mean": float((a - a0).mean()), "randpool_share_pos": float((a - a0 > 0).mean()),
                           "n_top_mean": float(np.mean([len(x) for x in R.top])), "n_pool_mean": float(np.mean([len(x) for x in R.pool]))}
                    if per == "all":
                        bg = seg(rr, dates, big_lo, last)
                        rec.update(rand_mdd_p50=float(np.quantile(mdd, .5)), small_pool_dates=len(small), n_signal_dates=len(M.dates),
                                   big_from=str(pd.Timestamp(big_lo).date()) if small else "", pctile_bigpool=float((ann["big"] < bg["ann_log"]).mean()))
                    acct.append(rec)
                lo, hi = bounds["hold"]
                mt, b0 = seg(r_fresh, dates, lo, hi), seg(C.logret(M.run(rules["B0"].cfg, rules["B0"].fresh(rules["B0"].ranked()))["equity"]), dates, lo, hi)
                acct.append({"market": mk, "rule": n, "line": line, "atr": atr, "period": "hold_fresh", **mt, "d_b0": mt["ann_log"] - b0["ann_log"],
                             "d_mdd_b0": mt["mdd"] - b0["mdd"], "d_idx": mt["ann_log"] - seg(r_idx, dates, lo, hi)["ann_log"]})
                full = np.full(M.nd, np.nan)
                full[d0 + 1:] = rr - r_rank["B0"]
                diff_full[n][lk] = full
                rand_d[n][lk] = ann["all"] - rand_ann["B0"]["all"]
                npos, nre, restop = reentry(res["trades"])
                re_rows.append({"market": mk, "rule": n, "line": line, "atr": atr, "n_pos": npos, "n_reentry": nre,
                                "reentry_share": nre / npos if npos else np.nan, "reentry_stop_share": restop,
                                "rand_reentry_share": float(np.nanmean(re_share)) if re_share else np.nan})
                # ---- 포지션 단위(계좌 한도 없이): 날짜별 평균
                for what, lists in (("top", R.top), ("pool", R.pool)):
                    st = pos_store.setdefault((atr, n, what), {c: {} for c in POS_COLS + ["eligible", "n"]})
                    for k in range(len(M.dates)):
                        ix = [key[(k, c.ticker)] for c in lists[k]]
                        T = M.dates[k]
                        st["eligible"][T] = bool(R.eligible[k])
                        st["n"][T] = len(ix)
                        for c in POS_COLS:
                            v = vals[c][ix] if ix else np.array([])
                            st[c][T] = float(np.nanmean(v)) if len(v) and np.isfinite(v).any() else np.nan
            print(f"  [{mk} {line} · {atr}] 규칙 {len(rules)}개 × (계좌 + 무작위 {n_seeds}개) · {time.time() - t0:.0f}s", flush=True)
    eq = pd.DataFrame(eqcols)
    eq.insert(0, "date", eq.index.strftime("%Y-%m-%d"))
    eq.round(5).to_csv(E.EXP / f"entry_rules_equity{tag}_{mk}.csv", index=False)

    # ---- 줄 묶음 요약
    a = pd.DataFrame(acct)
    summ = []
    cal = M.cal
    for n in names:
        g = a[(a["rule"] == n)]
        al = g[g["period"] == "all"]
        nl = len(al)
        rec = {"market": mk, "rule": n, "n_lines": nl, "lines_pos": int((al["d_b0"] > 0).sum()), "d_b0_mean": float(al["d_b0"].mean()),
               "d_b0_min": float(al["d_b0"].min()), "d_b0_max": float(al["d_b0"].max()), "cagr_mean": float(al["cagr"].mean()),
               "cagr_min": float(al["cagr"].min()), "cagr_max": float(al["cagr"].max()), "mdd_mean": float(al["mdd"].mean()),
               "d_mdd_mean": float(al["d_mdd_b0"].mean()), "stop_share_mean": float(al["stop_share"].mean()), "invested_mean": float(al["invested"].mean()),
               "n_pos_mean": float(al["n_pos"].mean()), "d_b0_disc_mean": float(g.loc[g["period"] == "disc", "d_b0"].mean()),
               "d_b0_hold_mean": float(g.loc[g["period"] == "hold", "d_b0"].mean()),
               "lines_pos_disc": int((g.loc[g["period"] == "disc", "d_b0"] > 0).sum()), "lines_pos_hold": int((g.loc[g["period"] == "hold", "d_b0"] > 0).sum()),
               "d_idx_mean": float(al["d_idx"].mean()), "d_idx_max": float(al["d_idx"].max()),
               "lines_beat_idx_both": int(sum((g[(g["line"] == r.line) & (g["atr"] == r.atr) & g["period"].isin(["disc", "hold"])]["d_idx"] > 0).all()
                                              for r in al.itertuples())),
               "pctile_mean": float(al["pctile_in_rand"].mean()), "pctile_min": float(al["pctile_in_rand"].min()), "pctile_max": float(al["pctile_in_rand"].max()),
               "pctile_bigpool_mean": float(al["pctile_bigpool"].mean()), "small_pool_dates_max": int(al["small_pool_dates"].max())}
        if n != "B0":
            D_ = np.vstack(list(diff_full[n].values()))
            ok = np.isfinite(D_).all(axis=0)
            d = D_[:, ok].mean(axis=0)                                  # 줄 평균 일별 차이(모든 줄이 시작한 뒤)
            dd = cal[ok]
            months = pd.DatetimeIndex(dd).strftime("%Y-%m").to_numpy()
            yrs = float((dd[-1] - dd[0]) / np.timedelta64(1, "D")) / 365.25
            per_day = yrs / len(d)
            bs = np.array([d[ix].sum() / (len(ix) * per_day) for ix in E.month_blocks(months)])
            rec.update(avg_curve_d=float(d.sum() / yrs), avg_curve_lo=float(np.quantile(bs, .025)), avg_curve_hi=float(np.quantile(bs, .975)),
                       avg_curve_mde=float(2.8 * bs.std(ddof=1)))
            R_ = np.vstack(list(rand_d[n].values())).mean(axis=0)       # 시드별: 줄 평균 (규칙 풀 무작위 − B0 풀 무작위)
            rec.update(randpool_mean=float(R_.mean()), randpool_share_pos=float((R_ > 0).mean()))
        summ.append(rec)

    # ---- 포지션 단위: 줄을 합쳐 달력 월로
    pos = []
    for atr in E.ATR_DEFS:
        b0 = pos_store[(atr, "B0", "top")]
        for n in names:
            top, pool = pos_store[(atr, n, "top")], pos_store[(atr, n, "pool")]
            T = sorted(top["op_R"])
            smp = E.sample_of(T)
            el = np.array([top["eligible"][t] for t in T])
            el0 = np.array([b0["eligible"][t] for t in T])
            months = pd.DatetimeIndex(T).strftime("%Y-%m").to_numpy()
            for s in ("disc", "hold"):
                m = smp == s
                for c in POS_COLS:
                    lag = 2 if c == "stop60" else 11
                    tv = np.array([top[c][t] for t in T])
                    bv = np.array([b0[c][t] for t in T])
                    pv = np.array([pool[c][t] for t in T])
                    mm = lambda v: E.month_mean(v[m], np.array(T)[m])                            # noqa: E731
                    a_ = E.summarize(mm(tv).to_numpy(), lag)
                    d0_ = E.summarize(mm(tv - bv).to_numpy(), lag)
                    dp = E.summarize(mm(tv - pv).to_numpy(), lag)
                    rec = {"market": mk, "rule": n, "atr": atr, "sample": s, "target": c, "n_months": a_["n_dates"], "top": a_["mean"],
                           "top_lo": a_["lo"], "top_hi": a_["hi"], "b0_top": float(mm(bv).mean()), "pool": float(mm(pv).mean()),
                           "d_b0": d0_["mean"], "d_b0_t": d0_["t_nw"], "d_b0_lo": d0_["lo"], "d_b0_hi": d0_["hi"], "d_b0_pos": d0_["share_pos"],
                           "d_pool": dp["mean"], "d_pool_t": dp["t_nw"], "d_pool_lo": dp["lo"], "d_pool_hi": dp["hi"],
                           "n_top": float(np.mean([top["n"][t] for t, k in zip(T, m) if k])), "n_pool": float(np.mean([pool["n"][t] for t, k in zip(T, m) if k]))}
                    # 날짜형 규칙용(수정 A2 ⑤): 규칙이 살 수 있는 신호일의 상위 15 대 B0가 살 수 있는 신호일(지수 200일선 위)의 상위 15
                    x, y, mo = tv[m & el], bv[m & el0], months[m]
                    rec.update(elig_dates=int((m & el).sum()), elig_dates_b0=int((m & el0).sum()),
                               top_elig=float(np.nanmean(x)) if len(x) else np.nan, b0_elig=float(np.nanmean(y)) if len(y) else np.nan)
                    rec["d_elig"] = rec["top_elig"] - rec["b0_elig"]
                    tvm, bvm, elm, el0m = tv[m], bv[m], el[m], el0[m]
                    bs = []
                    for ix in E.month_blocks(mo, B=2000):
                        xa, xb = tvm[ix][elm[ix]], bvm[ix][el0m[ix]]
                        if np.isfinite(xa).sum() >= 2 and np.isfinite(xb).sum() >= 2:
                            bs.append(np.nanmean(xa) - np.nanmean(xb))
                    rec["d_elig_lo"], rec["d_elig_hi"] = (float(np.quantile(bs, .025)), float(np.quantile(bs, .975))) if len(bs) > 1000 else (np.nan, np.nan)
                    pos.append(rec)
    print(f"[{mk}] 끝 {time.time() - t0:.0f}s", flush=True)
    return {"acct": acct, "summ": summ, "pos": pos, "reentry": re_rows}


def verdicts(summ: pd.DataFrame, pos: pd.DataFrame, names: list[str]) -> dict:
    """수정 A2의 판정(줄 묶음)."""
    try:
        hv = json.loads((E.EXP / "entry_hypo_verdict.json").read_text(encoding="utf-8"))["verdict"]
    except Exception:  # noqa: BLE001
        hv = {}
    out = {}
    for mk in summ["market"].unique():
        for n in names:
            s = summ[(summ["market"] == mk) & (summ["rule"] == n)]
            if s.empty:
                continue
            s = s.iloc[0]
            p = pos[(pos["market"] == mk) & (pos["rule"] == n) & (pos["target"] == "op_R") & (pos["atr"] == "ohlc")].set_index("sample")
            other = summ[(summ["market"] != mk) & (summ["rule"] == n)]
            kind = n.split("_")[0]
            date_type = kind in ("D", "X")
            dcol = "d_elig" if date_type else "d_b0"
            c1 = bool(s["lines_pos"] == s["n_lines"])
            c1_34 = bool(s["lines_pos"] >= 0.75 * s["n_lines"])
            c2 = bool(s["d_b0_disc_mean"] > 0 and s["d_b0_hold_mean"] > 0)
            c3 = bool(s["avg_curve_lo"] > 0)
            c4 = bool(s["pctile_mean"] >= 0.75 and s["pctile_min"] >= 0.5) if kind in ("S", "REF") \
                else bool(s["randpool_mean"] > 0 and s["randpool_share_pos"] >= 0.75)
            c5 = bool(p.loc["disc", dcol] > 0 and p.loc["hold", dcol] > 0)
            c6 = bool(s["d_mdd_mean"] <= 0.03)
            c7 = bool(len(other) and other.iloc[0]["lines_pos"] == other.iloc[0]["n_lines"])
            h = hyp_of(n)
            label = (hv.get(mk, {}).get(h, {}) or {}).get("label", "") if h else ""
            passed = label.startswith("통과")
            change = bool(passed and c1 and c2 and c3 and c4 and c5 and c6)
            paper = bool(passed and c1_34 and c5)
            out[f"{mk}:{n}"] = {"hypothesis": h, "hypothesis_label": label, "c1_all_lines": c1, "c1_three_quarters": c1_34, "c2_both_periods": c2,
                                "c3_ci": c3, "c4_random": c4, "c5_positions": c5, "c6_mdd": c6, "c7_other_market": c7,
                                "verdict": "지금 바꾸자" if change else ("페이퍼로 병행" if paper else "버린다"),
                                "beats_index": bool(s["lines_beat_idx_both"] == s["n_lines"])}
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
    summ = pd.DataFrame([r for mk in args.markets for r in res[mk]["summ"]])
    pos = pd.DataFrame([r for mk in args.markets for r in res[mk]["pos"]])
    ree = pd.DataFrame([r for mk in args.markets for r in res[mk]["reentry"]])
    acct.round(5).to_csv(E.EXP / f"entry_rules_account{tag}.csv", index=False)
    summ.round(5).to_csv(E.EXP / f"entry_rules_summary{tag}.csv", index=False)
    pos.round(5).to_csv(E.EXP / f"entry_rules_positions{tag}.csv", index=False)
    ree.round(5).to_csv(E.EXP / f"entry_rules_reentry{tag}.csv", index=False)
    v = verdicts(summ, pos, [n for n in args.rules if n != "B0"])
    (E.EXP / f"entry_rules_verdict{tag}.json").write_text(json.dumps({"seeds": args.seeds, "rules": args.rules, "verdict": v},
                                                                     ensure_ascii=False, indent=1), encoding="utf-8")
    pd.set_option("display.width", 260)
    pd.set_option("display.max_columns", 60)
    pd.set_option("display.max_rows", 400)
    al = acct[acct["period"] == "all"]
    print(al[["market", "rule", "line", "atr", "cagr", "mdd", "invested", "n_pos", "stop_share", "d_b0", "d_idx", "rand_p50", "pctile_in_rand",
              "randpool_d_mean", "randpool_share_pos", "small_pool_dates", "pctile_bigpool"]].round(3).to_string(index=False))
    print(summ.round(3).T.to_string())
    print(pos[(pos["target"] == "op_R")][["market", "rule", "atr", "sample", "n_months", "top", "b0_top", "pool", "d_b0", "d_b0_lo", "d_b0_hi",
                                         "d_pool", "d_pool_lo", "d_pool_hi", "top_elig", "b0_elig", "d_elig", "d_elig_lo", "d_elig_hi"]].round(3).to_string(index=False))
    print(ree.round(3).to_string(index=False))
    print(json.dumps(v, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
