#!/usr/bin/env python3
"""select_accounts.py — 선별 지표 탐색: **계좌 단위 판정**(사전 등록 §9.2 ~ §9.4)과 필터 변형. 네트워크 없음.

  python backtest/select_accounts.py --market KR|US [--data <큰 자료 폴더>] [--seeds 1000] [--lines me d08 d15 d22] [--part hold full]

엔진은 전제 검증의 것을 고치지 않고 쓴다(운영 설정 B0). 합성의 구성원은 발견 표본에서 정해진 것을 읽기만 한다.

[hold] 보류 기간에 **새로 시작하는** 계좌(한국 2025-01의 첫 신호일 ~, 미국 2022-01 ~), 줄마다
  · 순위 계좌: 합성 상위 15(덜 빠진 종목 = 주, 전 종목 = 보조), 지금의 방식(U50 · L), 참고(NC · Lx, UALL · Lx)
  · 같은 풀에서 같은 개수를 뽑은 무작위 계좌 seeds 개 → 자리, 순위 − 무작위 평균(달 블록 범위), 잡아낼 수 있는 최소 차이
  · 가장 많이 번 종목 / 세 종목을 목록에서 지우고 다시 돌린 계좌(빈자리는 다음 순위가 채운다)
  · 지금의 방식과의 차이, 최대 낙폭
  · 묶음 계좌(전액 투자 · 동일가중 · 손절 없음 · 250거래일 보유): 합성 상위 15 대 지수 · 전 종목 풀 P · 그 모집단 풀 F
[full] 전체 기간을 이어 돌린 계좌(참고 — 발견 구간은 맞춘 구간이다)와 **필터 변형**
  · 무작위 계좌 seeds 개(신호일마다 15종목): U50 · D30(30% 이상) · U5075(50 ~ 75%) · NC → U50 대비 차이(전체 · 발견 기간 · 보류 기간, 범위, 낙폭)
  · 변형의 풀에서 L · Lx 로 줄 세운 순위 계좌(참고)

출력: exports/select_acct_hold_<시장>.csv · select_acct_full_<시장>.csv · select_sleeves_<시장>.csv · select_variants_<시장>.csv ·
      select_acct_trades_<시장>.csv · <data>/<시장>_select/acct_<part>_<줄>.npz
"""
from __future__ import annotations

import argparse
import time

import numpy as np
import pandas as pd

import select_lib as SL

SL.block_network()

DEPTH = 60
REFS = {"REF_U50_L": ("U50", "L"), "REF_NC_Lx": ("NC", "Lx"), "REF_UALL_Lx": ("UALL", "Lx")}
BASE = "REF_U50_L"
VARIANTS = ("U50", "D30", "U5075", "NC")
VAR_RANKED = {"VAR_D30_L": ("D30", "L"), "VAR_D30_Lx": ("D30", "Lx"), "VAR_U5075_L": ("U5075", "L"), "VAR_U5075_Lx": ("U5075", "Lx")}


def deep_ranked(C, f: pd.DataFrame, mask: np.ndarray, score: str, n_dates: int, ok: np.ndarray, depth: int = DEPTH) -> list[list]:
    """신호일마다 점수 순(같으면 종목코드 순)으로 앞의 depth 행: (종목, 게이트 통과 여부, 후보)."""
    out: list[list] = [[] for _ in range(n_dates)]
    x = f.assign(okflag=ok)[mask & f[score].notna().to_numpy()]
    for k, g in x.groupby("k", sort=True):
        g = g.sort_values([score, "ticker"], ascending=[False, True]).head(depth)
        out[int(k)] = [(r.ticker, bool(r.okflag), C.Cand(r.ticker, i + 1, float(getattr(r, score)), int(r.si), int(r.ei), float(r.atr), float(r.atr_pct)) if r.okflag else None)
                       for i, r in enumerate(g.itertuples())]
    return out


