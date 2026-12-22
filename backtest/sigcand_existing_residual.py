#!/usr/bin/env python3
"""sigcand 진단 — **기존 신호**가 현행 합성점수 5분위 안에서 갖는 잔차 IC.

사전 등록 기준 ②(합성 5분위 내 잔차 t≥2)가 '새 정보'와 '이미 있는 축의 가중 부족'을 구분하는지 확인한다.
기존 신호 자신이 ②를 통과하면, ②만으로는 직교성을 말할 수 없다(그 축의 가중이 낮다는 뜻).

출력: exports/sigcand_existing_residual.md
Usage: python backtest/sigcand_existing_residual.py
"""
from __future__ import annotations

import sigcand_common as C


def main() -> int:
    L: list[str] = []

    def emit(s=""):
        print(s, flush=True)
        L.append(s)

    W = C.registry_weights()
    for market in ("KR", "US"):
        p = C.load_panel(market)
        d = p[p["clean"]]
        emit(f"### {'KR 클린(11날짜)' if market == 'KR' else 'US 전체(31날짜)'}")
        emit("")
        emit("| 기존 신호 | 현행 가중 | 원 IC 120d / 250d | 합성 5분위 내 잔차 120d / 250d | 합성과의 ρ |")
        emit("|---|---:|---:|---:|---:|")
        for k in C.PRICE_KEYS + C.FUND_KEYS:
            col = f"_score_{k}"
            if d[col].notna().sum() < 50:
                continue
            raw = " / ".join(C.fmt_ic(*[C.summarize(C.ic_series(d, col, f"fwd_{h}"))[x] for x in ("ic", "t")]) for h in (120, 250))
            res = " / ".join(C.fmt_ic(*[C.summarize(C.within_bin_ic_series(d, col, f"fwd_{h}", "composite_now"))[x] for x in ("ic", "t")]) for h in (120, 250))
            emit(f"| {k} | {W.get(k, 0):.2f} | {raw} | {res} | {C.cross_corr(d, col, 'composite_now'):+.2f} |")
        emit("")
    (C.EXPORTS / "sigcand_existing_residual.md").write_text("\n".join(L) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
