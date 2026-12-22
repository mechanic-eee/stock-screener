#!/usr/bin/env python3
"""wopt_insample.py — 2017~2024 검증 패널 위의 가중치 최적화 실험 (네트워크 없음).

인자 없이 돌리면 핵심 표를 출력하고 exports/wopt_insample_*.csv 로 저장한다.
  §1 기준선 재현          §2 워크포워드            §3 시장 교차 이전
  §4 실전 형태(상위 N)    §5 민감도 지형           §6 백분위 정규화 합성
  §7 drawdown 점수곡선 대안

사전 등록: exports/wopt_prereg_2026-12-22.md  ·  결과 문서: docs/weight-optimization-2026-12-22.md

  python backtest/wopt_insample.py            # 전부
  python backtest/wopt_insample.py --only 1 5 # 일부 절만
"""
from __future__ import annotations

import argparse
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

EXP = L.EXP
SETS = {"F": L.F_KEYS, "L": L.L_KEYS}
H = L.HORIZONS


def kr_clean_idx(p: L.Panel) -> list[int]:
    return p.idx_where(lambda d: d >= L.KR_CLEAN_START)


def eval_idx(p: L.Panel) -> list[int]:
    return kr_clean_idx(p) if p.name == "KR" else list(range(p.n))


def hdr(s: str) -> None:
    print("\n" + "=" * 110 + f"\n{s}\n" + "=" * 110, flush=True)


def f3(x) -> str:
    return "  —  " if x is None or not np.isfinite(x) else f"{x:+.3f}"


def f1(x) -> str:
    return " — " if x is None or not np.isfinite(x) else f"{x:+.1f}"


# --------------------------------------------------------------------------- #
def sec1_baseline(panels) -> pd.DataFrame:
    hdr("§1 기준선 재현 — per-date IC (t, +날짜%, 날짜수)")
    rows = []
    for mk in ("KR", "US"):
        pF, pL = panels[mk]["F"], panels[mk]["L"]
        wF, wL = L.registry_weights(L.F_KEYS), L.registry_weights(L.L_KEYS, verify=False)
        df = pF.df
        subsets = [("전체", list(range(pF.n)))]
        if mk == "KR":
            subsets += [("클린11", kr_clean_idx(pF)),
                        ("상폐only17", pF.idx_where(lambda d: d < L.KR_CLEAN_START))]
        for sname, idx in subsets:
            for h in H:
                # (a) 패널에 저장된 composite_full 열 그대로
                st = []
                for i in idx:
                    st.append(L.spearman_ic(df["composite_full"].to_numpy()[pF.rows[i]], pF.R[h][i]))
                a = L.ic_stats(np.array(st))
                b = L.ic_stats(L.ic_series(pF, wF, h, idx=idx))
                c = L.ic_stats(L.ic_series(pL, wL, h, idx=idx))
                # 가격만(레지스트리 가격 가중)
                wP = np.array([x if k in L.PRICE_KEYS else 0.0 for k, x in zip(L.F_KEYS, wF)])
                d = L.ic_stats(L.ic_series(pF, wP, h, idx=idx))
                rows.append({"market": mk, "subset": sname, "h": h,
                             "stored_full": a[0], "stored_t": a[1],
                             "F_registry": b[0], "F_t": b[1], "F_pos": b[2],
                             "L_live": c[0], "L_t": c[1], "L_pos": c[2],
                             "price_only": d[0], "price_t": d[1], "n_dates": b[3]})
    out = pd.DataFrame(rows)
    print(f"{'시장':4s} {'표본':10s} {'h':>4s} | {'저장열 composite_full':>22s} | {'F 레지스트리(현행)':>20s} | "
          f"{'L 실전6신호(현행)':>20s} | {'가격만':>14s} | 날짜")
    for r in out.itertuples():
        print(f"{r.market:4s} {r.subset:10s} {r.h:>4d} | {f3(r.stored_full)} (t{f1(r.stored_t)})          | "
              f"{f3(r.F_registry)} (t{f1(r.F_t)}, {r.F_pos:.0%}) | {f3(r.L_live)} (t{f1(r.L_t)}, {r.L_pos:.0%}) | "
              f"{f3(r.price_only)} (t{f1(r.price_t)}) | {r.n_dates}")
    out.to_csv(EXP / "wopt_insample_baseline.csv", index=False)

    print("\n신호 단독 per-date IC (KR=클린 11날짜 / US=31날짜), 가중치는 현행 레지스트리")
    wF = L.registry_weights(L.F_KEYS, verify=False)
    srows = []
    for mk in ("KR", "US"):
        p = panels[mk]["F"]
        idx = eval_idx(p)
        for h in H:
            M = L.signal_ic_matrix(p, h)[idx]
            for j, k in enumerate(L.F_KEYS):
                m, t, pos, n = L.ic_stats(M[:, j])
                srows.append({"market": mk, "h": h, "signal": k, "w": wF[j], "ic": m, "t": t, "pos": pos, "n": n})
    sdf = pd.DataFrame(srows)
    piv = sdf.pivot_table(index="signal", columns=["market", "h"], values="ic").reindex(L.F_KEYS)
    pt = sdf.pivot_table(index="signal", columns=["market", "h"], values="t").reindex(L.F_KEYS)
    print(f"{'신호':20s} {'w':>5s} | " + " ".join(f"{mk}{h:>4d}d(t)    " for mk in ("KR", "US") for h in H))
    for j, k in enumerate(L.F_KEYS):
        cells = " ".join(f"{f3(piv.loc[k, (mk, h)])}({f1(pt.loc[k, (mk, h)])})" for mk in ("KR", "US") for h in H)
        print(f"{k:20s} {wF[j]:5.2f} | {cells}")
    sdf.to_csv(EXP / "wopt_insample_signal_ic.csv", index=False)
    return out