def cut(deep: list[list], exclude: set | None = None, top: int = SL.N_PICK) -> list[list]:
    """15위까지 자른 뒤 게이트를 통과한 것만(전제 검증의 순서). exclude 의 종목은 애초에 없는 것으로 친다(다음 순위가 자리를 채운다)."""
    out = []
    for rows in deep:
        kept = [x for x in rows if not exclude or x[0] not in exclude][:top]
        out.append([x[2] for x in kept if x[1]])
    return out


def level(AL, M, r: np.ndarray, with_split: bool) -> dict:
    out = {"ann": AL.ann(r, M.spy), "cagr": float(np.expm1(AL.ann(r, M.spy))), "mdd": AL.mdd_of(r), "vol": float(r.std(ddof=1) * np.sqrt(M.spy))}
    if with_split:
        mf, mb = M.front_back()
        out.update(ann_front=AL.ann(r[mf], M.spy), ann_back=AL.ann(r[mb], M.spy))
    return out


def rand_summary(PL, M, rnd: dict, with_split: bool) -> dict:
    A = rnd["A"].astype(np.float64)
    ann = A.sum(axis=1) / M.years
    mdd = PL.rows_mdd(A)
    out = {"_ann": ann, "_mdd": mdd, "rnd_mean": float(ann.mean()), "rnd_median": float(np.median(ann)), "rnd_p05": float(np.quantile(ann, 0.05)),
           "rnd_p95": float(np.quantile(ann, 0.95)), "rnd_sd": float(ann.std(ddof=1)), "rnd_mdd_mean": float(mdd.mean()),
           "rnd_stop_share": float(rnd["n_stop"].sum() / max(1.0, rnd["n_closed"].sum())), "rnd_invested": float(rnd["invested"].mean()),
           "rnd_pos_per_year": float(rnd["n_pos"].mean() / M.years), "_mean_r": A.mean(axis=0)}
    if with_split:
        mf, mb = M.front_back()
        out["_af"] = A[:, mf].sum(axis=1) / (mf.sum() / M.spy)
        out["_ab"] = A[:, mb].sum(axis=1) / (mb.sum() / M.spy)
        out.update(rnd_mean_front=float(out["_af"].mean()), rnd_mean_back=float(out["_ab"].mean()))
    return out


def trade_stats(trades: list[dict]) -> dict:
    if not trades:
        return {"tr_n": 0}
    r = np.array([t["r_mult"] for t in trades], dtype=float)
    pnl = np.array([t["pnl"] for t in trades], dtype=float)
    by = pd.Series(pnl, index=[t["ticker"] for t in trades]).groupby(level=0).sum().sort_values(ascending=False)
    gp = pnl[pnl > 0].sum()
    return {"tr_n": int(len(r)), "tr_R_mean": float(r.mean()), "tr_R_median": float(np.median(r)), "tr_R_mean_cap10": float(np.minimum(r, SL.CAP_R).mean()),
            "tr_R_max": float(r.max()), "tr_share_win": float((pnl > 0).mean()), "tr_tickers": int(len(by)),
            "tr_best_ticker": str(by.index[0]), "tr_best_ticker_share_of_gross_profit": float(by.iloc[0] / gp) if gp > 0 else np.nan,
            "tr_top3": " ".join(map(str, by.index[:3]))}


def arms_of(members: dict) -> dict:
    arms = {}
    for name in members:
        arms[f"{name}_NC"] = ("NC", f"comp_{name}_NC")
        arms[f"{name}_UALL"] = ("UALL", f"comp_{name}_UALL")
    arms.update(REFS)
    return arms


