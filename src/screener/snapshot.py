"""Candidate snapshot: serialize base-screen survivors for the hosted app.

The daily job runs the heavy scan (price fetch + base drawdown screen over the
full universe) and writes a small parquet of just the *candidates'* price
history. The hosted Streamlit app loads this snapshot (from a local path or a
raw GitHub URL) and runs the cheap interactive filters on top — so the UI stays
fully interactive without ever fetching thousands of tickers itself.

Parquet is long-format: one row per (ticker, date). A sidecar dict of
ticker->(market, name) is encoded in pandas attrs via a small meta frame.
"""
from __future__ import annotations

import io
import logging
from pathlib import Path
from typing import Optional

import pandas as pd

from .models import TickerData

log = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_PATH = ROOT / "data" / "candidates.parquet"
# Sidecar published next to the candidates snapshot (same dir / same URL prefix):
# the market benchmark series, so the hosted app can run relative-strength
# without a live ^GSPC/KS11 fetch (which is blocked/rate-limited on the host).
BENCH_PATH = ROOT / "data" / "benchmarks.parquet"
BENCH_NAME = "benchmarks.parquet"
# Enrichment sidecars: precomputed valuation/fundamentals bundles per ticker, so
# the hosted app can run those filters without live yfinance.info / DART calls
# (blocked/rate-limited on the host). Computed in the daily scan where the DART
# key + SQLite cache are present, baked here, primed by the app on load.
VAL_PATH = ROOT / "data" / "valuations.parquet"
VAL_NAME = "valuations.parquet"
FUND_PATH = ROOT / "data" / "fundamentals.parquet"
FUND_NAME = "fundamentals.parquet"
# Health sidecar: a tiny JSON the daily scan writes so the app (and a human) can
# tell a *succeeded-but-stale* run from a healthy one. A green Actions run only
# means the script didn't crash, not that the data is fresh.
HEALTH_PATH = ROOT / "data" / "health.json"
HEALTH_NAME = "health.json"


def export_candidates(candidates: list[TickerData], path: str | Path = DEFAULT_PATH) -> Path:
    """Write candidates' price history (+ name/market) to one parquet file."""
    frames = []
    for c in candidates:
        df = c.prices.reset_index()
        df = df.rename(columns={df.columns[0]: "date"})
        df["ticker"] = c.ticker
        df["market"] = c.market
        df["name"] = c.name
        df["security_type"] = c.security_type
        frames.append(df)
    if not frames:
        out = pd.DataFrame(columns=["ticker", "market", "name", "security_type", "date",
                                    "open", "high", "low", "close", "volume"])
    else:
        out = pd.concat(frames, ignore_index=True)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    out.to_parquet(path, index=False)
    return path


def _frame_to_candidates(df: pd.DataFrame) -> list[TickerData]:
    if df.empty:
        return []
    df["date"] = pd.to_datetime(df["date"])
    cands: list[TickerData] = []
    has_type = "security_type" in df.columns
    for ticker, g in df.groupby("ticker", sort=False):
        g = g.sort_values("date").set_index("date")
        prices = g[["open", "high", "low", "close", "volume"]].copy()
        cands.append(TickerData(
            ticker=str(ticker),
            market=str(g["market"].iloc[0]),
            name=str(g["name"].iloc[0]),
            prices=prices,
            security_type=str(g["security_type"].iloc[0]) if has_type else "common",
        ))
    return cands


def load_candidates(source: Optional[str | Path] = None) -> list[TickerData]:
    """Load candidates from a local parquet path or an http(s) URL.

    The remote read retries once (~2s backoff): the daily publish force-pushes
    the data branch, so a fetch landing in that seconds-wide window can 404
    transiently — one retry covers it without hiding real outages.
    """
    src = str(source) if source is not None else str(DEFAULT_PATH)
    if src.startswith("http://") or src.startswith("https://"):
        import time

        import requests
        last_err: Exception | None = None
        for attempt in range(2):
            try:
                resp = requests.get(src, timeout=30)
                resp.raise_for_status()
                df = pd.read_parquet(io.BytesIO(resp.content))
                break
            except Exception as e:  # noqa: BLE001
                last_err = e
                if attempt == 0:
                    time.sleep(2)
        else:
            raise last_err  # type: ignore[misc]
    else:
        if not Path(src).exists():
            return []
        df = pd.read_parquet(src)
    return _frame_to_candidates(df)


