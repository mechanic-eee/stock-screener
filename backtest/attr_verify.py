#!/usr/bin/env python3
"""attr_verify.py — 수익 분해 도구가 계좌 연구의 시뮬레이터와 같은 답을 내는지 대조한다(중간 계좌를 믿기 전에).

  ① 스위치 달린 계좌(AMarket.run_x)가 운영값에서 Market.run 과 **완전히 같은** 일별 자산·거래를 내는가 — 변형 8개 전부
  ② 저장된 exports/tmsim_equity_*.csv · tmsim_trades_*.csv(B0)와 같은가
  ③ 무작위 시드에서도 같은가
  ④ 묶음 계좌: 묶음 하나의 끝 값 = 포지션 수익의 단순 평균, 투자 비중 회계
  ⑤ position_stats(포지션 통계)가 Market.path 와 같은 체결을 내는가
  ⑥ 보조 OHLC: 신호 봉 종가 = 패널의 close_T
  ⑦ 스위치가 바뀐 계좌의 회계 항등식(끝 자산 = 1 + 손익 − 비용 + 현금 이자), 현금이 음수가 된 적 없음

  python backtest/attr_verify.py            # exports/attr_verify.json
"""
from __future__ import annotations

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

import attr_lib as A  # noqa: E402
import tmsim_core as C  # noqa: E402

EXP = A.EXP


def to_x(cfg: C.Cfg) -> A.XCfg:
    return A.XCfg(cfg.name, regime=cfg.regime, heat=cfg.heat, max_pos=cfg.max_pos, risk=cfg.risk, max_w=cfg.max_w,
                  stop_k=C.STOP_K if cfg.stop else None, quarterly=cfg.quarterly)


def same_trades(a: list[dict], b: list[dict]) -> int:
    if len(a) != len(b):
        return abs(len(a) - len(b)) + 1
    bad = 0
    for x, y in zip(a, b):
        for key in ("signal", "ticker", "entry_date", "exit_date", "kind", "t2"):
            if x[key] != y[key]:
                bad += 1
                break
        else:
            if any(abs(x[key] - y[key]) > 1e-12 for key in ("entry", "exit", "weight1", "weight2", "ret")):
                bad += 1
    return bad


