#!/usr/bin/env python3
"""premise_q1.py — 전제 검증(한국 1부) Q1·규모 통제: 모집단만 바꾼 효과(순위 없음). 사전 등록 §5.

  python backtest/premise_q1.py --data <큰 자료 폴더> [--lines me d08 d15 d22] [--seeds 1000]

(a) 묶음 계좌(전액 투자·동일가중·손절 없음·비용 0): 모집단별 연 수익·낙폭, 지수·전 종목 동일가중·U50 대비.
    보조: 신호일 종가 → 60·120·250거래일 뒤 종가의 동일가중 평균(코호트).
(b) 운영 규칙 전체로 돌린 무작위 계좌(모집단 × 줄 × 시드): 수준, U50 대비 차이와 달 블록 범위, 앞선 시드의 비율.
(c) 규모 통제: 게이트를 통과한 전 종목을 신호일마다 20봉 중앙 거래대금으로 3등분(참고: 수정종가 × 지금의 주식수로도).

출력: exports/premise_q1a_sleeves.csv · premise_q1a_contrasts.csv · premise_q1a_cohorts.csv
      exports/premise_q1b_accounts.csv · premise_q1b_contrasts.csv · premise_pools.csv
      <data>/kr_panel/q1/<줄>.npz (일별 곡선과 시드별 값)
"""
from __future__ import annotations

import argparse
import time

import numpy as np
import pandas as pd

import premise_lib as PL
from premise_lib import AL

US = list(PL.UNIVERSES)
TERC_U = ("U50", "U30", "NC")


def period_contrast(M: PL.PMarket, ra: np.ndarray, rb: np.ndarray) -> dict:
    c = AL.boot_contrast(ra, rb, M.boot_mat(), M.spy)
    out = {"d": c["d_ret"], "d_lo": c["d_ret_lo"], "d_hi": c["d_ret_hi"], "d_se": c["d_ret_se"], "mde": c["mde"],
           "d_mdd": c["d_mdd"], "d_mdd_lo": c["d_mdd_lo"], "d_mdd_hi": c["d_mdd_hi"]}
    for _nm, lo, hi in PL.PERIODS:
        tag = "front" if lo < "2024" else "back"
        m = AL.sub_mask(M.ddates, lo, hi)
        cc = AL.boot_contrast(ra, rb, M.sub_boot_mat(lo, hi), M.spy)
        out.update({f"d_{tag}": AL.ann((ra - rb)[m], M.spy), f"d_{tag}_lo": cc["d_ret_lo"], f"d_{tag}_hi": cc["d_ret_hi"]})
    return out


def levels(M: PL.PMarket, r: np.ndarray) -> dict:
    mf, mb = M.front_back()
    return {"ann": AL.ann(r, M.spy), "cagr": float(np.expm1(AL.ann(r, M.spy))), "mdd": AL.mdd_of(r),
            "ann_front": AL.ann(r[mf], M.spy), "ann_back": AL.ann(r[mb], M.spy), "vol": float(r.std(ddof=1) * np.sqrt(M.spy))}


