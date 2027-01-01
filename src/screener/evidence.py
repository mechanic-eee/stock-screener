"""What the sidebar says about each indicator: subject group, test result, suggested weight, investing styles.

The numbers are copied by script from backtest/options_eval.py (exports/options_results.json).
Definitions, curves, grading rules and the styles were fixed before the test and are not to be
retuned on its results: docs/월가-지표-옵션-2026-12-23.md. Only the app reads this module; the
daily scan, recommend and to_watchlist keep using the registry weights.
"""
from __future__ import annotations

from typing import Mapping, NamedTuple, Optional

from .filters.base import get, optional_filters
from .models import Filter

# --------------------------------------------------------------------------- subjects
_GROUPS: list[tuple[str, list[str]]] = [
    ("💎 수익성·퀄리티", ["fundamental", "piotroski", "gross_profit", "roic", "cfo_assets"]),
    ("🛟 재무 안전", ["altman_z", "interest_cover", "cash_runway", "share_issuance"]),
    ("🏷️ 가치 (싼가)", ["earnings_yield", "cfo_yield", "psr", "valuation"]),
    ("🌱 성장", ["rev_growth", "margin_trend", "rule40"]),
    ("📈 추세·모멘텀", ["mom_12_1", "high52", "vcp_contraction", "macd_cross", "rsi", "bollinger"]),
    ("🌊 변동성·위험", ["atr_risk", "long_vol", "max_ret", "skewness", "beta"]),
    ("🤝 수급", ["short_interest"]),
    ("📰 뉴스·일정", ["news", "catalyst"]),
    ("⚪ 효과 없음으로 확인", ["trend_template", "updown_vol", "relative_strength", "weekly_macd",
                          "moving_average", "obv_accumulation", "volume_surge", "accruals"]),
]
USELESS_GROUP = _GROUPS[-1][0]
CORE = ("fundamental", "piotroski", "atr_risk", "altman_z", "gross_profit")     # the validated five
SUGGESTED_WEIGHT = 0.10


def look_groups() -> list[tuple[str, list[Filter]]]:
    """Registered optional filters by what they look at; unlisted ones come last so none is lost."""
    by_key = {f.key: f for f in optional_filters()}
    out = [(title, [by_key.pop(k) for k in keys if k in by_key]) for title, keys in _GROUPS]
    return [g for g in out if g[1]] + ([("기타", list(by_key.values()))] if by_key else [])


def suggested_weight(flt: Filter) -> float:
    """Slider start value in the app. The registry weight, or 0.10 where that is 0, so that ticking
    an option moves the ranking; indicators that tested useless in both markets stay at 0."""
    useless = flt.key in dict(_GROUPS)[USELESS_GROUP]
    return float(flt.weight) if flt.weight > 0 or flt.is_bonus or useless else SUGGESTED_WEIGHT