def export_benchmarks(markets: list[str], path: str | Path = BENCH_PATH) -> Optional[Path]:
    """Fetch each market's benchmark series and write a small long-format parquet
    (market, date, close). Returns the path, or None if nothing was fetched."""
    from . import benchmark as benchmark_mod

    frames = []
    for market in markets:
        s = benchmark_mod.get_benchmark(market)
        if s is None or s.empty:
            continue
        df = s.rename("close").reset_index()
        df.columns = ["date", "close"]
        df["market"] = market
        frames.append(df)
    if not frames:
        return None
    out = pd.concat(frames, ignore_index=True)[["market", "date", "close"]]
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    out.to_parquet(path, index=False)
    return path


def _read_parquet(src: str) -> Optional[pd.DataFrame]:
    try:
        if src.startswith("http://") or src.startswith("https://"):
            import requests
            resp = requests.get(src, timeout=30)
            resp.raise_for_status()
            return pd.read_parquet(io.BytesIO(resp.content))
        if Path(src).exists():
            return pd.read_parquet(src)
    except Exception:
        return None
    return None


def _sibling(source: Optional[str | Path], name: str) -> str:
    """Resolve a sibling artifact's path/URL next to the candidates snapshot."""
    if source is None:
        return str(BENCH_PATH.parent / name)
    s = str(source)
    if s.startswith("http://") or s.startswith("https://"):
        return s.rsplit("/", 1)[0] + "/" + name
    return str(Path(s).parent / name)


def load_benchmarks(source: Optional[str | Path] = None) -> dict[str, pd.Series]:
    """Load the benchmark sidecar that sits next to the candidates snapshot."""
    df = _read_parquet(_sibling(source, BENCH_NAME))
    if df is None or df.empty:
        return {}
    df["date"] = pd.to_datetime(df["date"])
    out: dict[str, pd.Series] = {}
    for market, g in df.groupby("market", sort=False):
        out[str(market)] = g.sort_values("date").set_index("date")["close"]
    return out


def prime_benchmarks(source: Optional[str | Path] = None) -> dict[str, pd.Series]:
    """Load the benchmark sidecar and seed the benchmark cache (no-op if absent)."""
    from . import benchmark as benchmark_mod

    series = load_benchmarks(source)
    if series:
        benchmark_mod.prime(series)
    return series


def snapshot_meta(source: Optional[str | Path] = None) -> dict:
    """Lightweight info about a snapshot (ticker count, last date) without
    fully materializing TickerData."""
    src = str(source) if source is not None else str(DEFAULT_PATH)
    try:
        if src.startswith("http"):
            import requests
            df = pd.read_parquet(io.BytesIO(requests.get(src, timeout=30).content))
        elif Path(src).exists():
            df = pd.read_parquet(src)
        else:
            return {}
    except Exception:
        return {}
    if df.empty:
        return {"tickers": 0}
    return {
        "tickers": df["ticker"].nunique(),
        "last_date": str(pd.to_datetime(df["date"]).max().date()),
        "markets": sorted(df["market"].unique().tolist()),
    }


# --------------------------------------------------------------------------- #
# Enrichment sidecars (valuation / fundamentals)
# --------------------------------------------------------------------------- #
# Sidecar columns added 2026-12 for the optional indicators. A sidecar written before that has
# none of them; the loaders below then leave the bundle fields None ("데이터 준비 중" in the app).
_VAL_EXTRA = ("earnings_yield", "psr", "cfo_yield")
_FUND_EXTRA = ("interest_cover", "roic", "cfo_assets", "runway_months", "op_margin_chg")


def _opt_float(v):
    return None if (v is None or pd.isna(v)) else float(v)


def _threaded_map(items, fn, max_workers, progress_cb):
    """Apply fn to each item, optionally across a thread pool (network I/O bound).

    Returns a list of (item, result). `fn` is expected to be fail-soft (never
    raise); any stray exception is swallowed so one bad ticker can't abort the
    whole snapshot. Results arrive in completion order, which is fine — each row
    is keyed by ticker.
    """
    results = []
    total = len(items)
    if max_workers and max_workers > 1 and total > 1:
        from concurrent.futures import ThreadPoolExecutor, as_completed

        with ThreadPoolExecutor(max_workers=max_workers) as ex:
            futs = {ex.submit(fn, it): it for it in items}
            for i, fut in enumerate(as_completed(futs), 1):
                it = futs[fut]
                try:
                    results.append((it, fut.result()))
                except Exception:  # noqa: BLE001 — never abort the snapshot
                    pass
                if progress_cb:
                    progress_cb(i, total, it.ticker)
    else:
        for i, it in enumerate(items, 1):
            try:
                results.append((it, fn(it)))
            except Exception:  # noqa: BLE001
                pass
            if progress_cb:
                progress_cb(i, total, it.ticker)
    return results