def terciles(f: pd.DataFrame, col: str, base: np.ndarray) -> np.ndarray:
    """신호일마다 base 인 행을 col 의 크기로 3등분(0 = 작은 쪽). base 가 아니거나 값이 없으면 −1."""
    z = np.full(len(f), -1, dtype=int)
    sub = f[base & f[col].notna().to_numpy()]
    for _k, g in sub.groupby("k"):
        r = g[col].rank(method="first").to_numpy()
        z[g.index.to_numpy()] = np.minimum((r - 1) * 3 // len(g), 2).astype(int)
    return z


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=None)
    ap.add_argument("--lines", nargs="+", default=list(PL.LINES))
    ap.add_argument("--seeds", type=int, default=1000)
    ap.add_argument("--tag", default="")
    args = ap.parse_args()
    data = PL.data_dir(args.data)
    out_dir = data / "kr_panel" / "q1"
    out_dir.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    _allb, series = PL.load_series(data)
    del _allb
    M = PL.PMarket(series)
    sl_rows, slc_rows, ac_rows, acc_rows, pool_rows, co_rows = [], [], [], [], [], []
    for line in args.lines:
        f = PL.load_feat(data, line, with_fund=True, with_tgt=True).reset_index(drop=True)
        M.set_line(line)
        nk = len(M.dates)
        dd, gate, eng = f["dd"].to_numpy(), f["gate"].to_numpy(), f["eng_ok"].to_numpy()
        um = {u: PL.universe_mask(dd, u) for u in US}
        f["tz"] = terciles(f, "turnover20", gate)
        f["mz"] = terciles(f, "mcap_proxy", gate)
        idx_r = np.diff(np.log(M.bench[M.d0:]))
        save = {"dates": M.ddates.astype("datetime64[ns]").astype(np.int64), "idx_r": idx_r}
        tag = {"line": line}
        # ------------------------------------------------------------ 풀의 크기
        for u in US:
            for nm, m in (("gated", gate & um[u]), ("ungated", eng & um[u]), ("panel", um[u])):
                n = f[m].groupby("k").size().reindex(range(nk), fill_value=0)
                pool_rows.append({**tag, "universe": u, "pool": nm, "mean": float(n.mean()), "min": int(n.min()), "median": float(n.median()),
                                  "small_dates": int((n < PL.SMALL_POOL).sum()), "dates": nk,
                                  "delisted_share": float((f.loc[m, "status"] == "delisted").mean()) if m.any() else np.nan,
                                  "closeonly_excluded": int((um[u] & ~eng).sum())})
        for u in TERC_U:
            for zc in ("tz", "mz"):
                for z in range(3):
                    n = f[gate & um[u] & (f[zc].to_numpy() == z)].groupby("k").size().reindex(range(nk), fill_value=0)
                    pool_rows.append({**tag, "universe": u, "pool": f"{zc}{z}", "mean": float(n.mean()), "min": int(n.min()),
                                      "median": float(n.median()), "small_dates": int((n < PL.SMALL_POOL).sum()), "dates": nk})
        # ------------------------------------------------------------ (a) 묶음 계좌
        sl = {}
        for pname, base in (("gated", gate), ("ungated", eng)):
            for u in US:
                pools = PL.pools_by_date(f, base & um[u], nk)
                s = M.sleeves(pools, None)
                r = np.diff(np.log(s["equity"]))
                sl[(pname, u)] = r
                save[f"sl_{pname}_{u}"] = r
                sl_rows.append({**tag, "pool": pname, "universe": u, **levels(M, r), "n_pos": s["n_pos"]})
            sl_rows.append({**tag, "pool": pname, "universe": "IDX", **levels(M, idx_r), "n_pos": 0})
            for u in US:
                for ref in ("U50", "UALL", "IDX"):
                    if u == ref:
                        continue
                    rb = idx_r if ref == "IDX" else sl[(pname, ref)]
                    slc_rows.append({**tag, "pool": pname, "a": u, "b": ref, **period_contrast(M, sl[(pname, u)], rb)})
        M._paths.clear()
        print(f"  [{line}] 묶음 계좌 끝 · {time.time() - t0:.0f}s", flush=True)
        # ------------------------------------------------------------ (a 보조) 코호트 전향수익
        for pname, base in (("gated", gate), ("panel", np.ones(len(f), dtype=bool))):
            for h in PL.HZ:
                col = f"c2c_{h}"
                g = {u: f[base & um[u]].groupby("k")[col].mean().reindex(range(nk)) for u in US}
                gi = f.groupby("k")[f"idx_{h}"].first().reindex(range(nk))
                dts = pd.Series(M.dates)
                for sl_name, sel in (("전체", np.ones(nk, dtype=bool)), ("앞", (dts <= "2024-12-31").to_numpy()), ("뒤", (dts > "2024-12-31").to_numpy())):
                    for u in US + ["IDX"]:
                        v = (gi if u == "IDX" else g[u]).to_numpy()[sel]
                        co_rows.append({**tag, "pool": pname, "h": h, "slice": sl_name, "kind": "level", "item": u, **AL.boot_mean(v)})
                    for a, b in [(u, "U50") for u in US if u != "U50"] + [(u, "UALL") for u in US if u != "UALL"] + [("UALL", "IDX"), ("U50", "IDX")]:
                        va = g[a].to_numpy()
                        vb = gi.to_numpy() if b == "IDX" else g[b].to_numpy()
                        d = (va - vb)[sel]
                        ok = np.isfinite(d)
                        co_rows.append({**tag, "pool": pname, "h": h, "slice": sl_name, "kind": "contrast", "item": f"{a} − {b}", **AL.boot_mean(d),
                                        "share_pos": float((d[ok] > 0).mean()) if ok.any() else np.nan})
                # 규모 3등분 안에서: NC − U50, U30 − U50 (게이트 풀만)
                if pname == "gated":
                    for zc in ("tz", "mz"):
                        for z in range(3):
                            zm = f[zc].to_numpy() == z
                            gz = {u: f[base & um[u] & zm].groupby("k")[col].mean().reindex(range(nk)) for u in TERC_U}
                            for sl_name, sel in (("전체", np.ones(nk, dtype=bool)), ("앞", (dts <= "2024-12-31").to_numpy()), ("뒤", (dts > "2024-12-31").to_numpy())):
                                for a in ("NC", "U30"):
                                    d = (gz[a].to_numpy() - gz["U50"].to_numpy())[sel]
                                    ok = np.isfinite(d)
                                    co_rows.append({**tag, "pool": f"{zc}{z}", "h": h, "slice": sl_name, "kind": "contrast", "item": f"{a} − U50",
                                                    **AL.boot_mean(d), "share_pos": float((d[ok] > 0).mean()) if ok.any() else np.nan})
        # ------------------------------------------------------------ (b) 무작위 계좌
        res, sm = {}, {}
        sets = [(u, gate & um[u]) for u in US]
        fg = f["f_fund4"].to_numpy() & ~f["f_distress"].to_numpy()
        sets.append(("U50F", gate & um["U50"] & fg))                   # 새 패널의 U50 가운데 재무 게이트를 통과한 것(앞선 검증과 잇기)
        for zc in ("tz", "mz"):
            for z in range(3):
                for u in TERC_U:
                    sets.append((f"{u}_{zc}{z}", gate & um[u] & (f[zc].to_numpy() == z)))
        for name, m in sets:
            pools = PL.pools_by_date(f, m, nk)
            res[name] = PL.run_accounts(M, pools, args.seeds)
            sm[name] = PL.acct_summary(M, res[name])
            ac_rows.append({**tag, "set": name, **{k: v for k, v in sm[name].items() if not k.startswith("_")},
                            "idx_ann": AL.ann(idx_r, M.spy), "pool_mean": float(np.mean([len(p) for p in pools])),
                            "pool_min": int(min(len(p) for p in pools)), "small_dates": int(sum(len(p) < PL.SMALL_POOL for p in pools))})
            save[f"ac_{name}_ann"], save[f"ac_{name}_front"], save[f"ac_{name}_back"] = sm[name]["_ann"], sm[name]["_af"], sm[name]["_ab"]
            save[f"ac_{name}_mdd"], save[f"ac_{name}_mean"] = sm[name]["_mdd"], res[name]["A"].mean(axis=0, dtype=np.float64)
            print(f"    [{line}] 무작위 계좌 {name}: 평균 연 {sm[name]['ann_mean'] * 100:+.2f}% · {time.time() - t0:.0f}s", flush=True)
        for u in [x for x in US if x != "U50"] + ["U50F"]:
            acc_rows.append({**tag, "a": u, "b": "U50", "within": "전체 풀", **PL.acct_contrast(M, res[u], res["U50"], sm[u], sm["U50"])})
        for u in US:
            if u != "UALL":
                acc_rows.append({**tag, "a": u, "b": "UALL", "within": "전체 풀", **PL.acct_contrast(M, res[u], res["UALL"], sm[u], sm["UALL"], mdd_seeds=0)})
        for zc in ("tz", "mz"):
            for z in range(3):
                for u in ("NC", "U30"):
                    a, b = f"{u}_{zc}{z}", f"U50_{zc}{z}"
                    acc_rows.append({**tag, "a": u, "b": "U50", "within": f"{zc}{z}", **PL.acct_contrast(M, res[a], res[b], sm[a], sm[b], mdd_seeds=0)})
        np.savez_compressed(out_dir / f"{line}{args.tag}.npz", **save)
        del res, sm
        M._paths.clear()
        print(f"  [{line}] 끝 · {time.time() - t0:.0f}s", flush=True)
    sfx = args.tag
    pd.DataFrame(sl_rows).round(6).to_csv(PL.EXP / f"premise_q1a_sleeves{sfx}.csv", index=False)
    pd.DataFrame(slc_rows).round(6).to_csv(PL.EXP / f"premise_q1a_contrasts{sfx}.csv", index=False)
    pd.DataFrame(co_rows).round(6).to_csv(PL.EXP / f"premise_q1a_cohorts{sfx}.csv", index=False)
    pd.DataFrame(ac_rows).round(6).to_csv(PL.EXP / f"premise_q1b_accounts{sfx}.csv", index=False)
    pd.DataFrame(acc_rows).round(6).to_csv(PL.EXP / f"premise_q1b_contrasts{sfx}.csv", index=False)
    pd.DataFrame(pool_rows).round(4).to_csv(PL.EXP / f"premise_pools{sfx}.csv", index=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
