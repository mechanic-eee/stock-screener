#!/usr/bin/env python3
"""select_stats.py — 선별 지표 탐색: **신호 30개의 시험**(사전 등록 §6 ~ §7). 여기서 처음으로 신호를 결과 변수와 맞댄다.
**사전 등록(exports/select_prereg_2027-01-02.md)과 그 부록을 커밋한 뒤에만 돌린다.** 네트워크 없음.

  python backtest/select_stats.py --market KR|US [--data <큰 자료 폴더>] [--placebo 500]

신호일마다(풀에서 그 신호가 있고 250거래일 창이 끝난 종목이 30개 이상일 때)
  · 순위상관: 신호 대 ret250(손절 없는 250거래일 수익) · R(운영 출구의 실현 손익) · wR(비중 상한 반영) · stop60 · stop250
  · 3등분(신호 순, 같으면 종목코드 순): 기대 부호로 좋은 쪽 − 나쁜 쪽의 평균 R, 중앙값 R, 평균 R10, 평균 wR10, 평균 ret250, 손절 비율
네 줄의 신호일을 같은 달끼리 평균해 달 시계열을 만들고, 12개월 원형 블록(5,000번)으로 범위와 유의확률을 낸다.
주 통계량 S1 = R10 의 방향을 맞춘 3등분 차이. S2 = 평균 R, S3 = 중앙값 R, S4 = wR10, IC250 = ret250 과의 방향을 맞춘 순위상관.

모집단·풀: 풀 F(운영 게이트)의 NC·UALL(판정) + U50·U30(탐색 — 모집단과의 상호작용), 풀 P(가격 게이트)의 NC·UALL(민감도).
표본: 발견 · 보류 · 발견(울타리: 250거래일 창이 발견 기간 안에서 끝나는 신호일만).
출력: exports/select_signals_<시장>.csv(신호 × 모집단 × 풀 × 표본) · exports/select_pass_<시장>.json(통과 목록) ·
      exports/select_placebo_<시장>.json(가짜 신호의 통과 비율) · <data>/<시장>_select/perdate.parquet(신호일별 값 — 다른 스크립트가 쓴다)
"""
from __future__ import annotations

import argparse
import json
import time

import numpy as np
import pandas as pd
import select_lib as SL

SL.block_network()

from wopt_lib import rankdata  # noqa: E402  (평균순위 — pandas 의 rank 기본과 같다)

COMBOS = [("F", "NC"), ("F", "UALL"), ("F", "U50"), ("F", "U30"), ("P", "NC"), ("P", "UALL")]
TG = ["R", "R10", "wR10", "ret250", "stop60", "stop250", "wR"]
ALL_SIGS = SL.SIGNALS + SL.REF_SIGNALS + SL.EXPLORE_SIGNALS
MONTH_STATS = ["S1", "S2", "S3", "S4", "IC250", "IC_R", "IC_wR", "IC_stop60", "IC_stop250", "d_stop60", "d_stop250", "d_ret250", "good_ret250_vs_pool", "good_ret250_vs_idx",
               "good_R10", "bad_R10", "good_stop250", "bad_stop250", "cover", "n_sig"]
BIG_N = 5                       # 큰 승자로 빼는 종목 수(S2x)


def load_all(data, mk: str) -> pd.DataFrame:
    keep = list(dict.fromkeys(["ticker", "date", "line", "dd", "gate", "gate_f", "disc", "emb", "complete", "idx250"] + TG + [s[0] for s in ALL_SIGS]))
    fr = []
    for line in SL.LINES:
        f = SL.load_panel(data, mk, line, with_tgt=True)
        fr.append(f[keep])
    df = pd.concat(fr, ignore_index=True)
    df = df[df["gate"].to_numpy(bool) & df["complete"].to_numpy(bool)].reset_index(drop=True)      # 살 수 있고 창이 끝난 행만(풀 P ⊇ 풀 F)
    bad = ~np.isfinite(df[TG].to_numpy(float)).all(axis=1)
    if bad.any():
        print(f"  결과 변수가 빈 행 {int(bad.sum())}개를 뺀다", flush=True)
        df = df[~bad].reset_index(drop=True)
    return df


