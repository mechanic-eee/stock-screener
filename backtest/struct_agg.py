#!/usr/bin/env python3
"""struct_agg.py — struct_run.py 가 캐시에 쓴 계좌 결과를 표로 모은다: 수준, 기준 대비 차이(달 블록 부트스트랩), 무작위 분포, 등급.

  python backtest/struct_agg.py                 # KR + US, 약 3분
  python backtest/struct_agg.py --markets KR

출력(exports/): struct_levels.csv · struct_random.csv · struct_contrasts.csv · struct_verdicts.json · struct_summary.json ·
  struct_equity_{KR,US}.csv · struct_trades_{KR,US}.csv
등급의 조건은 사전 등록(exports/struct_prereg_2027-01-01.md) §6 그대로다.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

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


class Cal:
    """부트스트랩과 구간 나눔에 필요한 달력만(시세는 읽지 않는다)."""

    def __init__(self, mk: str):
        b = pd.read_parquet(EXP / "wopt_bench.parquet")
        b = b[b["market"] == mk].sort_values("date")
        self.mk = mk
        self.cal = pd.to_datetime(b["date"]).to_numpy(dtype="datetime64[ns]")
        self.bench = b["close"].to_numpy(dtype=float)
        self.nd = len(self.cal)
        p = pd.read_parquet(S.TM / f"panel_{mk}.parquet", columns=["date"])
        ds = sorted(pd.to_datetime(p["date"]).unique())
        self.cp = [int(np.searchsorted(self.cal, np.datetime64(T), side="right")) - 1 for T in ds]
        self.split = S.SPLIT[mk]

    boot_days = C.Market.boot_days


class Boot:
    """tmsim_core.boot_contrast / boot_level 과 같은 재표본·같은 통계를 행렬 연산으로 계산한다(속도만 다르다).

    재표본마다 길이가 조금씩 달라서(달마다 거래일 수가 다르다) 모자란 자리는 '수익 0'을 가리키는 위치로 채운다.
    수익 0은 합도 최대 낙폭도 바꾸지 않는다. `check()` 가 느린 원본과 같은 값인지 확인한다."""

    def __init__(self, days: list[np.ndarray], n: int):
        self.days = days
        self.lens = np.array([len(x) for x in days], dtype=float)
        self.ix = np.full((len(days), int(self.lens.max())), n, dtype=np.int32)
        for i, x in enumerate(days):
            self.ix[i, : len(x)] = x

    def _sum_mdd(self, r: np.ndarray, want_mdd: bool = True):
        rx = np.concatenate([r, [0.0]])
        tot = np.empty(len(self.ix))
        mdd = np.empty(len(self.ix)) if want_mdd else None
        for a in range(0, len(self.ix), 500):
            m = rx[self.ix[a:a + 500]]
            tot[a:a + 500] = m.sum(axis=1)
            if want_mdd:
                cum = np.cumsum(m, axis=1)
                cum = np.concatenate([np.zeros((len(m), 1)), cum], axis=1)
                mdd[a:a + 500] = 1.0 - np.exp(-(np.maximum.accumulate(cum, axis=1) - cum).max(axis=1))
        return tot, mdd

    def contrast(self, ra: np.ndarray, rb: np.ndarray) -> dict:
        d = ra - rb
        ta, ma = self._sum_mdd(ra)
        tb, mb = self._sum_mdd(rb)
        dr = (ta - tb) / (self.lens / 252.0)
        dm = ma - mb
        lo, hi = np.quantile(dr, [0.025, 0.975])
        mlo, mhi = np.quantile(dm, [0.025, 0.975])
        se = float(dr.std(ddof=1))
        return {"d_ret": float(d.sum() / (len(d) / 252.0)), "d_ret_lo": float(lo), "d_ret_hi": float(hi), "d_ret_se": se,
                "mde": 2.8 * se, "p_pos": float((dr > 0).mean()),
                "d_mdd": C.mdd_from_logret(ra) - C.mdd_from_logret(rb), "d_mdd_lo": float(mlo), "d_mdd_hi": float(mhi)}

    def level(self, r: np.ndarray) -> dict:
        t, m = self._sum_mdd(r)
        a = t / (self.lens / 252.0)
        return {"ann_log_lo": float(np.quantile(a, 0.025)), "ann_log_hi": float(np.quantile(a, 0.975)),
                "mdd_lo": float(np.quantile(m, 0.025)), "mdd_hi": float(np.quantile(m, 0.975))}

    def check(self, ra: np.ndarray, rb: np.ndarray) -> float:
        a, b = self.contrast(ra, rb), C.boot_contrast(ra, rb, self.days)
        la, lb = self.level(ra), C.boot_level(ra, self.days)
        return float(max(max(abs(a[k] - b[k]) for k in a), max(abs(la[k] - lb[k]) for k in la)))


def load(mk: str, name: str):
    d = CACHE / mk
    z = dict(np.load(d / f"{name}.npz"))
    meta = json.loads((d / f"{name}.json").read_text(encoding="utf-8"))
    return z, meta


def ann(r: np.ndarray, m: np.ndarray | None = None) -> float:
    if m is not None:
        r = r[m]
    return float(r.sum() / (len(r) / 252.0))


def run_market(mk: str, names: list[str], designs: dict) -> dict:
    K = Cal(mk)
    d0 = K.cp[0]
    dates = K.cal[d0:]
    nr = len(dates) - 1
    years = float((dates[-1] - dates[0]) / np.timedelta64(1, "D")) / 365.25
    m_front, m_back = S.sub_masks(dates, K.split)
    BT = Boot(K.boot_days(), nr)
    idx_eq = K.bench[d0:] / K.bench[d0]
    r_idx = C.logret(idx_eq)
    data = {n: load(mk, n) for n in names}
    boot_check = BT.check(C.logret(data["B0"][0]["ranked_eq"]), r_idx)      # 빠른 부트스트랩 == 앞 실험의 함수
    levels, randoms, contrasts = [], [], []

    def sub(r):
        return {"front_ann_log": ann(r, m_front), "back_ann_log": ann(r, m_back),
                "front_mdd": C.mdd_from_logret(r[m_front]), "back_mdd": C.mdd_from_logret(r[m_back])}

    lv_idx = C.level_metrics(idx_eq, dates)
    levels.append({"market": mk, "design": "INDEX", "family": "기준", "label": "지수 보유", **lv_idx, **BT.level(r_idx), **sub(r_idx),
                   "calmar": lv_idx["cagr"] / lv_idx["mdd"]})
    for n in names:
        z, meta = data[n]
        ds = designs[n]
        r = C.logret(z["ranked_eq"])
        lv = C.level_metrics(z["ranked_eq"], dates)
        closed = sum(v for kk, v in meta["kinds"].items() if kk != "open")
        rec = {"market": mk, "design": n, "family": ds.family, "label": ds.label, **lv, **BT.level(r), **sub(r),
               "calmar": lv["cagr"] / lv["mdd"] if lv["mdd"] > 0 else np.nan,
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
               "reentries": meta["reentries"], "mean_r_mult": meta["mean_r_mult"],
               "gap_index": lv["ann_log"] - lv_idx["ann_log"], "gap_index_front": ann(r, m_front) - ann(r_idx, m_front),
               "gap_index_back": ann(r, m_back) - ann(r_idx, m_back),
               "matched_ann_log": ann(z["ranked_matched"]), "gap_matched": lv["ann_log"] - ann(z["ranked_matched"])}
        for smp in ("iid", "sticky"):
            a = z[f"{smp}_ann"]
            cg = np.exp(a * (nr / 252.0)) ** (1.0 / years) - 1.0
            rec[f"pctile_{smp}"] = float((cg < lv["cagr"]).mean())
            rm = z[f"{smp}_mean"]
            with np.errstate(divide="ignore", invalid="ignore"):
                cal_ratio = np.where(z[f"{smp}_mdd"] > 0, cg / z[f"{smp}_mdd"], np.nan)
            randoms.append({"market": mk, "design": n, "sampler": smp, "n_seeds": int(len(a)),
                            "cagr_p05": float(np.quantile(cg, .05)), "cagr_p50": float(np.quantile(cg, .5)),
                            "cagr_p95": float(np.quantile(cg, .95)), "cagr_mean": float(cg.mean()), "ann_mean": float(a.mean()),
                            "ann_front_mean": float(z[f"{smp}_ann_front"].mean()), "ann_back_mean": float(z[f"{smp}_ann_back"].mean()),
                            "mdd_p05": float(np.quantile(z[f"{smp}_mdd"], .05)), "mdd_p50": float(np.quantile(z[f"{smp}_mdd"], .5)),
                            "mdd_p95": float(np.quantile(z[f"{smp}_mdd"], .95)), "mdd_mean": float(z[f"{smp}_mdd"].mean()),
                            "mdd_front_mean": float(z[f"{smp}_mdd_front"].mean()), "mdd_back_mean": float(z[f"{smp}_mdd_back"].mean()),
                            "calmar_p50": float(np.nanmedian(cal_ratio)),
                            "invested_mean": float(z[f"{smp}_invested"].mean()), "n_pos_mean": float(z[f"{smp}_npos"].mean()),
                            "stop_share_mean": float(np.nanmean(np.where(z[f"{smp}_nclosed"] > 0, z[f"{smp}_nstop"] / np.maximum(z[f"{smp}_nclosed"], 1), np.nan))),
                            "cost_mean": float(z[f"{smp}_cost"].mean()), "min_cash_min": float(z[f"{smp}_mincash"].min()),
                            "gap_index_mean": float(a.mean() - lv_idx["ann_log"]),
                            "gap_matched_mean": float((a - z[f"{smp}_matched"]).mean()),
                            "meancurve_ann_log": ann(rm), "meancurve_mdd": C.mdd_from_logret(rm),
                            "ranked_cagr": lv["cagr"], "ranked_pctile": rec[f"pctile_{smp}"], "ranked_mdd": lv["mdd"],
                            "ranked_mdd_pctile": float((z[f"{smp}_mdd"] < lv["mdd"]).mean())})
        levels.append(rec)

    def contrast(n: str, base: str, kind: str = "design") -> dict:
        z, _ = data[n]
        ra = C.logret(z["ranked_eq"])
        if base == "INDEX":
            rb, zb = r_idx, None
        else:
            zb, _ = data[base]
            rb = C.logret(zb["ranked_eq"])
        rec = {"market": mk, "design": n, "base": base, "kind": kind, **BT.contrast(ra, rb)}
        d = ra - rb
        rec.update(front_d_ret=ann(d, m_front), back_d_ret=ann(d, m_back),
                   front_d_mdd=C.mdd_from_logret(ra[m_front]) - C.mdd_from_logret(rb[m_front]),
                   back_d_mdd=C.mdd_from_logret(ra[m_back]) - C.mdd_from_logret(rb[m_back]))
        yrs = pd.Series(d, index=pd.DatetimeIndex(dates[1:])).groupby(lambda x: x.year).sum()
        rec["years_pos"], rec["years_n"] = int((yrs > 0).sum()), int(len(yrs))
        if zb is not None:
            rec["d_gap_matched"] = (ann(ra) - ann(z["ranked_matched"])) - (ann(rb) - ann(zb["ranked_matched"]))
        for smp, pre in (("iid", "rand"), ("sticky", "st")):
            a = z[f"{smp}_ann"]
            if zb is None:
                b = np.full_like(a, lv_idx["ann_log"])
                bf, bb = np.full_like(a, ann(r_idx, m_front)), np.full_like(a, ann(r_idx, m_back))
                bm = np.full_like(a, lv_idx["mdd"])
                rmb = r_idx
                dmatch = np.full_like(a, np.nan)
                dinv = np.full_like(a, np.nan)
            else:
                b, bf, bb, bm = zb[f"{smp}_ann"], zb[f"{smp}_ann_front"], zb[f"{smp}_ann_back"], zb[f"{smp}_mdd"]
                rmb = zb[f"{smp}_mean"]
                dmatch = (a - z[f"{smp}_matched"]) - (b - zb[f"{smp}_matched"])
                dinv = z[f"{smp}_invested"] - zb[f"{smp}_invested"]
            dd = a - b
            dm = z[f"{smp}_mdd"] - bm
            bc = BT.contrast(z[f"{smp}_mean"], rmb)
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

    eqdf = pd.DataFrame({"date": pd.DatetimeIndex(dates).strftime("%Y-%m-%d"), "INDEX": idx_eq,
                         **{n: data[n][0]["ranked_eq"] for n in names}})
    eqdf.round(5).to_csv(EXP / f"struct_equity_{mk}.csv", index=False)
    trs = []
    for n in names:
        t = pd.read_csv(CACHE / mk / f"{n}_trades.csv", dtype={"ticker": str})
        t.insert(0, "design", n)
        trs.append(t)
    pd.concat(trs, ignore_index=True).round(5).to_csv(EXP / f"struct_trades_{mk}.csv", index=False)
    return {"levels": levels, "randoms": randoms, "contrasts": contrasts, "years": years, "boot_check": boot_check,
            "identity_max_gap": float(np.nanmax([abs(data[n][1]["identity_gap"]) for n in names if data[n][1]["identity_gap"] == data[n][1]["identity_gap"]])),
            "min_cash": float(min(min(data[n][1]["min_cash"], data[n][0]["iid_mincash"].min(), data[n][0]["sticky_mincash"].min()) for n in names))}


# --------------------------------------------------------------------------- 등급(사전 등록 §6)
def grade(name: str, kr: pd.Series, us: pd.Series) -> dict:
    pre = "st" if name in REENTRY else "rand"
    g = lambda row, k: float(row[f"{pre}{k}"])  # noqa: E731
    cells = [g(kr, "_front_mean"), g(kr, "_back_mean"), g(us, "_front_mean"), g(us, "_back_mean")]
    share_lo = min(g(kr, "_share_pos"), g(us, "_share_pos"))
    sneg_lo = min(g(kr, "_share_neg"), g(us, "_share_neg"))
    c = {"R1": g(kr, "_d_ret_mean") > 0 and g(us, "_d_ret_mean") > 0,
         "R2_strong": share_lo >= 0.75, "R2_weak": share_lo >= 0.60,
         "R3_strong": all(x > 0 for x in cells), "R3_weak": sum(x > 0 for x in cells) >= 3,
         "R4": g(kr, "mean_d_ret_lo") > 0 and g(us, "mean_d_ret") > 0,
         "R6": g(kr, "_d_mdd_mean") <= 0.03 and g(us, "_d_mdd_mean") <= 0.03 and kr["d_mdd"] <= 0.05 and us["d_mdd"] <= 0.05,
         "R7": g(kr, "_d_matched_mean") > 0 and g(us, "_d_matched_mean") > 0}
    h = {"H1": g(kr, "_d_ret_mean") < 0 and g(us, "_d_ret_mean") < 0,
         "H2_strong": sneg_lo >= 0.75, "H2_weak": sneg_lo >= 0.60,
         "H3_strong": all(x < 0 for x in cells), "H3_weak": sum(x < 0 for x in cells) >= 3,
         "H4": g(kr, "mean_d_ret_hi") < 0 and g(us, "mean_d_ret") < 0}
    if name in REENTRY:                      # 한국 순위 계좌는 근거로 치지 않는다(사전 등록 §6.2)
        c["R5_strong"] = c["R5_weak"] = bool(us["d_ret"] > 0)
        h["H5_strong"] = h["H5_weak"] = bool(us["d_ret"] < 0)
    else:
        lo, hi = min(kr["d_ret"], us["d_ret"]), max(kr["d_ret"], us["d_ret"])
        c["R5_strong"], c["R5_weak"] = bool(lo > 0), bool(hi > 0 and lo >= -0.02)
        h["H5_strong"], h["H5_weak"] = bool(hi < 0), bool(lo < 0 and hi <= 0.02)
    strong = c["R1"] and c["R2_strong"] and c["R3_strong"] and c["R4"] and c["R5_strong"] and c["R6"] and c["R7"]
    weak = c["R1"] and c["R2_weak"] and c["R3_weak"] and c["R5_weak"] and c["R6"]
    ret_ok = c["R1"] and c["R2_weak"] and c["R3_weak"] and c["R5_weak"]
    hs = h["H1"] and h["H2_strong"] and h["H3_strong"] and h["H4"] and h["H5_strong"]
    hw = h["H1"] and h["H2_weak"] and h["H3_weak"] and h["H5_weak"]
    dd_reduce = (g(kr, "_d_mdd_mean") <= -0.03 and g(us, "_d_mdd_mean") <= -0.03
                 and min(g(kr, "_share_shallower"), g(us, "_share_shallower")) >= 0.75
                 and g(kr, "_d_ret_mean") >= -0.01 and g(us, "_d_ret_mean") >= -0.01 and kr["d_mdd"] <= 0 and us["d_mdd"] <= 0)
    dd_increase = (g(kr, "_d_mdd_mean") >= 0.05 and g(us, "_d_mdd_mean") >= 0.05
                   and min(g(kr, "_share_deeper"), g(us, "_share_deeper")) >= 0.75
                   and g(kr, "_d_ret_mean") <= 0.01 and g(us, "_d_ret_mean") <= 0.01)
    if strong:
        v = "도움이 된다(근거 강함)"
    elif weak:
        v = "도움이 되는 쪽(근거 약함)"
    elif ret_ok and not c["R6"]:
        v = "수익과 낙폭을 맞바꾼다"
    elif hs:
        v = "해롭다(근거 강함)"
    elif hw:
        v = "해로운 쪽(근거 약함)"
    else:
        v = "못 가렸다"
    return {"verdict": v, "dd_reduce": bool(dd_reduce), "dd_increase": bool(dd_increase), "sampler": "sticky" if pre == "st" else "iid",
            "help": {k: bool(x) for k, x in c.items()}, "hurt": {k: bool(x) for k, x in h.items()}}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--markets", nargs="+", default=["KR", "US"])
    ap.add_argument("--designs", nargs="+", default=None)
    args = ap.parse_args()
    designs = SD.all_designs()
    names = args.designs or [n for n in designs if all((CACHE / mk / f"{n}.npz").exists() for mk in args.markets)]
    missing = [n for n in designs if n not in names]
    if missing:
        print(f"캐시에 없는 설계(건너뜀): {missing}", flush=True)
    res = {mk: run_market(mk, names, designs) for mk in args.markets}
    lev = pd.DataFrame([r for mk in args.markets for r in res[mk]["levels"]])
    rnd = pd.DataFrame([r for mk in args.markets for r in res[mk]["randoms"]])
    con = pd.DataFrame([r for mk in args.markets for r in res[mk]["contrasts"]])
    lev.round(5).to_csv(EXP / "struct_levels.csv", index=False)
    rnd.round(5).to_csv(EXP / "struct_random.csv", index=False)
    con.round(5).to_csv(EXP / "struct_contrasts.csv", index=False)
    verdicts = {}
    if set(args.markets) == {"KR", "US"}:
        for kind in ("vs_b0", "vs_base"):
            c = con[con["kind"] == kind]
            for n in names:
                kr = c[(c["market"] == "KR") & (c["design"] == n)]
                us = c[(c["market"] == "US") & (c["design"] == n)]
                if len(kr) != 1 or len(us) != 1:
                    continue
                verdicts[f"{n}|{kind}|{kr.iloc[0]['base']}"] = grade(n, kr.iloc[0], us.iloc[0])
    (EXP / "struct_verdicts.json").write_text(json.dumps(verdicts, ensure_ascii=False, indent=1), encoding="utf-8")
    summary = {"generated": "2027-01-01", "prereg": "exports/struct_prereg_2027-01-01.md", "designs": names,
               "bootstrap": {"B": C.BOOT_B, "block_months": C.BOOT_BLOCK, "seed": C.BOOT_SEED},
               "checks": {mk: {"identity_max_gap": res[mk]["identity_max_gap"], "min_cash": res[mk]["min_cash"], "years": res[mk]["years"],
                               "fast_bootstrap_vs_tmsim_maxdiff": res[mk]["boot_check"]}
                          for mk in args.markets},
               "verdicts": {k: v["verdict"] + (" · 낙폭을 줄인다" if v["dd_reduce"] else "") + (" · 낙폭을 키운다" if v["dd_increase"] else "")
                            for k, v in verdicts.items()}}
    (EXP / "struct_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    pd.set_option("display.width", 260)
    pd.set_option("display.max_columns", 40)
    pd.set_option("display.max_rows", 400)
    print(lev[["market", "design", "cagr", "mdd", "calmar", "invested_mean", "n_pos", "stop_share", "gap_index", "pctile_iid"]].round(3).to_string())
    c = con[con["kind"] == "vs_b0"]
    print(c[["market", "design", "d_ret", "d_ret_lo", "d_ret_hi", "mde", "d_mdd", "rand_d_ret_mean", "rand_share_pos", "rand_front_mean",
             "rand_back_mean", "rand_d_mdd_mean", "randmean_d_ret_lo", "randmean_d_ret_hi", "st_d_ret_mean", "st_share_pos"]].round(3).to_string())
    print(json.dumps(summary["verdicts"], ensure_ascii=False, indent=1))
    print(json.dumps(summary["checks"], ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
