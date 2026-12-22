#!/usr/bin/env python3
"""sigcand 1군 심화 — 살아남은 3축(장기 변동성·왜도·52주 고가 근접)의 중복성과 atr_risk 대체/보강 검증.

질문
  A. 창 길이: 같은 통계량(평균 절대수익률 mar_W, 표준편차 rvol_W)에서 창이 길수록 IC가 커지는가?
     → "ATR(14)이 너무 짧다"가 원인인지, 통계량이 달라서인지 분리.
  B. 상호 잔차: 장기 변동성을 통제하면 ATR(14)·high52_prox·skew에 정보가 남는가(반대 방향도).
  C. 합성점수 실험: 현행 가중치에서 atr_risk(14일)를 장기 변동성 점수로 **대체**/병행 **보강**했을 때
     합성 IC·상위10 엣지가 두 시장에서 같이 좋아지는가. (점수곡선은 production `atr_risk_score`를 그대로 사용 —
     입력만 250일 평균 절대수익률%로 바꿈. 곡선을 수익률에 맞춰 튜닝하지 않는다.)
  D. 왜도 해부: 큰 양(+)의 급등일(복권) 때문인가, 큰 음(−)의 급락일(충격형) 때문인가.
  E. 하위기간 안정성(전·후반).

입력: validation_panel_*_v1 + 가격 parquet + exports/sigcand_feat_price_*.parquet (재계산 없음, 변형 지표만 추가 계산)
출력: exports/sigcand_feat_vol_{KR,US}.parquet, exports/sigcand_vol_deepdive.md

Usage: python backtest/sigcand_vol_deepdive.py
"""
from __future__ import annotations

import numpy as np
import pandas as pd

import sigcand_common as C
from composite_decile_backtest import load_prices  # noqa: E402

MAR_W = (14, 30, 60, 120, 250)
RVOL_W = (20, 60, 120, 250)


def variants(close: np.ndarray, p: int) -> dict:
    out: dict = {}
    seg = close[max(0, p - 250):p + 1]
    with np.errstate(divide="ignore", invalid="ignore"):
        sr = seg[1:] / seg[:-1] - 1.0
    sr = sr[np.isfinite(sr)]
    n = len(sr)
    for w in MAR_W:
        out[f"mar_{w}"] = float(np.mean(np.abs(sr[-w:])) * 100.0) if n >= min(w, 200) else np.nan
    lr = np.log1p(sr[sr > -1.0])
    for w in RVOL_W:
        out[f"rv_{w}"] = float(np.std(lr[-w:], ddof=1) * np.sqrt(252)) if len(lr) >= min(w, 200) else np.nan
    if n >= 200:
        sd = sr.std()
        out["max_250"] = float(sr.max())
        out["min_250"] = float(sr.min())
        out["up10_250"] = float((sr > 0.10).sum())
        out["dn10_250"] = float((sr < -0.10).sum())
        # 최대 |r| 하루를 뺀 왜도 — 단일 점프 의존도
        k = int(np.argmax(np.abs(sr)))
        s2 = np.delete(sr, k)
        sd2 = s2.std()
        out["skew_ex1"] = float(np.mean((s2 - s2.mean()) ** 3) / sd2 ** 3) if sd2 > 0 else np.nan
        s120 = sr[-120:]
        sd3 = s120.std()
        out["skew_120"] = float(np.mean((s120 - s120.mean()) ** 3) / sd3 ** 3) if sd3 > 0 else np.nan
        # 분위수 왜도(Bowley) — 극단값에 둔감
        q1, q2, q3 = np.percentile(sr, [10, 50, 90])
        out["bowley_250"] = float((q3 + q1 - 2 * q2) / (q3 - q1)) if q3 > q1 else np.nan
        out["_sd"] = float(sd)
    return out


