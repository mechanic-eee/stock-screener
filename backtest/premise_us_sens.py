#!/usr/bin/env python3
"""premise_us_sens.py — 전제 검증(미국): 미리 정한 민감도 S1·S4와 생존 편향의 크기 어림(사전 등록 §5). 네트워크 없음.

  python backtest/premise_us_sens.py --data <큰 자료 폴더> [--what s1 s4 attrition haircut] [--seeds 1000]

  s1        기존 정의의 하락률(dd_old: 2016-06 이후의 봉만)로 나눈 모집단에서 Q1(b) G1 의 NC − U50 (네 줄, --seeds 개).
  s4        이력이 잘린 행(hist5_trunc)을 뺀 Q1(b) G2 의 NC − U50 (월말 줄, 200개).
  attrition 자료 안에서 보이는 소멸률: 시세 파일이 끝난 2026-06-26 바로 앞 신호일(월말 줄 2026-05-31)의 패널 종목 가운데
            2026-12-21 전에 원천에서 사라진 종목의 비율을 모집단별로. 사라진 종목의 마지막 종가까지의 수익도 적는다.
  haircut   봉이 달력 끝보다 먼저 끝나는 종목의 마지막 종가에 0.5를 곱한 뒤 G1 의 무작위 계좌(U50·NC, 네 줄, 200개)를 다시 돌린다.

출력: exports/premise_us_sens.csv (s1·s4·haircut) · premise_us_attrition.csv
"""
from __future__ import annotations

import argparse
import time

import numpy as np
import pandas as pd

import premise_us_lib as PL
from premise_us_q1 import merge_out


