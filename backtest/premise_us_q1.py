#!/usr/bin/env python3
"""premise_us_q1.py — 전제 검증(미국) Q1: 모집단만 바꾼 효과(순위 없음). 사전 등록 §5 Q1. 네트워크 없음.

  python backtest/premise_us_q1.py --data <큰 자료 폴더> [--gates G1 G2] [--lines me d08 d15 d22] [--seeds 1000] [--part a b cohort]

(a) 묶음 계좌: 매달 그 모집단의 풀을 같은 금액으로 사서 250거래일 든 묶음들에 돈을 똑같이 나눈 계좌(비용 0, 손절 없음).
    지수(S&P 500 총수익)와 전 종목 동일가중(UALL) 대비. (cohort) 신호일별 60·120·250거래일 수익의 평균·중앙값.
(b) 무작위 계좌: 풀에서 15종목씩 뽑아 운영 규칙 전체로 돌린 계좌 --seeds 개. U50 과의 차이 D 와 달 블록 범위.

출력: exports/premise_us_q1a_sleeves.csv · premise_us_q1a_contrasts.csv · premise_us_q1a_cohorts.csv · premise_us_q1a_cohort_contrasts.csv
      exports/premise_us_q1b_accounts.csv · premise_us_q1b_contrasts.csv
      <data>/us_panel/q1b_<게이트>_<줄>.npz (모집단별 시드 평균의 일별 로그수익과 시드별 연 수익 — 표·판정·민감도가 다시 읽는다)
"""
from __future__ import annotations

import argparse
import time

import numpy as np
import pandas as pd

import premise_us_lib as PL

GATE_COL = {"G1": "gate", "G2": "gate_f"}
U_ORDER = ["U50", "U30", "U10", "U0", "NC", "UALL"]
SUBS = [("front", PL.PERIODS[0][1], PL.PERIODS[0][2]), ("back", PL.PERIODS[1][1], PL.PERIODS[1][2])]


def contrast_rows(AL, M, ra, rb, base: dict) -> list[dict]:
    """a − b 의 일별 로그수익 차이: 전체·앞·뒤(범위 포함)·2020년·2020년 제외(값만)."""
    rows = []
    c = AL.boot_contrast(ra, rb, M.boot_mat(), M.spy)
    rows.append({**base, "period": "all", "d": c["d_ret"], "lo": c["d_ret_lo"], "hi": c["d_ret_hi"], "se": c["d_ret_se"], "mde": c["mde"],
                 "d_mdd": c["d_mdd"]})
    for tag, lo, hi in SUBS:
        m = PL.sub_mask(M.ddates, lo, hi)
        cc = AL.boot_contrast(ra[m], rb[m], None, M.spy)
        bb = AL.boot_contrast(ra, rb, M.sub_boot_mat(lo, hi), M.spy)
        rows.append({**base, "period": tag, "d": cc["d_ret"], "lo": bb["d_ret_lo"], "hi": bb["d_ret_hi"], "se": bb["d_ret_se"], "mde": bb["mde"],
                     "d_mdd": cc["d_mdd"]})
    m20 = PL.sub_mask(M.ddates, PL.Y2020[1], PL.Y2020[2])
    rows.append({**base, "period": "y2020", "d": AL.ann((ra - rb)[m20], M.spy)})
    rows.append({**base, "period": "ex2020", "d": AL.ann((ra - rb)[~m20], M.spy)})
    return rows