# --------------------------------------------------------------------------- test results
# code -> (mark, word, sentence)
GRADES = {
    "good": ("🟢", "유효", "기본 모델에 없는 정보가 있었고 2025년 이후에도 통했습니다"),
    "dup": ("🔁", "다른 지표와 겹침", "혼자서는 통하지만 기본 모델에 이미 들어 있는 정보입니다"),
    "faded": ("🟡", "약함", "2024년까지는 통했지만 2025년 이후에는 기본 모델에 보탬이 되지 않았습니다"),
    "weak": ("🟡", "약함", "방향은 맞지만 우연과 구분하기 어렵습니다"),
    "none": ("⚪", "효과 없음", "이후 수익 순위를 가려내지 못했습니다"),
    "reverse": ("⚪", "효과 없음", "오히려 반대였습니다: 점수가 높은 종목이 더 나빴습니다"),
    "turned": ("⚪", "효과 없음", "2024년까지는 오히려 반대였고, 2025년 이후에는 통했습니다"),
    "na": ("❔", "시험 못 함", "과거 자료가 없어 시험하지 못했습니다"),
}
# key -> (KR, US), each (code, rank correlation with the return 120 / 250 trading days later)
EVIDENCE: dict[str, tuple] = {
    "roic": (("good", 0.14, 0.14), ("faded", 0.09, 0.10)),
    "cfo_assets": (("dup", 0.11, 0.11), ("faded", 0.14, 0.16)),
    "interest_cover": (("good", 0.12, 0.14), ("faded", 0.06, 0.07)),
    "cash_runway": (("dup", 0.09, 0.10), ("good", 0.15, 0.17)),
    "earnings_yield": (("good", 0.16, 0.17), ("faded", 0.10, 0.11)),
    "psr": (("good", 0.13, 0.14), ("faded", 0.12, 0.14)),
    "cfo_yield": (("good", 0.15, 0.14), ("faded", 0.13, 0.15)),
    "rev_growth": (("weak", 0.05, 0.04), ("none", -0.03, -0.03)),
    "margin_trend": (("weak", 0.06, 0.05), ("none", 0.01, -0.00)),
    "rule40": (("dup", 0.09, 0.08), ("faded", 0.06, 0.08)),
    "mom_12_1": (("weak", 0.05, 0.02), ("weak", 0.04, 0.05)),
    "trend_template": (("reverse", -0.06, -0.07), ("none", -0.01, 0.01)),
    "updown_vol": (("reverse", -0.12, -0.10), ("reverse", -0.05, -0.05)),
    "beta": (("weak", 0.10, 0.09), ("none", 0.01, -0.00)),
    "max_ret": (("good", 0.14, 0.14), ("faded", 0.10, 0.11)),
    "long_vol": (("good", 0.19, 0.21), ("good", 0.14, 0.15)),
    "skewness": (("good", 0.11, 0.08), ("good", 0.10, 0.11)),
    "high52": (("faded", 0.08, 0.11), ("faded", 0.11, 0.12)),
    "valuation": (("good", 0.14, 0.15), ("weak", 0.08, 0.09)),
    "fundamental": (("faded", 0.12, 0.13), ("turned", -0.05, -0.06)),
    "piotroski": (("good", 0.12, 0.11), ("faded", 0.06, 0.07)),
    "atr_risk": (("good", 0.15, 0.16), ("faded", 0.14, 0.16)),
    "altman_z": (("dup", 0.07, 0.07), ("dup", 0.07, 0.09)),
    "gross_profit": (("faded", 0.12, 0.13), ("faded", 0.11, 0.15)),
    "share_issuance": (("na",), ("faded", 0.13, 0.15)),
    "vcp_contraction": (("none", -0.04, -0.03), ("weak", 0.04, 0.03)),
    "relative_strength": (("reverse", -0.06, -0.03), ("none", 0.00, 0.01)),
    "weekly_macd": (("reverse", -0.08, -0.05), ("none", -0.01, 0.01)),
    "macd_cross": (("none", -0.02, -0.03), ("weak", 0.02, 0.01)),
    "rsi": (("faded", 0.09, 0.07), ("none", -0.00, -0.01)),
    "bollinger": (("weak", 0.06, 0.05), ("none", 0.00, -0.00)),
    "moving_average": (("none", -0.05, -0.01), ("none", 0.01, 0.01)),
    "obv_accumulation": (("reverse", -0.12, -0.12), ("reverse", -0.03, -0.03)),
    "volume_surge": (("reverse", -0.04, -0.07), ("reverse", -0.03, -0.03)),
    "accruals": (("none", -0.02, -0.02), ("none", -0.02, -0.05)),
}
LEGEND = ("이름 앞 표시 = 과거 시험 결과, 왼쪽이 한국·오른쪽이 미국  \n"
          "🟢 유효 · 🟡 약함 · 🔁 기본 모델과 겹침 · ⚪ 효과 없음 · ❔ 시험 못 함  \n"
          "⭐ = 기본 모델에 든 지표. 물음표에 마우스를 올리면 뜻과 숫자가 나옵니다.")


def _results(key: str) -> tuple:
    return EVIDENCE.get(key, (("na",), ("na",)))


def label(flt: Filter) -> str:
    """'🟢🟡 ⭐ 피오트로스키 F' — marks = KR then US, star = part of the validated model."""
    kr, us = _results(flt.key)
    return f"{GRADES[kr[0]][0]}{GRADES[us[0]][0]} {'⭐ ' if flt.key in CORE else ''}{flt.label}"


def explain(flt: Filter) -> str:
    """Tooltip: what the indicator is, then what the test said in each market."""
    lines = [flt.description, "", "**과거 시험** (예측력: 점수 순위와 이후 수익 순위가 맞은 정도. 0 = 동전 던지기, 0.1 = 쓸 만함)"]
    for name, res in zip(("한국", "미국"), _results(flt.key)):
        mark, word, why = GRADES[res[0]]
        nums = f" (120일 {res[1] + 0:+.2f}, 250일 {res[2] + 0:+.2f})" if len(res) > 1 else ""
        lines.append(f"- {name} {mark} **{word}**{nums}: {why}.")
    if flt.key in CORE:
        lines.append("\n⭐ 낱개 성적이 아니라 **다섯을 합친 점수**가 검증 대상입니다. 과거에 더 좋아 보이던 비중 조합들은 "
                     "2025년 이후 시험에서 지금 비중을 넘지 못했습니다.")
    return "\n".join(lines)


