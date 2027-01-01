#!/usr/bin/env python3
"""struct_agg.py — struct_run.py 가 캐시에 쓴 계좌 결과를 표로 모은다: 줄마다 수준·기준 대비 차이·무작위 분포,
줄 전체에서의 부호, 등급. 시세는 읽지 않는다(메모리 가볍다).

  python backtest/struct_agg.py                 # KR + US, 약 3분

출력(exports/): struct_line_meta.csv(줄의 달력·풀·B0) · struct_levels.csv · struct_random.csv · struct_contrasts.csv ·
  struct_lines.csv(설계마다 줄 전체의 부호·범위) · struct_verdicts.json · struct_summary.json ·
  struct_equity_{KR,US}.csv · struct_trades_{KR,US}.csv(주 줄)
등급의 조건은 사전 등록 수정 1(exports/struct_prereg_amendment_2027-01-01.md) §2 그대로다.
부트스트랩 범위는 월말 두 줄에서만 낸다(수정 1 §1.2).
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

import tmsim_core as C  # noqa: E402
import struct_core as S  # noqa: E402
import struct_designs as SD  # noqa: E402
from struct_run import CACHE  # noqa: E402

EXP = S.EXP
REENTRY = ("NORE60", "NORE120")
CASHF = ("CASH_R3", "CASH_IDX", "CASH_IDX_MA")
BOOT_KEYS = ("d_ret_lo", "d_ret_hi", "d_ret_se", "mde", "p_pos", "d_mdd_lo", "d_mdd_hi")


class Boot:
    """tmsim_core.boot_contrast / boot_level 과 같은 재표본·같은 통계를 행렬 연산으로 계산한다. 다른 점은 연 환산의 분모 하나다:
    저쪽은 252일 고정, 여기는 그 줄의 실제 연 거래일 수(spy). `check()` 가 (252 ÷ spy)를 곱해 저쪽 함수와 같은 값인지 확인한다.

    재표본마다 길이가 조금씩 달라서(달마다 거래일 수가 다르다) 모자란 자리는 '수익 0'을 가리키는 위치로 채운다."""

    def __init__(self, days: list[np.ndarray], n: int, spy: float):
        self.days, self.spy = days, spy
        self.lens = np.array([len(x) for x in days], dtype=float)
        self.ix = np.full((len(days), int(self.lens.max())), n, dtype=np.int32)
        for i, x in enumerate(days):
            self.ix[i, : len(x)] = x

    def _sum_mdd(self, r: np.ndarray):
        rx = np.concatenate([r, [0.0]])
        tot = np.empty(len(self.ix))
        mdd = np.empty(len(self.ix))
        for a in range(0, len(self.ix), 500):
            m = rx[self.ix[a:a + 500]]
            tot[a:a + 500] = m.sum(axis=1)
            cum = np.concatenate([np.zeros((len(m), 1)), np.cumsum(m, axis=1)], axis=1)
            mdd[a:a + 500] = 1.0 - np.exp(-(np.maximum.accumulate(cum, axis=1) - cum).max(axis=1))
        return tot, mdd

    def contrast(self, ra: np.ndarray, rb: np.ndarray) -> dict:
        d = ra - rb
        ta, ma = self._sum_mdd(ra)
        tb, mb = self._sum_mdd(rb)
        dr = (ta - tb) / (self.lens / self.spy)
        dm = ma - mb
        lo, hi = np.quantile(dr, [0.025, 0.975])
        mlo, mhi = np.quantile(dm, [0.025, 0.975])
        se = float(dr.std(ddof=1))
        return {"d_ret": float(d.sum() / (len(d) / self.spy)), "d_ret_lo": float(lo), "d_ret_hi": float(hi), "d_ret_se": se,
                "mde": 2.8 * se, "p_pos": float((dr > 0).mean()),
                "d_mdd": C.mdd_from_logret(ra) - C.mdd_from_logret(rb), "d_mdd_lo": float(mlo), "d_mdd_hi": float(mhi)}

    def level(self, r: np.ndarray) -> dict:
        t, m = self._sum_mdd(r)
        a = t / (self.lens / self.spy)
        return {"ann_log_lo": float(np.quantile(a, 0.025)), "ann_log_hi": float(np.quantile(a, 0.975)),
                "mdd_lo": float(np.quantile(m, 0.025)), "mdd_hi": float(np.quantile(m, 0.975))}

    def check(self, ra: np.ndarray, rb: np.ndarray) -> float:
        a, b = self.contrast(ra, rb), C.boot_contrast(ra, rb, self.days)
        k = 252.0 / self.spy
        scale = {"d_ret": k, "d_ret_lo": k, "d_ret_hi": k, "d_ret_se": k, "mde": k}
        return float(max(abs(a[x] * scale.get(x, 1.0) - b[x]) for x in a))


def load(mk: str, line: str, name: str):
    d = CACHE / mk / line
    return dict(np.load(d / f"{name}.npz")), json.loads((d / f"{name}.json").read_text(encoding="utf-8"))


def run_line(mk: str, line: str, names: list[str], designs: dict) -> dict:
    d = CACHE / mk / line
    L = dict(np.load(d / "_line.npz"))
    lm = json.loads((d / "_line.json").read_text(encoding="utf-8"))
    dates = L["dates"].astype("datetime64[ns]")
    nr = len(dates) - 1
    years, spy = lm["years"], lm["sessions_per_year"]
    m_front, m_back = S.sub_masks(dates, S.SPLIT[mk])
    do_boot = line in S.BOOT_LINES
    BT = None
    if do_boot:
        BT = Boot(C.Market.boot_days(SimpleNamespace(cp=[int(x) for x in L["cp"]], nd=nr + 1)), nr, spy)
    idx_eq = L["idx_eq"]
    r_idx = C.logret(idx_eq)
    data = {n: load(mk, line, n) for n in names}
    boot_check = BT.check(C.logret(data["B0"][0]["ranked_eq"]), r_idx) if do_boot else float("nan")
    nanboot = {k: np.nan for k in BOOT_KEYS}

    def ann(r, m=None):
        if m is not None:
            r = r[m]
        return float(r.sum() / (len(r) / spy))

    def lvl(eq):
        r = C.logret(eq)
        mdd = C.mdd_from_logret(r)
        cagr = float((eq[-1] / eq[0]) ** (1.0 / years) - 1.0)
        return {"total": float(eq[-1] / eq[0] - 1.0), "cagr": cagr, "ann_log": ann(r), "vol": float(r.std(ddof=1) * np.sqrt(spy)),
                "mdd": mdd, "years": years, "calmar": cagr / mdd if mdd > 0 else np.nan,
                "front_ann_log": ann(r, m_front), "back_ann_log": ann(r, m_back),
                "front_mdd": C.mdd_from_logret(r[m_front]), "back_mdd": C.mdd_from_logret(r[m_back]),
                **(BT.level(r) if do_boot else {"ann_log_lo": np.nan, "ann_log_hi": np.nan, "mdd_lo": np.nan, "mdd_hi": np.nan})}

    key = {"market": mk, "line": line}
    lv_idx = lvl(idx_eq)
    levels = [{**key, "design": "INDEX", "family": "기준", "label": "지수 보유", **lv_idx}]
    randoms, contrasts = [], []
    for n in names:
        z, meta = data[n]
        ds = designs[n]
        r = C.logret(z["ranked_eq"])
        lv = lvl(z["ranked_eq"])
        closed = sum(v for kk, v in meta["kinds"].items() if kk != "open")
        rec = {**key, "design": n, "family": ds.family, "label": ds.label, **lv,
               "invested_mean": meta["invested_mean"], "days_invested": meta["days_invested"], "n_pos": meta["n_pos"],
               "pos_per_year": meta["n_pos"] / years, "n_closed": closed,
               "exit_stop": meta["kinds"].get("stop", 0), "exit_time": meta["kinds"].get("time", 0),
               "exit_tstop": meta["kinds"].get("tstop", 0), "exit_rank": meta["kinds"].get("rank", 0),
               "exit_delist": meta["kinds"].get("delist", 0), "still_open": meta["kinds"].get("open", 0),
               "stop_share": meta["kinds"].get("stop", 0) / closed if closed else np.nan,
               "n_t2": meta["n_t2"], "n_part": meta["n_part"], "hold_sessions": meta["hold_sessions"],
               "cost_per_year": (meta["cost_paid"] + meta["cost_sleeve"]) / years, "identity_gap": meta["identity_gap"],
               "min_cash": meta["min_cash"], "months_bought": meta["months_bought"], "end_regime": meta["end_regime"],
               "end_heat": meta["end_heat"], "end_full": meta["end_full"], "nobuy_heat": meta["nobuy_heat"],
               "heat_mean_when_holding": meta["heat_mean_when_holding"], "reentry_blocked": meta["reentry_blocked"],
               "reentries": meta["reentries"], "rebuy_share": meta["reentries"] / meta["n_pos"] if meta["n_pos"] else np.nan,
               "mean_r_mult": meta["mean_r_mult"],
               "gap_index": lv["ann_log"] - lv_idx["ann_log"], "gap_index_front": ann(r, m_front) - ann(r_idx, m_front),
               "gap_index_back": ann(r, m_back) - ann(r_idx, m_back),
               "matched_ann_log": ann(z["ranked_matched"]), "gap_matched": lv["ann_log"] - ann(z["ranked_matched"])}
        for smp in ("iid", "sticky"):
            a = z[f"{smp}_ann"]
            cg = np.expm1(a)
            rec[f"pctile_{smp}"] = float((cg < lv["cagr"]).mean())
            rm = z[f"{smp}_mean"]
            with np.errstate(divide="ignore", invalid="ignore"):
                cal_ratio = np.where(z[f"{smp}_mdd"] > 0, cg / z[f"{smp}_mdd"], np.nan)
                rb = np.where(z[f"{smp}_npos"] > 0, z[f"{smp}_rebuy"] / np.maximum(z[f"{smp}_npos"], 1), np.nan)
            randoms.append({**key, "design": n, "sampler": smp, "n_seeds": int(len(a)),
                            "cagr_p05": float(np.quantile(cg, .05)), "cagr_p50": float(np.quantile(cg, .5)),
                            "cagr_p95": float(np.quantile(cg, .95)), "cagr_mean": float(cg.mean()), "ann_mean": float(a.mean()),
                            "ann_front_mean": float(z[f"{smp}_ann_front"].mean()), "ann_back_mean": float(z[f"{smp}_ann_back"].mean()),
                            "mdd_p05": float(np.quantile(z[f"{smp}_mdd"], .05)), "mdd_p50": float(np.quantile(z[f"{smp}_mdd"], .5)),
                            "mdd_p95": float(np.quantile(z[f"{smp}_mdd"], .95)), "mdd_mean": float(z[f"{smp}_mdd"].mean()),
                            "mdd_front_mean": float(z[f"{smp}_mdd_front"].mean()), "mdd_back_mean": float(z[f"{smp}_mdd_back"].mean()),
                            "calmar_p50": float(np.nanmedian(cal_ratio)),
                            "invested_mean": float(z[f"{smp}_invested"].mean()), "n_pos_mean": float(z[f"{smp}_npos"].mean()),
                            "stop_share_mean": float(np.nanmean(np.where(z[f"{smp}_nclosed"] > 0, z[f"{smp}_nstop"] / np.maximum(z[f"{smp}_nclosed"], 1), np.nan))),
                            "rebuy_share_mean": float(np.nanmean(rb)),
                            "cost_mean": float(z[f"{smp}_cost"].mean()), "min_cash_min": float(z[f"{smp}_mincash"].min()),
                            "gap_index_mean": float(a.mean() - lv_idx["ann_log"]),
                            "gap_matched_mean": float((a - z[f"{smp}_matched"]).mean()),
                            "meancurve_ann_log": ann(rm), "meancurve_mdd": C.mdd_from_logret(rm),
                            "ranked_cagr": lv["cagr"], "ranked_pctile": rec[f"pctile_{smp}"], "ranked_mdd": lv["mdd"],
                            "ranked_mdd_pctile": float((z[f"{smp}_mdd"] < lv["mdd"]).mean())})
        levels.append(rec)

    def contrast(n: str, base: str, kind: str) -> dict:
        z, _ = data[n]
        ra = C.logret(z["ranked_eq"])
        if base == "INDEX":
            rb, zb = r_idx, None
        else:
            zb, _ = data[base]
            rb = C.logret(zb["ranked_eq"])
        d = ra - rb
        rec = {**key, "design": n, "base": base, "kind": kind, "d_ret": ann(d),
               "d_mdd": C.mdd_from_logret(ra) - C.mdd_from_logret(rb), **nanboot}
        if do_boot:
            rec.update(BT.contrast(ra, rb))
        rec.update(front_d_ret=ann(d, m_front), back_d_ret=ann(d, m_back),
                   front_d_mdd=C.mdd_from_logret(ra[m_front]) - C.mdd_from_logret(rb[m_front]),
                   back_d_mdd=C.mdd_from_logret(ra[m_back]) - C.mdd_from_logret(rb[m_back]))
        yrs = pd.Series(d, index=pd.DatetimeIndex(dates[1:])).groupby(lambda x: x.year).sum()
        rec["years_pos"], rec["years_n"] = int((yrs > 0).sum()), int(len(yrs))
        rec["d_gap_matched"] = (ann(ra) - ann(z["ranked_matched"])) - (ann(rb) - ann(zb["ranked_matched"])) if zb is not None else np.nan
        for smp, pre in (("iid", "rand"), ("sticky", "st")):
            a = z[f"{smp}_ann"]
            if zb is None:
                b = np.full_like(a, lv_idx["ann_log"])
                bf, bb = np.full_like(a, ann(r_idx, m_front)), np.full_like(a, ann(r_idx, m_back))
                bm = np.full_like(a, lv_idx["mdd"])
                rmb = r_idx
                dmatch = dinv = np.full_like(a, np.nan)
            else:
                b, bf, bb, bm = zb[f"{smp}_ann"], zb[f"{smp}_ann_front"], zb[f"{smp}_ann_back"], zb[f"{smp}_mdd"]
                rmb = zb[f"{smp}_mean"]
                dmatch = (a - z[f"{smp}_matched"]) - (b - zb[f"{smp}_matched"])
                dinv = z[f"{smp}_invested"] - zb[f"{smp}_invested"]
            dd = a - b
            dm = z[f"{smp}_mdd"] - bm
            rmd = z[f"{smp}_mean"] - rmb
            bc = BT.contrast(z[f"{smp}_mean"], rmb) if do_boot else {"d_ret": ann(rmd), "d_ret_lo": np.nan, "d_ret_hi": np.nan, "mde": np.nan,
                                                                   "d_mdd": C.mdd_from_logret(z[f"{smp}_mean"]) - C.mdd_from_logret(rmb)}
            rec.update({f"{pre}_d_ret_mean": float(dd.mean()), f"{pre}_share_pos": float((dd > 1e-12).mean()),
                        f"{pre}_share_neg": float((dd < -1e-12).mean()), f"{pre}_d_ret_p05": float(np.quantile(dd, .05)),
                        f"{pre}_d_ret_p95": float(np.quantile(dd, .95)), f"{pre}_d_ret_sd": float(dd.std(ddof=1)),
                        f"{pre}_front_mean": float((z[f"{smp}_ann_front"] - bf).mean()),
                        f"{pre}_front_share": float(((z[f"{smp}_ann_front"] - bf) > 1e-12).mean()),
                        f"{pre}_back_mean": float((z[f"{smp}_ann_back"] - bb).mean()),
                        f"{pre}_back_share": float(((z[f"{smp}_ann_back"] - bb) > 1e-12).mean()),
                        f"{pre}_d_mdd_mean": float(dm.mean()), f"{pre}_share_deeper": float((dm > 1e-12).mean()),
                        f"{pre}_share_shallower": float((dm < -1e-12).mean()),
                        f"{pre}_d_matched_mean": float(np.nanmean(dmatch)) if zb is not None else np.nan,
                        f"{pre}_d_invested": float(np.nanmean(dinv)) if zb is not None else np.nan,
                        f"{pre}mean_d_ret": bc["d_ret"], f"{pre}mean_d_ret_lo": bc["d_ret_lo"], f"{pre}mean_d_ret_hi": bc["d_ret_hi"],
                        f"{pre}mean_mde": bc["mde"], f"{pre}mean_d_mdd": bc["d_mdd"]})
        return rec

    for n in names:
        ds = designs[n]
        if n == "B0":
            contrasts.append(contrast("B0", "INDEX", "vs_index"))
            continue
        contrasts.append(contrast(n, "B0", "vs_b0"))
        if ds.base != "B0" and ds.base in data:
            contrasts.append(contrast(n, ds.base, "vs_base"))
        if n in CASHF or n.startswith("C3"):
            contrasts.append(contrast(n, "INDEX", "vs_index"))
        if n == "CASH_IDX_MA" and "CASH_IDX" in data:
            contrasts.append(contrast(n, "CASH_IDX", "vs_base"))

    zb0, mb0 = data["B0"]
    rnd_b0 = {r["sampler"]: r for r in randoms if r["design"] == "B0"}
    lvb0 = next(x for x in levels if x["design"] == "B0")
    line_row = {**key, "label": lm["label"], "primary": line == S.PRIMARY, "start": lm["start"], "end": lm["end"], "years": years,
                "sessions_per_year": spy, "n_signals": lm["n_signals"], "months_below_200d": lm["months_below_200d"],
                "top_mean": lm["top_mean"], "pool_mean": lm["pool_mean"], "pool_min": lm["pool_min"], "n_small_pool": lm["n_small_pool"],
                "small_pool_first": lm["small_pool_months"][0] if lm["small_pool_months"] else "",
                "small_pool_last": lm["small_pool_months"][-1] if lm["small_pool_months"] else "",
                "atr_ratio_median": lm["atr_ratio_median"], "index": lm["index"], "index_cagr": lv_idx["cagr"], "index_mdd": lv_idx["mdd"],
                "b0_cagr": lvb0["cagr"], "b0_mdd": lvb0["mdd"], "b0_n_pos": lvb0["n_pos"], "b0_stop_share": lvb0["stop_share"],
                "b0_invested": lvb0["invested_mean"], "b0_gap_index": lvb0["gap_index"], "b0_gap_matched": lvb0["gap_matched"],
                "b0_pctile_iid": lvb0["pctile_iid"], "b0_pctile_sticky": lvb0["pctile_sticky"],
                "b0_rebuy_ranked": lvb0["rebuy_share"], "b0_rebuy_iid": rnd_b0["iid"]["rebuy_share_mean"],
                "b0_rebuy_sticky": rnd_b0["sticky"]["rebuy_share_mean"],
                "rand_cagr_p05": rnd_b0["iid"]["cagr_p05"], "rand_cagr_p50": rnd_b0["iid"]["cagr_p50"], "rand_cagr_p95": rnd_b0["iid"]["cagr_p95"],
                "rand_mdd_p50": rnd_b0["iid"]["mdd_p50"], "rand_stop_share": rnd_b0["iid"]["stop_share_mean"],
                "rand_invested": rnd_b0["iid"]["invested_mean"], "rand_gap_matched": rnd_b0["iid"]["gap_matched_mean"]}
    gaps = [abs(data[n][1]["identity_gap"]) for n in names if data[n][1]["identity_gap"] == data[n][1]["identity_gap"]]
    out = {"levels": levels, "randoms": randoms, "contrasts": contrasts, "line": line_row, "boot_check": boot_check,
           "identity_max_gap": float(max(gaps)) if gaps else float("nan"),
           "min_cash": float(min(min(data[n][1]["min_cash"], data[n][0]["iid_mincash"].min(), data[n][0]["sticky_mincash"].min()) for n in names))}
    if line == S.PRIMARY:
        eqdf = pd.DataFrame({"date": pd.DatetimeIndex(dates).strftime("%Y-%m-%d"), "INDEX": idx_eq,
                             **{n: data[n][0]["ranked_eq"] for n in names}})
        eqdf.round(5).to_csv(EXP / f"struct_equity_{mk}.csv", index=False)
        trs = []
        for n in names:
            t = pd.read_csv(d / f"{n}_trades.csv", dtype={"ticker": str})
            t.insert(0, "design", n)
            trs.append(t)
        pd.concat(trs, ignore_index=True).round(5).to_csv(EXP / f"struct_trades_{mk}.csv", index=False)
    return out


# --------------------------------------------------------------------------- 줄 전체에서의 부호
def cross_lines(con: pd.DataFrame) -> pd.DataFrame:
    rows = []
    for (mk, n, kind, base), g in con.groupby(["market", "design", "kind", "base"], sort=False):
        p = g[g["line"] == S.PRIMARY]
        rec = {"market": mk, "design": n, "kind": kind, "base": base, "n_lines": int(len(g))}

        def add(col: str, tag: str):
            v = g[col].to_numpy(dtype=float)
            ok = np.isfinite(v).any()
            rec.update({f"{tag}_pos": int((v > 1e-12).sum()), f"{tag}_neg": int((v < -1e-12).sum()),
                        f"{tag}_min": float(np.nanmin(v)) if ok else np.nan, f"{tag}_med": float(np.nanmedian(v)) if ok else np.nan,
                        f"{tag}_max": float(np.nanmax(v)) if ok else np.nan,
                        f"{tag}_primary": float(p[col].iloc[0]) if len(p) else np.nan})

        add("d_ret", "rk_ret")
        add("d_mdd", "rk_mdd")
        for pre in ("rand", "st"):
            add(f"{pre}_d_ret_mean", f"{pre}_ret")
            add(f"{pre}_d_mdd_mean", f"{pre}_mdd")
            add(f"{pre}_share_pos", f"{pre}_share")
            add(f"{pre}_share_neg", f"{pre}_shneg")
            add(f"{pre}_share_deeper", f"{pre}_deeper")
            add(f"{pre}_share_shallower", f"{pre}_shallower")
            add(f"{pre}_d_matched_mean", f"{pre}_matched")
        rows.append(rec)
    return pd.DataFrame(rows)


# --------------------------------------------------------------------------- 등급(사전 등록 수정 1 §2)
def grade(name: str, kr: pd.DataFrame, us: pd.DataFrame) -> dict:
    """kr, us = 그 설계의 대비 행(줄마다 하나). 주 줄의 행이 있어야 한다."""
    pre = "st" if name in REENTRY else "rand"
    kp, up = kr[kr["line"] == S.PRIMARY].iloc[0], us[us["line"] == S.PRIMARY].iloc[0]
    nk, nu = len(kr), len(us)
    col = lambda df, c: df[c].to_numpy(dtype=float)  # noqa: E731
    rd_k, rd_u = col(kr, f"{pre}_d_ret_mean"), col(us, f"{pre}_d_ret_mean")
    rk_k, rk_u = col(kr, "d_ret"), col(us, "d_ret")
    md_k, md_u = col(kr, f"{pre}_d_mdd_mean"), col(us, f"{pre}_d_mdd_mean")
    rkm_k, rkm_u = col(kr, "d_mdd"), col(us, "d_mdd")
    g = lambda row, k: float(row[f"{pre}{k}"])  # noqa: E731
    cells = [g(kp, "_front_mean"), g(kp, "_back_mean"), g(up, "_front_mean"), g(up, "_back_mean")]
    sh = min(g(kp, "_share_pos"), g(up, "_share_pos"))
    shn = min(g(kp, "_share_neg"), g(up, "_share_neg"))
    a6 = (g(kp, "_d_mdd_mean") <= 0.03 and g(up, "_d_mdd_mean") <= 0.03 and np.median(rkm_k) <= 0.05 and np.median(rkm_u) <= 0.05)
    c = {"A1_strong": bool((rd_k > 0).all() and (rd_u > 0).all()),
         "A1_weak": bool((rd_k > 0).sum() >= nk - 1 and (rd_u > 0).sum() >= nu - 1 and g(kp, "_d_ret_mean") > 0 and g(up, "_d_ret_mean") > 0),
         "A2_strong": sh >= 0.75, "A2_weak": sh >= 0.60,
         "A3_strong": all(x > 0 for x in cells), "A3_weak": sum(x > 0 for x in cells) >= 3,
         "A4": bool(g(kp, "mean_d_ret_lo") > 0 and g(up, "mean_d_ret") > 0),
         "A5_strong": bool((rk_k > 0).all() and (rk_u > 0).all()),
         "A5_weak": bool((rk_k > 0).sum() >= nk - 2 and (rk_u > 0).sum() >= nu - 1),
         "A6": bool(a6), "A7": bool(g(kp, "_d_matched_mean") > 0 and g(up, "_d_matched_mean") > 0)}
    h = {"H1_strong": bool((rd_k < 0).all() and (rd_u < 0).all()),
         "H1_weak": bool((rd_k < 0).sum() >= nk - 1 and (rd_u < 0).sum() >= nu - 1 and g(kp, "_d_ret_mean") < 0 and g(up, "_d_ret_mean") < 0),
         "H2_strong": shn >= 0.75, "H2_weak": shn >= 0.60,
         "H3_strong": all(x < 0 for x in cells), "H3_weak": sum(x < 0 for x in cells) >= 3,
         "H4": bool(g(kp, "mean_d_ret_hi") < 0 and g(up, "mean_d_ret") < 0),
         "H5_strong": bool((rk_k < 0).all() and (rk_u < 0).all()),
         "H5_weak": bool((rk_k < 0).sum() >= nk - 2 and (rk_u < 0).sum() >= nu - 1)}
    strong = c["A1_strong"] and c["A2_strong"] and c["A3_strong"] and c["A4"] and c["A5_strong"] and c["A6"] and c["A7"]
    ret_ok = c["A1_weak"] and c["A2_weak"] and c["A3_weak"] and c["A5_weak"]
    weak = ret_ok and c["A6"]
    hs = h["H1_strong"] and h["H2_strong"] and h["H3_strong"] and h["H4"] and h["H5_strong"]
    hw = h["H1_weak"] and h["H2_weak"] and h["H3_weak"] and h["H5_weak"]
    dd_reduce = bool((md_k <= -0.03).all() and (md_u <= -0.03).all()
                     and min(g(kp, "_share_shallower"), g(up, "_share_shallower")) >= 0.75
                     and (rd_k >= -0.01).all() and (rd_u >= -0.01).all()
                     and (rkm_k <= 0).sum() >= nk - 2 and (rkm_u <= 0).sum() >= nu - 1)
    dd_increase = bool((md_k >= 0.05).all() and (md_u >= 0.05).all()
                       and min(g(kp, "_share_deeper"), g(up, "_share_deeper")) >= 0.75
                       and (rd_k <= 0.01).all() and (rd_u <= 0.01).all())
    if strong:
        v = "도움이 된다(근거 강함)"
    elif weak:
        v = "도움이 되는 쪽(근거 약함)"
    elif ret_ok and not c["A6"]:
        v = "수익과 낙폭을 맞바꾼다"
    elif hs:
        v = "해롭다(근거 강함)"
    elif hw:
        v = "해로운 쪽(근거 약함)"
    else:
        v = "못 가렸다"
    counts = {"KR_lines": nk, "US_lines": nu,
              "KR_rank_pos": int((rk_k > 0).sum()), "US_rank_pos": int((rk_u > 0).sum()),
              "KR_rand_pos": int((rd_k > 0).sum()), "US_rand_pos": int((rd_u > 0).sum()),
              "KR_rank_mdd_deeper": int((rkm_k > 0).sum()), "US_rank_mdd_deeper": int((rkm_u > 0).sum()),
              "KR_rand_mdd_deeper": int((md_k > 0).sum()), "US_rand_mdd_deeper": int((md_u > 0).sum())}
    return {"verdict": v, "dd_reduce": dd_reduce, "dd_increase": dd_increase, "sampler": "sticky" if pre == "st" else "iid",
            "help": c, "hurt": h, "counts": counts}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--markets", nargs="+", default=["KR", "US"])
    args = ap.parse_args()
    designs = SD.all_designs()
    have = lambda mk, line, n: (CACHE / mk / line / f"{n}.npz").exists()  # noqa: E731
    lines = {mk: [ln for ln in S.LINES[mk] if have(mk, ln, "B0")] for mk in args.markets}
    names = [n for n in designs if all(have(mk, ln, n) for mk in args.markets for ln in lines[mk])]
    missing = [n for n in designs if n not in names]
    print(f"줄: {lines} · 설계 {len(names)}개" + (f" · 캐시에 없는 설계(건너뜀): {missing}" if missing else ""), flush=True)
    res = {(mk, ln): run_line(mk, ln, names, designs) for mk in args.markets for ln in lines[mk]}
    lev = pd.DataFrame([r for v in res.values() for r in v["levels"]])
    rnd = pd.DataFrame([r for v in res.values() for r in v["randoms"]])
    con = pd.DataFrame([r for v in res.values() for r in v["contrasts"]])
    lm = pd.DataFrame([v["line"] for v in res.values()])
    xl = cross_lines(con)
    lev.round(5).to_csv(EXP / "struct_levels.csv", index=False)
    rnd.round(5).to_csv(EXP / "struct_random.csv", index=False)
    con.round(5).to_csv(EXP / "struct_contrasts.csv", index=False)
    xl.round(5).to_csv(EXP / "struct_lines.csv", index=False)
    lm.round(5).to_csv(EXP / "struct_line_meta.csv", index=False)
    verdicts = {}
    if set(args.markets) == {"KR", "US"}:
        for (n, kind, base), g in con[con["kind"].isin(["vs_b0", "vs_base"])].groupby(["design", "kind", "base"], sort=False):
            kr, us = g[g["market"] == "KR"], g[g["market"] == "US"]
            if (kr["line"] == S.PRIMARY).any() and (us["line"] == S.PRIMARY).any():
                verdicts[f"{n}|{kind}|{base}"] = grade(n, kr, us)
    (EXP / "struct_verdicts.json").write_text(json.dumps(verdicts, ensure_ascii=False, indent=1), encoding="utf-8")
    summary = {"generated": "2027-01-01", "prereg": ["exports/struct_prereg_2027-01-01.md", "exports/struct_prereg_addendum_2027-01-01.md",
                                                     "exports/struct_prereg_amendment_2027-01-01.md"],
               "lines": lines, "primary_line": S.PRIMARY, "designs": names,
               "bootstrap": {"B": C.BOOT_B, "block_months": C.BOOT_BLOCK, "seed": C.BOOT_SEED, "lines": list(S.BOOT_LINES)},
               "checks": {f"{mk}/{ln}": {"identity_max_gap": v["identity_max_gap"], "min_cash": v["min_cash"],
                                         "fast_bootstrap_vs_tmsim_maxdiff": v["boot_check"]} for (mk, ln), v in res.items()},
               "verdicts": {k: v["verdict"] + (" · 낙폭을 줄인다" if v["dd_reduce"] else "") + (" · 낙폭을 키운다" if v["dd_increase"] else "")
                            for k, v in verdicts.items()}}
    (EXP / "struct_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    pd.set_option("display.width", 260)
    pd.set_option("display.max_columns", 40)
    pd.set_option("display.max_rows", 500)
    print(lm[["market", "line", "start", "n_signals", "n_small_pool", "index_cagr", "b0_cagr", "b0_mdd", "b0_n_pos", "b0_stop_share", "b0_invested",
              "b0_pctile_iid", "b0_rebuy_ranked", "b0_rebuy_iid", "b0_rebuy_sticky", "rand_cagr_p50"]].round(3).to_string())
    x = xl[xl["kind"] == "vs_b0"]
    print(x[["market", "design", "n_lines", "rk_ret_pos", "rk_ret_min", "rk_ret_med", "rk_ret_max", "rand_ret_pos", "rand_ret_min", "rand_ret_med",
             "rand_ret_max", "rand_share_primary", "rk_mdd_pos", "rand_mdd_pos", "rand_mdd_min", "rand_mdd_max"]].round(3).to_string())
    print(json.dumps(summary["verdicts"], ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
