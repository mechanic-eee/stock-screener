"""0-100 scoring curves, ported from the predecessor project's PRD §5.

Each gate factor is both a pass/fail filter and a continuous score. These
helpers encode the PRD's non-linear mappings (drawdown bell curve, MACD age
decay, volume zones) plus simple monotonic curves for the extra indicators.
"""
from __future__ import annotations


def _piecewise(x: float, points: list[tuple[float, float]]) -> float:
    """Linear interpolation across (x, y) breakpoints (points sorted by x)."""
    if x <= points[0][0]:
        return points[0][1]
    if x >= points[-1][0]:
        return points[-1][1]
    for (x0, y0), (x1, y1) in zip(points, points[1:]):
        if x0 <= x <= x1:
            if x1 == x0:
                return y1
            t = (x - x0) / (x1 - x0)
            return y0 + t * (y1 - y0)
    return points[-1][1]


def drawdown_score(drop_pct: float) -> float:
    """Bell curve peaking at 65-80% drawdown (PRD §5 price gate scorer).

    `drop_pct` is a positive number (e.g. 82 means -82% from the high).
    """
    if drop_pct < 50:
        return 0.0
    if drop_pct > 95:
        return 0.0  # delisting-risk zone
    return _piecewise(drop_pct, [
        (50, 50), (65, 100), (80, 70), (90, 20), (95, 0),
    ])


def macd_score(age_days: int, is_zero_cross: bool) -> float:
    """Fresher cross scores higher; zero-line cross gets a +10 bonus."""
    base = max(0.0, 100.0 - 20.0 * (age_days - 1))
    bonus = 10.0 if is_zero_cross else 0.0
    return min(100.0, base + bonus)


def volume_score(ratio: float) -> float:
    """Volume confirmation zones; >=10x flagged as possible manipulation."""
    if ratio < 1.5:
        return 0.0
    if ratio >= 10.0:
        return 50.0
    return _piecewise(ratio, [
        (1.5, 50), (3, 100), (5, 100), (10, 80),
    ])


def rsi_score(rsi: float, threshold: float, oversold: bool) -> float:
    """Oversold: deeper below threshold scores higher (and vice-versa)."""
    if oversold:
        # rsi 0 -> 100, threshold -> 50, 100 -> 0
        return _piecewise(rsi, [(0, 100), (threshold, 50), (100, 0)])
    return _piecewise(rsi, [(0, 0), (threshold, 50), (100, 100)])


def bollinger_score(pctb: float, lower_mode: bool) -> float:
    """Lower-band mode: closer to/below lower band scores higher."""
    if lower_mode:
        return _piecewise(pctb, [(-0.5, 100), (0, 100), (0.5, 50), (1.0, 0)])
    return _piecewise(pctb, [(0, 0), (0.5, 50), (1.0, 100), (1.5, 100)])


def linear(x: float, x0: float, x1: float, y0: float = 0.0, y1: float = 100.0) -> float:
    return _piecewise(x, [(x0, y0), (x1, y1)])


def piotroski_score(f_score: float) -> float:
    """Piotroski F-score (0-9 financial-strength signals) -> 0-100, linear."""
    return _piecewise(f_score, [(0, 0), (9, 100)])


def altman_z_score(z: float) -> float:
    """Altman Z'' (emerging-market/non-manufacturing) distance from bankruptcy.

    Distress zone Z'' < 1.1 -> 0; grey 1.1-2.6; safe Z'' >= 2.6 -> 100. Linear
    between. Higher = farther from default = better survival odds for a fallen name.
    """
    return _piecewise(z, [(1.1, 0), (2.6, 100)])


def accruals_score(accrual_ratio: float) -> float:
    """Earnings quality from accruals = (NI - CFO)/assets. Cash-backed earnings
    (negative accruals) score high; high accruals (possible earnings mirage on a
    'turnaround') score low. -10% -> 100, 0 -> 60, +10% -> 0."""
    return _piecewise(accrual_ratio, [(-0.10, 100), (0.0, 60), (0.10, 0)])


def gross_profitability_score(gp_to_assets: float) -> float:
    """Novy-Marx gross profitability = gross profit / assets. The cleanest
    quality line (separates a temporarily cheap good business from a dying one).
    0 -> 0, 15% -> 50, 33%+ -> 100."""
    return _piecewise(gp_to_assets, [(0.0, 0), (0.15, 50), (0.33, 100)])