# --------------------------------------------------------------------------- styles
class Record(NamedTuple):
    """One market. Predictive power = mean rank correlation over the horizons, on the names both
    the style and the default model could score. `crash` (share down 50% or more) and `median`
    return: top 50 per date after 250 days, in %. US medians are only ever shown as differences."""
    power: float
    base_power: float
    power_2025: float
    base_power_2025: float
    crash: float
    median: float


class Style(NamedTuple):
    name: str
    who: str
    weights: Mapping[str, float]
    record: Mapping[str, Record]


DEFAULT, CUSTOM, BASE_WEIGHT = "기본 모델", "직접 고르기", 0.10
STYLES: list[Style] = [
    Style(DEFAULT, "이 스크리너의 일일 알림·추천과 같은 점수. 재무가 튼튼하고 차분한 폭락주를 앞에 놓는다",
          {"fundamental": .25, "piotroski": .20, "atr_risk": .20, "altman_z": .18, "gross_profit": .10},
          {"KR": Record(0.1598, 0.1598, 0.0048, 0.0048, 3.5, -0.6), "US": Record(0.0809, 0.0809, 0.1160, 0.1160, 15.1, -1.5)}),
    Style("퀄리티형", "AQR과 MSCI Quality 지수처럼 꾸준히 잘 벌고 빚 걱정이 적은 회사를 고른다",
          {"gross_profit": .20, "roic": .20, "cfo_assets": .20, "altman_z": .15, "interest_cover": .15, "margin_trend": .10},
          {"KR": Record(0.1503, 0.1594, 0.0108, 0.0054, 2.7, -5.2), "US": Record(0.1477, 0.0919, 0.0419, 0.0955, 14.1, 2.0)}),
    Style("마법공식형", "조엘 그린블라트의 책 그대로: 자본수익률이 높은 회사를 이익에 비해 싸게 산다",
          {"earnings_yield": .50, "roic": .50},
          {"KR": Record(0.1541, 0.1594, 0.0514, -0.0002, 1.8, -1.8), "US": Record(0.1291, 0.0870, 0.0402, 0.0738, 13.8, 5.1)}),
    Style("딥밸류형", "벤저민 그레이엄과 세스 클라만처럼 자산·현금에 비해 헐값이면서 부도 위험은 낮은 회사를 산다",
          {"valuation": .30, "cfo_yield": .25, "psr": .15, "altman_z": .15, "interest_cover": .15},
          {"KR": Record(0.1736, 0.1645, 0.0833, 0.0030, 1.8, -3.9), "US": Record(0.1401, 0.0765, 0.0614, 0.0908, 13.8, 7.4)}),
    Style("저위험형", "저변동성 펀드처럼 덜 출렁이는 종목만 고른다. 재무는 보지 않는다",
          {"long_vol": .40, "beta": .20, "atr_risk": .20, "max_ret": .20},
          {"KR": Record(0.2181, 0.1598, 0.0490, 0.0048, 0.9, 0.0), "US": Record(0.1377, 0.0809, 0.0660, 0.1160, 8.1, -0.5)}),
    Style("추세 전환형", "윌리엄 오닐과 마크 미너비니처럼 이미 돌아서 오르는 종목을 따라간다",
          {"trend_template": .40, "mom_12_1": .20, "high52": .20, "updown_vol": .20},
          {"KR": Record(-0.0328, 0.1598, 0.0088, 0.0048, 7.1, -12.4), "US": Record(0.0251, 0.0809, -0.0206, 0.1160, 17.1, 2.0)}),
    Style("성장형", "피터 린치처럼 매출이 늘고 이익률이 좋아지는데 이자 부담은 작은 회사를 찾는다",
          {"rev_growth": .35, "interest_cover": .25, "rule40": .20, "margin_trend": .20},
          {"KR": Record(0.1031, 0.1707, -0.0109, 0.0070, 5.3, -5.4), "US": Record(0.0293, 0.0875, 0.0176, 0.0928, 19.8, -0.1)}),
]


def styles() -> list[Style]:
    """Styles whose indicators are all registered (a stale deploy may lack the newest filters)."""
    known = {f.key for f in optional_filters()}
    return [s for s in STYLES if known.issuperset(s.weights)]


def style(name: Optional[str]) -> Optional[Style]:
    return next((s for s in styles() if s.name == name), None)


def match_style(weights_on: Mapping[str, float], base_weight: float = BASE_WEIGHT) -> str:
    """Name of the style these ticked indicators and weights amount to, else '직접 고르기'."""
    for s in styles():
        if set(s.weights) == set(weights_on) and abs(base_weight - BASE_WEIGHT) < 1e-9 \
                and all(abs(s.weights[k] - w) < 1e-9 for k, w in weights_on.items()):
            return s.name
    return CUSTOM


