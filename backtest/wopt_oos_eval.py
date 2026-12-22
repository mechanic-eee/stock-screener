#!/usr/bin/env python3
"""wopt_oos_eval.py — 순수 표본외(2025-03 이후 코호트) 평가. 네트워크 없음.

입력: exports/wopt_oos_panel_{KR,US}.parquet (wopt_oos_panel.py), 6월 검증 패널(후보 적합용).
인자 없이 돌리면 요약 표를 출력하고 상세는 exports/wopt_oos_*.csv 로 저장한다.

  §O0 자료 위생: 시세 체인링크 점검(겹침 일치·단위 불연속)·점프 스캔·스폿체크
  §O1 현행 모델의 순수 OOS IC (날짜별·등급별)        §O2 실전 형태(상위 N·하위 10%·게이트 모사)
  §O3 후보(2025-03-31 기준 embargo 적합) vs 현행     §O4 백분위 정규화 합성
  §O5 점수곡선(drawdown 대안, ATR 원값 순위)         §O6 유령 행(기존 패널 버그)의 영향
  §O7 사전 등록 기준 C·D 집계

등급: (가) 2025-03~09 새 코호트·수익률 창은 적합 달력과 겹침 / (나) 2025-12~2026-03 창 전체가 적합 정보 이후 /
      (다) 2026-06~ 가중치 확정(2026-06-27) 이후.
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import wopt_lib as L  # noqa: E402
import wopt_insample as INS  # noqa: E402

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

EXP = L.EXP
H = L.HORIZONS
SETS = {"F": L.F_KEYS, "L": L.L_KEYS}
T0 = pd.Timestamp("2025-03-31")
PASSED_INSAMPLE = ["C2", "C3", "C4", "C5", "C5s"]      # F에서 기준 A·B·E 통과(§4)


def tier(d: pd.Timestamp) -> str:
    return "가" if d <= pd.Timestamp("2025-09-30") else ("나" if d <= pd.Timestamp("2026-03-31") else "다")


def hdr(s: str) -> None:
    print("\n" + "=" * 100 + f"\n{s}\n" + "=" * 100, flush=True)


def f3(x) -> str:
    return "   —  " if x is None or not np.isfinite(x) else f"{x:+.3f}"


def f1(x) -> str:
    return "  — " if x is None or not np.isfinite(x) else f"{x:+.1f}"


def load_oos(mk: str) -> pd.DataFrame:
    df = pd.read_parquet(EXP / f"wopt_oos_panel_{mk}.parquet")
    df["date"] = pd.to_datetime(df["date"])
    return df


def ok_dates(p: L.Panel, h: int) -> list[int]:
    return [i for i in range(p.n) if np.isfinite(p.R[h][i]).sum() >= 8]


# --------------------------------------------------------------------------- #
def sec0_hygiene(oos: dict) -> None:
    hdr("§O0 자료 위생 — 시세 체인링크·단위 불연속·스폿체크")
    import sqlite3
    import wopt_oos_panel as OP
    rows = []
    for mk in ("KR", "US"):
        series, meta, cal = OP.load_linked(mk)
        lk = meta[~meta["delisted_file"]]
        linked = lk[lk["linked"]]
        f = linked["factor"]
        dev = linked["overlap_maxdev"]
        print(f"[{mk}] 기존 시세 종목 {len(lk)} · 연장분과 겹치는 날짜로 링크된 종목 {len(linked)} "
              f"(겹침 날짜 수 중앙 {int(linked['overlap_n'].median())}) · 달력 끝 {cal.max().date()}")
        print(f"   겹침 구간 종가 일치: 최대 괴리 ≤0.1% {int((dev <= 0.001).sum())} · 0.1~0.5% {int(((dev > 0.001) & (dev <= 0.005)).sum())} · "
              f">0.5% {int((dev > 0.005).sum())} (최대 {dev.max():.2%})")
        print(f"   링크 계수(기존/신규): =1(±0.01%) {int(((f - 1).abs() <= 1e-4).sum())} · 1% 이내 {int((((f - 1).abs() > 1e-4) & ((f - 1).abs() <= 0.01)).sum())} · "
              f"1~20% {int((((f - 1).abs() > 0.01) & ((f - 1).abs() <= 0.2)).sum())} · >20%(분할·병합급) {int(((f - 1).abs() > 0.2).sum())}")
        big = linked[(linked["factor"] - 1).abs() > 0.2].sort_values("factor")
        if len(big):
            print("   분할·병합급 계수 종목: " + ", ".join(f"{t}×{x:.4g}" for t, x in zip(big["ticker"], big["factor"])))
        # 연장 구간 내부 점프 스캔(수정되지 않은 기업행위가 있으면 여기서 튄다)
        thr = 0.31 if mk == "KR" else 0.60
        jumps = []
        for t, old_last in zip(linked["ticker"], linked["old_last"]):
            s = series[t]
            m = s["date"].values >= np.datetime64(old_last)
            c = s["close"].values[m]
            if len(c) < 3:
                continue
            r = c[1:] / c[:-1] - 1.0
            j = int(np.nanargmax(np.abs(r)))
            if abs(r[j]) > thr:
                jumps.append((t, pd.Timestamp(s["date"].values[m][j + 1]).date(), float(r[j])))
        print(f"   연장 구간 일간 변동 |r|>{thr:.0%} 종목: {len(jumps)}"
              + (" → " + ", ".join(f"{t} {d} {r:+.0%}" for t, d, r in sorted(jumps, key=lambda x: -abs(x[2]))[:12]) if jumps else ""))
        coh = set(oos[mk]["ticker"].unique())
        print(f"   그중 OOS 코호트에 든 종목: {sorted(t for t, _, _ in jumps if t in coh)[:20]}")
        rows.append({"market": mk, "linked": len(linked), "dev_gt_0.5pct": int((dev > 0.005).sum()),
                     "factor_gt_20pct": int(((f - 1).abs() > 0.2).sum()), "jumps": len(jumps)})
        if mk == "KR":
            # 통합 담당 지적 종목: 002780(10:1 병합)·025560(분할). DB(새 단위로 다시 쓰임) vs 6월 parquet vs 링크 시계열
            conn = sqlite3.connect(f"file:{(L.ROOT / 'data' / 'screener.db').as_posix()}?mode=ro", uri=True)
            for t in ("002780", "025560"):
                if t not in series:
                    print(f"   {t}: 기존 parquet 에 없음")
                    continue
                s = series[t].set_index("date")["close"]
                db = pd.read_sql_query("SELECT date, adj_close FROM prices WHERE ticker=? ORDER BY date", conn, params=(t,))
                db["date"] = pd.to_datetime(db["date"])
                db = db.set_index("date")["adj_close"]
                common = s.index.intersection(db.index)
                ratio = (db.reindex(common) / s.reindex(common)).dropna()
                mrow = meta[meta["ticker"] == t].iloc[0]
                rr = s.pct_change().dropna()
                ext_r = rr[rr.index > mrow["old_last"]]
                print(f"   {t}: 링크계수 {mrow['factor']:.4g} · 겹침 {int(mrow['overlap_n'])}일 최대괴리 {mrow['overlap_maxdev']:.2%} · "
                      f"연장 구간 일간 최대 |r| {ext_r.abs().max():.1%} ({ext_r.abs().idxmax().date() if len(ext_r) else '—'}) · "
                      f"DB/링크 종가비 [{ratio.min():.4g} ~ {ratio.max():.4g}] (DB 끝 {db.index.max().date()}, {len(common)}일 비교) · "
                      f"코호트 포함 {t in coh}")
            conn.close()
    pd.DataFrame(rows).to_csv(EXP / "wopt_oos_hygiene.csv", index=False)

    print("\n스폿체크 — 잘 아는 종목의 점수·수익률이 상식적인가 (실전 6신호 점수 = 현행 가중 합성)")
    wL = L.registry_weights(L.L_KEYS, verify=False)
    prefer = {"KR": ["051900", "036570", "035720", "090430", "034220", "251270"],
              "US": ["INTC", "NKE", "PTON", "PYPL", "MRNA", "PFE", "WBA", "DG"]}
    for mk in ("KR", "US"):
        df = oos[mk]
        shown = 0
        for t in prefer[mk]:
            g = df[df["ticker"] == t]
            if g.empty or shown >= 3:
                continue
            shown += 1
            for _, r in g.iterrows():
                S = np.array([[r.get(f"_score_{k}", np.nan) for k in L.L_KEYS]], dtype=float)
                comp = float(L.composite(S, wL)[0])
                print(f"   {mk} {t} {r['date'].date()} 종가 {r['close_T']:,.2f} 낙폭 {r['drawdown_pct']:.0f}% "
                      f"ATR {r['_val_atr_risk']:.1f}% | 점수 dd {r['_score_drawdown']:.0f} atr {r['_score_atr_risk']:.0f} "
                      f"fund {r.get('_score_fundamental', np.nan):.0f} Z {r.get('_score_altman_z', np.nan):.0f} "
                      f"F {r.get('_score_piotroski', np.nan):.0f} GP {r.get('_score_gross_profit', np.nan):.0f} → 합성 {comp:.1f} | "
                      f"영익률 {r.get('raw_op_margin', np.nan):+.2f} 부채/자본 {r.get('raw_debt_to_equity', np.nan):.2f} "
                      f"재무기준 {r.get('fund_period', None)} | fwd60/120/250 {f1(r['fwd_60'])}/{f1(r['fwd_120'])}/{f1(r['fwd_250'])}")


# --------------------------------------------------------------------------- #
def sec1_current(oos: dict, P: dict) -> pd.DataFrame:
    hdr("§O1 현행 모델의 순수 OOS — per-date IC (L=실전 6신호, F=17신호, P=가격 신호만)")
    rows = []
    for mk in ("KR", "US"):
        pF, pL = P[mk]["F"], P[mk]["L"]
        wF, wL = L.registry_weights(L.F_KEYS, verify=False), L.registry_weights(L.L_KEYS, verify=False)
        wP = np.array([x if k in L.PRICE_KEYS else 0.0 for k, x in zip(L.F_KEYS, wF)])
        for h in H:
            for i in ok_dates(pL, h):
                r = pL.R[h][i]
                rows.append({"market": mk, "date": pL.dates[i], "tier": tier(pL.dates[i]), "h": h,
                             "n": int(np.isfinite(r).sum()), "cohort_mean": float(np.nanmean(r)),
                             "cohort_median": float(np.nanmedian(r)),
                             "ic_L": L.spearman_ic(L.composite(pL.S[i], wL), r),
                             "ic_F": L.spearman_ic(L.composite(pF.S[i], wF), pF.R[h][i]),
                             "ic_P": L.spearman_ic(L.composite(pF.S[i], wP), pF.R[h][i])})
    out = pd.DataFrame(rows)
    for mk in ("KR", "US"):
        sub = out[out["market"] == mk]
        print(f"\n[{mk}] 날짜별 (n = 코호트 수, 평균 = 코호트 평균 수익률 %)")
        print("  날짜        등급 |  60d: n 평균   L      F      P   | 120d: n 평균   L      F      P   | 250d: n 평균   L      F      P")
        for d in sorted(sub["date"].unique()):
            cells = []
            for h in H:
                r = sub[(sub["date"] == d) & (sub["h"] == h)]
                if r.empty:
                    cells.append(" " * 38)
                else:
                    r = r.iloc[0]
                    cells.append(f"{int(r['n']):>5d} {r['cohort_mean']:+6.1f} {f3(r['ic_L'])} {f3(r['ic_F'])} {f3(r['ic_P'])}")
            print(f"  {pd.Timestamp(d).date()}  ({tier(pd.Timestamp(d))}) | " + " | ".join(cells))
        print("  요약: 평균 IC (t, +날짜/날짜수)")
        for lbl, col in (("L 실전", "ic_L"), ("F 17신호", "ic_F"), ("P 가격만", "ic_P")):
            cells = []
            for h in H:
                a = sub[sub["h"] == h][col].to_numpy(dtype=float)
                m, t, pos, n = L.ic_stats(a)
                cells.append(f"{h}d {f3(m)} (t{f1(t)}, {int(round(pos * n)) if n else 0}/{n})")
            print(f"    {lbl:9s} " + " · ".join(cells))
        for tr in ("가", "나", "다"):
            cells = []
            for h in H:
                a = sub[(sub["h"] == h) & (sub["tier"] == tr)]["ic_L"].to_numpy(dtype=float)
                cells.append(f"{h}d {f3(np.nanmean(a)) if len(a) else '   —  '} ({len(a)}날짜)")
            print(f"    L 등급({tr})  " + " · ".join(cells))
    out.to_csv(EXP / "wopt_oos_current_ic.csv", index=False)
    return out


# --------------------------------------------------------------------------- #
def gated_top(df_date: pd.DataFrame, comp: np.ndarray, h: int, top: int = 15) -> tuple[float, int]:
    """recommend.py 깔때기 모사: fundamental 게이트 탈락 제외 → 점수 상위 15 → 펀더 4신호 결측·ATR>8%·부도 이중확인 탈락.
    반환 (통과 종목 평균 − 코호트 평균, 통과 수). ATR은 종가 기반(실전 OHLC ATR보다 작다)."""
    r = df_date[f"fwd_{h}"].to_numpy(dtype=float)
    ok = np.isfinite(r) & np.isfinite(comp)
    if ok.sum() < 30:
        return np.nan, 0
    base = r[ok].mean()
    pass_f = df_date["_pass_fundamental"].to_numpy(dtype=float)
    elig = ok & ~(pass_f == 0.0)
    idx = np.flatnonzero(elig)
    idx = idx[np.argsort(-comp[idx], kind="mergesort")][:top]
    keep = []
    for i in idx:
        row = df_date.iloc[i]
        if any(not np.isfinite(row[f"_score_{k}"]) for k in ("fundamental", "altman_z", "piotroski", "gross_profit")):
            continue
        if row["_val_atr_risk"] > 8.0:
            continue
        if row["raw_altman_z"] < 1.1 and row["raw_f_score"] <= 2:
            continue
        keep.append(i)
    if not keep:
        return np.nan, 0
    return float(r[keep].mean() - base), len(keep)


def sec2_shapes(oos: dict, P: dict) -> pd.DataFrame:
    hdr("§O2 실전 형태(순수 OOS) — 날짜중립 초과수익 %p (코호트 평균 대비), 현행 가중치")
    rows = []
    for mk in ("KR", "US"):
        for setname, keys in SETS.items():
            p = P[mk][setname]
            cur = L.registry_weights(keys, verify=False)
            for h in H:
                idx = ok_dates(p, h)
                if not idx:
                    continue
                sh = L.shape_series(p, cur, h, idx=idx)
                for k in L.SHAPES:
                    m, t, n = L.mean_t(sh[k])
                    rows.append({"market": mk, "set": setname, "h": h, "shape": k, "mean": m, "t": t, "n": n,
                                 "pos": int(np.nansum(sh[k] > 0))})
                if setname == "L":
                    g = []
                    for i in idx:
                        dfd = p.df.iloc[p.rows[i]]
                        e, k_ = gated_top(dfd, L.composite(p.S[i], cur), h)
                        g.append((e, k_))
                    a = np.array([x[0] for x in g], dtype=float)
                    m, t, n = L.mean_t(a)
                    rows.append({"market": mk, "set": "L", "h": h, "shape": "gated15", "mean": m, "t": t, "n": n,
                                 "pos": int(np.nansum(a > 0)), "avg_k": float(np.mean([x[1] for x in g]))})
    out = pd.DataFrame(rows)
    for mk in ("KR", "US"):
        for setname in ("L", "F"):
            sub = out[(out["market"] == mk) & (out["set"] == setname)]
            print(f"\n[{setname}] {mk}: 평균 %p (t, +날짜/날짜수)")
            for h in H:
                s = sub[sub["h"] == h].set_index("shape")
                if s.empty:
                    continue
                cells = [f"{k} {s.loc[k, 'mean']:+.1f} (t{f1(s.loc[k, 't'])}, {int(s.loc[k, 'pos'])}/{int(s.loc[k, 'n'])})"
                         for k in L.SHAPES if k in s.index and np.isfinite(s.loc[k, "mean"])]
                if "gated15" in s.index and np.isfinite(s.loc["gated15", "mean"]):
                    cells.append(f"게이트후 상위15 {s.loc['gated15', 'mean']:+.1f} (t{f1(s.loc['gated15', 't'])}, "
                                 f"{int(s.loc['gated15', 'pos'])}/{int(s.loc['gated15', 'n'])}, 평균 {s.loc['gated15', 'avg_k']:.1f}종목)")
                print(f"  {h:>3d}d  " + " · ".join(cells))
    out.to_csv(EXP / "wopt_oos_shapes.csv", index=False)
    return out


# --------------------------------------------------------------------------- #
def embargo_train(p_in: L.Panel, h: int) -> list[int]:
    cut = L.qidx(T0) - L.EMBARGO_Q[h]
    return [j for j in range(p_in.n) if L.qidx(p_in.dates[j]) <= cut and np.isfinite(p_in.R[h][j]).sum() >= 8]


def sec3_candidates(P: dict, PIN: dict) -> pd.DataFrame:
    hdr("§O3 후보 vs 현행(순수 OOS) — 후보는 2025-03-31 기준 embargo 적합(60d ~2024-12 · 120d ~2024-09 · 250d ~2023-12)")
    rows, wrows = [], []
    for setname, keys in SETS.items():
        cur = L.registry_weights(keys, verify=False)
        fits = {}
        for mk in ("KR", "US"):
            for h in H:
                fits[(mk, h)] = INS.fit_full(PIN[mk][setname], cur, h, embargo_train(PIN[mk][setname], h))
                for m in L.METHODS:
                    wrows.append({"set": setname, "fit": mk, "h": h, "method": m,
                                  **{k: x for k, x in zip(keys, fits[(mk, h)][m])}})
        for mk in ("KR", "US"):
            other = "US" if mk == "KR" else "KR"
            p = P[mk][setname]
            for h in H:
                idx = ok_dates(p, h)
                if not idx:
                    continue
                ic0 = L.ic_series(p, cur, h, idx=idx)
                sh0 = L.shape_series(p, cur, h, idx=idx)
                for src, tag in ((mk, "own"), (other, "cross")):
                    for m in L.METHODS:
                        w = fits[(src, h)][m]
                        d = L.ic_series(p, w, h, idx=idx) - ic0
                        sh1 = L.shape_series(p, w, h, idx=idx)
                        rows.append({"set": setname, "market": mk, "fit": tag, "h": h, "method": m,
                                     "n": len(idx), "d": float(np.nanmean(d)), "pos": int(np.nansum(d > 0)),
                                     "ic0": float(np.nanmean(ic0)),
                                     **{f"d_{k}": float(np.nanmean(sh1[k] - sh0[k])) for k in ("top50", "topQ20", "botD10")}})
    out = pd.DataFrame(rows)
    for setname in SETS:
        for mk in ("KR", "US"):
            sub = out[(out["set"] == setname) & (out["market"] == mk)]
            if sub.empty:
                continue
            ns = {h: int(sub[sub["h"] == h]["n"].iloc[0]) for h in H if (sub["h"] == h).any()}
            ic0 = {h: float(sub[sub["h"] == h]["ic0"].iloc[0]) for h in ns}
            print(f"\n[{setname}] {mk} — OOS 날짜 수 {ns} · 현행 IC " + " / ".join(f3(ic0[h]) for h in ns))
            print(f"  {'후보':26s} | 자기 시장 적합: Δ60(+날짜) Δ120 Δ250 → 헤드라인 | 다른 시장 적합 헤드라인 | "
                  f"형태Δ(자기적합, 지평평균) top50 topQ20 botD10")
            for m in L.METHODS:
                own = sub[(sub["fit"] == "own") & (sub["method"] == m)].set_index("h")
                cr = sub[(sub["fit"] == "cross") & (sub["method"] == m)].set_index("h")
                cells = " ".join(f"{f3(own.loc[h, 'd'])}({int(own.loc[h, 'pos'])}/{int(own.loc[h, 'n'])})" for h in ns)
                print(f"  {m:4s}{L.METHOD_LABEL[m]:20s} | {cells} → {f3(own['d'].mean())} | {f3(cr['d'].mean())} | "
                      f"{own['d_top50'].mean():+5.1f} {own['d_topQ20'].mean():+5.1f} {own['d_botD10'].mean():+5.1f}")
    out.to_csv(EXP / "wopt_oos_candidates.csv", index=False)
    pd.DataFrame(wrows).to_csv(EXP / "wopt_oos_candidate_weights.csv", index=False)
    return out


# --------------------------------------------------------------------------- #
def sec4_pctnorm(P: dict) -> pd.DataFrame:
    hdr("§O4 백분위 정규화 합성(순수 OOS) — Δ = IC(백분위) − IC(현행)")
    rows = []
    for setname, keys in SETS.items():
        cur = L.registry_weights(keys, verify=False)
        for mk in ("KR", "US"):
            p = P[mk][setname]
            pn = [L.pct_normalize(S) for S in p.S]
            for h in H:
                idx = ok_dates(p, h)
                if not idx:
                    continue
                ic0 = L.ic_series(p, cur, h, idx=idx)
                ic1 = np.array([L.spearman_ic(L.composite(pn[i], cur), p.R[h][i]) for i in idx])
                sh0 = L.shape_series(p, cur, h, idx=idx)["top50"]
                sh1 = np.array([L.shape_edges(L.composite(pn[i], cur), p.R[h][i])["top50"] for i in idx])
                rows.append({"set": setname, "market": mk, "h": h, "n": len(idx), "ic0": float(np.nanmean(ic0)),
                             "d": float(np.nanmean(ic1 - ic0)), "pos": int(np.nansum(ic1 > ic0)),
                             "d_top50": float(np.nanmean(sh1 - sh0))})
    out = pd.DataFrame(rows)
    for r in out.itertuples():
        print(f"  {r.set} {r.market} {r.h:>3d}d  현행 {f3(r.ic0)} → Δ {f3(r.d)} ({r.pos}/{r.n} 날짜에서 개선) · 상위50 변화 {r.d_top50:+.1f}%p")
    out.to_csv(EXP / "wopt_oos_pctnorm.csv", index=False)
    return out


def sec5_curves(P: dict) -> pd.DataFrame:
    hdr("§O5 점수곡선(순수 OOS) — drawdown 대안 / ATR 원값 순위")
    rows = []
    alts = ["현행(종, 정점65)", "단조↓(얕을수록)", "종 정점50", "종 정점55", "종 정점60", "종 정점75", "상수(순위 기여 없음)"]
    for mk in ("KR", "US"):
        for setname, keys in SETS.items():
            p = P[mk][setname]
            cur = L.registry_weights(keys, verify=False)
            dd = [p.df["drawdown_pct"].to_numpy(dtype=float)[r] for r in p.rows]
            for h in H:
                idx = ok_dates(p, h)
                if not idx:
                    continue
                ic0 = L.ic_series(p, cur, h, idx=idx)
                for alt in alts:
                    p2 = p.with_scores("drawdown", [INS.dd_curve(alt, d) for d in dd])
                    own = np.array([L.spearman_ic(INS.dd_curve(alt, dd[i]), p.R[h][i]) for i in idx])
                    rows.append({"kind": "drawdown", "market": mk, "set": setname, "h": h, "curve": alt, "n": len(idx),
                                 "own_ic": float(np.nanmean(own)) if np.isfinite(own).any() else np.nan,
                                 "d": float(np.nanmean(L.ic_series(p2, cur, h, idx=idx) - ic0))})
    out = pd.DataFrame(rows)
    for mk in ("KR", "US"):
        sub = out[(out["market"] == mk)]
        print(f"\n[{mk}] drawdown 곡선: 신호 단독 IC (60/120/250) | 합성 Δ — L (60/120/250) | 합성 Δ — F")
        for alt in alts:
            a = sub[(sub["curve"] == alt) & (sub["set"] == "L")].set_index("h")
            b = sub[(sub["curve"] == alt) & (sub["set"] == "F")].set_index("h")
            print(f"  {alt:18s} | " + " ".join(f3(a.loc[h, 'own_ic']) for h in a.index) + " | "
                  + " ".join(f3(a.loc[h, 'd']) for h in a.index) + " | " + " ".join(f3(b.loc[h, 'd']) for h in b.index))
    # ATR: 점수(구간 선형·양끝 포화) vs 원값 순위(포화 없음)
    arows = []
    for mk in ("KR", "US"):
        p = P[mk]["L"]
        cur = L.registry_weights(L.L_KEYS, verify=False)
        j = L.L_KEYS.index("atr_risk")
        raw = [p.df["_val_atr_risk"].to_numpy(dtype=float)[r] for r in p.rows]
        sat = float(np.mean([np.mean(x <= 2.0) for x in raw]))
        alt_scores = []
        for x in raw:
            v = np.full(len(x), np.nan)
            m = np.isfinite(x)
            if m.sum() > 1:
                v[m] = (1.0 - (L.rankdata(x[m]) - 1.0) / (m.sum() - 1.0)) * 100.0
            alt_scores.append(v)
        p2 = p.with_scores("atr_risk", alt_scores)
        for h in H:
            idx = ok_dates(p, h)
            if not idx:
                continue
            own_s = np.nanmean([L.spearman_ic(p.S[i][:, j], p.R[h][i]) for i in idx])
            own_r = np.nanmean([L.spearman_ic(-raw[i], p.R[h][i]) for i in idx])
            d = np.nanmean(L.ic_series(p2, cur, h, idx=idx) - L.ic_series(p, cur, h, idx=idx))
            arows.append({"kind": "atr", "market": mk, "set": "L", "h": h, "curve": "원값 순위", "n": len(idx),
                          "own_ic": float(own_r), "own_ic_score": float(own_s), "d": float(d), "sat_share": sat})
    adf = pd.DataFrame(arows)
    for mk in ("KR", "US"):
        a = adf[adf["market"] == mk]
        if a.empty:
            continue
        print(f"[{mk}] ATR: ATR≤2%(점수 100 포화) 비중 {a['sat_share'].iloc[0]:.0%} · 신호 단독 IC 점수 "
              + "/".join(f3(x) for x in a["own_ic_score"]) + " vs 원값 순위 " + "/".join(f3(x) for x in a["own_ic"])
              + " · 합성(L) Δ " + "/".join(f3(x) for x in a["d"]))
    out = pd.concat([out, adf], ignore_index=True)
    out.to_csv(EXP / "wopt_oos_curves.csv", index=False)
    return out


def sec6_phantom(PIN: dict) -> None:
    hdr("§O6 기존 KR 패널의 유령 행(상폐 후 코호트 잔류 32행) 제거 시 기준선 변화")
    df = PIN["KR"]["F"].df
    kd = pd.read_parquet(EXP / "prices_kr_delisted.parquet", columns=["ticker", "date"])
    last = pd.to_datetime(kd["date"]).groupby(kd["ticker"]).max()
    ph = df["ticker"].map(last)
    phantom = ph.notna() & ((df["date"] - ph).dt.days > 7)
    print(f"  유령 행 {int(phantom.sum())} (종목 {df.loc[phantom, 'ticker'].nunique()})")
    for setname, keys in SETS.items():
        cur = L.registry_weights(keys, verify=False)
        p0 = L.Panel(df, keys, "KR")
        p1 = L.Panel(df[~phantom], keys, "KR")
        cells = []
        for h in H:
            a = np.nanmean(L.ic_series(p0, cur, h, idx=INS.kr_clean_idx(p0)))
            b = np.nanmean(L.ic_series(p1, cur, h, idx=INS.kr_clean_idx(p1)))
            b0 = np.nanmean(L.shape_series(p0, cur, h, idx=INS.kr_clean_idx(p0))["botD10"])
            b1 = np.nanmean(L.shape_series(p1, cur, h, idx=INS.kr_clean_idx(p1))["botD10"])
            cells.append(f"{h}d IC {a:+.3f}→{b:+.3f} · 하위10% {b0:+.1f}→{b1:+.1f}%p")
        print(f"  [{setname}] KR 클린 11: " + " | ".join(cells))


def sec7_verdict(cand: pd.DataFrame) -> None:
    hdr("§O7 사전 등록 기준 C·D (순수 OOS) — F에서 A·B·E를 통과한 후보 / L 전 후보")
    for setname, methods in (("F", PASSED_INSAMPLE), ("L", L.METHODS)):
        print(f"\n[{setname}]  C = 두 시장 헤드라인 Δ ≥ 0 · D = 상위50(또는 상위20%)·하위10% 회피가 현행보다 나쁘지 않음(지평 평균)")
        for m in methods:
            res = {}
            for mk in ("KR", "US"):
                s = cand[(cand["set"] == setname) & (cand["market"] == mk) & (cand["fit"] == "own") & (cand["method"] == m)]
                res[mk] = (s["d"].mean(), s["d_top50"].mean(), s["d_topQ20"].mean(), s["d_botD10"].mean())
            c_ok = all(res[mk][0] >= 0 for mk in res)
            d_ok = all((max(res[mk][1], res[mk][2]) >= 0) and (res[mk][3] <= 0) for mk in res)
            print(f"  {m:4s} KR Δ{f3(res['KR'][0])} (top50 {res['KR'][1]:+.1f}, Q20 {res['KR'][2]:+.1f}, bot {res['KR'][3]:+.1f}) · "
                  f"US Δ{f3(res['US'][0])} (top50 {res['US'][1]:+.1f}, Q20 {res['US'][2]:+.1f}, bot {res['US'][3]:+.1f}) → "
                  f"C {'통과' if c_ok else '탈락'} · D {'통과' if d_ok else '탈락'}")


def main() -> int:
    oos = {mk: load_oos(mk) for mk in ("KR", "US")}
    for mk in ("KR", "US"):
        if "_score_fundamental" not in oos[mk].columns:
            print(f"⚠️ {mk} OOS 패널에 재무 신호가 없다 — wopt_oos_panel.py --fund fetch 먼저", flush=True)
            return 1
    P = {mk: {s: L.Panel(oos[mk], keys, mk) for s, keys in SETS.items()} for mk in ("KR", "US")}
    PIN = {mk: {s: L.load_panel(mk, keys) for s, keys in SETS.items()} for mk in ("KR", "US")}
    for mk in ("KR", "US"):
        df = oos[mk]
        ev = df[df[[f"fwd_{h}" for h in H]].notna().any(axis=1)]
        cov = ev[[f"_score_{k}" for k in L.FUND_KEYS]].notna().mean().round(2).to_dict()
        print(f"[{mk}] OOS 패널 {len(df)}행 · 평가 가능 {len(ev)}행 · 종목 {ev['ticker'].nunique()} · "
              f"시세 끊김(ended) {int(ev['ended'].sum())}행 · stale>0일 중앙 {int(ev['stale_days'].median())} · 펀더 가용률 "
              + " ".join(f"{k.split('_score_')[1][:5]} {v:.0%}" for k, v in cov.items()), flush=True)
    sec0_hygiene(oos)
    sec1_current(oos, P)
    sec2_shapes(oos, P)
    cand = sec3_candidates(P, PIN)
    sec4_pctnorm(P)
    sec5_curves(P)
    sec6_phantom(PIN)
    sec7_verdict(cand)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