def share_issuance_score(change_yoy: float) -> float:
    """Shares-outstanding YoY change. Buybacks (shares shrinking) score high,
    dilution (issuing stock to survive a fall) scores low. -10% -> 100, 0 -> 60,
    +20% -> 0."""
    return _piecewise(change_yoy, [(-0.10, 100), (0.0, 60), (0.20, 0)])


def atr_risk_score(atr_pct: float) -> float:
    """Tradeability/risk from daily volatility (ATR as % of price).

    Higher score = calmer, more sizable name; lower = a wild 'lottery ticket'
    falling knife where equal-weight buying blows up position risk. Tight (<=2%)
    -> 100, extreme (>=15%) -> 0. Informational by default (filter weight 0).
    """
    return _piecewise(atr_pct, [(2.0, 100), (4.0, 70), (7.0, 40), (12.0, 10), (15.0, 0)])


def long_vol_score(mean_abs_ret_pct: float) -> float:
    """Mean |daily return| over ~250 days, in % (close-to-close). Calmer = higher.

    Curve fixed on 2017-2024 quantiles BEFORE the out-of-sample test
    (docs/signal-candidates-2026-12-22.md §1.3); do not retune on later data."""
    return _piecewise(mean_abs_ret_pct, [(1.2, 100), (2.0, 75), (3.0, 45), (4.5, 20), (7.0, 0)])


def skewness_score(skew: float) -> float:
    """Skewness of ~250 daily returns. Lottery-like positive skew scores low."""
    return _piecewise(skew, [(-1.5, 90), (0.0, 60), (0.8, 45), (2.5, 10)])


def high52_score(proximity: float) -> float:
    """Close / 52-week high (0..1). Closer to the high scores higher."""
    return _piecewise(proximity, [(0.35, 10), (0.6, 50), (0.85, 90)])


# --- Optional Wall Street indicators (weight 0). Curves use rules of thumb practitioners quote,
# fixed before any test: docs/월가-지표-옵션-2026-12-23.md §0.2. Do not retune on results. ---
OPTION_CURVES: dict[str, list[tuple[float, float]]] = {
    "earnings_yield": [(0.0, 0), (0.05, 50), (0.10, 80), (0.20, 100)],
    "psr": [(0.3, 100), (1.0, 75), (3.0, 40), (10.0, 0)],
    "cfo_yield": [(0.0, 0), (0.05, 50), (0.10, 80), (0.20, 100)],
    "roic": [(0.0, 0), (0.08, 50), (0.15, 80), (0.25, 100)],
    "cfo_assets": [(-0.05, 0), (0.0, 30), (0.05, 55), (0.10, 80), (0.20, 100)],
    "interest_cover": [(0.0, 0), (1.0, 25), (3.0, 60), (8.0, 90), (15.0, 100)],
    "cash_runway": [(0.0, 0), (12.0, 30), (24.0, 60), (48.0, 80)],      # months; self-funding = 100
    "rev_growth": [(-0.20, 0), (0.0, 40), (0.10, 60), (0.25, 85), (0.50, 100)],
    "margin_trend": [(-0.10, 0), (0.0, 50), (0.10, 100)],
    "rule40": [(-0.20, 0), (0.0, 20), (0.20, 50), (0.40, 85), (0.60, 100)],
    "mom_12_1": [(-0.60, 0), (-0.30, 25), (0.0, 60), (0.50, 100)],
    "trend_template": [(0.0, 0), (1.0, 100)],                            # share of conditions met
    "updown_vol": [(0.5, 0), (1.0, 50), (1.5, 80), (2.0, 100)],
    "beta": [(0.3, 100), (0.8, 75), (1.2, 50), (2.0, 10), (2.5, 0)],
    "max_ret": [(3.0, 100), (6.0, 70), (10.0, 40), (20.0, 10), (30.0, 0)],
}


def option_score(key: str, x: float) -> float:
    return _piecewise(x, OPTION_CURVES[key])


def obv_accumulation_score(net_ratio: float) -> float:
    """OBV net accumulation over the window as a fraction of traded volume.

    -30% (distribution) -> 0, flat -> 50, +30% (strong accumulation) -> 100.
    """
    return _piecewise(net_ratio, [(-0.30, 0), (0.0, 50), (0.30, 100)])


