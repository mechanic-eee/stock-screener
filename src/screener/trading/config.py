"""환경변수 → ``TradingConfig`` (모드, 한도, 경로, 설정 오류 목록).

원칙(docs/trading-architecture.md §0, §1)
- 아무 설정이 없으면 페이퍼. 실전은 ``TRADING_MODE=live`` + ``TRADING_LIVE_ACK=REAL-MONEY``
  + 증권사 키가 **모두** 있어야 한다. 하나라도 빠지면 조용히 페이퍼로 떨어지지 않고
  ``errors``에 이유를 남긴다 — 엔진은 ``errors``가 있으면 주문을 내지 않는다(G1).
- 숫자 한도에 오타가 있으면 기본값으로 되돌리고 ``warnings``에 남긴다(오타가 한도를
  풀어 주는 일은 없다).
- 이 객체에는 **비밀값을 담지 않는다**. 키가 "있는지"만 보고, 값은 증권사 어댑터가
  환경변수에서 직접 읽는다(로그·repr로 새는 경로를 원천 차단).
- 증권사는 ``TRADING_BROKER``(기본 toss). 토스증권은 모의 서버가 없어 ``mock``은 설정 오류다(§10.2).
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Optional

MODE_PAPER = "paper"
MODE_MOCK = "mock"
MODE_LIVE = "live"
MODES = (MODE_PAPER, MODE_MOCK, MODE_LIVE)

LIVE_ACK_PHRASE = "REAL-MONEY"

MODE_BADGE = {MODE_PAPER: "🧪[페이퍼]", MODE_MOCK: "🧷[모의]", MODE_LIVE: "🔴[실전]"}
MODE_LABEL = {MODE_PAPER: "🧪 페이퍼", MODE_MOCK: "🧷 모의투자", MODE_LIVE: "🔴 실전"}

BROKER_TOSS = "toss"
BROKERS = (BROKER_TOSS,)

# 증권사별 키 환경변수 이름(값은 여기서 읽지 않는다 — 존재 여부만 확인). 저널의 비밀값 가리기도 이 표를 쓴다.
BROKER_ENV = {
    BROKER_TOSS: {"client_id": "TOSS_CLIENT_ID", "client_secret": "TOSS_CLIENT_SECRET",
                  "account_seq": "TOSS_ACCOUNT_SEQ"},
}
_REQUIRED_ENV = {BROKER_TOSS: ("client_id", "client_secret")}       # account_seq는 계좌가 여러 개일 때만 필요
_NO_MOCK = {BROKER_TOSS: "토스증권은 모의투자 서버가 없습니다 — 페이퍼로 연습하고 실전은 소액으로 시작하세요"}

# src/screener/trading/config.py → 저장소 루트
REPO_ROOT = Path(__file__).resolve().parents[3]

_dotenv_loaded: set[str] = set()


def _load_dotenv_once(repo_root: Path) -> None:
    """저장소 루트의 .env를 한 번만 읽는다(이미 설정된 환경변수는 덮지 않는다)."""
    key = str(repo_root)
    if key in _dotenv_loaded:
        return
    _dotenv_loaded.add(key)
    try:
        from dotenv import load_dotenv

        load_dotenv(repo_root / ".env")
    except Exception:  # noqa: BLE001 — python-dotenv가 없거나 .env가 없어도 동작해야 한다
        pass


@dataclass(frozen=True)
class TradingConfig:
    mode: str                               # paper | mock | live (경로·상태 파일을 정하는 유효 모드)
    requested_mode: str                     # 사용자가 TRADING_MODE에 적은 값(정규화)
    data_dir: Path
    repo_root: Path
    errors: tuple[str, ...] = ()            # 하나라도 있으면 주문 금지(G1)
    warnings: tuple[str, ...] = ()
    broker_name: str = "paper"              # 지금 쓰는 어댑터: paper | toss
    broker_profile: str = BROKER_TOSS       # TRADING_BROKER — 페이퍼가 능력과 규칙을 흉내 낼 증권사
    secret_dir: Optional[Path] = None       # 토큰 캐시 폴더(git 저장소 밖). None이면 기본 위치
    # --- 주문 계획 ---
    slippage_pct: float = 0.5               # 장중 체결 가능한 지정가: 현재가 × (1 − x%)
    gap_pct: float = 3.0                    # 다음 시초 지정가 예약: 직전 종가 × (1 − x%)
    loc_limit_pct: float = 15.0             # 종가 단일가(LOC) 매도의 지정가 여유: 직전 종가 × (1 − x%)
    # --- 서버 보호주문(§10) ---
    protect_limit_pct: float = 5.0          # 손절 지정가 = 감시가 × (1 − x%)
    protect_days: int = 180                 # 보호주문 만료일까지의 기간
    # --- 한도 ---
    max_auto_orders_per_day: int = 10       # G7
    max_protect_orders_per_day: int = 40    # 보호주문 등록은 따로 센다(§10.4-7)
    max_order_krw: float = 3_000_000.0      # G9 (수동 매수 1건)
    max_order_usd: float = 2_000.0
    max_exit_retries: int = 3               # 미체결 만료된 청산 주문 재시도 횟수
    # --- 시세·감시 ---
    quote_max_age_sec: float = 60.0         # 실시간 시세 신선도
    delayed_quote_max_age_sec: float = 1_800.0   # Quote.delayed 로 표시된 시세의 허용 나이
    watch_interval_sec: float = 15.0
    debounce_ticks: int = 2                 # 조건 연속 관측 횟수
    reconcile_interval_sec: float = 300.0
    cancel_wait_sec: float = 10.0           # 취소 확인 폴링 한도
    cancel_poll_sec: float = 1.0
    # --- 데이터 건전성 ---
    stale_biz_days: int = 2                 # 봉이 시장 최종 거래일보다 이만큼 넘게 뒤지면 판정 불가
    ca_ratio_pct: float = 5.0               # 조정계수 변화·과거 시세 재작성 판정 임계(G11)
    ca_jump_pct: float = 40.0               # 하루 가격 불연속 / 규칙 가격 대비 이탈 폭 임계(G11)
    lock_timeout_sec: float = 10.0

    # ---- 파생 속성 ----
    @property
    def ok(self) -> bool:
        return not self.errors

    @property
    def badge(self) -> str:
        return MODE_BADGE.get(self.mode, "⚠️[설정오류]")

    @property
    def mode_label(self) -> str:
        base = MODE_LABEL.get(self.mode, self.mode)
        return base if self.ok else f"⚠️ 설정 오류 ({base})"

    @property
    def applies_fills_to_book(self) -> bool:
        """체결이 장부(수량·원장)에 반영되는 모드인가. 페이퍼는 절대 아니다."""
        return self.mode in (MODE_MOCK, MODE_LIVE)

    @property
    def writes_ledger(self) -> bool:
        return self.mode == MODE_LIVE

    @property
    def book_path(self) -> Path:
        return self.data_dir / ("holdings.mock.json" if self.mode == MODE_MOCK else "holdings.json")

    @property
    def state_path(self) -> Path:
        return self.data_dir / f"trading_state.{self.mode}.json"

    @property
    def journal_path(self) -> Path:
        return self.data_dir / f"orders.{self.mode}.jsonl"

    @property
    def paper_broker_path(self) -> Path:
        return self.data_dir / "paper_broker.json"

    @property
    def ledger_path(self) -> Path:
        return self.data_dir / "realized_ledger.json"

    @property
    def portfolio_path(self) -> Path:
        return self.data_dir / "portfolio.json"

    @property
    def account_state_path(self) -> Path:
        return self.data_dir / "account_state.json"

    @property
    def equity_path(self) -> Path:
        """계좌 평가액의 일별 기록(자산 곡선). 모드마다 따로 쌓는다 — 페이퍼와 실전을 한 곡선에 섞지 않는다."""
        return self.data_dir / f"equity_history.{self.mode}.jsonl"

    @property
    def flows_path(self) -> Path:
        """사용자가 적은 입출금(자산 곡선의 수익률 계산용). 모드마다 따로."""
        return self.data_dir / f"equity_flows.{self.mode}.json"

    @property
    def engine_lock_path(self) -> Path:
        return self.data_dir / f"trading.{self.mode}.lock"

    @property
    def watch_lock_path(self) -> Path:
        return self.data_dir / f"trading.watch.{self.mode}.lock"

    @property
    def token_path(self) -> Path:
        """토스 접근토큰 캐시(앱·일일 점검·감시가 공유한다). git 저장소 밖이다."""
        return (self.secret_dir or resolve_secret_dir(os.environ)) / "toss_token.json"

    @property
    def broker_env(self) -> dict:
        """현재 증권사의 키 환경변수 **이름**(값 아님). 페이퍼는 빈 dict."""
        return {} if self.mode == MODE_PAPER else dict(BROKER_ENV.get(self.broker_name, {}))

    def max_order(self, market: str) -> float:
        return self.max_order_krw if market == "KR" else self.max_order_usd

    def describe(self) -> dict:
        """상태 화면용 요약(JSON 직렬화 가능, 비밀값 없음)."""
        return {
            "mode": self.mode, "requested_mode": self.requested_mode, "mode_label": self.mode_label,
            "broker": self.broker_name, "broker_profile": self.broker_profile, "data_dir": str(self.data_dir),
            "config_errors": list(self.errors), "config_warnings": list(self.warnings),
            "limits": {
                "slippage_pct": self.slippage_pct, "gap_pct": self.gap_pct,
                "max_auto_orders_per_day": self.max_auto_orders_per_day,
                "max_order_krw": self.max_order_krw, "max_order_usd": self.max_order_usd,
                "loc_limit_pct": self.loc_limit_pct, "protect_limit_pct": self.protect_limit_pct,
                "protect_days": self.protect_days, "max_protect_orders_per_day": self.max_protect_orders_per_day,
            },
        }


def _num(env: Mapping[str, str], name: str, default: float, lo: float, hi: float,
         warnings: list[str], integer: bool = False):
    raw = (env.get(name) or "").strip()
    if not raw:
        return int(default) if integer else float(default)
    try:
        v = float(raw)
        if v != v or v in (float("inf"), float("-inf")):
            raise ValueError("not finite")
        if integer and v != int(v):
            raise ValueError("not an integer")
    except ValueError:
        warnings.append(f"{name} 값을 숫자로 읽을 수 없어 기본값 {default:g} 을(를) 씁니다.")
        return int(default) if integer else float(default)
    if v < lo or v > hi:
        warnings.append(f"{name}={v:g} 이(가) 허용 범위({lo:g}~{hi:g}) 밖이라 기본값 {default:g} 을(를) 씁니다.")
        return int(default) if integer else float(default)
    return int(v) if integer else float(v)


def resolve_data_dir(env: Mapping[str, str], repo_root: Path) -> Path:
    """TRADING_DATA_DIR → <repo>/../stock-investing/data(존재 시) → <repo>/data/trading."""
    override = (env.get("TRADING_DATA_DIR") or "").strip()
    if override:
        return Path(override).expanduser()
    sibling = repo_root.parent / "stock-investing" / "data"
    if sibling.is_dir():
        return sibling
    return repo_root / "data" / "trading"


def resolve_secret_dir(env: Mapping[str, str]) -> Path:
    """토큰 캐시 폴더: TRADING_SECRET_DIR → %LOCALAPPDATA%\\stock-desk → ~/.cache/stock-desk."""
    override = (env.get("TRADING_SECRET_DIR") or "").strip()
    if override:
        return Path(override).expanduser()
    if os.name == "nt":
        base = (env.get("LOCALAPPDATA") or "").strip()
        return (Path(base) if base else Path.home() / "AppData" / "Local") / "stock-desk"
    return Path.home() / ".cache" / "stock-desk"


def load_config(env: Optional[Mapping[str, str]] = None,
                repo_root: Optional[Path] = None) -> TradingConfig:
    """환경에서 설정을 읽는다. ``env``를 주면 그것만 본다(테스트: .env·os.environ 미접근)."""
    root = Path(repo_root) if repo_root is not None else REPO_ROOT
    if env is None:
        _load_dotenv_once(root)
        env = os.environ

    errors: list[str] = []
    warnings: list[str] = []

    requested = (env.get("TRADING_MODE") or "").strip().lower()
    if not requested:
        requested = MODE_PAPER
    mode = requested
    if requested not in MODES:
        # 알 수 없는 값: 실전으로 해석하지도, 말없이 페이퍼로 돌리지도 않는다.
        errors.append(f"TRADING_MODE={requested!r} 은(는) 알 수 없는 값입니다 — paper | mock | live 중 하나여야 합니다. "
                      "고칠 때까지 어떤 주문도 내지 않습니다.")
        mode = MODE_PAPER

    wanted = (env.get("TRADING_BROKER") or "").strip().lower() or BROKER_TOSS
    profile = wanted if wanted in BROKERS else BROKER_TOSS
    if wanted not in BROKERS:
        errors.append(f"TRADING_BROKER={wanted!r} 은(는) 알 수 없는 증권사입니다 — {' | '.join(BROKERS)} 만 쓸 수 있습니다.")
    broker_name = "paper" if mode == MODE_PAPER else wanted

    if mode == MODE_LIVE:
        ack = env.get("TRADING_LIVE_ACK") or ""
        if ack != LIVE_ACK_PHRASE:
            errors.append("실전 모드인데 TRADING_LIVE_ACK 가 정확히 'REAL-MONEY' 가 아닙니다 — 주문을 내지 않습니다.")
    if mode == MODE_MOCK and wanted in _NO_MOCK:
        errors.append(_NO_MOCK[wanted])
    elif mode != MODE_PAPER and wanted in BROKERS:
        names = BROKER_ENV[wanted]
        missing = [names[k] for k in _REQUIRED_ENV[wanted] if not (env.get(names[k]) or "").strip()]
        if missing:
            errors.append(f"증권사 키가 없습니다({', '.join(missing)}) — {MODE_LABEL[mode]} 주문을 낼 수 없습니다.")
        seq = (env.get(names["account_seq"]) or "").strip()
        if seq and not re.fullmatch(r"[0-9]{1,18}", seq):        # 계좌번호를 적었을 수도 있으니 값은 보여 주지 않는다
            errors.append(f"{names['account_seq']} 는 숫자(계좌 목록의 accountSeq)여야 합니다 — 계좌번호가 아닙니다. "
                          "계좌가 하나면 비워 두세요.")

    data_dir = resolve_data_dir(env, root)

    cfg = TradingConfig(
        mode=mode, requested_mode=requested, data_dir=data_dir, repo_root=root, broker_name=broker_name,
        broker_profile=profile, secret_dir=resolve_secret_dir(env),
        slippage_pct=_num(env, "TRADING_SLIPPAGE_PCT", 0.5, 0.0, 10.0, warnings),
        gap_pct=_num(env, "TRADING_GAP_PCT", 3.0, 0.0, 29.0, warnings),
        loc_limit_pct=_num(env, "TRADING_LOC_LIMIT_PCT", 15, 1, 50, warnings),
        protect_limit_pct=_num(env, "TRADING_PROTECT_LIMIT_PCT", 5, 0.5, 30, warnings),
        protect_days=_num(env, "TRADING_PROTECT_DAYS", 180, 1, 360, warnings, integer=True),
        max_auto_orders_per_day=_num(env, "TRADING_MAX_AUTO_ORDERS_PER_DAY", 10, 0, 200, warnings, integer=True),
        max_protect_orders_per_day=_num(env, "TRADING_MAX_PROTECT_ORDERS_PER_DAY", 40, 0, 500, warnings, integer=True),
        max_order_krw=_num(env, "TRADING_MAX_ORDER_KRW", 3_000_000, 0, 1e12, warnings),
        max_order_usd=_num(env, "TRADING_MAX_ORDER_USD", 2_000, 0, 1e9, warnings),
        max_exit_retries=_num(env, "TRADING_MAX_EXIT_RETRIES", 3, 0, 20, warnings, integer=True),
        quote_max_age_sec=_num(env, "TRADING_QUOTE_MAX_AGE_SEC", 60, 1, 600, warnings),
        delayed_quote_max_age_sec=_num(env, "TRADING_DELAYED_QUOTE_MAX_AGE_SEC", 1_800, 1, 7_200, warnings),
        watch_interval_sec=_num(env, "TRADING_WATCH_INTERVAL_SEC", 15, 1, 3_600, warnings),
        debounce_ticks=_num(env, "TRADING_DEBOUNCE_TICKS", 2, 1, 10, warnings, integer=True),
        reconcile_interval_sec=_num(env, "TRADING_RECONCILE_INTERVAL_SEC", 300, 5, 3_600, warnings),
        cancel_wait_sec=_num(env, "TRADING_CANCEL_WAIT_SEC", 10, 0, 120, warnings),
        cancel_poll_sec=_num(env, "TRADING_CANCEL_POLL_SEC", 1, 0.05, 30, warnings),
        stale_biz_days=_num(env, "TRADING_STALE_BIZ_DAYS", 2, 0, 10, warnings, integer=True),
        ca_ratio_pct=_num(env, "TRADING_CA_RATIO_PCT", 5, 0.5, 50, warnings),
        ca_jump_pct=_num(env, "TRADING_CA_JUMP_PCT", 40, 10, 95, warnings),
        lock_timeout_sec=_num(env, "TRADING_LOCK_TIMEOUT_SEC", 10, 0, 300, warnings),
        errors=tuple(errors), warnings=tuple(warnings),
    )
    return cfg
