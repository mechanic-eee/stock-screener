#!/usr/bin/env python3
"""wopt_extra_checks.py — 추가 확인 3건 (네트워크 없음, 이미 가진 패널·벤치마크·DB 사본만 사용).

  §X1 진입 레짐 규칙(벤치마크 200일선 위/아래) — KR 상폐-only·클린·OOS / US 표본내·OOS 로 나눠
      코호트 평균과 현행 점수(L=실전 6신호) 상위 10·25·50 의 60/120/250d 수익. 원 문서 수치의 출처 날짜 집합 확인.
  §X2 ATR 정의 차이 — 검증 패널(종가만) vs 운영(OHLC true range). DB 사본의 OHLC 로 코호트 종목에 대해 두 정의 비교.
  §X3 시세 위생 보강 — DB 사본의 단위 전환 지점(002780·025560), US 연장 구간의 미수정 병합 점프가 OOS IC 에 주는 영향.

  python backtest/wopt_extra_checks.py
"""
from __future__ import annotations

import sqlite3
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
H = L.HORIZONS
DB = L.ROOT / "data" / "screener.db"


def hdr(s: str) -> None:
    print("\n" + "=" * 100 + f"\n{s}\n" + "=" * 100, flush=True)


def f1(x) -> str:
    return "   — " if x is None or not np.isfinite(x) else f"{x:+5.1f}"


def bench_series(mk: str) -> pd.Series:
    b = pd.read_parquet(EXP / "wopt_bench.parquet")
    b = b[b["market"] == mk].sort_values("date")
    return pd.Series(b["close"].astype(float).values, index=pd.to_datetime(b["date"].values))


def regime_at(bench: pd.Series, T: pd.Timestamp):
    """regime_analysis.py / recommend._regime 과 같은 정의: T 이하 마지막 종가 >= 최근 200거래일 평균."""
    hist = bench[bench.index <= T]
    if len(hist) < 200:
        return None, np.nan
    last = float(hist.iloc[-1])
    ma = float(hist.tail(200).mean())
    return last >= ma, (last / ma - 1.0) * 100.0


def per_date_table(df: pd.DataFrame, mk: str, bench: pd.Series, score_col: str | None = None) -> pd.DataFrame:
    """날짜별: 레짐, 코호트 평균, 상위 N(현행 L 점수 또는 score_col) 평균 수익(절대, %)."""
    p = L.Panel(df, L.L_KEYS, mk)
    w = L.registry_weights(L.L_KEYS, verify=False)
    rows = []
    for i, d in enumerate(p.dates):
        above, dist = regime_at(bench, d)
        if above is None:
            continue
        comp = L.composite(p.S[i], w) if score_col is None else p.df[score_col].to_numpy(dtype=float)[p.rows[i]]
        rec = {"date": d, "above": bool(above), "dist": dist, "n": len(comp)}
        for h in H:
            r = p.R[h][i]
            m = np.isfinite(r) & np.isfinite(comp)
            if m.sum() < 8:
                rec[f"coh_{h}"] = np.nan
                for N in (10, 25, 50):
                    rec[f"top{N}_{h}"] = np.nan
                continue
            rec[f"coh_{h}"] = float(r[m].mean())
            order = np.argsort(-comp[m], kind="mergesort")
            rs = r[m][order]
            for N in (10, 25, 50):
                rec[f"top{N}_{h}"] = float(rs[:N].mean()) if m.sum() >= 2 * N else np.nan
        rows.append(rec)
    return pd.DataFrame(rows)


def agg_line(t: pd.DataFrame, label: str) -> None:
    for above, name in ((True, "200일선 위  "), (False, "200일선 아래")):
        s = t[t["above"] == above]
        cells = []
        for h in H:
            n = int(s[f"coh_{h}"].notna().sum())
            cells.append(f"{h}d[{n:>2d}날짜] 코호트 {f1(s[f'coh_{h}'].mean())} · 상위10 {f1(s[f'top10_{h}'].mean())} · "
                         f"25 {f1(s[f'top25_{h}'].mean())} · 50 {f1(s[f'top50_{h}'].mean())}")
        print(f"  {label:24s} {name} | " + " | ".join(cells))


