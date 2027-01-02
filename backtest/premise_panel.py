#!/usr/bin/env python3
"""premise_panel.py — 전제 검증(한국 1부): 신호일마다 **유동성 하한을 넘는 모든 보통주**의 패널. 특징만 만든다(수익은 만들지 않는다).

  python backtest/premise_panel.py --data <큰 자료 폴더> --src <기존 재무 캐시가 있는 exports 폴더(읽기 전용)>
  python backtest/premise_panel.py --data ... --lines me --cut 2024-03-29 --tag cut20240329     # 미래 참조 점검용(그 날짜 뒤 봉을 버리고)

네트워크를 쓰지 않는다(소켓 연결을 막아 둔다). 재무는 로컬 캐시만 읽는다.

행 = (신호일, 종목). 들어오는 조건은 기존 패널(tmsim_panel.py)과 같다: 이력 252봉 이상 · 신호 봉이 7일 안 ·
종가 ≥ 1,000원 · 20봉 중앙 거래대금 ≥ 5억 원. **폭락 여부로 거르지 않는다.**

열
  dd            5년 고가 대비 하락률(%) — 운영 정의: 신호일 − (5×365+30)일 이후의 봉 가운데 마지막 1,260봉의 최고 종가 대비
  hist5_bars    그 창에 실제로 든 봉 수(1,240 안팎이면 5년이 다 있다) · bars_since_high 최고가 뒤 지난 봉 수
  dd_old        기존 패널의 정의를 흉내 낸 값: 기존 시세 파일의 시작(생존 종목 2021-04-26, 상폐 파일 2017-01-02) 이후의 봉만으로 같은 계산
                (기존 파일에 없던 종목은 빈칸) · old_hist 그 창의 봉 수
  atr_pct       운영 ATR%(고가·저가를 넣은 true range, Wilder 14, 거래 없는 봉 제외) · atr_score 운영 점수 곡선
  atr_pct_close 종가만으로 계산한 ATR%(기존 패널의 `_val_atr_risk` 와 같은 정의)
  eng_ok        엔진이 살 수 있는가(봉 60개 이상, 진입 봉이 5거래일 안에 있음) · si/ei 신호 봉·진입 봉 위치
  ret_1m·3m·6m·12m, mom_12_1, vs_ma50, vs_ma200, hi52(52주 최고 종가 대비 비율), vol60, vol250, turnover20, close_T
  mcap_proxy    신호일 수정종가 × **지금의** 상장주식수(시점 고정이 아니다 — 참고용)
  Y             신호일에 공개돼 있던 회계연도 · q_last 기존 분기말 후보 패널에 마지막으로 들었던 분기말(≤ 신호일) · Yc 그때의 회계연도
출력: <data>/kr_panel/feat_<줄>[_<tag>].parquet · fund.parquet(종목 × 회계연도의 재무 신호, --src 를 줄 때)
      exports/premise_panel_counts.csv (신호일 × 모집단의 종목 수 — 수익과 무관)
"""
from __future__ import annotations

import argparse
import json
import re
import socket
import time
from pathlib import Path

import numpy as np
import pandas as pd

import premise_lib as PL


def _no_network(*a, **k):
    raise RuntimeError("premise_panel: 네트워크 차단(로컬 자료만 읽는다)")


socket.socket.connect = _no_network          # type: ignore[assignment]
socket.create_connection = _no_network       # type: ignore[assignment]

from screener import indicators, scoring  # noqa: E402
from screener.engine import LIQUIDITY_FLOORS  # noqa: E402

FLOOR_TURN, FLOOR_PRICE = LIQUIDITY_FLOORS["KR"]
FIVE = np.timedelta64(PL.FIVE_Y_DAYS, "D")


def old_q_candidates() -> dict[str, np.ndarray]:
    """기존 분기말 후보 패널(재무 캐시를 받게 만든 패널)의 {종목: 후보였던 분기말들}."""
    p = pd.read_parquet(PL.EXP / "options_panel_KR.parquet", columns=["ticker", "date"])
    p["date"] = pd.to_datetime(p["date"])
    return {t: np.sort(g["date"].to_numpy(dtype="datetime64[ns]")) for t, g in p.groupby("ticker")}


