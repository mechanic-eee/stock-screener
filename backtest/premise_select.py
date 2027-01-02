#!/usr/bin/env python3
"""premise_select.py — 전제 검증(한국 1부): 선택 효과의 크기(측정이고 판정에는 쓰지 않는다). 사전 등록 §7-6.

  python backtest/premise_select.py --data <큰 자료 폴더>

같은 모집단 안에서 두 묶음의 이후 수익을 신호일마다 견준다(동일가중, 신호일 평균 → 달 단위 → 평균과 범위).
  1. 기존 시세 파일에 있던 종목 / 없던 종목(2026년 시총 1,000억 원 미만이라 빠졌던 종목) — 앞선 검증의 미래 참조 크기
  2. 실제 5년 고가로만 폭락인 종목 / 기존 정의(2021-04 이후)로도 폭락인 종목 — 이력이 짧았던 영향
  3. 나중에 상장폐지된 종목 / 나머지
  4. 상장한 지 5년이 안 된 종목(5년 창의 봉이 1,200개 미만) / 나머지
목표: 종가 기준 250거래일 수익(c2c_250), 운영 출구의 R(op_R, 풀에서), 손절 비율.

출력: exports/premise_select.csv
"""
from __future__ import annotations

import argparse

import numpy as np
import pandas as pd

import premise_lib as PL
from premise_lib import AL


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=None)
    args = ap.parse_args()
    data = PL.data_dir(args.data)
    rows = []
    dl = []
    for line in PL.LINES:
        f = PL.load_feat(data, line, with_fund=False, with_tgt=True)
        f["line"] = line
        f["in_old"] = f["in_old_live"] | f["in_old_delisted"]
        f["young"] = f["hist5_bars"] < 1200
        f["deli"] = f["status"] == "delisted"
        f["true_only"] = (f["dd"] >= 50) & f["dd_old"].notna() & (f["dd_old"] < 50)
        f["both_def"] = (f["dd"] >= 50) & (f["dd_old"] >= 50)
        dl.append(f)
    F = pd.concat(dl, ignore_index=True)
    F["month"] = PL.month_key(F["date"])
    dd = F["dd"].to_numpy()
    comps = [("기존 파일에 없던 종목 − 있던 종목", ~F["in_old"].to_numpy(), F["in_old"].to_numpy(), list(PL.UNIVERSES)),
             ("실제 5년으로만 폭락 − 두 정의 모두 폭락", F["true_only"].to_numpy(), F["both_def"].to_numpy(), ["U50"]),
             ("나중에 상폐된 종목 − 나머지", F["deli"].to_numpy(), ~F["deli"].to_numpy(), list(PL.UNIVERSES)),
             ("상장 5년 미만 − 나머지", F["young"].to_numpy(), ~F["young"].to_numpy(), list(PL.UNIVERSES))]
    targets = [("c2c_250", "panel", "종가 기준 250거래일 수익"), ("c2c_60", "panel", "종가 기준 60거래일 수익"),
               ("op_R", "gated", "운영 출구 R"), ("hold_R", "gated", "손절 없는 R"), ("p_stop_2.5", "gated", "250거래일 안 손절")]
    for name, ma, mb, us in comps:
        for u in us:
            um = PL.universe_mask(dd, u)
            for col, pool, label in targets:
                base = um & np.isfinite(F[col].to_numpy(dtype=float))
                if pool == "gated":
                    base &= F["gate"].to_numpy() & (F["p_complete"].to_numpy() == 1.0)
                for per, pm in (("전체", np.ones(len(F), dtype=bool)), ("앞", F["front"].to_numpy()), ("뒤", ~F["front"].to_numpy())):
                    m = base & pm
                    a = F[m & ma].groupby(["line", "date"])[col].mean()
                    b = F[m & mb].groupby(["line", "date"])[col].mean()
                    na = F[m & ma].groupby(["line", "date"]).size()
                    x = pd.concat([a.rename("a"), b.rename("b"), na.rename("na")], axis=1).dropna(subset=["a", "b"]).reset_index()
                    x = x[x["na"] >= 5]
                    if x.empty:
                        continue
                    x["month"] = PL.month_key(x["date"])
                    g = x.groupby("month")[["a", "b"]].mean().sort_index()
                    d = (g["a"] - g["b"]).to_numpy()
                    rows.append({"compare": name, "universe": u, "target": label, "period": per, "a_mean": float(g["a"].mean()),
                                 "b_mean": float(g["b"].mean()), **AL.boot_mean(d), "share_pos": float((d > 0).mean()),
                                 "a_names_per_date": float(x["na"].mean()), "a_rows": int((m & ma).sum()), "b_rows": int((m & mb).sum())})
    out = pd.DataFrame(rows)
    out.round(5).to_csv(PL.EXP / "premise_select.csv", index=False)
    pd.set_option("display.width", 250)
    print(out[(out["period"] == "전체") & (out["target"].isin(["종가 기준 250거래일 수익", "운영 출구 R"]))].round(3).to_string(index=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