def sec1_regime() -> None:
    hdr("§X1 진입 레짐(벤치마크 200일선 위/아래)별 수익 — 날짜 동일가중 평균, 절대수익 %. 상위 N = 현행 실전 6신호 점수")
    out_rows = []
    for mk in ("KR", "US"):
        bench = bench_series(mk)
        ins = pd.read_parquet(EXP / f"validation_panel_{mk}_v1.parquet")
        ins["date"] = pd.to_datetime(ins["date"])
        oos = pd.read_parquet(EXP / f"wopt_oos_panel_{mk}.parquet")
        oos["date"] = pd.to_datetime(oos["date"])
        oos = oos[oos["date"] <= pd.Timestamp("2026-06-30")]
        t_in = per_date_table(ins, mk, bench)
        t_oos = per_date_table(oos, mk, bench)
        t_in["sample"], t_oos["sample"] = "in", "oos"
        print(f"\n[{mk}]")
        if mk == "KR":
            clean = t_in[t_in["date"] >= L.KR_CLEAN_START]
            agg_line(t_in[t_in["date"] < L.KR_CLEAN_START], "상폐-only 17날짜")
            agg_line(clean, "클린 11날짜(2022-06~24-12)")
            agg_line(t_oos, "OOS 6날짜(2025-03~26-06)")
            agg_line(pd.concat([clean, t_oos]), "클린+OOS 17날짜")
        else:
            agg_line(t_in, "표본내 31날짜")
            agg_line(t_oos, "OOS 6날짜(2025-03~26-06)")
            agg_line(pd.concat([t_in, t_oos]), "합계 37날짜")
        allt = pd.concat([t_in, t_oos])
        allt.insert(0, "market", mk)
        out_rows.append(allt)
        if mk == "KR":
            print("  날짜별(클린+OOS): 날짜 · 레짐(200일선 대비 %) · 코호트 60/120/250 · 상위10 60/120/250")
            for r in pd.concat([clean, t_oos]).itertuples():
                print(f"    {r.date.date()} {'위  ' if r.above else '아래'} ({r.dist:+5.1f}%) | "
                      f"{f1(r.coh_60)} {f1(r.coh_120)} {f1(r.coh_250)} | {f1(r.top10_60)} {f1(r.top10_120)} {f1(r.top10_250)}")
            # 원 문서(regime-analysis.md) 방식 재현: 저장열 composite_full 상위 10
            t0 = per_date_table(ins, mk, bench, score_col="composite_full")
            print("  원 문서 방식 재현(저장열 composite_full 상위10, 날짜 평균):")
            for lbl, s in (("28날짜 전체", t0), ("상폐-only 17", t0[t0["date"] < L.KR_CLEAN_START]),
                           ("클린 11", t0[t0["date"] >= L.KR_CLEAN_START])):
                up, dn = s[s["above"]], s[~s["above"]]
                print(f"    {lbl:12s} 120d 위 {f1(up['top10_120'].mean())} ({int(up['top10_120'].notna().sum())}) / 아래 {f1(dn['top10_120'].mean())} "
                      f"({int(dn['top10_120'].notna().sum())}) · 250d 위 {f1(up['top10_250'].mean())} ({int(up['top10_250'].notna().sum())}) / "
                      f"아래 {f1(dn['top10_250'].mean())} ({int(dn['top10_250'].notna().sum())}) · 코호트 250d 위 {f1(up['coh_250'].mean())} / 아래 {f1(dn['coh_250'].mean())}")
            # 9/6 문서의 '진입 레짐 게이트 +4.4%p' 재현: 클린 시작일 8개(2022-06~2024-03), 상위10 250d, 왕복 0.3% 차감
            g = t0[(t0["date"] >= L.KR_CLEAN_START) & (t0["date"] <= pd.Timestamp("2024-03-31"))].copy()
            hold = g["top10_250"] - 0.3
            gate = np.where(g["above"], hold, 0.0)
            print(f"  GATE 재현(클린 시작일 {len(g)}개): HOLD250 {hold.mean():+.1f}% · GATE·HOLD250 {gate.mean():+.1f}% · 차이 {gate.mean() - hold.mean():+.1f}%p · "
                  f"아래였던 날짜 {[str(d.date()) for d in g.loc[~g['above'], 'date']]} 의 HOLD250 {[round(float(x), 1) for x in hold[~g['above'].values]]}")
            g11 = t0[t0["date"] >= L.KR_CLEAN_START]
            hold11 = g11["top10_250"] - 0.3
            gate11 = np.where(g11["above"], hold11, 0.0)
            print(f"  같은 규칙을 클린 11날짜 전체로: HOLD250 {hold11.mean():+.1f}% · GATE {gate11.mean():+.1f}% · 차이 {gate11.mean() - hold11.mean():+.1f}%p")
    pd.concat(out_rows).to_csv(EXP / "wopt_extra_regime.csv", index=False)