def _enrich_targets(candidates: list[TickerData], types) -> list[TickerData]:
    """Only enrich security types where valuation/fundamentals are meaningful
    (common/preferred by default); ETFs/SPACs/warrants have no useful multiples."""
    wanted = set(types)
    return [c for c in candidates if getattr(c, "security_type", "common") in wanted]


def export_valuations(
    candidates: list[TickerData],
    path: str | Path = VAL_PATH,
    types=("common", "preferred"),
    max_workers: int = 8,
    progress_cb=None,
    ask_again: bool = False,
) -> Optional[Path]:
    """Fetch each candidate's valuation bundle and write a per-ticker parquet.

    `ask_again`: wait out the source's refusals and ask for those names once more (the nightly
    scan). The bundles stay primed, so the alert is ranked on the figures written here."""
    from . import valuation as valuation_mod
    from .data import prices as prices_mod

    targets = _enrich_targets(candidates, types)
    valuation_mod.refused.clear()

    def _val(c):
        last = float(c.prices["close"].iloc[-1]) if not c.prices.empty else None
        return valuation_mod.get_valuation(c.market, c.ticker, last_price=last)

    pairs = _threaded_map(targets, _val, max_workers, progress_cb)
    again = [c for c in targets if c.ticker in valuation_mod.refused] if ask_again else []
    if again:
        prices_mod.wait_out_refusals(max(valuation_mod.refused.values()))
        valuation_mod.refused.clear()
        second = {c.ticker: vb for c, vb in _threaded_map(again, _val, 1, None)}      # one at a time: not to set off the next burst
        pairs = [(c, second.get(c.ticker, vb)) for c, vb in pairs]
        log.warning("asked again for %d valuations: %d still refused", len(again), len(valuation_mod.refused))
    valuation_mod.prime({c.ticker: vb for c, vb in pairs})
    rows = [{
        "ticker": c.ticker, "available": bool(vb.available),
        "per": vb.per, "pbr": vb.pbr, "roe": vb.roe, "dividend_yield": vb.dividend_yield,
        **{k: getattr(vb, k) for k in _VAL_EXTRA},
    } for c, vb in pairs]
    out = pd.DataFrame(rows, columns=["ticker", "available", "per", "pbr", "roe", "dividend_yield",
                                      *_VAL_EXTRA])
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    out.to_parquet(path, index=False)
    return path


def export_fundamentals(
    candidates: list[TickerData],
    path: str | Path = FUND_PATH,
    types=("common", "preferred"),
    max_workers: int = 8,
    progress_cb=None,
) -> Optional[Path]:
    """Fetch each candidate's derived fundamentals bundle and write a parquet."""
    from . import fundamentals as fundamentals_mod

    targets = _enrich_targets(candidates, types)
    pairs = _threaded_map(
        targets, lambda c: fundamentals_mod.get_fundamentals(c.market, c.ticker),
        max_workers, progress_cb,
    )
    rows = [{
        "ticker": c.ticker, "available": bool(fb.available),
        "revenue_yoy": fb.revenue_yoy, "op_margin": fb.op_margin,
        "debt_to_equity": fb.debt_to_equity,
        "four_quarters_all_loss": bool(fb.four_quarters_all_loss),
        "capital_impairment": bool(fb.capital_impairment), "periods": int(fb.periods),
        "f_score": fb.f_score, "altman_z": fb.altman_z, "accrual_ratio": fb.accrual_ratio,
        "gross_profitability": fb.gross_profitability, "share_change_yoy": fb.share_change_yoy,
        "audit_qualified": bool(fb.audit_qualified), "risk_event": fb.risk_event,
        "period": fb.period, "market": c.market,
        **{k: getattr(fb, k) for k in _FUND_EXTRA},
    } for c, fb in pairs]
    out = pd.DataFrame(rows, columns=[
        "ticker", "available", "revenue_yoy", "op_margin", "debt_to_equity",
        "four_quarters_all_loss", "capital_impairment", "periods",
        "f_score", "altman_z", "accrual_ratio", "gross_profitability", "share_change_yoy",
        "audit_qualified", "risk_event", "period", "market", *_FUND_EXTRA])
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    out.to_parquet(path, index=False)
    return path


