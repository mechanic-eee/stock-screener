#!/usr/bin/env python3
"""select_explore.py — 선별 지표 탐색의 **탐색**(사전 등록 §10의 2 · 3 · 5). 확정 분석과 분리된 사후 분석이고 권고의 근거가 아니다. 네트워크 없음.

  python backtest/select_explore.py --market KR|US [--data <큰 자료 폴더>]

  ② 두 신호로 나눈 표: 신호일마다 풀 F(덜 빠진 종목, 전 종목)를 두 신호의 중앙값으로 2 × 2. 쌍 여섯 개는 사전 등록에 적은 것 그대로.
     칸마다 평균 R10 · 평균 R · wR10 · ret250(풀 평균 대비) → 달 평균. "둘 다 좋은 쪽 − 둘 다 나쁜 쪽"의 차이와 범위.
  ③ 보유 기간: 발견 통과한 신호(덜 빠진 종목 풀 F)의 60 · 120 · 250거래일 손절 없는 수익에 대한 3등분 차이와 순위상관.
  ⑤ 연도별: 신호 30개의 S1 · IC250 을 신호 연도별로(select_stats.py 의 신호일별 값에서), 합성의 상위 15 − 풀(R10)을 연도별로.
(① 모집단과의 상호작용, ④ 저베타, ⑥ 풀 P 는 select_stats.py 의 표에 이미 들어 있다.)

출력: exports/select_explore_pairs_<시장>.csv · select_explore_horizon_<시장>.csv · select_explore_byyear_<시장>.csv · select_explore_comp_byyear_<시장>.csv
"""
from __future__ import annotations

import argparse
import json
import time

import numpy as np
import pandas as pd

import select_lib as SL

SL.block_network()

from wopt_lib import rankdata  # noqa: E402

PAIRS = [("ey", "roic"), ("ey", "mom_12_1"), ("gp_assets", "psr"), ("mom_12_1", "vol250"), ("piotroski", "ey"), ("dd", "mom_12_1")]
HZ = (60, 120, 250)


def load(data, mk: str) -> pd.DataFrame:
    need = sorted({k for p in PAIRS for k in p} | set(SL.SIG_KEYS))
    fr = []
    for line in SL.LINES:
        f = SL.load_panel(data, mk, line, with_tgt=True)
        fr.append(f[list(dict.fromkeys(["ticker", "date", "line", "dd", "gate_f", "complete", "disc", "R", "R10", "wR10", "ret60", "ret120", "ret250"] + need))])
    df = pd.concat(fr, ignore_index=True)
    return df[df["gate_f"].to_numpy(bool)].sort_values(["line", "date", "ticker"]).reset_index(drop=True)