# --------------------------------------------------------------------------- #
def load_ohlc(conn, tickers: list[str], start: str, end: str) -> pd.DataFrame:
    frames = []
    for i in range(0, len(tickers), 400):
        chunk = tickers[i: i + 400]
        q = ("SELECT ticker, date, open, high, low, close, adj_close FROM prices WHERE ticker IN (%s) "
             "AND date >= ? AND date <= ? ORDER BY ticker, date" % ",".join("?" * len(chunk)))
        frames.append(pd.read_sql_query(q, conn, params=[*chunk, start, end]))
    df = pd.concat(frames, ignore_index=True)
    df["date"] = pd.to_datetime(df["date"])
    return df


def sec2_atr() -> None:
    hdr("§X2 ATR 정의 차이 — 검증(종가만: TR=|종가−전일종가|) vs 운영(OHLC true range). 14일 Wilder, 가격 대비 %")
    from screener import indicators, scoring
    conn = sqlite3.connect(f"file:{DB.as_posix()}?mode=ro", uri=True)
    wL = L.registry_weights(L.L_KEYS, verify=False)
    j_atr = L.L_KEYS.index("atr_risk")
    rows_out = []
    for mk in ("KR", "US"):
        oos = pd.read_parquet(EXP / f"wopt_oos_panel_{mk}.parquet")
        oos["date"] = pd.to_datetime(oos["date"])
        oos = oos[oos["date"] <= pd.Timestamp("2026-03-31")].reset_index(drop=True)   # DB OHLC 가 있는 구간
        tick = sorted(oos["ticker"].unique())
        px = load_ohlc(conn, tick, "2024-03-01", "2026-03-31")
        recs = {}
        zero_bars = 0
        for t, g in px.groupby("ticker", sort=False):
            g = g.dropna(subset=["adj_close"])
            close = g["close"].astype(float)
            fac = (g["adj_close"].astype(float) / close).where(close > 0, 1.0).fillna(1.0)   # cache.screen_frame 과 동일
            hi = (g["high"].astype(float) * fac).reset_index(drop=True)
            lo = (g["low"].astype(float) * fac).reset_index(drop=True)
            c = g["adj_close"].astype(float).reset_index(drop=True)
            zero_bars += int(((hi <= 0) | (lo <= 0)).sum())
            a_prod = indicators.atr(hi, lo, c, window=14)
            a_val = indicators.atr(None, None, c, window=14)
            d = g["date"].values
            recs[t] = (d, c.values, a_prod.values, a_val.values, hi.values, lo.values)
        out = []
        for r in oos.itertuples():
            if r.ticker not in recs:
                continue
            d, c, ap, av, hi, lo = recs[r.ticker]
            pos = int(np.searchsorted(d, np.datetime64(r.date), side="right")) - 1
            if pos < 60 or c[pos] <= 0:
                continue
            bad = bool(((hi[max(0, pos - 30): pos + 1] <= 0) | (lo[max(0, pos - 30): pos + 1] <= 0)).any())
            out.append((r.Index, ap[pos] / c[pos] * 100.0, av[pos] / c[pos] * 100.0, bad))
        a = pd.DataFrame(out, columns=["i", "atr_prod", "atr_val", "zero_ohl"]).set_index("i")
        m = oos.join(a, how="inner")
        m = m[np.isfinite(m["atr_prod"]) & np.isfinite(m["atr_val"]) & (m["atr_val"] > 0)]
        chk = (m["atr_val"] - m["_val_atr_risk"]).abs()
        clean = m[~m["zero_ohl"]]
        ratio = clean["atr_prod"] / clean["atr_val"]
        k = float(ratio.median())
        sc = scoring.atr_risk_score
        m = m.assign(s_val=m["atr_val"].map(sc), s_prod=m["atr_prod"].map(sc), s_resc=(m["atr_prod"] / k).map(sc))
        rho = float(np.mean([L.pearson(L.rankdata(g["atr_prod"].values), L.rankdata(g["atr_val"].values))
                             for _, g in m[~m["zero_ohl"]].groupby("date") if len(g) > 20]))
        rho_s = float(np.mean([L.pearson(L.rankdata(g["s_prod"].values), L.rankdata(g["s_val"].values))
                               for _, g in m[~m["zero_ohl"]].groupby("date") if len(g) > 20]))
        print(f"\n[{mk}] 코호트 행 {len(oos)} 중 DB OHLC 매칭 {len(m)} (날짜 {m['date'].nunique()}개: 2025-03~2026-03) · "
              f"패널의 종가 ATR 과 DB 재계산 차이 중앙 {chk.median():.3f}%p")
        print(f"   최근 30봉에 고가·저가가 0 이하인 봉이 있는 행(거래정지 봉 등): {int(m['zero_ohl'].sum())} — 아래 비율·상관은 이 행 제외, "
              f"점수·게이트 통계는 운영 그대로 포함")
        print(f"   ① ATR% 중앙값: 검증 {clean['atr_val'].median():.2f} · 운영 {clean['atr_prod'].median():.2f} · "
              f"비율(운영/검증) 중앙 {k:.2f} (25~75% {ratio.quantile(.25):.2f}~{ratio.quantile(.75):.2f}, 5~95% {ratio.quantile(.05):.2f}~{ratio.quantile(.95):.2f})")
        print(f"   ② 순위 상관(날짜별 Spearman 평균): ATR% {rho:.3f} · 점수 {rho_s:.3f}")
        for lbl, col, acol in (("검증 정의(종가만)", "s_val", "atr_val"), ("운영 정의(OHLC)", "s_prod", "atr_prod"),
                               (f"운영÷{k:.2f} 환산", "s_resc", None)):
            s = m[col]
            gate = f" · 게이트(ATR≤8%) 통과 {float((m[acol] <= 8.0).mean()):.0%}" if acol else \
                f" · 게이트 환산(운영 ATR≤{8.0 * k:.1f}%) 통과 {float((m['atr_prod'] <= 8.0 * k).mean()):.0%}"
            print(f"   ③ {lbl:18s} 점수 평균 {s.mean():5.1f} · 중앙 {s.median():5.1f} · 표준편차 {s.std():4.1f} · "
                  f"100점(포화) {float((s >= 99.999).mean()):.0%} · 70점 이상 {float((s >= 70).mean()):.0%} · 40점 이하 {float((s <= 40).mean()):.0%}{gate}")
        print(f"      점수 차이(운영 − 검증) 평균 {float((m['s_prod'] - m['s_val']).mean()):+.1f}점 · "
              f"환산 후 |차이| 평균 {float((m['s_resc'] - m['s_val']).abs().mean()):.1f}점 (환산 전 {float((m['s_prod'] - m['s_val']).abs().mean()):.1f}점)")
        # 예측력: 같은 행에서 정의별 IC (신호 단독 / 실전 6신호 합성에 끼웠을 때)
        cells = []
        for h in (60, 120):
            ic = {c: [] for c in ("s_val", "s_prod", "s_resc")}
            icc = {c: [] for c in ("s_val", "s_prod", "s_resc")}
            for _, g in m.groupby("date"):
                r = g[f"fwd_{h}"].to_numpy(dtype=float)
                if np.isfinite(r).sum() < 30:
                    continue
                S = np.column_stack([g[f"_score_{kk}"].to_numpy(dtype=float) for kk in L.L_KEYS])
                for c in ic:
                    ic[c].append(L.spearman_ic(g[c].to_numpy(dtype=float), r))
                    S2 = S.copy()
                    S2[:, j_atr] = g[c].to_numpy(dtype=float)
                    icc[c].append(L.spearman_ic(L.composite(S2, wL), r))
            cells.append(f"{h}d 신호 단독 IC 검증 {np.nanmean(ic['s_val']):+.3f} / 운영 {np.nanmean(ic['s_prod']):+.3f} / 환산 {np.nanmean(ic['s_resc']):+.3f}"
                         f" · 합성(L) 검증 {np.nanmean(icc['s_val']):+.3f} / 운영 {np.nanmean(icc['s_prod']):+.3f} / 환산 {np.nanmean(icc['s_resc']):+.3f}"
                         f" ({len(ic['s_val'])}날짜)")
        print("   ④ " + "\n      ".join(cells))
        rows_out.append({"market": mk, "n": len(m), "ratio_median": k, "rank_corr_atr": rho, "rank_corr_score": rho_s,
                         "sat_val": float((m["s_val"] >= 99.999).mean()), "sat_prod": float((m["s_prod"] >= 99.999).mean()),
                         "gate_val": float((m["atr_val"] <= 8).mean()), "gate_prod": float((m["atr_prod"] <= 8).mean()),
                         "mean_val": float(m["s_val"].mean()), "mean_prod": float(m["s_prod"].mean()),
                         "sd_val": float(m["s_val"].std()), "sd_prod": float(m["s_prod"].std())})
    conn.close()
    pd.DataFrame(rows_out).to_csv(EXP / "wopt_extra_atr.csv", index=False)