def part_a(AL, M, f, line: str, gate: str, pools: dict) -> tuple[list, list]:
    M._paths = PL.BoundedDict(1)
    tr = M.bench_tr[M.d0:]
    r_idx = np.diff(np.log(tr))
    lv = AL.level_metrics(tr / tr[0], M.ddates, M.spy)
    m20 = PL.sub_mask(M.ddates, PL.Y2020[1], PL.Y2020[2])
    mf, mb = M.front_back()

    def lvl(r):
        return {"ann_front": AL.ann(r[mf], M.spy), "ann_back": AL.ann(r[mb], M.spy), "ann_2020": AL.ann(r[m20], M.spy), "ann_ex2020": AL.ann(r[~m20], M.spy)}
    sl_rows = [{"line": line, "gate": gate, "universe": "INDEX_TR", "ann_log": lv["ann_log"], "cagr": lv["cagr"], "mdd": lv["mdd"], "vol": lv["vol"],
                "invested": 1.0, "n_pos": 0, "n_sleeves": 0, **lvl(r_idx)}]
    R = {}
    for u in U_ORDER:
        t0 = time.time()
        sl = M.sleeves(pools[u], stop_k=None)
        r = np.diff(np.log(sl["equity"]))
        R[u] = r
        l2 = AL.level_metrics(sl["equity"], M.ddates, M.spy)
        sl_rows.append({"line": line, "gate": gate, "universe": u, "ann_log": l2["ann_log"], "cagr": l2["cagr"], "mdd": l2["mdd"], "vol": l2["vol"],
                        "invested": float(sl["invested"].mean()), "n_pos": sl["n_pos"], "n_sleeves": sl["n_sleeves"], **lvl(r)})
        print(f"    (a) {line} {gate} {u}: 연 {l2['ann_log'] * 100:+.2f}% · 낙폭 {l2['mdd'] * 100:.1f}% · {time.time() - t0:.0f}s", flush=True)
    ct = []
    for u in U_ORDER:
        if u != "U50":
            ct += contrast_rows(AL, M, R[u], R["U50"], {"line": line, "gate": gate, "a": u, "b": "U50"})
        if u != "UALL":
            ct += contrast_rows(AL, M, R[u], R["UALL"], {"line": line, "gate": gate, "a": u, "b": "UALL"})
        ct += contrast_rows(AL, M, R[u], r_idx, {"line": line, "gate": gate, "a": u, "b": "INDEX_TR"})
    M._paths = PL.BoundedDict(150_000)
    return sl_rows, ct


def part_b(AL, M, line: str, gate: str, pools: dict, seeds: int, data) -> tuple[list, list]:
    M._paths = PL.BoundedDict(150_000)
    res, summ = {}, {}
    acct, ct = [], []
    for u in U_ORDER:
        t0 = time.time()
        res[u] = PL.run_accounts(M, pools[u], seeds)
        summ[u] = PL.acct_summary(M, res[u])
        n_small = sum(1 for pl in pools[u] if len(pl) < PL.SMALL_POOL)
        acct.append({"line": line, "gate": gate, "universe": u, "seeds": seeds, "pool_mean": float(np.mean([len(pl) for pl in pools[u]])),
                     "pool_min": int(min(len(pl) for pl in pools[u])), "small_pool_dates": n_small,
                     **{k: v for k, v in summ[u].items() if not k.startswith("_")}})
        print(f"    (b) {line} {gate} {u}: 평균 연 {summ[u]['ann_mean'] * 100:+.2f}% (앞 {summ[u]['ann_front'] * 100:+.2f} / 뒤 {summ[u]['ann_back'] * 100:+.2f}) · "
              f"낙폭 {summ[u]['mdd_mean'] * 100:.1f}% · 손절 {summ[u]['stop_share'] * 100:.0f}% · 투자 {summ[u]['invested'] * 100:.0f}% · {time.time() - t0:.0f}s", flush=True)
    for u in U_ORDER:
        if u == "U50":
            continue
        c = PL.acct_contrast(M, res[u], res["U50"], summ[u], summ["U50"])
        ct.append({"line": line, "gate": gate, "a": u, "b": "U50", **c})
    np.savez_compressed(data / "us_panel" / f"q1b_{gate}_{line}.npz",
                        **{f"mean_{u}": res[u]["A"].mean(axis=0, dtype=np.float64) for u in U_ORDER},
                        **{f"ann_{u}": summ[u]["_ann"] for u in U_ORDER}, **{f"mdd_{u}": summ[u]["_mdd"] for u in U_ORDER},
                        **{f"npos_{u}": res[u]["n_pos"] for u in U_ORDER}, **{f"nstop_{u}": res[u]["n_stop"] for u in U_ORDER},
                        **{f"nclosed_{u}": res[u]["n_closed"] for u in U_ORDER})
    return acct, ct


