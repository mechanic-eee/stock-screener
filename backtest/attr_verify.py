#!/usr/bin/env python3
"""attr_verify.py — 수익 분해 도구가 계좌 연구의 시뮬레이터, 그리고 독립 검증의 숫자와 같은 답을 내는지 대조한다.

  ① (월말 · 연구의 순위) 줄의 후보 목록(상위 15·풀)이 tmsim_core.Market 의 것과 같은가
  ② 스위치 달린 계좌(AMarket.run_x)가 운영값에서 Market.run 과 **완전히 같은** 일별 자산·거래를 내는가 — 변형 8개, 무작위 시드 5개
  ③ 저장된 exports/tmsim_equity_*.csv · tmsim_trades_*.csv(B0)와 같은가
  ④ 묶음 계좌: 묶음 하나의 끝 값 = 포지션 수익의 단순 평균
  ⑤ position_stats(포지션 통계)가 Market.path 와 같은 체결을 내는가
  ⑥ 보조 OHLC: 모든 패널(월말 + 진입일을 옮긴 것)의 신호 봉 종가 = 패널의 close_T
  ⑦ 스위치가 바뀐 계좌의 회계 항등식, 현금이 음수가 된 적 없음
  ⑧ 달 블록 부트스트랩(행렬)이 tmsim_core.boot_contrast 와 같은 범위를 내는가(연 환산만 다르다)
  ⑨ 줄마다(진입일 × 순위 정의, 컷 순서, 손절 기준) 내 B0 가 독립 검증 보고서에 적힌 값과 같은가
  ⑩ 총수익지수와 가격지수의 연 수익 차이

  python backtest/attr_verify.py            # exports/attr_verify.json  (불일치가 있으면 종료 코드 1)
"""
from __future__ import annotations

import gc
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
SEEDS = (0, 1, 2, 7, 123)
# 독립 검증 보고서(docs/독립-검증-2027-01-01.md §2-F·§2-I, F5·F10)에 적힌 B0 의 (연 수익, 최대 낙폭). 소수 셋째 자리까지만 적혀 있다.
AUDIT_REF = {
    ("KR", "me", "study", "study", "entry"): (-0.066, 0.315), ("KR", "me", "ohlc", "study", "entry"): (-0.037, 0.255),
    ("KR", 8, "study", "study", "entry"): (0.012, 0.180), ("KR", 8, "ohlc", "study", "entry"): (0.018, 0.153),
    ("KR", 15, "study", "study", "entry"): (-0.049, 0.269), ("KR", 15, "ohlc", "study", "entry"): (0.000, 0.164),
    ("KR", 22, "study", "study", "entry"): (-0.044, 0.338), ("KR", 22, "ohlc", "study", "entry"): (-0.051, 0.242),
    ("US", "me", "study", "study", "entry"): (0.033, 0.396), ("US", "me", "ohlc", "study", "entry"): (0.022, 0.264),
    ("US", 15, "study", "study", "entry"): (-0.020, 0.420), ("US", 15, "ohlc", "study", "entry"): (0.030, 0.289),
    ("KR", "me", "study", "ops", "entry"): (-0.059, None), ("US", "me", "study", "ops", "entry"): (0.003, None),
    ("KR", "me", "ohlc", "ops", "entry"): (-0.037, None), ("US", "me", "ohlc", "ops", "entry"): (0.016, None),
    ("KR", "me", "study", "study", "signal"): (-0.058, None), ("US", "me", "study", "study", "signal"): (0.012, None),
}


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


def sig(lists) -> list:
    return [[(c.ticker, c.rank, c.L, c.si, c.ei, c.atr, c.atr_pct) for c in x] for x in lists]