def _corr(ra: np.ndarray, rb: np.ndarray) -> float:
    sa, sb = ra.std(), rb.std()
    if sa == 0 or sb == 0:
        return np.nan
    return float(((ra - ra.mean()) * (rb - rb.mean())).mean() / (sa * sb))


def per_date(df: pd.DataFrame, drop: set | None = None, combos=COMBOS, sigs=ALL_SIGS, tag: str = "") -> pd.DataFrame:
    """신호일 × (풀, 모집단) × 신호의 값. drop: 빼고 계산할 종목들(큰 승자)."""
    if drop:
        df = df[~df["ticker"].isin(drop)].reset_index(drop=True)
    df = df.sort_values(["line", "date", "ticker"]).reset_index(drop=True)
    dd = df["dd"].to_numpy(float)
    gf = df["gate_f"].to_numpy(bool)
    T = df[TG].to_numpy(float)
    idxr = df["idx250"].to_numpy(float)
    S = df[[s[0] for s in sigs]].to_numpy(float)
    sign = np.array([s[1] for s in sigs], dtype=float)
    keys = [s[0] for s in sigs]
    um = {u: SL.umask(dd, u) for _p, u in combos}
    tick = df["ticker"].to_numpy()
    grp = df.groupby(["line", "date"], sort=True).indices
    iR, iR10, iw10, iret, is60, is250, iw = (TG.index(k) for k in TG)
    rows = []
    for (line, date), ix in grp.items():
        ix = np.sort(ix)
        for pool, u in combos:
            m = um[u][ix] & (gf[ix] if pool == "F" else True)
            jx = ix[m]
            npool = len(jx)
            if npool < SL.MIN_NAMES:
                continue
            Tg = T[jx]
            pool_ret, pool_idx = float(np.nanmean(Tg[:, iret])), float(np.nanmean(idxr[jx]))
            for j, key in enumerate(keys):
                x = S[jx, j]
                ok = np.isfinite(x)
                n = int(ok.sum())
                if n < SL.MIN_NAMES:
                    continue
                xs, Ts = x[ok], Tg[ok]
                order = np.argsort(xs, kind="stable")             # 행이 이미 종목코드 순이므로 같은 값은 종목코드 순으로 남는다
                k = n // 3
                lo, hi = order[:k], order[-k:]
                good, bad = (hi, lo) if sign[j] > 0 else (lo, hi)
                G, B = Ts[good], Ts[bad]
                rx = rankdata(xs)
                rec = {"line": line, "date": date, "pool": pool, "universe": u, "signal": key, "n_pool": npool, "n_sig": n, "cover": n / npool,
                       "S1": float(G[:, iR10].mean() - B[:, iR10].mean()), "S2": float(G[:, iR].mean() - B[:, iR].mean()),
                       "S3": float(np.median(G[:, iR]) - np.median(B[:, iR])), "S4": float(G[:, iw10].mean() - B[:, iw10].mean()),
                       "IC250": sign[j] * _corr(rx, rankdata(Ts[:, iret])), "IC_R": sign[j] * _corr(rx, rankdata(Ts[:, iR])),
                       "IC_wR": sign[j] * _corr(rx, rankdata(Ts[:, iw])),
                       # 손절 여부와의 순위상관은 "기대한 방향이면 +"(좋은 쪽이 덜 손절된다)가 되게 부호를 뒤집는다
                       "IC_stop60": -sign[j] * _corr(rx, rankdata(Ts[:, is60])), "IC_stop250": -sign[j] * _corr(rx, rankdata(Ts[:, is250])),
                       "d_stop60": float(G[:, is60].mean() - B[:, is60].mean()), "d_stop250": float(G[:, is250].mean() - B[:, is250].mean()),
                       "d_ret250": float(G[:, iret].mean() - B[:, iret].mean()),
                       "good_ret250_vs_pool": float(G[:, iret].mean() - pool_ret), "good_ret250_vs_idx": float(G[:, iret].mean() - pool_idx),
                       "good_R10": float(G[:, iR10].mean()), "bad_R10": float(B[:, iR10].mean()),
                       "good_stop250": float(G[:, is250].mean()), "bad_stop250": float(B[:, is250].mean())}
                rows.append(rec)
    out = pd.DataFrame(rows)
    out["month"] = SL.month_key(out["date"])
    if tag:
        out["tag"] = tag
    return out


