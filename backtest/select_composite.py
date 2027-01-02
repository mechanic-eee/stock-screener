#!/usr/bin/env python3
"""select_composite.py — 선별 지표 탐색: **합성 점수**(사전 등록 §8)와 그 **포지션 단위 판정**(§9.1). 네트워크 없음.

  python backtest/select_composite.py --market KR|US [--data <큰 자료 폴더>]

합성의 구성원은 발견 표본에서 정해진 것(exports/select_pass_{KR,US}.json)을 그대로 읽는다 — 이 스크립트는 아무것도 고르지 않는다.
  K_KR = 한국 덜 빠진 종목 풀 F 에서 발견 통과한 신호, K_US = 미국에서 같은 것, K_BOTH = 두 시장 모두(없으면 만들지 않는다).
  표준화·동일가중 평균·자르는 순서는 select_lib.add_composites / top_flags.
한 시장에서 정해진 합성도 다른 시장에 그대로 적용해 본다(판정 규칙 1의 "다른 시장에서 같은 부호").

포지션 단위: 신호일마다(창이 끝난 신호일) 상위 15(게이트 통과분, 5종목 이상일 때)와 그 모집단 풀 F 전체의
  평균 R · 중앙값 R · 평균 R10 · 평균 wR10 · 손절 비율 · ret250 의 지수 대비. 차이를 달 단위로 모아 평균·범위·앞선 달의 비율.
  한 종목 빼기: 상위 목록에 나온 종목을 하나씩(상위·풀 양쪽에서) 빼고 다시 → 최소 ~ 최대, 가장 크게 기여한 종목을 뺀 값, 세 종목을 뺀 값.
참고 행: 지금의 방식(U50 · L), 덜 빠진 종목 · Lx(전제 검증의 숫자와 같은지 보는 대조).
모집단별 풀의 수준(필터 변형의 포지션 단위 참고): U50 · U30 · NC · UALL · D30 · U5075 의 풀 F 평균 R 등과 U50 대비 차이.

출력: <data>/<시장>_select/comp_<줄>.parquet(합성 점수와 상위 표시) · exports/select_comp_members.json ·
      exports/select_comp_positions_<시장>.csv · select_comp_lono_<시장>.csv · select_comp_bydate_<시장>.csv · select_pools_<시장>.csv
"""
from __future__ import annotations

import argparse
import json
import time

import numpy as np
import pandas as pd

import select_lib as SL

SL.block_network()

STATS = ["R", "medR", "R10", "wR10", "stop250", "stop60", "xidx"]
REFS = {"REF_U50_L": ("U50", "L"), "REF_NC_Lx": ("NC", "Lx"), "REF_UALL_Lx": ("UALL", "Lx")}


def date_stats(g: pd.DataFrame) -> dict:
    R = g["R"].to_numpy(float)
    return {"R": float(R.mean()), "medR": float(np.median(R)), "R10": float(g["R10"].mean()), "wR10": float(g["wR10"].mean()),
            "stop250": float(g["stop250"].mean()), "stop60": float(g["stop60"].mean()), "xidx": float((g["ret250"] - g["idx250"]).mean())}


def by_date(P: pd.DataFrame, top_col: str, u: str, drop: set | None = None) -> pd.DataFrame:
    """신호일마다 상위 목록과 풀 F(모집단 u)의 통계와 차이. P = 창이 끝난 풀 F 행들(네 줄)."""
    x = P[SL.umask(P["dd"].to_numpy(float), u)]
    if drop:
        x = x[~x["ticker"].isin(drop)]
    rows = []
    for (line, date), g in x.groupby(["line", "date"], sort=True):
        t = g[g[top_col].to_numpy(bool)]
        if len(t) < 5 or len(g) < SL.MIN_NAMES:
            continue
        a, b = date_stats(t), date_stats(g)
        rec = {"line": line, "date": date, "n_top": len(t), "n_pool": len(g)}
        for k in STATS:
            rec[f"top_{k}"], rec[f"pool_{k}"], rec[f"d_{k}"] = a[k], b[k], a[k] - b[k]
        rows.append(rec)
    out = pd.DataFrame(rows)
    if len(out):
        out["month"] = SL.month_key(out["date"])
    return out


