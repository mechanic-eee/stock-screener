"""Streamlit dashboard for the drawdown stock screener — the screener page.

Run through the router:  streamlit run app.py   (app.py owns set_page_config and the
password gate; this file is executed by st.navigation and must stay in the repo root
so ``Path(__file__).parent / "src"`` keeps pointing at the sources).

The base drawdown screen is always on; optional filters are toggled in the
sidebar and their parameters are rendered automatically from each filter's
Param spec — so a newly added filter appears here with no UI code changes.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pandas as pd
import streamlit as st

# make src importable when run via `streamlit run app.py`
_SRC = str(Path(__file__).resolve().parent / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

try:
    from dotenv import load_dotenv

    load_dotenv()
except Exception:
    pass

# Streamlit Cloud exposes secrets via st.secrets, not as environment variables.
# Bridge ONLY the keys that modules actually read via os.getenv — an allowlist,
# not a blanket copy: APP_PASSWORD/SNAPSHOT_URL must not land in os.environ
# where any env-dumping library or subprocess would inherit them.
_ENV_BRIDGE = ("DART_API_KEY", "NEWSAPI_KEY", "NAVER_CLIENT_ID", "NAVER_CLIENT_SECRET",
               "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID")
try:
    for _k in _ENV_BRIDGE:
        _v = st.secrets.get(_k) if hasattr(st.secrets, "get") else None
        if isinstance(_v, str) and _k not in os.environ:
            os.environ[_k] = _v
except Exception:
    pass

from screener import engine, evidence, snapshot  # noqa: E402
from screener.data.universe import SECURITY_TYPES, TYPE_LABELS  # noqa: E402
from screener.filters.base import base_filters, display_groups, get  # noqa: E402
from screener.models import FundamentalsBundle, Param, ValuationBundle  # noqa: E402

try:
    # Streamlit Cloud can serve a fresh app.py against a stale cached submodule
    # (happened before — see LOG 2026-05-25). Guard the newest import so the app
    # degrades (no tier colors / 핵심기여) instead of dying until a reboot.
    from screener.filters.base import label_tiers  # noqa: E402
except ImportError:  # pragma: no cover — stale-deploy fallback
    def label_tiers() -> dict:  # type: ignore[misc]
        return {}

def _secret(key: str, default: str = "") -> str:
    """Read from st.secrets, falling back to env, then default."""
    try:
        if key in st.secrets:
            return str(st.secrets[key])
    except Exception:
        pass
    return os.getenv(key, default)


# Trading pages exist only on the local desktop (see app.py). Everything guarded by
# this flag is inert on the hosted app.
_TRADING_UI = os.getenv("TRADING_UI", "").strip() == "1"


def _drop_missing_choices(key: str, options: list) -> None:
    """With several pages the router keeps widget values across page switches; a kept
    multiselect value that is no longer an option would raise. Trim it first."""
    if _TRADING_UI and key in st.session_state:
        cur = list(st.session_state[key] or [])
        kept = [v for v in cur if v in options]
        if kept != cur:
            st.session_state[key] = kept or list(options)


def _to_csv(rows: list[dict]) -> str:
    import csv
    import io

    if not rows:
        return ""
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=list(rows[0].keys()))
    w.writeheader()
    w.writerows(rows)
    return buf.getvalue()


# Cached remote reads: the sidebar caption + freshness banner run on EVERY
# Streamlit rerun (each click/keystroke), and snapshot_meta downloads the FULL
# ~40MB candidates parquet just to count rows. health.json carries the same
# fields at ~1KB; ttl self-refreshes after the daily publish.
@st.cache_data(ttl=900, show_spinner=False)
def _health_cached(source) -> dict:
    return snapshot.load_health(source)


@st.cache_data(ttl=900, show_spinner=False)
def _meta_cached(source) -> dict:
    # fallback for pre-health snapshots only — this is the expensive call
    return snapshot.snapshot_meta(source)


def _freshness_banner(source) -> None:
    """Dead-man-switch banner: surface a succeeded-but-stale snapshot.

    A green Actions run only means the script didn't crash. This reads the
    health sidecar (falling back to snapshot meta) and shows a loud warning when
    the price data is old, with how to diagnose it. Warn thresholds mirror the
    Telegram health line (daily_scan) so the two trust surfaces can't disagree.
    """
    from datetime import date

    h = _health_cached(source)
    last_run = h.get("last_run_utc")
    # one date per market: the scan runs during the Korean session, so the newest date alone
    # says nothing about how old the US prices are
    by_market = h.get("last_price_by_market") or {}
    last_price = min(by_market.values(), default=None) or h.get("last_price_date") or _meta_cached(source).get("last_date")

    stale_days = None
    if last_price:
        try:
            stale_days = (date.today() - date.fromisoformat(str(last_price)[:10])).days
        except ValueError:
            pass

    parts = []
    if last_run:
        parts.append(f"마지막 스캔 {str(last_run)[:16]}Z")
    if by_market:
        parts.append("시세 " + ", ".join(f"{'한국' if m == 'KR' else '미국'} {d[5:]}" for m, d in by_market.items()))
    elif last_price:
        parts.append(f"시세 {last_price}")
    if h.get("snapshot_tickers") is not None:
        parts.append(f"{h['snapshot_tickers']}종목")
    fa, va = h.get("fundamentals_available"), h.get("valuations_available")
    if fa is not None:
        parts.append(f"펀더 {fa:.0%}")
    if va is not None:
        parts.append(f"밸류 {va:.0%}")
    sf = h.get("signal_fill") or {}
    fill = min(sf.values()) if sf else None
    if fill is not None:
        parts.append(f"신규신호 {fill:.0%}")
    info = " · ".join(parts)

    degraded = ((fa is not None and fa < 0.8) or (fill is not None and fill < 0.5))
    if stale_days is not None and stale_days > 5:
        st.error(
            f"⚠️ 스냅샷이 오래됐습니다 — 마지막 시세가 {stale_days}일 전. 일일 스캔이 멈췄을 수 "
            f"있어요. 진단: `gh run list`(Actions 성공 여부) · `git fetch origin data`(원격 신선도). "
            + (f"\n\n{info}" if info else "")
        )
    elif degraded:
        st.warning(f"⚠️ 데이터 품질 저하 — {info} (펀더 커버리지/신규신호 채움률이 낮아 "
                   "펀더 신호가 부분적으로 중립 처리될 수 있어요)")
    elif info:
        st.caption(f"🟢 {info}")


def render_param(p: Param, key_prefix: str):
    wkey = f"{key_prefix}.{p.key}"
    if _TRADING_UI:
        st.session_state.setdefault("_param_keys", set()).add(wkey)
    if p.kind == "int":
        return st.slider(p.label, int(p.min), int(p.max), int(p.default),
                         step=int(p.step or 1), help=p.help, key=wkey)
    if p.kind == "float":
        return st.number_input(p.label, float(p.min), float(p.max), float(p.default),
                               step=float(p.step or 0.1), help=p.help, key=wkey)
    if p.kind == "bool":
        return st.checkbox(p.label, bool(p.default), help=p.help, key=wkey)
    if p.kind == "select":
        return st.selectbox(p.label, p.choices, index=p.choices.index(p.default),
                            help=p.help, key=wkey)
    return p.default


# ---- Investing style <-> checkboxes and weights (keys: src.style, on.*, w.*, grpon.*) ----
GROUPS = evidence.look_groups()
OPTIONS = {f.key: f for _title, fs in GROUPS for f in fs}


def _ticked() -> dict[str, float]:
    """Ticked indicators with their weights; bonus filters (실적) have no weight."""
    ss = st.session_state
    return {k: float(ss.get(f"w.{k}", evidence.suggested_weight(f))) for k, f in OPTIONS.items()
            if ss.get(f"on.{k}") and not f.is_bonus}


def _sync_style() -> None:
    """A checkbox or weight was changed by hand: show the style it still amounts to, else 직접 고르기."""
    ss = st.session_state
    ss["src.style"] = evidence.match_style(_ticked(), ss.get("w.base", evidence.BASE_WEIGHT))
    for gi, (_title, fs) in enumerate(GROUPS):
        ss[f"grpon.{gi}"] = all(ss.get(f"on.{f.key}") for f in fs)


def _apply_style(base_too: bool = True) -> None:
    """A style was picked: set every checkbox and weight to it. 직접 고르기 keeps what is ticked."""
    ss = st.session_state
    if ss["src.style"] is None:     # the active style was pressed again: a bar button can be switched off, a style cannot
        _sync_style()
        return
    chosen = evidence.style(ss["src.style"])
    if chosen is None:
        return
    for k, f in OPTIONS.items():
        ss[f"on.{k}"] = k in chosen.weights
        ss[f"w.{k}"] = float(chosen.weights.get(k, evidence.suggested_weight(f)))
    if base_too:                    # not after the slider has been drawn in this run
        ss["w.base"] = evidence.BASE_WEIGHT
    for gi, (_title, fs) in enumerate(GROUPS):
        ss[f"grpon.{gi}"] = all(f.key in chosen.weights for f in fs)


# ---- Sidebar: base screen + universe ----
st.sidebar.header("기본 스크린")
base = base_filters()[0]
base_params = {}
with st.sidebar:  # render_param uses bare st.* — anchor it to the sidebar
    for p in base.params:
        base_params[p.key] = render_param(p, "base")

weights: dict[str, float] = {}
st.session_state.setdefault("w.base", float(base.weight))
weights[base.key] = st.sidebar.slider(
    f"가중치 · {base.label}", 0.0, 1.0, step=0.05, key="w.base", on_change=_sync_style,
    help="합성 점수에서 이 요소의 상대 비중 (활성 요소들로 정규화됨).",
)

def _stype(c):
    # getattr fallback: tolerate older cached candidates without security_type
    return getattr(c, "security_type", "common")


# ---- Sidebar: data source (+ load action, run before the display filter) ----
st.sidebar.header("데이터 소스")
SNAP_URL = _secret("SNAPSHOT_URL", "")  # raw GitHub URL on the hosted app
snap_available = bool(SNAP_URL) or snapshot.DEFAULT_PATH.exists()
source = st.sidebar.radio(
    "후보 가져오기",
    ["최신 스냅샷 (빠름)", "라이브 스캔 (로컬)"],
    index=0 if snap_available else 1, key="src.source",
    help="스냅샷: 매일 자동 스캔된 후보를 즉시 로드. 라이브: 지금 시세를 받아 스캔(로컬·느림).",
)
live_mode = source.startswith("라이브")
years = base_params.get("years", 5)

def _bump_generation() -> None:
    """Invalidate the apply_filters memo — call at every candidates assignment."""
    st.session_state["gen"] = st.session_state.get("gen", 0) + 1


_hosted = _secret("HOSTED", "") == "1"

if live_mode:
    if _hosted:
        st.sidebar.info("라이브 스캔은 **로컬 전용**입니다 — 호스팅 환경에선 시세 수집이 "
                        "차단돼 결과가 비어요. 로컬 앱(run_app.bat)에서 사용하세요.")
    markets = st.sidebar.multiselect("시장", ["KR", "US"], default=["KR", "US"], key="src.markets")
    type_labels = st.sidebar.multiselect(
        "종목 유형", [TYPE_LABELS[t] for t in SECURITY_TYPES], default=[TYPE_LABELS["common"]],
        key="src.types", help="스캔에 포함할 증권 유형. 기본은 보통주만.",
    )
    _label_to_type = {v: k for k, v in TYPE_LABELS.items()}
    include_types = [_label_to_type[lbl] for lbl in type_labels] or ["common"]
    limit = st.sidebar.number_input("스캔 종목 수 제한 (0=전체)", 0, 10000, 200, step=50, key="src.limit",
                                    help="처음엔 작게. 전체 스캔은 오래 걸립니다.")
    if st.sidebar.button("🔄 라이브 스캔", type="primary", disabled=_hosted):
        if not markets:
            st.sidebar.error("시장을 하나 이상 선택하세요.")
        else:
            prog = st.sidebar.progress(0.0, text="시작…")

            def cb(i, total, ticker):
                prog.progress(i / total, text=f"{i}/{total}  {ticker}")

            new_cands = engine.build_candidates(
                markets, base_params=base_params, years=int(years),
                limit=(int(limit) or None), progress_cb=cb, include_types=include_types,
            )
            prog.empty()
            # 0-row scan must NOT wipe an already-loaded snapshot (typical on a
            # host where fetches are blocked): keep the old candidates.
            if not new_cands and st.session_state.get("candidates"):
                st.sidebar.error("라이브 스캔 결과 0종목 — 이전에 로드된 후보를 유지합니다. "
                                 "(호스팅 환경에선 시세 fetch가 차단됩니다)")
            else:
                st.session_state["candidates"] = new_cands
                st.session_state["scan_meta"] = {"src": "라이브", "n": len(new_cands)}
                _bump_generation()
else:
    # sidebar caption from the ~1KB health.json (cached), NOT snapshot_meta —
    # that call downloads the full ~40MB parquet and used to run every rerun.
    _h = _health_cached(SNAP_URL or None)
    _n_tk, _lastd = _h.get("snapshot_tickers"), _h.get("last_price_date")
    _mkts = _h.get("markets") or []
    if not _n_tk:  # pre-health snapshot: one cached expensive fallback
        _sm = _meta_cached(SNAP_URL or None)
        _n_tk, _lastd, _mkts = _sm.get("tickers"), _sm.get("last_date"), _sm.get("markets", [])
    if _n_tk:
        st.sidebar.caption(f"스냅샷 {_n_tk}종목 · 최종 {_lastd or '?'} · {'+'.join(_mkts)}")
    if st.sidebar.button("📥 최신 스냅샷 불러오기", type="primary") or (
        st.session_state.get("candidates") is None and snap_available
    ):
        with st.spinner("스냅샷 로드 중…"):
            # fail-soft: a transient raw.githubusercontent blip (or the daily
            # force-push race) must show a clean retry message, not a traceback
            # (requests errors embed the snapshot URL). Previously loaded
            # candidates survive because we only assign on success.
            try:
                loaded = snapshot.load_candidates(SNAP_URL or None)
            except Exception as e:  # noqa: BLE001
                st.error(f"스냅샷 로드 실패({type(e).__name__}) — 일시적 네트워크 오류일 수 "
                         "있어요. 잠시 후 **📥 최신 스냅샷 불러오기**를 다시 눌러주세요. "
                         "(지속되면 `gh run list`로 일일 스캔 상태 확인)")
                loaded = None

            # Prime the enrichment caches from the sidecars so relative-strength,
            # valuation and fundamentals work on the host without live fetches
            # (^GSPC/KS11, yfinance.info, DART are blocked/rate-limited there).
            # Each is an optimization: if a sidecar is missing/old or priming
            # fails, the filter just falls back to live/neutral — never crash the
            # whole app on load.
            # getattr-by-name (not snapshot.fn directly) so a stale/old snapshot
            # module missing a newer prime_* function degrades gracefully instead
            # of raising AttributeError before the try/except can catch it.
            def _prime(fn_name):
                fn = getattr(snapshot, fn_name, None)
                if fn is None:
                    st.sidebar.caption(f"⚠️ {fn_name} 없음 — 배포 코드 갱신 필요(앱 Reboot)")
                    return {}
                try:
                    return fn(SNAP_URL or None)
                except Exception as e:  # noqa: BLE001
                    st.sidebar.caption(f"⚠️ 사전계산 로드 일부 실패: {type(e).__name__}")
                    return {}

            if loaded is not None:
                primed = _prime("prime_benchmarks")
                primed_val = _prime("prime_valuations")
                primed_fund = _prime("prime_fundamentals")
        if loaded is not None:
            st.session_state["candidates"] = loaded
            st.session_state["scan_meta"] = {"src": "스냅샷", "n": len(loaded),
                                             "bench": sorted(primed.keys())}
            st.session_state["primed"] = {"val": len(primed_val), "fund": len(primed_fund),
                                          "filled": evidence.filled(primed_fund, primed_val)}
            if primed_fund:
                # The snapshot is the only source here: names outside the sidecars (ETFs, funds,
                # warrants) are "no data", never a live request each while the page loads.
                for c in loaded:
                    c.fundamentals = primed_fund.get(c.ticker) or FundamentalsBundle(available=False)
                    c.valuation = primed_val.get(c.ticker) or ValuationBundle(available=False)
                if "src.style" not in st.session_state and not _ticked():
                    st.session_state["src.style"] = evidence.DEFAULT     # first visit: validated ranking
                    _apply_style(base_too=False)
            _bump_generation()

cands = st.session_state.get("candidates")

# ---- Sidebar: display filters (between data source and indicator filters) ----
shown: list = []
if cands:
    st.sidebar.header("표시 필터 (시장·유형)")
    present_markets = sorted({c.market for c in cands})
    present_types = [t for t in SECURITY_TYPES if any(_stype(c) == t for c in cands)]
    _drop_missing_choices("disp.markets", present_markets)
    _drop_missing_choices("disp.types", [TYPE_LABELS[t] for t in present_types])
    sel_markets = st.sidebar.multiselect("시장", present_markets, default=present_markets,
                                         key="disp.markets")
    _l2t = {v: k for k, v in TYPE_LABELS.items()}
    _companies = [t for t in present_types if t in ("common", "preferred")] or present_types
    sel_type_labels = st.sidebar.multiselect(
        "종목 유형", [TYPE_LABELS[t] for t in present_types],
        default=[TYPE_LABELS[t] for t in _companies], key="disp.types",
        help="처음에는 보통주·우선주만 봅니다. 과거 시험을 한 대상이 회사뿐이고, ETF·펀드·워런트에는 재무제표가 "
             "없습니다. 보려면 목록에서 추가하세요.",
    )
    sel_types = {_l2t[lbl] for lbl in sel_type_labels}
    shown = [c for c in cands
             if c.market in set(sel_markets) and _stype(c) in sel_types]

# ---- Sidebar: investing style, then every indicator by what it looks at ----
def _toggle_group(gkey: str, keys: list[str]) -> None:
    # master checkbox: push its new value down to every filter in the group
    val = st.session_state[gkey]
    for k in keys:
        st.session_state[f"on.{k}"] = val
    _sync_style()


st.sidebar.header("보조지표")
_style_names = [x.name for x in evidence.styles()] + [evidence.CUSTOM]
if st.session_state.get("src.style") not in _style_names:
    st.session_state["src.style"] = evidence.CUSTOM
_filled = {} if live_mode else st.session_state.get("primed", {}).get("filled", {})
_waiting = {k for k, share in _filled.items() if share == 0}
_style = evidence.style(st.session_state["src.style"])
st.sidebar.caption(f"지금 켜진 구성: **{st.session_state['src.style']}** (결과 표 위의 '투자 스타일'에서 한 번에 바꿉니다)")
st.sidebar.caption(evidence.LEGEND)


def _style_bar() -> None:
    """Above the results, not in the sidebar: on a phone the sidebar is folded away, and this is the first thing to try."""
    st.segmented_control(
        "투자 스타일 — 고르면 그 방식의 지표와 가중치가 한 번에 켜집니다", _style_names, key="src.style", on_change=_apply_style,
        help="체크나 가중치를 직접 바꾸면 '직접 고르기'로 바뀝니다. 구성은 시험 전에 정했고, 성적이 나빠도 고치지 않았습니다.  \n"
             "예측력은 점수 순서와 이후 수익 순서가 맞은 정도입니다. 0이면 동전 던지기, 0.1이면 쓸 만한 수준입니다.",
    )
    if _style is None:
        st.caption("지표와 가중치를 직접 정한 상태입니다. 이 조합 전체를 시험한 기록은 없습니다.")
        return
    st.caption(f"{_style.who}.  \n" + evidence.style_line(_style, full=_style.name != evidence.DEFAULT).replace("  \n", " / "))
    if _waiting & set(_style.weights):
        st.info("⏳ 이 스타일에 쓰는 재무 자료가 아직 스냅샷에 없습니다. 매일 밤 스캔이 사흘에 걸쳐 채웁니다. 그때까지 이 순위는 믿지 마세요.")

selected: dict[str, dict] = {}
for gi, (gtitle, gfilters) in enumerate(GROUPS):
    with st.sidebar.expander(gtitle, expanded=gtitle != evidence.USELESS_GROUP):
        gkeys = [f.key for f in gfilters]
        for k in gkeys:
            st.session_state.setdefault(f"on.{k}", False)
        st.checkbox(
            "전체 켜기/끄기", key=f"grpon.{gi}",
            on_change=_toggle_group, args=(f"grpon.{gi}", gkeys),
            help="이 묶음의 지표를 한 번에 켜고 끕니다. 그 뒤에 하나씩 바꿔도 됩니다.",
        )
        for flt in gfilters:
            share = _filled.get(flt.key, 1.0)
            note = " ⏳ 데이터 준비 중" if share == 0 else f" · 자료 {share:.0%}" if share < 0.5 else ""
            if not st.checkbox(evidence.label(flt) + note, key=f"on.{flt.key}", help=evidence.explain(flt),
                               on_change=_sync_style):
                continue
            # collapsed: a style turns on up to 6 indicators at once — auto-opened settings
            # panels would swallow the sidebar
            with st.expander("⚙️ 가중치·설정", expanded=False):
                params = {p.key: render_param(p, flt.key) for p in flt.params}
                # bonus filters add to the score directly (no weighted-average slot)
                if not flt.is_bonus:
                    st.session_state.setdefault(f"w.{flt.key}", evidence.suggested_weight(flt))
                    weights[flt.key] = st.slider(f"가중치 · {flt.label}", 0.0, 1.0, step=0.05,
                                                 key=f"w.{flt.key}", on_change=_sync_style)
            if weights.get(flt.key) == 0 and not flt.is_bonus:
                st.caption("가중치가 0이라 값만 보이고 순위는 그대로입니다. 순위에 넣으려면 ⚙️에서 가중치를 올리세요.")
            selected[flt.key] = params

news_us = bool(os.getenv("NEWSAPI_KEY", "").strip())                    # US: NewsAPI
news_kr = bool(os.getenv("NAVER_CLIENT_ID", "").strip()
               and os.getenv("NAVER_CLIENT_SECRET", "").strip())        # KR: Naver
if any(get(k).needs_news for k in selected):
    if not news_us and not news_kr:
        st.sidebar.warning("뉴스 필터가 켜졌지만 키가 없습니다 — US는 NEWSAPI_KEY, KR은 "
                           "NAVER_CLIENT_ID/SECRET이 .env에 필요합니다. 결과가 비게 됩니다.")
    elif news_us and not news_kr:
        st.sidebar.info("뉴스: US만 동작합니다(NewsAPI). KR은 NAVER_CLIENT_ID/SECRET이 없어 중립 처리됩니다.")
    elif news_kr and not news_us:
        st.sidebar.info("뉴스: KR만 동작합니다(네이버). US는 NEWSAPI_KEY가 없어 중립 처리됩니다.")

_fund_primed = st.session_state.get("primed", {}).get("fund", 0)
if (any(get(k).needs_fundamentals for k in selected)
        and not os.getenv("DART_API_KEY", "").strip() and not _fund_primed):
    st.sidebar.info("펀더멘털 필터: DART_API_KEY가 없어 KR 종목은 중립(50점, 제외 안 함) 처리됩니다. US는 정상 동작합니다.")

# ---- Main ----
def _regime_badges() -> str:
    """시장 레짐(200일선) 배지 — 신규 진입 규칙의 지금 상태(일일 알림의 '시장:' 라인과 동일 기준).

    위험 규칙으로 유지한다. 처음 근거였던 'KR 위 −2.8% vs 아래 −16.6%'는 상폐 종목만 담긴 날짜의 수치였고
    (weight-optimization-2026-12-22 §9), 2027-01 계좌 단위 검증도 이 규칙이 수익이나 낙폭에 도움이 되는지
    가리지 못했다(docs/매매-구조-검증-2027-01-01.md §5.8). 벤치마크는 스냅샷 사이드카로 primed — 없으면 배지 생략(fail-soft).
    """
    try:
        from screener import benchmark as _bench

        # cached/primed only (peek) — get_benchmark() would live-fetch on a
        # cache miss and block first paint on the hosted app. getattr guards
        # the stale-deploy case where the cached module predates peek().
        _peek = getattr(_bench, "peek", None)
        if _peek is None:
            return ""
        chips = []
        for mk in ("KR", "US"):
            s = _peek(mk)
            if s is None or len(s) < 200:
                continue
            above = float(s.iloc[-1]) >= float(s.tail(200).mean())
            chips.append(
                f":green-badge[▲ {mk} 200일선 위 · 배치 양호]" if above
                else f":red-badge[▼ {mk} 200일선 아래 · 신규 배치 주의]"
            )
        return "  ".join(chips)
    except Exception:  # noqa: BLE001 — 배지는 보너스, 앱을 깨뜨리지 않는다
        return ""


st.markdown("## 📉 폭락주 스크리너")
st.caption("5년 고가 대비 폭락주 중 **회복 가능성 순 랭킹** — 점수는 매수 신호가 아니라 *먼저 볼 순서*입니다.")
_reg = _regime_badges()
if _reg:
    st.markdown(_reg)

if not live_mode:
    _freshness_banner(SNAP_URL or None)

with st.expander("ℹ️ 점수는 어떻게 매겨지나 · 보조지표 활용법 (처음이면 펼쳐보세요)", expanded=False):
    st.markdown(
        """