def verify(mk: str) -> dict:
    t0 = time.time()
    M = A.AMarket(mk)
    out: dict = {"load_s": round(time.time() - t0, 1)}
    d0 = M.cp[0]
    dates = M.cal[d0:]
    # ① 변형 8개
    v = {}
    for cfg in C.VARIANTS:
        a = M.run(cfg, M.ranked(), detail=True)
        b = M.run_x(to_x(cfg), M.ranked(), detail=True)
        v[cfg.name] = {"equity_maxdiff": float(np.abs(a["equity"] - b["equity"]).max()),
                       "equity_identical": bool(np.array_equal(a["equity"], b["equity"])),
                       "n_pos": [a["n_pos"], b["n_pos"]], "trade_mismatch": same_trades(a["trades"], b["trades"]),
                       "trace_same": bool([(t["date"], t["bought"], t["why"]) for t in a["trace"]]
                                          == [(t["date"], t["bought"], t["why"]) for t in b["trace"]])}
    out["variants"] = v
    # ② 저장된 CSV
    b0 = M.run_x(A.B0, M.ranked(), detail=True)
    eqf = pd.read_csv(EXP / f"tmsim_equity_{mk}.csv")
    trf = pd.read_csv(EXP / f"tmsim_trades_{mk}.csv", dtype={"ticker": str})
    tr = pd.DataFrame(b0["trades"])
    out["stored"] = {
        "equity_rows": [int(len(eqf)), int(len(b0["equity"]))],
        "equity_maxdiff_vs_csv": float(np.abs(eqf["B0"].to_numpy() - b0["equity"]).max()),
        "invested_maxdiff_vs_csv": float(np.abs(eqf["B0_invested"].to_numpy() - b0["invested"]).max()),
        "dates_same": bool((eqf["date"].to_numpy() == pd.DatetimeIndex(dates).strftime("%Y-%m-%d").to_numpy()).all()),
        "trades_rows": [int(len(trf)), int(len(tr))],
        "trades_key_same": bool((trf["signal"].to_numpy() == tr["signal"].to_numpy()).all()
                                and (trf["ticker"].str.zfill(6 if mk == "KR" else 0).to_numpy()
                                     == tr["ticker"].to_numpy()).all()
                                and (trf["kind"].to_numpy() == tr["kind"].to_numpy()).all()),
        "trades_ret_maxdiff": float(np.abs(trf["ret"].to_numpy() - tr["ret"].to_numpy()).max()),
    }
    # ③ 무작위 시드
    rmax, rbad = 0.0, 0
    for seed in (0, 1, 2, 7, 123):
        pk = M.random(seed)
        for cfg in C.VARIANTS:
            a = M.run(cfg, pk, detail=True)
            b = M.run_x(to_x(cfg), pk, detail=True)
            rmax = max(rmax, float(np.abs(a["equity"] - b["equity"]).max()))
            rbad += same_trades(a["trades"], b["trades"])
    out["random"] = {"seeds": 5, "variants": len(C.VARIANTS), "equity_maxdiff": rmax, "trade_mismatch": rbad}
    # ④ 묶음 계좌
    k0 = next(k for k in range(len(M.top)) if len(M.top[k]) >= 5 and M.cp[k] + C.HOLD <= M.nd - 1)
    lists = [[] for _ in M.top]
    lists[k0] = M.top[k0]
    sl = M.sleeves(lists, None)
    rets = [M.path(c, k0, False).exit_px / M.path(c, k0, False).entry - 1.0 for c in M.top[k0]]
    end = M.cp[k0] + C.HOLD - d0
    sl2 = M.sleeves(lists, C.STOP_K)
    rets2 = [M.path(c, k0, True).exit_px / M.path(c, k0, True).entry - 1.0 for c in M.top[k0]]
    full = M.sleeves(M.top, None)
    out["sleeves"] = {"one_sleeve_end_minus_mean_ret": float(sl["equity"][end] - 1.0 - np.mean(rets)),
                      "one_sleeve_stop_end_minus_mean_ret": float(sl2["equity"][end] - 1.0 - np.mean(rets2)),
                      "flat_after_end": float(np.abs(sl["equity"][end:] - sl["equity"][end]).max()),
                      "invested_before_birth": float(sl["invested"][:max(M.cp[k0] - d0, 1)].max()) if M.cp[k0] > d0 else 0.0,
                      "top15_nostop_invested_mean": float(full["invested"].mean()),
                      "top15_nostop_invested_min_after_day5": float(full["invested"][5:].min())}
    # ⑤ position_stats 대 Market.path
    n = bad = 0
    for k, top in enumerate(M.top):
        for c in top:
            st = A.position_stats(M.series[c.ticker], c.ei, c.atr, M.cp[k], M.cal, M.bench, M.end_guard)
            p, h = M.path(c, k, True), M.path(c, k, False)
            ok = (st["stop_2.5"] == (p.kind == "stop")) and abs(st["ret_2.5"] - (p.exit_px / p.entry - 1.0)) < 1e-12 \
                and abs(st["hold_ret"] - (h.exit_px / h.entry - 1.0)) < 1e-12
            if ok and p.kind == "stop":
                ok = st["x"] == p.x and st["trig_day"] == p.trig and st["trig_2.5"] == p.trig_rel
            n += 1
            bad += 0 if ok else 1
    out["position_stats"] = {"compared": n, "mismatch": bad}
    # ⑥ 보조 OHLC 의 신호 봉 종가 = 패널 close_T
    pn = M.panel
    mx, cnt, miss = 0.0, 0, 0
    for r in pn.itertuples():
        s = M.series.get(r.ticker)
        if s is None:
            miss += 1
            continue
        si = int(np.searchsorted(s.dates, np.datetime64(r.date), side="right")) - 1
        if si < 0:
            miss += 1
            continue
        mx = max(mx, abs(float(s.close[si]) / r.close_T - 1.0))
        cnt += 1
    aud = pd.DataFrame(M.all_audit)
    out["all_universe"] = {"panel_rows": int(len(pn)), "rows_with_series": cnt, "rows_without_series": miss,
                           "signal_close_vs_panel_maxreldiff": mx, "n_all": int(aud["n_all"].sum()),
                           "dropped_no_series": int(aud["no_series"].sum()), "dropped_stale": int(aud["stale"].sum()),
                           "dropped_no_entry": int(aud["no_entry"].sum())}
    # ⑦ 스위치가 바뀐 계좌의 회계
    gaps, mins = {}, {}
    for cfg in (A.XCfg("W5", regime="off", heat=None, max_pos=A.BIG, costs=False),
                A.XCfg("W5a", regime="off", heat=None, max_pos=A.BIG, costs=False, tranches=False),
                A.XCfg("CASH_IDX", cash="index"), A.XCfg("CASH_3", cash="rate3"),
                A.XCfg("NOREENTRY", reentry_block=60), A.XCfg("S40", stop_k=4.0), A.XCfg("S70", stop_k=7.0)):
        r = M.run_x(cfg, M.ranked(), detail=True)
        gaps[cfg.name] = float(abs(r["identity_gap"]))
        mins[cfg.name] = float(r["min_cash"])
    out["identity_gap"] = gaps
    out["min_cash"] = mins
    out["total_s"] = round(time.time() - t0, 1)
    return out


def main() -> int:
    res = {mk: verify(mk) for mk in ("KR", "US")}
    (EXP / "attr_verify.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    ok = True
    for mk, r in res.items():
        v_ok = all(x["equity_identical"] and x["trade_mismatch"] == 0 and x["trace_same"] for x in r["variants"].values())
        s_ok = r["stored"]["equity_maxdiff_vs_csv"] < 1e-5 and r["stored"]["trades_key_same"] and r["stored"]["trades_ret_maxdiff"] < 1e-5
        r_ok = r["random"]["equity_maxdiff"] == 0.0 and r["random"]["trade_mismatch"] == 0
        p_ok = r["position_stats"]["mismatch"] == 0
        sl_ok = abs(r["sleeves"]["one_sleeve_end_minus_mean_ret"]) < 1e-9 and abs(r["sleeves"]["one_sleeve_stop_end_minus_mean_ret"]) < 1e-9
        ok = ok and v_ok and s_ok and r_ok and p_ok and sl_ok
        print(f"[{mk}] 변형 8개 완전 일치 {v_ok} · 저장 CSV 일치 {s_ok} · 무작위 일치 {r_ok} · 포지션 통계 일치 {p_ok} · 묶음 {sl_ok}")
        print(json.dumps(r, ensure_ascii=False, indent=1))
    print("전체:", "통과" if ok else "불일치 있음")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