def summarise(pd_: pd.DataFrame, mk: str, big: pd.DataFrame | None = None) -> pd.DataFrame:
    """신호일별 값 → (풀, 모집단, 신호, 표본)의 달 평균·범위. big: 큰 승자를 뺀 신호일별 값(S2x 용)."""
    cal, _ = SL.lib(mk).calendar()
    cp = np.searchsorted(cal, pd_["date"].to_numpy(dtype="datetime64[ns]"), side="right") - 1
    end = np.minimum(cp + 250, len(cal) - 1)
    pd_ = pd_.assign(disc=(pd_["date"] <= SL.SPLIT[mk]).to_numpy(), emb=(cal[end] <= np.datetime64(SL.SPLIT[mk])))
    samples = {"발견": pd_["disc"].to_numpy(), "보류": ~pd_["disc"].to_numpy(), "발견(울타리)": pd_["disc"].to_numpy() & pd_["emb"].to_numpy()}
    bigm = None
    if big is not None:
        bigm = big.assign(disc=(big["date"] <= SL.SPLIT[mk]).to_numpy())
    rows = []
    for smp, sm in samples.items():
        x = pd_[sm]
        for (pool, u, sig), g in x.groupby(["pool", "universe", "signal"], sort=False):
            mser = g.groupby("month")[MONTH_STATS].mean().sort_index()
            rec = {"market": mk, "pool": pool, "universe": u, "signal": sig, "sample": smp, "months": int(len(mser)), "dates": int(len(g)),
                   "cover": float(mser["cover"].mean()), "n_sig": float(mser["n_sig"].mean())}
            for st in MONTH_STATS[:-2]:
                b = SL.boot(mser[st].to_numpy(float))
                rec[st] = b["mean"]
                if st in ("S1", "S2", "S3", "S4", "IC250", "IC_R", "IC_wR", "IC_stop60", "IC_stop250", "d_stop250", "d_stop60", "d_ret250", "good_ret250_vs_pool"):
                    rec[f"{st}_lo"], rec[f"{st}_hi"] = b["lo"], b["hi"]
                if st == "S1":
                    rec.update(S1_lo90=b["lo90"], S1_hi90=b["hi90"], S1_p=b["p"], S1_pos=b["pos"], S1_se=b["se"])
                if st == "IC250":
                    rec.update(IC250_p=b["p"], IC250_pos=b["pos"])
            if bigm is not None and smp != "발견(울타리)":
                gb = bigm[(bigm["pool"] == pool) & (bigm["universe"] == u) & (bigm["signal"] == sig) & (bigm["disc"] == (smp == "발견"))]
                if len(gb):
                    mb = gb.groupby("month")[["S1", "S2"]].mean()
                    rec["S2x"], rec["S1x"] = float(mb["S2"].mean()), float(mb["S1"].mean())
            rows.append(rec)
    out = pd.DataFrame(rows)
    # Benjamini–Hochberg: (풀, 모집단, 표본)마다 후보 30개의 S1 유의확률에
    out["S1_q"] = np.nan
    cand = out["signal"].isin(SL.SIG_KEYS).to_numpy()
    for (_p, _u, _s), ix in out[cand].groupby(["pool", "universe", "sample"]).indices.items():
        ii = np.flatnonzero(cand)[ix]
        out.loc[ii, "S1_q"] = SL.bh(out.loc[ii, "S1_p"].to_numpy(float))
    return out