# --------------------------------------------------------------------------- #
_WF_CACHE: dict = {}


def _wf(panels, setname: str, mk: str, h: int):
    key = (setname, mk, h)
    if key not in _WF_CACHE:
        p = panels[mk][setname]
        cur = L.registry_weights(SETS[setname], verify=False)
        _WF_CACHE[key] = L.walk_forward(p, cur, h, eval_idx(p))
    return _WF_CACHE[key]


def sec2_walkforward(panels) -> pd.DataFrame:
    hdr("§2 워크포워드(확장 윈도 + embargo) — Δ = IC(후보) − IC(현행), 95% 블록 부트스트랩 CI(블록 4분기)")
    rows, hist_rows = [], []
    for setname, keys in SETS.items():
        cur = L.registry_weights(keys, verify=False)
        for mk in ("KR", "US"):
            p = panels[mk][setname]
            for h in H:
                res, used, hist = _wf(panels, setname, mk, h)
                n = len(used)
                if n == 0:
                    continue
                base = L.ic_stats(res["C0"])
                rows.append({"set": setname, "market": mk, "h": h, "method": "C0", "n_eval": n,
                             "ic": base[0], "t": base[1], "d": 0.0, "lo": np.nan, "hi": np.nan, "p_pos": np.nan,
                             "lo2": np.nan, "hi2": np.nan, "first": str(p.dates[used[0]].date())})
                for m in L.METHODS:
                    d = res[m] - res["C0"]
                    mean, lo, hi, ppos = L.block_boot_ci(d, block=4)
                    _, lo2, hi2, _ = L.block_boot_ci(d, block=2)
                    st = L.ic_stats(res[m])
                    rows.append({"set": setname, "market": mk, "h": h, "method": m, "n_eval": n,
                                 "ic": st[0], "t": st[1], "d": mean, "lo": lo, "hi": hi, "p_pos": ppos,
                                 "lo2": lo2, "hi2": hi2, "first": str(p.dates[used[0]].date())})
                for hrow in hist:
                    for m in L.METHODS:
                        hist_rows.append({"set": setname, "market": mk, "h": h, "date": hrow["date"],
                                          "n_train": hrow["n_train"], "lam": hrow["lam"], "g": hrow["g"],
                                          "method": m, **{k: w for k, w in zip(keys, hrow[m])}})
    out = pd.DataFrame(rows)
    for setname in SETS:
        for mk in ("KR", "US"):
            sub = out[(out["set"] == setname) & (out["market"] == mk)]
            if sub.empty:
                continue
            ns = {h: int(sub[sub["h"] == h]["n_eval"].iloc[0]) for h in H if (sub["h"] == h).any()}
            print(f"\n[{setname}] {mk}{' (클린 날짜 평가)' if mk == 'KR' else ''} — 평가 날짜 수 {ns}")
            print(f"  {'후보':28s} | " + " | ".join(f"{h:>3d}d  IC     Δ   [95% CI]        " for h in H) + "| 헤드라인Δ")
            for m in ["C0"] + L.METHODS:
                cells, ds = [], []
                for h in H:
                    r = sub[(sub["h"] == h) & (sub["method"] == m)]
                    if r.empty:
                        cells.append(" " * 38)
                        continue
                    r = r.iloc[0]
                    ds.append(r["d"])
                    if m == "C0":
                        cells.append(f"{f3(r['ic'])} (t{f1(r['t'])})" + " " * 21)
                    else:
                        star = "*" if (r["lo"] > 0 or r["hi"] < 0) else " "
                        cells.append(f"{f3(r['ic'])} {f3(r['d'])} [{f3(r['lo'])},{f3(r['hi'])}]{star}")
                print(f"  {m:4s}{L.METHOD_LABEL[m]:22s} | " + " | ".join(cells) + f" | {f3(np.mean(ds)) if ds else ''}")
    out.to_csv(EXP / "wopt_insample_walkforward.csv", index=False)
    pd.DataFrame(hist_rows).to_csv(EXP / "wopt_insample_walkforward_weights.csv", index=False)
    return out