def d_row(M, ra: dict, rb: dict, base: dict) -> dict:
    sa, sb = PL.acct_summary(M, ra), PL.acct_summary(M, rb)
    c = PL.acct_contrast(M, ra, rb, sa, sb, mdd_seeds=0)
    return {**base, "a_ann": sa["ann_mean"], "b_ann": sb["ann_mean"], **c}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=None)
    ap.add_argument("--what", nargs="+", default=["s1", "s4", "attrition", "haircut"])
    ap.add_argument("--seeds", type=int, default=1000)
    args = ap.parse_args()
    data = PL.data_dir(args.data)
    t0 = time.time()
    if "attrition" in args.what:
        f = PL.load_feat(data, "me", with_tgt=False)
        T = pd.Timestamp("2026-05-31")
        g = f[f["date"] == T].copy()
        bars = pd.read_parquet(data / "us_panel" / "bars.parquet", columns=["ticker", "date", "close"])
        last = bars.groupby("ticker", observed=True).agg(last_bar=("date", "max"), last_close=("close", "last"))
        last.index = last.index.astype(str)
        cal, _ = PL.calendar()
        guard = pd.Timestamp(cal[-1]) - pd.Timedelta(days=5)
        g["last_bar"] = g["ticker"].map(last["last_bar"])
        g["last_close"] = g["ticker"].map(last["last_close"])
        g["gone"] = g["last_bar"] < guard
        g["ret_to_last"] = g["last_close"] / g["close_T"] - 1.0
        uni = PL.load_universe(data).set_index("ticker")
        g["listed_now"] = g["ticker"].map(uni["listed_now"]).astype(bool)
        rows = []
        for setname, m in (("panel", np.ones(len(g), dtype=bool)), ("G1", g["gate"].to_numpy()), ("G2", g["gate_f"].to_numpy())):
            for u in PL.UNIVERSES:
                x = g[m & PL.universe_mask(g["dd"].to_numpy(), u)]
                v = x[x["gone"]]
                rows.append({"signal_date": "2026-05-31", "set": setname, "universe": u, "n": int(len(x)), "gone_by_2026-12-21": int(len(v)),
                             "gone_share_6m": float(len(v) / len(x)) if len(x) else np.nan,
                             "gone_share_annualised": float(1 - (1 - len(v) / len(x)) ** (365.0 / 204.0)) if len(x) else np.nan,
                             "gone_ret_mean": float(v["ret_to_last"].mean()) if len(v) else np.nan,
                             "gone_ret_median": float(v["ret_to_last"].median()) if len(v) else np.nan,
                             "gone_share_with_gain": float((v["ret_to_last"] > 0).mean()) if len(v) else np.nan,
                             "gone_share_loss_over_30pct": float((v["ret_to_last"] < -0.30).mean()) if len(v) else np.nan,
                             "not_listed_2027-01-02": int((~x["listed_now"]).sum()), "not_listed_share": float((~x["listed_now"]).mean()) if len(x) else np.nan})
        pd.DataFrame(rows).to_csv(PL.EXP / "premise_us_attrition.csv", index=False)
        print(pd.DataFrame(rows).round(4).to_string(index=False), flush=True)
        del bars
    if not ({"s1", "s4", "haircut"} & set(args.what)):
        return 0
    allb, series = PL.load_series(data)
    del allb
    M = PL.make_market(series)
    out = []
    if "s1" in args.what:
        for line in PL.LINES:
            f = PL.load_feat(data, line)
            M.set_line(line)
            M._paths = PL.BoundedDict(150_000)
            ddo, g = f["dd_old"].to_numpy(), f["gate"].to_numpy()
            r = {u: PL.run_accounts(M, PL.pools_by_date(f, PL.universe_mask(ddo, u) & g, len(M.dates)), args.seeds) for u in ("U50", "NC")}
            sizes = {u: float((PL.universe_mask(ddo, u) & g).sum() / len(M.dates)) for u in ("U50", "NC")}
            small = int(sum(1 for k, n in f[PL.universe_mask(ddo, "U50") & g].groupby("k").size().reindex(range(len(M.dates)), fill_value=0).items() if n < PL.SMALL_POOL))
            out.append(d_row(M, r["NC"], r["U50"], {"test": "S1_dd_old_universes", "line": line, "gate": "G1", "a": "NC", "b": "U50", "seeds": args.seeds,
                                                    "pool_a": sizes["NC"], "pool_b": sizes["U50"], "small_pool_dates_b": small}))
            print(f"  S1 {line}: D {out[-1]['d'] * 100:+.2f}%p (앞 {out[-1]['d_front'] * 100:+.2f} / 뒤 {out[-1]['d_back'] * 100:+.2f}) · {time.time() - t0:.0f}s", flush=True)
    if "s4" in args.what:
        f = PL.load_feat(data, "me")
        M.set_line("me")
        M._paths = PL.BoundedDict(150_000)
        dd, g = f["dd"].to_numpy(), f["gate_f"].to_numpy() & ~f["hist5_trunc"].to_numpy()
        r = {u: PL.run_accounts(M, PL.pools_by_date(f, PL.universe_mask(dd, u) & g, len(M.dates)), 200) for u in ("U50", "NC")}
        out.append(d_row(M, r["NC"], r["U50"], {"test": "S4_without_truncated_history_rows", "line": "me", "gate": "G2", "a": "NC", "b": "U50", "seeds": 200,
                                                "rows_dropped": int((f["gate_f"] & f["hist5_trunc"]).sum())}))
        print(f"  S4 me: D {out[-1]['d'] * 100:+.2f}%p · {time.time() - t0:.0f}s", flush=True)
    if "haircut" in args.what:
        ser2 = dict(series)
        n_cut = 0
        for t, s in series.items():
            if s.dates[-1] < M.end_guard:
                c2 = s.close.copy()
                c2[-1] *= 0.5
                ser2[t] = PL.USeries.__new__(PL.USeries)
                for a in ("ticker", "dates", "open", "high", "low", "volume", "closeonly", "atr14"):
                    setattr(ser2[t], a, getattr(s, a))
                ser2[t].close = c2
                n_cut += 1
        M2 = PL.make_market(ser2)
        for line in PL.LINES:
            f = PL.load_feat(data, line)
            dd, g = f["dd"].to_numpy(), f["gate"].to_numpy()
            res = {}
            for nm, MM in (("base", M), ("cut", M2)):
                MM.set_line(line)
                MM._paths = PL.BoundedDict(150_000)
                for u in ("U50", "NC"):
                    res[(nm, u)] = PL.run_accounts(MM, PL.pools_by_date(f, PL.universe_mask(dd, u) & g, len(MM.dates)), 200)
            b = d_row(M, res[("base", "NC")], res[("base", "U50")], {"test": "haircut_base_same_seeds", "line": line, "gate": "G1", "a": "NC", "b": "U50", "seeds": 200})
            c = d_row(M2, res[("cut", "NC")], res[("cut", "U50")], {"test": "haircut_last_close_x0.5", "line": line, "gate": "G1", "a": "NC", "b": "U50", "seeds": 200,
                                                                    "tickers_cut": n_cut})
            out += [b, c]
            print(f"  haircut {line}: D {b['d'] * 100:+.2f} → {c['d'] * 100:+.2f}%p · U50 {b['b_ann'] * 100:+.2f} → {c['b_ann'] * 100:+.2f}% · "
                  f"NC {b['a_ann'] * 100:+.2f} → {c['a_ann'] * 100:+.2f}% · {time.time() - t0:.0f}s", flush=True)
    merge_out(PL.EXP / "premise_us_sens.csv", pd.DataFrame(out), ["test"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
