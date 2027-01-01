#!/usr/bin/env python3
"""struct_verify.py — 매매 구조 검증(2027-01-01)의 시뮬레이터 대조. 설계의 성적은 내지 않는다(대조 결과만).

  python backtest/struct_verify.py                 # KR + US, 약 3분
  python backtest/struct_verify.py --markets KR --seeds 50

확인하는 것
  1. 재현: 운영 설정(B0)으로 돌린 이 엔진의 자산 곡선·거래가 앞 실험(tmsim_core.Market.run)과 같은가.
     - 같은 프로세스 안에서 두 엔진을 돌려 자산 곡선의 최대 차이(0 이어야 한다).
     - 커밋돼 있는 표(exports/tmsim_equity_*.csv, tmsim_trades_*.csv)와도 같은가.
     - 앞 실험의 변형 8개 전부, 순위 계좌와 무작위 시드 N개에서.
  2. 새 출구 규칙의 경로: 배열 연산으로 찾은 발동·부분 매도·손절가 경로가, 봉마다 운영 규칙 함수
     (rules.evaluate, rules.trailed_stop)를 부른 느린 재생과 같은가. 순위 상위 후보 전부 + 무작위 풀에서 뽑은 후보.
  3. 현금 자산: 주식을 하나도 사지 않는 계좌가 지수 보유(비용 한 번) / 연 3% 복리와 같은가.
  4. 줄(진입일 × 순위의 ATR 정의): 이 엔진이 12줄에서 낸 앞 실험 변형 8개의 순위 계좌(연 수익·최대 낙폭·포지션 수)가
     독립 검증의 두 번째 구현이 낸 표(exports/struct_audit_ref_variants.csv)와 같은가. 입력 사본의 해시도 적는다.
출력: exports/struct_checks.json
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

import tmsim_core as C  # noqa: E402
import struct_core as S  # noqa: E402
import struct_designs as SD  # noqa: E402

EXP = S.EXP


def reproduce(M: S.SMarket, n_seeds: int) -> dict:
    mk = M.mk
    out = {}
    # (가) 커밋된 표와 대조 — B0
    res = M.run(SD.B0, M.ranked_picks(), detail=True)
    eq_csv = pd.read_csv(EXP / f"tmsim_equity_{mk}.csv")
    out["b0_vs_committed_equity_maxdiff"] = float(np.abs(np.round(res["equity"], 5) - eq_csv["B0"].to_numpy()).max())
    out["b0_equity_len"] = [int(len(res["equity"])), int(len(eq_csv))]
    tr_csv = pd.read_csv(EXP / f"tmsim_trades_{mk}.csv", dtype={"ticker": str})
    cols = ["signal", "ticker", "entry_date", "exit_date", "kind", "entry", "exit", "t2", "weight1", "weight2", "ret"]
    tr = pd.DataFrame(res["trades"])[cols].round(5)
    same = len(tr) == len(tr_csv)
    if same:
        for c in cols:
            a, b = tr[c].to_numpy(), tr_csv[c].to_numpy()
            if a.dtype.kind in "fc":
                same = same and bool(np.allclose(a.astype(float), b.astype(float), rtol=0, atol=1.1e-5))
            else:
                same = same and bool((a.astype(str) == b.astype(str)).all())
    out["b0_trades_n"] = [int(len(tr)), int(len(tr_csv))]
    out["b0_trades_identical_to_committed"] = bool(same)
    out["b0_final_equity"] = float(res["equity"][-1])
    out["b0_identity_gap"] = float(abs(res["identity_gap"]))
    # (나) 같은 프로세스에서 앞 엔진과 대조 — 변형 8개, 순위 + 무작위
    worst = {}
    picks_new = [M.random_picks(s) for s in range(n_seeds)]
    for cfg in C.VARIANTS:
        ds = SD.TMSIM_EQUIV[cfg.name]
        a = C.Market.run(M, cfg, M.ranked(), detail=True)
        b = M.run(ds, M.ranked_picks(), detail=True)
        d = float(np.abs(a["equity"] - b["equity"]).max())
        kinds_same = a["kinds"] == b["kinds"] and a["n_pos"] == b["n_pos"]
        dr = 0.0
        for s in range(n_seeds):
            ea = C.Market.run(M, cfg, M.random(s))["equity"]
            eb = M.run(ds, picks_new[s])["equity"]
            dr = max(dr, float(np.abs(ea - eb).max()))
        worst[cfg.name] = {"ranked_equity_maxdiff": d, "ranked_counts_same": bool(kinds_same), "random_equity_maxdiff": dr}
    out["vs_tmsim_engine"] = worst
    out["random_seeds_compared"] = n_seeds
    return out


def paths(M: S.SMarket, n_pool: int) -> dict:
    rng = np.random.default_rng(20270101)
    allc = [(k, c) for k, pool in enumerate(M.pool) for c in pool]
    idx = rng.choice(len(allc), size=min(n_pool, len(allc)), replace=False)
    sample = [allc[i] for i in idx]
    out = {}
    for name, xs in SD.POSITION_SPECS.items():
        a = M.verify_gpaths(xs)
        b = M.verify_gpaths(xs, sample)
        out[name] = {"top_compared": a["compared"], "top_mismatch": a["mismatch"], "pool_compared": b["compared"],
                     "pool_mismatch": b["mismatch"], "first_bad": a["first_bad"] or b["first_bad"]}
    return out


def sleeves(M: S.SMarket) -> dict:
    empty = [[] for _ in M.top]
    d0 = M.cp[0]
    idx = M.bench_tr[d0:] / M.bench_tr[d0]
    a = M.run(S.Design("x", cash="index"), empty)["equity"]
    b = M.run(S.Design("x", cash="r3"), empty)["equity"]
    days = (M.cal[d0:] - M.cal[d0]) / np.timedelta64(1, "D")
    c = M.run(S.Design("x", cash="zero"), empty)["equity"]
    # 지수가 200일 평균 이상일 때만 지수에: 날마다 손으로 굴린 값과 대조
    e = M.run(S.Design("x", cash="index_ma"), empty)["equity"]
    on, v, exp = M.regime.astype(bool), 1.0, [1.0]
    if on[d0]:
        v *= 1 - S.SLEEVE_COST
    for d in range(d0 + 1, M.nd):
        if on[d - 1]:
            v *= M.bench_tr[d] / M.bench_tr[d - 1]
        if on[d] != on[d - 1]:
            v *= 1 - S.SLEEVE_COST
        exp.append(v)
    return {"index_ma_sleeve_vs_hand_rolled_maxdiff": float(np.abs(e - np.array(exp)).max()),
            "index_ma_switches": int((on[d0 + 1:] != on[d0:-1]).sum()),
            "index_sleeve_vs_index_times_1_minus_cost_maxdiff": float(np.abs(a[1:] - idx[1:] * (1 - S.SLEEVE_COST)).max()),
            "r3_sleeve_vs_compound_maxdiff": float(np.abs(b - 1.03 ** (days / 365.25)).max()),
            "zero_cash_flat": bool(np.all(c == 1.0))}


def lines(M: S.SMarket) -> dict:
    """12줄 × 앞 실험 변형 8개: 독립 검증의 표와 대조(연 수익·최대 낙폭은 소수 다섯 자리, 포지션 수는 정확히)."""
    ref = pd.read_csv(EXP / "struct_audit_ref_variants.csv")
    ref = ref[ref["market"] == M.mk]
    ent = {"me": "month_end", "d08": "day08", "d15": "day15", "d22": "day22"}
    rk = {"study": "closeonly", "ohlc": "ohlc"}
    out, worst_c, worst_m, bad_n, n = {}, 0.0, 0.0, 0, 0
    for line in S.LINES[M.mk]:
        M.set_line(line)
        day, atr = line.split("_")
        dates = M.cal[M.cp[0]:]
        b0 = None
        for name, ds in SD.TMSIM_EQUIV.items():
            r = M.run(ds, M.ranked_picks())
            lv = C.level_metrics(r["equity"], dates)
            q = ref[(ref["entry"] == ent[day]) & (ref["ranking_atr"] == rk[atr]) & (ref["variant"] == name)].iloc[0]
            worst_c = max(worst_c, abs(lv["cagr"] - q["cagr"]))
            worst_m = max(worst_m, abs(lv["mdd"] - q["mdd"]))
            bad_n += int(r["n_pos"] != int(q["n_pos"]))
            n += 1
            if name == "B0":
                b0 = {"cagr": round(lv["cagr"], 5), "mdd": round(lv["mdd"], 5), "n_pos": r["n_pos"], "start": str(pd.Timestamp(dates[0]).date()),
                      "n_signals": len(M.cp), "small_pool_months": len(M.small_pool_months()), "sessions_per_year": round(M.spy, 2),
                      "atr_ratio_median": None if atr == "study" else round(M.atr_ratio_median, 3)}
        out[line] = b0
    M.set_line("me_study")
    return {"compared": n, "cagr_maxdiff": worst_c, "mdd_maxdiff": worst_m, "n_pos_mismatch": bad_n, "b0_by_line": out}


def inputs() -> dict:
    import hashlib

    return {f.name: hashlib.sha256(f.read_bytes()).hexdigest() for f in sorted(S.IN.glob("*.parquet"))}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--markets", nargs="+", default=["KR", "US"])
    ap.add_argument("--seeds", type=int, default=200)
    ap.add_argument("--pool", type=int, default=3000)
    ap.add_argument("--only-lines", action="store_true", help="줄 대조만(결과는 struct_checks.json 에 쓰지 않는다)")
    args = ap.parse_args()
    checks = {}
    for mk in args.markets:
        t0 = time.time()
        M = S.SMarket(mk)
        if args.only_lines:
            x = lines(M)
            print(f"[{mk}] 줄 대조: {x['compared']}개 계좌 · 연 수익 최대 차이 {x['cagr_maxdiff']:.1e} · 낙폭 최대 차이 {x['mdd_maxdiff']:.1e} · "
                  f"포지션 수 불일치 {x['n_pos_mismatch']} · {time.time() - t0:.0f}s", flush=True)
            for ln, b in x["b0_by_line"].items():
                print(f"      {ln:10s} {b}", flush=True)
            continue
        r = {"reproduce": reproduce(M, args.seeds)}
        print(f"[{mk}] 재현 {time.time() - t0:.0f}s: B0 끝 자산 {r['reproduce']['b0_final_equity']:.6f} · 커밋된 곡선과 최대 차이 "
              f"{r['reproduce']['b0_vs_committed_equity_maxdiff']:.1e} · 거래 {r['reproduce']['b0_trades_n']} 일치 "
              f"{r['reproduce']['b0_trades_identical_to_committed']}", flush=True)
        for v, x in r["reproduce"]["vs_tmsim_engine"].items():
            print(f"    {v:10s} 순위 곡선 차이 {x['ranked_equity_maxdiff']:.1e} · 건수 같음 {x['ranked_counts_same']} · 무작위 {args.seeds}개 차이 "
                  f"{x['random_equity_maxdiff']:.1e}", flush=True)
        r["paths"] = paths(M, args.pool)
        for v, x in r["paths"].items():
            print(f"    경로 {v:8s} 상위 {x['top_compared']}개 불일치 {x['top_mismatch']} · 풀 {x['pool_compared']}개 불일치 {x['pool_mismatch']}"
                  + (f" · 첫 불일치 {x['first_bad']}" if x["first_bad"] else ""), flush=True)
        r["sleeves"] = sleeves(M)
        print(f"    현금 자산: {r['sleeves']} · {time.time() - t0:.0f}s", flush=True)
        r["lines"] = lines(M)
        x = r["lines"]
        print(f"    줄 대조: {x['compared']}개 계좌 · 연 수익 최대 차이 {x['cagr_maxdiff']:.1e} · 낙폭 최대 차이 {x['mdd_maxdiff']:.1e} · "
              f"포지션 수 불일치 {x['n_pos_mismatch']} · {time.time() - t0:.0f}s", flush=True)
        for ln, b in x["b0_by_line"].items():
            print(f"      {ln:10s} B0 연 {b['cagr'] * 100:+.1f}% · 낙폭 {-b['mdd'] * 100:.1f}% · 포지션 {b['n_pos']} · 작은 풀 {b['small_pool_months']}달", flush=True)
        checks[mk] = r
    if args.only_lines:
        return 0
    checks["inputs_sha256"] = inputs()
    (EXP / "struct_checks.json").write_text(json.dumps(checks, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
