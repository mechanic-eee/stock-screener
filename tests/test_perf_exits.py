"""성과 › 출구 규칙 시험 보기(screener/ui/desk/perf_exits.py) — 네트워크 없음.  python tests/test_perf_exits.py

화면은 exports/exit_rules_summary.json을 옮겨 적기만 한다. 여기서는 (1) 지어낸 작은 요약으로 글자가 맞게 나오는지,
(2) 저장소에 든 실제 요약 파일에 화면이 읽는 칸이 다 있는지를 본다.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _trading_helpers import run  # noqa: E402

from screener.ui.desk import perf_exits as P  # noqa: E402


def cell(mean, p5, out=None, held=100.0, trigger=None, vs=None):
    c = {"mean": mean, "p5": p5, "out_rate": out or 0.0, "held": held}
    if trigger is not None:
        c["trigger_rate"] = trigger
    if vs:
        c["vs_ref"] = vs
    return c


def summary():
    """지어낸 요약: 규칙 둘(손절 없음 H0, 현행 S25), 시장 둘, 기간 둘."""
    def arm(label, kr, us, kr_oos=None, us_oos=None):
        return {"label": label, "KR": {"IS": {"h250": kr}, "OOS": {"h120": kr_oos or kr}}, "US": {"IS": {"h250": us}, "OOS": {"h120": us_oos or us}}}

    far = {"ref": "S25", "mean": 0.06, "ci_lo": 0.02, "ci_hi": 0.10, "t": 2.6}        # 구간이 0을 벗어나고 t도 크다
    thin = {"ref": "S25", "mean": 0.05, "ci_lo": 0.01, "ci_hi": 0.09, "t": 1.7}       # 구간은 벗어났지만 t가 작다
    wide = {"ref": "S25", "mean": -0.011, "ci_lo": -0.10, "ci_hi": 0.08, "t": -0.3}
    few = {"ref": "S25", "mean": 0.013, "ci_lo": None, "ci_hi": None, "t": 0.3}        # 날짜가 적어 구간을 내지 않았다
    e1 = {"takeaway": "손절 거리는 그대로 둔다.", "detail": "자세한 설명.", "verdict": {"criteria": {"S40": {"pass": False}}, "h0_vs_s25": {"pass": False}, "decision": "유지"},
          "variants": {"H0": arm("손절 없음", cell(0.11, -0.41, vs=far), cell(0.023, -0.69, vs=wide), cell(0.05, -0.3, vs=few), cell(0.04, -0.5, vs=thin)),
                       "S25": arm("2.5×ATR 종가 손절", cell(0.054, -0.18, 0.77, 96, 0.77), cell(0.034, -0.23, 0.80, 87, 0.80))}}
    return {"main": {"N": 30, "horizon": {"IS": 250, "OOS": 120}}, "caveats": ["미국은 생존 종목만"],
            "coverage": [{"market": "KR", "sample": "IS", "N": 30, "dates_used": 11, "first_date": "2022-06-30", "last_date": "2024-12-31"},
                         {"market": "US", "sample": "IS", "N": 30, "dates_used": 25, "first_date": "2018-06-29", "last_date": "2024-12-31"},
                         {"market": "KR", "sample": "IS", "N": 15, "dates_used": 9, "first_date": "2023-01-01", "last_date": "2024-01-01"}],
            "gap_losses": [{"market": "KR", "sample": "IS", "N": 30, "arm": "S25", "loss_r_mean": -1.204},
                           {"market": "US", "sample": "IS", "N": 30, "arm": "S25", "loss_r_mean": -1.28},
                           {"market": "US", "sample": "IS", "N": 30, "arm": "S25_TOUCH", "loss_r_mean": -1.09}],
            "experiments": {"E1": e1}}


def test_tiles_say_what_the_file_says():
    h = P.tiles_html({**summary(), "experiments": {**summary()["experiments"], "E2": {"variants": {}}, "E3": {"variants": {}}, "E4": {"variants": {}}}})
    assert "기본값 그대로" in h and "넘은 변경 0건" in h
    assert "한국 77% · 미국 80%" in h                         # 지금 손절의 1년 발동률
    assert "한국 −18% · 미국 −23%" in h and "한국 −41% · 미국 −69%" in h      # 가장 나쁜 5%: 손절 있음 / 없음
    assert "한국 1.2R · 미국 1.3R" in h                        # 종가 기준 손절 한 번의 실제 손실(다른 규칙의 값은 섞이지 않는다)


def test_tiles_count_changes_that_passed_the_preset_bar():
    d = summary()
    d["experiments"] = {e: {"variants": {}} for e in P.TITLES} | {"E1": d["experiments"]["E1"]}
    d["experiments"]["E1"]["verdict"]["criteria"]["S40"]["pass"] = True
    assert "바꿀 후보 1건" in P.tiles_html(d)


def test_table_calls_a_difference_only_when_interval_and_t_agree():
    h = P.table_html(summary(), "E1", "IS")
    kr, us = h.split("</td>")[1], h.split("</td>")[2]           # 첫 줄(손절 없음)의 한국·미국 칸
    assert "평균 +11.0%" in kr and "가장 나쁜 5% −41%" in kr and "2.5×ATR 종가 손절 대비 +6.0%p · 이 기간에서는 차이가 보임" in kr
    assert "평균 +2.3%" in us and "대비 −1.1%p · 구분 안 됨" in us
    assert "손절로 끝남" not in kr                              # 손절이 없는 규칙에는 발동률을 적지 않는다
    row2 = h.split("<tr>")[3]
    assert "손절로 끝남 77%" in row2 and "평균 96일 보유" in row2 and "대비" not in row2      # 기준 규칙 자신은 비교 문장이 없다
    oos = P.table_html(summary(), "E1", "OOS")
    assert "날짜가 적어 판정하지 않음" in oos                   # 구간이 없는 기간
    assert "+5.0%p · 구분 안 됨" in oos                         # 구간은 0을 벗어났어도 t가 작으면 차이라고 하지 않는다


def test_table_survives_a_missing_market():
    d = summary()
    del d["experiments"]["E1"]["variants"]["H0"]["US"]
    assert "자료 없음" in P.table_html(d, "E1", "IS")


def test_dates_line_uses_the_main_ranking_size_only():
    assert P._dates(summary(), "IS") == "한국 11개 날짜(2022-06 ~ 2024-12) · 미국 25개 날짜(2018-06 ~ 2024-12)"
    assert P._dates(summary(), "OOS") == ""


def test_committed_summary_has_what_the_screen_reads():
    """저장소의 실제 결과 파일: 네 실험 모두 한 줄 결론이 있고, 두 기간 표와 요약 칸이 숫자로 채워진다."""
    d = json.loads(P.SUMMARY.read_text(encoding="utf-8"))
    for e in P.TITLES:
        x = d["experiments"][e]
        assert x["takeaway"].strip() and x["variants"], e
        for sample in P.SAMPLES.values():
            h = P.table_html(d, e, sample)
            assert h.count("<tr>") == len(x["variants"]) + 1 and "자료 없음" not in h and "평균 —" not in h, (e, sample)
    tiles = P.tiles_html(d)
    assert "—" not in tiles and "기본값 그대로" in tiles, tiles
    assert all(P._dates(d, s) for s in P.SAMPLES.values())
    assert (P.ROOT / "docs" / "출구-규칙-백테스트-2026-12-29.md").exists() and P.REPORT_URL.endswith("docs/출구-규칙-백테스트-2026-12-29.md")


if __name__ == "__main__":
    run(globals(), "성과 › 출구 규칙 시험 보기")