def run_part(mk: str, data, PL, AL, C, M, f: pd.DataFrame, line: str, part: str, members: dict, seeds: int, t0: float) -> dict:
    hold = part == "hold"
    if hold:
        dates = [T for T in PL.signal_dates(line) if T >= SL.HOLD_START[mk]]
        f = f[f["date"] >= SL.HOLD_START[mk]].copy()
        f["k"] = f["k"] - int(f["k"].min())
        M.set_dates(dates)
        M.line = line
    else:
        M.set_line(line)
    if mk == "US":
        M._paths = PL.BoundedDict(150_000)
    f = f.reset_index(drop=True)
    nk = len(M.dates)
    assert int(f["k"].max()) == nk - 1, (int(f["k"].max()), nk)
    dd, f4, ok = f["dd"].to_numpy(float), f["fund4"].to_numpy(bool), f["gate_f"].to_numpy(bool)
    idx_r = np.diff(np.log(M.bench_tr[M.d0:]))
    idx_lv = level(AL, M, idx_r, not hold)
    arms = arms_of(members)
    if not hold:
        arms = {**arms, **VAR_RANKED}
    rows, trades, store = [], [], {"idx_r": idx_r}
    ranked, deeps, tops = {}, {}, {}
    pools = {}
    rnd_cache: dict = {}
    for arm, (u, sc) in arms.items():
        um = SL.umask(dd, u)
        deep = deep_ranked(C, f, um & f4, sc, nk, ok)
        top = cut(deep)
        deeps[arm], tops[arm] = deep, top
        res = M.run_x(AL.B0, PL.list_picks(top), detail=True)
        r = np.diff(np.log(res["equity"]))
        ranked[arm] = r
        lv = level(AL, M, r, not hold)
        kinds = res["kinds"]
        closed = sum(v for kk, v in kinds.items() if kk != "open")
        row = {"market": mk, "part": part, "line": line, "arm": arm, "universe": u, "score": sc, **lv, "n_pos": int(res["n_pos"]),
               "stop_share": kinds.get("stop", 0) / closed if closed else np.nan, "invested": float(np.mean(res["invested"])),
               "avg_list": float(np.mean([len(x) for x in top])), "months_bought": int(sum(1 for x in res["trace"] if x["bought"] > 0)),
               "idx_ann": idx_lv["ann"], "idx_mdd": idx_lv["mdd"], **trade_stats(res["trades"])}
        for t in res["trades"]:
            trades.append({"market": mk, "part": part, "line": line, "arm": arm, **{k: t[k] for k in ("signal", "ticker", "rank", "atr_pct", "entry_date", "exit_date",
                                                                                                    "kind", "ret", "pnl", "r_mult", "weight1", "weight2")}})
        # ---- 같은 풀의 무작위(순위 목록과 같은 개수). 풀과 개수가 같으면 다시 돌리지 않는다
        if arm.startswith("VAR_"):
            rs = None
        else:
            if u not in pools:
                pools[u] = PL.pools_by_date(f, um & ok, nk)
            key = (u, tuple(len(x) for x in top))
            if key not in rnd_cache:
                rnd = PL.run_accounts(M, pools[u], seeds, n_fn=lambda k, tp=top: len(tp[k]))
                rnd_cache[key] = rand_summary(PL, M, rnd, not hold)
            rs = rnd_cache[key]
            c = AL.boot_contrast(r, rs["_mean_r"], M.boot_mat(), M.spy)
            row.update({k: v for k, v in rs.items() if not k.startswith("_")})
            row.update(pool_mean=float(np.mean([len(x) for x in pools[u]])), place=float((rs["_ann"] < lv["ann"]).mean()),
                       above_rnd_median=bool(lv["ann"] > rs["rnd_median"]), d_rnd=c["d_ret"], d_rnd_lo=c["d_ret_lo"], d_rnd_hi=c["d_ret_hi"],
                       d_rnd_mde=c["mde"], mdd_vs_rnd=lv["mdd"] - rs["rnd_mdd_mean"])
            if not hold:
                row.update(place_front=float((rs["_af"] < lv["ann_front"]).mean()), place_back=float((rs["_ab"] < lv["ann_back"]).mean()),
                           d_rnd_front=lv["ann_front"] - rs["rnd_mean_front"], d_rnd_back=lv["ann_back"] - rs["rnd_mean_back"])
            store[f"rndann_{arm}"] = rs["_ann"]
            store[f"rndmean_{arm}"] = rs["_mean_r"]
        # ---- 가장 많이 번 종목 / 세 종목을 지우고 다시(보류 계좌만)
        if hold and res["trades"]:
            by = pd.DataFrame(res["trades"]).groupby("ticker")["pnl"].sum().sort_values(ascending=False)
            for nm, ban in (("ex1", set(by.index[:1])), ("ex3", set(by.index[:3]))):
                r2 = M.run_x(AL.B0, PL.list_picks(cut(deep, exclude=ban)))
                rr2 = np.diff(np.log(r2["equity"]))
                a2 = AL.ann(rr2, M.spy)
                row.update({f"{nm}_ann": a2, f"{nm}_mdd": AL.mdd_of(rr2)})
                if rs is not None:
                    row.update({f"{nm}_place": float((rs["_ann"] < a2).mean()), f"{nm}_above_rnd_median": bool(a2 > rs["rnd_median"])})
                store[f"r_{arm}__{nm}"] = rr2
        store[f"r_{arm}"] = r
        rows.append(row)
        print(f"  [{mk} {part} {line}] {arm}: 연 {lv['ann'] * 100:+.2f}% · 낙폭 {lv['mdd'] * 100:.1f}% · 포지션 {res['n_pos']}"
              + (f" · 무작위 평균 {rs['rnd_mean'] * 100:+.2f}% · 자리 {row['place'] * 100:.0f}%" if rs is not None else "")
              + (f" · 1종목 제외 {row.get('ex1_ann', np.nan) * 100:+.2f}%" if hold else "") + f" · {time.time() - t0:.0f}s", flush=True)
    # ---- 지금의 방식 · 지수와의 차이
    rb = ranked[BASE]
    for row in rows:
        r = ranked[row["arm"]]
        c = AL.boot_contrast(r, rb, M.boot_mat(), M.spy)
        ci = AL.boot_contrast(r, idx_r, M.boot_mat(), M.spy)
        row.update(d_base=c["d_ret"], d_base_lo=c["d_ret_lo"], d_base_hi=c["d_ret_hi"], d_base_mde=c["mde"], d_mdd_base=c["d_mdd"],
                   d_idx=ci["d_ret"], d_idx_lo=ci["d_ret_lo"], d_idx_hi=ci["d_ret_hi"])
        if hold and f"r_{row['arm']}__ex1" in store and f"r_{BASE}__ex1" in store:
            row["ex1_d_base_ex1"] = AL.ann(store[f"r_{row['arm']}__ex1"] - store[f"r_{BASE}__ex1"], M.spy)
    out = {"accounts": rows, "trades": trades}
    # ---- 묶음 계좌(전액 투자 · 동일가중 · 손절 없음)
    srows = []
    if hold:
        sl = {}
        for nm, lists in ([(a, tops[a]) for a in arms] + [(f"POOL_F_{u}", pools.get(u) or PL.pools_by_date(f, SL.umask(dd, u) & ok, nk)) for u in ("NC", "U50", "UALL")]
                          + [("POOL_P_UALL", PL.pools_by_date(f, f["gate"].to_numpy(bool), nk))]):
            s = M.sleeves(lists, stop_k=None, weight="ew")
            sl[nm] = np.diff(np.log(s["equity"]))
            store[f"sleeve_{nm}"] = sl[nm]
        for nm, r in sl.items():
            lv = level(AL, M, r, False)
            rec = {"market": mk, "part": part, "line": line, "sleeve": nm, **lv, "idx_ann": idx_lv["ann"], "idx_mdd": idx_lv["mdd"]}
            for tag, other in (("idx", idx_r), ("allP", sl["POOL_P_UALL"])):
                c = AL.boot_contrast(r, other, M.boot_mat(), M.spy)
                rec.update({f"d_{tag}": c["d_ret"], f"d_{tag}_lo": c["d_ret_lo"], f"d_{tag}_hi": c["d_ret_hi"]})
            if nm in arms:
                c = AL.boot_contrast(r, sl[f"POOL_F_{arms[nm][0]}"], M.boot_mat(), M.spy)
                rec.update(d_pool=c["d_ret"], d_pool_lo=c["d_ret_lo"], d_pool_hi=c["d_ret_hi"], d_pool_mde=c["mde"])
            srows.append(rec)
    out["sleeves"] = srows
    # ---- 필터 변형: 무작위 계좌(15종목)끼리
    vrows = []
    if not hold:
        res, sm = {}, {}
        for u in VARIANTS:
            pl = PL.pools_by_date(f, SL.umask(dd, u) & ok, nk)
            res[u] = PL.run_accounts(M, pl, seeds)
            sm[u] = PL.acct_summary(M, res[u])
            n = np.array([len(p) for p in pl])
            vrows.append({"market": mk, "line": line, "kind": "level", "a": u, "b": "", "pool_mean": float(n.mean()), "pool_min": int(n.min()),
                          **{k: v for k, v in sm[u].items() if not k.startswith("_")}, "idx_ann": idx_lv["ann"]})
            store[f"var_{u}_ann"] = sm[u]["_ann"]
            store[f"var_{u}_mean"] = res[u]["A"].mean(axis=0, dtype=np.float64)
            print(f"  [{mk} full {line}] 무작위 {u}: 풀 {n.mean():.0f} · 평균 {sm[u]['ann_mean'] * 100:+.2f}% (앞 {sm[u]['ann_front'] * 100:+.2f} / 뒤 {sm[u]['ann_back'] * 100:+.2f}) · {time.time() - t0:.0f}s", flush=True)
        for u in VARIANTS[1:]:
            c = PL.acct_contrast(M, res[u], res["U50"], sm[u], sm["U50"], mdd_seeds=200)
            vrows.append({"market": mk, "line": line, "kind": "contrast", "a": u, "b": "U50", **c})
    out["variants"] = vrows
    np.savez_compressed(SL.sel_dir(data, mk) / f"acct_{part}_{line}.npz", **store)
    M._paths.clear()
    return out