def load_valuations(source: Optional[str | Path] = None) -> dict:
    """Load the valuation sidecar -> {ticker: ValuationBundle}."""
    from .models import ValuationBundle

    df = _read_parquet(_sibling(source, VAL_NAME))
    if df is None or df.empty:
        return {}
    out = {}
    for r in df.itertuples(index=False):
        out[str(r.ticker)] = ValuationBundle(
            available=bool(r.available),
            per=_opt_float(r.per), pbr=_opt_float(r.pbr),
            roe=_opt_float(r.roe), dividend_yield=_opt_float(r.dividend_yield),
            **{k: _opt_float(getattr(r, k, None)) for k in _VAL_EXTRA},
        )
    return out


def load_fundamentals(source: Optional[str | Path] = None) -> dict:
    """Load the fundamentals sidecar -> {ticker: FundamentalsBundle}."""
    from .models import FundamentalsBundle

    df = _read_parquet(_sibling(source, FUND_NAME))
    if df is None or df.empty:
        return {}
    out = {}
    for r in df.itertuples(index=False):
        # getattr fallbacks keep older sidecars (without the 2026-06 columns) loadable
        fs = getattr(r, "f_score", None)
        out[str(r.ticker)] = FundamentalsBundle(
            available=bool(r.available),
            revenue_yoy=_opt_float(r.revenue_yoy), op_margin=_opt_float(r.op_margin),
            debt_to_equity=_opt_float(r.debt_to_equity),
            four_quarters_all_loss=bool(r.four_quarters_all_loss),
            capital_impairment=bool(r.capital_impairment),
            periods=int(r.periods) if not pd.isna(r.periods) else 0,
            f_score=None if (fs is None or pd.isna(fs)) else int(fs),
            altman_z=_opt_float(getattr(r, "altman_z", None)),
            accrual_ratio=_opt_float(getattr(r, "accrual_ratio", None)),
            gross_profitability=_opt_float(getattr(r, "gross_profitability", None)),
            share_change_yoy=_opt_float(getattr(r, "share_change_yoy", None)),
            audit_qualified=bool(getattr(r, "audit_qualified", False)),
            risk_event=(lambda v: None if (v is None or (isinstance(v, float) and pd.isna(v)) or v == "") else str(v))(getattr(r, "risk_event", None)),
            period=(lambda v: None if (v is None or (isinstance(v, float) and pd.isna(v)) or v == "") else str(v))(getattr(r, "period", None)),
            **{k: _opt_float(getattr(r, k, None)) for k in _FUND_EXTRA},
        )
    return out