def verify(mk: str) -> dict:
    t0 = time.time()
    out: dict = {}
    # ---- 기준: 계좌 연구의 시뮬레이터 그대로
    base = C.Market(mk)
    ref = {"top": sig(base.top), "pool": sig(base.pool), "dates": list(base.dates), "cp": list(base.cp), "eq": {}, "tr": {}, "rand": {}}
    for cfg in C.VARIANTS:
        r = base.run(cfg, base.ranked(), detail=True)
        ref["eq"][cfg.name], ref["tr"][cfg.name] = r["equity"], r["trades"]
        ref[f"trace_{cfg.name}"] = [(t["date"], t["bought"], t["why"]) for t in r["trace"]]
    for seed in SEEDS:
        pk = base.random(seed)
        for cfg in C.VARIANTS:
            r = base.run(cfg, pk, detail=True)
            ref["rand"][(seed, cfg.name)] = (r["equity"], r["trades"])
    days = base.boot_days()
    d0 = base.cp[0]
    rb0, rro = C.logret(ref["eq"]["B0"]), C.logret(ref["eq"]["REG_OFF"])
    ref["boot"] = C.boot_contrast(rro, rb0, days)
    del base, days
    gc.collect()
    # ---- 내 도구: (월말 · 연구의 순위)
    M = A.AMarket(mk, "me", "study")
    out["load_s"] = round(time.time() - t0, 1)
    out["lists"] = {"dates_same": ref["dates"] == list(M.dates), "cp_same": ref["cp"] == list(M.cp),
                    "top_same": ref["top"] == sig(M.top), "pool_same": ref["pool"] == sig(M.pool),
                    "n_top": int(sum(len(x) for x in M.top)), "n_pool": int(sum(len(x) for x in M.pool))}
    dates = M.ddates
    v = {}
    for cfg in C.VARIANTS:
        b = M.run_x(to_x(cfg), M.ranked(), detail=True)
        a_eq = ref["eq"][cfg.name]
        v[cfg.name] = {"equity_maxdiff": float(np.abs(a_eq - b["equity"]).max()), "equity_identical": bool(np.array_equal(a_eq, b["equity"])),
                       "n_pos": [len(ref["tr"][cfg.name]), b["n_pos"]], "trade_mismatch": same_trades(ref["tr"][cfg.name], b["trades"]),
                       "trace_same": bool(ref[f"trace_{cfg.name}"] == [(t["date"], t["bought"], t["why"]) for t in b["trace"]])}
    out["variants"] = v
    rmax, rbad = 0.0, 0
    for seed in SEEDS:
        pk = M.random(seed)
        for cfg in C.VARIANTS:
            b = M.run_x(to_x(cfg), pk, detail=True)
            a_eq, a_tr = ref["rand"][(seed, cfg.name)]
            rmax = max(rmax, float(np.abs(a_eq - b["equity"]).max()))
            rbad += same_trades(a_tr, b["trades"])
    out["random"] = {"seeds": len(SEEDS), "variants": len(C.VARIANTS), "equity_maxdiff": rmax, "trade_mismatch": rbad}
    # ③ 저장된 CSV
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
                                and (trf["ticker"].str.zfill(6 if mk == "KR" else 0).to_numpy() == tr["ticker"].to_numpy()).all()
                                and (trf["kind"].to_numpy() == tr["kind"].to_numpy()).all()),
        "trades_ret_maxdiff": float(np.abs(trf["ret"].to_numpy() - tr["ret"].to_numpy()).max()),
    }
    # ⑧ 부트스트랩(행렬) 대 tmsim_core.boot_contrast — 연 환산만 다르다(× spy ÷ 252)
    mine = A.boot_contrast(C.logret(M.run_x(to_x(C.VARIANTS[1]), M.ranked())["equity"]), C.logret(b0["equity"]), M.boot_mat(), M.spy)
    f = M.spy / 252.0
    out["bootstrap"] = {"spy": M.spy, "d_ret_diff": abs(mine["d_ret"] - ref["boot"]["d_ret"] * f),
                        "lo_diff": abs(mine["d_ret_lo"] - ref["boot"]["d_ret_lo"] * f), "hi_diff": abs(mine["d_ret_hi"] - ref["boot"]["d_ret_hi"] * f),
                        "mdd_lo_diff": abs(mine["d_mdd_lo"] - ref["boot"]["d_mdd_lo"]), "mdd_hi_diff": abs(mine["d_mdd_hi"] - ref["boot"]["d_mdd_hi"])}
    # ④ 묶음 계좌
    k0 = next(k for k in range(len(M.top)) if len(M.top[k]) >= 5 and M.cp[k] + C.HOLD <= M.nd - 1)
    lists = [[] for _ in M.top]
    lists[k0] = M.top[k0]
    sl = M.sleeves(lists, None)
    rets = [M.path(c, k0, False).exit_px / M.path(c, k0, False).entry - 1.0 for c in M.top[k0]]
    end = M.cp[k0] + C.HOLD - M.d0
    sl2 = M.sleeves(lists, C.STOP_K)
    rets2 = [M.path(c, k0, True).exit_px / M.path(c, k0, True).entry - 1.0 for c in M.top[k0]]
    out["sleeves"] = {"one_sleeve_end_minus_mean_ret": float(sl["equity"][end] - 1.0 - np.mean(rets)),
                      "one_sleeve_stop_end_minus_mean_ret": float(sl2["equity"][end] - 1.0 - np.mean(rets2)),
                      "flat_after_end": float(np.abs(sl["equity"][end:] - sl["equity"][end]).max())}
    # ⑤ position_stats 대 Market.path
    n = bad = 0
    for k, top in enumerate(M.top):
        for c in top:
            st = A.position_stats(M.series[c.ticker], c.ei, c.atr, M.cp[k], M.cal, M.bench_tr, M.end_guard)
            p, h = M.path(c, k, True), M.path(c, k, False)
            ok = (st["stop_2.5"] == (p.kind == "stop")) and abs(st["ret_2.5"] - (p.exit_px / p.entry - 1.0)) < 1e-12 \
                and abs(st["hold_ret"] - (h.exit_px / h.entry - 1.0)) < 1e-12
            if ok and p.kind == "stop":
                ok = st["x"] == p.x and st["trig_day"] == p.trig and st["trig_2.5"] == p.trig_rel
            n += 1
            bad += 0 if ok else 1
    out["position_stats"] = {"compared": n, "mismatch": bad}
    # ⑦ 스위치가 바뀐 계좌의 회계
    gaps, mins = {}, {}
    for cfg in (A.XCfg("W5", regime="off", heat=None, max_pos=A.BIG, costs=False),
                A.XCfg("W5a", regime="off", heat=None, max_pos=A.BIG, costs=False, tranches=False),
                A.XCfg("CASH_IDX", cash="index"), A.XCfg("CASH_3", cash="rate3"), A.XCfg("NOREENTRY", reentry_block=60),
                A.XCfg("S40", stop_k=4.0), A.XCfg("S70", stop_k=7.0), A.XCfg("SIG", anchor="signal")):
        r = M.run_x(cfg, M.ranked(), detail=True)
        gaps[cfg.name] = float(abs(r["identity_gap"]))
        mins[cfg.name] = float(r["min_cash"])
    out["identity_gap"] = gaps
    out["min_cash"] = mins
    # ⑥·⑨ 줄마다: 보조 OHLC 의 종가, 독립 검증과의 대조
    lines, ohlc = {}, {}
    for (mk_, day, rank, order, anchor), (cg, md) in AUDIT_REF.items():
        if mk_ != mk:
            continue
        M.set_line(day, rank, order)
        r = M.run_x(A.XCfg("B0", anchor=anchor), M.ranked(), detail=True)
        m = A.level_metrics(r["equity"], M.ddates, M.spy)
        key = A.line_key(day, rank, order) + ("" if anchor == "entry" else "_sigstop")
        lines[key] = {"cagr": m["cagr"], "mdd": m["mdd"], "n_pos": r["n_pos"], "invested": r["invested_mean"],
                      "stop_share": r["n_stop"] / r["n_closed"] if r["n_closed"] else None,
                      "audit_cagr": cg, "audit_mdd": md, "cagr_ok": bool(abs(m["cagr"] - cg) < 0.00055),
                      "mdd_ok": bool(md is None or abs(m["mdd"] - md) < 0.00055)}
        dk = "me" if day == "me" else f"d{int(day):02d}"
        if dk not in ohlc:
            pn = M.panel
            mx, cnt, miss, ndiff = 0.0, 0, 0, 0
            for t, g in pn.groupby("ticker", sort=False):
                s = M.series.get(t)
                if s is None:
                    miss += len(g)
                    continue
                si = np.searchsorted(s.dates, g["date"].to_numpy(dtype="datetime64[ns]"), side="right") - 1
                okk = si >= 0
                miss += int((~okk).sum())
                if okk.any():
                    rel = np.abs(s.close[si[okk]] / g["close_T"].to_numpy(dtype=float)[okk] - 1.0)
                    mx = max(mx, float(rel.max()))
                    ndiff += int((rel > 1e-9).sum())       # 신호일이 거래정지 봉이면(정지 봉은 시세에서 뺀다) 그 전 봉의 종가가 잡힌다
                    cnt += int(okk.sum())
            aud = pd.DataFrame(M.all_audit)
            ohlc[dk] = {"panel_rows": int(len(pn)), "rows_with_series": cnt, "rows_without_series": miss, "signal_close_vs_panel_maxreldiff": mx,
                        "rows_close_differs": ndiff,
                        "n_all": int(aud["n_all"].sum()), "dropped_no_series": int(aud["no_series"].sum()),
                        "dropped_stale": int(aud["stale"].sum()), "dropped_no_entry": int(aud["no_entry"].sum())}
    out["lines_vs_audit"] = lines
    out["all_universe"] = ohlc
    # ⑩ 지수
    M.set_line("me", "ohlc")
    pr, trr = M.bench[M.d0:], M.bench_tr[M.d0:]
    out["index"] = {"name": M.index_name, "cagr_price": float((pr[-1] / pr[0]) ** (1 / M.years) - 1),
                    "cagr_used": float((trr[-1] / trr[0]) ** (1 / M.years) - 1), "sessions_per_year": M.spy, "years": M.years}
    out["total_s"] = round(time.time() - t0, 1)
    return out