#### 📊 `점수` 칼럼은 이렇게 만들어져요
- 켜 둔 **모든 지표 + 기본 폭락 스크린**이 각각 **0~100점**을 매기고, 그 점수들을 **가중치로 가중평균**합니다. 가중치 합으로 나누니 점수는 **항상 0~100**이에요.
- 기본 폭락 점수는 **종 모양 곡선**: 고가 대비 **−65% 부근에서 정점(100점)**, 너무 얕거나(−50%) 너무 깊으면(−95%↑ = 상폐 위험) 점수가 낮아져요.
- **카탈리스트(실적)**만 예외 — 가중평균이 아니라 **보너스로 가산**(합계 100 초과 가능).
- **자료가 모자란 종목은 맨 아래로** 내립니다. 켠 지표의 절반 이상이 자료 없음이거나, 기본 모델에 필요한 재무 4가지 중 하나라도 없으면 점수 칸을 비웁니다. 남은 지표 한두 개로 매긴 점수가 1등이 되는 일을 막기 위해서예요.

#### 🎯 투자 스타일 (결과 표 바로 위)
- 처음 열면 **기본 모델**이 켜져 있어요. 일일 알림·추천과 같은 점수라, 표의 순서가 곧 검증된 순위입니다.
- 다른 스타일을 고르면 지표와 가중치가 한꺼번에 바뀝니다: `퀄리티형`(AQR·MSCI Quality) · `마법공식형`(그린블라트) · `딥밸류형`(그레이엄·클라만) · `저위험형`(저변동성 펀드) · `추세 전환형`(오닐·미너비니) · `성장형`(린치).
- 고르면 바로 아래에 **그 스타일의 과거 성적을 기본 모델과 비교한 줄**이 나와요. 기본 모델보다 나쁜 스타일도 그대로 적었습니다.
- 체크나 가중치를 하나라도 직접 바꾸면 **직접 고르기**로 바뀝니다.