# --------------------------------------------------------------------------- #
def sec3_hygiene() -> None:
    hdr("§X3 시세 위생 보강")
    import wopt_oos_panel as OP
    conn = sqlite3.connect(f"file:{DB.as_posix()}?mode=ro", uri=True)
    series, meta, _cal = OP.load_linked("KR")
    for t in ("002780", "025560"):
        if t not in series:
            continue
        s = series[t].set_index("date")["close"]
        db = pd.read_sql_query("SELECT date, adj_close FROM prices WHERE ticker=? ORDER BY date", conn, params=(t,))
        db["date"] = pd.to_datetime(db["date"])
        ratio = (db.set_index("date")["adj_close"] / s).dropna()
        rr = ratio.round(3)
        sw = rr[rr != rr.shift(1)]
        print(f"  DB 사본 {t}: DB/링크 종가비가 바뀌는 지점 → " + ", ".join(f"{d.date()}부터 ×{v:g}" for d, v in sw.items()))
    conn.close()

    # US: 연장 구간의 미수정 병합(역분할)으로 보이는 일간 +100% 초과 점프가 수익률 창에 든 행을 빼고 IC 재계산
    series, meta, _cal = OP.load_linked("US")
    oos = pd.read_parquet(EXP / "wopt_oos_panel_US.parquet")
    oos["date"] = pd.to_datetime(oos["date"])
    jump_pos = {}
    old_last = dict(zip(meta["ticker"], meta["old_last"]))
    for t in oos["ticker"].unique():
        s = series.get(t)
        if s is None or len(s) < 3:
            continue
        c = s["close"].values
        r = c[1:] / c[:-1] - 1.0
        ext = s["date"].values[1:] > np.datetime64(old_last[t])
        idx = np.flatnonzero((r > 1.0) & ext) + 1
        if len(idx):
            jump_pos[t] = idx
    devbad = set(meta.loc[meta["overlap_maxdev"] > 0.005, "ticker"])
    print(f"  US: 연장 구간에 일간 +100% 초과 점프가 있는 코호트 종목 {len(jump_pos)} · 겹침 구간 괴리>0.5% 종목 {len(devbad)} "
          f"(그중 코호트 {len(devbad & set(oos['ticker'].unique()))})")
    wL = L.registry_weights(L.L_KEYS, verify=False)
    flags = {h: np.zeros(len(oos), dtype=bool) for h in H}
    for i, (t, pos) in enumerate(zip(oos["ticker"].values, oos["pos"].values)):
        jp = jump_pos.get(t)
        bad0 = t in devbad
        for h in H:
            if bad0 or (jp is not None and ((jp > pos) & (jp <= pos + h)).any()):
                flags[h][i] = True
    p0 = L.Panel(oos, L.L_KEYS, "US")
    df2 = oos.copy()
    for h in H:
        df2.loc[flags[h] & df2[f"fwd_{h}"].notna().values, f"fwd_{h}"] = np.nan
    p1 = L.Panel(df2, L.L_KEYS, "US")
    for h in H:
        nflag = int((flags[h] & oos[f"fwd_{h}"].notna().values).sum())
        a = np.array([L.spearman_ic(L.composite(p0.S[i], wL), p0.R[h][i]) for i in range(p0.n)])
        b = np.array([L.spearman_ic(L.composite(p1.S[i], wL), p1.R[h][i]) for i in range(p1.n)])
        coh0 = np.nanmean([np.nanmean(x) if np.isfinite(x).any() else np.nan for x in p0.R[h]])
        coh1 = np.nanmean([np.nanmean(x) if np.isfinite(x).any() else np.nan for x in p1.R[h]])
        print(f"   {h:>3d}d: 제외 행 {nflag} · L IC 평균 {np.nanmean(a):+.3f} → {np.nanmean(b):+.3f} · 코호트 평균 수익 {coh0:+.1f}% → {coh1:+.1f}% · 날짜별 IC(제외 후) "
              + " ".join("  —  " if not np.isfinite(x) else f"{x:+.3f}" for x in b))


def main() -> int:
    sec1_regime()
    sec2_atr()
    sec3_hygiene()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
