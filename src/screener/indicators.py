"""Technical indicators in pure pandas.

Deliberately dependency-free (no pandas-ta / TA-Lib) so the project stays
portable across Python versions and new indicators are easy to add.
All functions take/return pandas objects aligned to the price index.
"""
from __future__ import annotations

import numpy as np
import pandas as pd


def ema(series: pd.Series, span: int) -> pd.Series:
    return series.ewm(span=span, adjust=False).mean()


def sma(series: pd.Series, window: int) -> pd.Series:
    return series.rolling(window).mean()


def macd(close: pd.Series, fast: int = 12, slow: int = 26, signal: int = 9):
    """Return (macd_line, signal_line, histogram)."""
    macd_line = ema(close, fast) - ema(close, slow)
    signal_line = ema(macd_line, signal)
    hist = macd_line - signal_line
    return macd_line, signal_line, hist


def rsi(close: pd.Series, period: int = 14) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)
    # Wilder's smoothing
    avg_gain = gain.ewm(alpha=1 / period, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1 / period, adjust=False).mean()
    rs = avg_gain / avg_loss.replace(0, pd.NA)
    return 100 - (100 / (1 + rs))


def bollinger(close: pd.Series, window: int = 20, num_std: float = 2.0):
    """Return (mid, upper, lower)."""
    mid = sma(close, window)
    std = close.rolling(window).std()
    return mid, mid + num_std * std, mid - num_std * std


def obv(close: pd.Series, volume: pd.Series) -> pd.Series:
    """On-Balance Volume: cumulative volume signed by daily price direction.

    Uses close only (no high/low), so it's unaffected by the screening frame
    mixing adjusted close with unadjusted OHL.
    """
    direction = close.diff().fillna(0.0)
    signed = volume.where(direction > 0, -volume).where(direction != 0, 0.0)
    return signed.cumsum()


def median_turnover(close: pd.Series, volume: pd.Series, days: int = 20) -> float:
    """Typical daily trading value (close * volume) over the recent window.

    Median, not mean, so a single spike day can't lift an otherwise illiquid name
    over a liquidity floor. NaN when no usable days. Currency follows the price
    (₩ for KR, $ for US).
    """
    c = close.tail(days)
    v = volume.tail(days)
    tv = (c * v).replace([float("inf"), float("-inf")], pd.NA).dropna()
    if tv.empty:
        return float("nan")
    return float(tv.median())


def atr(high: pd.Series, low: pd.Series, close: pd.Series, window: int = 14) -> pd.Series:
    """Average True Range (Wilder's smoothing).

    True Range = max(high-low, |high-prev_close|, |low-prev_close|). Smoothed
    with the same Wilder EMA as RSI for consistency. If high/low are missing
    (some feeds give close only), falls back to the absolute close-to-close move
    so the result is still a usable volatility proxy.
    """
    prev_close = close.shift(1)
    if high is None or low is None or high.isna().all() or low.isna().all():
        tr = close.diff().abs()
    else:
        h, l, pc = (x.to_numpy(dtype=float) for x in (high, low, prev_close))
        # row-wise max that ignores NaN, as DataFrame.max(axis=1) does; same values, 3x faster
        tr = pd.Series(np.fmax(np.fmax(np.abs(h - l), np.abs(h - pc)), np.abs(l - pc)), index=close.index)
    return tr.ewm(alpha=1 / window, adjust=False).mean()


def long_horizon_stats(close: pd.Series, days: int = 250, min_days: int = 199):
    """(mean |daily return| %, skewness, close / 52-week high) from closes up to the last bar.

    Same definitions as backtest/sigcand_oos.py `features()` — keep the two in step.
    None when there are fewer than `min_days` returns or a non-positive close."""
    c = pd.to_numeric(close, errors="coerce").dropna().to_numpy(dtype=float)
    w = c[-(days + 1):]
    if len(w) < min_days + 1 or (w <= 0).any():
        return None
    r = w[1:] / w[:-1] - 1.0
    d = r - r.mean()
    sd = float(d.std())
    skew = float((d ** 3).mean() / sd ** 3) if sd > 0 else None
    return float(abs(r).mean() * 100.0), skew, float(c[-1] / c[-252:].max())