class Lono:
    """한 종목 빼기를 빠르게: 신호일마다 (종목, R, R10, wR10, 상위 여부)를 배열로 두고, 뺀 종목이 있는 신호일만 다시 계산한다.
    by_date(…, drop={t}) 의 d_R10·d_R·d_medR·d_wR10 달 평균과 같은 값을 낸다(같은 조건: 상위 5종목 이상, 풀 30종목 이상)."""

    def __init__(self, Ps: pd.DataFrame, top_col: str, u: str):
        x = Ps[SL.umask(Ps["dd"].to_numpy(float), u)]
        self.groups, self.where = [], {}
        for (line, date), g in x.groupby(["line", "date"], sort=True):
            tk = g["ticker"].to_numpy()
            V = g[["R", "R10", "wR10"]].to_numpy(float)
            top = g[top_col].to_numpy(bool)
            gi = len(self.groups)
            self.groups.append((SL.month_key([date])[0], tk, V, top))
            for j, t in enumerate(tk):
                self.where.setdefault(t, []).append((gi, j))
        self.base = [self._stat(tk, V, top, None) for _m, tk, V, top in self.groups]
        self.months = np.array([g[0] for g in self.groups])

    @staticmethod
    def _stat(tk, V, top, skip):
        if skip is not None:
            keep = np.ones(len(tk), dtype=bool)
            keep[skip] = False
            V, top = V[keep], top[keep]
        if top.sum() < 5 or len(top) < SL.MIN_NAMES:
            return None
        T = V[top]
        return (T[:, 1].mean() - V[:, 1].mean(), T[:, 0].mean() - V[:, 0].mean(), np.median(T[:, 0]) - np.median(V[:, 0]), T[:, 2].mean() - V[:, 2].mean())

    def drop(self, tickers) -> tuple:
        """(d_R10, d_R, d_medR, d_wR10)의 달 평균 — tickers 를 상위·풀 양쪽에서 뺀 뒤."""
        skip: dict = {}
        for t in tickers:
            for gi, j in self.where.get(t, ()):
                skip.setdefault(gi, []).append(j)
        vals = list(self.base)
        for gi, js in skip.items():
            _m, tk, V, top = self.groups[gi]
            vals[gi] = self._stat(tk, V, top, js)
        ok = [i for i, v in enumerate(vals) if v is not None]
        if not ok:
            return (np.nan,) * 4
        A = pd.DataFrame([vals[i] for i in ok]).groupby(self.months[ok]).mean()
        return tuple(float(x) for x in A.mean(axis=0))