# --------------------------------------------------------------------------- #
def fit_full(p: L.Panel, cur: np.ndarray, h: int, train: list[int]) -> dict:
    sig_ic = L.signal_ic_matrix(p, h)
    stats = L.date_stats(p, h)
    ws = L.fit_all(p, h, train, cur, sig_ic, stats)
    ws.pop("_meta")
    return ws


def sec3_cross(panels) -> pd.DataFrame:
    hdr("§3 시장 교차 이전 — 한 시장 전체로 적합 → 다른 시장에서 평가 (+ 자기 시장 표본내 = 과적합 상한)")
    rows, wrows = [], []
    for setname, keys in SETS.items():
        cur = L.registry_weights(keys, verify=False)
        for src, dst in (("US", "KR"), ("KR", "US")):
            ps, pd_ = panels[src][setname], panels[dst][setname]
            tr = eval_idx(ps)
            ev = eval_idx(pd_)
            for h in H:
                ws = fit_full(ps, cur, h, tr)
                ic0_dst = L.ic_series(pd_, cur, h, idx=ev)
                ic0_src = L.ic_series(ps, cur, h, idx=tr)
                for m in L.METHODS:
                    w = ws[m]
                    d_dst = L.ic_series(pd_, w, h, idx=ev) - ic0_dst
                    d_src = L.ic_series(ps, w, h, idx=tr) - ic0_src
                    mean, lo, hi, ppos = L.block_boot_ci(d_dst, block=4)
                    rows.append({"set": setname, "fit": src, "eval": dst, "h": h, "method": m,
                                 "d_transfer": mean, "lo": lo, "hi": hi,
                                 "d_insample": float(np.nanmean(d_src)),
                                 "ic0_eval": float(np.nanmean(ic0_dst))})
                    wrows.append({"set": setname, "fit": src, "h": h, "method": m,
                                  **{k: x for k, x in zip(keys, w)}})
    out = pd.DataFrame(rows)
    for setname in SETS:
        for src, dst in (("US", "KR"), ("KR", "US")):
            sub = out[(out["set"] == setname) & (out["fit"] == src)]
            print(f"\n[{setname}] {src} 적합 → {dst} 평가   (괄호 = {src} 표본내 Δ, 즉 과적합 상한)")
            print(f"  {'후보':28s} | " + " | ".join(f"{h:>3d}d 이전Δ [95% CI]   (표본내Δ)" for h in H) + " | 헤드라인 이전Δ")
            for m in L.METHODS:
                cells, ds = [], []
                for h in H:
                    r = sub[(sub["h"] == h) & (sub["method"] == m)].iloc[0]
                    ds.append(r["d_transfer"])
                    star = "*" if (r["lo"] > 0 or r["hi"] < 0) else " "
                    cells.append(f"{f3(r['d_transfer'])} [{f3(r['lo'])},{f3(r['hi'])}]{star} ({f3(r['d_insample'])})")
                print(f"  {m:4s}{L.METHOD_LABEL[m]:22s} | " + " | ".join(cells) + f" | {f3(np.mean(ds))}")
    out.to_csv(EXP / "wopt_insample_cross.csv", index=False)
    pd.DataFrame(wrows).to_csv(EXP / "wopt_insample_fullfit_weights.csv", index=False)
    return out


