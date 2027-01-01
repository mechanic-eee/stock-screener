#!/usr/bin/env python3
"""attr_stops.py — 계획서 §4(손절 검시) · §7(재진입, 포지션 단위) · §4 끝(순위 × 손절, 탐색).

대상 집합: A 운영 계좌 B0의 거래 · M 월말 TOP15 진입 전부(포지션 하나씩) · P 월말 POOL 전부 · D 12-29 분기말 상위 30.
출력(exports/): attr_stops_long.csv(통계 한 줄씩) · attr_stop_grid.csv(손절 폭 격자) · attr_rank_stop.csv(순위 × 손절) ·
  attr_reentry.csv · attr_trades_{KR,US}.csv(B0 거래 + 재진입 표시)
  python backtest/attr_stops.py      # 먼저 attr_positions.py
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

import attr_lib as A  # noqa: E402
import wopt_lib as WL  # noqa: E402

GRID = [f"{k:g}" for k in A.KGRID]
SETS = {"A": "운영 계좌 B0의 거래", "M": "월말 상위 15 전부", "P": "월말 게이트 통과 풀 전부", "D": "12-29 분기말 상위 30"}


def fl(df: pd.DataFrame, col: str) -> pd.DataFrame:
    return df.assign(_x=df[col].astype(float))


def rec(mk, st, stat, r, **kw) -> dict:
    return {"market": mk, "set": st, "stat": stat, "value": r.get("mean"), "lo": r.get("lo"), "hi": r.get("hi"),
            "n_cohorts": r.get("n"), "n_pos": r.get("n_pos"), **kw}


def flag_reentry(df: pd.DataFrame, within: int = 60) -> pd.DataFrame:
    """같은 종목의 앞 포지션이 손절로 끝났고(체결일 x ≤ 새 진입일 e0), 그 체결일부터 새 진입일까지 within 거래일 이하."""
    df = df.sort_values(["ticker", "e0"]).copy()
    re60 = np.zeros(len(df), dtype=bool)
    ever = np.zeros(len(df), dtype=bool)
    gap = np.full(len(df), np.nan)
    pos = 0
    for _, g in df.groupby("ticker", sort=False):
        e0 = g["e0"].to_numpy()
        st = g["stop_2.5"].to_numpy(dtype=bool)
        x = g["x"].to_numpy(dtype=float)
        for j in range(len(g)):
            best = np.inf
            for i in range(j):
                if st[i] and x[i] <= e0[j]:
                    best = min(best, e0[j] - x[i])
            if np.isfinite(best):
                ever[pos + j] = True
                gap[pos + j] = best
                re60[pos + j] = best <= within
        pos += len(g)
    df["reentry60"], df["stopped_before"], df["gap_since_stop"] = re60, ever, gap
    return df


def forensics(mk: str, st: str, df: pd.DataFrame, block: int) -> tuple[list, list]:
    out, grid = [], []
    comp = df[df["complete"]]
    stp = df[df["stop_2.5"].astype(bool)]
    stc = comp[comp["stop_2.5"].astype(bool)]
    out.append(rec(mk, st, "n_positions", {"mean": len(df), "n": df["k"].nunique(), "n_pos": len(df)}))
    out.append(rec(mk, st, "n_complete", {"mean": len(comp), "n": comp["k"].nunique(), "n_pos": len(comp)}))
    out.append(rec(mk, st, "stop_rate_250", A.cluster_mean(fl(comp, "stop_2.5"), "_x", block=block)))
    d = comp[comp["rw_stop"].notna()]
    if len(d):
        trg = d.assign(_t=(d["trig_2.5"] >= 0).astype(float))            # 발동(체결 여부와 무관) — 기준선과 같은 정의
        out.append(rec(mk, st, "stop_trigger_rate", A.cluster_mean(trg, "_t", block=block)))
        out.append(rec(mk, st, "stop_rate_random_walk", A.cluster_mean(d, "rw_stop", block=block)))
        out.append(rec(mk, st, "stop_minus_random_walk", A.cluster_mean(trg.assign(_x=trg["_t"] - trg["rw_stop"]), "_x", block=block)))
        out.append(rec(mk, st, "winner_share_random_walk", A.cluster_mean(d, "rw_win", block=block)))
        out.append(rec(mk, st, "winner_minus_random_walk",
                       A.cluster_mean(d.assign(_x=d["winner"].astype(float) - d["rw_win"]), "_x", block=block)))
        out.append(rec(mk, st, "sigma_daily_mean", A.cluster_mean(d, "sigma_daily", block=block)))
    # 손절까지 걸린 시간
    if len(stp):
        t = stp["trig_2.5"].to_numpy(dtype=float)
        for q in (10, 25, 50, 75, 90):
            out.append(rec(mk, st, f"time_to_stop_p{q}", {"mean": float(np.quantile(t, q / 100)), "n": stp["k"].nunique(), "n_pos": len(stp)}))
        for n in (5, 10, 20, 60):
            out.append(rec(mk, st, f"stopped_within_{n}", A.cluster_mean(stp.assign(_x=(stp["trig_2.5"] < n).astype(float)), "_x", block=block)))
        out.append(rec(mk, st, "stop_loss_pct", A.cluster_mean(stp, "ret_2.5", block=block)))
        out.append(rec(mk, st, "stop_loss_r", A.cluster_mean(stp, "loss_r", block=block)))
        # 손절 뒤 수익
        for h in A.POST:
            d = stp[stp[f"post_{h}"].notna()]
            if d.empty:
                continue
            d = d.assign(_rel=d[f"post_{h}"] - d[f"post_idx_{h}"], _up=(d[f"post_{h}"] > 0).astype(float),
                         _beat=(d[f"post_{h}"] > d[f"post_idx_{h}"]).astype(float))
            out.append(rec(mk, st, "post_raw", A.cluster_mean(d, f"post_{h}", block=block), h=h, median=float(d[f"post_{h}"].median())))
            out.append(rec(mk, st, "post_index", A.cluster_mean(d, f"post_idx_{h}", block=block), h=h))
            out.append(rec(mk, st, "post_rel", A.cluster_mean(d, "_rel", block=block), h=h, median=float(d["_rel"].median())))
            out.append(rec(mk, st, "post_up_share", A.cluster_mean(d, "_up", block=block), h=h))
            out.append(rec(mk, st, "post_beat_index_share", A.cluster_mean(d, "_beat", block=block), h=h))
            # 코호트 평균의 평균(코호트마다 같은 무게)
            cm = d.groupby("k")["_rel"].mean().sort_index()
            out.append(rec(mk, st, "post_rel_cohort_mean", {**A.boot_mean(cm.to_numpy(), block=block), "n_pos": len(d)}, h=h))
        # 되돌아온 비율 (+ 무작위 행보 기준선: 같은 변동성·같은 남은 기간에 추세가 0이라면)
        for nm in ("e", "1r", "2r"):
            for basis in ("hi", "cl"):
                out.append(rec(mk, st, f"back_{nm}_{basis}_by_time_exit", A.cluster_mean(fl(stc, f"back_{nm}_{basis}"), "_x", block=block)))
            d = stc[stc[f"rw_{nm}"].notna()]
            if len(d):
                out.append(rec(mk, st, f"back_{nm}_random_walk", A.cluster_mean(d, f"rw_{nm}", block=block)))
                out.append(rec(mk, st, f"back_{nm}_cl_minus_random_walk",
                               A.cluster_mean(d.assign(_x=d[f"back_{nm}_cl"].astype(float) - d[f"rw_{nm}"]), "_x", block=block)))
            d = stp[stp[f"back250_{nm}_hi"].notna()]
            if len(d):
                out.append(rec(mk, st, f"back_{nm}_hi_within_250_after", A.cluster_mean(fl(d, f"back250_{nm}_hi"), "_x", block=block)))
    # 승자와 역행폭
    win = comp[comp["winner"].astype(bool)]
    out.append(rec(mk, st, "winner_share", A.cluster_mean(fl(comp, "winner"), "_x", block=block)))
    if len(stc):
        out.append(rec(mk, st, "stopped_that_were_winners", A.cluster_mean(fl(stc, "winner"), "_x", block=block)))
    if len(win):
        cut = win.assign(_x=((win["trig_2.5"] >= 0) & (win["trig_2.5"] < win["win_first"])).astype(float))
        out.append(rec(mk, st, "winners_cut_by_2.5", A.cluster_mean(cut, "_x", block=block)))
        for basis in ("close", "low"):
            col = f"mae_win_{basis}_atr"
            for q in (50, 80, 90):
                r = A.cluster_stat(win[["k", col]], lambda x, c=col, qq=q: float(np.quantile(x[c].to_numpy(), qq / 100)), block=block)
                out.append(rec(mk, st, f"winner_mae_{basis}_p{q}", {**r, "n_pos": len(win)}))
        out.append(rec(mk, st, "winner_never_below_entry", A.cluster_mean(win.assign(_x=(win["mae_win_close_atr"] <= 0).astype(float)), "_x", block=block)))
    # 손절 폭 격자 (창이 끝난 포지션만)
    if len(comp):
        ap = comp["atr_pct_entry"].to_numpy() / 100.0
        w25 = np.minimum(0.01 / (2.5 * ap), 0.15)
        base_ret = comp["ret_2.5"].to_numpy()
        for tag in GRID + ["none"]:
            k = float(tag) if tag != "none" else np.nan
            if tag == "none":
                ret, stopped, trig = comp["hold_ret"].to_numpy(), np.zeros(len(comp), dtype=bool), np.full(len(comp), -1)
                w, unc = w25, 0.01 / (2.5 * ap)
            else:
                ret, stopped, trig = comp[f"ret_{tag}"].to_numpy(), comp[f"stop_{tag}"].to_numpy(dtype=bool), comp[f"trig_{tag}"].to_numpy()
                unc = 0.01 / (k * ap)
                w = np.minimum(unc, 0.15)
            c2 = comp.assign(_ret=ret, _d=ret - base_ret, _stop=stopped.astype(float), _c=w * ret, _dc=w * ret - w25 * base_ret,
                             _r=ret / ((k if tag != "none" else 2.5) * ap), _cap=(unc > 0.15).astype(float), _w=w)
            g = {"market": mk, "set": st, "k": tag, "n_pos": len(comp), "n_cohorts": int(comp["k"].nunique()),
                 "size_vs_2.5": float(w.mean() / w25.mean()), "size_nominal": (2.5 / k) if tag != "none" else 1.0,
                 "weight_mean": float(w.mean()), "cap_share": float(c2["_cap"].mean()),
                 "ret_p05": float(np.quantile(ret, 0.05)), "ret_min": float(ret.min()), "ret_median": float(np.median(ret))}
            for nm, col in (("stop_rate", "_stop"), ("ret_mean", "_ret"), ("d_ret_vs_2.5", "_d"), ("contrib_mean", "_c"),
                            ("d_contrib_vs_2.5", "_dc"), ("r_mean", "_r")):
                r = A.cluster_mean(c2, col, block=block)
                g[nm], g[nm + "_lo"], g[nm + "_hi"] = r["mean"], r["lo"], r["hi"]
            sl = c2[stopped]
            g["loss_when_stopped"] = float(sl["_ret"].mean()) if len(sl) else np.nan
            g["loss_when_stopped_r"] = float(sl["_r"].mean()) if len(sl) else np.nan
            if len(win):
                wi = comp["winner"].to_numpy(dtype=bool)
                kept = ~((trig[wi] >= 0) & (trig[wi] < comp["win_first"].to_numpy()[wi]))
                kk = A.cluster_mean(comp[wi].assign(_x=kept.astype(float)), "_x", block=block)
                g["winners_kept"], g["winners_kept_lo"], g["winners_kept_hi"], g["n_winners"] = kk["mean"], kk["lo"], kk["hi"], int(wi.sum())
            grid.append(g)
    return out, grid


def rank_stop(mk: str, P: pd.DataFrame) -> list:
    """(탐색) POOL 안에서 L과 결과의 달별 순위 상관, L 5분위·ATR% 3분위별 손절."""
    out = []
    c = P[P["complete"]].copy()
    ap = c["atr_pct_entry"] / 100.0
    c["r25"] = c["ret_2.5"] / (2.5 * ap)
    c["w25"] = np.minimum(0.01 / (2.5 * ap), 0.15)
    c["contrib"] = c["w25"] * c["ret_2.5"]
    c["contrib_nostop"] = c["w25"] * c["hold_ret"]
    c["stopf"] = c["stop_2.5"].astype(float)
    c["winner"] = c["winner"].astype(float)
    c["trig_f"] = np.where(c["stop_2.5"].astype(bool), c["trig_2.5"], np.nan)
    targets = [("hold_ret", "손절 없는 250일 수익"), ("ret_2.5", "손절을 둔 수익"), ("stopf", "손절 발동(1/0)"), ("r25", "R배수"),
               ("contrib", "계좌 기여(비중 × 손절 수익)"), ("contrib_nostop", "계좌 기여(비중 × 무손절 수익)"),
               ("tr_fwd20_over_atr", "진입 뒤 20봉 변동폭 ÷ 진입 ATR")]
    for sig, sname in (("L", "L(운영 ATR 순위 — 주 줄)"), ("L_study", "L(계좌 연구의 순위)"), ("_score_atr_risk_ohlc", "ATR 점수(운영 정의)"),
                       ("_score_atr_risk", "ATR 점수(종가만)"), ("atr_pct", "ATR%(운영)"), ("_score_fundamental", "펀더멘털 점수"),
                       ("_score_piotroski", "피오트로스키 점수"), ("_score_altman_z", "알트만 점수"), ("_score_gross_profit", "매출총이익 점수"),
                       ("_score_drawdown", "낙폭 점수")):
        for col, tname in targets:
            ics = []
            for k, g in c.groupby("k", sort=True):
                ics.append(WL.spearman_ic(g[sig].to_numpy(dtype=float), g[col].to_numpy(dtype=float)))
            b = A.boot_mean(np.array(ics))
            out.append({"market": mk, "table": "ic", "signal": sname, "target": tname, "value": b["mean"], "lo": b["lo"], "hi": b["hi"],
                        "n_cohorts": b["n"], "share_pos": float((np.array(ics)[np.isfinite(ics)] > 0).mean())})
    # 5분위(달마다 L 순위로, 5 = 점수가 가장 높은 쪽) · ATR% 3분위(3 = 변동성이 가장 큰 쪽)
    c["q_L"] = c.groupby("k")["L"].transform(lambda x: np.ceil(x.rank(pct=True) * 5).clip(1, 5))
    c["q_Ls"] = c.groupby("k")["L_study"].transform(lambda x: np.ceil(x.rank(pct=True) * 5).clip(1, 5))
    c["t_atr"] = c.groupby("k")["atr_pct"].transform(lambda x: np.ceil(x.rank(pct=True) * 3).clip(1, 3))
    c["grp_top"] = np.where(c["in_top"], "상위 15", "풀의 나머지")
    c["grp_top_s"] = np.where(c["in_top_s"], "상위 15", "풀의 나머지")
    for tab, col in (("L 5분위", "q_L"), ("L 5분위(연구의 순위)", "q_Ls"), ("ATR% 3분위", "t_atr"), ("상위 15 대 나머지", "grp_top"),
                     ("상위 15 대 나머지(연구의 순위)", "grp_top_s")):
        for v, g in c.groupby(col, sort=True):
            r = {"market": mk, "table": tab, "signal": str(v if isinstance(v, str) else int(v)), "n_pos": len(g), "n_cohorts": int(g["k"].nunique())}
            for nm, cc in (("stop_rate", "stopf"), ("ret_stop", "ret_2.5"), ("ret_nostop", "hold_ret"), ("r_mean", "r25"),
                           ("contrib", "contrib"), ("atr_pct", "atr_pct"), ("weight", "w25"), ("tr_ratio", "tr_fwd20_over_atr"),
                           ("winner", "winner")):
                b = A.cluster_mean(g.assign(_x=g[cc].astype(float)), "_x")
                r[nm], r[nm + "_lo"], r[nm + "_hi"] = b["mean"], b["lo"], b["hi"]
            r["trig_median"] = float(np.nanmedian(g["trig_f"])) if g["trig_f"].notna().any() else np.nan
            r["stop_loss_pct"] = float(g.loc[g["stop_2.5"].astype(bool), "ret_2.5"].mean())
            out.append(r)
    # 상위 15 − 풀의 나머지(달 군집)
    for flag, tab in (("in_top", "상위 15 − 나머지"), ("in_top_s", "상위 15 − 나머지(연구의 순위)")):
        for nm, cc in (("stop_rate", "stopf"), ("ret_stop", "ret_2.5"), ("ret_nostop", "hold_ret"), ("r_mean", "r25"), ("contrib", "contrib"),
                       ("contrib_nostop", "contrib_nostop"), ("tr_ratio", "tr_fwd20_over_atr"), ("atr_pct", "atr_pct"), ("weight", "w25"),
                       ("winner", "winner")):
            # 달마다 (상위 15 평균 − 나머지 평균)을 낸 뒤 달들의 평균 — §2의 코호트 평균과 같은 무게
            a = c[c[flag]].groupby("k")[cc].mean()
            b = c[~c[flag]].groupby("k")[cc].mean()
            dd = (a.astype(float) - b.astype(float)).dropna().sort_index()
            d = A.boot_mean(dd.to_numpy())
            out.append({"market": mk, "table": tab, "signal": nm, "value": d["mean"], "lo": d["lo"], "hi": d["hi"], "n_cohorts": d["n"],
                        "share_pos": float((dd > 0).mean())})
    return out


def reentry_stats(mk: str, st: str, df: pd.DataFrame, block: int, ret_col: str = "ret_2.5") -> list:
    out = []
    d = df.copy()
    ap = d["atr_pct_entry"] / 100.0
    d["r"] = d[ret_col] / (2.5 * ap)
    d["stopf"] = d["stop_2.5"].astype(float)
    d["cat"] = np.where(d["reentry60"], "재진입(60거래일 안)", "그 밖(첫 진입 포함)")
    comp = d[d["complete"]]
    for base, lab in ((comp, "창이 끝난 것"), (d, "전부(보유 중 포함)")):
        for cat, g in base.groupby("cat"):
            r = {"market": mk, "set": st, "base": lab, "cat": cat, "n_pos": len(g), "n_cohorts": int(g["k"].nunique()),
                 "ret_median": float(g[ret_col].median())}
            for nm, cc in (("stop_rate", "stopf"), ("ret_mean", ret_col), ("r_mean", "r")):
                b = A.cluster_mean(g, cc, block=block)
                r[nm], r[nm + "_lo"], r[nm + "_hi"] = b["mean"], b["lo"], b["hi"]
            out.append(r)
        ks = sorted(base["k"].unique())
        for nm, cc in (("stop_rate", "stopf"), ("ret_mean", ret_col), ("r_mean", "r")):
            a = base[base["reentry60"]].groupby("k")[cc].agg(["sum", "count"]).reindex(ks).fillna(0.0)
            b = base[~base["reentry60"]].groupby("k")[cc].agg(["sum", "count"]).reindex(ks).fillna(0.0)
            dd = A.boot_diff_ratio(a["sum"], a["count"], b["sum"], b["count"], block=block)
            out.append({"market": mk, "set": st, "base": lab, "cat": "차이(재진입 − 그 밖)", "stat": nm, "value": dd["mean"],
                        "lo": dd["lo"], "hi": dd["hi"], "n_cohorts": dd["n"]})
        eb = base[base["stopped_before"] & ~base["reentry60"]]
        if len(eb):
            out.append({"market": mk, "set": st, "base": lab, "cat": "60거래일보다 전에 손절된 적 있음", "n_pos": len(eb),
                        "n_cohorts": int(eb["k"].nunique()), "stop_rate": float(eb["stopf"].mean()), "ret_mean": float(eb[ret_col].mean()),
                        "ret_median": float(eb[ret_col].median()), "r_mean": float(eb["r"].mean())})
    return out


def main() -> int:
    long_rows, grid_rows, rs_rows, re_rows = [], [], [], []
    for mk in ("KR", "US"):
        pos = pd.read_parquet(A.ATTR / f"positions_{mk}.parquet")
        dec = pd.read_parquet(A.ATTR / f"dec_{mk}.parquet")
        # 집합: M·A = 주 줄(월말 · 운영 ATR 순위), M2·A2 = 둘째 줄(계좌 연구의 순위), P = 풀(순위와 무관), D = 12-29 분기말 상위 30
        sets = {"M": pos[pos["in_top"]].copy(), "M2": pos[pos["in_top_s"]].copy(), "P": pos[pos["in_pool"]].copy(), "D": dec.copy()}
        M_ = A.AMarket(mk, "me", "ohlc", load_ext=False)
        for st, flag, rank in (("A", "in_acct", "ohlc"), ("A2", "in_acct_s", "study")):
            M_.set_line("me", rank)
            tr = pd.DataFrame(M_.run_x(A.B0, M_.ranked(), detail=True)["trades"])
            acct = pos[pos[flag]].merge(tr[["k", "ticker", "kind", "t2", "weight1", "weight2", "ret", "pnl", "fee", "E_signal",
                                            "r_mult", "entry_date", "exit_date"]].rename(columns={"ret": "ret_acct"}),
                                        on=["k", "ticker"], how="left")
            if len(acct) != len(tr):
                raise SystemExit(f"[{mk}] 계좌 거래({len(tr)})와 포지션 표({len(acct)})가 맞지 않는다 — attr_positions.py 를 다시 돌린다")
            acct["complete"] = acct["kind"] != "open"          # 계좌 거래는 "끝난 것"이 기준
            sets[st] = acct
        del M_
        for st, df in sets.items():
            block = 4 if st == "D" else A.BOOT_BLOCK
            o, g = forensics(mk, st, df, block)
            long_rows += o
            grid_rows += g
        rs_rows += rank_stop(mk, sets["P"])
        # 재진입
        for st in ("M", "M2", "D", "A", "A2"):
            df = flag_reentry(sets[st])
            re_rows += reentry_stats(mk, st, df, 4 if st == "D" else A.BOOT_BLOCK, "ret_acct" if st in ("A", "A2") else "ret_2.5")
            if st in ("A", "A2"):
                rk, lc = ("rank", "L") if st == "A" else ("rank_s", "L_study")
                cols = ["k", "date", "ticker", rk, lc, "atr_pct", "entry_date", "exit_date", "kind", "t2", "entry", "weight1", "weight2",
                        "ret_acct", "pnl", "fee", "r_mult", "trig_2.5", "hold_ret", "reentry60", "stopped_before", "gap_since_stop",
                        "winner", "max_close_ret", "mae_all_atr"]
                out = df.sort_values(["k", rk])[cols].rename(columns={rk: "rank", lc: "L"}).copy()
                out["date"] = pd.to_datetime(out["date"]).dt.strftime("%Y-%m-%d")
                out.round(5).to_csv(A.EXP / (f"attr_trades_{mk}.csv" if st == "A" else f"attr_trades_{mk}_study.csv"), index=False)
        print(f"[{mk}] 손절 검시 끝", flush=True)
    pd.DataFrame(long_rows).round(5).to_csv(A.EXP / "attr_stops_long.csv", index=False)
    pd.DataFrame(grid_rows).round(5).to_csv(A.EXP / "attr_stop_grid.csv", index=False)
    pd.DataFrame(rs_rows).round(5).to_csv(A.EXP / "attr_rank_stop.csv", index=False)
    pd.DataFrame(re_rows).round(5).to_csv(A.EXP / "attr_reentry.csv", index=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