def build_line(line: str, allb: dict, M: PL.PMarket, uni: pd.DataFrame, qc: dict, cut: str | None) -> pd.DataFrame:
    rdates = PL.signal_dates(line)
    if cut is not None:
        rdates = [T for T in rdates if T <= pd.Timestamp(cut)]
    M.set_dates(rdates)
    rd = np.array(rdates, dtype="datetime64[ns]")
    Ys = np.array([PL.fy_asof(T) for T in rdates])
    info = uni.set_index("ticker")
    recs = []
    t0 = time.time()
    for ti, (t, ab) in enumerate(allb.items(), 1):
        da, ca, va = ab.dates, ab.close, ab.volume
        n = len(ca)
        if n <= PL.MIN_HISTORY:
            continue
        pos_all = np.searchsorted(da, rd, side="right") - 1
        idx = np.flatnonzero(pos_all >= PL.MIN_HISTORY)
        if not len(idx):
            continue
        tv = pd.Series(ca * va).replace([np.inf, -np.inf], np.nan)
        med20 = tv.rolling(20, min_periods=1).median().to_numpy()
        cs = pd.Series(ca)
        atr_c = indicators.atr(cs, cs, cs, 14).to_numpy(dtype=float)
        lr = np.diff(np.log(ca), prepend=np.nan)
        row = info.loc[t]
        in_old_live, in_old_deli = bool(row["in_old_live"]), bool(row["in_old_delisted"])
        old_start = PL.OLD_LIVE_START if in_old_live else (PL.OLD_DELI_START if in_old_deli else None)
        o0 = int(np.searchsorted(da, np.datetime64(old_start), side="left")) if old_start is not None else -1
        shares_now = float(row["shares_now"]) if ("shares_now" in row and row["shares_now"] == row["shares_now"]) else np.nan
        s = M.series.get(t)
        closeonly = bool(s is not None and s.closeonly.all())
        qd = qc.get(t)
        for i in idx:
            pos = int(pos_all[i])
            T = rd[i]
            stale = int((T - da[pos]) / np.timedelta64(1, "D"))
            if stale > PL.STALE_DAYS:
                continue
            px = float(ca[pos])
            turn = float(med20[pos])
            if px < FLOOR_PRICE or not (turn >= FLOOR_TURN):
                continue
            i0 = max(int(np.searchsorted(da, T - FIVE, side="left")), pos - PL.LOOKBACK_BARS + 1)
            w = ca[i0:pos + 1]
            hi_i = int(np.argmax(w))
            dd = (1.0 - px / float(w[hi_i])) * 100.0
            rec = {"ticker": t, "date": rdates[i], "k": int(i), "bar_date": pd.Timestamp(da[pos]), "stale_days": stale, "close_T": px,
                   "turnover20": turn, "dd": dd, "hist5_bars": int(len(w)), "bars_since_high": int(len(w) - 1 - hi_i),
                   "atr_pct_close": float(atr_c[pos] / px * 100.0)}
            if o0 >= 0 and pos - o0 >= PL.MIN_HISTORY:
                j0 = max(o0, pos - PL.LOOKBACK_BARS + 1)
                rec["dd_old"] = (1.0 - px / float(ca[j0:pos + 1].max())) * 100.0
                rec["old_hist"] = int(pos - o0 + 1)
            else:
                rec["dd_old"], rec["old_hist"] = np.nan, 0
            for nm, h in (("ret_1m", 21), ("ret_3m", 63), ("ret_6m", 126), ("ret_12m", 252)):
                rec[nm] = float(px / ca[pos - h] - 1.0) if pos >= h else np.nan
            rec["mom_12_1"] = float(ca[pos - 21] / ca[pos - 252] - 1.0) if pos >= 252 else np.nan
            rec["vs_ma50"] = float(px / ca[pos - 49:pos + 1].mean() - 1.0)
            rec["vs_ma200"] = float(px / ca[pos - 199:pos + 1].mean() - 1.0)
            rec["hi52"] = float(px / ca[pos - 251:pos + 1].max())
            rec["vol60"] = float(np.std(lr[pos - 59:pos + 1], ddof=1) * np.sqrt(252.0))
            rec["vol250"] = float(np.std(lr[pos - 249:pos + 1], ddof=1) * np.sqrt(252.0))
            rec["mcap_proxy"] = px * shares_now
            c = None if closeonly else M.cand(t, int(i))
            if c is not None:
                rec.update(eng_ok=True, si=c.si, ei=c.ei, atr=c.atr, atr_pct=c.atr_pct, atr_score=float(scoring.atr_risk_score(c.atr_pct)))
            else:
                rec.update(eng_ok=False, si=-1, ei=-1, atr=np.nan, atr_pct=np.nan, atr_score=np.nan)
                if s is not None and not closeonly:          # 엔진 후보는 못 되지만 ATR 은 있을 수 있다(진입 봉이 없는 경우 등)
                    si = int(np.searchsorted(s.dates, T, side="right")) - 1
                    if si >= 14:
                        ap_ = float(s.atr14[si] / s.close[si] * 100.0)
                        rec.update(atr_pct=ap_, atr_score=float(scoring.atr_risk_score(ap_)))
            rec["Y"] = int(Ys[i])
            if qd is not None:
                j = int(np.searchsorted(qd, T, side="right")) - 1
                if j >= 0:
                    rec["q_last"] = pd.Timestamp(qd[j])
                    rec["Yc"] = PL.fy_asof(qd[j])
            recs.append(rec)
        if ti % 500 == 0:
            print(f"    {ti}/{len(allb)} 종목 · {len(recs)}행 · {time.time() - t0:.0f}s", flush=True)
    df = pd.DataFrame(recs)
    df["line"] = line
    df["status"] = df["ticker"].map(info["status"])
    df["in_old_live"] = df["ticker"].map(info["in_old_live"]).astype(bool)
    df["in_old_delisted"] = df["ticker"].map(info["in_old_delisted"]).astype(bool)
    if "q_last" not in df:
        df["q_last"], df["Yc"] = pd.NaT, np.nan
    df["Yc"] = df["Yc"].astype(float)
    return df.sort_values(["date", "ticker"]).reset_index(drop=True)