# --------------------------------------------------------------------------- #
def sec4_shapes(panels) -> pd.DataFrame:
    hdr("§4 실전 형태 — 날짜중립 초과수익(%p, 코호트 평균 대비). 현행 수준 + 워크포워드 후보의 현행 대비 차이")
    rows = []
    for setname, keys in SETS.items():
        cur = L.registry_weights(keys, verify=False)
        for mk in ("KR", "US"):
            p = panels[mk][setname]
            ev = eval_idx(p)
            for h in H:
                sh = L.shape_series(p, cur, h, idx=ev)
                for k in L.SHAPES:
                    m, t, n = L.mean_t(sh[k])
                    rows.append({"set": setname, "market": mk, "h": h, "method": "C0", "shape": k,
                                 "mean": m, "t": t, "n": n, "pos": float(np.nanmean(sh[k] > 0)) if n else np.nan})
                # 워크포워드 후보의 형태 차이(같은 평가 날짜에서, §2와 같은 적합 벡터)
                _res, used, hist = _wf(panels, setname, mk, h)
                diffs = {m: {k: [] for k in L.SHAPES} for m in L.METHODS}
                for i, hrow in zip(used, hist):
                    e0 = L.shape_edges(L.composite(p.S[i], cur), p.R[h][i])
                    for m in L.METHODS:
                        e1 = L.shape_edges(L.composite(p.S[i], hrow[m]), p.R[h][i])
                        for k in L.SHAPES:
                            diffs[m][k].append(e1[k] - e0[k])
                for m in L.METHODS:
                    for k in L.SHAPES:
                        a = np.array(diffs[m][k], dtype=float)
                        mm, tt, nn = L.mean_t(a)
                        rows.append({"set": setname, "market": mk, "h": h, "method": m, "shape": k,
                                     "mean": mm, "t": tt, "n": nn, "pos": np.nan})
    out = pd.DataFrame(rows)
    for setname in SETS:
        for mk in ("KR", "US"):
            sub = out[(out["set"] == setname) & (out["market"] == mk)]
            print(f"\n[{setname}] {mk} — 현행(C0) 수준: 평균 %p (t, +날짜%)")
            for h in H:
                s0 = sub[(sub["h"] == h) & (sub["method"] == "C0")].set_index("shape")
                print(f"  {h:>3d}d  " + "  ".join(
                    f"{k}: {s0.loc[k, 'mean']:+.1f} (t{f1(s0.loc[k, 't'])}, {s0.loc[k, 'pos']:.0%})" for k in L.SHAPES))
            print(f"  워크포워드 후보 − 현행 (%p, t):   " + " / ".join(f"{h}d" for h in H))
            for m in L.METHODS:
                cells = []
                for k in ("top50", "topQ20", "botD10"):
                    c = []
                    for h in H:
                        r = sub[(sub["h"] == h) & (sub["method"] == m) & (sub["shape"] == k)]
                        c.append(f"{r['mean'].iloc[0]:+.1f}(t{f1(r['t'].iloc[0])})" if len(r) and np.isfinite(r['mean'].iloc[0]) else "  —  ")
                    cells.append(f"{k}: " + " / ".join(c))
                print(f"  {m:4s}{L.METHOD_LABEL[m]:22s} | " + " | ".join(cells))
    out.to_csv(EXP / "wopt_insample_shapes.csv", index=False)
    return out