def _word(diff: float) -> str:
    """Pre-registered rule: 0.02 of predictive power is a difference, less is not."""
    return "나음" if diff >= .02 else "나쁨" if diff <= -.02 else "비슷"


def style_line(s: Style, full: bool = True) -> str:
    """The style's measured record against the default model, one line per market (markdown).

    Every number stands next to the period it belongs to. `full` adds what the top 50 did."""
    def n(x):
        return f"{round(x, 2) + 0:.2f}"                       # + 0: no '-0.00'
    out = []
    for mk, name in (("KR", "한국"), ("US", "미국")):
        r, base = s.record.get(mk), STYLES[0].record[mk]
        if r is None:
            out.append(f"**{name}** ❔ 시험 못 함 (과거 시가총액 자료 없음)")
        elif s.name == DEFAULT:
            out.append(f"**{name}** 예측력 2024년까지 {n(r.power)}, 2025년 이후 {n(r.power_2025)}")
        else:
            then, now = _word(r.power - r.base_power), _word(r.power_2025 - r.base_power_2025)
            mark = ("🔴" if then == "나쁨" else "🟡" if now == "나쁨" else "🟢" if "나음" in (then, now) else "⚪")
            than = "기본과" if then == "비슷" else "기본보다"
            line = (f"**{name}** {mark} 2024년까지 {than} {then} (예측력 {n(r.power)}, 기본 {n(r.base_power)}), "
                    f"2025년 이후 {now} ({n(r.power_2025)}, 기본 {n(r.base_power_2025)})")
            if full:
                line += (f" · 2024년까지 상위 50종목의 1년 뒤 수익은 중앙값이 기본보다 {r.median - base.median:+.1f}%p, "
                         f"반토막 비율은 {r.crash:.0f}% (기본 {base.crash:.0f}%)")
            out.append(line)
    return "  \n".join(out)


# --------------------------------------------------------------------------- data on hand
# options read from the sidecar columns added 2026-12: (which bundle, field)
_NEW_COLUMNS = {"roic": ("fund", "roic"), "cfo_assets": ("fund", "cfo_assets"), "interest_cover": ("fund", "interest_cover"),
                "cash_runway": ("fund", "cfo_assets"), "margin_trend": ("fund", "op_margin_chg"),
                "earnings_yield": ("val", "earnings_yield"), "psr": ("val", "psr"), "cfo_yield": ("val", "cfo_yield")}


def filled(fundamentals: Mapping, valuations: Mapping) -> dict[str, float]:
    """Share of the loaded companies that have a figure, for the options on the 2026-12 columns.

    0 = the snapshot was written before the columns existed. The nightly scan fills them over its
    next three runs; until then the app says '데이터 준비 중'."""
    bundles = {"fund": list(fundamentals.values()), "val": list(valuations.values())}
    return {k: sum(getattr(b, field, None) is not None for b in bundles[src]) / max(1, len(bundles[src]))
            for k, (src, field) in _NEW_COLUMNS.items()}


def thin_data(row: Mapping, weights_on: Mapping[str, float]) -> bool:
    """True when a result row lacks figures for half of the ticked weight or more.

    Such a row is scored on what little is left (often only the drawdown) and would float to the
    top; the app lists it below the ranked names. The styles were tested under the same rule."""
    total = sum(weights_on.values())
    lost = sum(w for k, w in weights_on.items() if get(k).label in set(row.get("_missing") or ()))
    return total > 0 and lost >= total / 2 - 1e-9


# --------------------------------------------------------------------------- exit rules
# What the account-level tests of 2027-01 said about the exit rules, shown as help texts next to the
# stop, take-profit, trailing and account-heat controls (docs/분기-리뷰-검증-종합-2027-01-01.md §4, §6).
# Wording only: no rule reads these. The bracket chart repeats the first two in its preset tooltips
# (tests/test_bracket_chart.py compares the sentences).
STOP_NOTE = ("2.5×ATR 손절은 1년 안에 열에 여덟이 발동했습니다(두 시장 모두 77~80%). "
             "종목을 잘못 골라서가 아니라 손절 폭과 보유 기간의 산수입니다. 우연히 오르내리는 종목도 같은 비율로 닿습니다. "
             "손절은 평균 수익을 높이지 않고 최악의 손실을 줄입니다.")
HALF_TP_NOTE = "+2R에 절반을 파는 방식은 수익을 조금 낮추고 낙폭을 5~8%p 줄였습니다. 흔들림을 줄이는 장치입니다."
TRAIL_NOTE = "+2R 뒤 트레일링은 검증에서 수익을 낮췄습니다(2027-01)."
HEAT_NOTE = "오른 종목의 평가이익도 위험으로 잡힙니다. 손절가를 올리면 줄어듭니다."