def build(market: str, panel: pd.DataFrame) -> pd.DataFrame:
    df_l, _ = load_prices(market)
    need = set(panel["ticker"].unique())
    arrs = {tk: g.sort_values("date")["adj_close"].to_numpy(float)
            for tk, g in df_l.groupby("ticker", sort=False) if tk in need}
    recs = []
    for r in panel.itertuples(index=False):
        a = arrs.get(r.ticker)
        row = {"ticker": r.ticker, "date": r.date}
        if a is not None and int(r.pos) < len(a):
            row.update(variants(a, int(r.pos)))
        recs.append(row)
    return pd.DataFrame(recs)


def line(d, col, hs=(120, 250), control=None) -> str:
    cells = []
    for h in hs:
        s = C.within_bin_ic_series(d, col, f"fwd_{h}", control) if control else C.ic_series(d, col, f"fwd_{h}")
        r = C.summarize(s)
        cells.append(C.fmt_ic(r["ic"], r["t"]))
    return " | ".join(cells)


def main() -> int:
    from screener import scoring
    L: list[str] = []

    def emit(s=""):
        print(s, flush=True)
        L.append(s)

    W = C.registry_weights()
    for market in ("KR", "US"):
        panel = C.load_panel(market)
        fp = C.EXPORTS / f"sigcand_feat_vol_{market}.parquet"
        if fp.exists():
            v = pd.read_parquet(fp)
        else:
            v = build(market, panel)
            v.to_parquet(fp, index=False)
        f1 = pd.read_parquet(C.EXPORTS / f"sigcand_feat_price_{market}.parquet")
        df = panel.merge(f1, on=["ticker", "date"], how="left").merge(v, on=["ticker", "date"], how="left")
        samples = [("US 전체(31날짜)", df)] if market == "US" else \
            [("KR 클린(11날짜)", df[df["clean"]]), ("KR 전체(28날짜, 참고)", df)]
        for label, d in samples:
            d = d.copy()
            emit(f"## {label} — n={len(d)}")
            emit("")
            # ---- A. 창 길이 ----
            emit("**A. 창 길이별 IC** (mar_W = 최근 W일 평균 |일수익률|%, rv_W = W일 로그수익률 표준편차; 참고: ATR(14)% 원값)")
            emit("")
            emit("| 지표 | 120d IC (t) | 250d IC (t) | ATR(14)% 5분위 내 120d | 〃 250d | mar_250 5분위 내 120d | 〃 250d |")
            emit("|---|---:|---:|---:|---:|---:|---:|")
            for col in ["atr_pct"] + [f"mar_{w}" for w in MAR_W] + [f"rv_{w}" for w in RVOL_W]:
                emit(f"| {col} | {line(d, col)} | {line(d, col, control='atr_pct')} | {line(d, col, control='mar_250')} |")
            emit("")
            # ---- B. 상호 잔차 ----
            emit("**B. 상호 잔차** — 행의 지표를 열의 통제변수 5분위 안에서 잰 IC (120d / 250d)")
            emit("")
            keys = ["rvol_250", "atr_pct", "high52_prox", "skew_250", "max_1m"]
            emit("| 지표 \\ 통제 | (원 IC) | " + " | ".join(keys) + " | composite_now |")
            emit("|---|---:|" + "---:|" * (len(keys) + 1))
            for a in keys:
                cells = [line(d, a).replace(" | ", " / ")]
                for b in keys:
                    cells.append("—" if a == b else line(d, a, control=b).replace(" | ", " / "))
                cells.append(line(d, a, control="composite_now").replace(" | ", " / "))
                emit(f"| {a} | " + " | ".join(cells) + " |")
            emit("")
            emit("부분 IC(순위회귀 잔차; 통제 = composite_now + 나머지 세 지표 동시):")
            emit("")
            four = ["rvol_250", "atr_pct", "high52_prox", "skew_250"]
            for a in four:
                ctr = ["composite_now"] + [x for x in four if x != a]
                cells = []
                for h in (120, 250):
                    r = C.summarize(C.partial_ic_series(d, a, f"fwd_{h}", ctr))
                    cells.append(f"{h}d {C.fmt_ic(r['ic'], r['t'])}")
                emit(f"- {a}: " + " · ".join(cells))
            emit("")
            emit("횡단면 상관(Spearman 평균): " + " · ".join(
                f"{a}×{b} {C.cross_corr(d, a, b):+.2f}" for a, b in
                [("rvol_250", "atr_pct"), ("rvol_250", "mar_250"), ("rvol_250", "ivol_250"), ("rvol_250", "high52_prox"),
                 ("rvol_250", "skew_250"), ("high52_prox", "atr_pct"), ("skew_250", "atr_pct"),
                 ("skew_250", "high52_prox"), ("skew_250", "max_250"), ("rvol_250", "composite_now"),
                 ("skew_250", "composite_now"), ("high52_prox", "composite_now")]))
            emit("")
            # ---- C. 합성점수 실험 ----
            d["_s_vol250"] = d["mar_250"].map(lambda x: scoring.atr_risk_score(x) if x == x else np.nan)
            d["_s_vol120"] = d["mar_120"].map(lambda x: scoring.atr_risk_score(x) if x == x else np.nan)
            d["_s_vol60"] = d["mar_60"].map(lambda x: scoring.atr_risk_score(x) if x == x else np.nan)
            # 왜도·52주고가 점수: 사전에 정한 선형 곡선(수익률에 맞춰 조정하지 않음)
            d["_s_skew"] = d["skew_250"].map(lambda x: scoring._piecewise(x, [(-1.0, 100), (0.0, 75), (1.0, 50), (3.0, 0)]) if x == x else np.nan)
            d["_s_h52"] = d["high52_prox"].map(lambda x: scoring._piecewise(x, [(0.2, 0), (0.9, 100)]) if x == x else np.nan)
            keys_all = C.PRICE_KEYS + C.FUND_KEYS
            no_atr = [k for k in keys_all if k != "atr_risk"]
            variants_c = {
                "현행(ATR14 0.20)": C.weighted_composite(d, W, keys_all),
                "대체: vol60 0.20": C.weighted_composite(d, W, no_atr, {"v": ("_s_vol60", 0.20)}),
                "대체: vol120 0.20": C.weighted_composite(d, W, no_atr, {"v": ("_s_vol120", 0.20)}),
                "대체: vol250 0.20": C.weighted_composite(d, W, no_atr, {"v": ("_s_vol250", 0.20)}),
                "분할: ATR14 0.10 + vol250 0.10": C.weighted_composite(d, {**W, "atr_risk": 0.10}, keys_all, {"v": ("_s_vol250", 0.10)}),
                "보강: ATR14 0.20 + vol250 0.20": C.weighted_composite(d, W, keys_all, {"v": ("_s_vol250", 0.20)}),
                "참고: ATR14 0.40(가중만 2배)": C.weighted_composite(d, {**W, "atr_risk": 0.40}, keys_all),
                "대체 vol250 0.20 + skew 0.10": C.weighted_composite(d, W, no_atr, {"v": ("_s_vol250", 0.20), "s": ("_s_skew", 0.10)}),
                "대체 vol250 0.20 + h52 0.10": C.weighted_composite(d, W, no_atr, {"v": ("_s_vol250", 0.20), "h": ("_s_h52", 0.10)}),
                "대체 vol250 0.20 + skew 0.10 + h52 0.10": C.weighted_composite(d, W, no_atr, {"v": ("_s_vol250", 0.20), "s": ("_s_skew", 0.10), "h": ("_s_h52", 0.10)}),
                "현행 + skew 0.10": C.weighted_composite(d, W, keys_all, {"s": ("_s_skew", 0.10)}),
                "현행 + h52 0.10": C.weighted_composite(d, W, keys_all, {"h": ("_s_h52", 0.10)}),
            }
            emit("**C. 합성점수 실험** (현행 레지스트리 가중치; 점수곡선 = production `atr_risk_score`에 mar_W 입력)")
            emit("")
            emit("| 합성 | 120d IC (t) | 250d IC (t) | 상위10 엣지 120d (t) | 상위10 엣지 250d (t) | 현행과의 ρ |")
            emit("|---|---:|---:|---:|---:|---:|")
            base = None
            for name, s in variants_c.items():
                d["_c"] = s
                if base is None:
                    d["_base"] = s
                    base = True
                e120, e250 = C.topn_edge(d, "_c", 120), C.topn_edge(d, "_c", 250)
                emit(f"| {name} | {line(d, '_c')} | {e120['edge']:+.1f}%p (t{e120['t']:+.1f}) | "
                     f"{e250['edge']:+.1f}%p (t{e250['t']:+.1f}) | {C.cross_corr(d, '_c', '_base'):+.2f} |")
            emit("")
            emit("단일 점수 IC: " + " · ".join(
                f"{nm} 120d {line(d, col).split(' | ')[0]} / 250d {line(d, col).split(' | ')[1]}"
                for nm, col in [("atr_risk(14) 점수", "_score_atr_risk"), ("vol250 점수", "_s_vol250"),
                                ("skew 점수", "_s_skew"), ("h52 점수", "_s_h52")]))
            emit(f"점수 포화: atr_risk(14) 점수=100 비율 {float((d['_score_atr_risk'] >= 99.99).mean()):.0%} · "
                 f"vol250 점수=100 비율 {float((d['_s_vol250'] >= 99.99).mean()):.0%} · "
                 f"mar_250 분위(10/50/90%) {d['mar_250'].quantile(.1):.2f}/{d['mar_250'].quantile(.5):.2f}/{d['mar_250'].quantile(.9):.2f} · "
                 f"ATR(14)% 분위 {d['atr_pct'].quantile(.1):.2f}/{d['atr_pct'].quantile(.5):.2f}/{d['atr_pct'].quantile(.9):.2f} · "
                 f"skew 분위 {d['skew_250'].quantile(.1):+.2f}/{d['skew_250'].quantile(.5):+.2f}/{d['skew_250'].quantile(.9):+.2f}")
            emit("")
            # ---- D. 왜도 해부 ----
            emit("**D. 왜도 해부** (120d / 250d IC; 괄호 = rvol_250 5분위 내 잔차)")
            emit("")
            emit("| 지표 | 원 IC 120d | 원 IC 250d | 잔차[rvol_250] 120d | 잔차[rvol_250] 250d |")
            emit("|---|---:|---:|---:|---:|")
            for col in ["skew_250", "skew_120", "skew_ex1", "bowley_250", "max_250", "min_250", "up10_250", "dn10_250"]:
                emit(f"| {col} | {line(d, col)} | {line(d, col, control='rvol_250')} |")
            emit("")
            # ---- E. 하위기간 ----
            dates = sorted(d["date"].unique())
            half = dates[len(dates) // 2]
            emit(f"**E. 하위기간** (전반 < {pd.Timestamp(half).date()} ≤ 후반; 250d IC)")
            emit("")
            emit("| 지표 | 전반 | 후반 | +IC 날짜 비율(전체) |")
            emit("|---|---:|---:|---:|")
            for col in ["rvol_250", "ivol_250", "atr_pct", "skew_250", "high52_prox", "composite_now"]:
                s = C.ic_series(d, col, "fwd_250")
                a, b = s[s.index < half], s[s.index >= half]
                emit(f"| {col} | {C.fmt_ic(a.mean(), C.tstat(a.values))} ({len(a)}) | "
                     f"{C.fmt_ic(b.mean(), C.tstat(b.values))} ({len(b)}) | {float((s > 0).mean()):.0%} |")
            emit("")
    (C.EXPORTS / "sigcand_vol_deepdive.md").write_text("\n".join(L) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