#### 🎛 지표 고르기
- 지표는 **무엇을 보는지**에 따라 묶여 있어요: 수익성·퀄리티 / 재무 안전 / 가치 / 성장 / 추세·모멘텀 / 변동성·위험 / 뉴스·일정 / 효과 없음으로 확인된 것.
- 이름 앞 표시 두 개는 **과거 시험 결과(왼쪽 한국, 오른쪽 미국)**: 🟢 유효 · 🟡 약함 · 🔁 기본 모델에 이미 있는 정보 · ⚪ 효과 없음 · ❔ 시험 못 함. **⭐** 는 기본 모델에 든 5개. 물음표에 마우스를 올리면 뜻과 숫자가 나와요.
- 새로 켠 지표는 **가중치 0.10**으로 들어가 순위가 바로 바뀝니다. 효과가 없다고 확인된 지표는 0으로 시작해요(값만 보임).
- 각 지표 ⚙️의 **`통과 최소 점수`**: `0`이면 점수에만 반영, 올리면 그 점수 미만 종목을 **표에서 뺍니다**.
- 외부 자료를 못 받은 지표는 **점수에서 빠지고** 위에 ⚠️ 안내가 떠요. **⏳ 데이터 준비 중**은 새로 생긴 재무 항목이라 매일 밤 스캔이 사흘에 걸쳐 채우는 중이라는 뜻입니다.