def contraction_score(width_pctile: float) -> float:
    """Bollinger band-width percentile (0=tightest..1=widest); tighter scores
    higher — a contracted base after a big fall."""
    return _piecewise(width_pctile, [(0.0, 100), (0.25, 75), (0.5, 50), (1.0, 0)])


def relative_strength_score(excess_return: float) -> float:
    """Return vs benchmark over the lookback (fraction): -20% -> 0, 0 -> 50,
    +20% (and up) -> 100. Outperforming a weak tape is the strong signal."""
    return _piecewise(excess_return, [(-0.20, 0), (0.0, 50), (0.20, 100)])


# --- Valuation (cheap vs merely fallen). None inputs are skipped from the avg. ---

def _val_per(per):
    if per is None or per <= 0:
        return None  # loss or NA -> not informative for "cheap"
    return _piecewise(per, [(8, 100), (15, 50), (30, 0)])


def _val_pbr(pbr):
    if pbr is None or pbr <= 0:
        return None
    return _piecewise(pbr, [(0.7, 100), (1.5, 50), (3.0, 0)])


def _val_roe(roe):
    if roe is None:
        return None
    return _piecewise(roe, [(0.0, 0), (0.10, 50), (0.20, 100)])


def _val_div(dy):
    if dy is None:
        return None
    return _piecewise(dy, [(0.0, 40), (0.02, 60), (0.05, 100)])


def valuation_score(per=None, pbr=None, roe=None, dividend_yield=None) -> float:
    """Average of available sub-scores; 50 (neutral) when none available.

    Lower PER/PBR -> higher (cheaper); higher ROE -> higher (quality); a
    dividend adds mild support for a beaten-down name.
    """
    subs = [s for s in (_val_per(per), _val_pbr(pbr), _val_roe(roe), _val_div(dividend_yield))
            if s is not None]
    return sum(subs) / len(subs) if subs else 50.0


# Weekly-MACD (multi-timeframe) state -> score, per PRD §5.4.4. Higher-timeframe
# confirmation: a fresh weekly signal-cross is best, a positive-and-rising line
# next, and a negative-and-falling line worst.
WEEKLY_MACD_SCORES: dict[str, float] = {
    "signal_cross": 100.0,   # signal-line cross within last 4 weeks
    "pos_rising": 80.0,      # positive and rising over last 4 weeks
    "pos_flat": 60.0,        # positive, change within +/-5%
    "pos_falling": 40.0,     # positive but falling
    "neg_rising": 50.0,      # negative but rising (turnaround)
    "neg_flat": 30.0,        # negative, flat
    "neg_falling": 0.0,      # negative and falling
}


def weekly_macd_score(state: str) -> float:
    return WEEKLY_MACD_SCORES.get(state, 0.0)


# --- Fundamentals (PRD §5.4.3). Inputs are fractions; missing inputs -> None. ---

def fundamental_revenue_score(yoy: float) -> float:
    """Revenue YoY: -30% -> 0, 0% -> 50, +20% (and up) -> 100."""
    return _piecewise(yoy, [(-0.30, 0), (0.0, 50), (0.20, 100)])


def fundamental_margin_score(op_margin: float) -> float:
    """Operating margin: 0% -> 0, 5% -> 50, 15% (and up) -> 100."""
    return _piecewise(op_margin, [(0.0, 0), (0.05, 50), (0.15, 100)])


def fundamental_debt_score(debt_to_equity: float) -> float:
    """Debt/equity: <=100% -> 100, 200% -> 50, >=300% -> 0 (lower is better)."""
    return _piecewise(debt_to_equity, [(1.0, 100), (2.0, 50), (3.0, 0)])


def fundamental_score(revenue_yoy: float | None, op_margin: float | None,
                      debt_to_equity: float | None) -> float:
    """Average of the available sub-scores; 50 (neutral) when none available."""
    subs: list[float] = []
    if revenue_yoy is not None:
        subs.append(fundamental_revenue_score(revenue_yoy))
    if op_margin is not None:
        subs.append(fundamental_margin_score(op_margin))
    if debt_to_equity is not None:
        subs.append(fundamental_debt_score(debt_to_equity))
    if not subs:
        return 50.0
    return sum(subs) / len(subs)
