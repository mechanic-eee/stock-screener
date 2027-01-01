#!/usr/bin/env python3
"""scoreq_lib.py — 점수 질문 검증(2027-01-01) 공용 함수. 네트워크 없음, 운영 코드 변경 없음.

사전 등록: exports/score_questions_prereg_2027-01-01.md
  - 합성 = 운영과 동일(자료가 있는 신호만 가중합 ÷ 그 가중치 합). 순위·IC·부트스트랩은 wopt_lib 그대로.
  - 표본 세 가지: 표본내(KR 클린 11날짜 / US 31날짜) · 표본외 12월분(2025-03 ~ 2026-06 코호트의 끝난 칸)
    · 새 칸(12월 22일 이후 거의 끝난 칸 — scoreq_fresh.py 가 만든 수익률).

입력 파일은 exports/ 에서 찾고, 없으면 환경변수 SCOREQ_DATA 가 가리키는 폴더에서 읽는다(읽기만).
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import wopt_lib as L  # noqa: E402

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

ROOT, EXP = L.ROOT, L.EXP
H = (60, 120, 250)
LIVE = {"drawdown": .10, "atr_risk": .20, "fundamental": .25, "altman_z": .18, "piotroski": .20, "gross_profit": .10}
OOS_LAST = pd.Timestamp("2026-06-30")          # 12월분 표본외의 마지막 코호트
# 새 칸: (시장, 코호트 날짜) → 명목 지평. 실제 거래일 수는 scoreq_fresh.py 가 달력에서 센다.
FRESH_CELLS = {"KR": {"2026-09-30": 60, "2026-06-30": 120, "2025-12-31": 250},
               "US": {"2026-09-30": 60, "2025-12-31": 250}}
SHAPES = ("top15", "top30", "top50", "topQ20", "botD10", "med30")


def data_path(name: str) -> Path:
    p = EXP / name
    if p.exists():
        return p
    ro = os.environ.get("SCOREQ_DATA")
    if ro and (Path(ro) / name).exists():
        return Path(ro) / name
    raise FileNotFoundError(f"{name}: exports/ 에도 SCOREQ_DATA 에도 없다")


def load(market: str) -> pd.DataFrame:
    """options_panel + 새 칸 수익률(fresh_60/120/250). 행 순서는 (date, ticker)."""
    df = pd.read_parquet(data_path(f"options_panel_{market}.parquet"))
    df["date"] = pd.to_datetime(df["date"])
    for h in H:
        df[f"fresh_{h}"] = np.nan
    fp = EXP / "scoreq_fresh_returns.csv"
    if fp.exists():
        fr = pd.read_csv(fp, dtype={"ticker": str})
        fr = fr[fr["market"] == market].copy()
        fr["date"] = pd.to_datetime(fr["date"])
        for h in H:
            sub = fr[fr["h_nominal"] == h][["ticker", "date", "fwd"]].rename(columns={"fwd": f"_f{h}"})
            if len(sub):
                df = df.merge(sub, on=["ticker", "date"], how="left")
                df[f"fresh_{h}"] = df.pop(f"_f{h}")
    # 2026-09-30 코호트의 재무 신호: 12월 패널에는 비어 있다 → scoreq_fund_sept.py 가 로컬 캐시로 만든 값을 채운다
    fp = EXP / "scoreq_fund_2026-09-30.csv"
    if fp.exists():
        fs = pd.read_csv(fp, dtype={"ticker": str})
        fs = fs[fs["market"] == market].copy()
        fs["date"] = pd.to_datetime(fs["date"])
        sc = [c for c in fs.columns if c.startswith("_score_")]
        df = df.merge(fs[["ticker", "date", *sc]].rename(columns={c: f"{c}__s" for c in sc}), on=["ticker", "date"], how="left")
        for c in sc:
            df[c] = df[c].where(df[c].notna(), df[f"{c}__s"])
            df = df.drop(columns=f"{c}__s")
    return df.sort_values(["date", "ticker"]).reset_index(drop=True)


def col(df: pd.DataFrame, key: str) -> np.ndarray:
    for c in (f"_x_{key}", f"_opt_{key}", f"_score_{key}"):
        if c in df.columns:
            return df[c].to_numpy(float)
    raise KeyError(key)


def comp(df: pd.DataFrame, w: dict) -> np.ndarray:
    """운영 합성: sum(w·점수) / sum(w) — 자료가 있는 신호만. 가중치 0인 신호는 건너뛴다."""
    keys = [k for k, x in w.items() if x > 0]
    S = np.column_stack([col(df, k) for k in keys])
    return L.composite(S, np.array([w[k] for k in keys], dtype=float))


class Sample:
    """날짜별로 묶은 표본. cells = [(수익률 열, 지평 라벨)]."""

    def __init__(self, df: pd.DataFrame, name: str, cells: list[tuple[str, int]]):
        self.name, self.cells = name, cells
        self.df = df.reset_index(drop=True)
        d = self.df["date"].to_numpy()
        self.dates = sorted(pd.Timestamp(x) for x in np.unique(d))
        self.idx = [np.flatnonzero(d == np.datetime64(x)) for x in self.dates]
        self.R = {c: self.df[c].to_numpy(float) for c, _ in cells}

    def ok(self, retcol: str) -> list[int]:
        r = self.R[retcol]
        return [i for i, ix in enumerate(self.idx) if np.isfinite(r[ix]).sum() >= 8]

    def ic(self, score: np.ndarray, retcol: str) -> np.ndarray:
        """끝난 날짜(수익률 8종목 이상)의 날짜별 IC."""
        r = self.R[retcol]
        return np.array([L.spearman_ic(score[self.idx[i]], r[self.idx[i]]) for i in self.ok(retcol)])

    def shapes(self, score: np.ndarray, retcol: str) -> dict[str, np.ndarray]:
        r = self.R[retcol]
        rows = [shape_edges(score[self.idx[i]], r[self.idx[i]]) for i in self.ok(retcol)]
        return {k: np.array([x[k] for x in rows]) for k in SHAPES}


def samples(df: pd.DataFrame, market: str) -> dict[str, Sample]:
    fw = [(f"fwd_{h}", h) for h in H]
    ins = df[(df["sample"] == "in") & df["clean"]]
    oos = df[(df["sample"] == "oos") & (df["date"] <= OOS_LAST)]
    fr_dates = [pd.Timestamp(d) for d in FRESH_CELLS[market]]
    fresh = df[(df["sample"] == "oos") & df["date"].isin(fr_dates)]
    if os.environ.get("SCOREQ_FRESH_FUND_ONLY"):        # 민감도: 새 칸에서 재무 신호(fundamental)가 있는 종목만
        fresh = fresh[fresh["_score_fundamental"].notna()]
    return {"in": Sample(ins, "표본내", fw), "oos": Sample(oos, "표본외(12월분)", fw),
            "fresh": Sample(fresh, "새 칸", [(f"fresh_{h}", h) for h in H])}


def shape_edges(c: np.ndarray, r: np.ndarray) -> dict[str, float]:
    """한 날짜: 상위 N 평균 − 코호트 평균(%p), 하위 10% 평균 − 코호트 평균, 상위 30 중앙값 − 코호트 중앙값."""
    m = np.isfinite(c) & np.isfinite(r)
    out = {k: np.nan for k in SHAPES}
    n = int(m.sum())
    if n < 20:
        return out
    cc, rr = c[m], r[m]
    rs = rr[np.argsort(-cc, kind="mergesort")]
    base = rr.mean()
    for N in (15, 30, 50):
        if n >= 2 * N:
            out[f"top{N}"] = rs[:N].mean() - base
    out["topQ20"] = rs[:max(1, int(round(n * 0.2)))].mean() - base
    out["botD10"] = rs[-max(1, int(round(n * 0.1))):].mean() - base
    if n >= 60:
        out["med30"] = float(np.median(rs[:30]) - np.median(rr))
    return out


def ic_table(s: Sample, score: np.ndarray) -> dict:
    """지평별 (평균 IC, t, 양수 날짜 수, 날짜 수) + 헤드라인(지평 평균의 평균)."""
    out, means = {}, []
    for c, h in s.cells:
        a = s.ic(score, c)
        m, t, pos, n = L.ic_stats(a)
        out[h] = {"ic": m, "t": t, "pos": int(round(pos * n)) if n else 0, "n": n}
        if n:
            means.append(m)
    out["head"] = float(np.mean(means)) if means else np.nan
    return out


def delta(s: Sample, base: np.ndarray, var: np.ndarray, boot: bool = True) -> dict:
    """Δ = IC(변형) − IC(현행), 날짜별. 지평별 평균·CI·이긴 날짜 수, 헤드라인 Δ(지평 평균의 평균)와 그 CI.

    헤드라인 CI는 날짜별 헤드라인 Δ(그 날짜에 끝난 지평들의 평균)를 블록 부트스트랩한다. 표본내에서는
    모든 날짜에 세 지평이 다 있어 '지평 평균의 평균'과 같고, 표본외에서는 날짜마다 지평 수가 달라 참고용이다."""
    out, means, per_date = {}, [], {}
    for c, h in s.cells:
        ok = s.ok(c)
        d = s.ic(var, c) - s.ic(base, c)
        rec = {"d": float(np.nanmean(d)) if len(d) else np.nan, "n": len(d), "win": int(np.nansum(d > 0)),
               "lo": np.nan, "hi": np.nan, "lo2": np.nan, "hi2": np.nan, "series": d}
        if boot and len(d) >= 3:
            _, rec["lo"], rec["hi"], _ = L.block_boot_ci(d, block=4)
            _, rec["lo2"], rec["hi2"], _ = L.block_boot_ci(d, block=2)
        out[h] = rec
        if len(d):
            means.append(rec["d"])
        for i, x in zip(ok, d):
            per_date.setdefault(i, []).append(x)
    hs = np.array([np.nanmean(v) for _, v in sorted(per_date.items())]) if per_date else np.array([])
    head = {"d": float(np.mean(means)) if means else np.nan, "lo": np.nan, "hi": np.nan, "lo2": np.nan, "hi2": np.nan,
            "series": hs, "dates": [s.dates[i] for i in sorted(per_date)]}
    if boot and len(hs) >= 3:
        _, head["lo"], head["hi"], _ = L.block_boot_ci(hs, block=4)
        _, head["lo2"], head["hi2"], _ = L.block_boot_ci(hs, block=2)
    out["head"] = head
    return out


def shape_delta(s: Sample, base: np.ndarray, var: np.ndarray) -> dict:
    """형태별: 현행 수준, 변형 수준, 차이(날짜 평균) — 지평별 + 지평 평균."""
    out = {k: {} for k in SHAPES}
    for c, h in s.cells:
        a, b = s.shapes(base, c), s.shapes(var, c)
        for k in SHAPES:
            if len(a[k]) and np.isfinite(a[k]).any():
                out[k][h] = (float(np.nanmean(a[k])), float(np.nanmean(b[k])), float(np.nanmean(b[k] - a[k])))
    for k in SHAPES:
        v = [x[2] for x in out[k].values()]
        out[k]["avg"] = float(np.mean(v)) if v else np.nan
    return out


def f3(x) -> str:
    return "  —   " if x is None or not np.isfinite(x) else f"{x:+.3f}"


def f1(x) -> str:
    return "  — " if x is None or not np.isfinite(x) else f"{x:+.1f}"


def ci(lo, hi) -> str:
    if not (np.isfinite(lo) and np.isfinite(hi)):
        return "[—]"
    return f"[{lo:+.3f}, {hi:+.3f}]" + ("*" if (lo > 0 or hi < 0) else "")


# --------------------------------------------------------------------------- #
# 변형 묶음 평가 (질문 1·2·4 공통)
# --------------------------------------------------------------------------- #
def run_variants(df: pd.DataFrame, market: str, base_w: dict, variants: dict[str, dict]):
    """반환: (Δ 행, 형태 행, 날짜별 행, 기준선 행). 표본 = in / oos / fresh."""
    d_rows, s_rows, p_rows, b_rows = [], [], [], []
    for sname, s in samples(df, market).items():
        if not len(s.df):
            continue
        base = comp(s.df, base_w)
        bt = ic_table(s, base)
        for c, h in s.cells:
            if bt[h]["n"]:
                b_rows.append({"market": market, "sample": sname, "h": h, **bt[h]})
        b_rows.append({"market": market, "sample": sname, "h": "head", "ic": bt["head"]})
        for vname, w in variants.items():
            var = comp(s.df, w)
            dl = delta(s, base, var, boot=(sname != "fresh"))
            for c, h in s.cells:
                r = dl[h]
                if r["n"]:
                    d_rows.append({"market": market, "sample": sname, "variant": vname, "h": h, "d": r["d"], "lo": r["lo"],
                                   "hi": r["hi"], "lo2": r["lo2"], "hi2": r["hi2"], "n": r["n"], "win": r["win"]})
                    for dt, x in zip([s.dates[i] for i in s.ok(c)], r["series"]):
                        p_rows.append({"market": market, "sample": sname, "variant": vname, "h": h,
                                       "date": str(dt.date()), "d": float(x)})
            hd = dl["head"]
            d_rows.append({"market": market, "sample": sname, "variant": vname, "h": "head", "d": hd["d"], "lo": hd["lo"],
                           "hi": hd["hi"], "lo2": hd["lo2"], "hi2": hd["hi2"], "n": len(hd["series"]),
                           "win": int(np.nansum(hd["series"] > 0)),
                           "loo_min": float(min((hd["series"].sum() - x) / (len(hd["series"]) - 1) for x in hd["series"]))
                           if len(hd["series"]) > 1 else np.nan})
            sd = shape_delta(s, base, var)
            for k in SHAPES:
                for h, v in sd[k].items():
                    if h == "avg":
                        s_rows.append({"market": market, "sample": sname, "variant": vname, "shape": k, "h": "avg",
                                       "base": np.nan, "var": np.nan, "d": v})
                    else:
                        s_rows.append({"market": market, "sample": sname, "variant": vname, "shape": k, "h": h,
                                       "base": v[0], "var": v[1], "d": v[2]})
    return d_rows, s_rows, p_rows, b_rows


def print_delta(dd: pd.DataFrame, title: str) -> None:
    print(f"\n{title}")
    for (mk, sname), g in dd.groupby(["market", "sample"], sort=False):
        hs = [h for h in H if (g["h"] == h).any()]
        print(f"  [{mk} · {sname}] Δ IC [95% CI, 블록 4분기] (이긴 날짜/날짜 수)")
        for v, gv in g.groupby("variant", sort=False):
            cells = []
            for h in hs:
                r = gv[gv["h"] == h].iloc[0]
                cells.append(f"{h}d {f3(r['d'])} {ci(r['lo'], r['hi'])} ({int(r['win'])}/{int(r['n'])})")
            r = gv[gv["h"] == "head"].iloc[0]
            print(f"    {v:<14} " + " | ".join(cells) + f" || 헤드라인 {f3(r['d'])} {ci(r['lo'], r['hi'])}")


def print_shapes(sd: pd.DataFrame, title: str, shapes=("top15", "top30", "top50", "botD10", "med30")) -> None:
    print(f"\n{title}")
    for (mk, sname), g in sd.groupby(["market", "sample"], sort=False):
        print(f"  [{mk} · {sname}] 현행 대비 변화 %p, 세 지평 평균 (괄호 = 60/120/250d)")
        for v, gv in g.groupby("variant", sort=False):
            cells = []
            for k in shapes:
                a = gv[(gv["shape"] == k) & (gv["h"] == "avg")]
                per = [gv[(gv["shape"] == k) & (gv["h"] == h)]["d"] for h in H]
                per = "/".join(f1(x.iloc[0]) if len(x) else " — " for x in per)
                cells.append(f"{k} {f1(a['d'].iloc[0]) if len(a) else ' — '} ({per})")
            print(f"    {v:<14} " + " · ".join(cells))