# --------------------------------------------------------------------------- #
def sec5_landscape(panels, n_draw: int = 500, seed: int = 7) -> pd.DataFrame:
    hdr("§5 민감도 지형 — 현행 가중치 ±50% 무작위 섭동 500회 (A: 0은 0 유지 / B: 0인 신호에 U(0,0.05) 허용)")
    rows, prof_rows = [], []
    rng = np.random.default_rng(seed)
    for setname, keys in SETS.items():
        cur = L.registry_weights(keys, verify=False)
        K = len(keys)
        mult = rng.uniform(0.5, 1.5, size=(n_draw, K))
        addz = rng.uniform(0.0, 0.05, size=(n_draw, K))
        for mk in ("KR", "US"):
            p = panels[mk][setname]
            ev = eval_idx(p)
            base = {h: L.ic_series(p, cur, h, idx=ev) for h in H}
            base_mean = {h: float(np.nanmean(base[h])) for h in H}
            base_se = {h: float(np.nanstd(base[h], ddof=1) / np.sqrt(np.isfinite(base[h]).sum())) for h in H}
            head_series = np.nanmean(np.vstack([base[h] for h in H]), axis=0)
            head0 = float(np.mean([base_mean[h] for h in H]))
            head_se = float(np.nanstd(head_series, ddof=1) / np.sqrt(len(head_series)))
            for variant in ("A", "B"):
                if variant == "B" and not (cur == 0).any():
                    continue
                vals = {h: np.empty(n_draw) for h in H}
                for b in range(n_draw):
                    w = cur * mult[b]
                    if variant == "B":
                        w = np.where(cur == 0, addz[b], w)
                    for h in H:
                        vals[h][b] = np.nanmean(L.ic_series(p, w, h, idx=ev))
                head = np.mean(np.vstack([vals[h] for h in H]), axis=0)
                d = head - head0
                rows.append({
                    "set": setname, "market": mk, "variant": variant,
                    "head0": head0, "head_se": head_se,
                    "d_mean": d.mean(), "d_sd": d.std(ddof=1), "d_min": d.min(), "d_p05": np.quantile(d, .05),
                    "d_p50": np.quantile(d, .5), "d_p95": np.quantile(d, .95), "d_max": d.max(),
                    "share_within_1se": float((np.abs(d) <= head_se).mean()),
                    "share_better": float((d > 0).mean()),
                    **{f"ic{h}_0": base_mean[h] for h in H}, **{f"se{h}": base_se[h] for h in H},
                    **{f"d{h}_p05": np.quantile(vals[h] - base_mean[h], .05) for h in H},
                    **{f"d{h}_p95": np.quantile(vals[h] - base_mean[h], .95) for h in H},
                })
            # 1차원 프로파일: 신호 하나의 가중치만 ×{0,0.5,1,1.5,2,3} (0인 신호는 절대값 {0,.05,.10,.20})
            for j, k in enumerate(keys):
                grid = [0.0, 0.5, 1.0, 1.5, 2.0, 3.0] if cur[j] > 0 else [0.0, 0.05, 0.10, 0.20]
                for gval in grid:
                    w = cur.copy()
                    w[j] = cur[j] * gval if cur[j] > 0 else gval
                    hm = float(np.mean([np.nanmean(L.ic_series(p, w, h, idx=ev)) for h in H]))
                    prof_rows.append({"set": setname, "market": mk, "signal": k, "cur_w": cur[j],
                                      "mult_or_abs": gval, "head": hm, "d": hm - head0, "head_se": head_se})
    out = pd.DataFrame(rows)
    print(f"{'집합':3s} {'시장':3s} {'변형':3s} | {'현행 헤드라인IC':>14s} {'SE':>6s} | 섭동 Δ: {'평균':>7s} {'표준편차':>7s} "
          f"{'최소':>7s} {'p05':>7s} {'p50':>7s} {'p95':>7s} {'최대':>7s} | ±1SE 안 비율 | 현행보다 나은 비율")
    for r in out.itertuples():
        print(f"{r.set:3s} {r.market:3s} {r.variant:3s} | {r.head0:+14.4f} {r.head_se:6.4f} |        "
              f"{r.d_mean:+7.4f} {r.d_sd:7.4f} {r.d_min:+7.4f} {r.d_p05:+7.4f} {r.d_p50:+7.4f} {r.d_p95:+7.4f} {r.d_max:+7.4f} | "
              f"{r.share_within_1se:>10.0%}   | {r.share_better:>8.0%}")
    out.to_csv(EXP / "wopt_insample_landscape.csv", index=False)
    prof = pd.DataFrame(prof_rows)
    prof.to_csv(EXP / "wopt_insample_profile.csv", index=False)
    print("\n1차원 프로파일 — 신호 하나의 가중치만 바꿨을 때 헤드라인 IC 변화(Δ). 열 = 배수(현행 0인 신호는 절대 가중치)")
    for setname, keys in SETS.items():
        for mk in ("KR", "US"):
            sub = prof[(prof["set"] == setname) & (prof["market"] == mk)]
            se = sub["head_se"].iloc[0]
            print(f"\n[{setname}] {mk}  (현행 헤드라인 SE = {se:.4f})")
            for k in keys:
                s = sub[sub["signal"] == k]
                cw = s["cur_w"].iloc[0]
                cells = "  ".join(f"{('×' if cw > 0 else '=')}{g:g}:{d:+.4f}" for g, d in zip(s["mult_or_abs"], s["d"]))
                print(f"  {k:20s} w={cw:.2f} | {cells}")
    return out