def merge_out(fp, df: pd.DataFrame, keys: list[str]) -> None:
    """같은 (keys) 값의 옛 줄을 지우고 덧붙인다(줄·부분을 나눠 돌릴 수 있게)."""
    if not len(df):
        return
    if fp.exists():
        old = pd.read_csv(fp, dtype={"ticker": str})
        k_new = set(map(tuple, df[keys].astype(str).to_numpy()))
        old = old[[tuple(x) not in k_new for x in old[keys].astype(str).to_numpy()]]
        df = pd.concat([old, df], ignore_index=True)
    df.round(6).to_csv(fp, index=False)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--market", required=True, choices=SL.MARKETS)
    ap.add_argument("--data", default=None)
    ap.add_argument("--seeds", type=int, default=1000)
    ap.add_argument("--lines", nargs="+", default=list(SL.LINES))
    ap.add_argument("--part", nargs="+", default=["hold", "full"], choices=["hold", "full"])
    args = ap.parse_args()
    mk = args.market
    data = SL.data_dir(args.data)
    PL = SL.lib(mk)
    import attr_lib as AL
    import tmsim_core as C

    members = SL.comp_members()
    t0 = time.time()
    _a, series = PL.load_series(data)
    del _a
    M = PL.PMarket(series) if mk == "KR" else PL.make_market(series)
    print(f"[{mk}] 시세 {len(series)}종목 · 합성 {members} · {time.time() - t0:.0f}s", flush=True)
    for line in args.lines:
        f = SL.add_composites(SL.load_panel(data, mk, line, with_tgt=False), members)
        for part in args.part:
            o = run_part(mk, data, PL, AL, C, M, f, line, part, members, args.seeds, t0)
            merge_out(SL.EXP / f"select_acct_{part}_{mk}.csv", pd.DataFrame(o["accounts"]), ["part", "line"])
            merge_out(SL.EXP / f"select_acct_trades_{mk}.csv", pd.DataFrame(o["trades"]), ["part", "line"])
            merge_out(SL.EXP / f"select_sleeves_{mk}.csv", pd.DataFrame(o["sleeves"]), ["part", "line"])
            merge_out(SL.EXP / f"select_variants_{mk}.csv", pd.DataFrame(o["variants"]), ["line"])
            print(f"[{mk}] {line} {part} 끝 · {time.time() - t0:.0f}s", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