def fundamentals_asof(source: Optional[str | Path] = None) -> dict:
    """Per-market fundamentals as-of from the sidecar: {market: {"median": ISO,
    "latest": ISO, "n": int, "stale_share": float, "expected": ISO}}.

    `stale_share` is the fraction of available rows whose period predates the
    filing-calendar expectation (fundamentals.expected_latest_period). {} when
    the sidecar is absent or predates the `period` column (2026-09).
    """
    from . import fundamentals as fundamentals_mod

    df = _read_parquet(_sibling(source, FUND_NAME))
    if df is None or df.empty or "period" not in df.columns or "market" not in df.columns:
        return {}
    out: dict = {}
    for mk, g in df[df["available"] == True].groupby("market"):  # noqa: E712
        per = g["period"].dropna().astype(str)
        per = per[per != ""]
        if per.empty:
            continue
        exp = fundamentals_mod.expected_latest_period(str(mk))
        stale = (per < exp.isoformat()).mean()
        out[str(mk)] = {"median": str(per.sort_values().iloc[len(per) // 2]),
                        "latest": str(per.max()), "n": int(len(per)),
                        "stale_share": round(float(stale), 3), "expected": exp.isoformat()}
    return out


def prime_valuations(source: Optional[str | Path] = None) -> dict:
    """Load the valuation sidecar and seed the valuation cache (no-op if absent)."""
    from . import valuation as valuation_mod

    m = load_valuations(source)
    if m:
        valuation_mod.prime(m)
    return m


def prime_fundamentals(source: Optional[str | Path] = None) -> dict:
    """Load the fundamentals sidecar and seed the fundamentals cache (no-op if absent)."""
    from . import fundamentals as fundamentals_mod

    m = load_fundamentals(source)
    if m:
        fundamentals_mod.prime(m)
    return m


# --------------------------------------------------------------------------- #
# Health / freshness (dead-man-switch)
# --------------------------------------------------------------------------- #
def _avail_ratio(path: Path) -> Optional[float]:
    """Fraction of a sidecar's rows with available=True (None if unreadable)."""
    try:
        if not Path(path).exists():
            return None
        df = pd.read_parquet(path)
        if df.empty or "available" not in df.columns:
            return None
        return round(float(df["available"].mean()), 3)
    except Exception:  # noqa: BLE001
        return None


def _fill_ratios(path: Path, cols: list[str]) -> dict:
    """Per-column non-null fill rate — so a signal column that is *present but
    93% empty* (the silent-degradation incident) is visible, unlike the
    bundle-presence 'available' ratio which masked it."""
    out: dict[str, float] = {}
    try:
        if not Path(path).exists():
            return out
        df = pd.read_parquet(path)
        if df.empty:
            return out
        for c in cols:
            if c in df.columns:
                out[c] = round(float(df[c].notna().mean()), 3)
    except Exception:  # noqa: BLE001
        pass
    return out


def price_dates(candidates: list[TickerData], markets: list[str]) -> dict:
    """{market: the day at least half of its names have reached}.

    The newest single date hides a stale list: on 2026-12-23 six US names had the 22nd, the other
    1,247 stopped at the 21st, and the scan reported the 22nd."""
    out = {}
    for m in markets:
        days = sorted(pd.Timestamp(c.prices.index.max()).date() for c in candidates
                      if c.market == m and c.prices is not None and not c.prices.empty)
        if days:
            out[m] = days[(len(days) - 1) // 2]
    return out


def export_health(candidates: list[TickerData], markets: list[str],
                  path: str | Path = HEALTH_PATH) -> Path:
    """Write a small health.json next to the snapshot.

    Captures what a green-but-stale run can't tell you: when the scan actually
    ran, how many candidates it found, the latest price date in the snapshot, and
    how much of the enrichment came back usable. The app reads this to warn when
    the data is old even though the workflow 'succeeded'.
    """
    from datetime import datetime, timezone

    last_price = None
    for c in candidates:
        if c.prices is not None and not c.prices.empty:
            d = pd.Timestamp(c.prices.index.max()).date().isoformat()
            if last_price is None or d > last_price:
                last_price = d

    # per-market survivor counts + OHLC-consistency share: tripwires for a
    # single-market outage and for adjustment-base mixing (the 2026-07-12
    # raw-OHL-vs-adjusted-close incident hit 39% of US rows; healthy baselines
    # are ~0% US / ~0.9% KR from suspended/기세 rows).
    per_market = {m: sum(1 for c in candidates if c.market == m) for m in markets}
    ohlc_bad: dict[str, float] = {}
    for m in markets:
        tot = bad = 0
        for c in candidates:
            if c.market != m or c.prices is None or c.prices.empty:
                continue
            px = c.prices
            if not {"high", "low", "close"}.issubset(px.columns):
                continue
            tot += len(px)
            bad += int(((px["close"] > px["high"]) | (px["close"] < px["low"])).sum())
        if tot:
            ohlc_bad[m] = round(bad / tot, 4)

    health = {
        "last_run_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "markets": list(markets),
        "base_survivors": len(candidates),
        "snapshot_tickers": len(candidates),
        "market_survivors": per_market,
        "ohlc_inconsistent": ohlc_bad,
        "last_price_date": last_price,
        "last_price_by_market": {m: d.isoformat() for m, d in price_dates(candidates, markets).items()},
        "fundamentals_available": _avail_ratio(FUND_PATH),
        "valuations_available": _avail_ratio(VAL_PATH),
        # per-signal fill rate: catches a 'present but mostly empty' column that
        # 'available' (bundle presence) hides — the silent-degradation guard.
        "signal_fill": _fill_ratios(FUND_PATH, ["f_score", "altman_z", "accrual_ratio",
                                                "gross_profitability"]),
        # share of names with a figure for each optional-indicator column: shows the one-time
        # top-up of 2026-12 filling in over three nightly runs
        "option_fill": {**_fill_ratios(FUND_PATH, list(_FUND_EXTRA)), **_fill_ratios(VAL_PATH, list(_VAL_EXTRA))},
        # fundamentals as-of per market (2026-09-05 P0-1): a Q1 feed in September
        # is a *data* failure that fill-rate cannot see.
        "fundamentals_asof": fundamentals_asof(FUND_PATH),
    }
    import json
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(health, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def load_health(source: Optional[str | Path] = None) -> dict:
    """Load the health sidecar that sits next to the candidates snapshot ({} if absent)."""
    import json

    src = _sibling(source, HEALTH_NAME)
    try:
        if src.startswith("http://") or src.startswith("https://"):
            import requests
            resp = requests.get(src, timeout=30)
            resp.raise_for_status()
            return json.loads(resp.content)
        if Path(src).exists():
            return json.loads(Path(src).read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}
    return {}