def pairs(df: pd.DataFrame, mk: str) -> pd.DataFrame:
    df = df[df["complete"].to_numpy(bool) & np.isfinite(df["R"].to_numpy(float))]
    dd = df["dd"].to_numpy(float)
    rows = []
    for u in ("NC", "UALL"):
        x = df[SL.umask(dd, u)]
        for a, b in PAIRS:
            sa, sb = SL.SIG_SIGN[a], SL.SIG_SIGN[b]
            recs = []
            for (line, date), g in x.groupby(["line", "date"], sort=True):
                va, vb = g[a].to_numpy(float) * sa, g[b].to_numpy(float) * sb
                ok = np.isfinite(va) & np.isfinite(vb)
                if ok.sum() < 40:
                    continue
                ga, gb = va[ok] > np.median(va[ok]), vb[ok] > np.median(vb[ok])
                T = g.loc[ok, ["R10", "R", "wR10", "ret250"]].to_numpy(float)
                pool = T.mean(axis=0)
                rec = {"date": date}
                for nm, m in (("GG", ga & gb), ("GB", ga & ~gb), ("BG", ~ga & gb), ("BB", ~ga & ~gb)):
                    rec[f"n_{nm}"] = int(m.sum())
                    v = T[m].mean(axis=0) if m.any() else np.full(4, np.nan)
                    rec[f"R10_{nm}"], rec[f"R_{nm}"], rec[f"wR10_{nm}"], rec[f"xret_{nm}"] = v[0], v[1], v[2], v[3] - pool[3]
                recs.append(rec)
            d = pd.DataFrame(recs)
            d["month"] = SL.month_key(d["date"])
            d["disc"] = (d["date"] <= SL.SPLIT[mk]).to_numpy()
            for smp, flag in (("발견", True), ("보류", False)):
                m = d[d["disc"] == flag].drop(columns=["date", "disc"]).groupby("month").mean().sort_index()
                rec = {"market": mk, "universe": u, "a": a, "b": b, "sample": smp, "months": int(len(m))}
                for c in m.columns:
                    rec[c] = float(m[c].mean())
                for nm, ser in (("GG_minus_BB", m["R10_GG"] - m["R10_BB"]), ("a_effect", (m["R10_GG"] + m["R10_GB"] - m["R10_BG"] - m["R10_BB"]) / 2),
                                ("b_effect", (m["R10_GG"] + m["R10_BG"] - m["R10_GB"] - m["R10_BB"]) / 2),
                                ("interaction", m["R10_GG"] - m["R10_GB"] - m["R10_BG"] + m["R10_BB"])):
                    bt = SL.boot(ser.to_numpy(float))
                    rec.update({nm: bt["mean"], f"{nm}_lo": bt["lo"], f"{nm}_hi": bt["hi"], f"{nm}_pos": bt["pos"]})
                rows.append(rec)
    return pd.DataFrame(rows)


def horizons(df: pd.DataFrame, mk: str, sigs: list[str]) -> pd.DataFrame:
    dd = df["dd"].to_numpy(float)
    x = df[SL.umask(dd, "NC")]
    rows = []
    for h in HZ:
        col = f"ret{h}"
        y = x[np.isfinite(x[col].to_numpy(float))]
        for s in sigs:
            sg = SL.SIG_SIGN[s]
            recs = []
            for (line, date), g in y.groupby(["line", "date"], sort=True):
                v, r = g[s].to_numpy(float), g[col].to_numpy(float)
                ok = np.isfinite(v)
                n = int(ok.sum())
                if n < SL.MIN_NAMES:
                    continue
                v, r = v[ok], r[ok]
                o = np.argsort(v, kind="stable")
                k = n // 3
                lo, hi = o[:k], o[-k:]
                good, bad = (hi, lo) if sg > 0 else (lo, hi)
                rv, rr = rankdata(v), rankdata(r)
                ic = sg * float(((rv - rv.mean()) * (rr - rr.mean())).mean() / (rv.std() * rr.std())) if rv.std() > 0 and rr.std() > 0 else np.nan
                recs.append({"date": date, "spread": float(r[good].mean() - r[bad].mean()), "ic": ic})
            d = pd.DataFrame(recs)
            d["month"] = SL.month_key(d["date"])
            d["disc"] = (d["date"] <= SL.SPLIT[mk]).to_numpy()
            for smp, flag in (("발견", True), ("보류", False)):
                m = d[d["disc"] == flag].groupby("month")[["spread", "ic"]].mean().sort_index()
                bs, bi = SL.boot(m["spread"].to_numpy(float)), SL.boot(m["ic"].to_numpy(float))
                rows.append({"market": mk, "universe": "NC", "signal": s, "horizon": h, "sample": smp, "months": int(len(m)),
                             "spread": bs["mean"], "spread_lo": bs["lo"], "spread_hi": bs["hi"], "spread_pos": bs["pos"],
                             "ic": bi["mean"], "ic_lo": bi["lo"], "ic_hi": bi["hi"]})
    return pd.DataFrame(rows)