# --------------------------------------------------------------------------- #
def sec6_pctnorm(panels) -> pd.DataFrame:
    hdr("§6 백분위 정규화 합성 — 날짜별 신호 백분위(0~100) 후 현행 가중합 vs 현행(원점수 가중합)")
    rows = []
    for setname, keys in SETS.items():
        cur = L.registry_weights(keys, verify=False)
        for mk in ("KR", "US"):
            p = panels[mk][setname]
            ev = eval_idx(p)
            pn = [L.pct_normalize(S) for S in p.S]
            for h in H:
                ic0 = L.ic_series(p, cur, h, idx=ev)
                ic1 = np.array([L.spearman_ic(L.composite(pn[i], cur), p.R[h][i]) for i in ev])
                d = ic1 - ic0
                mean, lo, hi, ppos = L.block_boot_ci(d, block=4)
                s0 = L.ic_stats(ic0)
                s1 = L.ic_stats(ic1)
                sh0 = L.shape_series(p, cur, h, idx=ev)
                sh1 = {k: np.array([L.shape_edges(L.composite(pn[i], cur), p.R[h][i])[k] for i in ev]) for k in L.SHAPES}
                rows.append({"set": setname, "market": mk, "h": h, "ic_cur": s0[0], "t_cur": s0[1],
                             "ic_pct": s1[0], "t_pct": s1[1], "d": mean, "lo": lo, "hi": hi, "p_pos": ppos,
                             **{f"d_{k}": float(np.nanmean(sh1[k] - sh0[k])) for k in ("top50", "topQ20", "botD10")}})
    out = pd.DataFrame(rows)
    print(f"{'집합':3s} {'시장':3s} {'h':>4s} | {'현행 IC (t)':>16s} | {'백분위 IC (t)':>16s} | Δ [95% CI]              | Δtop50 ΔtopQ20 ΔbotD10 (%p)")
    for r in out.itertuples():
        star = "*" if (r.lo > 0 or r.hi < 0) else " "
        print(f"{r.set:3s} {r.market:3s} {r.h:>4d} | {f3(r.ic_cur)} (t{f1(r.t_cur)})    | {f3(r.ic_pct)} (t{f1(r.t_pct)})    | "
              f"{f3(r.d)} [{f3(r.lo)},{f3(r.hi)}]{star} | {r.d_top50:+6.1f} {r.d_topQ20:+6.1f} {r.d_botD10:+6.1f}")
    out.to_csv(EXP / "wopt_insample_pctnorm.csv", index=False)
    return out


# --------------------------------------------------------------------------- #
def _piecewise(x, pts):
    xs = np.array([a for a, _ in pts], dtype=float)
    ys = np.array([b for _, b in pts], dtype=float)
    return np.interp(x, xs, ys)


def dd_curve(name: str, dd: np.ndarray) -> np.ndarray:
    """drawdown 점수곡선 대안. dd = 고가 대비 하락률(양수 %)."""
    if name == "현행(종, 정점65)":
        y = _piecewise(dd, [(50, 50), (65, 100), (80, 70), (90, 20), (95, 0)])
        return np.where(dd > 95, 0.0, np.where(dd < 50, 0.0, y))
    if name == "단조↑(깊을수록)":
        return _piecewise(dd, [(50, 0), (95, 100)])
    if name == "단조↓(얕을수록)":
        return _piecewise(dd, [(50, 100), (95, 0)])
    if name == "상수(순위 기여 없음)":
        return np.full_like(dd, 50.0, dtype=float)
    if name.startswith("종 정점"):
        pk = float(name.replace("종 정점", ""))
        s = pk - 65.0
        pts = [(50, 50), (pk, 100), (min(80 + s, 96), 70), (min(90 + s, 98), 20), (min(95 + s, 99.5), 0)]
        if pk <= 50:
            pts = [(50, 100), (65 + (pk - 50), 70), (75 + (pk - 50), 20), (80 + (pk - 50), 0)]
        pts = sorted(set(pts))
        return _piecewise(dd, pts)
    raise ValueError(name)