def part_cohort(AL, data, line: str) -> tuple[list, list]:
    f = PL.load_feat(data, line, with_tgt=True)
    dd = f["dd"].to_numpy()
    rows, ct = [], []
    for setname, mask in (("panel", np.ones(len(f), dtype=bool)), ("G1", f["gate"].to_numpy()), ("G2", f["gate_f"].to_numpy())):
        per = {}
        for u in U_ORDER:
            g = f[mask & PL.universe_mask(dd, u)]
            for h in PL.HZ:
                a = g.groupby("date").agg(mean=(f"c2c_{h}", "mean"), med=(f"c2c_{h}", "median"), idx=(f"idx_{h}", "mean"), n=(f"c2c_{h}", "count"),
                                          cut=(f"cut_{h}", "mean"))
                a = a[a["n"] > 0]
                per[(u, h)] = a
                pm = PL.period_of_dates(a.index)
                for pn, m in pm.items():
                    x = a[m]
                    if not len(x):
                        continue
                    bm = AL.boot_mean((x["mean"] - x["idx"]).to_numpy())
                    rows.append({"line": line, "set": setname, "universe": u, "h": h, "period": pn, "dates": int(len(x)), "avg_n": float(x["n"].mean()),
                                 "mean": float(x["mean"].mean()), "median": float(x["med"].mean()), "index": float(x["idx"].mean()),
                                 "mean_vs_index": bm["mean"], "mvi_lo": bm["lo"], "mvi_hi": bm["hi"],
                                 "median_vs_index": float((x["med"] - x["idx"]).mean()), "cut_share": float(x["cut"].mean())})
        for u in U_ORDER:
            if u == "U50":
                continue
            for h in PL.HZ:
                a, b = per[(u, h)], per[("U50", h)]
                j = a.join(b, how="inner", lsuffix="_a", rsuffix="_b")
                pm = PL.period_of_dates(j.index)
                for pn, m in pm.items():
                    x = j[m]
                    if not len(x):
                        continue
                    d1 = PL.boot_mean_diff(x["mean_a"].to_numpy(), x["mean_b"].to_numpy())
                    d2 = PL.boot_mean_diff(x["med_a"].to_numpy(), x["med_b"].to_numpy())
                    ct.append({"line": line, "set": setname, "a": u, "b": "U50", "h": h, "period": pn, "dates": d1["n"], "d_mean": d1["d"], "lo": d1["lo"],
                               "hi": d1["hi"], "share_dates_a_ahead": d1["share_pos"], "d_median": d2["d"], "med_lo": d2["lo"], "med_hi": d2["hi"],
                               "share_dates_a_ahead_median": d2["share_pos"]})
    return rows, ct


def merge_out(path, new: pd.DataFrame, keys: list[str]) -> None:
    """같은 (줄, 게이트 …) 조합의 옛 줄을 새 줄로 바꿔 쓴다(줄·게이트를 나눠 돌려도 파일이 합쳐지게)."""
    if path.exists():
        old = pd.read_csv(path)
        done = set(map(tuple, new[keys].drop_duplicates().to_numpy().tolist()))
        old = old[[tuple(x) not in done for x in old[keys].to_numpy().tolist()]]
        new = pd.concat([old, new], ignore_index=True)
    new.to_csv(path, index=False)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=None)
    ap.add_argument("--gates", nargs="+", default=["G1", "G2"])
    ap.add_argument("--lines", nargs="+", default=list(PL.LINES))
    ap.add_argument("--seeds", type=int, default=1000)
    ap.add_argument("--part", nargs="+", default=["a", "b", "cohort"])
    args = ap.parse_args()
    import attr_lib as AL

    data = PL.data_dir(args.data)
    t0 = time.time()
    if "cohort" in args.part:
        R, Cc = [], []
        for line in args.lines:
            r, c = part_cohort(AL, data, line)
            R += r
            Cc += c
            print(f"  cohort {line} · {time.time() - t0:.0f}s", flush=True)
        merge_out(PL.EXP / "premise_us_q1a_cohorts.csv", pd.DataFrame(R), ["line"])
        merge_out(PL.EXP / "premise_us_q1a_cohort_contrasts.csv", pd.DataFrame(Cc), ["line"])
    if "a" in args.part or "b" in args.part:
        allb, series = PL.load_series(data)
        del allb
        M = PL.make_market(series)
        for line in args.lines:
            f = PL.load_feat(data, line)
            M.set_line(line)
            dd = f["dd"].to_numpy()
            for gate in args.gates:
                g = f[GATE_COL[gate]].to_numpy()
                pools = {u: PL.pools_by_date(f, PL.universe_mask(dd, u) & g, len(M.dates)) for u in U_ORDER}
                if "a" in args.part:
                    sl, ct = part_a(AL, M, f, line, gate, pools)
                    merge_out(PL.EXP / "premise_us_q1a_sleeves.csv", pd.DataFrame(sl), ["line", "gate"])
                    merge_out(PL.EXP / "premise_us_q1a_contrasts.csv", pd.DataFrame(ct), ["line", "gate"])
                if "b" in args.part:
                    ac, ct = part_b(AL, M, line, gate, pools, args.seeds, data)
                    merge_out(PL.EXP / "premise_us_q1b_accounts.csv", pd.DataFrame(ac), ["line", "gate"])
                    merge_out(PL.EXP / "premise_us_q1b_contrasts.csv", pd.DataFrame(ct), ["line", "gate"])
                print(f"  {line} {gate} 끝 · {time.time() - t0:.0f}s", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