**표의 `핵심기여` 칼럼** = 점수 중 ⭐ 지표가 차지하는 비중. **행을 클릭**하면 아래 `🔍 점수 분해`에서 요소별 기여와 ATR 손절 초안까지 볼 수 있어요.

#### 🔬 과거 시험에서 알게 된 것
- **점수는 '먼저 볼 순서'다.** 폭락주를 그냥 사면 동전 던지기에 가깝고(승률 약 40%), 재무 지표 없이 가격 지표만 쓰면 최상위가 오히려 나빴어요.
- **차분한 종목이 살아남는다.** 덜 출렁이는 종목(ATR·장기 변동성)이 두 시장에서 가장 꾸준했어요.
- **한국에서는 '싼 폭락주'가 더 나았다.** 자산·매출·현금흐름에 비해 싼 종목의 이후 순위가 두 시기 모두 좋았어요. 미국에서는 2025년 이후 통하지 않았어요.
- **추세·거래량 신호는 폭락주에서 효과가 없거나 반대였다.** 이미 오르기 시작한 종목을 따라가는 방식은 두 시장 모두 기본 모델보다 나빴어요.
- **기본 모델도 늘 통하지는 않았다.** 한국은 2025년 급등장에서 순위가 거의 맞지 않았고(예측력 0.00), 미국은 통했어요(0.12). 200일선 규칙은 위험 규칙으로 유지해요. 수익이나 낙폭에 도움이 되는지는 검증에서 가리지 못했어요(2027-01).
- 자세히: `docs/월가-지표-옵션-2026-12-23.md` · `docs/indicator-guide.md` · `docs/점수-활용-가이드.md`.