def build_fund(pairs: set, src: Path, extra: list[Path] | None = None) -> pd.DataFrame:
    """(종목, 회계연도 Y) → 재무 신호. 기존 패널과 **같은 함수**(wopt_oos_panel.add_fundamentals, 캐시 전용)를 부른다:
    Y 를 쓰는 대표 날짜(Y+1년 6월 30일)를 넣으면 그 함수가 (Y, Y−1) 보고서로 운영 필터를 계산한다.
    extra: 더 읽을 캐시 폴더(2부에서 새로 받은 것). 기존 두 폴더를 먼저 보고 없을 때만 본다."""
    import wopt_oos_panel as W

    W.OPS_DART, W.OWN_DART = src / "dart_cache", src / "wopt_dart_cache"
    dirs = [W.OPS_DART, W.OWN_DART] + [Path(x) for x in (extra or [])]
    if extra:
        class MultiDart(W.DartSource):                 # 읽는 폴더만 늘린 것(고치지 않고 상속)
            def report(self, corp: str, year: int):
                k = (corp, year)
                if k in self._mem:
                    return self._mem[k]
                rep = None
                for d in dirs:
                    fp = d / f"{corp}_{year}.json"
                    if fp.exists():
                        try:
                            rep = json.loads(fp.read_text(encoding="utf-8"))
                        except Exception:  # noqa: BLE001
                            rep = None
                        break
                else:
                    self.miss.add(k)
                self._mem[k] = rep
                return rep

        W.DartSource = MultiDart
    cmap = json.loads((PL.ROOT / "data" / "dart_corp_map.json").read_text(encoding="utf-8"))
    have = set()
    for d in dirs:
        for p in d.iterdir():
            m = re.fullmatch(r"(\d{8})_(\d{4})\.json", p.name)
            if m and p.stat().st_size > 4:
                have.add((m.group(1), int(m.group(2))))
    rows = [{"ticker": t, "Y": int(y), "date": pd.Timestamp(f"{int(y) + 1}-06-30")} for t, y in sorted(pairs)
            if cmap.get(t) and ((cmap[t], int(y)) in have or (cmap[t], int(y) - 1) in have)]
    base = pd.DataFrame(rows)
    out = W.add_fundamentals(base, "KR", "cache")
    out["has_Y"] = [(cmap[t], y) in have for t, y in zip(out["ticker"], out["Y"])]
    out["has_Y1"] = [(cmap[t], y - 1) in have for t, y in zip(out["ticker"], out["Y"])]
    out["fund_period"] = out["fund_period"].astype(object).where(out["fund_period"].notna(), None)
    for c in out.columns:
        if out[c].dtype == object and c not in ("ticker", "fund_period"):
            out[c] = out[c].astype(float)
    return out.drop(columns=["date"])


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=None)
    ap.add_argument("--src", default=None, help="기존 재무 캐시가 있는 exports 폴더(읽기 전용). 없으면 재무를 붙이지 않는다")
    ap.add_argument("--lines", nargs="+", default=list(PL.LINES))
    ap.add_argument("--cut", default=None, help="이 날짜 뒤의 봉을 버리고 만든다(미래 참조 점검)")
    ap.add_argument("--tag", default=None)
    ap.add_argument("--fund-only", action="store_true")
    ap.add_argument("--extra-cache", nargs="*", default=[], help="2부: 새로 받은 재무 캐시 폴더(들). 주면 재무를 fund_<fund-tag>.parquet 에 쓴다")
    ap.add_argument("--fund-tag", default="p2")
    args = ap.parse_args()
    data = PL.data_dir(args.data)
    out = data / "kr_panel"
    uni = PL.load_universe(data)
    uni = uni[uni["share_type"] == "common"].reset_index(drop=True)
    sfx = f"_{args.tag}" if args.tag else ""
    if not args.fund_only:
        t0 = time.time()
        allb, series = PL.load_series(data, cut=args.cut)
        print(f"종목 {len(allb)} (엔진 시계열 {len(series)}) · {time.time() - t0:.0f}s", flush=True)
        M = PL.PMarket(series)
        qc = old_q_candidates()
        for line in args.lines:
            df = build_line(line, allb, M, uni, qc, args.cut)
            df.to_parquet(out / f"feat_{line}{sfx}.parquet", index=False)
            print(f"  [{line}] {len(df)}행 · 신호일 {df['date'].nunique()} · 종목 {df['ticker'].nunique()} · {time.time() - t0:.0f}s", flush=True)
        del allb, series, M
    if args.src and not args.cut:
        pairs = set()
        for line in PL.LINES:
            fp = out / f"feat_{line}.parquet"
            if not fp.exists():
                continue
            f = pd.read_parquet(fp, columns=["ticker", "Y", "Yc"])
            pairs |= set(zip(f["ticker"], f["Y"]))
            g = f.dropna(subset=["Yc"])
            pairs |= set(zip(g["ticker"], g["Yc"].astype(int)))
        t0 = time.time()
        fund = build_fund(pairs, Path(args.src), [Path(x) for x in args.extra_cache])
        fund.to_parquet(out / (f"fund_{args.fund_tag}.parquet" if args.extra_cache else "fund.parquet"), index=False)
        f4 = fund[[f"_score_{k}" for k in ("fundamental", "altman_z", "piotroski", "gross_profit")]].notna().all(axis=1)
        print(f"재무: (종목, 회계연도) {len(fund)} · 4신호가 다 있는 것 {int(f4.sum())} · 종목 {fund['ticker'].nunique()} · {time.time() - t0:.0f}s", flush=True)
    # 신호일 × 모집단의 종목 수(수익과 무관한 개수)
    if not args.cut:
        rows = []
        for line in PL.LINES:
            fp = out / f"feat_{line}.parquet"
            if not fp.exists():
                continue
            f = pd.read_parquet(fp, columns=["ticker", "date", "dd", "eng_ok", "atr_pct", "hist5_bars", "status"])
            gate = f["eng_ok"] & (f["atr_pct"] <= 8.0)
            for T, g in f.groupby("date"):
                r = {"line": line, "date": T.strftime("%Y-%m-%d"), "n_panel": len(g), "n_gated": int(gate[g.index].sum()),
                     "hist5_bars_median": float(g["hist5_bars"].median()), "hist5_full_share": float((g["hist5_bars"] >= 1200).mean()),
                     "delisted_later": int((g["status"] == "delisted").sum())}
                for u in PL.UNIVERSES:
                    m = PL.universe_mask(g["dd"].to_numpy(), u)
                    r[f"n_{u}"] = int(m.sum())
                    r[f"g_{u}"] = int((m & gate[g.index].to_numpy()).sum())
                rows.append(r)
        pd.DataFrame(rows).to_csv(PL.EXP / "premise_panel_counts.csv", index=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