def comp_terciles(data, mk: str) -> pd.DataFrame:
    """합성 점수(select_composite.py 가 만든 comp_<줄>.parquet)를 신호처럼 다뤄 풀 F 안에서 위 3분의 1 − 아래 3분의 1."""
    fr = []
    for line in SL.LINES:
        f = SL.load_base(data, mk, line, with_tgt=True)
        c = pd.read_parquet(SL.sel_dir(data, mk) / f"comp_{line}.parquet")
        cols = [x for x in c.columns if x.startswith("comp_")]
        f = f.merge(c[["ticker", "date"] + cols], on=["ticker", "date"], how="left", validate="one_to_one")
        fr.append(f[["ticker", "date", "line", "dd", "gate_f", "complete", "R", "R10", "wR10", "ret250"] + cols])
    df = pd.concat(fr, ignore_index=True)
    df = df[df["gate_f"].to_numpy(bool) & df["complete"].to_numpy(bool) & np.isfinite(df["R"].to_numpy(float))].sort_values(["line", "date", "ticker"])
    dd = df["dd"].to_numpy(float)
    fp = SL.sel_dir(data, mk) / "placebo_S1.npz"
    fake = np.load(fp) if fp.exists() else None
    rows = []
    for col in [x for x in df.columns if x.startswith("comp_")]:
        u = col.rsplit("_", 1)[1]
        x = df[SL.umask(dd, u)]
        recs = []
        for (line, date), g in x.groupby(["line", "date"], sort=True):
            v = g[col].to_numpy(float)
            ok = np.isfinite(v)
            n = int(ok.sum())
            if n < SL.MIN_NAMES:
                continue
            T = g.loc[ok, ["R10", "R", "wR10", "ret250"]].to_numpy(float)
            o = np.argsort(v[ok], kind="stable")
            k = n // 3
            lo, hi = o[:k], o[-k:]
            rv, rr = rankdata(v[ok]), rankdata(T[:, 3])
            ic = float(((rv - rv.mean()) * (rr - rr.mean())).mean() / (rv.std() * rr.std())) if rv.std() > 0 and rr.std() > 0 else np.nan
            recs.append({"date": date, "S1": float(T[hi, 0].mean() - T[lo, 0].mean()), "S2": float(T[hi, 1].mean() - T[lo, 1].mean()),
                         "S4": float(T[hi, 2].mean() - T[lo, 2].mean()), "IC250": ic})
        d = pd.DataFrame(recs)
        d["month"] = SL.month_key(d["date"])
        d["disc"] = (d["date"] <= SL.SPLIT[mk]).to_numpy()
        for smp, flag in (("발견", True), ("보류", False)):
            m = d[d["disc"] == flag].groupby("month")[["S1", "S2", "S4", "IC250"]].mean().sort_index()
            b = SL.boot(m["S1"].to_numpy(float))
            rec = {"market": mk, "composite": col[5:], "universe": u, "sample": smp, "months": int(len(m)), "S1": b["mean"], "S1_lo": b["lo"], "S1_hi": b["hi"],
                   "S1_pos": b["pos"], "S2": float(m["S2"].mean()), "S4": float(m["S4"].mean()), "IC250": float(m["IC250"].mean())}
            if fake is not None and f"{u}_{smp}" in fake.files:
                a = np.abs(fake[f"{u}_{smp}"])
                rec["S1_pemp"] = (1.0 + float((a >= abs(b["mean"])).sum())) / (1.0 + len(a))
            rows.append(rec)
    return pd.DataFrame(rows)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--market", required=True, choices=SL.MARKETS)
    ap.add_argument("--data", default=None)
    args = ap.parse_args()
    mk = args.market
    data = SL.data_dir(args.data)
    t0 = time.time()
    df = load(data, mk)
    pr = pairs(df, mk)
    pr.round(5).to_csv(SL.EXP / f"select_explore_pairs_{mk}.csv", index=False)
    print(f"[{mk}] 두 신호 표 {len(pr)}줄 · {time.time() - t0:.0f}s", flush=True)
    passed = json.loads((SL.EXP / f"select_pass_{mk}.json").read_text(encoding="utf-8"))["NC"]["discovery_pass"]
    sg = pd.read_csv(SL.EXP / f"select_signals_{mk}.csv")
    if not passed:
        d = sg[(sg["pool"] == "F") & (sg["universe"] == "NC") & (sg["sample"] == "발견") & sg["signal"].isin(SL.SIG_KEYS)]
        passed = d.sort_values("S1", ascending=False)["signal"].head(5).tolist()
    hz = horizons(df, mk, passed)
    hz.round(5).to_csv(SL.EXP / f"select_explore_horizon_{mk}.csv", index=False)
    print(f"  보유 기간 {len(hz)}줄({passed}) · {time.time() - t0:.0f}s", flush=True)
    # ---- 연도별
    pdt = pd.read_parquet(SL.sel_dir(data, mk) / "perdate.parquet")
    pdt = pdt[(pdt["pool"] == "F") & pdt["universe"].isin(["NC", "UALL"])]
    pdt["year"] = pd.to_datetime(pdt["date"]).dt.year
    m = pdt.groupby(["universe", "signal", "year", "month"])[["S1", "S2", "S4", "IC250"]].mean().reset_index()
    by = m.groupby(["universe", "signal", "year"]).agg(months=("month", "nunique"), S1=("S1", "mean"), S2=("S2", "mean"), S4=("S4", "mean"),
                                                       IC250=("IC250", "mean")).reset_index()
    by.insert(0, "market", mk)
    by.round(5).to_csv(SL.EXP / f"select_explore_byyear_{mk}.csv", index=False)
    fp = SL.EXP / f"select_comp_bydate_{mk}.csv"
    if fp.exists():
        c = pd.read_csv(fp)
        c["year"] = pd.to_datetime(c["date"]).dt.year
        cm = c.groupby(["arm", "year", "month"])[["d_R10", "d_R", "d_medR", "d_wR10", "top_R10", "pool_R10"]].mean().reset_index()
        cy = cm.groupby(["arm", "year"]).agg(months=("month", "nunique"), d_R10=("d_R10", "mean"), d_R=("d_R", "mean"), d_medR=("d_medR", "mean"),
                                             d_wR10=("d_wR10", "mean"), top_R10=("top_R10", "mean"), pool_R10=("pool_R10", "mean")).reset_index()
        cy.insert(0, "market", mk)
        cy.round(5).to_csv(SL.EXP / f"select_explore_comp_byyear_{mk}.csv", index=False)
        pd.set_option("display.width", 250)
        print(cy.round(3).to_string(index=False))
    # ---- 결과를 본 뒤에 더한 것: 합성 점수를 신호처럼 3등분한 차이(상위 15가 아니라 넓게 보았을 때 가르는가). 가짜 신호 분포에 대어 본 p 와 함께.
    ct = comp_terciles(data, mk)
    ct.round(5).to_csv(SL.EXP / f"select_explore_comp_terciles_{mk}.csv", index=False)
    pd.set_option("display.width", 250)
    pd.set_option("display.max_rows", 300)
    print(ct.round(3).to_string(index=False))
    print(pr[["universe", "a", "b", "sample", "months", "R10_GG", "R10_GB", "R10_BG", "R10_BB", "GG_minus_BB", "GG_minus_BB_lo", "GG_minus_BB_hi", "a_effect", "b_effect",
              "interaction"]].round(3).to_string(index=False))
    print(hz.round(4).to_string(index=False))
    sel = by[by["signal"].isin(passed) & (by["universe"] == "NC")]
    print(sel.pivot_table(index="signal", columns="year", values="S1").round(3).to_string())
    print(f"끝 · {time.time() - t0:.0f}s", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