DD_ALTS = ["현행(종, 정점65)", "단조↑(깊을수록)", "단조↓(얕을수록)", "상수(순위 기여 없음)",
           "종 정점50", "종 정점55", "종 정점60", "종 정점70", "종 정점75", "종 정점80"]


def sec7_ddcurve(panels) -> pd.DataFrame:
    hdr("§7 drawdown 점수곡선 대안 — 신호 단독 IC와, 그 곡선을 넣은 합성(현행 가중치)의 IC 변화")
    rows = []
    for mk in ("KR", "US"):
        for setname, keys in SETS.items():
            p = panels[mk][setname]
            cur = L.registry_weights(keys, verify=False)
            ev = eval_idx(p)
            dd_by_date = [p.df["drawdown_pct"].to_numpy(dtype=float)[r] for r in p.rows]
            # 재현 확인: 현행 곡선을 원값에 다시 적용한 것이 저장 점수와 같은가
            j = keys.index("drawdown")
            err = max(float(np.nanmax(np.abs(dd_curve(DD_ALTS[0], dd_by_date[i]) - p.S[i][:, j]))) for i in range(p.n))
            if setname == "F":
                print(f"[{mk}] 곡선 재적용 최대오차(저장 점수 대비) = {err:.2e}")
            for h in H:
                ic0 = L.ic_series(p, cur, h, idx=ev)
                for alt in DD_ALTS:
                    p2 = p.with_scores("drawdown", [dd_curve(alt, d) for d in dd_by_date])
                    ic1 = L.ic_series(p2, cur, h, idx=ev)
                    d = ic1 - ic0
                    mean, lo, hi, _ = L.block_boot_ci(d, block=4)
                    own = np.array([L.spearman_ic(dd_curve(alt, dd_by_date[i]), p.R[h][i]) for i in ev])
                    so = L.ic_stats(own)
                    rows.append({"market": mk, "set": setname, "h": h, "curve": alt,
                                 "own_ic": so[0], "own_t": so[1], "comp_ic": float(np.nanmean(ic1)),
                                 "d": mean, "lo": lo, "hi": hi})
    out = pd.DataFrame(rows)
    for mk in ("KR", "US"):
        for setname in SETS:
            sub = out[(out["market"] == mk) & (out["set"] == setname)]
            print(f"\n[{setname}] {mk}: 곡선 | 신호 단독 IC(t) 60/120/250d | 합성 Δ [95% CI] 60/120/250d")
            for alt in DD_ALTS:
                a = [sub[(sub["h"] == h) & (sub["curve"] == alt)].iloc[0] for h in H]
                own = " ".join(f"{f3(x['own_ic'])}({f1(x['own_t'])})" for x in a)
                dd = " ".join(f"{f3(x['d'])}[{f3(x['lo'])},{f3(x['hi'])}]" + ("*" if (x['lo'] > 0 or x['hi'] < 0) else " ") for x in a)
                print(f"  {alt:18s} | {own} | {dd}")
    out.to_csv(EXP / "wopt_insample_ddcurve.csv", index=False)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", nargs="*", type=int, default=None)
    args = ap.parse_args()
    panels = {mk: {s: L.load_panel(mk, keys) for s, keys in SETS.items()} for mk in ("KR", "US")}
    print("현행 가중치 F:", L.fmt_w(L.F_KEYS, L.registry_weights(L.F_KEYS), 2))
    print("현행 가중치 L:", L.fmt_w(L.L_KEYS, L.registry_weights(L.L_KEYS, verify=False), 2))
    secs = {1: sec1_baseline, 2: sec2_walkforward, 3: sec3_cross, 4: sec4_shapes,
            5: sec5_landscape, 6: sec6_pctnorm, 7: sec7_ddcurve}
    for k, fn in secs.items():
        if args.only and k not in args.only:
            continue
        fn(panels)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
