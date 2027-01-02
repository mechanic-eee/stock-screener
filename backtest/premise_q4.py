#!/usr/bin/env python3
"""premise_q4.py — 전제 검증(한국 1부) Q4: 모집단별 손절. 사전 등록 §5.

  python backtest/premise_q4.py --data <큰 자료 폴더>

풀(게이트 통과)의 모든 (신호일, 종목)을 하나씩 운영 출구로 재생한 값(premise_targets.py)에서, 250거래일 창이 끝난 신호일만.
신호일마다 평균 → (네 줄을 합칠 때는 같은 달의 신호일을 평균해) 달 단위 시계열 → 평균과 12개월 블록 범위.

출력: exports/premise_q4_stops.csv (모집단 × 구간 × 줄[합침 포함] × 통계) · premise_q4_contrasts.csv (모집단 − U50)
      exports/premise_q4_rdist.csv (포지션을 모은 R의 분포)
"""
from __future__ import annotations

import argparse

import numpy as np
import pandas as pd

import premise_lib as PL
from premise_lib import AL

US = list(PL.UNIVERSES)
# 이름: (열, 어떤 행에서 평균하나)  all = 풀 전체, stopped = 손절된 것만
STATS = {
    "stop250": ("p_stop_2.5", "all"), "rw_stop": ("p_rw_stop", "all"), "op_R": ("op_R", "all"), "hold_R": ("hold_R", "all"),
    "ret_stop": ("p_ret_2.5", "all"), "ret_hold": ("p_hold_ret", "all"), "winner": ("p_winner", "all"), "atr_pct": ("atr_pct", "all"),
    "loss_R": ("p_loss_r", "stopped"), "post20_xs": ("x20", "stopped"), "post60_xs": ("x60", "stopped"), "post120_xs": ("x120", "stopped"),
    "post250_xs": ("x250", "stopped"), "post250": ("p_post_250", "stopped"), "back_entry": ("p_back_e_cl", "stopped"),
    "rw_back_entry": ("p_rw_e", "stopped"), "back_minus_rw": ("bk_rw", "stopped"), "stop_minus_rw": ("st_rw", "all"),
    "R_cost_of_stop": ("dR", "all"),
}


def date_level(f: pd.DataFrame, line: str) -> pd.DataFrame:
    dd = f["dd"].to_numpy()
    rows = []
    for u in US:
        g = f[PL.universe_mask(dd, u)]
        for (k, T), x in g.groupby(["k", "date"]):
            r = {"line": line, "date": T, "universe": u, "n": len(x)}
            st = x[x["p_stop_2.5"] == 1.0]
            r["n_stopped"] = len(st)
            for nm, (col, who) in STATS.items():
                src = x if who == "all" else st
                v = src[col].to_numpy(dtype=float)
                v = v[np.isfinite(v)]
                r[nm] = float(v.mean()) if len(v) else np.nan
            rows.append(r)
    return pd.DataFrame(rows)


def summarize(dl: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    dl = dl.copy()
    dl["month"] = PL.month_key(dl["date"])
    dl["front"] = dl["date"] <= pd.Timestamp("2024-12-31")
    srows, crows = [], []
    for line in ["all"] + list(PL.LINES):
        x = dl if line == "all" else dl[dl["line"] == line]
        for per, m in (("전체", np.ones(len(x), dtype=bool)), ("앞", x["front"].to_numpy()), ("뒤", ~x["front"].to_numpy())):
            y = x[m]
            key = "month" if line == "all" else "date"
            piv = {nm: y.pivot_table(index=key, columns="universe", values=nm, aggfunc="mean").sort_index() for nm in STATS}
            npos = y.groupby("universe")["n"].sum()
            for nm in STATS:
                for u in US:
                    if u not in piv[nm]:
                        continue
                    v = piv[nm][u].to_numpy(dtype=float)
                    srows.append({"line": line, "period": per, "universe": u, "stat": nm, **AL.boot_mean(v), "positions": int(npos.get(u, 0))})
                    if u != "U50" and "U50" in piv[nm]:
                        d = (piv[nm][u] - piv[nm]["U50"]).to_numpy(dtype=float)
                        ok = np.isfinite(d)
                        crows.append({"line": line, "period": per, "a": u, "b": "U50", "stat": nm, **AL.boot_mean(d),
                                      "share_pos": float((d[ok] > 0).mean()) if ok.any() else np.nan})
    return pd.DataFrame(srows), pd.DataFrame(crows)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=None)
    args = ap.parse_args()
    data = PL.data_dir(args.data)
    dls, pooled = [], []
    for line in PL.LINES:
        f = PL.load_feat(data, line, with_fund=False, with_tgt=True)
        f = f[f["gate"] & (f["p_complete"] == 1.0)].copy()
        for h in (20, 60, 120, 250):
            f[f"x{h}"] = f[f"p_post_{h}"] - f[f"p_post_idx_{h}"]
        f["bk_rw"] = f["p_back_e_cl"] - f["p_rw_e"]
        f["st_rw"] = f["p_stop_2.5"] - f["p_rw_stop"]
        f["dR"] = f["hold_R"] - f["op_R"]
        dls.append(date_level(f, line))
        f["line"] = line
        pooled.append(f[["line", "date", "ticker", "dd", "op_R", "hold_R", "p_stop_2.5", "front"]])
        print(f"  [{line}] 창이 끝난 풀 포지션 {len(f)} · 신호일 {f['date'].nunique()}", flush=True)
    dl = pd.concat(dls, ignore_index=True)
    s, c = summarize(dl)
    s.round(6).to_csv(PL.EXP / "premise_q4_stops.csv", index=False)
    c.round(6).to_csv(PL.EXP / "premise_q4_contrasts.csv", index=False)
    P = pd.concat(pooled, ignore_index=True)
    rows = []
    for u in US:
        for per, m in (("전체", np.ones(len(P), dtype=bool)), ("앞", P["front"].to_numpy()), ("뒤", ~P["front"].to_numpy())):
            x = P[PL.universe_mask(P["dd"].to_numpy(), u) & m]
            for col in ("op_R", "hold_R"):
                v = x[col].to_numpy(dtype=float)
                v = v[np.isfinite(v)]
                if not len(v):
                    continue
                top = np.sort(v)[::-1][:max(1, len(v) // 10)]
                rows.append({"universe": u, "period": per, "kind": col, "n": len(v), "mean": float(v.mean()), "median": float(np.median(v)),
                             "sd": float(v.std(ddof=1)), "share_pos": float((v > 0).mean()), "p05": float(np.quantile(v, 0.05)),
                             "p95": float(np.quantile(v, 0.95)), "top10_mean": float(top.mean()),
                             "rest90_mean": float(np.sort(v)[::-1][len(top):].mean()) if len(v) > len(top) else np.nan})
    pd.DataFrame(rows).round(5).to_csv(PL.EXP / "premise_q4_rdist.csv", index=False)
    pd.set_option("display.width", 250)
    show = s[(s["line"] == "all") & s["stat"].isin(["stop250", "rw_stop", "op_R", "hold_R", "loss_R", "back_minus_rw", "post250_xs"])]
    print(show.pivot_table(index=["period", "universe"], columns="stat", values="mean").round(3).to_string())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