def main() -> int:
    res = {}
    ok = True
    for mk in ("KR", "US"):
        r = verify(mk)
        res[mk] = r
        l_ok = all(r["lists"][k] for k in ("dates_same", "cp_same", "top_same", "pool_same"))
        v_ok = all(x["equity_identical"] and x["trade_mismatch"] == 0 and x["trace_same"] for x in r["variants"].values())
        s_ok = r["stored"]["equity_maxdiff_vs_csv"] < 1e-5 and r["stored"]["trades_key_same"] and r["stored"]["trades_ret_maxdiff"] < 1e-5
        r_ok = r["random"]["equity_maxdiff"] == 0.0 and r["random"]["trade_mismatch"] == 0
        p_ok = r["position_stats"]["mismatch"] == 0
        sl_ok = abs(r["sleeves"]["one_sleeve_end_minus_mean_ret"]) < 1e-9 and abs(r["sleeves"]["one_sleeve_stop_end_minus_mean_ret"]) < 1e-9
        b_ok = max(r["bootstrap"][k] for k in ("d_ret_diff", "lo_diff", "hi_diff", "mdd_lo_diff", "mdd_hi_diff")) < 1e-9
        a_ok = all(x["cagr_ok"] and x["mdd_ok"] for x in r["lines_vs_audit"].values())
        r["pass"] = {"lists": l_ok, "variants": v_ok, "stored": s_ok, "random": r_ok, "position_stats": p_ok, "sleeves": sl_ok,
                     "bootstrap": b_ok, "lines_vs_audit": a_ok}
        ok = ok and l_ok and v_ok and s_ok and r_ok and p_ok and sl_ok and b_ok
        print(f"[{mk}] 후보 목록 {l_ok} · 변형 8개 완전 일치 {v_ok} · 저장 CSV {s_ok} · 무작위 {r_ok} · 포지션 통계 {p_ok} · 묶음 {sl_ok} · "
              f"부트스트랩 {b_ok} · 독립 검증의 줄 {a_ok}", flush=True)
        for k, x in r["lines_vs_audit"].items():
            print(f"    {k:22s} 연 {x['cagr']:+.4f} (검증 {x['audit_cagr']:+.3f}) 낙폭 {x['mdd']:.4f}"
                  + (f" (검증 {x['audit_mdd']:.3f})" if x["audit_mdd"] is not None else "") + f" 포지션 {x['n_pos']} 투자 {x['invested']:.3f}"
                  + ("" if (x["cagr_ok"] and x["mdd_ok"]) else "   ← 다름"), flush=True)
        gc.collect()
    (EXP / "attr_verify.json").write_text(json.dumps(res, ensure_ascii=False, indent=1, default=float), encoding="utf-8")
    print("전체:", "통과" if ok else "불일치 있음")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
