#!/usr/bin/env python3
"""scoreq_q4_oscore.py — 질문 4: O-score(Ohlson 부도 위험 점수)의 순수 표본외 시험. L 기준.

사전 등록: exports/score_questions_prereg_2027-01-01.md §4. 네트워크 없음 — 이미 받아 둔 재무 캐시만 읽는다.
  정의 = sigcand_fund_extra.ratios 의 O-score(FFO 대신 영업현금흐름). 표본내 값은 12월에 만든 sigcand_panel 의 `oscore`,
  표본외 값은 여기서 새로 계산한다(KR: dart_cache + wopt_dart_cache, US: sigcand_edgar_facts + wopt_edgar_cache).
  검산: 같은 함수로 표본내 값을 다시 계산해 12월 값과 비교한다.
  점수 = 날짜 안 백분위를 뒤집은 값(낮은 O-score = 높은 점수). 변형: L + 0.15(주), L + 0.10.

  python backtest/scoreq_q4_oscore.py   → exports/scoreq_q4_*.csv, scoreq_q4_verdict.json
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import scoreq_lib as Q  # noqa: E402
from sigcand_fund_extra import _pick_extra, ratios  # noqa: E402

VARIANTS = {"O15": {**Q.LIVE, "oscore": .15}, "O10": {**Q.LIVE, "oscore": .10}}


def fiscal_year_asof(T: pd.Timestamp) -> int:
    return T.year - 1 if (T.month, T.day) >= (4, 1) else T.year - 2


def kr_oscore(rows: pd.DataFrame) -> np.ndarray:
    from screener import fundamentals as fund
    corp_map = json.loads((Q.ROOT / "data" / "dart_corp_map.json").read_text(encoding="utf-8"))
    dirs = [Q.data_path("dart_cache"), Q.data_path("wopt_dart_cache")]
    memo: dict = {}

    def norm(corp, yr):
        k = (corp, yr)
        if k not in memo:
            rp = None
            for d in dirs:
                fp = d / f"{corp}_{yr}.json"
                if fp.exists():
                    try:
                        rp = json.loads(fp.read_text(encoding="utf-8"))
                    except Exception:
                        rp = None
                    break
            if not rp:
                memo[k] = None
            else:
                b = fund._row_from_report(rp, yr, "11011")
                cash, stf = _pick_extra(rp, "cash"), _pick_extra(rp, "stfin")
                fc, ip = _pick_extra(rp, "fin_cost"), _pick_extra(rp, "int_paid")
                memo[k] = {"revenue": b["revenue"], "op_income": b["op_income"], "net_income": b["net_income"],
                           "cfo": b["op_cash_flow"], "gross_profit": b["gross_profit"], "total_assets": b["total_assets"],
                           "total_liab": b["total_debt"], "equity": b["total_equity"], "current_assets": b["current_assets"],
                           "current_liab": b["current_liabilities"],
                           "cash_sti": (cash + (stf or 0.0)) if cash is not None else None,
                           "interest": fc if (fc is not None and fc > 0) else (abs(ip) if ip else None)}
        return memo[k]
    out = np.full(len(rows), np.nan)
    for i, (t, d) in enumerate(zip(rows["ticker"], rows["date"])):
        corp = corp_map.get(t)
        if not corp:
            continue
        Y = fiscal_year_asof(pd.Timestamp(d))
        cur, yc = norm(corp, Y), Y
        if cur is None:
            cur, yc = norm(corp, Y - 1), Y - 1
        if cur is None:
            continue
        out[i] = ratios(cur, norm(corp, yc - 1)).get("oscore", np.nan)
    return out


def slim_facts(ciks: set) -> pd.DataFrame:
    """wopt_edgar_cache(12월에 새로 받은 슬림 companyfacts)에서 sigcand_edgar_extract 와 같은 모양으로 뽑는다."""
    from sigcand_edgar_extract import FORMS, MIN_END, TAGS
    want = {t for tags in TAGS.values() for t in tags}
    recs = []
    for fp in sorted(Q.data_path("wopt_edgar_cache").glob("CIK*.json")):
        cik = fp.stem[3:]
        if cik not in ciks:
            continue
        try:
            cf = json.loads(fp.read_text(encoding="utf-8"))
        except Exception:
            cf = None
        if not cf:
            continue
        for tag, node in (cf.get("facts", {}).get("us-gaap", {}) or {}).items():
            if tag not in want or not node:
                continue
            for unit, arr in node.get("units", {}).items():
                for f in arr:
                    if f.get("form") not in FORMS or not f.get("end") or f.get("val") is None or not f.get("filed") or f["end"] < MIN_END:
                        continue
                    recs.append((cik, tag, unit, f.get("start"), f["end"], float(f["val"]), f["filed"], f["form"], f.get("fp"), f.get("accn")))
    return pd.DataFrame(recs, columns=["cik", "tag", "unit", "start", "end", "val", "filed", "form", "fp", "accn"])


def us_oscore(rows: pd.DataFrame) -> tuple[np.ndarray, dict]:
    import sigcand_fund_us as U
    cmap = json.loads((Q.data_path("edgar_cache") / "_cik_map.json").read_text(encoding="utf-8"))
    t2c = {t: cmap.get(str(t).upper()) for t in rows["ticker"].unique()}
    ciks = {c for c in t2c.values() if c}
    facts = pd.read_parquet(Q.data_path("sigcand_edgar_facts.parquet"), filters=[("cik", "in", sorted(ciks))])
    for c in ("tag", "unit", "form", "fp"):
        facts[c] = facts[c].astype(str)
    have = set(facts["cik"].unique())
    extra = slim_facts(ciks - have)
    info = {"tickers": len(t2c), "no_cik": sum(v is None for v in t2c.values()), "cik_in_facts": len(have),
            "cik_from_slim": int(extra["cik"].nunique()) if len(extra) else 0}
    facts = pd.concat([facts, extra], ignore_index=True)
    facts["start"] = facts["start"].astype(object).where(facts["start"].notna(), None)
    idx, *_ = U.build_index(facts)
    del facts
    out = np.full(len(rows), np.nan)
    for i, (t, d) in enumerate(zip(rows["ticker"], rows["date"])):
        cik = t2c.get(t)
        fi = idx.get(cik) if cik else None
        if not fi:
            continue
        T = pd.Timestamp(d).strftime("%Y-%m-%d")
        e0, e1 = U.pick_ends(fi, T)
        if e0 is None or (U._d(T) - U._d(e0)).days > U.STALE_FIN_DAYS:
            continue

        def norm(end):
            def g(f):
                return U.val_at(fi, f, end, T)
            ta, eq, tl = g("total_assets"), g("equity"), g("total_liab")
            if tl is None and ta is not None and eq is not None:
                tl = ta - eq
            rev, gp = g("revenue"), g("gross_profit")
            if gp is None and rev is not None and g("cogs") is not None:
                gp = rev - g("cogs")
            cash, sti = g("cash"), g("st_inv")
            return {"revenue": rev, "op_income": g("op_income"), "net_income": g("net_income"), "cfo": g("cfo"),
                    "gross_profit": gp, "total_assets": ta, "total_liab": tl, "equity": eq,
                    "current_assets": g("current_assets"), "current_liab": g("current_liab"),
                    "cash_sti": (cash + (sti or 0.0)) if cash is not None else None, "interest": g("interest_exp")}
        out[i] = ratios(norm(e0), norm(e1) if e1 else None).get("oscore", np.nan)
    return out, info


def main() -> int:
    D, S, P, solo, cov = [], [], [], [], []
    for mk in ("KR", "US"):
        df = Q.load(mk)
        old = pd.read_parquet(Q.data_path(f"sigcand_panel_{mk}.parquet"), columns=["ticker", "date", "oscore"])
        old["date"] = pd.to_datetime(old["date"])
        df = df.merge(old.rename(columns={"oscore": "o_dec"}), on=["ticker", "date"], how="left")
        if mk == "KR":
            new, info = kr_oscore(df), {}
        else:
            new, info = us_oscore(df)
        df["o_new"] = new
        ins = df["sample"] == "in"
        a, b = df.loc[ins, "o_dec"].to_numpy(float), df.loc[ins, "o_new"].to_numpy(float)
        both = np.isfinite(a) & np.isfinite(b)
        print(f"[{mk}] 검산(표본내 재계산 대 12월 값): 둘 다 있음 {int(both.sum())} · 12월만 {int((np.isfinite(a) & ~np.isfinite(b)).sum())} · "
              f"재계산만 {int((~np.isfinite(a) & np.isfinite(b)).sum())} · 최대 차이 {np.nanmax(np.abs(a[both] - b[both])) if both.any() else np.nan:.2e} · "
              f"차이 > 0.01 인 행 {int((np.abs(a[both] - b[both]) > 0.01).sum())} {info}", flush=True)
        df["oscore_raw"] = np.where(ins, df["o_dec"], df["o_new"])
        df["_x_oscore"] = 100.0 - df.groupby("date")["oscore_raw"].rank(pct=True) * 100.0
        df = df.sort_values(["date", "ticker"]).reset_index(drop=True)
        for sname, s in Q.samples(df, mk).items():
            x = Q.col(s.df, "oscore")
            t = Q.ic_table(s, x)
            c = float(np.isfinite(x).mean())
            bydate = s.df.groupby("date")["_x_oscore"].apply(lambda v: float(v.notna().mean()))
            cov.append({"market": mk, "sample": sname, "coverage": c, "min_date_coverage": float(bydate.min())})
            solo.append({"market": mk, "sample": sname, **{f"ic{h}": t[h]["ic"] for _, h in s.cells if t[h]["n"]},
                         **{f"t{h}": t[h]["t"] for _, h in s.cells if t[h]["n"]},
                         **{f"pos{h}": f"{t[h]['pos']}/{t[h]['n']}" for _, h in s.cells if t[h]["n"]}, "head": t["head"]})
            print(f"  [{mk} · {s.name}] O-score 계산 가능 {c:.0%} (날짜별 최소 {bydate.min():.0%}) · 단독 IC(뒤집은 값) "
                  + " / ".join(f"{h}d {Q.f3(t[h]['ic'])} (t{Q.f1(t[h]['t'])}, {t[h]['pos']}/{t[h]['n']})" for _, h in s.cells if t[h]["n"])
                  + f" → {Q.f3(t['head'])}", flush=True)
        d, s_, p, _ = Q.run_variants(df, mk, Q.LIVE, VARIANTS)
        D += d; S += s_; P += p
    dd, sd = pd.DataFrame(D), pd.DataFrame(S)
    so, cv = pd.DataFrame(solo), pd.DataFrame(cov)
    Q.print_delta(dd, "질문 4 — L + O-score 의 Δ IC (현행 L 대비)")
    Q.print_shapes(sd, "질문 4 — 실전 형태 변화")

    def g(mk, sname, v, h, c="d"):
        r = dd[(dd["market"] == mk) & (dd["sample"] == sname) & (dd["variant"] == v) & (dd["h"].astype(str) == str(h))]
        return float(r[c].iloc[0]) if len(r) else np.nan

    def sh(mk, sname, v, k):
        r = sd[(sd["market"] == mk) & (sd["sample"] == sname) & (sd["variant"] == v) & (sd["shape"] == k) & (sd["h"].astype(str) == "avg")]
        return float(r["d"].iloc[0]) if len(r) else np.nan
    ver = {}
    for v in VARIANTS:
        mks = ("KR", "US")
        fr = {mk: [x for x in (g(mk, "fresh", v, h) for h in Q.H) if x == x] for mk in mks}
        solo_oos = {mk: float(so[(so["market"] == mk) & (so["sample"] == "oos")]["head"].iloc[0]) for mk in mks}
        cov_oos = {mk: float(cv[(cv["market"] == mk) & (cv["sample"] == "oos")]["coverage"].iloc[0]) for mk in mks}
        c1 = {mk: bool(solo_oos[mk] > 0) for mk in mks}
        c2 = {mk: bool(g(mk, "oos", v, "head") >= 0) for mk in mks}
        c3 = {mk: bool(g(mk, "in", v, "head") > 0) for mk in mks}
        cells = {s: {k: sh("KR", s, v, k) for k in ("top15", "top30", "botD10")} for s in ("in", "oos")}
        c4 = all(x["top15"] >= -1.0 and x["top30"] >= -1.0 and x["botD10"] <= 1.0 for x in cells.values())
        c5 = {mk: bool(len(fr[mk]) and np.mean(fr[mk]) >= 0) for mk in mks}
        c6 = {mk: bool(cov_oos[mk] >= 0.60) for mk in mks}
        core = all(c1.values()) and all(c2.values()) and all(c3.values())
        allok = core and c4 and all(c5.values()) and all(c6.values())
        res = "점수에 넣기 권고" if allok else ("판단 불가(관찰)" if core and all(c6.values()) else "넣지 않음")
        ver[v] = {"1_solo_oos": c1, "solo_oos_ic": solo_oos, "2_oos_delta": c2, "oos_head": {mk: g(mk, "oos", v, "head") for mk in mks},
                  "3_in_delta": c3, "in_head": {mk: g(mk, "in", v, "head") for mk in mks},
                  "in_ci": {mk: [g(mk, "in", v, "head", "lo"), g(mk, "in", v, "head", "hi")] for mk in mks},
                  "4_shapes_kr": bool(c4), "kr_shape_delta": cells, "5_fresh": c5, "fresh_cells": fr,
                  "fresh_mean": {mk: float(np.mean(fr[mk])) if fr[mk] else np.nan for mk in mks},
                  "6_coverage": c6, "coverage_oos": cov_oos, "result": res}
    print("\n사전 등록 판정 (주 후보 = O15)")
    for v, x in ver.items():
        print(f"  {v}: " + json.dumps(x, ensure_ascii=False))
    dd.to_csv(Q.EXP / "scoreq_q4_delta.csv", index=False)
    sd.to_csv(Q.EXP / "scoreq_q4_shapes.csv", index=False)
    so.to_csv(Q.EXP / "scoreq_q4_solo_ic.csv", index=False)
    cv.to_csv(Q.EXP / "scoreq_q4_coverage.csv", index=False)
    (Q.EXP / "scoreq_q4_verdict.json").write_text(json.dumps(ver, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
