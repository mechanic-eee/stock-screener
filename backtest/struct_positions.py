#!/usr/bin/env python3
"""struct_positions.py — 매매 구조 검증(2027-01-01)의 포지션 단위 비교(사전 등록 §5). 계좌 한도 없이, 매달 말 순위 상위 15 후보를
전부 하나씩 산 것으로 치고 출구 규칙만 바꾼다. 네트워크 없음.

  python backtest/struct_positions.py              # KR 8줄 + US 4줄, 약 6분 (메모리: 미국 약 1GB)

줄(진입일 × 순위의 ATR 정의)마다 순위 상위 15를 잰다. 게이트를 통과한 후보 풀은 순위와 무관하므로 진입일마다 하나다.

포지션 하나 = 계획 수량 1주(1차 0.5주를 진입 봉 시가에, 2차 0.5주를 15봉 뒤 시가에 — 계좌와 같다). 비용 포함.
  R배수      = 손익 ÷ (2.5 × ATR)  → 위험 1%로 샀다면 계좌에 준 영향(%)
  수익률     = 손익 ÷ 넣은 돈
  자리 일수  = 진입 봉부터 마지막 매도까지의 시장 거래일
판정 단위는 신호 날짜: 날짜마다 평균을 내고, 날짜를 12개월 블록으로 다시 뽑아(5,000회) 95% 범위를 낸다.

출력(exports/): struct_positions_levels.csv · struct_positions_contrasts.csv · struct_positions_lines.csv(줄 전체의 부호) ·
  struct_positions_reentry.csv · struct_positions_bridge.csv(12-29 실험과의 대조, 월말 두 줄)
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

import struct_core as S  # noqa: E402
import struct_designs as SD  # noqa: E402
from struct_run import CACHE  # noqa: E402

EXP = S.EXP
B, BLOCK, SEED = 5000, 12, 20270101
BRIDGE = {"KR": ("2022-06-30", "2024-12-31"), "US": ("2017-12-31", "2024-12-31")}


def rows_for(M: S.SMarket, name: str, xs: S.XSpec, groups: list[list[S.Cand]], universe: str) -> pd.DataFrame:
    cb, cs = S.COSTS[M.mk]
    out = []
    for k, cands in enumerate(groups):
        cp = M.cp[k]
        for c in cands:
            p = M.gpath(c, k, xs)
            sh1, sh2 = 0.5, (0.5 if p.t2 != -1 else 0.0)
            base = sh1 * p.entry + sh2 * p.t2_px
            paid = base * (1 + cb)
            held = sh1 + sh2
            got = 0.0
            if p.part_d != -1:
                sold = held * p.part_frac
                got += sold * p.part_px * (1 - cs)
                held -= sold
            got += held * p.exit_px * ((1 - cs) if p.kind != "open" else 1.0)
            pnl = got - paid
            if p.part_raw is not None:                       # 한 번에 전량 매수, 비용 없음(12-29 실험 방식)
                single = 0.5 * (p.part_raw[1] / p.entry - 1.0) + 0.5 * (p.exit_px / p.entry - 1.0)
            else:
                single = p.exit_px / p.entry - 1.0
            out.append({"k": k, "date": M.dates[k], "ticker": c.ticker, "rank": c.rank, "spec": name, "universe": universe,
                        "kind": p.kind, "r": pnl / (S.STOP_K * p.atr), "ret": pnl / base, "single": single,
                        "slot": p.x - p.e0, "x": p.x, "trig": p.trig, "t2": p.t2 != -1, "tp": p.part_bar >= 0,
                        "tp_sold": p.part_d != -1, "complete": cp + max(xs.hold, 250) <= M.nd - 1,
                        "complete500": cp + 500 <= M.nd - 1, "atr_pct": c.atr_pct})
    return pd.DataFrame(out)


def boot_index(n: int, block: int = BLOCK) -> np.ndarray:
    rng = np.random.default_rng(SEED)
    nb = int(np.ceil(n / block))
    starts = rng.integers(0, n, size=(B, nb))
    return ((starts[:, :, None] + np.arange(block)[None, None, :]) % n).reshape(B, -1)[:, :n]


def ci_mean(v: np.ndarray, block: int = BLOCK) -> tuple[float, float, float]:
    """날짜별 값 v(날짜 순)의 평균, 블록 부트스트랩 95% 범위(월말 날짜는 12개월 블록, 분기말 날짜는 4분기 블록)."""
    n = len(v)
    if n < 8:
        return float(v.mean()) if n else np.nan, np.nan, np.nan
    m = v[boot_index(n, block)].mean(axis=1)
    return float(v.mean()), float(np.quantile(m, 0.025)), float(np.quantile(m, 0.975))


def level(df: pd.DataFrame, split: pd.Timestamp) -> dict:
    by = df.groupby("date")
    d_r, d_ret = by["r"].mean(), by["ret"].mean()
    closed = df[df["kind"] != "open"]
    front = d_r[d_r.index <= split]
    back = d_r[d_r.index > split]
    return {"n_dates": int(len(d_r)), "n_pos": int(len(df)), "r_mean": float(d_r.mean()), "r_median": float(df["r"].median()),
            "r_p05": float(df["r"].quantile(0.05)), "r_min": float(df["r"].min()), "r_front": float(front.mean()) if len(front) else np.nan,
            "r_back": float(back.mean()) if len(back) else np.nan,
            "ret_mean": float(d_ret.mean()), "ret_median": float(df["ret"].median()), "ret_p05": float(df["ret"].quantile(0.05)),
            "ret_min": float(df["ret"].min()), "win": float((df["r"] > 0).mean()),
            "stop_share": float((closed["kind"] == "stop").mean()) if len(closed) else np.nan,
            "tstop_share": float((closed["kind"] == "tstop").mean()) if len(closed) else np.nan,
            "rank_share": float((closed["kind"] == "rank").mean()) if len(closed) else np.nan,
            "open_share": float((df["kind"] == "open").mean()), "tp_share": float(df["tp"].mean()),
            "tp_sold_share": float(df["tp_sold"].mean()), "t2_share": float(df["t2"].mean()),
            "slot_mean": float(df["slot"].mean()), "slot_eff": float(df["r"].sum() / df["slot"].sum() * 250.0),
            "top10pct_share_of_r": float(df["r"].nlargest(max(1, len(df) // 10)).sum() / df["r"].sum()) if df["r"].sum() != 0 else np.nan}


def contrast(a: pd.DataFrame, b: pd.DataFrame, split: pd.Timestamp) -> dict:
    """a − b (같은 날짜 집합). 날짜별 평균의 차이."""
    out = {}
    for col in ("r", "ret"):
        da, db = a.groupby("date")[col].mean(), b.groupby("date")[col].mean()
        idx = da.index.intersection(db.index)
        d = (da.loc[idx] - db.loc[idx]).sort_index()
        v = d.to_numpy()
        m, lo, hi = ci_mean(v)
        se = v.std(ddof=1) / np.sqrt(len(v)) if len(v) > 1 else np.nan
        out.update({f"d_{col}": m, f"d_{col}_lo": lo, f"d_{col}_hi": hi, f"d_{col}_t": float(m / se) if se and se > 0 else np.nan,
                    f"d_{col}_pos_dates": int((v > 0).sum()), f"d_{col}_front": float(d[d.index <= split].mean()) if (d.index <= split).any() else np.nan,
                    f"d_{col}_back": float(d[d.index > split].mean()) if (d.index > split).any() else np.nan})
        out["n_dates"] = int(len(v))
    # 자리 효율의 차이: (ΣR ÷ Σ자리 일수 × 250). 날짜 블록을 다시 뽑아 비율을 다시 계산한다
    ga = a.groupby("date").agg(r=("r", "sum"), s=("slot", "sum")).sort_index()
    gb = b.groupby("date").agg(r=("r", "sum"), s=("slot", "sum")).sort_index()
    idx = ga.index.intersection(gb.index)
    ga, gb = ga.loc[idx], gb.loc[idx]
    ea = ga["r"].sum() / ga["s"].sum() * 250.0
    eb = gb["r"].sum() / gb["s"].sum() * 250.0
    out["d_slot_eff"] = float(ea - eb)
    if len(idx) >= 8:
        ix = boot_index(len(idx))
        ra, sa, rb, sb = (x.to_numpy()[ix].sum(axis=1) for x in (ga["r"], ga["s"], gb["r"], gb["s"]))
        dd = (ra / sa - rb / sb) * 250.0
        out["d_slot_eff_lo"], out["d_slot_eff_hi"] = float(np.quantile(dd, 0.025)), float(np.quantile(dd, 0.975))
    return out


def reentry(M: S.SMarket, base: pd.DataFrame, universe: str) -> list[dict]:
    """같은 종목이 앞선 신호에서 (운영 손절로) 손절돼 이번 신호일 기준 N거래일 안에 팔렸는가 → 이번 포지션의 R배수."""
    df = base.sort_values(["ticker", "k"]).copy()
    cp = np.array(M.cp)
    out = []
    for N in (60, 120):
        flag = np.zeros(len(df), dtype=bool)
        last: dict[str, list] = {}
        for i, (t, k, x, kind, trig) in enumerate(zip(df["ticker"], df["k"], df["x"], df["kind"], df["trig"])):
            d = cp[k]
            for (x0, trig0) in last.get(t, ()):
                if trig0 <= d and d < x0 + N:
                    flag[i] = True
                    break
            if kind == "stop":
                last.setdefault(t, []).append((x, trig))
        df[f"re{N}"] = flag
        g = df.groupby(["date", f"re{N}"])["r"].mean().unstack()
        g = g.dropna()
        if True not in g.columns or False not in g.columns or len(g) == 0:
            continue
        d = (g[True] - g[False]).sort_index()
        m, lo, hi = ci_mean(d.to_numpy())
        stop_re = df.loc[df[f"re{N}"] & (df["kind"] != "open"), "kind"].eq("stop").mean()
        stop_no = df.loc[~df[f"re{N}"] & (df["kind"] != "open"), "kind"].eq("stop").mean()
        out.append({"market": M.mk, "universe": universe, "window": N, "n_reentry": int(flag.sum()), "n_other": int((~flag).sum()),
                    "n_dates_both": int(len(d)), "r_reentry": float(df.loc[flag, "r"].mean()), "r_other": float(df.loc[~flag, "r"].mean()),
                    "d_r_date_neutral": m, "d_r_lo": lo, "d_r_hi": hi, "dates_reentry_worse": int((d < 0).sum()),
                    "stop_share_reentry": float(stop_re), "stop_share_other": float(stop_no),
                    "d_r_front": float(d[d.index <= pd.Timestamp(M.split)].mean()), "d_r_back": float(d[d.index > pd.Timestamp(M.split)].mean())})
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--markets", nargs="+", default=["KR", "US"])
    args = ap.parse_args()
    levels, contrasts, reent, bridge = [], [], [], []
    for mk in args.markets:
        M = None
        pool_done: set[str] = set()
        for line in S.LINES[mk]:
            M = S.SMarket(mk, line) if M is None else M.set_line(line)
            day, atr = line.split("_")
            split = pd.Timestamp(M.split)
            tabs = {}
            for name, xs in SD.POSITION_SPECS.items():
                tabs[name] = rows_for(M, name, xs, M.top, "top15")
                M._gp.clear()
            base = tabs["S25"]
            for name, df in tabs.items():
                for subset in ("all", "complete"):
                    if subset == "all":
                        a, b = df, base
                    else:
                        keep = df["complete"].to_numpy() & (df["complete500"].to_numpy() if name == "T500" else True)
                        a, b = df[keep], base[keep]
                    levels.append({"market": mk, "line": line, "spec": name, "subset": subset, **level(a, split)})
                    if name != "S25":
                        contrasts.append({"market": mk, "line": line, "spec": name, "base": "S25", "subset": subset, **contrast(a, b, split)})
            print(f"[{mk}/{line}] 순위 상위 15: 포지션 {len(base)} · 날짜 {base['date'].nunique()}", flush=True)
            reent += [{**r, "line": line} for r in reentry(M, base, "top15")]
            # 후보 풀 전체(무작위 계좌가 뽑는 모집단)에 같은 규칙들 — 사전 등록에 없는 추가. 순위와 무관하므로 진입일마다 한 번
            if day not in pool_done:
                pool_done.add(day)
                pline = f"{day}_pool"
                pool = rows_for(M, "S25", SD.POSITION_SPECS["S25"], M.pool, "pool")
                M._gp.clear()
                reent += [{**r, "line": pline} for r in reentry(M, pool, "pool")]
                levels.append({"market": mk, "line": pline, "spec": "S25", "subset": "pool_all", **level(pool, split)})
                for name, xs in SD.POSITION_SPECS.items():
                    if name == "S25":
                        continue
                    pv = rows_for(M, name, xs, M.pool, "pool")
                    M._gp.clear()
                    levels.append({"market": mk, "line": pline, "spec": name, "subset": "pool_all", **level(pv, split)})
                    contrasts.append({"market": mk, "line": pline, "spec": name, "base": "S25", "subset": "pool_all", **contrast(pv, pool, split)})
                print(f"[{mk}/{pline}] 후보 풀: 포지션 {len(pool)}", flush=True)
            # 12-29 실험과의 대조(월말 줄만). (가) 그 실험의 날짜(분기말·그 기간)·방식(한 번에 전량 매수, 비용 없음)
            #                                (나) 같은 기간의 모든 월말  (다) 이번 표본의 모든 월말 — 방식은 (가)와 같게 / 이번 방식(2트랜치·비용)으로
            if day != "me":
                continue
            lo, hi = (pd.Timestamp(x) for x in BRIDGE[mk])
            sets = {"12-29의 분기말": (base["date"].dt.month.isin([3, 6, 9, 12]) & (base["date"] >= lo) & (base["date"] <= hi)).to_numpy(),
                    "같은 기간의 모든 월말": ((base["date"] >= lo) & (base["date"] <= hi)).to_numpy(),
                    "이번 표본의 모든 월말": np.ones(len(base), dtype=bool)}
            for sname, keep in sets.items():
                block = 4 if sname == "12-29의 분기말" else BLOCK
                for name in ("NOSTOP", "TP2H"):
                    for col, how in (("single", "한 번에 전량·비용 없음"), ("ret", "2트랜치·비용 포함")):
                        a, b = tabs[name][keep], base[keep]
                        da, db = a.groupby("date")[col].mean(), b.groupby("date")[col].mean()
                        d = (da - db).sort_index().to_numpy()
                        m, l_, h_ = ci_mean(d, block)
                        bridge.append({"market": mk, "line": line, "dates": sname, "how": how, "contrast": f"{name} − S25", "n_dates": int(len(d)),
                                       "n_pos": int(len(a)), "base_mean": float(db.mean()), "variant_mean": float(da.mean()), "d_mean": m,
                                       "d_lo": l_, "d_hi": h_, "pos_dates": int((d > 0).sum()),
                                       "base_stop_share": float((b["kind"] == "stop").groupby(b["date"]).mean().mean())})
    L, Cn = pd.DataFrame(levels), pd.DataFrame(contrasts)
    L.round(5).to_csv(EXP / "struct_positions_levels.csv", index=False)
    Cn.round(5).to_csv(EXP / "struct_positions_contrasts.csv", index=False)
    pd.DataFrame(reent).round(5).to_csv(EXP / "struct_positions_reentry.csv", index=False)
    pd.DataFrame(bridge).round(5).to_csv(EXP / "struct_positions_bridge.csv", index=False)
    # 줄 전체에서 규칙별 차이의 부호(순위 상위 15 / 후보 풀)
    rows = []
    for (mk, spec, subset), g in Cn[Cn["subset"].isin(["all", "pool_all"])].groupby(["market", "spec", "subset"], sort=False):
        for col in ("d_r", "d_ret", "d_slot_eff"):
            v = g[col].to_numpy(dtype=float)
            rows.append({"market": mk, "spec": spec, "universe": "top15" if subset == "all" else "pool", "metric": col, "n_lines": int(len(v)),
                         "pos": int((v > 0).sum()), "neg": int((v < 0).sum()), "min": float(v.min()), "med": float(np.median(v)), "max": float(v.max()),
                         "primary": float(g.loc[g["line"] == S.PRIMARY, col].iloc[0]) if (g["line"] == S.PRIMARY).any() else np.nan,
                         "ci_excludes_0_lines": int(((g[f"{col}_lo"] > 0) | (g[f"{col}_hi"] < 0)).sum())})
    XL = pd.DataFrame(rows)
    XL.round(5).to_csv(EXP / "struct_positions_lines.csv", index=False)
    pd.set_option("display.width", 250)
    pd.set_option("display.max_columns", 40)
    pd.set_option("display.max_rows", 400)
    a = L[(L["subset"] == "all") & (L["line"] == S.PRIMARY)]
    print(a[["market", "spec", "n_pos", "r_mean", "r_median", "r_p05", "ret_mean", "win", "stop_share", "slot_mean", "slot_eff"]].round(3).to_string())
    print(XL[XL["metric"] == "d_r"].round(3).to_string())
    print(pd.DataFrame(reent)[["market", "line", "universe", "window", "n_reentry", "n_other", "d_r_date_neutral", "d_r_lo", "d_r_hi",
                               "stop_share_reentry", "stop_share_other"]].round(3).to_string())
    print(pd.DataFrame(bridge).round(4).to_string())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