def judge(sm: pd.DataFrame) -> pd.DataFrame:
    """사전 등록 §7: 발견 통과 / 반대 부호 / 보류 확인."""
    sm = sm.copy()
    same = (sm["S2"] > 0) & (sm["S4"] > 0) & (sm["IC250"] > 0)
    sm["disc_pass"] = (sm["sample"] == "발견") & (sm["S1"] > 0) & (sm["S1_lo"] > 0) & same & (sm["cover"] >= SL.MIN_COVER)
    sm["emb_pass"] = (sm["sample"] == "발견(울타리)") & (sm["S1"] > 0) & (sm["S1_lo"] > 0) & same & (sm["cover"] >= SL.MIN_COVER)
    sm["opposite"] = (sm["S1_hi"] < 0)
    sm["hold_ok"] = (sm["sample"] == "보류") & (sm["S1"] > 0) & (sm["S1_lo90"] > 0) & same & (sm["S1_pos"] >= 0.60)
    sm["untestable"] = sm["cover"] < SL.MIN_COVER
    return sm


def placebo(df: pd.DataFrame, mk: str, n_fake: int, seed: int = 20270102) -> dict:
    """종목마다 고정된 난수를 신호로 삼은 가짜 신호 n_fake 개에 같은 통과 규칙을 적용한다(풀 F 의 NC·UALL — 사전 등록).
    U50·U30 은 결과를 본 뒤에 더했다(탐색 표의 값을 가짜 신호 분포에 대어 보려는 것)."""
    df = df[df["gate_f"].to_numpy(bool)].sort_values(["line", "date", "ticker"]).reset_index(drop=True)
    codes, names = pd.factorize(df["ticker"])
    Z = np.random.default_rng(seed).standard_normal((len(names), n_fake)).astype(np.float32)
    dd = df["dd"].to_numpy(float)
    T = df[["R10", "R", "wR10", "ret250"]].to_numpy(float)
    month = SL.month_key(df["date"])
    disc = (df["date"] <= SL.SPLIT[mk]).to_numpy()
    grp = df.groupby(["line", "date"], sort=True).indices
    out, dist = {}, {}
    for u in ("NC", "UALL", "U50", "U30"):
        um = SL.umask(dd, u)
        recs = []          # (month, disc, S1[n_fake], S2, S4, IC)
        for (_line, _date), ix in grp.items():
            jx = np.sort(ix)[um[np.sort(ix)]]
            n = len(jx)
            if n < SL.MIN_NAMES:
                continue
            X = Z[codes[jx]]                                    # n × n_fake
            order = np.argsort(X, axis=0, kind="stable")
            k = n // 3
            lo, hi = order[:k], order[-k:]
            Tg = T[jx]
            d = [Tg[hi, c].mean(axis=0) - Tg[lo, c].mean(axis=0) for c in range(3)]
            rk = np.empty_like(order, dtype=np.float32)
            np.put_along_axis(rk, order, np.arange(n, dtype=np.float32)[:, None], axis=0)
            rt = rankdata(Tg[:, 3]).astype(np.float32)
            rk -= rk.mean(axis=0)
            rt -= rt.mean()
            ic = (rk * rt[:, None]).mean(axis=0) / (rk.std(axis=0) * rt.std())
            recs.append((int(month[jx[0]]), bool(disc[jx[0]]), d[0], d[1], d[2], ic))
        res = {}
        for smp, flag in (("발견", True), ("보류", False)):
            sub = [r for r in recs if r[1] == flag]
            months = sorted({r[0] for r in sub})
            mi = {m: i for i, m in enumerate(months)}
            acc = np.zeros((4, len(months), n_fake))
            cnt = np.zeros(len(months))
            for r in sub:
                i = mi[r[0]]
                cnt[i] += 1
                for a in range(4):
                    acc[a, i] += r[2 + a]
            acc /= cnt[None, :, None]
            S1 = acc[0]
            ixb = SL.boot_index(len(months))
            lo95, lo90, hi95 = np.empty(n_fake), np.empty(n_fake), np.empty(n_fake)
            for c0 in range(0, n_fake, 25):
                mb = S1[:, c0:c0 + 25][ixb].mean(axis=1)           # B × 25
                q = np.quantile(mb, [0.025, 0.05, 0.975], axis=0)
                lo95[c0:c0 + 25], lo90[c0:c0 + 25], hi95[c0:c0 + 25] = q[0], q[1], q[2]
            mean = acc.mean(axis=1)                                 # 4 × n_fake
            same = (mean[1] > 0) & (mean[2] > 0) & (mean[3] > 0)
            res[smp] = {"S1": mean[0], "lo95": lo95, "lo90": lo90, "hi95": hi95, "same": same, "pos": (S1 > 0).mean(axis=0), "months": len(months)}
        dp = (res["발견"]["S1"] > 0) & (res["발견"]["lo95"] > 0) & res["발견"]["same"]
        dp_range_only = (res["발견"]["lo95"] > 0) | (res["발견"]["hi95"] < 0)
        hp = (res["보류"]["S1"] > 0) & (res["보류"]["lo90"] > 0) & res["보류"]["same"] & (res["보류"]["pos"] >= 0.60)
        out[u] = {"fake_signals": int(n_fake), "months_discovery": res["발견"]["months"], "months_holdout": res["보류"]["months"],
                  "discovery_pass_rate": float(dp.mean()), "expected_chance_passes_of_30": float(dp.mean() * 30),
                  "discovery_range_excludes_zero_either_side_rate": float(dp_range_only.mean()),
                  "holdout_confirm_rate_unconditional": float(hp.mean()),
                  "discovery_and_holdout_rate": float((dp & hp).mean()), "expected_chance_held_of_30": float((dp & hp).mean() * 30),
                  "holdout_confirm_rate_given_discovery_pass": float(hp[dp].mean()) if dp.any() else None,
                  "sd_of_S1_discovery": float(res["발견"]["S1"].std()), "sd_of_S1_holdout": float(res["보류"]["S1"].std()),
                  "abs_S1_q95_discovery": float(np.quantile(np.abs(res["발견"]["S1"]), 0.95)),
                  "abs_S1_q95_holdout": float(np.quantile(np.abs(res["보류"]["S1"]), 0.95))}
        dist[f"{u}|발견"], dist[f"{u}|보류"] = res["발견"]["S1"], res["보류"]["S1"]
    return out, dist


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--market", required=True, choices=SL.MARKETS)
    ap.add_argument("--data", default=None)
    ap.add_argument("--placebo", type=int, default=500)
    args = ap.parse_args()
    mk = args.market
    data = SL.data_dir(args.data)
    t0 = time.time()
    df = load_all(data, mk)
    print(f"[{mk}] 창이 끝난 풀 P 행 {len(df):,} · 풀 F {int(df['gate_f'].sum()):,} · {time.time() - t0:.0f}s", flush=True)
    pdt = per_date(df)
    print(f"  신호일별 값 {len(pdt):,}줄 · {time.time() - t0:.0f}s", flush=True)
    # 큰 승자: (표본)마다 전 종목 풀 F 에서 R 의 합이 가장 큰 5종목
    f = df[df["gate_f"].to_numpy(bool)]
    big = {}
    for smp, m in (("발견", f["disc"].to_numpy(bool)), ("보류", ~f["disc"].to_numpy(bool))):
        s = f[m].groupby("ticker")["R"].sum().sort_values(ascending=False)
        big[smp] = [(t, float(v)) for t, v in s.head(BIG_N).items()]
    drop = {t for v in big.values() for t, _ in v}
    pbig = per_date(df, drop=drop, combos=[("F", "NC"), ("F", "UALL")])
    print(f"  큰 승자 {sorted(drop)} 를 뺀 값 {len(pbig):,}줄 · {time.time() - t0:.0f}s", flush=True)
    sm = judge(summarise(pdt, mk, pbig))
    pdt.to_parquet(SL.sel_dir(data, mk) / "perdate.parquet", index=False)
    # ---- 가짜 신호(사전 등록 §6-6). 결과를 본 뒤에 더한 것: 가짜 신호의 S1 분포로 매긴 유의확률(S1_pemp)과 그 BH 보정(S1_qemp).
    #      달 블록 범위가 실제보다 좁다는 것이 가짜 신호에서 드러났기 때문에, 같은 통계량을 그 분포에 대어 본 값을 표에 함께 싣는다(판정에는 쓰지 않는다).
    sm["S1_pemp"], sm["S1_qemp"] = np.nan, np.nan
    if args.placebo:
        pl, dist = placebo(df, mk, args.placebo)
        (SL.EXP / f"select_placebo_{mk}.json").write_text(json.dumps(pl, ensure_ascii=False, indent=1), encoding="utf-8")
        np.savez_compressed(SL.sel_dir(data, mk) / "placebo_S1.npz", **{k.replace("|", "_"): v for k, v in dist.items()})
        for key, arr in dist.items():
            u, smp = key.split("|")
            m = ((sm["pool"] == "F") & (sm["universe"] == u) & (sm["sample"] == smp)).to_numpy()
            a = np.abs(arr)
            sm.loc[m, "S1_pemp"] = [(1.0 + float((a >= abs(v)).sum())) / (1.0 + len(a)) if np.isfinite(v) else np.nan for v in sm.loc[m, "S1"]]
            mc = m & sm["signal"].isin(SL.SIG_KEYS).to_numpy()
            sm.loc[mc, "S1_qemp"] = SL.bh(sm.loc[mc, "S1_pemp"].to_numpy(float))
    sm.round(6).to_csv(SL.EXP / f"select_signals_{mk}.csv", index=False)
    passes = {}
    for u in ("NC", "UALL"):
        x = sm[(sm["pool"] == "F") & (sm["universe"] == u) & sm["signal"].isin(SL.SIG_KEYS)]
        d = x[x["sample"] == "발견"].set_index("signal")
        h = x[x["sample"] == "보류"].set_index("signal")
        e = x[x["sample"] == "발견(울타리)"].set_index("signal")
        dp = [k for k in SL.SIG_KEYS if k in d.index and bool(d.loc[k, "disc_pass"])]
        passes[u] = {"discovery_pass": dp, "discovery_pass_BH_q10": [k for k in dp if d.loc[k, "S1_q"] <= 0.10],
                     "discovery_opposite_sign": [k for k in SL.SIG_KEYS if k in d.index and bool(d.loc[k, "opposite"])],
                     "holdout_confirmed": [k for k in dp if k in h.index and bool(h.loc[k, "hold_ok"])],
                     "embargoed_discovery_pass": [k for k in SL.SIG_KEYS if k in e.index and bool(e.loc[k, "emb_pass"])],
                     "untestable": [k for k in SL.SIG_KEYS if k in d.index and bool(d.loc[k, "untestable"])],
                     "eligible_for_composite": [k for k in dp if k not in SL.CONTAMINATED]}
    passes["big_winners_removed_for_S2x"] = big
    (SL.EXP / f"select_pass_{mk}.json").write_text(json.dumps(passes, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(passes, ensure_ascii=False, indent=1), flush=True)
    if args.placebo:
        print(json.dumps(pl, ensure_ascii=False, indent=1), flush=True)
    pd.set_option("display.width", 260)
    pd.set_option("display.max_rows", 400)
    for u in ("NC", "UALL"):
        for smp in ("발견", "보류"):
            x = sm[(sm["pool"] == "F") & (sm["universe"] == u) & (sm["sample"] == smp)].set_index("signal")
            cols = ["months", "cover", "S1", "S1_lo", "S1_hi", "S1_p", "S1_q", "S1_pemp", "S1_qemp", "S1_pos", "S2", "S2x", "S3", "S4", "IC250", "IC_R", "d_stop250",
                    "d_ret250", "disc_pass", "hold_ok", "opposite"]
            print(f"\n[{mk}] 풀 F · {u} · {smp}")
            print(x.reindex([s[0] for s in ALL_SIGS])[cols].round(3).to_string())
    print(f"끝 · {time.time() - t0:.0f}s", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