def _closes(close: pd.Series) -> np.ndarray:
    return pd.to_numeric(close, errors="coerce").dropna().to_numpy(dtype=float)


def momentum_12_1(close: pd.Series) -> float | None:
    """Return from 252 to 21 trading days ago (the last month is left out). None if younger."""
    c = _closes(close)
    if len(c) < 253 or c[-253] <= 0:
        return None
    return float(c[-22] / c[-253] - 1.0)


def max_daily_gain(close: pd.Series, days: int = 21) -> float | None:
    """Largest one-day gain of the last `days` trading days, in %."""
    c = _closes(close)[-(days + 1):]
    if len(c) < days + 1 or (c <= 0).any():
        return None
    return float((c[1:] / c[:-1] - 1.0).max() * 100.0)


def up_down_volume(close: pd.Series, volume: pd.Series, days: int = 50) -> float | None:
    """Volume on up days / volume on down days over `days` trading days (O'Neil)."""
    move = close.diff().to_numpy(dtype=float)[-days:]
    vol = volume.fillna(0.0).to_numpy(dtype=float)[-days:]
    if len(close) < days + 1:
        return None
    down = float(vol[move < 0].sum())
    return float(vol[move > 0].sum()) / down if down > 0 else None


def _asof(close: pd.Series, bench: pd.Series) -> np.ndarray:
    """Benchmark level on each of the stock's dates (last value known by then)."""
    days = np.asarray(bench.index, dtype="datetime64[ns]")
    at = np.searchsorted(days, np.asarray(close.index, dtype="datetime64[ns]"), side="right") - 1
    return np.where(at >= 0, bench.to_numpy(dtype=float)[np.maximum(at, 0)], np.nan)


def beta(close: pd.Series, bench: pd.Series, days: int = 250, min_days: int = 200) -> float | None:
    """Slope of daily log returns on the benchmark's over `days` trading days.

    Same definition as `beta_250` in backtest/sigcand_price.py."""
    s = close.dropna().iloc[-(days + 1):]
    c, b = s.to_numpy(dtype=float), _asof(s, bench)
    if len(c) < min_days + 1 or (c <= 0).any():
        return None
    y, x = np.diff(np.log(c)), np.diff(np.log(b))
    ok = np.isfinite(x) & np.isfinite(y)
    if ok.sum() < 150 or x[ok].var() == 0:
        return None
    return float(np.cov(x[ok], y[ok], ddof=1)[0, 1] / x[ok].var(ddof=1))


def trend_template(close: pd.Series, bench: pd.Series | None) -> tuple[int, int] | None:
    """(conditions met, conditions checked) of Minervini's trend template.

    1 close > SMA150 and SMA200   2 SMA150 > SMA200   3 SMA200 above its level a month ago
    4 SMA50 > SMA150 and SMA200   5 close > SMA50     6 at least 25% above the 52-week low
    7 at least 75% of the 52-week high                8 beat the index over 12 months (stands in
    for "RS rating 70+", which needs a rank against every listed stock; skipped without an index)."""
    s = close.dropna()
    c = s.to_numpy(dtype=float)
    if len(c) < 253:
        return None
    last, m50, m150, m200 = c[-1], c[-50:].mean(), c[-150:].mean(), c[-200:].mean()
    year = c[-252:]
    met = [last > m150 and last > m200, m150 > m200, m200 > c[-221:-21].mean(),
           m50 > m150 and m50 > m200, last > m50,
           last >= 1.25 * year.min(), last >= 0.75 * year.max()]
    if bench is not None and len(bench):
        b = _asof(s.iloc[[-253, -1]], bench)
        if np.isfinite(b).all() and b[0] > 0:
            met.append(last / c[-253] > b[1] / b[0])
    return int(sum(met)), len(met)


def drawdown_from_high(close: pd.Series, lookback_days: int | None = None) -> float:
    """Percent drop of the latest close below the rolling-window high.

    Returns a positive percentage (e.g. 82.0 means the latest close is 82%
    below the highest close in the window). lookback_days=None uses the whole
    series.
    """
    s = close.dropna()
    if s.empty:
        return float("nan")
    window = s if lookback_days is None else s.tail(lookback_days)
    peak = window.max()
    last = s.iloc[-1]
    if peak <= 0:
        return float("nan")
    return float((1 - last / peak) * 100)