def month_summary(bd: pd.DataFrame) -> dict:
    if not len(bd):
        return {"months": 0}
    m = bd.groupby("month")[[c for c in bd.columns if c.startswith(("top_", "pool_", "d_"))]].mean().sort_index()
    rec = {"months": int(len(m)), "dates": int(len(bd)), "n_top": float(bd["n_top"].mean()), "n_pool": float(bd["n_pool"].mean())}
    for k in STATS:
        rec[f"top_{k}"], rec[f"pool_{k}"] = float(m[f"top_{k}"].mean()), float(m[f"pool_{k}"].mean())
        b = SL.boot(m[f"d_{k}"].to_numpy(float))
        rec.update({f"d_{k}": b["mean"], f"d_{k}_lo": b["lo"], f"d_{k}_hi": b["hi"], f"d_{k}_pos": b["pos"]})
    return rec


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--market", required=True, choices=SL.MARKETS)
    ap.add_argument("--data", default=None)
    args = ap.parse_args()
    mk = args.market
    data = SL.data_dir(args.data)
    t0 = time.time()
    members = SL.comp_members()
    (SL.EXP / "select_comp_members.json").write_text(json.dumps(
        {"members": members, "signs": {k: SL.SIG_SIGN[k] for v in members.values() for k in v},
         "rule": "발견 표본(덜 빠진 종목 풀 F)에서 통과한 신호의 동일가중 평균. dd·size_tv 제외. 해당 신호가 없는 합성은 만들지 않는다."},
        ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[{mk}] 합성 구성원: {members}", flush=True)
    frames = []
    arms: dict = {}          # 이름 → (모집단, 상위 표시 열)
    for line in SL.LINES:
        f = SL.load_panel(data, mk, line, with_tgt=True)
        f = SL.add_composites(f, members)
        dd, f4, ok = f["dd"].to_numpy(float), f["fund4"].to_numpy(bool), f["gate_f"].to_numpy(bool)
        for name in members:
            for u in ("NC", "UALL"):
                col = f"top_{name}_{u}"
                f[col] = SL.top_flags(f, f"comp_{name}_{u}", SL.umask(dd, u) & f4, ok)
                arms[f"{name}_{u}"] = (u, col)
        for name, (u, sc) in REFS.items():
            col = f"top_{name}"
            f[col] = SL.top_flags(f, sc, SL.umask(dd, u) & f4, ok)
            arms[name] = (u, col)
        keep = ["ticker", "date", "k"] + [c for c in f.columns if c.startswith(("comp_", "top_"))]
        f[keep].to_parquet(SL.sel_dir(data, mk) / f"comp_{line}.parquet", index=False)
        frames.append(f[["ticker", "date", "line", "dd", "gate_f", "complete", "disc", "R", "R10", "wR10", "stop250", "stop60", "ret250", "idx250"]
                        + [c for c in f.columns if c.startswith("top_")]])
    A = pd.concat(frames, ignore_index=True)
    P = A[A["gate_f"].to_numpy(bool) & A["complete"].to_numpy(bool) & np.isfinite(A["R"].to_numpy(float))].reset_index(drop=True)
    print(f"  창이 끝난 풀 F 행 {len(P):,} · {time.time() - t0:.0f}s", flush=True)
    samples = {"발견": P["disc"].to_numpy(bool), "보류": ~P["disc"].to_numpy(bool), "전체": np.ones(len(P), dtype=bool)}
    rows, lono, bydate = [], [], []
    for arm, (u, col) in arms.items():
        for smp, sm in samples.items():
            Ps = P[sm]
            bd = by_date(Ps, col, u)
            rec = {"market": mk, "arm": arm, "universe": u, "sample": smp, **month_summary(bd)}
            if len(bd):
                bdx = bd.assign(market=mk, arm=arm, sample=smp)
                if smp != "전체":
                    bydate.append(bdx[["market", "arm", "sample", "line", "date", "month", "n_top", "n_pool"] + [f"{p}_{k}" for p in ("top", "pool", "d") for k in STATS]])
            # ---- 한 종목 빼기(상위 목록에 나온 종목만)
            if smp in ("보류", "발견") and len(bd):
                tp = Ps[Ps[col].to_numpy(bool) & SL.umask(Ps["dd"].to_numpy(float), u)]
                contrib = tp.groupby("ticker")["R"].sum().sort_values(ascending=False)
                LN = Lono(Ps, col, u)
                res = [(t, *LN.drop([t])) for t in contrib.index]
                if res:
                    arr = np.array([r[1:] for r in res])
                    top1, top3 = {contrib.index[0]}, set(contrib.index[:3])
                    s1, s3 = month_summary(by_date(Ps, col, u, drop=top1)), month_summary(by_date(Ps, col, u, drop=top3))
                    rec.update(lono_names=len(res), lono_R10_min=float(arr[:, 0].min()), lono_R10_max=float(arr[:, 0].max()),
                               lono_R_min=float(arr[:, 1].min()), lono_R_max=float(arr[:, 1].max()),
                               lono_medR_min=float(arr[:, 2].min()), lono_medR_max=float(arr[:, 2].max()),
                               top1_name=contrib.index[0], top1_R_sum=float(contrib.iloc[0]),
                               ex1_d_R10=s1.get("d_R10"), ex1_d_R10_lo=s1.get("d_R10_lo"), ex1_d_R10_hi=s1.get("d_R10_hi"), ex1_d_R=s1.get("d_R"),
                               ex1_d_medR=s1.get("d_medR"), ex1_d_wR10=s1.get("d_wR10"),
                               top3_names=" ".join(contrib.index[:3]), ex3_d_R10=s3.get("d_R10"), ex3_d_R10_lo=s3.get("d_R10_lo"),
                               ex3_d_R10_hi=s3.get("d_R10_hi"), ex3_d_R=s3.get("d_R"), ex3_d_medR=s3.get("d_medR"), ex3_d_wR10=s3.get("d_wR10"))
                    for t, a, b, c, d in res:
                        lono.append({"market": mk, "arm": arm, "sample": smp, "dropped": t, "top_R_sum": float(contrib[t]), "d_R10": a, "d_R": b, "d_medR": c, "d_wR10": d})
            rows.append(rec)
        print(f"  {arm} 끝 · {time.time() - t0:.0f}s", flush=True)
    out = pd.DataFrame(rows)
    out.round(5).to_csv(SL.EXP / f"select_comp_positions_{mk}.csv", index=False)
    pd.DataFrame(lono).round(5).to_csv(SL.EXP / f"select_comp_lono_{mk}.csv", index=False)
    if bydate:
        pd.concat(bydate, ignore_index=True).round(5).to_csv(SL.EXP / f"select_comp_bydate_{mk}.csv", index=False)
    # ---- 모집단별 풀 F 의 수준과 U50 대비(달 단위)
    prow = []
    dd = P["dd"].to_numpy(float)
    per = {}
    for u in ("U50", "U30", "NC", "UALL", "D30", "U5075"):
        x = P[SL.umask(dd, u)]
        recs = []
        for (line, date), g in x.groupby(["line", "date"], sort=True):
            if len(g) < SL.MIN_NAMES:
                continue
            recs.append({"line": line, "date": date, "n": len(g), **date_stats(g)})
        d = pd.DataFrame(recs)
        d["month"] = SL.month_key(d["date"])
        d["disc"] = (d["date"] <= SL.SPLIT[mk]).to_numpy()
        per[u] = d
    for smp in ("발견", "보류", "전체"):
        base = per["U50"] if smp == "전체" else per["U50"][per["U50"]["disc"] == (smp == "발견")]
        mb = base.groupby("month")[STATS + ["n"]].mean()
        for u, d in per.items():
            x = d if smp == "전체" else d[d["disc"] == (smp == "발견")]
            m = x.groupby("month")[STATS + ["n"]].mean()
            rec = {"market": mk, "universe": u, "sample": smp, "months": int(len(m)), "names_per_date": float(m["n"].mean())}
            for k in STATS:
                b = SL.boot(m[k].to_numpy(float))
                rec.update({k: b["mean"], f"{k}_lo": b["lo"], f"{k}_hi": b["hi"]})
                j = m[[k]].join(mb[[k]], rsuffix="_b", how="inner")
                bb = SL.boot((j[k] - j[f"{k}_b"]).to_numpy(float))
                rec.update({f"d_{k}": bb["mean"], f"d_{k}_lo": bb["lo"], f"d_{k}_hi": bb["hi"], f"d_{k}_pos": bb["pos"]})
            prow.append(rec)
    pd.DataFrame(prow).round(5).to_csv(SL.EXP / f"select_pools_{mk}.csv", index=False)
    pd.set_option("display.width", 260)
    pd.set_option("display.max_rows", 200)
    cols = ["arm", "sample", "months", "n_top", "n_pool", "top_R10", "pool_R10", "d_R10", "d_R10_lo", "d_R10_hi", "d_R10_pos", "d_medR", "d_medR_lo", "d_medR_hi",
            "d_R", "d_wR10", "d_stop250", "d_xidx", "ex1_d_R10", "ex3_d_R10", "lono_R10_min"]
    print(out[[c for c in cols if c in out.columns]].round(3).to_string(index=False))
    print(pd.DataFrame(prow)[["universe", "sample", "months", "names_per_date", "R", "R10", "medR", "wR10", "stop250", "xidx", "d_R10", "d_R10_lo", "d_R10_hi", "d_wR10", "d_stop250"]].round(3).to_string(index=False))
    print(f"끝 · {time.time() - t0:.0f}s", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