> ⚠️ 이 도구는 매수 추천이 아니라 **검토 후보 발굴기**입니다. 최종 판단은 직접 하세요. 개별 보장 없음(최악 −100%) — **분산·손절** 필수.
"""
    )

if not cands:
    if live_mode:
        st.info("좌측에서 시장·기준을 정하고 **라이브 스캔**을 누르세요.")
    else:
        st.info("매일 자동 스캔된 **스냅샷**을 불러오세요. 보조지표·가중치는 즉시 반영됩니다.")
else:
    meta = st.session_state.get("scan_meta", {})
    # Memoize the full-list scoring pass: every rerun (row click, search
    # keystroke, chart toggle) re-enters this script, and apply_filters over
    # ~1.5-2k tickers costs seconds on Cloud CPU. Keyed on everything that can
    # change the result; the generation counter (bumped at both candidates-
    # assignment sites) invalidates on any reload, so no staleness path exists.
    import json as _json

    _memo_key = _json.dumps({
        "v": 2, "gen": st.session_state.get("gen", 0),
        "base": base_params, "sel": selected, "w": weights,
        "mkts": sorted(sel_markets), "types": sorted(sel_types),
    }, sort_keys=True, ensure_ascii=False, default=str)
    _memo = st.session_state.get("_rows_memo")
    if _memo is not None and _memo.get("key") == _memo_key:
        rows, diag = _memo["rows"], _memo["diag"]
    else:
        diag = {}
        rows = engine.apply_filters(shown, base_params=base_params, selected=selected,
                                    weights=weights, diag=diag)
        # Rows without enough data go below the ranked ones instead of floating to the top on the
        # drawdown score alone. With the default model this is the daily alert's own rule.
        _w_on = {k: weights.get(k, 0.0) for k in selected if not get(k).is_bonus}
        _all_fund4 = set(engine.FUND4) <= set(selected)
        for r in rows:
            r["_thin"] = evidence.thin_data(r, _w_on) or (_all_fund4 and bool(engine.fund4_missing(r)))
        rows.sort(key=lambda r: r["_thin"])
        st.session_state["_rows_memo"] = {"key": _memo_key, "rows": rows, "diag": diag}
    # One consolidated notice for filters that got no usable data for *every*
    # evaluated ticker (neutral-for-all → no effect on count or ranking; common
    # on the hosted app where live external fetches are blocked).
    inert = [get(k).label for k in selected
             if k not in _waiting and (d := diag.get(k)) and d[1] > 0 and d[0] == d[1]]
    _wait_on = [get(k).label for k in selected if k in _waiting]
    if _wait_on:
        st.info("⏳ **데이터 준비 중:** " + " · ".join(f"`{lbl}`" for lbl in _wait_on)
                + " — 새로 넣은 재무 항목이라 이 스냅샷에는 아직 없습니다. 매일 밤 스캔이 사흘에 걸쳐 채우고, "
                  "그때까지는 순위에 반영하지 않습니다.")
    if inert:
        st.warning(
            "⚠️ 데이터를 못 받아 **중립(50) 처리**된 지표 — 순위·결과 수에 영향 없음: "
            + " · ".join(f"`{lbl}`" for lbl in inert)
            + "  \n(배포 환경에선 외부 데이터(벤치마크·재무·밸류) 실시간 호출이 차단될 수 있어요.)"
        )

    _tiers = label_tiers()                      # label -> (tier idx, 핵심/보강/확증/제외)
    _core_labels = {lbl for lbl, (gi, _s) in _tiers.items() if gi == 0}
    _groups = display_groups()
    _core_keys = {f.key for f in _groups[0][1]} if _groups else set()

    def _core_share(r: dict):
        """점수 중 ⭐ 핵심(검증 엣지) 신호가 차지하는 비중(%) — '펀더가 받치는 점수' 판별기.

        None = 이 종목은 핵심 신호가 전부 데이터 없음(중립 처리) — 0%(신호가 낮게
        평가됨)와는 다른 상태라 빈 칸으로 구분한다.
        """
        core_parts = [p["기여"] for p in r.get("_parts", []) if p["요소"] in _core_labels]
        if not core_parts:
            return None
        total = r.get("점수") or 0.0
        if total <= 0:
            return 0.0
        return round(sum(core_parts) / total * 100.0)

    def _fmt_price(market: str, v: float) -> str:
        return f"₩{v:,.0f}" if market == "KR" else f"${v:,.2f}"

    n_thin = sum(r["_thin"] for r in rows)
    _style_bar()
    hdr_l, hdr_m, hdr_r = st.columns([5, 3, 2], vertical_alignment="bottom")
    with hdr_l:
        st.subheader(f"결과 {len(rows)}종목")
        st.caption(f"점수순 · 표시 {len(shown)}/{meta.get('n', len(cands))}종목"
                   f"({meta.get('src', '?')}) · 스타일 **{st.session_state['src.style']}** · 지표 {len(selected)}개"
                   + (f" · 자료 부족 {n_thin}종목은 순위 없이 맨 아래" if n_thin else "")
                   + " · **행을 클릭하면 아래에 점수 분해**")
    with hdr_m:
        q = st.text_input("종목 검색", key="table.q", label_visibility="collapsed",
                          placeholder="🔎 티커/종목명 검색")
    with hdr_r:
        view = st.segmented_control("표시 컬럼", ["핵심", "전체"], default="핵심",
                                    key="table.view", label_visibility="collapsed")

    if not selected and len(rows) > 1:
        st.info("ℹ️ 지금은 **기본 폭락 점수뿐**이라 동점이 많아 순위를 가릴 수 없습니다 — "
                "위 **투자 스타일**에서 **기본 모델**을 고르면 검증된 순위가 됩니다.")

    if rows:
        # column visibility follows the *selection* (not rows[0]'s data
        # availability — a top row with no fundamentals data would otherwise
        # hide the 핵심기여 column for everyone)
        core_active = bool(_core_keys & set(selected))
        for i, r in enumerate(rows, 1):
            r["_rank"] = None if r["_thin"] else i      # global rank, stable across the search filter
        ql = (q or "").strip().lower()
        rows_view = [r for r in rows
                     if not ql
                     or ql in r["ticker"].lower() or ql in str(r["name"]).lower()]
        if not rows_view:
            st.info(f"🔎 '{q}' 검색 결과가 없습니다 — 검색어를 지우면 전체 {len(rows)}종목이 다시 보입니다.")
            st.stop()

        table_rows = []
        detail_cols: list[str] = []
        base_label = base.label
        for r in rows_view:
            tr = {"순위": r["_rank"], "ticker": r["ticker"], "name": r["name"],
                  "market": r["market"], "점수": None if r["_thin"] else r["점수"],
                  "가격": _fmt_price(r["market"], r["close"]), "하락률": r["하락률"]}
            if core_active:
                tr["핵심기여"] = _core_share(r)
            for k, v in r.items():
                if k.startswith("_") or k in tr or k in ("close", base_label):
                    continue
                tr[k] = v
                if k not in detail_cols:
                    detail_cols.append(k)
            table_rows.append(tr)

        front = ["순위", "ticker", "name", "market", "점수"]
        if core_active:
            front.append("핵심기여")
        front += ["가격", "하락률"]
        cols = front + (detail_cols if view == "전체" else [])

        colcfg: dict[str, object] = {
            "순위": st.column_config.NumberColumn("순위", width="small", format="%d"),
            "ticker": st.column_config.TextColumn("티커", width="small", pinned=True),
            "name": st.column_config.TextColumn("종목명", width="medium"),
            "market": st.column_config.TextColumn("시장", width="small"),
            "점수": st.column_config.ProgressColumn(
                "점수", min_value=0, max_value=100, format="%.1f",
                help="가중평균 합성점수(0~100) — 매수 신호가 아니라 '먼저 볼 순서'인 랭킹 필터"),
            "핵심기여": st.column_config.NumberColumn(
                "핵심기여", format="%.0f%%",
                help="점수 중 ⭐ 기본 모델 지표(펀더·피오트로스키·ATR·Altman·GP)의 비중 — "
                     "높을수록 '펀더가 받치는 점수'라 신뢰도가 높습니다"),
            "가격": st.column_config.TextColumn("현재가", width="small"),
            "하락률": st.column_config.NumberColumn(
                "하락률", format="-%.0f%%", help="N년 최고가 대비 낙폭(종가 기준)"),
        }
        for lbl in detail_cols:
            colcfg[lbl] = st.column_config.TextColumn(lbl)

        # Fold a fingerprint of the visible row set into the widget key: Streamlit
        # keeps a keyed dataframe's positional selection across reruns even when
        # the data changes, so a shrunken/re-sorted result set would otherwise
        # leave an orphaned index (crash) or silently select the wrong ticker.
        import hashlib

        _fp = hashlib.md5("|".join(tr["ticker"] for tr in table_rows).encode()).hexdigest()[:10]
        event = st.dataframe(
            table_rows, width="stretch", hide_index=True, column_order=cols,
            column_config=colcfg, height=min(521, 42 + 35 * len(table_rows)),
            row_height=35, on_select="rerun", selection_mode="single-row", placeholder="—",
            key=f"results.table.{_fp}",
        )
        try:
            _sel = event.selection.rows  # positional index into table_rows
        except Exception:  # noqa: BLE001 — older streamlit or no selection support
            _sel = []
        # belt-and-braces bounds check on top of the fingerprint key
        sel_idx = _sel[0] if _sel and _sel[0] < len(rows_view) else 0

        st.download_button(
            "⬇ 결과 CSV",
            # an unranked row must not come out on top of a list sorted by score later on
            data=_to_csv([{k: "" if k == "점수" and r["_thin"] else v for k, v in r.items()
                           if not k.startswith("_")} for r in rows]),
            file_name="screener_results.csv",
            mime="text/csv",
        )

        # ---- 🔍 점수 분해 2.0: 행 클릭 → 왜 이 점수인지 ----
        r = rows_view[sel_idx]
        parts = r.get("_parts") or []
        with st.container(border=True):
            t_l, t_r = st.columns([8, 2], vertical_alignment="center")
            with t_l:
                st.markdown(f"#### 🔍 점수 분해 — {r['name']} ({r['ticker']})")
                stype = TYPE_LABELS.get(r.get("_security_type", ""), "")
                chips = [f":gray-badge[{r['market']}]"]
                if stype:
                    chips.append(f":gray-badge[{stype}]")
                chips.append(f":orange-badge[고점 대비 −{r['하락률']:.0f}%]")
                if r.get("_missing"):
                    chips.append(f":violet-badge[데이터 없음 {len(r['_missing'])}]")
                if r["_thin"]:
                    chips.append(":red-badge[자료 부족 — 순위 밖]")
                st.markdown(" ".join(chips))
            with t_r:
                churl = (f"https://finance.naver.com/item/main.naver?code={r['ticker']}"
                         if r["market"] == "KR"
                         else f"https://finance.yahoo.com/quote/{r['ticker']}")
                st.link_button("차트 ↗", churl, width="stretch")

            scores_all = [x["점수"] for x in rows if not x["_thin"]] or [x["점수"] for x in rows]
            med = sorted(scores_all)[len(scores_all) // 2]
            m1, m2, m3, m4 = st.columns(4)
            m1.metric("합성점수", f"{r['점수']:.1f}",
                      delta=f"{r['점수'] - med:+.1f} vs 중앙값",
                      help="가중평균 0~100 (카탈리스트 보너스는 가산). 랭킹용 — 절대 매수신호 아님")
            _cs = _core_share(r)
            m2.metric("핵심(엣지) 기여", f"{_cs:.0f}%" if _cs is not None else "—",
                      help="⭐ 기본 모델 5신호(펀더·F·ATR·Altman·GP)가 점수에서 차지하는 비중. "
                           "가격만으로 높은 점수는 최상위에서 역전됩니다(검증) — 펀더가 받치는지 확인하세요. "
                           "'—'는 핵심 지표가 꺼져 있거나 이 종목의 데이터가 없는 상태")
            m3.metric("순위", f"{r['_rank']} / {len(rows) - n_thin}" if r["_rank"] else "순위 밖",
                      help="켠 지표의 자료가 절반 넘게 없거나 기본 모델의 재무 4가지 중 빠진 것이 있으면 순위를 매기지 "
                           "않습니다. 왼쪽 점수는 있는 자료만으로 계산한 참고값입니다" if r["_thin"] else None)
            _atr = (r.get("_values") or {}).get("atr_risk")
            if _atr is not None and "atr_risk" in selected:
                _mult = float(selected["atr_risk"].get("stop_mult", 2.5))
                # floor at 0 like scripts/to_watchlist.py — extreme-ATR names
                # would otherwise show a negative 'stop price'
                _stop = max(0.0, r["close"] * (1 - _mult * _atr / 100.0))
                if _stop > 0:
                    m4.metric("ATR 손절 초안", _fmt_price(r["market"], _stop),
                              delta=f"-{_mult * _atr:.0f}% (ATR {_atr:.1f}%)", delta_color="off",
                              help=f"현재가 − {_mult}×ATR — 워치리스트 시드와 같은 공식. "
                                   "변동성이 클수록 손절이 멀어져 포지션을 줄여야 합니다.\n\n"
                                   + getattr(evidence, "STOP_NOTE", ""))      # getattr: 호스팅 재배포 직후의 옛 모듈
                else:
                    m4.metric("ATR 손절 초안", "TBD", delta=f"ATR {_atr:.1f}% 과대", delta_color="off",
                              help="손절폭(배수×ATR)이 가격을 넘어 의미 있는 손절가가 없습니다 — "
                                   "이런 초고변동 종목은 사이징 자체를 재고하세요")
            else:
                m4.metric("ATR 손절 초안", "—",
                          help="ATR 리스크/손절 지표를 켜면 손절 초안가가 계산됩니다")

            if _TRADING_UI:
                from screener.ui.desk import handoff

                # ATR 지표가 꺼져 있으면 손절가는 비워 넘기고, 주문 화면이 2.5×ATR을 제안한다
                _draft = (r["close"] * (1 - _mult * _atr / 100.0)
                          if _atr is not None and "atr_risk" in selected else None)
                handoff.order_button(r["market"], r["ticker"], r["name"], r["close"], _draft)
            elif _hosted:
                st.caption("보유·주문 화면은 로컬 PC 전용입니다.")

            try:
                _dark = st.context.theme.type == "dark"
            except Exception:  # noqa: BLE001
                _dark = True
            txt_color = "#d1d5db" if _dark else "#374151"

            if len(parts) <= 1:
                st.info("보조지표를 켜면 요소별 기여가 여기 분해됩니다 — 지금은 기본 폭락 점수뿐이에요. "
                        "위에서 투자 스타일을 골라 보세요.")
            else:
                import altair as alt

                bdf = pd.DataFrame(parts)
                bdf["티어"] = bdf["요소"].map(
                    lambda l: "보너스" if l.endswith("(보너스)")
                    else (_tiers.get(l, (None, "기본(낙폭)"))[1] if l in _tiers else "기본(낙폭)"))
                bdf = bdf.sort_values("기여", ascending=False).reset_index(drop=True)

                tier_domain = ["핵심", "보강", "확증", "참고", "제외", "기본(낙폭)", "보너스"]
                tier_range = ["#10b981", "#3b82f6", "#f59e0b", "#06b6d4", "#9ca3af", "#94a3b8", "#a855f7"]

                c1, c2 = st.columns([5, 6])
                with c1:
                    enc_y = alt.Y("요소:N", sort=None, title=None,
                                  axis=alt.Axis(labelLimit=140))
                    chart = alt.Chart(bdf).mark_bar(cornerRadiusEnd=3).encode(
                        x=alt.X("기여:Q", title="점수 기여"),
                        y=enc_y,
                        color=alt.Color("티어:N",
                                        scale=alt.Scale(domain=tier_domain, range=tier_range),
                                        legend=alt.Legend(orient="bottom", title=None,
                                                          columns=3)),
                        tooltip=["요소", "티어", "점수", "가중치", "기여"],
                    )
                    text = alt.Chart(bdf).mark_text(align="left", dx=4, color=txt_color).encode(
                        x="기여:Q", y=enc_y, text=alt.Text("기여:Q", format=".1f"))
                    st.altair_chart((chart + text).properties(
                        height=max(190, 34 * len(bdf) + 60)), width="stretch")
                with c2:
                    bdf2 = bdf.copy()
                    bdf2["상세"] = bdf2["요소"].map(
                        lambda l: r.get(l.removesuffix(" (보너스)"), ""))
                    st.dataframe(
                        bdf2[["요소", "점수", "가중치", "기여", "상세"]],
                        hide_index=True, width="stretch",
                        height=min(421, 42 + 35 * len(bdf2)), row_height=35,
                        column_config={
                            "요소": st.column_config.TextColumn("요소", width="medium"),
                            "점수": st.column_config.ProgressColumn(
                                "점수", min_value=0, max_value=100, format="%.0f",
                                help="이 지표가 매긴 0~100점 (가중 전)"),
                            "가중치": st.column_config.NumberColumn("가중치", format="%.2f"),
                            "기여": st.column_config.NumberColumn(
                                "기여", format="%.1f",
                                help="가중치 × 점수 ÷ Σ가중치 — 합성점수에 실제로 더해진 양"),
                            "상세": st.column_config.TextColumn("상세"),
                        },
                    )
                if r.get("_missing"):
                    st.caption("⚪ **데이터 없음(중립 처리, 점수 미반영):** "
                               + " · ".join(r["_missing"])
                               + " — 종목 간 분해 요소가 다르면 이 때문입니다.")
                st.caption("**기여** = 가중치 × 점수 ÷ Σ가중치 (활성 요소로 정규화) · 기여 합 = 점수 "
                           "(카탈리스트 보너스는 정규화 후 가산이라 100을 넘을 수 있음)")

            # ---- 📈 가격 맥락: 캔들 차트(일/주/월) + 보조 패널(거래량·RSI·MACD) ----
            _cand = next((c for c in shown if c.ticker == r["ticker"]), None)
            _px = getattr(_cand, "prices", None) if _cand is not None else None
            if _px is not None and not _px.empty and "close" in _px:
                with st.expander(f"📈 가격 차트 — {r['ticker']} (스냅샷 시세)", expanded=False):
                    import altair as alt

                    from screener import indicators as ind

                    UP, DOWN = "#ef4444", "#3b82f6"   # 국내 관행: 빨강=상승, 파랑=하락

                    ctl1, ctl2, ctl3 = st.columns([2, 3, 5])
                    tf = ctl1.segmented_control(
                        "봉", ["일", "주", "월"], default="일", key="chart.tf",
                        label_visibility="collapsed") or "일"
                    period = ctl2.segmented_control(
                        "기간", ["6M", "1Y", "2Y", "전체"], default="1Y", key="chart.period",
                        label_visibility="collapsed") or "1Y"
                    panels = ctl3.pills(
                        "보조", ["거래량", "RSI", "MACD", "MA50/200", "볼린저"],
                        selection_mode="multi", default=["거래량"], key="chart.panels",
                        label_visibility="collapsed") or []

                    pxx = _px.copy()
                    pxx.index = pd.to_datetime(pxx.index)
                    pxx = pxx.sort_index()
                    if tf != "일":
                        _agg = {c: f for c, f in
                                [("open", "first"), ("high", "max"), ("low", "min"),
                                 ("close", "last"), ("volume", "sum")] if c in pxx.columns}
                        pxx = (pxx.resample("W-FRI" if tf == "주" else "ME").agg(_agg)
                                  .dropna(subset=["close"]))
                    # 지표는 전체 이력으로 계산(기간을 잘라도 MA/RSI가 비지 않게), 표시만 슬라이스
                    if "MA50/200" in panels:
                        pxx["ma50"] = ind.sma(pxx["close"], 50)
                        pxx["ma200"] = ind.sma(pxx["close"], 200)
                    if "볼린저" in panels:
                        _bm, _bu, _bl = ind.bollinger(pxx["close"])
                        pxx["bb_mid"], pxx["bb_up"], pxx["bb_lo"] = _bm, _bu, _bl
                    if "RSI" in panels:
                        pxx["rsi"] = ind.rsi(pxx["close"])
                    if "MACD" in panels:
                        _mc, _ms, _mh = ind.macd(pxx["close"])
                        pxx["macd"], pxx["macd_sig"], pxx["macd_hist"] = _mc, _ms, _mh
                    if period != "전체":
                        _mo = {"6M": 6, "1Y": 12, "2Y": 24}[period]
                        pxx = pxx[pxx.index >= pxx.index.max() - pd.DateOffset(months=_mo)]

                    cdf = pxx.reset_index()
                    cdf = cdf.rename(columns={cdf.columns[0]: "date"})
                    has_ohlc = ({"open", "high", "low"}.issubset(cdf.columns)
                                and cdf[["open", "high", "low"]].notna().any().all())
                    # data-sanity guard: a close outside [low, high] means the bar
                    # mixes adjustment bases (pre-2026-07-12 snapshots kept raw
                    # O/H/L with an adjusted close) — candles/tooltips are then
                    # internally inconsistent. Surface it instead of hiding it.
                    if has_ohlc:
                        _incons = float(((cdf["close"] > cdf["high"])
                                         | (cdf["close"] < cdf["low"])).mean())
                        if _incons > 0.02:
                            st.warning(
                                f"⚠️ 이 스냅샷의 시/고/저가는 수정주가 반영 전 데이터라 "
                                f"봉·툴팁 값이 서로 안 맞습니다(표시 구간의 {_incons:.0%}). "
                                "다음 일일 스캔 스냅샷부터 자동으로 정확해져요 — "
                                "URL의 스냅샷을 새로 불러오면 해결됩니다.")
                    bw = max(1.5, min(14.0, 640.0 / max(len(cdf), 1)))
                    _upv = alt.value(UP)
                    _dnv = alt.value(DOWN)
                    candle_color = alt.condition("datum.close >= datum.open", _upv, _dnv)
                    _pfmt = ",.0f" if r["market"] == "KR" else ",.2f"
                    price_tt = [alt.Tooltip("date:T", title="날짜")] + [
                        alt.Tooltip(f"{c}:Q", title=t, format=_pfmt)
                        for c, t in [("open", "시가"), ("high", "고가"),
                                     ("low", "저가"), ("close", "종가")] if c in cdf.columns]

                    def _x(show_labels: bool):
                        return alt.X("date:T", title=None,
                                     axis=alt.Axis(labels=show_labels, ticks=show_labels))

                    def _price_chart(showx: bool):
                        y_sc = alt.Scale(zero=False)
                        layers = []
                        if "볼린저" in panels and "bb_up" in cdf.columns:
                            layers.append(alt.Chart(cdf).mark_area(opacity=0.08, color=DOWN)
                                          .encode(x=_x(showx),
                                                  y=alt.Y("bb_lo:Q", title=None, scale=y_sc),
                                                  y2="bb_up:Q"))
                            layers.append(alt.Chart(cdf)
                                          .mark_line(color=DOWN, strokeWidth=1, opacity=0.5)
                                          .encode(x=_x(showx), y="bb_mid:Q"))
                        if has_ohlc:
                            layers.append(alt.Chart(cdf).mark_rule().encode(
                                x=_x(showx), y=alt.Y("low:Q", title=None, scale=y_sc),
                                y2="high:Q", color=candle_color, tooltip=price_tt))
                            layers.append(alt.Chart(cdf).mark_bar(size=bw).encode(
                                x=_x(showx), y="open:Q", y2="close:Q",
                                color=candle_color, tooltip=price_tt))
                        else:
                            layers.append(alt.Chart(cdf)
                                          .mark_line(color="#10b981", strokeWidth=1.5)
                                          .encode(x=_x(showx),
                                                  y=alt.Y("close:Q", title=None, scale=y_sc),
                                                  tooltip=price_tt))
                        if "MA50/200" in panels and "ma50" in cdf.columns:
                            layers.append(alt.Chart(cdf).mark_line(color="#f59e0b", strokeWidth=1)
                                          .encode(x=_x(showx), y="ma50:Q"))
                            layers.append(alt.Chart(cdf).mark_line(color="#a855f7", strokeWidth=1)
                                          .encode(x=_x(showx), y="ma200:Q"))
                        # 기준선: 최고가(표시 구간을 크게 안 눌 때만) + ATR 손절 초안(구간 내일 때만)
                        _lo_vis = float(cdf["low"].min() if has_ohlc else cdf["close"].min())
                        _hi_vis = float(cdf["high"].max() if has_ohlc else cdf["close"].max())
                        marks = []
                        peak = float(_px["close"].max())
                        if peak <= _hi_vis * 1.25:
                            marks.append({"y": peak, "lbl": f"최고가 {_fmt_price(r['market'], peak)}",
                                          "color": "#9ca3af"})
                        _atr2 = (r.get("_values") or {}).get("atr_risk")
                        if _atr2 is not None and "atr_risk" in selected:
                            _m2 = float(selected["atr_risk"].get("stop_mult", 2.5))
                            _s2 = max(0.0, r["close"] * (1 - _m2 * _atr2 / 100.0))
                            if _s2 > 0 and _s2 >= _lo_vis * 0.7:
                                marks.append({"y": _s2,
                                              "lbl": f"손절 초안 {_fmt_price(r['market'], _s2)}",
                                              "color": "#ef4444"})
                        if marks:
                            rdf = pd.DataFrame(marks)
                            layers.append(alt.Chart(rdf).mark_rule(strokeDash=[5, 4])
                                          .encode(y="y:Q", color=alt.Color("color:N", scale=None)))
                            layers.append(alt.Chart(rdf)
                                          .mark_text(align="left", dx=4, dy=-6, color=txt_color)
                                          .encode(y="y:Q", text="lbl:N", x=alt.value(4)))
                        return alt.layer(*layers).properties(height=320)

                    def _vol_chart(showx: bool):
                        col = candle_color if has_ohlc else alt.value("#10b981")
                        return alt.Chart(cdf).mark_bar(size=bw).encode(
                            x=_x(showx),
                            y=alt.Y("volume:Q", title=None, axis=alt.Axis(format="~s")),
                            color=col,
                            tooltip=[alt.Tooltip("date:T", title="날짜"),
                                     alt.Tooltip("volume:Q", title="거래량", format=",.0f")],
                        ).properties(height=80)

                    def _rsi_chart(showx: bool):
                        line = alt.Chart(cdf).mark_line(color="#10b981", strokeWidth=1.2).encode(
                            x=_x(showx),
                            y=alt.Y("rsi:Q", title=None, scale=alt.Scale(domain=[0, 100])),
                            tooltip=[alt.Tooltip("date:T", title="날짜"),
                                     alt.Tooltip("rsi:Q", title="RSI", format=".1f")])
                        guide = alt.Chart(pd.DataFrame({"y": [30, 70]})).mark_rule(
                            strokeDash=[4, 4], color="#9ca3af", opacity=0.6).encode(y="y:Q")
                        return (line + guide).properties(height=100)

                    def _macd_chart(showx: bool):
                        hist = alt.Chart(cdf).mark_bar(size=bw).encode(
                            x=_x(showx), y=alt.Y("macd_hist:Q", title=None),
                            color=alt.condition("datum.macd_hist >= 0", _upv, _dnv))
                        m1c = alt.Chart(cdf).mark_line(color=DOWN, strokeWidth=1.2).encode(
                            x=_x(showx), y="macd:Q",
                            tooltip=[alt.Tooltip("date:T", title="날짜"),
                                     alt.Tooltip("macd:Q", title="MACD", format=",.2f"),
                                     alt.Tooltip("macd_sig:Q", title="시그널", format=",.2f")])
                        s1c = alt.Chart(cdf).mark_line(color="#f59e0b", strokeWidth=1.2).encode(
                            x=_x(showx), y="macd_sig:Q")
                        return (hist + m1c + s1c).properties(height=110)

                    charts = [_price_chart]
                    if ("거래량" in panels and "volume" in cdf.columns
                            and float(cdf["volume"].fillna(0).abs().sum()) > 0):
                        charts.append(_vol_chart)
                    if "RSI" in panels and "rsi" in cdf.columns:
                        charts.append(_rsi_chart)
                    if "MACD" in panels and "macd" in cdf.columns:
                        charts.append(_macd_chart)
                    for _i, _fn in enumerate(charts):
                        # x축 라벨은 맨 아래 패널에만 — 위 패널들은 같은 구간을 공유
                        st.altair_chart(
                            _fn(_i == len(charts) - 1).configure_axisY(minExtent=50),
                            width="stretch")
                    _legend_bits = []
                    if "MA50/200" in panels:
                        _legend_bits.append(":orange[━ MA50] :violet[━ MA200]")
                    if "MACD" in panels:
                        _legend_bits.append(":blue[━ MACD] :orange[━ 시그널]")
                    st.caption(("  ·  ".join(_legend_bits) + "  ·  " if _legend_bits else "")
                               + "캔들: :red[빨강=상승]·:blue[파랑=하락] · 일일 스캔 캐시 시세(지연) — "
                                 "맥락 확인용입니다.")

            # ---- ➡ 발굴에서 루프로: 다음 단계 명령을 복사해 가게 ----
            with st.expander("➡ 워치리스트/결정 루프로 보내기", expanded=False):
                st.caption("검토가 끝났으면 **로컬 터미널**(작업 vault)에서 실행 — "
                           "발굴 → ② 선별 → ③ 결정·사이징 → ④ 추적 → ⑤ 감시 루프의 다음 단계입니다.")
                st.code(f"python scripts/to_watchlist.py --tickers {r['ticker']}",
                        language="bash")
                st.code(f"python scripts/decide.py --ticker {r['ticker']} --dry-run",
                        language="bash")
                st.caption("워치리스트에 논거·진입구간을 채운 뒤 decide로 사이징·기록 — "
                           "상세: `stock-investing/워크플로.md`")
    else:
        st.warning("조건을 만족하는 종목이 없습니다. 임계값을 완화해 보세요.")
