"""출구 규칙 실행 엔진 — 봉·브로커·장부·저널을 조립한다(docs/trading-architecture.md §3).

규칙 상태(``trading_state.<mode>.json`` → rules[key][kind])의 ``status``:
  armed      판정 대상(자동 실행은 ``armed_at``이 있을 때만; 없으면 알림 전용)
  triggered  발동했지만 아직 주문을 못 냄(``pending``에 트리거, ``detail``에 이유) — 다음 실행에서 이어서 처리
  working    청산 주문이 증권사에 걸려 있음       resting    익절 지정가 또는 서버 보호주문이 걸려 있음
  done       매도 완료                             error      결과 불명·재시도 소진 — 사람 확인 후 재승인
  suspended  기업행위 감지·사용자 취소 — 재승인해야 풀림

시계·봉·브로커·알림·대기(sleep)는 전부 주입받는다.
"""
from __future__ import annotations

import contextlib
import hashlib
import logging
import os
import shutil
import tempfile
import time
from dataclasses import asdict, replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Optional

from screener.broker import base as B

from . import guards as G
from . import market_hours as mh
from . import protection as P
from . import rules as R
from . import ticks
from .bars import BarSeries, BarSource, CorporateAction, PriceInfraBars, price_jump_is_action
from .journal import ST_ABANDONED, Journal, OrderRecord, make_key, redact
from .store import (LockTimeout, Store, StoreError, apply_fill_to_holding, canon_key, file_lock, holding_key, iso, norm_qty,
                    parse_key, shares_of, to_number)

log = logging.getLogger(__name__)

KIND_KO = {R.KIND_STOP: "손절", R.KIND_TP: "익절", "manual": "수동", "protect": "보호주문"}
KINDS = (R.KIND_STOP, R.KIND_TP)
OUTBOX_MAX = 400            # 텔레그램이 막힌 동안 쌓아 두는 알림 수
SETTLED_KEEP_DAYS = 100     # 이보다 오래 전에 끝난 보호주문은 다시 들여다보지 않는다(기록은 120일 보관)
PROTECT_RETRY = timedelta(minutes=30)   # 감시 중 보호주문 등록 재시도 간격(일일 점검·저장은 바로 시도)
RETRY_WAIT = timedelta(minutes=5)
KR_LIMIT_PCT = 30.0
SOFT_BLOCKS = ("kill", "config")     # 풀렸을 때 최신 봉으로 다시 판정하는 차단(옛 트리거로 갑자기 팔지 않는다)
RECHECK_LOCK_SEC = 1.0      # 화면을 열 때의 확인이 다른 점검을 기다리는 시간(넘으면 건너뛴다 — 그 점검이 같은 일을 한다)
# 발동했지만 팔지 못한 채 날이 바뀌었을 때 되풀이 알림에 붙이는 말(차단 코드별). 없는 코드는 STUCK_ELSE
STUCK_HINT = {"pending_open": "장이 닫힌 뒤에는 주문을 받지 않습니다. 다음 장중에 실시간 감시를 켜 두면 그때 팔고, 아니면 증권사 앱에서 직접 파세요"
                              "(직접 판 뒤에는 보유·출구의 [증권사에서 가져오기]로 장부를 맞추세요)",
              "kill": "전체 정지를 해제해야 팝니다(해제하면 최신 종가로 다시 판정합니다)",
              "config": "설정 오류를 고쳐야 팝니다(고치면 최신 종가로 다시 판정합니다)",
              "mismatch": "이미 직접 파셨다면 보유·출구의 [증권사에서 가져오기]로 장부를 맞추면 이 알림이 그칩니다. 아니라면 장부를 맞춘 뒤 다음 점검이 팝니다",
              "unknown": "증권사 앱에서 그 주문을 확인하세요. 팔리지 않았다면 직접 파세요"}
STUCK_ELSE = "풀리면 다음 점검이 이어서 팝니다. 급하면 증권사 앱에서 직접 파세요"
NOTE_UNSURE = "보호주문 상태를 확인할 수 없습니다"                      # 화면용 사유(_protect_note): 증권사가 상태를 모른다고 답했다
NOTE_LIMBO = "결과가 확인되지 않은 주문이 있어 새로 걸지 않습니다"      # 화면용 사유: 접수됐는지 모르는 주문이 있다


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _same_price(a, b) -> bool:
    return (a is None) == (b is None) and (a is None or abs(float(a) - float(b)) < 1e-6)


UNFIRED_WHY = {"US": "서버는 증권사 시세가 손절가에 닿아야 팝니다",
               "KR": "국내 조건주문은 정규장의 증권사 시세가 손절가에 닿아야 발동합니다"}
UNFIRED_SETTLE_SEC = 3.0        # '손절가 아래인데 감시 중'을 알리기 전에 서버가 주문을 만들 시간을 주는 대기


def live_bar_price(s: Optional[BarSeries], now: datetime) -> Optional[float]:
    """지금 열려 있는 세션의 진행 중인 봉이 있으면 그 마지막 가격. 시세를 새로 받지 못하면 지난 세션의 장중 봉이 '진행 중'으로
    남아 있을 수 있다(bars.build_series의 fetched_at) — 그 가격은 지금 가격이 아니므로 쓰지 않는다."""
    if s is None or s.error or s.partial is None or not mh.is_open(s.market, now) or s.partial.date != mh.local_date(s.market, now):
        return None
    return s.partial.close


def _paid(o: OrderRecord) -> dict:
    """증권사가 알려 준 누적 수수료·세금 가운데 아직 원장에 적지 않은 몫(fee·tax)과, 적고 나면 남길 누적값(upto_*). 모르는 값은 싣지 않는다."""
    out: dict = {"settle_date": o.settle_date} if o.settle_date else {}
    for k, done in (("fee", o.applied_fee), ("tax", o.applied_tax)):
        total = getattr(o, k)
        if total is not None:
            out[k], out[f"upto_{k}"] = round(max(0.0, total - done), 6), total
    return out


def _bought(h: Optional[dict]) -> dict:
    """장부 항목의 매수일(YYYY-MM-DD)이 날짜로 읽히면 원장에 함께 적는다 — 세금 계산이 매수 때 환율을 찾는 데 쓴다. 여러 번 나눠 샀으면 첫 매수일이다."""
    try:
        return {"buy_date": date.fromisoformat(str((h or {}).get("buy_date"))[:10]).isoformat()}
    except ValueError:
        return {}


def _err(e: BaseException) -> str:
    return str(redact(str(e))) or e.__class__.__name__


class DryRunBroker(B.Broker):
    """조회는 실제 브로커로, 주문·취소는 기록만 하는 껍데기."""

    def __init__(self, inner: B.Broker):
        self.inner, self.name, self.mode = inner, inner.name, inner.mode
        self.placed: dict[str, B.OrderRequest] = {}
        self.cancelled: set[str] = set()

    def list_protects(self): return self.inner.list_protects()

    def place_protect(self, req): return self.place_order(req)

    def capabilities(self): return self.inner.capabilities()
    def ping(self): return self.inner.ping()
    def get_quote(self, market, ticker): return self.inner.get_quote(market, ticker)
    def get_positions(self): return self.inner.get_positions()
    def get_cash(self): return self.inner.get_cash()
    def list_open_orders(self): return self.inner.list_open_orders()
    def list_fills(self, since): return self.inner.list_fills(since)

    def place_order(self, req):
        oid = f"DRY{len(self.placed) + 1}"
        self.placed[oid] = req
        return B.OrderAck(B.ST_NEW, oid, "점검만 — 전송하지 않음")

    def cancel_order(self, order_id):
        self.cancelled.add(order_id)
        return B.OrderAck(B.ST_CANCELLED, order_id, "점검만 — 전송하지 않음")

    def get_order(self, order_id):
        r = self.placed.get(order_id)
        if r is not None:
            st = B.ST_CANCELLED if order_id in self.cancelled else B.ST_NEW
            return B.OrderState(order_id, r.market, r.ticker, r.side, r.qty, 0, None, st, r.order_type, r.limit_price,
                                stop_trigger=getattr(r, "stop_trigger", None), tp_trigger=getattr(r, "tp_trigger", None))
        s = self.inner.get_order(order_id)
        return replace(s, status=B.ST_CANCELLED) if s and order_id in self.cancelled else s


class ReadOnlyBroker:
    """조회만 통과시키는 껍데기. 화면을 열 때의 확인(``Engine.recheck``)이 어떤 경로로도 주문을 내거나 취소하지 못하게 한다.

    허용 목록이다: 여기 없는 이름은 없는 것으로 보인다(페이퍼 브로커의 ``process`` 같은 '상태를 바꾸는' 메서드 포함)."""
    READS = ("name", "mode", "capabilities", "ping", "get_quote", "get_positions", "get_cash", "get_order", "list_open_orders",
             "list_fills", "list_protects", "sellable_quantity")

    def __init__(self, inner):
        self._inner = inner

    def __getattr__(self, name: str):
        if name in ReadOnlyBroker.READS:
            return getattr(self._inner, name)
        raise AttributeError(name)

    def place_order(self, *a, **k):
        raise B.BrokerError("상태 확인 중에는 주문을 내거나 취소하지 않습니다")

    place_protect = cancel_order = place_order


class Engine:
    def __init__(self, cfg, broker: Optional[B.Broker], *, bars: Optional[BarSource] = None,
                 clock: Callable[[], datetime] = _utcnow, notifier: Optional[Callable[[str], object]] = None,
                 store: Optional[Store] = None, sleep: Callable[[float], None] = time.sleep,
                 broker_error: str = ""):
        self.cfg = cfg
        self.bars = bars or PriceInfraBars()
        self.clock = clock
        self.notifier = notifier
        self.store = store or Store(cfg)
        if broker is not None and not hasattr(broker, "process"):       # 실제 증권사: 클래스주 표기 차이를 흡수한다
            from screener.broker.alias import AliasBroker

            broker = AliasBroker(broker, lambda: [holding_key(h) for h in self.store.read_book().holdings if isinstance(h, dict)])
        self.broker = broker
        self.journal = Journal(cfg.journal_path, clock, cfg.lock_timeout_sec)
        self.sleep = sleep
        self.config_errors = list(cfg.errors)
        if broker is None and not self.config_errors:
            self.config_errors.append(broker_error or "증권사 어댑터를 사용할 수 없습니다")
        self.dry = False
        self._bounce: dict = {}
        self._last_recon: Optional[datetime] = None
        self._reset_run()

    # ================================================================ 실행 단위 상태·알림
    def _reset_run(self) -> None:
        self.events: list[dict] = []
        self.lines: list[dict] = []
        self.series: dict[str, BarSeries] = {}
        self.blocked: dict[str, tuple[str, str]] = {}               # key → (code, 사유): 이번 실행에서 자동 실행 중지
        self.actions: dict[tuple[str, str], CorporateAction] = {}   # (key, kind) → 기업행위
        self._server_list: Optional[list[B.OrderState]] = None      # list_protects() 결과(실행당 한 번)
        self.unsynced: set[str] = set()     # 주문 상태를 확인하지 못한 종목(이번 실행)
        self.unsure: set[str] = set()       # 증권사가 보호주문 상태를 '확인 불가'로 답한 종목
        self.user_off: set[str] = set()     # 사용자가 방금 이 화면에서 끈 규칙(kind) — 취소를 따로 알릴 필요가 없다
        self.short: dict[str, float] = {}   # 앱에서 판 것으로 보이는 종목 → 증권사에 남은 수량(장부보다 적다)
        self._cancelling = False            # 취소 확인을 기다리는 중(아직 살아 있다는 답은 '처리 중'일 수 있다)
        self._nest = 0                      # action()의 중첩 깊이 — 보호 공백은 가장 바깥 동작이 끝날 때만 말한다
        self.hold_fire = False              # 이번 실행은 보호주문만 건다 — 이미 기준을 넘은 규칙을 그 자리에서 팔지 않는다
        self.user_saved = False             # 사용자가 방금 저장했다(앱에서 바뀐 보호주문도 이 화면 기준으로 되돌린다)
        self._dirty: set[str] = set()       # 집행하면서 보호주문을 취소한 종목(다시 맞춰야 한다)

    def _emit(self, text: str, key: str = "", dedup: Optional[str] = None, level: str = "info", send: bool = True) -> bool:
        """알림 대기열에 넣는다. dedup 키가 이미 있으면 보내지 않는다(같은 사건 두 번 알림 금지).

        ``send=False``: 방금 화면에서 한 일의 결과 — 화면에만 보이고 텔레그램으로는 보내지 않는다."""
        text = str(redact(text))
        with self.store.edit_state() as st:
            if dedup:
                if dedup in st["alerts"]:
                    return False
                st["alerts"][dedup] = iso(self.clock())
            box = st["outbox"] + ([text] if send else [])
            if len(box) > OUTBOX_MAX:       # 오래된 것(손절 발동)과 최신 것을 남기고 가운데를 접는다
                half = OUTBOX_MAX // 2
                box = box[:half] + ["… 알림이 너무 많아 일부를 생략했습니다 — 주문 내역을 확인하세요"] + box[-half + 1:]
            st["outbox"] = box
        self.events.append({"key": key, "level": level, "text": text})
        return True

    def _forget(self, prefix: str) -> None:
        """풀린 상황의 알림 기록을 지운다 — 같은 일이 다시 생기면 다시 알리게."""
        if any(k.startswith(prefix) for k in self.store.read_state()["alerts"]):
            with self.store.edit_state() as st:
                st["alerts"] = {k: v for k, v in st["alerts"].items() if not k.startswith(prefix)}

    def _told_today(self, dedup: str) -> None:
        """방금 다른 문구로 알린 일을 '오늘은 알렸다'로 적는다 — 같은 날 되풀이 알림이 한 번 더 나가지 않게."""
        with self.store.edit_state() as st:
            st["alerts"].setdefault(dedup, iso(self.clock()))

    def _nth_day(self, since) -> Optional[int]:
        """``since``(시각)가 속한 날을 1일째로 센 오늘. 날의 경계는 알림과 같다(G.kst_day). 알 수 없으면 None."""
        try:
            return max(1, (G.kst_day(self.clock()) - G.kst_day(datetime.fromisoformat(str(since)))).days + 1)
        except (TypeError, ValueError):
            return None

    def _flush(self, header: str) -> bool:
        """쌓인 알림을 한 통으로 보낸다. 전송에 실패하면(False) 대기열에 남겨 다음 실행이 다시 보낸다."""
        box = list(self.store.read_state()["outbox"])
        if not box or self.notifier is None:
            return False
        try:
            ok = self.notifier(f"{self.cfg.badge} {header}\n" + "\n".join(f"• {t}" for t in box))
        except Exception as e:  # noqa: BLE001 — 알림 장애가 주문 처리를 죽이면 안 된다
            log.warning("notify failed: %s", e.__class__.__name__)
            ok = False
        if ok is False:
            return False
        with self.store.edit_state() as st:
            st["outbox"] = st["outbox"][len(box):]
        return True

    def _name(self, key: str, h: Optional[dict] = None) -> str:
        n = (h or {}).get("name") or ""
        t = key.split(":", 1)[-1]
        return f"{n}({t})" if n and n != t else t

    # ================================================================ 규칙 상태
    def _holding(self, key: str) -> Optional[dict]:
        return self.store.read_book().find(key)

    def _target_qty(self, key: str, kind: str, rules: R.ExitRules, rule: dict) -> int:
        """이 규칙이 아직 팔아야 하는 수량. 페이퍼는 장부가 줄지 않으므로 두 규칙이 판 수량을 모두 빼 준다."""
        sold, have = int(rule.get("sold") or 0), rules.shares
        if not self.cfg.applies_fills_to_book:
            other = self.store.rule(key, R.KIND_TP if kind == R.KIND_STOP else R.KIND_STOP)
            have -= sold + int(other.get("sold") or 0)
        if kind == R.KIND_TP and rules.tp_shares is not None:
            return max(0, min(have, rules.tp_shares - sold))
        return max(0, have)

    def _approval_gap(self, kind: str, rules: R.ExitRules, rule: dict) -> Optional[str]:
        """승인(가격·기준·수량)이 지금 장부와 맞지 않으면 그 이유."""
        return rules.invalid_reason(kind) or G.g10_armed(rules.mode(kind), rules.level(kind), rule, rules.basis(kind),
                                                         rules.tp_shares if kind == R.KIND_TP else None)

    def _alert_only_reason(self, kind: str, rules: R.ExitRules, rule: dict) -> Optional[str]:
        """자동 실행 대상이 아니면 그 이유(알림만), 대상이면 None. 일시적 차단은 여기서 다루지 않는다."""
        r = self._approval_gap(kind, rules, rule)
        if r:
            return r
        if rule.get("status") in ("error", "suspended"):
            return rule.get("detail") or "자동 실행 중지됨 — 재승인 필요"
        return None

    def _temp_block(self, key: str) -> Optional[tuple[str, str]]:
        r = G.g1_config(self.config_errors)
        if r:
            return "config", r
        r = G.g2_kill(self.store.read_state()["kill"])
        if r:
            return "kill", r
        return self.blocked.get(key)

    def _ensure_rule(self, key: str, kind: str, rules: R.ExitRules, s: BarSeries) -> dict:
        """처음 보거나 가격이 바뀐 **미승인** 규칙의 관찰 상태를 만든다(마지막 완료 봉부터 판정)."""
        level = rules.level(kind)
        rule = self.store.rule(key, kind)
        if rule.get("trail_to") is not None:     # 트레일링 도중 중단된 갱신 마무리
            fix = {"trail_to": None}
            if level == rule["trail_to"]:
                fix["level"] = level
            rule = self.store.update_rule(key, kind, **fix)
        if rule.get("armed_at") and not (rule.get("status") == "done" and rule.get("level") != level):
            return rule
        if rule.get("armed_at") or not rule.get("status") or rule.get("level") != level:
            prev = s.bars[-2].date.isoformat() if len(s.bars) >= 2 else None
            rule = {"status": "armed", "level": level, "last_bar": prev, "seq": rule.get("seq"),
                    "ref_date": s.last.date.isoformat() if s.last else None,
                    "ref_close": s.last.close if s.last else None}
            with self.store.edit_state() as st:
                st["rules"].setdefault(key, {})[kind] = rule
        return dict(rule)

    def arm(self, key: str, kind: str, *, breach_ack: bool = False) -> dict:
        """현재 모드에 자동 매도를 승인한다. 가격 검증·확인 절차는 service가 먼저 한다."""
        h = self._holding(key)
        if h is None:
            raise StoreError(f"장부에 없는 종목입니다: {key}")
        rules = R.rules_from_holding(h)
        level = rules.level(kind)
        if rules.invalid_reason(kind):
            raise StoreError(rules.invalid_reason(kind))
        if level is None:
            raise StoreError(f"{KIND_KO[kind]}가가 설정되어 있지 않습니다")
        now = self.clock()
        market, ticker = parse_key(key)
        s = self.bars.get(market, ticker, now)
        bad = s.error or G.bars_stale(market, s.last.date if s.last else None, now, self.cfg.stale_biz_days)
        if bad:
            raise StoreError(f"시세를 확인할 수 없어 자동 매도를 승인하지 않았습니다: {bad}")
        if s.level_out_of_range(kind, level):
            raise StoreError(f"{KIND_KO[kind]}가 {ticks.fmt_price(market, level)} 가 최근 2년 시세 범위 밖입니다 — "
                             "분할·병합 전 가격이 아닌지 확인하세요")
        done = mh.last_completed_session(market, now).date
        last, prev = s.last.date, s.bars[-2].date.isoformat() if len(s.bars) >= 2 else None
        with self.store.edit_state() as st:
            old = st["rules"].get(key, {}).get(kind, {})
            seq = int(old.get("seq") or 0) + 1
            rule = {"status": "armed", "armed_at": now.isoformat(),
                    "stamp": f"{now.astimezone(timezone.utc):%Y%m%dT%H%M%S}-{seq}", "seq": seq, "level": level,
                    "basis": rules.basis(kind), "qty": rules.tp_shares if kind == R.KIND_TP else None, "breach_ack": bool(breach_ack), "ref_date": last.isoformat(), "ref_close": s.last.close,
                    # 데이터가 늦어 아직 안 온 과거 봉으로도 소급 발동하지 않게 '끝난 세션'까지 판정한 것으로 둔다
                    "last_bar": prev if breach_ack else max(last, done).isoformat()}
            if breach_ack:
                rule["ack_bar"] = last.isoformat()
            st["rules"].setdefault(key, {})[kind] = rule
        self.journal.append("arm", key, kind=kind, level=level, breach_ack=bool(breach_ack))
        if self.cfg.mode == "paper" and hasattr(self.broker, "reset_position"):
            if not any(o.holding_key == key for o in self.journal.open_orders()):
                self.broker.reset_position(key, self._target_qty(key, kind, replace(rules, tp_shares=None), rule), float(h.get("cost") or 0))
        return rule

    def disarm(self, key: str, kind: str) -> None:
        with self.store.edit_state() as st:
            old = st["rules"].get(key, {}).pop(kind, None)
            if old and old.get("seq"):
                st["rules"][key][kind] = {"seq": old["seq"]}
        self.journal.append("disarm", key, kind=kind)

    # ================================================================ 브로커 대사
    def _reconcile(self, only: Optional[str] = None) -> bool:
        """저널의 주문을 증권사와 대조해 장부·규칙·알림에 반영한다. 새로 알게 된 체결이 있으면 True.

        한 주문의 오류가 다른 주문·종목을 막지 않는다. 다만 **같은 종목**은 앞 주문의 장부 반영이 끝나지 않았으면 뒤 주문도
        미룬다(수량을 순서대로 빼야 중단된 반영을 이어서 끝낼 수 있다)."""
        settled, now = self.store.read_state()["settled"], self.clock()
        old, changed = iso(now - timedelta(days=SETTLED_KEEP_DAYS)), False
        stuck: set[str] = set()
        for o in list(self.journal.orders().values()):
            key = o.holding_key
            if (only and key != only) or key in stuck:
                continue
            try:
                n = (o.filled_qty, o.applied_qty)
                o = self._reconcile_one(o, settled, old)
                changed |= (o.filled_qty, o.applied_qty) != n
            except B.BrokerError as e:
                self.unsynced.add(key)
                self._emit(f"{self._name(key, self._holding(key))} 주문 상태 조회 실패: {_err(e)}", key,
                           dedup=f"refresh:{o.key}:{G.kst_day(now)}", level="error")
            except StoreError as e:
                self.unsynced.add(key)
                stuck.add(key)
                self._emit(f"🚨 {self._name(key, self._holding(key))} 주문 결과를 기록하지 못했습니다: {_err(e)} — 파일을 확인하세요. "
                           "다음 점검이 이어서 처리합니다", key, dedup=f"record:{o.key}:{G.kst_day(now)}", level="error")
            except Exception as e:  # noqa: BLE001
                log.exception("reconcile failed")
                self.unsynced.add(key)
                stuck.add(key)
                self._emit(f"🚨 {self._name(key)} 주문 결과 처리 오류({e.__class__.__name__}) — 직접 확인하세요", key,
                           dedup=f"record:{o.key}:{G.kst_day(now)}", level="error")
        return changed

    def _reconcile_one(self, o: OrderRecord, settled: dict, old: str) -> OrderRecord:
        fresh = lambda: self.journal.orders()[o.key]        # noqa: E731
        if o.pending_book:
            self._apply_book(o)
            o = fresh()
        if not o.is_open:       # 주문은 끝났는데 장부·규칙·알림 반영 전에 중단됐던 것 이어서 처리
            if o.filled_qty > o.applied_qty:
                self._apply_book(o)
                o = fresh()
            if o.price_due and self.broker is not None:
                self._late_price(o)
                o = fresh()
            if o.status != ST_ABANDONED and not o.settled and o.key not in settled and o.updated_at > old:
                self._finish_order(o)
            return o
        if self.broker is None:
            return o
        if o.status == B.ST_UNKNOWN:
            self._resolve_unknown(o)
        else:
            self._announce(o)
            self._refresh(o)
        return fresh()

    def _resolve_unknown(self, o: OrderRecord) -> None:
        """결과 불명 주문을 증권사 미체결·체결과 대조. 정확히 하나만 맞으면 채택, 아니면 재전송 없이 멈춘다."""
        since = datetime.fromisoformat(o.intent_at)
        if o.order_id:
            st = self.broker.get_order(o.order_id)
            if st and st.status != B.ST_UNKNOWN:
                self._adopt(o, o.order_id)
                return
        known = self.journal.known_ids()        # 서버 보호주문이 만든 자식 주문도 우리가 아는 주문이다
        r, ids = o.request, set()

        def near(ts, minutes: float) -> bool:
            """그 주문이 접수·체결됐을 만한 시각인가. 앱에서 따로 낸 주문을 우리 것으로 오인하지 않게 좁게 본다."""
            return ts is not None and ts.tzinfo is not None and since - timedelta(minutes=2) <= ts <= since + timedelta(minutes=minutes)

        def recent(ts) -> bool:                 # 접수 시각을 안 주는 증권사도 있다
            return ts is None or ts.tzinfo is None or near(ts, 10)

        if o.is_protect:
            for s in self.broker.list_protects():
                if (s.order_id not in known and s.market == o.market and s.ticker == o.ticker and s.qty == o.qty
                        and recent(s.submitted_at) and _same_price(s.stop_trigger, r.get("stop_trigger"))
                        and _same_price(s.tp_trigger, r.get("tp_trigger"))):
                    ids.add(s.order_id)
        for s in [] if o.is_protect else self.broker.list_open_orders():
            if (s.order_id not in known and s.market == o.market and s.ticker == o.ticker and s.side == o.side
                    and s.qty == o.qty and recent(s.submitted_at)
                    and (s.limit_price is None or r.get("limit_price") is None
                         or abs(s.limit_price - r["limit_price"]) < 1e-6)):
                ids.add(s.order_id)
        fills: dict[str, int] = {}
        for f in [] if o.is_protect else self.broker.list_fills(mh.local_date(o.market, since)):
            if (f.order_id not in known and f.market == o.market and f.ticker == o.ticker and f.side == o.side
                    and near(f.ts, 10)):
                fills[f.order_id] = fills.get(f.order_id, 0) + f.qty
        ids |= {i for i, q in fills.items() if q == o.qty}
        if len(ids) == 1:
            self._adopt(o, ids.pop())
            return
        self._mark_unknown(o, "여러 주문이 비슷해 특정할 수 없음" if ids else "증권사 내역에서 찾지 못함")

    def _adopt(self, o: OrderRecord, order_id: str) -> None:
        self.journal.append("state", o.key, status=B.ST_NEW, order_id=order_id, message="대사로 확인됨")
        for kind in self._linked(o) if o.is_protect else (o.kind,) if o.auto else ():
            self.store.update_rule(o.holding_key, kind, status="resting" if o.resting else "working",
                                   order_key=None if o.is_protect else o.key, detail="대사로 주문 확인")
        self._emit(f"{self._name(o.holding_key)} 결과 불명이던 {KIND_KO.get(o.kind, '')} 주문을 증권사에서 확인했습니다",
                   o.holding_key, dedup=f"adopt:{o.key}")
        self._forget(f"unknown:{o.key}")
        self._refresh(self.journal.orders()[o.key])

    def _mark_unknown(self, o: OrderRecord, why: str) -> None:
        for kind in self._linked(o) if o.is_protect else (o.kind,) if o.auto else ():
            self.store.update_rule(o.holding_key, kind, status="error", order_key=None if o.is_protect else o.key,
                                   detail="주문 결과 불명 — 증권사 앱에서 확인 후 재승인")
        self._emit(f"🚨 {self._name(o.holding_key)} {KIND_KO.get(o.kind, '')} 주문 {o.qty}주 결과 불명({why}). "
                   "중복 주문을 막으려 다시 보내지 않습니다 — 증권사 앱에서 체결·미체결을 확인하고 규칙을 재승인하세요.",
                   o.holding_key, dedup=f"unknown:{o.key}", level="error")

    def _fills_of(self, o: OrderRecord) -> tuple[int, Optional[float]]:
        fs = [f for f in self.broker.list_fills(mh.local_date(o.market, datetime.fromisoformat(o.intent_at)))
              if f.order_id in (o.order_id, *o.children)]
        q = sum(f.qty for f in fs)
        return q, (sum(f.qty * f.price for f in fs) / q if q else None)

    def _refresh(self, o: OrderRecord, gone_status: str = "") -> OrderRecord:
        """증권사 상태를 저널·장부·규칙에 반영하고 최신 기록을 돌려준다.

        ``gone_status``: 증권사 목록에서 사라졌을 때 확정할 상태(취소 접수가 확인된 경우)."""
        s, now, key = self.broker.get_order(o.order_id), self.clock(), o.holding_key
        nm = self._name(key, self._holding(key) or {"name": o.meta.get("name")})
        if s is None:
            filled, avg = self._fills_of(o)
            last = o.session or o.request.get("expires") or ""
            over = bool(last) and mh.close_time(o.market, date.fromisoformat(last)) < now
            if filled >= o.qty:
                status = B.ST_FILLED
            elif gone_status or over:
                status = gone_status or B.ST_EXPIRED
            else:
                self._emit(f"{nm} 주문이 증권사 목록에 보이지 않습니다 — 확인 필요", key, dedup=f"missing:{o.key}", level="error")
                self.unsynced.add(key)
                return o
            msg = "증권사 목록에 없어 체결 내역으로 판정"
        else:
            status, filled, avg, msg = s.status, int(s.filled_qty or 0), s.avg_fill_price, s.message
        paid = {} if s is None else {k: v for k, v in (("fee", s.fee), ("tax", s.tax),
                                                         ("settle_date", s.settle_date.isoformat() if s.settle_date else None)) if v is not None}
        leg = {}
        if s is not None and o.is_protect:
            leg = {"leg": s.leg, "child_order_id": s.child_order_id}
            if s.updated_at is not None and s.updated_at.tzinfo is not None:
                leg["fill_date"] = mh.local_date(o.market, s.updated_at).isoformat()
        if status == B.ST_UNKNOWN:      # 증권사도 모르겠다고 한다 → 조용히 넘기지 않고, 확인된 체결만 반영한다
            self.unsure.add(key)
            self.unsynced.add(key)
            if o.is_protect:
                self._protect_note(key, f"{NOTE_UNSURE}: {msg or '사유 없음'}")
            self._emit(f"⚠️ {nm} {KIND_KO.get(o.kind, '')} 상태를 증권사가 확인해 주지 못했습니다({msg or '사유 없음'}) — "
                       "발동·체결됐을 수 있으니 증권사 앱에서 확인하세요", key, dedup=f"unsure:{o.key}:{G.kst_day(now)}", level="error")
            status = o.status
        else:
            self._forget(f"unsure:{o.key}:")
        filled = max(filled, o.filled_qty)
        if status != o.status or filled != o.filled_qty or (leg and leg["leg"] != o.leg) or any(getattr(o, k) != v for k, v in paid.items()):
            back = o.is_protect and o.leg and not leg.get("leg") and status in B.WORKING
            self.journal.append("state", o.key, status=status, filled_qty=filled, avg_fill_price=avg, message=msg, **leg, **paid)
            if back:
                self._emit(f"ℹ️ {nm} {KIND_KO[o.leg]}이 발동했지만 주문이 처리되지 않아 서버가 다시 감시합니다", key, level="trigger")
                self._forget(f"fired:{o.key}")
        if s is not None and o.is_protect and status in B.WORKING and not s.leg:
            self._watch_app_changes(o, s, nm)
        o = self.journal.orders()[o.key]
        if o.is_protect and o.leg and o.is_open:
            lim = o.request.get("stop_limit" if o.leg == B.LEG_STOP else "tp_limit")
            alone = o.leg == R.KIND_TP and R.KIND_STOP in o.kinds
            self._emit(f"⚠️ {nm} {KIND_KO[o.leg]} 발동 — "
                       + (f"지정가 {ticks.fmt_price(o.market, lim)}에 미체결" if lim else "아직 미체결")
                       + f" ({o.filled_qty}/{o.qty}주)"
                       + (f". 이 {o.remaining}주의 손절은 지금 서버에 없습니다 — 실시간 감시가 돌 때만 손절됩니다" if alone else ""),
                       key, dedup=f"fired:{o.key}", level="trigger")
        if o.filled_qty > o.applied_qty:
            self._apply_book(o)
            o = self.journal.orders()[o.key]
        if o.price_due and avg:
            self._late_price(o, avg)
        if o.doubt and status in B.WORKING and s is not None and s.status != B.ST_UNKNOWN and not self._cancelling:
            self.journal.append("seen", o.key)
        if status in B.TERMINAL:
            self._finish_order(o)
        return self.journal.orders()[o.key]

    def _watch_app_changes(self, o: OrderRecord, s: B.OrderState, nm: str) -> None:
        """앱에서 일시중지하거나 가격·수량을 바꾼 우리 보호주문을 알아보고 알린다.

        바뀐 순간에 한 번 알리고, 그 상태가 이어지는 동안 하루에 한 번 다시 알린다(예전에는 처음 한 번뿐이라, 멈춰 둔 채
        잊으면 손절이 없는 줄 모르고 지나갔다). 원래대로 돌아오면 그친다."""
        f, r = (lambda v: ticks.fmt_price(o.market, v)), o.request
        moved = [(ko, r.get(name), now) for ko, name, now in (("손절", "stop_trigger", s.stop_trigger), ("익절", "tp_trigger", s.tp_trigger))
                 if r.get(name) is not None and now is not None and not _same_price(now, r[name])]
        resized = bool(s.qty) and abs(float(s.qty) - o.qty) > 1e-9
        terms = {"stop": s.stop_trigger, "tp": s.tp_trigger, "qty": s.qty, "paused": bool(s.paused)} if moved or resized or s.paused else None
        what = [f"{ko}가 {f(a)} → {f(b)}" for ko, a, b in moved] + ([f"수량 {o.qty}주 → {s.qty:g}주"] if resized else [])
        today = f"appchg:{o.key}:{G.kst_day(self.clock())}"
        if terms == o.server:
            if terms:
                n = self._nth_day(o.server_at)
                days = f"{n}일째" if n else ""
                if s.paused:
                    self._emit(f"🚨 {nm} 서버 보호주문이 증권사 앱에서 일시중지된 채입니다"
                               + (f"({', '.join(x for x in (days, *what) if x)})" if days or what else "")
                               + " — 다시 켜기 전에는 발동하지 않습니다. 증권사 앱에서 다시 켜거나 이 화면에서 규칙을 다시 저장하세요",
                               o.holding_key, dedup=today, level="error")
                else:
                    self._emit(f"⚠️ {nm} 서버 보호주문이 아직 증권사 앱에서 바꾼 값으로 동작합니다({', '.join(x for x in (*what, days) if x)}) — "
                               "이 화면의 규칙대로 되돌리려면 규칙을 다시 저장하세요", o.holding_key, dedup=today, level="error")
            return
        self.journal.append("server", o.key, terms=terms)
        if terms is None:
            self._forget(f"appchg:{o.key}:")
            self._emit(f"ℹ️ {nm} 서버 보호주문이 다시 이 화면의 내용대로 감시 중입니다", o.holding_key)
            return
        if what:
            self._emit(f"⚠️ {nm} 서버 보호주문이 증권사 앱에서 바뀌었습니다({', '.join(what)}) — 지금은 앱의 값으로 동작합니다. "
                       "이 화면의 규칙대로 되돌리려면 규칙을 다시 저장하세요", o.holding_key, level="error")
        if s.paused:
            self._emit(f"🚨 {nm} 서버 보호주문이 증권사 앱에서 일시중지됐습니다 — 다시 켜기 전에는 발동하지 않습니다", o.holding_key, level="error")
        self._told_today(today)             # 방금 알렸다 — 오늘의 되풀이 알림은 필요 없다(알린 뒤에 적는다: 그 사이 죽으면 한 번 더 알릴 뿐이다)

    # ---------------------------------------------------------------- 체결 → 장부·원장
    def _apply_book(self, o: OrderRecord) -> None:
        """체결 증가분을 장부에 정확히 한 번 반영한다(book_begin → 장부 → 원장 → book_done)."""
        if not self.cfg.applies_fills_to_book:
            return
        o = self.journal.orders().get(o.key, o)     # 부르는 쪽이 든 기록은 낡았을 수 있다(그 사이 다른 주문과 함께 반영됨)
        key, pend, gone = o.holding_key, o.pending_book, None
        if o.frozen and pend is None:       # 동기화가 이미 맞춘 수량이다
            self.journal.append("book_done", o.key, upto_qty=o.filled_qty, upto_notional=o.applied_notional)
            self._emit(f"ℹ️ {self._name(key, self._holding(key))} 동기화 전에 낸 주문의 체결 {o.filled_qty}주를 확인했습니다 — 장부는 이미 "
                       "맞춰져 있어 바꾸지 않습니다. 실현손익 원장은 직접 확인하세요", key, dedup=f"frozen:{o.key}")
            return
        if pend is None:        # 같은 종목에 쓰다 만 반영이 있으면 그것부터 — 순서가 바뀌면 중단된 반영의 앞뒤 수량이 맞지 않는다
            for x in list(self.journal.orders().values()):
                if x.pending_book and x.key != o.key and x.holding_key == key:
                    self._apply_book(x)
        with self.store.edit_book() as book:
            h = book.find(key)
            cur = shares_of(h)
            if pend:                            # 지난 실행이 장부를 쓰는 도중에 끊겼다
                frm, to = norm_qty(pend["from"]), norm_qty(pend["to"])
                apply = cur == frm and frm != to
                if cur not in (frm, to):
                    self._emit(f"⚠️ {self._name(key, h)} 체결 반영이 중단된 뒤 장부가 바뀌었습니다"
                               f"(예상 {frm}→{to}주, 현재 {cur}주) — 수량을 직접 확인하세요", key,
                               dedup=f"book:{o.key}:{pend.get('upto_qty')}", level="error")
            else:
                delta = o.filled_qty - o.applied_qty
                if delta <= 0:
                    return
                today = mh.local_date(o.market, self.clock()).isoformat()
                due = (o.price_due or {}).get("qty", 0)
                price = (o.avg_fill_price * o.filled_qty - o.applied_notional) / (delta + due) if o.avg_fill_price else None
                pend = {"from": cur, "to": norm_qty(max(0, cur - delta) if o.side == B.SIDE_SELL else cur + delta),
                        "qty": delta, "price": price, "side": o.side, "cost": to_number((h or {}).get("cost")),
                        "name": (h or {}).get("name") or o.meta.get("name") or "",
                        "upto_qty": o.filled_qty, "upto_notional": o.applied_notional + (price or 0.0) * delta,
                        "trade_date": min(o.session or o.fill_date or today, today), **_paid(o),
                        **(_bought(h) if o.side == B.SIDE_SELL else {})}
                self.journal.append("book_begin", o.key, **pend)
                apply = True
            if apply and h is not None:
                gone = {"entry": dict(h), "index": book.holdings.index(h), "at": iso(self.clock())}
            if apply:
                apply_fill_to_holding(book, key, o.side, int(pend["qty"]), pend.get("price"), lambda: {
                    "name": o.meta.get("name"), "stop": o.meta.get("stop"), "buy_date": pend.get("trade_date")})
        if gone and self._holding(key) is None:     # 다 팔린 항목의 메모·이름을 잠시 보관 — 증권사에 남은 주식을 다시 가져올 때 살린다
            with self.store.edit_state() as st:
                st["gone"][key] = gone
        extra = {}
        if o.side == B.SIDE_SELL and not pend.get("price"):     # 체결가를 아직 모른다 → 0원으로 적지 않고 미룬다
            extra = {"price_due": {**{k: pend.get(k) for k in ("qty", "cost", "name", "trade_date")}, **_bought(pend)}}
            self._emit(f"ℹ️ {self._name(key, {'name': pend.get('name')})} {pend['qty']}주 매도의 체결가를 증권사가 아직 주지 않아 "
                       "실현손익 원장에는 가격이 확인되면 적습니다", key, dedup=f"price:{o.key}")
        else:
            self._write_ledger(o, pend, f"{o.key}|{pend['upto_qty']}")
            extra = {k: pend[k] for k in ("upto_fee", "upto_tax") if pend.get(k) is not None}
        self.journal.append("book_done", o.key, upto_qty=pend["upto_qty"], upto_notional=pend["upto_notional"], **extra)

    def _write_ledger(self, o: OrderRecord, row: dict, tag_of: str) -> None:
        if not self.cfg.writes_ledger or o.side != B.SIDE_SELL:
            return
        tag, nd = "#" + hashlib.sha1(tag_of.encode()).hexdigest()[:10], 4 if o.market == "US" else 2
        # fee·tax: 이 매도에 증권사가 뗀 수수료·세금(그 통화). sell은 떼기 전 체결가다 — 손익 합계는 아직 이 값을 빼지 않는다
        paid = {k: round(float(row[k]), nd) for k in ("fee", "tax") if row.get(k) is not None}
        self.store.append_ledger({
            "date": row["trade_date"], "ticker": o.ticker, "name": row.get("name") or o.ticker,
            "market": o.market, "qty": int(row["qty"]), "buy": row.get("cost"),
            "sell": round(float(row["price"]), nd), **paid, **({"settle_date": row["settle_date"]} if row.get("settle_date") else {}), **_bought(row),
            "note": f"{KIND_KO.get(o.rule_kind or o.kind, '')} {'자동' if o.auto else '주문'} 체결 {tag}"}, tag)

    def _late_price(self, o: OrderRecord, avg: Optional[float] = None) -> None:
        """미뤄 둔 원장 기록: 체결가가 확인되면 한 줄 적는다."""
        due = o.price_due
        if avg is None:
            s = self.broker.get_order(o.order_id)
            avg = s.avg_fill_price if s is not None else self._fills_of(o)[1]
        if not avg or not due:
            return
        price, paid = (avg * o.applied_qty - o.applied_notional) / due["qty"], _paid(o)
        self._write_ledger(o, {**due, **paid, "price": price}, f"{o.key}|priced|{o.applied_qty}")
        self.journal.append("priced", o.key, upto_notional=avg * o.applied_qty, **{k: v for k, v in paid.items() if k.startswith("upto_")})

    # ---------------------------------------------------------------- 주문 종료 → 규칙 전이
    def _finish_order(self, o: OrderRecord) -> None:
        """끝난 주문의 알림과 규칙 전이를 **한 번의 상태 쓰기**로, 정확히 한 번 한다(중간에 죽으면 다음 대사가 처음부터)."""
        with self.store.edit_state() as st:
            done = o.key in st["settled"]
            if not done:
                st["settled"][o.key] = iso(self.clock())
                self._tell_finished(o)
                if o.is_protect:
                    self._finish_protect(o)
                elif o.auto:
                    self._finish_rule(o)
        if not o.settled:
            self.journal.append("settled", o.key)

    def _tell_finished(self, o: OrderRecord) -> None:
        key, h = o.holding_key, self._holding(o.holding_key)
        nm, ko = self._name(key, h or {"name": o.meta.get("name")}), KIND_KO.get(o.rule_kind or o.kind, "")
        side = "매도" if o.side == B.SIDE_SELL else "매수"
        if o.filled_qty:
            pnl, cost = "", to_number(o.meta.get("cost"))
            if o.side == B.SIDE_SELL and cost and o.avg_fill_price:
                pnl = f", 손익 {(o.avg_fill_price / cost - 1) * 100:+.1f}%"
            part = "" if o.filled_qty >= o.qty else f" (주문 {o.qty}주 중 일부)"
            px = ticks.fmt_price(o.market, o.avg_fill_price) if o.avg_fill_price else "체결가 확인 중"
            paid = (o.fee or 0.0) + (o.tax or 0.0)          # 손익률은 떼기 전 체결가 기준이라 따로 적는다
            fees = f", 수수료·세금 {f'{paid:,.0f}원' if o.market == 'KR' else f'${paid:,.2f}'}" if paid > 0 else ""
            self._emit(f"✅ {nm} {ko} {side} 체결 {o.filled_qty}주 @ {px}{pnl}{fees}{part}", key, dedup=f"fin:{o.key}")
        elif o.status == B.ST_REJECTED and not (o.is_protect and o.leg):
            if o.is_protect:
                return                      # 등록 거절은 _maintain_protection이 사유별로 알린다
            tail = " — 증권사가 받을 때까지 계속 다시 시도합니다" if o.auto and o.transient else ""
            # 장애·시간대 거절은 하루에 한 번만(5분마다 같은 말을 하지 않게)
            again = f"soft:{key}:{o.kind}:{o.message}:{G.kst_day(self.clock())}" if o.auto and o.transient else f"fin:{o.key}"
            self._emit(f"❌ {nm} {ko} {side} 주문 거부: {o.message or '사유 없음'}{tail}", key, dedup=again, level="error")
        elif o.is_protect and o.status in (B.ST_EXPIRED, B.ST_REJECTED) and o.leg:
            lim = o.request.get("stop_limit" if o.leg == B.LEG_STOP else "tp_limit")
            self._emit(f"⚠️ {nm} {ko}이 서버에서 발동했지만 {o.qty}주가 체결되지 않았습니다"
                       + (f"(지정가 {ticks.fmt_price(o.market, lim)})" if lim else ""), key, dedup=f"fin:{o.key}", level="error")
        elif o.status == B.ST_EXPIRED and not o.resting:
            self._emit(f"⚠️ {nm} {ko} {side} 주문 {o.qty}주가 체결되지 않고 만료됐습니다", key, dedup=f"fin:{o.key}", level="error")
        elif o.status == B.ST_CANCELLED and o.cancel_by == "engine" and o.cancel_note:
            self._emit(o.cancel_note["text"], key, dedup=f"withdrawn:{o.key}", level=o.cancel_note["level"], send=o.cancel_note["send"])
        elif o.status == B.ST_CANCELLED and o.cancel_by != "engine":
            self._emit(f"{nm} 서버 보호주문 {o.qty}주가 취소되어 자동 매도를 멈췄습니다 — 다시 쓰려면 재승인하세요"
                       if o.is_protect else f"{nm} {ko} {side} 주문 {o.qty}주 취소됨", key, dedup=f"fin:{o.key}")

    def _linked(self, o: OrderRecord) -> list[str]:
        """이 보호주문이 지금도 대신하는 규칙들(그 뒤 재승인·해제된 규칙은 뺀다)."""
        stamps = o.meta.get("stamps") or {}
        return [k for k in o.kinds if stamps.get(k) and self.store.rule(o.holding_key, k).get("stamp") == stamps[k]]

    def _finish_protect(self, o: OrderRecord) -> None:
        """끝난 보호주문을 규칙에 반영한다(§10.5). _finish_order의 한 번의 상태 쓰기 안에서만 부른다."""
        key, linked = o.holding_key, self._linked(o)
        if o.status == B.ST_REJECTED and not o.leg:
            return                          # 등록 거절은 규칙 전이가 없다(_maintain_protection이 처리)
        if o.leg in linked and o.filled_qty:
            self.store.update_rule(key, o.leg, sold=int(self.store.rule(key, o.leg).get("sold") or 0) + o.filled_qty)
        others = {k for x in self.journal.open_orders() if x.is_protect and x.holding_key == key and x.key != o.key
                  for k in x.kinds}
        h = self._holding(key)
        by_user = o.status == B.ST_CANCELLED and o.cancel_by != "engine"
        for kind in linked:
            rule = self.store.rule(key, kind)
            left = self._target_qty(key, kind, R.rules_from_holding(h), rule) if h else 0
            if left <= 0:
                self.store.update_rule(key, kind, status="done", pending=None,
                                       detail="매도 완료" if kind == o.leg else "다른 규칙으로 전량 매도됨")
            elif rule.get("status") in ("suspended", "error", "done"):
                continue
            elif by_user:
                self.store.update_rule(key, kind, status="suspended", pending=None,
                                       detail="서버 보호주문이 취소되어 자동 매도를 멈췄습니다 — 재승인하면 다시 동작합니다")
            elif rule.get("status") in ("triggered", "working"):
                continue
            elif kind == o.leg == R.KIND_STOP and o.status in (B.ST_EXPIRED, B.ST_REJECTED):
                # 손절은 이미 발동했다: 지정가 하한 아래로 떨어져 못 팔았을 뿐이다 → 다음 기회에 매도
                day = o.fill_date or mh.last_completed_session(o.market, self.clock()).date.isoformat()
                self.store.update_rule(key, kind, status="triggered", retries=None, attempt=None, retry_after=None,
                                       detail="서버 손절 미체결 — 다시 매도 준비",
                                       pending={"trigger_id": day, "bar_date": None, "live": False, "level": rule.get("level"),
                                                "ref_price": None, "reason": "손절 발동: 서버 손절이 지정가 하한 아래로 떨어져 미체결"})
            elif kind not in others:
                self.store.update_rule(key, kind, status="armed", detail=None)

    def _finish_rule(self, o: OrderRecord) -> None:
        key, kind = o.holding_key, o.kind
        rule = self.store.rule(key, kind)
        if rule.get("order_key") != o.key:
            return                      # 이미 반영했거나, 재승인·해제된 옛 주문
        sold = int(rule.get("sold") or 0) + o.filled_qty
        base = {"order_key": None, "sold": sold}
        h = self._holding(key)
        left = self._target_qty(key, kind, R.rules_from_holding(h), {**rule, "sold": sold}) if h else 0
        if rule.get("status") == "suspended" and left > 0:      # 기업행위로 멈춘 규칙은 멈춘 채로 둔다
            self.store.update_rule(key, kind, **base)
            return
        if left <= 0:
            self.store.update_rule(key, kind, status="done", detail="매도 완료", pending=None, **base)
            return
        if o.status == B.ST_CANCELLED and o.cancel_by != "engine":
            self.store.update_rule(key, kind, status="suspended", pending=None,
                                   detail="주문이 취소되어 자동 매도를 멈췄습니다 — 재승인하면 다시 동작합니다", **base)
            return
        if o.resting and o.status != B.ST_REJECTED:
            self.store.update_rule(key, kind, status="armed", detail=None, retries=None, pending=None, **base)
            return
        # 청산 수량이 남았다 → 재시도. 증권사가 '확실히 끝난 주문'이라고 한 뒤에만 여기 온다.
        # 세션·장애·연결 거절은 주문이 잘못된 것이 아니므로 횟수로 세지 않는다 — 받아 줄 때까지 매 점검·폴링에서 시도한다
        soft = o.status == B.ST_REJECTED and o.transient
        failed = o.status in (B.ST_EXPIRED, B.ST_REJECTED) and not soft
        retries = int(rule.get("retries") or 0) + (1 if failed else 0)
        if retries > self.cfg.max_exit_retries:
            self.store.update_rule(key, kind, status="error", retries=retries, pending=None,
                                   detail=f"주문이 {retries}번 실패해 자동 매도를 멈췄습니다 — 직접 확인 후 재승인", **base)
            self._emit(f"🚨 {self._name(key, h)} {KIND_KO[kind]} 주문이 {retries}번 실패 — 자동 매도를 멈췄습니다. "
                       "직접 매도하거나 재승인하세요.", key, dedup=f"giveup:{o.key}", level="error")
            return
        wait = iso(self.clock() + RETRY_WAIT) if o.status == B.ST_REJECTED else None
        if o.resting or not rule.get("pending"):
            self.store.update_rule(key, kind, status="armed", retries=retries, retry_after=wait,
                                   detail=o.message or None, pending=None, **base)
        else:
            self.store.update_rule(key, kind, status="triggered", retries=retries, retry_after=wait,
                                   attempt=int(rule.get("attempt") or 0) + 1,
                                   detail=f"증권사가 지금 받지 않음({o.message or '사유 없음'}) — 계속 다시 시도합니다" if soft else
                                   f"미체결 — 재시도 예정({retries}/{self.cfg.max_exit_retries})", **base)

    # ================================================================ 잔고·기업행위 점검
    def _check_positions(self, holdings: list[dict], leftovers: bool = True) -> None:
        """G8: 실전·모의에서 장부와 증권사 수량이 다르면 그 종목 자동 실행을 이번 실행 동안 멈춘다."""
        keys = [holding_key(h) for h in holdings]
        for key in {k for k in keys if keys.count(k) > 1}:
            self.blocked[key] = ("mismatch", "장부에 같은 종목이 두 번 있습니다")
        if not self.cfg.applies_fills_to_book or self.broker is None or self.config_errors:
            return
        try:
            pos: dict[str, float] = {}
            avg: dict[str, float] = {}
            busy: dict[str, float] = {}     # 미체결 매도에 묶인 수량(앱에서 낸 것까지). 증권사가 알려 주지 않으면 0
            rows = self.fresh_positions(keys)
            for p in rows:
                k = f"{p.market}:{p.ticker}"
                avg[k] = p.avg_price
                pos[k] = pos.get(k, 0) + p.qty
                busy[k] = busy.get(k, 0) + (0 if p.sellable_qty is None else p.qty - p.sellable_qty)
        except B.BrokerError as e:
            for key in keys:
                self.blocked[key] = ("positions", "증권사 잔고를 조회할 수 없음")
            self._emit(f"증권사 잔고 조회 실패 — 이번 점검은 자동 주문을 내지 않습니다: {_err(e)}",
                       dedup=f"positions:{G.kst_day(self.clock())}", level="error")
            return
        for key in dict.fromkeys(keys):
            h = self._holding(key)              # 대사에서 체결이 반영된 최신 수량(소수점 포함 원래 값)
            why = G.g8_qty_match(shares_of(h), pos.get(key)) if h else None
            if why:
                self.blocked[key] = ("mismatch", why)
                self._emit(f"⚠️ {self._name(key, h)} {why} — 자동 매도를 멈췄습니다. 분할·수동 매매를 확인하고 동기화하세요.",
                           key, dedup=f"mismatch:{key}:{why}", level="error")
            else:
                for p in ("mismatch", "shrunk", "soldout"):
                    self._forget(f"{p}:{key}:")
                self._plan_shrink(key, None)
            self.short.pop(key, None)
            # 잔고가 통째로 비었거나(일시 오류), 방금 우리 체결이 있었거나(반영 시차), 병합처럼 보이면 '앱에서 팔았다'고 보지 않는다
            if why and self.blocked[key][1] == why and any(p.qty > 0 for p in rows) and not self._just_filled(key) and \
                    G.looks_like_app_sale(shares_of(h), pos.get(key, 0), to_number(h.get("cost")), avg.get(key)):
                self.short[key] = norm_qty(pos.get(key, 0))
            self._tell_app_sells(key, h, busy.get(key, 0.0))
        if not leftovers:
            return
        # 우리 주문으로 다 판 종목이 증권사에 남아 있으면(앱에서 더 산 주식) 장부에서 조용히 사라지지 않게 알린다
        book = {canon_key(holding_key(h)) for h in self.store.read_book().holdings if isinstance(h, dict)}
        for o in self.journal.orders().values():
            key = o.holding_key
            if o.side == B.SIDE_SELL and o.applied_qty and canon_key(key) not in book and pos.get(key):
                left = norm_qty(pos[key])
                self._emit(f"⚠️ {self._name(key, {'name': o.meta.get('name')})} 우리가 판 뒤에도 증권사에 {left:g}주가 남아 있습니다 — 장부에는 없어 "
                           "보호되지 않습니다. 증권사에서 가져오세요.", key, dedup=f"leftover:{key}:{left:g}", level="error")

    def _just_filled(self, key: str) -> bool:
        cut = iso(self.clock() - timedelta(minutes=2))
        return any(o.holding_key == key and o.filled_qty and o.updated_at >= cut for o in self.journal.orders().values())

    def fresh_positions(self, keys) -> list[B.BrokerPosition]:
        """증권사 잔고. 방금(2분 안) 주문이 오간 종목의 수량이 장부와 다르면, 체결 확인과 잔고 반영의 시차일 수 있어 1초 간격으로
        대사와 잔고를 다시 읽는다(최대 5번). 그래도 다르면 그 값이 답이다."""
        for left in range(5, -1, -1):
            rows, cut = self.broker.get_positions(), iso(self.clock() - timedelta(minutes=2))
            moving = {o.holding_key for o in self.journal.orders().values() if o.updated_at >= cut and (not o.is_protect or o.filled_qty)}
            have = lambda k: sum(p.qty for p in rows if f"{p.market}:{p.ticker}" == k)      # noqa: E731, B023
            off = [k for k in moving.intersection(keys) if G.g8_qty_match(shares_of(self._holding(k)), have(k))]
            if not off or not left:
                break
            self.sleep(1.0)
            for k in off:
                self._reconcile(k)
        return rows

    def _tell_app_sells(self, key: str, h: Optional[dict], busy: float) -> None:
        """앱에 걸어 둔 매도 주문이 수량을 쥐고 있으면, 손절이 발동해도 증권사가 그 수량을 팔지 못한다 → 미리 알린다."""
        ours = sum(o.remaining for o in self.journal.open_orders() if o.holding_key == key and o.side == B.SIDE_SELL and (not o.is_protect or o.leg))
        n, rules = norm_qty(max(0.0, busy - ours)), R.rules_from_holding(h or {})
        if n and any(self._approval_gap(k, rules, self.store.rule(key, k)) is None for k in KINDS if rules.has(k)):
            self._emit(f"⚠️ {self._name(key, h)} 증권사 앱에 걸어 둔 매도 주문 {n:g}주가 있습니다 — 그동안에는 손절·익절이 발동해도 그 수량은 팔리지 "
                       "않습니다. 그 주문을 취소하거나 이 종목의 자동 매도를 끄세요", key, dedup=f"appsell:{key}:{n:g}", level="error")
        elif not n:
            self._forget(f"appsell:{key}:")

    def _detect_actions(self, holdings: list[dict]) -> None:
        """G11. 승인·관찰 이후 단위가 바뀐 종목을 찾아 중지하고, 걸려 있던 자동 주문을 취소한다."""
        for h in holdings:
            self._guarded(holding_key(h), "기업행위 확인", self._detect_action, h)

    def _detect_action(self, h: dict) -> None:
        key, rules = holding_key(h), R.rules_from_holding(h)
        s = self.series.get(key)
        if s is None or not s.bars:
            return
        for kind in (R.KIND_STOP, R.KIND_TP):
            if not rules.has(kind):
                continue
            rule = self._ensure_rule(key, kind, rules, s)
            if rule.get("status") == "done":
                continue
            since = date.fromisoformat(rule["last_bar"]) if rule.get("last_bar") else s.last.date
            ca = s.corporate_action(since, {"date": rule.get("ref_date"), "close": rule.get("ref_close")},
                                    self.cfg.ca_ratio_pct, self.cfg.ca_jump_pct) or \
                s.level_out_of_range(kind, rules.level(kind))
            ca = ca or s.partial_action(self.cfg.ca_ratio_pct, self.cfg.ca_jump_pct)        # 분할 당일 장중
            if ca:
                self._suspend_action(key, h, kind, rule, ca)

    def _suspend_action(self, key: str, h: dict, kind: str, rule: dict, ca: CorporateAction) -> None:
        self.actions[(key, kind)] = ca
        if rule.get("armed_at") and not str(rule.get("detail") or "").startswith("기업행위"):
            self.store.update_rule(key, kind, status="suspended", pending=None,
                                   detail=f"기업행위 감지({ca.describe()}) — 재승인 필요")
        tag = f"{ca.date or rule.get('ref_date')}:{ca.price_factor:.1g}"
        self._emit(f"⚠️ {self._name(key, h)} 기업행위 감지({ca.describe()}) — 손절가·익절가·수량을 새 단위로 다시 확인하고 "
                   "재승인하세요. 그때까지 이 종목은 판정·자동 매도를 하지 않습니다.", key, dedup=f"ca:{key}:{tag}", level="error")
        for o in self.journal.open_orders():
            if o.auto and o.holding_key == key and kind in o.kinds and o.status != B.ST_UNKNOWN and self.broker:
                if not self._cancel(o, "engine", wait=False):
                    self._emit(f"⚠️ {self._name(key, h)} 옛 단위로 걸린 {KIND_KO[kind]} 주문의 취소가 확인되지 않습니다 — "
                               "증권사 앱에서 확인하세요", key, dedup=f"cacancel:{o.key}", level="error")

    # ================================================================ 판정
    def _judge(self, h: dict) -> None:
        now, key = self.clock(), holding_key(h)
        rules = R.rules_from_holding(h)
        nm, s = self._name(key, h), self.series.get(key)
        kinds = [k for k in (R.KIND_STOP, R.KIND_TP) if rules.has(k)]
        if rules.shares <= 0:
            return
        if not kinds and not rules.trail_atr_mult:
            self._line(key, h, s, "출구 규칙 없음")
            return
        bad = "가격조회 실패" if s is None else s.error or G.bars_stale(
            rules.market, s.last.date if s.last else None, now, self.cfg.stale_biz_days)
        if bad:
            self._line(key, h, s, f"판정 불가 — {bad}")
            last = s.last.date.isoformat() if s and s.last else str(G.kst_day(now))
            self._emit(f"⚠️ {nm} 판정 불가: {bad} — 거래정지·상폐·데이터 장애 확인", key, dedup=f"stale:{key}:{last}", level="error")
            return
        if any((key, k) in self.actions for k in kinds):
            kinds = [k for k in kinds if (key, k) not in self.actions]
            if not kinds:
                self._line(key, h, s, "기업행위 감지 — 가격 재확인·재승인 필요")
                return
        can_trail = (key, R.KIND_STOP) not in self.actions
        for k in kinds:
            self._revalidate_pending(key, k, rules, s)
            self._tell_switched_off(key, h, k, rules)

        stop0, trailed = rules.stop, None
        seen = [self._ensure_rule(key, k, rules, s).get("last_bar") or "" for k in kinds]
        start = min(seen) if seen else s.last.date.isoformat()
        for i, bar in enumerate(s.bars):
            d = bar.date.isoformat()
            if d <= start and bar is not s.last:
                continue
            # '이 봉은 봤다'와 '발동했다'(알림 포함)는 한 번의 쓰기다 — 따로 적으면 그 사이에 죽었을 때 손절이 사라진다
            with self.store.edit_state():
                state = {k: self.store.rule(key, k) for k in kinds}
                active = [k for k in kinds if self._eligible(rules.market, state[k], bar)]
                hits = self._evaluate_bar(rules, bar, active, state)
                fired = {t.kind for t in hits}
                for k in kinds:
                    if state[k].get("status") in ("triggered", "working") or d <= (state[k].get("last_bar") or ""):
                        continue
                    fields = {"last_bar": d}
                    # 이탈 상태가 풀렸으면 다음 이탈을 새 사건으로 알린다(손절이 먼저인 봉에서 익절 여부는 모름)
                    if k in active and state[k].get("breached") and k not in fired and not (k == R.KIND_TP and fired):
                        fields["breached"] = None
                    self.store.update_rule(key, k, **fields)
                for t in hits:
                    self._on_trigger(key, h, rules, t)
            if R.KIND_STOP in fired and self.store.rule(key, R.KIND_STOP).get("status") == "triggered":
                break
            stop_st = self.store.rule(key, R.KIND_STOP).get("status", "armed")
            if can_trail and R.KIND_STOP not in fired and stop_st in ("armed", "error", "resting"):
                new = self._trail(key, rules, bar, s.atrs[i])
                if new is not None:
                    trailed, rules = (bar, new), replace(rules, stop=new)
                    if R.KIND_STOP not in kinds:        # 손절가가 처음 생겼다
                        kinds = [R.KIND_STOP] + kinds
                        self._ensure_rule(key, R.KIND_STOP, rules, s)
                        self.store.update_rule(key, R.KIND_STOP, last_bar=d)
        if trailed:
            self._emit(f"📈 {nm} 트레일링 손절가 상향 {ticks.fmt_price(rules.market, stop0)} → "
                       f"{ticks.fmt_price(rules.market, trailed[1])} ({trailed[0].date.isoformat()} 종가 "
                       f"{ticks.fmt_price(rules.market, trailed[0].close)} − {rules.trail_atr_mult:g}×ATR)", key)
        self._line(key, h, s, self._describe(key, rules, s))

    def _evaluate_bar(self, rules: R.ExitRules, bar: R.Bar, active: list[str], state: dict) -> list[R.Trigger]:
        """한 봉에서 발동한 규칙들. **자동 실행되는** 손절만 익절보다 우선한다 — 알림뿐인 손절이 익절을 가리지 않는다.

        장중에 승인한 touch 규칙은 그날 봉의 고가·저가가 승인 **전** 값일 수 있어 종가만 본다."""
        ses, out = mh.session_for(rules.market, bar.date), []
        for kind in KINDS:                      # 손절 먼저
            if kind not in active:
                continue
            at, b = state[kind].get("armed_at"), bar
            if at and ses and rules.basis(kind) == R.BASIS_TOUCH and ses.open < datetime.fromisoformat(at) < ses.close:
                b = R.Bar(bar.date, bar.close, bar.close, bar.close, bar.close)
            tr = R.evaluate(rules, [b], kinds=[kind])
            if tr:
                out.append(tr)
                if kind == R.KIND_STOP and self._alert_only_reason(kind, rules, state[kind]) is None:
                    break
        return out

    def _tell_switched_off(self, key: str, h: dict, kind: str, rules: R.ExitRules) -> None:
        """승인했던 규칙이 장부 수정·오타로 꺼졌으면 알린다(값이 바뀐 동안 한 번)."""
        rule = self.store.rule(key, kind)
        if not rule.get("armed_at") or rule.get("status") == "done":
            return
        why = self._approval_gap(kind, rules, rule)
        if why:
            self._emit(f"⚠️ {self._name(key, h)} {KIND_KO[kind]} 자동 매도가 꺼졌습니다: {why}. 알림만 합니다 — 계속 쓰려면 값을 확인하고 "
                       "다시 저장하세요", key, dedup=f"off:{key}:{kind}:{rule.get('stamp')}:{why}", level="error")
        else:
            self._forget(f"off:{key}:{kind}:")

    @staticmethod
    def _eligible(market: str, rule: dict, bar: R.Bar) -> bool:
        if rule.get("status") in ("done", "triggered", "working"):
            return False
        d = bar.date.isoformat()
        if rule.get("last_bar") and d <= rule["last_bar"]:
            return False
        if rule.get("armed_at") and d != rule.get("ack_bar"):
            return mh.close_time(market, bar.date) > datetime.fromisoformat(rule["armed_at"])
        return True

    def _revalidate_pending(self, key: str, kind: str, rules: R.ExitRules, s: BarSeries) -> None:
        """킬 스위치·설정 오류로 막혔던 트리거와 익절은 새 봉이 나왔으면 최신 봉으로 다시 본다."""
        rule = self.store.rule(key, kind)
        p = rule.get("pending")
        if rule.get("status") != "triggered" or not p:
            return
        if kind == R.KIND_STOP and p.get("blocked") not in SOFT_BLOCKS:
            return
        if s.last.date.isoformat() <= (p.get("bar_date") or p.get("trigger_id") or ""):
            return
        if R.evaluate(rules, [s.last], kinds=[kind]) is None:
            self.store.update_rule(key, kind, status="armed", pending=None, detail=None, last_bar=s.last.date.isoformat())
            self._emit(f"{self._name(key, self._holding(key))} 보류 중이던 {KIND_KO[kind]} 트리거가 최신 봉 기준으로 해소되어 "
                       "매도하지 않습니다", key, dedup=f"clear:{key}:{kind}:{p.get('trigger_id')}")

    def _on_trigger(self, key: str, h: dict, rules: R.ExitRules, tr: R.Trigger) -> None:
        rule = self.store.rule(key, tr.kind)
        why = ("서버 익절 주문이 아직 체결되지 않음" if rule.get("status") == "resting" else
               "사후 확인이라 시장가로 팔지 않음") if tr.late else self._alert_only_reason(tr.kind, rules, rule)
        if why is not None:
            if not rule.get("breached"):
                self._emit(f"{'🔴' if tr.kind == R.KIND_STOP else '🎯'} {self._name(key, h)} {tr.reason} → 알림만({why})",
                           key, level="trigger")
                self.store.update_rule(key, tr.kind, breached=True)
            return
        tid = (tr.bar_date or mh.local_date(rules.market, self.clock())).isoformat()
        self.store.update_rule(key, tr.kind, status="triggered", retries=None, attempt=None, retry_after=None,
                               detail="발동 — 주문 준비",
                               pending={"trigger_id": tid, "bar_date": tr.bar_date.isoformat() if tr.bar_date else None,
                                        "live": tr.live, "level": tr.level, "ref_price": tr.ref_price,
                                        "reason": tr.reason})

    def _trail(self, key: str, rules: R.ExitRules, bar: R.Bar, atr: Optional[float]) -> Optional[float]:
        new = R.trailed_stop(rules.stop, bar.close, atr, rules.trail_atr_mult)
        if new is None:
            return None
        new = ticks.round_down(rules.market, new)
        if rules.stop is not None and new <= rules.stop + 1e-9:
            return None
        rule = self.store.rule(key, R.KIND_STOP)
        follow = bool(rule) and rule.get("level") == rules.stop     # 승인가가 이미 어긋나 있으면 따라 올리지 않는다
        if follow:
            self.store.update_rule(key, R.KIND_STOP, trail_to=new)
        with self.store.edit_book() as book:
            h = book.find(key)
            if h is None or R.rules_from_holding(h).stop != rules.stop:     # 그 사이 사용자가 고쳤다
                return None
            h["stop"] = int(new) if rules.market == "KR" else new
        if follow:
            self.store.update_rule(key, R.KIND_STOP, level=new, trail_to=None)
        self.journal.append("trail", key, frm=rules.stop, to=new, bar=bar.date.isoformat(), close=bar.close, atr=atr)
        return new

    def _line(self, key: str, h: dict, s: Optional[BarSeries], text: str) -> None:
        b = s.last if s else None
        row = {"key": key, "name": h.get("name", ""), "close": b.close if b else None,
               "bar_date": b.date.isoformat() if b else None, "text": text}
        for i, x in enumerate(self.lines):
            if x["key"] == key:
                self.lines[i] = row
                return
        self.lines.append(row)

    def _describe(self, key: str, rules: R.ExitRules, s: BarSeries) -> str:
        out = []
        for kind in (R.KIND_STOP, R.KIND_TP):
            lvl = rules.level(kind)
            if lvl is None:
                continue
            rule, c = self.store.rule(key, kind), s.last.close
            hit = c <= lvl if kind == R.KIND_STOP else c >= lvl
            auto = self._alert_only_reason(kind, rules, rule)
            tail = {"triggered": rule.get("detail") or "발동", "working": "매도 주문 진행 중", "resting": rule.get("detail") or "지정가 걸림",
                    "done": "매도 완료"}.get(rule.get("status")) or (f"알림만: {auto}" if auto else "자동")
            word = ("이탈" if kind == R.KIND_STOP else "도달") if hit else ("유지" if kind == R.KIND_STOP else "대기")
            out.append(f"{KIND_KO[kind]} {ticks.fmt_price(rules.market, lvl)} {word} ({tail})")
        return " · ".join(out) or "출구 규칙 없음"

    # ================================================================ 주문 실행
    def _block(self, key: str, kind: str, code: str, reason: str) -> None:
        """발동한 규칙의 매도를 이번에는 내지 못했다 — 이유를 남기고 알린다(다음 실행이 이어서 한다).

        같은 이유는 처음 한 번 알리고, 팔지 못한 채 날이 바뀌면 하루에 한 번 다시 알린다. 예전에는 처음 한 번뿐이었다:
        국내 종가 기준 손절은 21시에 주문할 수 없어(pending_open) 다음 장중에 감시를 켜지 않으면 계속 보류되는데,
        그 사이 아무 말이 없었다."""
        rule = self.store.rule(key, kind)
        p = {**(rule.get("pending") or {}), "blocked": code}
        self.store.update_rule(key, kind, status="triggered", pending=p, detail=reason)
        icon, nm = "🔴" if kind == R.KIND_STOP else "🎯", self._name(key, self._holding(key))
        base = f"{key}:{kind}:{rule.get('stamp')}:{p.get('trigger_id')}"
        today = f"blockday:{base}:{G.kst_day(self.clock())}"
        if self._emit(f"{icon} {nm} {p.get('reason', '')} → 자동 매도 보류: {reason}", key, level="trigger", dedup=f"block:{base}:{code}"):
            self._told_today(today)
            return
        told = self.store.read_state()["alerts"]
        if today in told:
            return
        n = self._nth_day(min((v for k, v in told.items() if k.startswith(f"block:{base}:")), default=None))
        s = self.series.get(key)
        last = f" 최근 종가 {ticks.fmt_price(parse_key(key)[0], s.last.close)}({s.last.date:%m/%d})." if s is not None and s.last else ""
        self._emit(f"{icon} {nm} {KIND_KO[kind]}이 발동했지만 {f'{n}일째 ' if n else ''}팔지 못했습니다: {reason}.{last} "
                   f"{STUCK_HINT.get(code, STUCK_ELSE)}" + (f" ({p['reason']})" if p.get("reason") else ""),
                   key, level="trigger", dedup=today)

    def _execute(self, key: str, kind: str, quote: Optional[B.Quote] = None, patient: bool = False) -> Optional[OrderRecord]:
        """발동한 규칙의 매도 주문을 낸다. 막히면 이유를 남기고 다음 실행이 이어서 한다.

        ``patient``: 감시 틱 — 직전 거절 뒤 retry_after가 지나야 다시 낸다(점검은 바로 낸다).
        팔 수 있는지(한도·잔고·주문 방법)를 **먼저** 확인하고, 그 다음에만 살아 있는 보호주문을 취소한다."""
        rule, h, now = self.store.rule(key, kind), self._holding(key), self.clock()
        if rule.get("status") != "triggered" or not rule.get("pending") or h is None:
            return None
        rules = R.rules_from_holding(h)
        if self._alert_only_reason(kind, rules, rule):      # 발동 뒤 승인이 풀렸거나 가격이 바뀌었다
            self.store.update_rule(key, kind, status="armed", pending=None, detail=None)
            self._tell_switched_off(key, h, kind, rules)
            return None
        if patient and rule.get("retry_after") and now < datetime.fromisoformat(rule["retry_after"]):
            return None
        block = self._temp_block(key)
        if block:
            self._block(key, kind, *block)
            return None
        if kind == R.KIND_TP and self.store.rule(key, R.KIND_STOP).get("status") in ("triggered", "working"):
            return None                             # 손절이 우선
        mine = [o for o in self.journal.open_orders() if o.holding_key == key and o.side == B.SIDE_SELL]
        if any(o.status == B.ST_UNKNOWN for o in mine):
            self._block(key, kind, "unknown", "결과가 확인되지 않은 매도 주문이 있음 — 증권사 앱에서 확인하세요")
            return None
        if any(o.auto and o.kind == kind and not o.resting for o in mine):
            return None
        if kind == R.KIND_TP and any(o.is_protect and o.leg == R.KIND_STOP for o in mine):
            return None                             # 서버 손절이 이미 발동했다
        # ---- 취소하기 전에: 정말 낼 수 있는가
        why = G.g7_daily_limit(self.journal.auto_count_on(G.kst_day, G.kst_day(now)), self.cfg.max_auto_orders_per_day)
        if why:
            self._block(key, kind, "limit", why)
            return None
        try:
            sell0 = self._sellable(key)
        except B.BrokerError as e:
            self._block(key, kind, "positions", f"매도 가능 수량 조회 실패: {_err(e)}")
            return None
        manual = sum(o.remaining for o in mine if not o.auto)   # 사용자가 직접 낸 주문은 건드리지 않는다
        ours = [o for o in mine if o.auto]
        locked = sum(o.remaining for o in ours if not o.is_protect or o.leg)    # 우리 주문이 묶은 수량은 취소하면 풀린다
        est = min(self._target_qty(key, kind, rules, rule), max(0, rules.shares - manual))
        if sell0 is not None:
            est = min(est, sell0 + locked)
        if est <= 0:
            self._block(key, kind, "noqty", "매도 가능한 수량이 없음")
            return None
        req, ses, code, why = self._plan(key, kind, est, rule["pending"], quote)
        if req is None:
            if code != "ca":                        # 기업행위는 이미 중지·알림 처리됨
                self._block(key, kind, code, why)
            return None
        # ---- 걸려 있던 우리 주문을 취소하고 확인한다
        held_back, released, gone = manual, 0, []
        for o in ours:
            if self._cancel(o, "engine"):
                gone.append(self.journal.orders()[o.key])
                released += o.remaining if (not o.is_protect or o.leg) else 0
            else:
                held_back += self.journal.orders()[o.key].remaining
                self._emit(f"⚠️ {self._name(key, h)} 걸려 있던 {KIND_KO[o.kind]} 주문의 취소가 확인되지 않아 "
                           "남은 수량만 매도합니다", key, dedup=f"cancelfail:{o.key}", level="error")
        if gone:
            self._dirty.add(key)
        o = self._sell_now(key, kind, quote, held_back, None if sell0 is None else sell0 + released)
        if self.store.rule(key, kind).get("status") == "triggered":     # 못 냈다 → 취소한 보호주문을 되돌린다
            back = [x for x in gone if x.is_protect and x.status == B.ST_CANCELLED]
            if back:
                self._restore(key, back)
        return o

    def _sell_now(self, key: str, kind: str, quote: Optional[B.Quote], held_back: int, known: Optional[int]) -> Optional[OrderRecord]:
        """취소가 끝난 뒤: 최신 수량으로 다시 계획해 보낸다. ``known``: 취소 전 조회로 계산한 매도 가능 수량(재조회 실패 대비)."""
        h, rule = self._holding(key), self.store.rule(key, kind)    # 취소 도중 체결분이 반영됐을 수 있다
        if h is None:
            self.store.update_rule(key, kind, status="done", pending=None, detail="매도 완료")
            return None
        if rule.get("status") != "triggered":       # 취소하는 사이 그 주문이 체결돼 할 일이 끝났다
            return None
        block = self._temp_block(key)               # 취소를 기다리는 사이 킬 스위치가 켜졌을 수 있다
        if block:
            self._block(key, kind, *block)
            return None
        rules = R.rules_from_holding(h)
        qty = min(self._target_qty(key, kind, rules, rule), max(0, rules.shares - held_back))
        try:
            sellable = self._sellable(key)
        except B.BrokerError:
            sellable = known
        if sellable is not None:
            qty = min(qty, sellable)
        if qty <= 0:
            self._block(key, kind, "noqty", "매도 가능한 수량이 없음")
            return None
        for _ in range(2):                          # G6: 계획과 전송 사이 장이 바뀌면 한 번 다시 계획
            req, ses, code, why = self._plan(key, kind, qty, rule["pending"], quote)
            if req is None or not G.g6_session(req, self.clock()):
                break
        if req is None:
            if code != "ca":
                self._block(key, kind, code, why)
            return None
        why = G.g3_auto_sell_only(req.side, req.qty, rules.shares) or G.g5_price(req) or G.g6_session(req, self.clock())
        if why:
            self._block(key, kind, "guard", why)
            return None
        tid, n = rule["pending"]["trigger_id"], int(rule.get("attempt") or 0)
        o, why = self._submit(req, kind=kind, trigger_id=tid if n == 0 else f"{tid}#{n + 1}",
                              stamp=rule.get("stamp", ""), session=ses, reason=rule["pending"].get("reason", ""), h=h)
        if o is None and why == "dup":              # G4: 같은 트리거의 주문을 이미 처리했다
            if kind == R.KIND_STOP:
                self.store.update_rule(key, kind, status="error", pending=None,
                                       detail="같은 트리거의 주문 기록이 이미 있음 — 확인 후 재승인")
                self._emit(f"🚨 {self._name(key, h)} 같은 손절 트리거의 주문 기록이 이미 있어 다시 보내지 않았습니다 — 확인하세요",
                           key, dedup=f"dup:{key}:{tid}", level="error")
            else:
                self.store.update_rule(key, kind, status="armed", pending=None, detail=None)
        elif o is None:
            self._block(key, kind, (self._temp_block(key) or ("limit",))[0], why)
        elif req.when == B.WHEN_CLOSE and o.status == B.ST_REJECTED and o.reject_reason == B.REJ_SESSION \
                and self.broker.capabilities().can("next_open_limit", req.market):
            # LOC를 지금 받아 주지 않는다 — 확정된 거절이므로 같은 실행에서 지정가로 한 번 바꿔 낸다(§10.6)
            rule = self.store.rule(key, kind)
            if rule.get("status") == "triggered":
                p = rule["pending"]
                price = self._level_price(req.market, p["level"]) if kind == R.KIND_TP and p.get("live") else \
                    self._below(req.market, self.series[key].last.close, self.cfg.gap_pct)
                alt = replace(req, when=B.WHEN_NEXT_OPEN, limit_price=price)
                o, why = self._submit(alt, kind=kind, trigger_id=f"{tid}#{int(rule.get('attempt') or 0) + 1}",
                                      stamp=rule.get("stamp", ""), session=ses, reason="종가 주문(LOC) 접수 불가 → 지정가로 대체", h=h)
                if o is None:
                    self._block(key, kind, "limit", why)
        return o

    def _restore(self, key: str, orders: list[OrderRecord], shrink: bool = False) -> None:
        """매도를 못 냈다 → 취소했던 보호주문을 같은 내용으로 되돌린다. 안 되면 무방비라고 크게 알린다.

        ``shrink``: 다른 매도가 잡은 수량을 뺀 만큼으로 줄여 다시 건다(남는 수량이 없으면 걸지 않는다)."""
        h = self._holding(key)
        if h is None:
            return
        rules, block, why = R.rules_from_holding(h), self._temp_block(key), ""
        if block is None and self.unknown_orders(key):
            block = ("unknown", "결과가 확인되지 않은 주문이 있음")
        if not orders:
            return
        try:
            live, have = self._live_sells(key, ask=True)
        except B.BrokerError:
            live, have = self._live_sells(key)
        free = max(0, have - live)      # 줄여서라도 건다. 보유보다 많이 걸지는 않는다
        for o in orders:
            if o.status != B.ST_CANCELLED or (shrink and free <= 0):
                continue                            # 취소하는 사이 체결됐거나, 다른 매도가 전량을 맡고 있다
            spec, on = P.spec_of(o.request), [k for k in o.kinds if self._approved(key, k, rules)]
            spec = replace(spec, qty=min(spec.qty, free)) if free > 0 else spec
            if block or set(on) != set(o.kinds) or spec.qty > free:
                why = why or (block[1] if block else "수량이나 승인이 바뀌었습니다")
                continue
            r = self._register(key, h, spec)
            if r is not None and r.is_open and r.status != B.ST_UNKNOWN:
                free -= spec.qty
            else:
                why = (r.message if r is not None else "") or "등록 실패"
        if why:
            self._no_protection(key, h, f"매도 주문을 내지 못했고 보호주문도 되돌리지 못했습니다({why})")

    def _sellable(self, key: str) -> Optional[int]:
        """증권사 매도가능수량. 알 수 없으면 None."""
        if not self.broker.capabilities().sellable_qty:
            return None
        ps = [p for p in self.broker.get_positions() if f"{p.market}:{p.ticker}" == key]
        if any(p.sellable_qty is None for p in ps):
            return None
        return int(sum(p.sellable_qty for p in ps))

    def _bad_quote(self, q: Optional[B.Quote]) -> Optional[str]:
        return G.g5_quote(q, self.clock(), self.cfg.quote_max_age_sec, self.cfg.delayed_quote_max_age_sec)

    def _quote(self, key: str) -> tuple[Optional[B.Quote], Optional[str]]:
        try:
            q = self.broker.get_quote(*parse_key(key))
        except Exception as e:  # noqa: BLE001
            return None, f"현재가 조회 실패: {_err(e) if isinstance(e, B.BrokerError) else e.__class__.__name__}"
        return q, self._bad_quote(q)

    def _live_action(self, key: str, h: dict, kind: str, q: B.Quote) -> bool:
        """현재가(또는 증권사가 준 기준가)가 마지막 완료 종가와 단위가 다르면(분할 당일) 중지."""
        s = self.series.get(key)
        if s is None or not s.last:
            return False
        today, ref, f = mh.local_date(q.market, self.clock()), s.last.close, None
        if price_jump_is_action(q.market, ref, q.price, self.cfg.ca_jump_pct):
            f = q.price / ref
        elif q.prev_close and not (1 / 1.5 <= q.prev_close / ref <= 1.5) and \
                s.last.date == mh.last_completed_session(q.market, self.clock()).date:
            f = q.prev_close / ref
        if f is None:
            return False
        rules = R.rules_from_holding(h)
        for k in KINDS:                     # 단위가 바뀐 것은 종목 전체의 일이다 — 손절만 멈추고 익절이 옛 단위로 나가면 안 된다
            if k == kind or rules.has(k):
                self._suspend_action(key, h, k, self.store.rule(key, k), CorporateAction(today, f, "live"))
        return True

    def _plan(self, key: str, kind: str, qty: int, pend: dict, quote: Optional[B.Quote]):
        """§3.3 → (OrderRequest | None, 세션 날짜, 차단 코드, 사유)."""
        market, ticker = parse_key(key)
        now, caps = self.clock(), self.broker.capabilities()
        if market not in caps.markets:
            return None, "", "caps", "이 증권사 연결은 해당 시장을 지원하지 않음"
        # 현재가로 발동한 익절은 어떤 경우에도 목표가 아래로 내지 않는다
        floor = self._level_price(market, pend["level"]) if kind == R.KIND_TP and pend.get("live") else None
        ses = mh.current_session(market, now)
        if ses:
            bad = self._bad_quote(quote) if quote is not None else None
            if quote is None:
                quote, bad = self._quote(key)
            if bad:
                return None, "", "quote", bad
            if self._live_action(key, self._holding(key) or {}, kind, quote):
                return None, "", "ca", "기업행위 감지"
            if floor:
                otype, limit = B.TYPE_LIMIT, floor
            elif caps.can("market_order", market):
                otype, limit = B.TYPE_MARKET, None
            else:
                otype, limit = B.TYPE_LIMIT, self._below(market, quote.price, self.cfg.slippage_pct)
            return B.OrderRequest(market, ticker, B.SIDE_SELL, qty, otype, limit, B.WHEN_NOW), ses.date.isoformat(), "", ""
        nxt = mh.next_session(market, now)
        if caps.can("next_open_market", market) and not floor:
            otype, limit = B.TYPE_MARKET, None
        elif caps.can("close_auction_limit", market) or caps.can("next_open_limit", market):
            s = self.series.get(key) or self.bars.get(market, ticker, now)
            if not s.last:
                return None, "", "quote", "직전 종가를 확인할 수 없음"
            self.series[key] = s
            if caps.can("close_auction_limit", market):     # US LOC: 그날 종가 단일가에 매도(지정가는 하한일 뿐)
                limit = floor or self._below(market, s.last.close, getattr(self.cfg, "loc_limit_pct", 15.0))
                return B.OrderRequest(market, ticker, B.SIDE_SELL, qty, B.TYPE_LIMIT, limit, B.WHEN_CLOSE), \
                    nxt.date.isoformat(), "", ""
            otype, limit = B.TYPE_LIMIT, floor or self._below(market, s.last.close, self.cfg.gap_pct)
        else:
            return None, "", "pending_open", "예약 주문을 지원하지 않아 장 시작 때 감시가 켜져 있어야 제출 가능"
        return B.OrderRequest(market, ticker, B.SIDE_SELL, qty, otype, limit, B.WHEN_NEXT_OPEN), nxt.date.isoformat(), "", ""

    @staticmethod
    def _below(market: str, price: float, pct: float) -> float:
        """price × (1 − pct%)를 호가 내림. 부동소수 찌꺼기(33.9499…96)로 한 호가 더 내려가지 않게 정리한다."""
        return ticks.round_down(market, round(price * (1 - pct / 100), 8))

    @staticmethod
    def _level_price(market: str, level: float) -> float:
        """익절 지정가 — 호가에 안 맞으면 위로(목표가 아래로는 팔지 않는다)."""
        return level if ticks.is_valid(market, level) else ticks.round_up(market, level)

    def _submit(self, req: B.OrderRequest, *, kind: str, trigger_id: str, stamp: str, session: str, reason: str,
                h: Optional[dict], auto: bool = True, resting: bool = False,
                meta: Optional[dict] = None) -> tuple[Optional[OrderRecord], str]:
        """intent(fsync) → 전송(정확히 한 번) → submit 기록 → 규칙 상태. (주문 기록, 실패 사유)"""
        hkey = f"{req.market}:{req.ticker}"
        why = G.g1_config(self.config_errors) or G.g2_kill(self.store.read_state()["kill"])
        if not why and auto:
            why = G.g3_auto_sell_only(req.side, req.qty, R.rules_from_holding(h or {}).shares) or G.g7_daily_limit(
                self.journal.auto_count_on(G.kst_day, G.kst_day(self.clock())), self.cfg.max_auto_orders_per_day)
        if why:
            return None, why
        key = trigger_id if not auto else make_key(self.cfg.mode, req.market, req.ticker, kind, trigger_id, stamp)
        req = replace(req, client_key=key)
        req.validate()
        info = {"name": (h or {}).get("name", ""), "cost": (h or {}).get("cost"), **(meta or {})}
        if auto:        # 화면이 체결가와 비교해 보여 준다
            info["level"] = R.rules_from_holding(h or {}).level(kind)
        if not self.journal.begin(key, market=req.market, ticker=req.ticker, kind=kind, auto=auto, resting=resting,
                                  request=req.to_dict(), session=session, reason=reason, meta=info):
            return None, "dup"
        if auto:        # 전송 도중 죽어도 규칙이 이 주문을 가리키게 먼저 적는다
            self.store.update_rule(hkey, kind, status="resting" if resting else "working", order_key=key,
                                   detail="주문 전송 중", retry_after=None)
        o = self._transmit(key, lambda: self.broker.place_order(req))
        status = o.status
        if status == B.ST_UNKNOWN:
            try:
                self._resolve_unknown(o)
            except Exception as e:  # noqa: BLE001
                self._mark_unknown(o, _err(e))
            return self.journal.orders()[key], ""
        if status == B.ST_REJECTED:
            self._finish_order(o)
            return o, ""
        self._announce(o)
        if status in (B.ST_FILLED, B.ST_PARTIAL):
            with contextlib.suppress(B.BrokerError):    # 조회가 실패하면 다음 대사가 처리한다
                self._refresh(o)
        return self.journal.orders()[key], ""

    def when_text(self, market: str, when: str, session: str) -> str:
        """이 주문이 언제부터 유효한지 — 사실대로(토스 미국 지정가는 접수 즉시 유효하다)."""
        if when == B.WHEN_NOW:
            return "지금"
        if when == B.WHEN_CLOSE:
            return f"정규장({session}) 종가 단일가(LOC)"
        if self.broker is not None and self.broker.capabilities().can("next_open_immediate", market):
            return f"접수 즉시 유효 — 정규장({session}) 전 데이·프리마켓에서 먼저 체결될 수 있음"
        return f"다음 정규장({session}) 예약"

    def _announce(self, o: OrderRecord) -> None:
        """접수 알림(한 번). 전송 직후 죽어도 다음 대사가 저널을 보고 알린다."""
        if o.is_protect:
            self._announce_protect(o)
            return
        r, key = o.request, o.holding_key
        what = f"{'매도' if o.side == B.SIDE_SELL else '매수'} {o.qty}주 " + (
            "시장가" if r.get("order_type") == B.TYPE_MARKET else f"지정가 {ticks.fmt_price(o.market, r.get('limit_price'))}")
        when = self.when_text(o.market, r.get("when") or "", o.session)
        with self.store.edit_state():
            if o.auto and self.store.rule(key, o.kind).get("order_key") == o.key:
                self.store.update_rule(key, o.kind, detail=f"{what} · {when}")
            # 매일 다시 거는 익절 지정가는 처음 한 번만 알린다
            self._emit(f"{'🎯' if o.resting else '📤'} {self._name(key, {'name': o.meta.get('name')})} {o.reason + ' → ' if o.reason else ''}"
                       f"{what} 주문 접수 · {when}", key, level="order",
                       dedup=f"rest:{key}:{o.key.rsplit(':', 1)[-1]}:{o.qty}" if o.resting else f"sub:{o.key}")

    def _announce_protect(self, o: OrderRecord) -> None:
        f, r = (lambda v: ticks.fmt_price(o.market, v)), o.request
        legs = ([f"손절 {f(r['stop_trigger'])}({'시장가' if r.get('stop_limit') is None else '지정가 ' + f(r['stop_limit'])})"]
                if r.get("stop_trigger") is not None else []) + ([f"익절 {f(r['tp_trigger'])}"] if r.get("tp_trigger") is not None else [])
        stamp = "+".join(str(v) for v in (o.meta.get("stamps") or {}).values())
        self._emit(f"🛡 {self._name(o.holding_key, {'name': o.meta.get('name')})} 서버 보호주문 등록: {' · '.join(legs)} {o.qty}주 · 만료 "
                   f"{r.get('expires')}", o.holding_key, dedup=f"prot:{o.holding_key}:{stamp}:{o.qty}:{r.get('stop_trigger')}:{r.get('tp_trigger')}",
                   level="order")

    def _transmit(self, key: str, send: Callable[[], B.OrderAck]) -> OrderRecord:
        """증권사에 정확히 한 번 보내고 submit을 기록한다. 접수됐는지 모르면 unknown."""
        oid, raw, rej, soft = "", None, "", False
        try:
            ack = send()
            status, oid, msg, raw, rej = ack.status, ack.order_id, ack.message, ack.raw, ack.reason
            # 주문 내용이 거절된 것인지(증권사 코드가 있다) 시간대·장애·연결 문제인지
            soft = ack.transient or rej in (B.REJ_SESSION, B.REJ_AUTH) or not (rej or ack.code)
            if status not in (B.ST_REJECTED, B.ST_UNKNOWN) and not oid:
                status, msg = B.ST_UNKNOWN, "주문번호를 받지 못함"
        except B.BrokerError as e:
            status, msg, soft = (B.ST_UNKNOWN if e.unknown_outcome else B.ST_REJECTED), _err(e), not isinstance(e, B.NotSupported)
        except Exception as e:  # noqa: BLE001 — 어댑터 버그: 전송됐을 수도 있다
            status, msg = B.ST_UNKNOWN, f"예상 밖 오류({e.__class__.__name__})"
        self.journal.append("submit", key, status=status, order_id=oid, message=msg, raw=raw, reject_reason=rej,
                            transient=bool(soft and status == B.ST_REJECTED))
        return self.journal.orders()[key]

    def _cancel(self, o: OrderRecord, by: str, wait: bool = True, note: Optional[dict] = None) -> bool:
        """취소 요청 → 종료 상태 확인. 확인되면 True(그 사이 체결도 반영된다)."""
        # ``note``: 취소가 확인되면 보낼 알림. 저널에 먼저 적어 확인 직후 죽어도 다음 대사가 알린다
        self.journal.append("cancel_request", o.key, by=by, note=note)
        accepted = False
        try:
            ack = self.broker.cancel_order(o.order_id)
            accepted = ack.status not in (B.ST_REJECTED, B.ST_UNKNOWN)
            if ack.status == B.ST_REJECTED:
                self.journal.append("cancel_failed", o.key, message=ack.message)
        except B.BrokerError as e:
            if not e.unknown_outcome:
                self.journal.append("cancel_failed", o.key, message=_err(e))
        waited = 0.0
        while True:
            self._cancelling = True
            try:
                o = self._refresh(self.journal.orders()[o.key], gone_status=B.ST_CANCELLED if accepted else "")
                if not o.is_open:
                    return True
            except B.BrokerError:
                pass
            finally:
                self._cancelling = False
            if not wait or waited >= self.cfg.cancel_wait_sec:
                return False
            self.sleep(self.cfg.cancel_poll_sec)
            waited += self.cfg.cancel_poll_sec

    # ================================================================ 익절 지정가 유지·고아 주문 정리
    def _maintain_tp(self, h: dict, only_open: bool = False) -> None:
        key, rules, now = holding_key(h), R.rules_from_holding(h), self.clock()
        if rules.take_profit is None or rules.tp_basis != R.BASIS_TOUCH or (key, R.KIND_TP) in self.actions:
            return
        rule = self.store.rule(key, R.KIND_TP)
        if rule.get("status") != "armed" or self._alert_only_reason(R.KIND_TP, rules, rule) or self._temp_block(key):
            return
        if rule.get("retry_after") and now < datetime.fromisoformat(rule["retry_after"]):
            return
        if self.store.rule(key, R.KIND_STOP).get("status") in ("triggered", "working") or \
                any(o.status == B.ST_UNKNOWN for o in self.journal.open_orders() if o.holding_key == key):
            return
        market, caps = rules.market, self.broker.capabilities()
        if caps.can("server_protect", market):      # 서버 보호주문이 맡는다(두 방식을 함께 쓰지 않는다)
            return
        ses = mh.current_session(market, now)
        if only_open and not ses:
            return
        when = B.WHEN_NOW if ses else B.WHEN_NEXT_OPEN
        ses = ses or mh.next_session(market, now)
        if when == B.WHEN_NEXT_OPEN and not caps.can("next_open_limit", market):
            self.store.update_rule(key, R.KIND_TP, detail="예약 지정가 미지원 — 장중 감시가 켜져 있어야 익절 주문을 걸 수 있음")
            self._emit(f"{self._name(key, h)} 익절 지정가를 예약할 수 없습니다 — 장 시작 때 감시가 켜져 있어야 제출됩니다",
                       key, dedup=f"nores:{key}:{rule.get('stamp')}")
            return
        price = self._level_price(market, rules.take_profit)
        s = self.series.get(key)
        if s is None or not s.last or G.bars_stale(market, s.last.date, now, self.cfg.stale_biz_days):
            return
        if market == "KR" and price > s.last.close * (1 + KR_LIMIT_PCT / 100):
            self.store.update_rule(key, R.KIND_TP, detail="익절가가 다음 상한가보다 높아 주문을 걸지 않음(닿을 수 없음)")
            return
        qty = self._target_qty(key, R.KIND_TP, rules, rule)
        try:
            sellable = self._sellable(key)
        except B.BrokerError:
            return
        if sellable is not None:
            qty = min(qty, sellable)
        if qty <= 0:
            return
        req = B.OrderRequest(market, rules.ticker, B.SIDE_SELL, qty, B.TYPE_LIMIT, price, when)
        o, why = self._submit(req, kind=R.KIND_TP, trigger_id=ses.date.isoformat(), stamp=rule.get("stamp", ""),
                              session=ses.date.isoformat(), reason="익절 지정가 유지", h=h, resting=True)
        if o is None and why != "dup":
            self._emit(f"{self._name(key, h)} 익절 지정가를 걸지 못했습니다: {why}", key,
                       dedup=f"tpfail:{key}:{ses.date.isoformat()}", level="error")

    def _cancel_orphans(self, only: Optional[str] = None) -> None:
        """승인이 풀렸거나 가격이 바뀐 규칙의 자동 주문을 취소한다."""
        if self.broker is None:
            return
        for o in self.journal.open_orders():
            if not o.auto or o.status == B.ST_UNKNOWN or (only and o.holding_key != only):
                continue
            h, rule = self._holding(o.holding_key), self.store.rule(o.holding_key, o.kind)
            if o.is_protect and h is not None:
                continue                            # 보호주문은 _maintain_protection이 맞춘다
            legacy = o.resting and not o.is_protect and self.broker.capabilities().can("server_protect", o.market)
            if h is not None and not legacy and rule.get("order_key") == o.key and \
                    self._alert_only_reason(o.kind, R.rules_from_holding(h), rule) is None:
                continue
            if self._cancel(o, "engine", wait=False):
                self._emit(f"{self._name(o.holding_key, h)} {KIND_KO[o.kind]} 주문 {o.qty}주를 취소했습니다(승인 해제·가격 변경)",
                           o.holding_key, dedup=f"orphan:{o.key}")
            else:
                self._emit(f"⚠️ {self._name(o.holding_key, h)} 승인이 풀린 {KIND_KO[o.kind]} 주문의 취소가 확인되지 않습니다 — "
                           "증권사 앱에서 확인하세요", o.holding_key, dedup=f"orphanfail:{o.key}", level="error")

    # ================================================================ 동작의 끝: 보호 공백을 숨기지 않는다
    @contextlib.contextmanager
    def action(self, key: Optional[str] = None):
        """증권사와 말하는 동작 하나를 감싼다(엔진 잠금 포함). 도중에 연결이 끊겨 예외로 나가더라도 끝에서 반드시
        ``_tell_gaps``를 거친다 — 우리가 취소한 보호주문은 되돌렸거나, 매도로 바뀌었거나, 알렸거나 셋 중 하나다."""
        with file_lock(self.cfg.engine_lock_path, self.cfg.lock_timeout_sec):
            self._nest += 1
            try:
                yield
            finally:
                self._nest -= 1
                if not self._nest:
                    with contextlib.suppress(Exception):
                        self._tell_gaps(key)

    def _tell_gaps(self, only: Optional[str] = None) -> None:
        """승인된 서버 보호가 지금 없거나 있는지 모르면 상태와 알림에 남긴다. 저널·장부만 본다(네트워크 없음)."""
        orders, told = list(self.journal.orders().values()), self.store.read_state()["alerts"]
        for h in self.store.read_book().holdings:
            key = holding_key(h) if isinstance(h, dict) else ""
            if not key or (only and key != only) or not self.server_protect(key[:2]):
                continue
            mine = [o for o in orders if o.holding_key == key]
            for o in mine:
                if o.is_protect and o.is_open and o.doubt and not any(     # 부른 쪽이 이미 같은 말을 했으면 되풀이하지 않는다
                        a.startswith(f"{p}:{o.key}") for a in told for p in ("protcancel", "cancelfail", "orphanfail", "cacancel")):
                    self._emit(f"⚠️ {self._name(key, h)} 서버 보호주문 {o.qty}주의 취소를 요청했지만 결과를 확인하지 못했습니다 — 남아 있는지 "
                               "없어졌는지 모릅니다. 증권사 앱에서 확인하세요. 연결되면 다음 점검이 다시 확인합니다", key,
                               dedup=f"doubt:{o.key}:{o.updated_at}", level="error")
            rules, gaps = R.rules_from_holding(h), []
            if f"soldout:{key}:0" in told or f"soldout:{key}:0" in self.store.read_state()["alerts"]:
                continue                        # 증권사에 주식이 없다고 이미 말했다
            for kind in KINDS:
                rule = self.store.rule(key, kind)
                if not self._approved(key, kind, rules, limbo=True) or rule.get("status") == "working" or rule.get("met"):
                    continue
                had = any(o.is_protect and not o.is_open and o.status == B.ST_CANCELLED and
                          (o.meta.get("stamps") or {}).get(kind) == rule.get("stamp") for o in mine)
                busy = sum(o.remaining for o in mine if o.is_open and o.side == B.SIDE_SELL and not o.is_protect)
                if had and not any(o.is_protect and o.is_open and kind in o.kinds for o in mine) and \
                        self._target_qty(key, kind, rules, rule) > busy and rules.shares > busy:
                    gaps.append(kind)
            if not gaps:
                continue
            for kind in gaps:
                if self.store.rule(key, kind).get("status") == "resting":
                    self.store.update_rule(key, kind, status="armed", detail="서버 보호주문이 없음 — 다음 점검이 다시 겁니다")
            st = self.store.read_state()
            why = (st["protect"].get(key) or {}).get("error") or "작업 도중 증권사 연결이 끊겼습니다"
            self._protect_note(key, why)
            if not any(a.startswith(f"noprot:{key}:") for a in st["alerts"]):
                self._emit(f"🚨 {self._name(key, h)} {'·'.join(KIND_KO[k] for k in gaps)} 보호주문이 지금 서버에 없습니다: {why}. "
                           "다음 점검이 다시 겁니다 — 급하면 증권사 앱에서 직접 거세요", key, dedup=f"noprot:{key}:gap", level="error")

    # ================================================================ 서버 보호주문(§10.4)
    def server_protect(self, market: str) -> bool:
        return self.broker is not None and self.broker.capabilities().can("server_protect", market)

    def _protects(self, key: str) -> list[OrderRecord]:
        return [o for o in self.journal.open_orders() if o.is_protect and o.holding_key == key]

    def _approved(self, key: str, kind: str, rules: R.ExitRules, limbo: bool = False) -> bool:
        """이 규칙의 이름으로 서버 보호주문이 살아 있어도 되는가(승인된 auto + touch, 끝나거나 멈추지 않음).

        ``limbo``: 결과 불명 주문 때문에 error가 된 규칙은 승인 자체가 사라진 것이 아니므로 이미 걸린 것은 남겨 둔다."""
        rule = self.store.rule(key, kind)
        ended = ("suspended", "done") if limbo else ("suspended", "done", "error")
        return rules.has(kind) and rules.basis(kind) == R.BASIS_TOUCH and (key, kind) not in self.actions and \
            rule.get("status") not in ended and self._approval_gap(kind, rules, rule) is None

    def _off_reason(self, key: str, kinds, rules: R.ExitRules) -> str:
        for k in kinds:
            rule = self.store.rule(key, k)
            why = self._approval_gap(k, rules, rule) or (rule.get("detail") if rule.get("status") in ("suspended", "error", "done") else "") or \
                ("기업행위 감지" if (key, k) in self.actions else "" if rules.basis(k) == R.BASIS_TOUCH else "종가 기준으로 바뀜")
            if why:
                return f"{KIND_KO[k]}: {why}"
        return "규칙이 꺼짐"

    def _protect_note(self, key: str, detail: Optional[str]) -> None:
        """화면에 보여 줄 마지막 실패 사유(None이면 지운다)."""
        with self.store.edit_state() as st:
            row = {**st["protect"].get(key, {}), "error": detail, "at": iso(self.clock())}
            if detail is None:
                row.pop("error")
            if detail is None and not row.get("foreign"):
                st["protect"].pop(key, None)
            elif row != st["protect"].get(key):
                st["protect"][key] = row

    def _no_protection(self, key: str, h: dict, why: str, stamp: str = "") -> None:
        self._protect_note(key, why)
        self._emit(f"🚨 {self._name(key, h)} 지금 서버 보호주문이 없습니다: {why}", key,
                   dedup=f"noprot:{key}:{stamp}:{why}:{G.kst_day(self.clock())}", level="error")

    def _check_foreign(self, key: str, h: dict, automatic: bool) -> None:
        """사용자가 증권사 앱에서 건 조건주문 — 절대 건드리지 않고 알리기만 한다."""
        if self._server_list is None:
            try:
                self._server_list = self.broker.list_protects()
            except B.BrokerError as e:
                log.warning("list_protects failed: %s", _err(e))
                return
        if any(o.status == B.ST_UNKNOWN for o in self._protects(key)):
            return                                  # 결과 불명인 우리 주문일 수 있다
        known = {o.order_id for o in self.journal.orders().values() if o.order_id}
        rows = [s for s in self._server_list if f"{s.market}:{s.ticker}" == key and s.order_id not in known]
        view = [{"qty": s.qty, "stop": s.stop_trigger, "tp": s.tp_trigger} for s in rows]
        with self.store.edit_state() as st:
            row = dict(st["protect"].get(key, {}))
            if view:
                row["foreign"] = view
                st["protect"][key] = row
            elif row.pop("foreign", None):
                if row.get("error"):
                    st["protect"][key] = row
                else:
                    st["protect"].pop(key, None)
        if automatic:
            for s in rows:
                self._emit(f"⚠️ {self._name(key, h)} 증권사 앱에서 만든 조건주문({s.qty}주)이 있습니다 — 자동 매도와 둘 다 발동하면 "
                           "두 번 팔릴 수 있습니다. 앱의 조건주문을 취소하거나 이 종목의 자동 매도를 끄세요.", key,
                           dedup=f"foreign:{key}:{s.order_id}", level="error")

    def _maintain_protection(self, key: str, patient: bool = False, depth: int = 0) -> None:
        """서버에 걸린 보호주문을 규칙이 원하는 상태에 맞춘다: 같으면 그대로, 다르면 취소 → 확인 → 등록.

        ``patient``: 감시 틱에서 부를 때 — 직전 실패 뒤 protect_after가 지나야 다시 시도한다."""
        h, now = self._holding(key), self.clock()
        if h is None or self.broker is None:
            return
        rules, market = R.rules_from_holding(h), parse_key(key)[0]
        if not self.server_protect(market):
            return
        live, s = self._protects(key), self.series.get(key)
        limbo = any(o.status == B.ST_UNKNOWN for o in self.journal.open_orders() if o.holding_key == key)
        rs = {k: self.store.rule(key, k) for k in KINDS}
        on = {k for k in KINDS if self._approved(key, k, rules, limbo)}
        busy_stop = rs[R.KIND_STOP].get("status") in ("triggered", "working")
        fired = [o for o in live if o.leg]
        block = self._temp_block(key)
        # 1) 꺼진 규칙의 주문을 먼저 걷는다. 다른 사정(결과 불명·발동·킬 스위치)이 있어도 승인하지 않은 매도는 남기지 않는다.
        #    한쪽만 꺼진 OCO는 바로 바꿔 걸 수 있으면 3)에서 교체하고, 바꿔 걸 수 없으면 여기서 취소하고 알린다.
        stuck = bool(limbo or fired or busy_stop or block or key in self.unsure)
        off = [o for o in live if o.status != B.ST_UNKNOWN and not set(o.kinds) <= on and (stuck or not set(o.kinds) & on)]
        if off:
            if not self._withdraw(key, h, off, on, rules):
                return
            if any(self.journal.orders()[o.key].filled_qty for o in off) and depth < 3:
                return self._maintain_protection(key, patient, depth + 1)
            live = [o for o in live if o not in off]
            fired = [o for o in live if o.leg]
        self._check_foreign(key, h, any(rules.mode(k) == R.MODE_AUTO and r.get("armed_at") for k, r in rs.items()))
        # 아래의 '지금은 손대지 않는다' 갈래들도 한 가지는 지킨다: 살아 있는 매도의 합 ≤ 보유
        if limbo or fired or busy_stop or block or key in self.unsure:
            cut, _ = self._make_room(key, 0)
            if cut:
                if not (limbo or block or key in self.unsure):
                    self._restore(key, cut, shrink=True)
                live = self._protects(key)
                fired = [o for o in live if o.leg]
        if limbo:
            self._protect_note(key, NOTE_LIMBO)
            return
        if key in self.unsure:
            return                                  # 사유는 _refresh가 적었다
        if key in self.short and block and block[0] == "mismatch" and not fired and not any((key, k) in self.actions for k in KINDS):
            self._shrink_to_broker(key, h, rules, live, on, patient)
            return
        if fired:
            self._while_fired(key, rules, live, on)
            return
        if busy_stop and (live or rs[R.KIND_STOP].get("status") == "working" or R.KIND_TP not in on):
            return                                  # _execute가 처리한다
        # (손절이 보류 중인데 서버에 아무것도 없으면 — 집행 도중 죽었다 — 익절만이라도 다시 건다. 집행할 때 다시 취소한다)
        targets = [k for k in KINDS if k in on and rs[k].get("status") in ("armed", "resting")]
        for k in list(targets):                     # 이미 지난 익절가는 가격이 내려올 때까지 서버에 걸 수 없다
            if k == R.KIND_TP and rs[k].get("met"):
                if s is not None and s.last and s.last.date.isoformat() >= str(rs[k]["met"]) and s.last.close < rules.take_profit:
                    self.store.update_rule(key, k, met=None, detail=None)
                else:
                    targets.remove(k)
        # 다른 매도 주문(수동·종가 익절)이 잡은 수량은 보호하지 않는다 — 겹치면 이중 매도다
        busy = sum(o.remaining for o in self.journal.open_orders()
                   if o.holding_key == key and o.side == B.SIDE_SELL and not o.is_protect)
        whole = max(0, self._target_qty(key, R.KIND_STOP, rules, rs[R.KIND_STOP]) - busy)
        if hasattr(self.broker, "process"):         # 페이퍼: 수동 매도로 가상 보유가 장부보다 적을 수 있다
            whole = min(whole, int(sum(p.qty for p in self.broker.get_positions() if f"{p.market}:{p.ticker}" == key)))
        tp_left = self._target_qty(key, R.KIND_TP, rules, rs[R.KIND_TP]) if R.KIND_TP in targets else 0
        for k in list(targets):
            if self._target_qty(key, k, rules, rs[k]) <= 0:
                self.store.update_rule(key, k, status="done", detail="매도 완료")
                targets.remove(k)
        want = P.desired(market, whole, rules.stop if R.KIND_STOP in targets else None,
                         rules.take_profit if R.KIND_TP in targets else None, tp_left,
                         stop_market=self.broker.capabilities().can("protect_stop_market", market),
                         limit_pct=self.cfg.protect_limit_pct)
        # 2) 비교
        days, today = int(self.cfg.protect_days), mh.local_date(market, now)
        stale, todo = [], list(want)
        for o in live:
            spec = P.spec_of(o.request)
            # 재승인으로 stamp만 바뀌었으면 주문은 그대로 두고 연결만 새로 한다(이 주문의 체결이 새 규칙에 귀속되게)
            link = {**(o.meta.get("stamps") or {}), **{k: rs[k].get("stamp") for k in spec.kinds if k in on}}
            if link != o.meta.get("stamps"):
                self.journal.append("relink", o.key, stamps=link)
            if spec in todo and not P.expiring(o.request["expires"], today, days) and not (o.server and self.user_saved):
                todo.remove(spec)
            else:
                stale.append(o)
        if block is None and todo and (s is None or not s.last or s.error):
            block = ("quote", s.error if s is not None and s.error else "시세를 확인할 수 없음")
        if block is None and todo:                  # 한도에 걸릴 거면 기존 보호를 취소하기 전에 멈춘다
            used = self.journal.auto_count_on(G.kst_day, G.kst_day(now), protect=True)
            why = G.g7_protect_limit(used + len(todo) - 1, int(self.cfg.max_protect_orders_per_day))
            if why:
                block = ("limit", why)
                self._emit(f"🚨 {self._name(key, h)} {why} — " + ("기존 보호주문을 그대로 둡니다(새 내용 미반영)" if live else
                           "지금 서버 보호주문이 없습니다"), key, dedup=f"protlimit:{key}:{G.kst_day(now)}", level="error")
        if block:                                   # 새로 걸 수 없다 → 아직 쓸모 있는 보호는 남겨 둔다
            useless = [o for o in stale if not set(o.kinds) & set(targets)]
            if useless and not self._withdraw(key, h, useless, on, rules):
                return
            bare = [k for k in targets if not any(k in o.kinds for o in live if o not in useless)]
            for k in bare:
                self.store.update_rule(key, k, status="armed", detail=f"서버 보호 대기: {block[1]}")
            if bare and todo:       # 어떤 경로로(집행·수동 매도 도중 죽음 포함) 사라졌든, 못 거는 동안은 없다고 말한다
                self._emit(f"⚠️ {self._name(key, h)} {'·'.join(KIND_KO[k] for k in bare)} 보호주문이 지금 서버에 없습니다: {block[1]}", key,
                           dedup=f"noprot:{key}:bare:{'+'.join(bare)}:{block[1]}", level="error")
            if todo:
                self._protect_note(key, block[1])
            return
        if patient and todo and any(rs[k].get("protect_after") and now < datetime.fromisoformat(rs[k]["protect_after"]) for k in targets):
            return
        # 3) 취소 → 확인
        before = [P.spec_of(o.request) for o in stale]
        if stale and not self._withdraw(key, h, stale, on, rules, replacing=bool(todo)):
            return
        if stale and depth < 3 and any(self.journal.orders()[o.key].filled_qty for o in stale):
            return self._maintain_protection(key, patient, depth + 1)      # 취소하는 사이 체결됐다 → 줄어든 수량으로 다시 계산
        # 4) 등록 — 취소를 기다리는 사이 킬 스위치가 켜졌을 수 있다
        block = self._temp_block(key) if todo else None
        if block:
            for k in targets:
                self.store.update_rule(key, k, status="armed", detail=f"서버 보호 대기: {block[1]}")
            self._no_protection(key, h, f"{block[1]} — " + ("기존 보호주문은 이미 취소됐습니다" if stale else "새로 걸지 않습니다"))
            return
        failed, why, soft = [], "", True
        for i, spec in enumerate(todo):
            block = self._temp_block(key) if i else None        # 첫 등록 사이에 킬 스위치가 켜졌으면 나머지는 보내지 않는다
            if block:
                failed, why = failed + todo[i:], block[1]
                break
            o = self._register(key, h, spec)
            if o is None or o.status == B.ST_UNKNOWN:
                self._protect_note(key, "등록 결과를 알 수 없습니다 — 증권사 앱에서 확인 후 재승인하세요")
                return
            if o.status != B.ST_REJECTED:
                continue
            if o.reject_reason == B.REJ_ALREADY_MET and depth < 3 and self._already_met(key, h, spec):
                if self.store.rule(key, R.KIND_STOP).get("status") not in ("triggered", "working"):
                    self._maintain_protection(key, depth=depth + 1)     # 익절만 지난 경우: 손절 보호는 따로 건다
                return
            why, soft = self._why_refused(o), soft and o.transient
            if o.reject_reason == B.REJ_DUPLICATE and spec.tp_trigger is not None:
                self.store.update_rule(key, R.KIND_TP, status="error", detail=why)      # OCO는 종목당 하나 — 손절만이라도 건다
            failed.append(spec)
        saved = [x for spec in failed for x in [self._fallback(key, h, spec, before, rules)] if x]
        self._after_register(key, h, targets, failed, saved, why, soft)

    def _live_sells(self, key: str, ask: bool = False) -> tuple[int, int]:
        """(우리가 낸 살아 있는 매도의 남은 수량 합, 팔 수 있는 정수 보유). 결과 불명 주문도 살아 있다고 본다. OCO는 한 건으로 센다.

        ``ask``: 장부뿐 아니라 증권사 잔고도 확인해 적은 쪽을 쓴다(앱에서 따로 팔았을 수 있다)."""
        live = sum(o.remaining for o in self.journal.open_orders() if o.holding_key == key and o.side == B.SIDE_SELL)
        have = int(shares_of(self._holding(key)))
        if ask or hasattr(self.broker, "process"):  # 페이퍼의 가상 보유는 장부와 다를 수 있다
            have = min(have, int(sum(p.qty for p in self.broker.get_positions() if f"{p.market}:{p.ticker}" == key)))
        return live, have

    def _make_room(self, key: str, extra: int, ask: bool = False, cut: Optional[list] = None) -> tuple[list[OrderRecord], str]:
        """**불변식: 살아 있는 매도 + 새로 낼 매도 ≤ 보유.** 넘치면 보호주문을 취소·확인해 자리를 만든다(발동하지 않은 것부터).

        수동 매도를 보내기 직전과, 보호주문을 맞추는 모든 경로가 이 함수를 지난다. (취소한 주문, 자리를 못 만든 이유)"""
        cut = [] if cut is None else cut        # 부르는 쪽이 넘긴 목록이면 도중에 끊겨도 무엇을 취소했는지 남는다
        if ask and self.unknown_orders(key):        # 취소한 보호주문을 되돌릴 수 없는 상황이다(결과 불명이 있으면 새로 걸지 않는다)
            live, have = self._live_sells(key, ask)
            return cut, "" if live + extra <= have else ("결과가 확인되지 않은 주문이 있어 수량이 겹칠 수 있습니다 — 증권사 앱에서 그 주문을 "
                                                         "확인하고 규칙을 다시 승인한 뒤 파세요")
        for o in sorted(self._protects(key), key=lambda x: (bool(x.leg), x.qty)):
            live, have = self._live_sells(key, ask)
            if live + extra <= have:
                return cut, ""
            if o.status == B.ST_UNKNOWN:
                continue
            note = None if ask else {"text": f"⚠️ {self._name(key, self._holding(key))} 서버 보호주문 {o.qty}주가 지금 팔 수 있는 수량보다 많아 "
                                             "취소했습니다 — 남은 수량의 보호 상태를 확인하세요", "level": "error", "send": True}
            if not self._cancel(o, "engine", note=note):
                return cut, "서버 보호주문의 취소가 확인되지 않습니다"
            cut.append(self.journal.orders()[o.key])
        live, have = self._live_sells(key, ask)
        if live + extra <= have:
            return cut, ""
        return cut, f"보유 {have}주 중 {live}주가 이미 다른 매도 주문에 잡혀 있습니다" if live else f"보유 {have}주보다 많이 팔 수 없습니다"

    def _shrink_to_broker(self, key: str, h: dict, rules: R.ExitRules, live: list[OrderRecord], on: set, patient: bool) -> None:
        """앱에서 일부를 팔아 서버 보호가 남은 주식보다 크면, **같은 가격으로** 남은 수량만큼만 다시 건다(발동해도 수량 부족으로
        거절되지 않게). 줄이기만 하고, 장부와 '자동 매도 멈춤'은 그대로 둔다 — 장부는 사용자가 가져오기로 맞춘다.

        취소하기 전에 걸 내용을 상태 파일(``shrink``)에 적는다 — 도중에 끊기면 다음 실행이 그것을 보고 이어서 건다."""
        market, left, nm = parse_key(key)[0], self.short[key], self._name(key, h)
        busy = sum(o.remaining for o in self.journal.open_orders()
                   if o.holding_key == key and o.side == B.SIDE_SELL and not o.is_protect)
        room, total = max(0, int(left) - busy), sum(o.qty for o in live)
        mism = self.blocked[key][1]
        fix = "증권사에서 가져오기로 장부를 맞추세요"
        if left == 0:
            for o in live:
                if not self._cancel(o, "engine"):
                    self._protect_note(key, "증권사에 남은 주식이 없는데 보호주문의 취소가 확인되지 않습니다 — 증권사 앱에서 확인하세요")
                    return                  # 알림은 _tell_gaps가 한다
            for k in on:
                if self.store.rule(key, k).get("status") in ("armed", "resting"):
                    self.store.update_rule(key, k, status="armed", detail="증권사에 남은 주식이 없음")
            self._plan_shrink(key, None)
            self._protect_note(key, mism)
            self._emit(f"⚠️ {nm} 앱에서 모두 판 것으로 보여(증권사 0주)" + (" 서버 보호주문을 취소했습니다" if live else " 보호할 주식이 없습니다")
                       + f". {fix}", key, dedup=f"soldout:{key}:0", level="error")
            return
        rec = self.store.read_state()["shrink"].get(key) or {}
        base = [P.spec_of(s) for s in rec.get("want") or []] or [P.spec_of(o.request) for o in live]
        base = [s for s in base if set(s.kinds) <= on]
        want = P.shrink(base, room, self.broker.capabilities().can("protect_stop_market", market))
        todo, stale = list(want), []
        for o in live:
            spec = P.spec_of(o.request)
            todo.remove(spec) if spec in todo else stale.append(o)
        if not rec and total <= room:       # 이미 남은 수량 안이다(늘리지 않는다)
            self._protect_note(key, mism + (f" · 서버 보호는 {total}주" if live else ""))
            return
        if not todo and not stale:
            self._plan_shrink(key, None)
            return
        now = self.clock()
        if patient and rec.get("after") and now < datetime.fromisoformat(rec["after"]):
            return
        used = self.journal.auto_count_on(G.kst_day, G.kst_day(now), protect=True)
        why = G.g7_protect_limit(used + max(1, len(todo)) - 1, int(self.cfg.max_protect_orders_per_day))
        if why:
            self._emit(f"⚠️ {nm} 서버 보호주문({total}주)이 남은 {left:g}주보다 많은데 줄이지 못했습니다: {why}. {fix}", key,
                       dedup=f"shrunk:{key}:limit:{G.kst_day(now)}", level="error")
            return
        total = int(rec.get("from") or total)
        self._plan_shrink(key, {"want": [asdict(s) for s in want], "from": total})
        for o in stale:
            if not self._cancel(o, "engine"):
                return                      # 무엇이 확인되지 않았는지는 _tell_gaps가 알린다
        block = self._temp_block(key)
        if any(self.journal.orders()[o.key].filled_qty for o in stale) or block is None or block[0] != "mismatch":
            return                          # 취소하는 사이 체결됐거나 킬 스위치가 켜졌다 → 새로 걸지 않는다(공백은 _tell_gaps가 알린다)
        bad, soft = "", True
        for spec in todo:
            o = self._register(key, h, spec)
            if o is None or o.status in (B.ST_UNKNOWN, B.ST_REJECTED):
                bad = "등록 결과를 알 수 없습니다" if o is None or o.status == B.ST_UNKNOWN else \
                    "가격이 이미 기준을 넘었습니다 — 가져오기로 장부를 맞추면 매도합니다" if o.reject_reason == B.REJ_ALREADY_MET else self._why_refused(o)
                soft = soft and o is not None and o.transient
                if o is None or o.status == B.ST_UNKNOWN:
                    break                       # 접수됐는지 모르는 주문이 생겼다 — 더 보내지 않는다
        done = sum(o.qty for o in self._protects(key))
        for k in on:
            if self.store.rule(key, k).get("status") not in ("armed", "resting"):
                continue                        # 보류 중인 매도는 그대로 — 장부가 맞춰지면 집행한다
            mine = [o for o in self._protects(key) if k in o.kinds]
            self.store.update_rule(key, k, status="resting" if mine else "armed",
                                   detail=f"서버 감시 중 · 만료 {min(o.request['expires'] for o in mine)}" if mine else f"서버 보호 대기: {mism}")
        self._plan_shrink(key, {"want": [asdict(s) for s in want], "from": total,
                                "after": iso(now + (PROTECT_RETRY if soft else 12 * PROTECT_RETRY))} if bad else None)
        if bad and not done:
            self._no_protection(key, h, f"남은 {left:g}주에 맞춰 줄이다가 거절됐습니다({bad})")
            return
        self._protect_note(key, mism + f" · 서버 보호는 {done}주" + (f"만 걸림({bad})" if bad else ""))
        kinds = "·".join(KIND_KO[k] for k in KINDS if any(k in s.kinds for s in want))
        self._emit(f"⚠️ {nm} 앱에서 일부를 판 것으로 보여 서버 {kinds}을 {total}주 → {done}주로 줄였습니다" + (f"({bad})" if bad else "")
                   + f". 자동 매도는 멈춰 있습니다 — {fix}", key, dedup=f"shrunk:{key}:{total}:{done}", level="error")

    def _plan_shrink(self, key: str, plan: Optional[dict]) -> None:
        if plan is None and key not in self.store.read_state()["shrink"]:
            return
        with self.store.edit_state() as st:
            if plan is None:
                st["shrink"].pop(key, None)
            else:
                st["shrink"][key] = plan

    def _withdraw(self, key: str, h: dict, orders: list[OrderRecord], on: set, rules: R.ExitRules, replacing: bool = False) -> bool:
        """보호주문들을 취소하고 확인한다. 규칙이 꺼져서 걷는 것이면 무엇을 왜 취소했는지 알린다. 하나라도 확인 안 되면 False."""
        nm = self._name(key, h)
        for o in orders:
            lost = [k for k in o.kinds if k not in on]
            by_user = bool(lost) and set(lost) <= self.user_off
            note = None
            if not replacing:
                f = lambda v: ticks.fmt_price(o.market, v)      # noqa: E731
                legs = " · ".join(f"{KIND_KO[k]} {f(o.request.get(k + '_trigger'))}" for k in o.kinds)
                left = [KIND_KO[k] for k in o.kinds if k in on]
                note = {"text": f"{'ℹ️' if by_user and not left else '⚠️'} {nm} 서버 보호주문({legs}, {o.qty}주)을 취소했습니다 — "
                                + (self._off_reason(key, lost, rules) if lost else "보호할 수량이 없습니다")
                                + (f". 함께 묶여 있던 {'·'.join(left)}도 지금 서버에 없습니다" if left else ""),
                        "level": "info" if by_user else "error", "send": not by_user or bool(left)}
            if self._cancel(o, "engine", note=note):
                continue
            why = ("자동 매도를 껐지만 서버 보호주문의 취소가 확인되지 않습니다 — 아직 살아 있으면 팔릴 수 있으니 증권사 앱에서 취소하세요" if lost else
                   "기존 보호주문의 취소가 확인되지 않아 새로 걸지 않았습니다(이중 매도 방지) — 증권사 앱에서 확인하세요")
            self._protect_note(key, why)
            self._emit(f"⚠️ {nm} {why}", key, dedup=f"protcancel:{o.key}:{G.kst_day(self.clock())}", level="error")
            return False
        return True

    def _while_fired(self, key: str, rules: R.ExitRules, live: list[OrderRecord], on: set) -> None:
        """발동한 보호주문의 결과를 기다리는 동안: 익절이 발동한 OCO의 손절 다리는 서버에 없다 → 로컬 감시·점검이 맡게 한다."""
        if R.KIND_STOP not in on or self.store.rule(key, R.KIND_STOP).get("status") not in ("armed", "resting"):
            return
        if any(o.leg == R.KIND_STOP for o in live):
            return
        watched = sum(o.qty for o in live if not o.leg and R.KIND_STOP in o.kinds)
        need = self._target_qty(key, R.KIND_STOP, rules, self.store.rule(key, R.KIND_STOP))
        if watched < need:
            self.store.update_rule(key, R.KIND_STOP, status="armed",
                                   detail=f"익절 주문이 체결을 기다리는 동안 손절 {need - watched}주는 서버에 없음 — 실시간 감시가 돌 때만 손절")

    @staticmethod
    def _why_refused(o: OrderRecord) -> str:
        if o.reject_reason == B.REJ_DUPLICATE:
            return "토스 앱에서 건 조건주문이 있습니다 — 앱에서 취소하거나 이 규칙을 끄세요"
        if o.reject_reason == B.REJ_AUTH:
            return f"증권사 인증 거부({o.message}) — Open API 키와 허용 IP를 확인하세요(집 공인 IP가 바뀌면 막힙니다)"
        if o.reject_reason == B.REJ_ALREADY_MET:
            return "가격이 이미 기준을 넘었습니다 — 다음 점검에서 판정합니다"
        return o.message or "사유 없음"

    def _fallback(self, key: str, h: dict, spec: P.Spec, before: list[P.Spec], rules: R.ExitRules) -> Optional[P.Spec]:
        """등록이 거절됐다 → ① 손절만 ② 방금 취소한 이전 손절(지금 승인된 손절가보다 높지 않을 때만). 걸린 내용 또는 None."""
        if spec.stop_trigger is None or self._temp_block(key):
            return None
        tries = []
        if spec.tp_trigger is not None:
            mk = self.broker.capabilities().can("protect_stop_market", parse_key(key)[0])
            tries.append(P.Spec(spec.qty, spec.stop_trigger, None if mk else spec.stop_limit))
        old = max((b for b in before if b.stop_trigger is not None and b.stop_trigger < spec.stop_trigger),
                  key=lambda b: b.stop_trigger, default=None)
        if old is not None:
            mk = self.broker.capabilities().can("protect_stop_market", parse_key(key)[0])
            tries.append(P.Spec(spec.qty, old.stop_trigger, None if mk else old.stop_limit))
        for t in tries:
            o = self._register(key, h, t)
            if o is None or o.status == B.ST_UNKNOWN:
                return None
            if o.status != B.ST_REJECTED:
                return t
        return None

    def _after_register(self, key: str, h: dict, targets: list[str], failed: list, saved: list, why: str, soft: bool) -> None:
        f = lambda v: ticks.fmt_price(parse_key(key)[0], v)     # noqa: E731
        orders = self._protects(key)
        later = iso(self.clock() + (PROTECT_RETRY if soft else 12 * PROTECT_RETRY))
        for k in targets:
            mine = [o for o in orders if k in o.kinds]
            if self.store.rule(key, k).get("status") == "error":
                continue
            if mine:
                self.store.update_rule(key, k, status="resting", protect_after=later if failed else None,
                                       detail=f"서버 감시 중 · 만료 {min(o.request['expires'] for o in mine)}")
            else:
                self.store.update_rule(key, k, status="armed", protect_after=later if failed else None,
                                       detail=f"서버 보호주문 등록 실패: {why}" if failed else "보호할 수량이 없음(다른 매도 주문이 잡고 있음)")
        if not failed:
            self._protect_note(key, None)
            self._forget(f"noprot:{key}:")
            return
        stops = sum(o.qty for o in orders if R.KIND_STOP in o.kinds)
        if not orders:
            self._no_protection(key, h, why)
            return
        now_is = " · ".join(f"손절 {f(x.stop_trigger)} {x.qty}주" for x in saved) or f"손절 {stops}주만"
        text = f"새 보호주문이 거절됐습니다({why}) — 지금은 {now_is}로 보호 중입니다"
        lack = sum(x.qty for x in failed if x.stop_trigger is not None) - sum(x.qty for x in saved)
        if lack > 0:
            text += f". {lack}주는 손절이 걸려 있지 않습니다"
        self._protect_note(key, text)
        self._emit(f"⚠️ {self._name(key, h)} {text}. 다음 점검이 다시 시도합니다", key,
                   dedup=f"noprot:{key}:{text}:{G.kst_day(self.clock())}", level="error")

    def _register(self, key: str, h: dict, spec: P.Spec) -> Optional[OrderRecord]:
        """보호주문 하나를 저널에 적고 등록한다. 결과(거절 포함)를 돌려준다. 규칙 상태는 부르는 쪽이 정한다."""
        market, ticker = parse_key(key)
        stamps = {k: self.store.rule(key, k).get("stamp") for k in spec.kinds}
        base = f"{self.cfg.mode}:{key}:protect:{spec.digest}:{'+'.join(str(stamps[k]) for k in spec.kinds)}"
        okey = f"{base}#{sum(k.startswith(base + '#') for k in self.journal.orders()) + 1}"
        expires = mh.local_date(market, self.clock()) + timedelta(days=int(self.cfg.protect_days))
        req = spec.request(market, ticker, expires, okey)
        req.validate()
        meta = {"name": h.get("name", ""), "cost": h.get("cost"), "kinds": list(spec.kinds), "stamps": stamps,
                "level": spec.stop_trigger if spec.stop_trigger is not None else spec.tp_trigger}
        if not self.journal.begin(okey, market=market, ticker=ticker, kind="protect", auto=True, resting=True,
                                  request=req.to_dict(), session="", reason="서버 보호주문", meta=meta):
            return None
        o = self._transmit(okey, lambda: self.broker.place_protect(req))
        if o.status == B.ST_UNKNOWN:
            try:
                self._resolve_unknown(o)
            except Exception as e:  # noqa: BLE001
                self._mark_unknown(o, _err(e))
            o = self.journal.orders()[okey]
        if o.status == B.ST_REJECTED:
            self._finish_order(o)
        elif o.status != B.ST_UNKNOWN:
            self._announce_protect(o)
        return self.journal.orders()[okey]

    def _already_met(self, key: str, h: dict, spec: P.Spec) -> bool:
        """감시 가격을 이미 지나 거절됐다: 손절이면 바로 발동, 익절이면 알림. 어느 쪽인지 모르면 False."""
        if self.hold_fire:
            return False
        q, bad = self._quote(key)
        price = q.price if q is not None else None
        rules = R.rules_from_holding(h)
        if q is not None and self._live_action(key, h, spec.kinds[0], q):       # 분할 당일: '이미 지남'이 아니라 단위가 다르다
            return True
        only = spec.kinds[0] if len(spec.kinds) == 1 else None
        if only == R.KIND_STOP or (price is not None and spec.stop_trigger is not None and price <= spec.stop_trigger):
            shown = f"현재가 {ticks.fmt_price(q.market, price)} ≤ " if price is not None and price <= spec.stop_trigger else \
                "이미 손절가를 지남: "
            self._on_trigger(key, h, rules, R.Trigger(
                R.KIND_STOP, R.BASIS_TOUCH, rules.stop, price or rules.stop, rules.shares, None, True,
                reason=f"손절 발동: {shown}손절가 {ticks.fmt_price(rules.market, rules.stop)}"))
            self._execute(key, R.KIND_STOP, None if bad else q)
            return True
        if only == R.KIND_TP or (price is not None and spec.tp_trigger is not None and price >= spec.tp_trigger):
            if self.store.rule(key, R.KIND_TP).get("breach_ack"):      # "바로 매도됩니다"를 확인하고 승인했다
                shown = f"현재가 {ticks.fmt_price(rules.market, price)} ≥ " if price is not None and price >= rules.take_profit else ""
                self._on_trigger(key, h, rules, R.Trigger(
                    R.KIND_TP, R.BASIS_TOUCH, rules.take_profit, price or rules.take_profit, rules.tp_qty, None, True,
                    reason=f"익절 발동: {shown}익절가 {ticks.fmt_price(rules.market, rules.take_profit)}(즉시 매도 확인됨)"))
                self._execute(key, R.KIND_TP, None if bad else q)
                return True
            why = "이미 익절가를 넘어 서버에 걸 수 없습니다 — 직접 매도하거나 익절가를 올리세요"
            self.store.update_rule(key, R.KIND_TP, met=mh.local_date(rules.market, self.clock()).isoformat(), detail=why)
            self._emit(f"🎯 {self._name(key, h)} 익절가 {ticks.fmt_price(rules.market, rules.take_profit)}: {why}", key,
                       dedup=f"tpmet:{key}:{self.store.rule(key, R.KIND_TP).get('stamp')}", level="trigger")
            return True
        return False

    def sync_protection(self, key: str) -> dict:
        """규칙·수량을 바꾼 직후 그 종목만 점검의 앞부분(대사 → 기업행위 → 잔고 대조)을 거쳐 보호주문을 맞춘다.

        예외를 던지지 않는다. 현재 상태를 돌려준다."""
        try:
            if self.broker is not None:
                self._server_list = None
                self.unsure.discard(key)
                self._reconcile(key)
                h = self._holding(key)
                if h is None:               # 방금 전량 팔렸다 → 남은 보호주문은 없는 주식을 파는 주문이다
                    self._cancel_orphans(key)
                elif self.server_protect(parse_key(key)[0]):
                    self._load_series([key])
                    for k in KINDS:
                        self.actions.pop((key, k), None)
                    self._detect_actions([h])
                    self.blocked.pop(key, None)
                    self._check_positions([h], leftovers=False)
                    self._maintain_protection(key)
        except Exception as e:  # noqa: BLE001 — 저장은 이미 끝났다. 실패는 결과에 담는다
            log.warning("sync_protection failed: %s", e.__class__.__name__)
            with contextlib.suppress(StoreError):
                self._protect_note(key, f"보호주문을 맞추지 못했습니다: {_err(e)}" + (
                    " — 기존 보호주문이 서버에 그대로 남아 있습니다. 껐거나 바꾼 규칙이면 증권사 앱에서 취소하세요" if self._protects(key) else ""))
        return self.protection_view(key)

    def recheck(self, wait: float = RECHECK_LOCK_SEC) -> dict:
        """걸려 있는 주문의 지금 상태를 증권사에 묻고 저널·장부·규칙에 반영한다 — 화면을 열 때 부른다.

        대사(_reconcile)만 한다. 주문을 내지도 취소하지도 않는다: 조회만 통과시키는 껍데기로 브로커를 감싸므로 어떤 경로로도
        나가지 않는다. 그래서 앱에서 취소된 보호주문을 여기서 다시 걸지도 않는다 — 그 일은 다음 점검·감시와 화면의 버튼이 한다.
        다른 점검이 도는 중이면 건너뛴다(``busy``). 예외는 부른 쪽(service)이 받는다."""
        if self.broker is None:
            return {"checked": False, "busy": False, "events": [], "unsynced": []}
        self._reset_run()
        real = self.broker
        try:
            with file_lock(self.cfg.engine_lock_path, wait):
                self.broker = ReadOnlyBroker(real)
                try:
                    self._reconcile()
                finally:
                    self.broker = real
                with contextlib.suppress(Exception):
                    self._clear_stale_notes()
                with contextlib.suppress(Exception):
                    self._tell_gaps()
        except LockTimeout:
            return {"checked": False, "busy": True, "events": [], "unsynced": []}
        return {"checked": True, "busy": False, "events": list(self.events), "unsynced": sorted(self.unsynced)}

    def _clear_stale_notes(self) -> None:
        """방금의 대사로 풀린 화면용 사유를 지운다. 평소에는 대사 바로 뒤의 _maintain_protection이 지우지만 recheck는 거기까지
        가지 않는다 — 그대로 두면 증권사가 한 번 '모른다'고 답한 것이 다음 점검까지 화면에 '오류'로 남는다.

        '상태를 확인할 수 없음'은 이번에 그 종목의 주문을 모두 확인했을 때, '결과 불명 주문이 있음'은 그런 주문이 더 없을 때만 지운다."""
        limbo = {o.holding_key for o in self.journal.open_orders() if o.status == B.ST_UNKNOWN}
        for key, row in list(self.store.read_state()["protect"].items()):
            why = str(row.get("error") or "")
            if key in self.unsure or key in self.unsynced:
                continue
            if why.startswith(NOTE_UNSURE) or (why == NOTE_LIMBO and key not in limbo):
                self._protect_note(key, None)

    def protection_view(self, key: str, h: Optional[dict] = None, st: Optional[dict] = None,
                        orders: Optional[list[OrderRecord]] = None) -> dict:
        """화면용 보호 상태. 네트워크를 쓰지 않는다(저널 + 상태 파일)."""
        market = parse_key(key)[0]
        h, st = h or self._holding(key), st or self.store.read_state()
        live = [o for o in (self.journal.open_orders() if orders is None else orders)
                if o.is_protect and o.is_open and o.holding_key == key]
        note = st["protect"].get(key, {})
        rows = [{"qty": o.qty, "stop": o.request.get("stop_trigger"), "stop_limit": o.request.get("stop_limit"),
                 "tp": o.request.get("tp_trigger"), "expires": o.request.get("expires"), "leg": o.leg,
                 "filled_qty": o.filled_qty, "key": o.key, "server": o.server} for o in live]
        doubt = next((o for o in live if o.doubt), None)
        rr = R.rules_from_holding(h or {})
        stray = sum(o.qty for o in live if not any(self._approved(key, k, rr, limbo=True) for k in o.kinds))
        halted = next((o for o in live if (o.server or {}).get("paused")), None)
        moved = next((o for o in live if o.server and not o.server.get("paused")), None)
        fired = next((o for o in live if o.leg), None)
        if fired:
            lim = fired.request.get("stop_limit" if fired.leg == B.LEG_STOP else "tp_limit")
            status, detail = "fired", f"{KIND_KO[fired.leg]} 발동" + (f", 지정가 {ticks.fmt_price(market, lim)}에 미체결" if lim else "")
        elif doubt:
            status, detail = "error", note.get("error") or "취소를 요청했지만 확인하지 못했습니다 — 보호주문이 남아 있는지 모릅니다. 증권사 앱에서 확인하세요"
        elif stray:
            status, detail = "error", f"자동 매도는 멈췄지만 서버 보호주문 {stray}주가 아직 남아 있습니다 — 다음 점검이 취소합니다. 급하면 증권사 앱에서 취소하세요"
        elif note.get("error") or any(o.status == B.ST_UNKNOWN for o in live):
            status, detail = "error", note.get("error") or "결과가 확인되지 않은 주문이 있음"
        elif halted:
            status, detail = "error", "증권사 앱에서 일시중지됨 — 다시 켜기 전에는 발동하지 않습니다"
        elif moved:
            status, detail = "error", "증권사 앱에서 내용이 바뀜 — 지금은 앱의 값으로 동작합니다. 되돌리려면 규칙을 다시 저장하세요"
        elif note.get("foreign"):
            status, detail = "foreign", "증권사 앱에서 만든 조건주문이 있습니다 — 자동 매도와 겹치면 두 번 팔릴 수 있습니다"
        elif live:
            status, detail = "watching", f"서버 감시 중 · 만료 {min(r['expires'] for r in rows)}"
        else:
            status, detail = "none", "서버 보호주문 없음"
        return {"supported": self.server_protect(market), "status": status, "orders": rows, "detail": detail,
                "foreign": note.get("foreign", [])}

    def cancel_protection(self, key: Optional[str] = None) -> tuple[list[str], list[str]]:
        """사용자가 서버 보호주문을 걷어낸다 → 규칙은 suspended(재승인해야 다시 건다). (취소됨, 실패) 종목 목록."""
        ok, bad = [], []
        for o in self.journal.open_orders():
            if not o.is_protect or (key and o.holding_key != key):
                continue
            done = o.status != B.ST_UNKNOWN and self.broker is not None and self._cancel(o, "user")
            (ok if done else bad).append(o.holding_key)
        return list(dict.fromkeys(ok)), list(dict.fromkeys(bad))

    # ================================================================ 일일 점검
    def _load_series(self, keys) -> None:
        now = self.clock()
        for key in keys:
            market, _, ticker = key.partition(":")
            if market in mh.TZ and ticker:
                self.series[key] = self.bars.get(market, ticker, now)

    def run_daily(self, dry_run: bool = False) -> dict:
        if dry_run:
            return self._dry_run()
        self._reset_run()
        try:
            with file_lock(self.cfg.engine_lock_path, self.cfg.lock_timeout_sec):
                return self._daily()
        except LockTimeout as e:
            why = f"다른 작업이 실행 중이라 점검을 건너뛰었습니다: {e}"
            if self.notifier:       # 상태 파일을 쓰지 않고 바로 알린다
                with contextlib.suppress(Exception):
                    self.notifier(f"{self.cfg.badge} 🚨 {why} — 잠시 뒤 '지금 점검'을 눌러 주세요")
            return {"ok": False, "skipped": True, "errors": [why], "events": [], "holdings": []}

    def _daily(self) -> dict:
        now, errors = self.clock(), []
        try:
            self.store.read_state()
            self._daily_steps([h for h in self.store.read_book().holdings if isinstance(h, dict)])
        except (StoreError, B.BrokerError) as e:
            errors.append(_err(e))
        except Exception as e:  # noqa: BLE001 — 한 번의 오류가 이미 낸 주문의 알림까지 삼키면 안 된다
            log.exception("daily failed")
            errors.append(f"점검 중 오류({e.__class__.__name__}): {_err(e)}")
        with contextlib.suppress(Exception):
            self._tell_gaps()
        rep = {"ok": not errors, "at": iso(now), "mode": self.cfg.mode, "dry_run": self.dry, "errors": errors,
               "config_errors": list(self.config_errors), "events": self.events, "holdings": self.lines}
        try:
            if errors:
                self._emit("점검 오류: " + "; ".join(errors), dedup=f"err:{G.kst_day(now)}:{errors[0][:80]}", level="error")
            with self.store.edit_state() as st:
                st["last_daily"] = {"at": iso(now), "ok": not errors, "n_holdings": len(self.lines),
                                    "n_events": len(self.events), "errors": errors}
                cut = iso(now - timedelta(days=120))
                st["alerts"] = {k: v for k, v in st["alerts"].items() if str(v) >= cut}
                st["settled"] = {k: v for k, v in st["settled"].items() if str(v) >= cut}
                st["gone"] = {k: v for k, v in st["gone"].items() if str(v.get("at")) >= iso(now - timedelta(days=30))}
            self._flush(f"트레이딩 점검 {now.astimezone(mh.TZ['KR']):%m/%d %H:%M}")
        except Exception as e:  # noqa: BLE001 — 상태 파일이 깨졌거나 쓸 수 없다 — 대기열을 못 쓰니 직접 알린다
            rep["ok"] = False
            if _err(e) not in errors:
                errors.append(_err(e))
            if self.notifier:
                with contextlib.suppress(Exception):
                    self.notifier(f"{self.cfg.badge} 🚨 점검 실패: {'; '.join(errors)}")
        return rep

    def _daily_steps(self, holdings: list[dict]) -> None:
        now = self.clock()
        if self.config_errors:
            self._emit("설정 오류 — 어떤 주문도 내지 않습니다(판정·알림만): " + "; ".join(self.config_errors),
                       dedup=f"config:{G.kst_day(now)}", level="error")
        w = mh.coverage_warning(now)
        if w:
            self._emit(w, dedup=f"coverage:{now:%Y-%m}")
        holdings = self._usable(holdings)
        keys = {holding_key(h) for h in holdings if R.rules_from_holding(h).shares > 0}
        self._load_series(sorted(keys | {o.holding_key for o in self.journal.open_orders()}))
        if self.journal.bad_lines:
            self._emit(f"주문 저널에 읽을 수 없는 줄이 {self.journal.bad_lines}개 있습니다(중단된 기록)",
                       dedup=f"badlines:{self.journal.bad_lines}")
        # 기업행위 → (페이퍼 체결 진행) → 대사 순서: 새 단위 봉으로 옛 단위 주문이 체결되면 안 된다
        self._detect_actions(holdings)
        self._advance_paper()
        self._reconcile()
        self._check_positions(holdings)
        for h in holdings:
            cur = self._holding(holding_key(h))
            if cur is None:
                continue
            self._guarded(holding_key(h), "판정", self._judge, cur)
        self._act(holdings)

    def _usable(self, holdings: list[dict]) -> list[dict]:
        """시장·티커를 읽을 수 없는 항목을 빼고(알린다) 나머지로 계속한다."""
        out = []
        for h in holdings:
            market, _, ticker = holding_key(h).partition(":")
            if market in mh.TZ and ticker and isinstance(h.get("ticker"), (str, int)):
                out.append(h)
                continue
            self._emit(f"⚠️ 장부 항목의 시장·티커를 읽을 수 없어 건너뜁니다: {h.get('name') or ''} {h.get('market')!r}:{h.get('ticker')!r} — "
                       "이 종목은 점검·보호되지 않습니다", dedup=f"badrow:{h.get('market')!r}:{h.get('ticker')!r}", level="error")
        return out

    def _guarded(self, key: str, what: str, fn, *a, **k):
        """종목 하나의 오류로 다른 종목의 손절을 놓치지 않는다: 알리고 다음으로 넘어간다."""
        try:
            return fn(*a, **k)
        except Exception as e:  # noqa: BLE001
            if not isinstance(e, (StoreError, B.BrokerError)):
                log.exception("%s failed", what)
            self._emit(f"🚨 {self._name(key, self._holding(key))} {what} 오류: {_err(e) if isinstance(e, (StoreError, B.BrokerError)) else e.__class__.__name__}"
                       " — 직접 확인하세요. 다음 점검이 다시 시도합니다", key, dedup=f"fail:{what}:{key}:{G.kst_day(self.clock())}", level="error")
            return None

    def _advance_paper(self) -> None:
        if self.broker is not None and hasattr(self.broker, "process"):
            skip = {k for k, _ in self.actions}
            self.broker.process({k: s for k, s in self.series.items() if k not in skip})

    def _act(self, holdings: list[dict], markets=None) -> None:
        keys = list(dict.fromkeys(holding_key(h) for h in holdings))
        for kind in (R.KIND_STOP, R.KIND_TP):       # 손절 먼저(하루 한도를 익절이 먼저 쓰지 않게)
            for key in keys:
                self._guarded(key, "매도", self._execute, key, kind, patient=markets is not None)
        self._guarded("", "승인 풀린 주문 정리", self._cancel_orphans)
        for key in keys:
            h = self._holding(key)
            if h is None:
                continue
            if self.broker is not None:
                self._guarded(key, "익절 주문", self._maintain_tp, h, only_open=markets is not None)
                self._guarded(key, "보호주문", self._maintain_protection, key, patient=markets is not None)
            s = self.series.get(key)                # 주문 결과를 화면 줄에 반영
            if s and s.last and any(x["key"] == key and x["text"].startswith(("손절", "익절")) for x in self.lines):
                self._line(key, h, s, self._describe(key, R.rules_from_holding(h), s))
        for key in keys:
            self._guarded(key, "서버 손절 확인", self._tell_unfired, key)
        self._prune()

    def _tell_unfired(self, key: str) -> None:
        """서버 손절이 '감시 중'인데 가격은 이미 손절가 아래인가. **알리기만 한다** — 여기서 팔면 서버 주문과 겹쳐 두 번 팔릴 수 있다.

        서버는 증권사 시세가 감시가에 닿아야 판다. 실계좌 1주 시험(2026-12-28)에서 다른 시세는 손절가 아래였는데 증권사 현재가가
        20분쯤 움직이지 않아 주문이 '감시 중'으로 남았다. 완료된 봉이 손절가를 지났으면 다음 일일 점검이 넘겨받아 판다(_judge) —
        그때까지 아무 말이 없던 틈을 메운다. 실시간 감시는 대사 주기마다, 일일 점검은 한 번 본다."""
        if self.broker is None or self._holding(key) is None or key in self.unsure or (key, R.KIND_STOP) in self.actions:
            return
        quiet = lambda o: o.status in B.WORKING and not o.leg and not o.doubt and not (o.server or {}).get("paused")      # noqa: E731
        mine = [o for o in self._protects(key) if R.KIND_STOP in o.kinds and quiet(o)]
        if not mine:
            return
        market, s, now = parse_key(key)[0], self.series.get(key), self.clock()
        q, bad = self._quote(key)
        here, live = q.price if q is not None and not bad else None, mh.is_open(market, now)
        there = live_bar_price(s, now)              # 지금 열려 있는 세션의 봉만 — 지난 세션의 장중 봉은 지금 가격이 아니다
        for o in mine:
            level = to_number((o.server or {}).get("stop")) or to_number(o.request.get("stop_trigger"))
            if not level or not any(p is not None and p <= level for p in (here, there)):
                continue
            self.sleep(UNFIRED_SETTLE_SEC)          # 시세가 막 닿았다면 서버가 주문을 만들 틈을 준 뒤 다시 묻는다
            o = self._refresh(o)                    # 그 사이 발동했으면 여기서 체결까지 반영된다 — 알릴 일이 아니다
            if not (o.is_open and quiet(o)) or key in self.unsure:      # 증권사도 상태를 모른다면 그 알림이 이미 나갔다
                continue
            seen = ", ".join(x for x in (f"증권사 현재가 {ticks.fmt_price(market, here)}" if here is not None else "증권사 현재가는 확인하지 못함",
                                         f"다른 시세 {ticks.fmt_price(market, there)}(지연될 수 있음)" if there is not None else "") if x)
            # 하루에 두 번까지: 정규장 밖(밤 점검)에서 한 번, 정규장 안(실시간 감시)에서 한 번
            self._emit(f"⚠️ {self._name(key, self._holding(key))} 가격이 손절가 {ticks.fmt_price(market, level)} 아래인데 서버 손절 주문 {o.qty}주는 "
                       f"아직 '감시 중'입니다 — {seen}. {UNFIRED_WHY[market]}. 두 번 팔리지 않게 여기서는 팔지 않았습니다 — "
                       "증권사 앱에서 확인하고, 급하면 직접 파세요", key,
                       dedup=f"unfired:{o.key}:{mh.local_date(market, now)}:{'regular' if live else 'off'}", level="error")

    def _prune(self) -> None:
        """장부에서 사라졌고 진행 중 주문도 없는 종목의 규칙 상태를 지운다."""
        keep = {holding_key(h) for h in self.store.read_book().holdings if isinstance(h, dict)}
        keep |= {o.holding_key for o in self.journal.open_orders()}
        with self.store.edit_state() as st:
            for part in ("rules", "protect", "shrink"):
                for key in [k for k in st[part] if k not in keep]:
                    del st[part][key]

    def _dry_run(self) -> dict:
        """부수효과 없이 '무엇을 했을지'만. 파일은 임시 사본에, 주문은 사본·DryRunBroker에만 기록한다."""
        tmp = Path(tempfile.mkdtemp(prefix="trader-dry-"))
        try:
            for p in (self.cfg.book_path, self.cfg.state_path, self.cfg.journal_path, self.cfg.paper_broker_path):
                if p.exists():
                    shutil.copy2(p, tmp / p.name)
            cfg = replace(self.cfg, data_dir=tmp)
            broker = self.broker
            if broker is not None and hasattr(broker, "process"):   # 페이퍼: 사본에서 그대로 돌린다
                from screener.broker.paper import PaperBroker

                st = Store(cfg)
                broker = PaperBroker(cfg.paper_broker_path, broker.quotes, self.clock,
                                     lambda: st.read_book().holdings, broker.initial_cash, cfg.lock_timeout_sec,
                                     profile=broker.profile)
            elif broker is not None:
                broker = DryRunBroker(broker)
            eng = Engine(cfg, broker, bars=self.bars, clock=self.clock, notifier=None, sleep=lambda _s: None)
            eng.config_errors, eng.dry = list(self.config_errors), True
            before = set(eng.journal.orders())
            rep = eng._daily()
            rep["orders"] = [o.to_dict() for k, o in eng.journal.orders().items() if k not in before]
            return rep
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    # ================================================================ 실시간 감시
    def run_watch(self, interval: Optional[float] = None, max_ticks: Optional[int] = None) -> dict:
        interval, n = float(interval or self.cfg.watch_interval_sec), 0
        self._reset_run()
        self._bounce, self._last_recon = {}, None
        try:
            with file_lock(self.cfg.watch_lock_path, 0.0), _keep_awake():
                try:
                    while max_ticks is None or n < max_ticks:
                        now = self.clock()
                        markets = [m for m in B.MARKETS if mh.is_open(m, now)]
                        if markets:
                            self._tick(now, markets)
                        elif min(mh.next_session(m, now).open for m in B.MARKETS) - now > timedelta(minutes=15):
                            break               # 열린 세션이 없고 곧 열리지도 않는다
                        else:
                            self._heartbeat(now)
                        n += 1
                        if max_ticks is None or n < max_ticks:
                            self.sleep(interval)
                except KeyboardInterrupt:
                    pass
                finally:
                    with contextlib.suppress(StoreError):
                        with self.store.edit_state() as st:
                            st["watch"] = {**st["watch"], "pid": None, "stopped_at": iso(self.clock())}
        except LockTimeout:
            return {"ok": False, "skipped": True, "errors": ["감시가 이미 실행 중입니다"], "ticks": 0}
        return {"ok": True, "ticks": n, "events": self.events, "errors": []}

    def _heartbeat(self, now: datetime) -> None:
        with self.store.edit_state() as st:
            st["watch"] = {"pid": os.getpid(), "last_tick": iso(now)}

    def _tick(self, now: datetime, markets: list[str]) -> None:
        try:
            with file_lock(self.cfg.engine_lock_path, 1.0):
                self._heartbeat(now)
                holdings = [h for h in self.store.read_book().holdings if isinstance(h, dict)
                            and R.rules_from_holding(h).market in markets and R.rules_from_holding(h).shares > 0
                            and R.rules_from_holding(h).ticker]
                if self._last_recon is None or (now - self._last_recon).total_seconds() >= self.cfg.reconcile_interval_sec:
                    self._last_recon = now
                    self.actions, self.blocked, self._server_list = {}, {}, None
                    self.unsynced, self.unsure = set(), set()
                    self._load_series(sorted({holding_key(h) for h in holdings}
                                             | {o.holding_key for o in self.journal.open_orders()}))
                    self._detect_actions(holdings)
                    self._advance_paper()
                    self._reconcile()
                    self._check_positions(holdings)
                    self._act(holdings, markets)
                for h in holdings:
                    self._guarded(holding_key(h), "감시", self._watch_one, h, now)
                self._tell_gaps()
        except LockTimeout:
            return                  # 일일 점검이 도는 중 — 다음 틱에
        except Exception as e:  # noqa: BLE001 — 감시는 계속 돌아야 한다
            log.exception("watch tick failed")
            with contextlib.suppress(StoreError):
                self._emit(f"감시 틱 오류({e.__class__.__name__}): {_err(e)}", level="error",
                           dedup=f"tick:{G.kst_day(now)}:{e.__class__.__name__}")
        with contextlib.suppress(StoreError):
            self._flush("실시간 감시")

    def _watch_one(self, h: dict, now: datetime) -> None:
        key = holding_key(h)
        for kind in (R.KIND_STOP, R.KIND_TP):       # 장 시작을 기다리던 트리거 / 재시도
            self._execute(key, kind, patient=True)
        if key in self._dirty:                      # 집행하느라 취소한 다른 규칙의 보호주문을 바로 다시 맞춘다
            self._dirty.discard(key)
            self._maintain_protection(key, patient=True)
        cur, s = self._holding(key), self.series.get(key)
        if cur is None or self.broker is None or s is None or not s.last:
            return
        rules, kinds = R.rules_from_holding(cur), []
        for kind in (R.KIND_STOP, R.KIND_TP):
            if rules.has(kind) and rules.basis(kind) == R.BASIS_TOUCH and (key, kind) not in self.actions and \
                    (self._ensure_rule(key, kind, rules, s).get("status") not in ("done", "triggered", "working", "resting")
                     or self._server_paused(key, kind)):
                kinds.append(kind)
        paper_open = hasattr(self.broker, "on_quote") and any(o.holding_key == key for o in self.journal.open_orders())
        if not kinds and not paper_open:
            return
        q, bad = self._quote(key)
        if bad:
            self._bounce = {k: v for k, v in self._bounce.items() if k[0] != key}
            self._emit(f"⚠️ {self._name(key, h)} 감시 불가: {bad}", key,
                       dedup=f"quote:{key}:{mh.local_date(rules.market, now)}", level="error")
            return
        kinds = [k for k in kinds if not self._live_action(key, h, k, q)]
        if paper_open and not any(k == key for k, _ in self.actions) and self.broker.on_quote(q):
            self._reconcile()
            cur = self._holding(key) or cur
        if R.KIND_STOP in kinds and self._alert_only_reason(R.KIND_STOP, rules, self.store.rule(key, R.KIND_STOP)):
            stop = R.evaluate(rules, live_price=q.price, kinds=[R.KIND_STOP])      # 알림뿐인 손절이 익절을 가리지 않게 따로 본다
            if stop:
                self._on_trigger(key, cur, rules, stop)
            kinds.remove(R.KIND_STOP)
        tr = R.evaluate(rules, live_price=q.price, kinds=kinds) if kinds else None
        bk = (key, tr.kind, tr.level) if tr else None
        self._bounce = {k: v for k, v in self._bounce.items() if k[0] != key or k == bk}
        if tr is None:
            return
        self._bounce[bk] = self._bounce.get(bk, 0) + 1
        if self._bounce[bk] < self.cfg.debounce_ticks:
            return
        if q.delayed:
            tr = replace(tr, reason=tr.reason + " (지연 시세)")
        self._on_trigger(key, cur, rules, tr)
        self._execute(key, tr.kind, q)

    def _server_paused(self, key: str, kind: str) -> bool:
        """앱에서 일시중지한 보호주문은 발동하지 않는다 → 로컬 감시가 대신 본다."""
        mine = [o for o in self._protects(key) if kind in o.kinds]
        return bool(mine) and all((o.server or {}).get("paused") for o in mine)

    # ================================================================ 수동 주문·취소 (service가 호출)
    def submit_manual(self, req: B.OrderRequest, client_id: str, *, h: Optional[dict],
                      meta: Optional[dict] = None) -> tuple[Optional[OrderRecord], str]:
        """같은 client_id를 다시 부르면 새 주문 없이 첫 주문 기록을 돌려준다.

        매도 가능 수량 부족으로 거절됐고 그 종목에 우리 보호주문이 있으면(증권사가 그 수량을 묶는 경우) 보호주문을 취소·확인한 뒤
        새 키로 **한 번만** 다시 낸다. 줄어든 수량의 보호주문은 부른 쪽이 sync_protection으로 다시 건다."""
        with self.action(f"{req.market}:{req.ticker}"):
            old = self.manual_order(client_id)
            if old is not None:
                return old, ""
            now, key = self.clock(), f"{req.market}:{req.ticker}"
            ses = mh.current_session(req.market, now) if req.when == B.WHEN_NOW else \
                (mh.current_session(req.market, now) if req.when == B.WHEN_CLOSE else None) or mh.next_session(req.market, now)
            if ses is None:
                return None, "정규장이 열려 있지 않습니다"

            def send(order_key: str):
                return self._submit(req, kind="manual", trigger_id=order_key, stamp="", session=ses.date.isoformat(),
                                    reason="", h=h, auto=False, meta=meta)
            if req.side != B.SIDE_SELL:
                return send(f"manual:{client_id}")
            why = G.g1_config(self.config_errors) or G.g2_kill(self.store.read_state()["kill"])
            if why:
                return None, why
            # 보내기 직전: 화면이 모르는 체결을 반영하고, 살아 있는 매도 + 이 주문 ≤ 보유가 되게 보호주문을 먼저 줄인다
            self.unsynced.discard(key)
            self._reconcile(key)
            if key in self.unsynced and any(o.holding_key == key for o in self.journal.open_orders()):
                return None, "걸려 있는 주문의 상태를 확인하지 못해 매도 주문을 내지 않았습니다 — 잠시 뒤 다시 시도하세요"
            cut: list[OrderRecord] = []
            try:
                _, why = self._make_room(key, req.qty, ask=True, cut=cut)
            except B.BrokerError as e:
                why = f"증권사 연결이 끊겼습니다({_err(e)})"
            if why:
                self._restore(key, cut)
                return None, f"매도 주문을 내지 않았습니다: {why}"
            o, why = send(f"manual:{client_id}")
            if o is not None and o.status == B.ST_REJECTED and o.reject_reason == B.REJ_QTY:
                guards = [x for x in self._protects(key) if x.status != B.ST_UNKNOWN]
                if guards and all([self._cancel(x, "engine") for x in guards]):
                    cut += [self.journal.orders()[x.key] for x in guards]
                    try:
                        live, have = self._live_sells(key, ask=True)
                    except B.BrokerError:
                        live, have = 1, 0       # 확인할 수 없으면 다시 내지 않는다
                    if live + req.qty <= have:
                        self._emit(f"ℹ️ {self._name(key, h)} 서버 보호주문이 수량을 묶고 있어 취소한 뒤 매도 주문을 다시 냅니다", key)
                        again, why = send(f"manual:{client_id}#2")
                        o = again if again is not None else o
            if o is None or o.status == B.ST_REJECTED:
                self._restore(key, cut)
            return o, why

    def manual_order(self, client_id: str) -> Optional[OrderRecord]:
        js = self.journal.orders()
        return js.get(f"manual:{client_id}#2") or js.get(f"manual:{client_id}")

    def cancel_by_user(self, order_key: str) -> tuple[bool, str]:
        with self.action():
            o = self.journal.orders().get(order_key)
            if o is None:
                return False, "주문을 찾을 수 없습니다"
            if not o.is_open:
                return False, f"이미 끝난 주문입니다({o.status})"
            if o.status == B.ST_UNKNOWN or not o.order_id:
                return False, "결과 불명 주문은 여기서 취소할 수 없습니다 — 증권사 앱에서 확인하세요"
            if self.broker is None:
                return False, "; ".join(self.config_errors)
            if not self._cancel(o, "user"):
                return False, "취소를 요청했지만 확인되지 않았습니다 — 잠시 후 다시 확인하세요"
            st = self.journal.orders()[order_key].status
            return st == B.ST_CANCELLED, "취소됨" if st == B.ST_CANCELLED else f"취소 전에 주문이 끝났습니다({st})"

    def maybe_ours(self, key: str) -> bool:
        """증권사에 우리가 모르는 매도·조건주문이 살아 있는가 — 결과 불명 주문이 실제로는 접수됐을 수 있다. 확인 못 하면 True."""
        known = self.journal.known_ids()
        try:
            alive = [s for s in self.broker.list_open_orders() + self.broker.list_protects()
                     if f"{s.market}:{s.ticker}" == key and s.side == B.SIDE_SELL and s.order_id not in known]
        except B.BrokerError:
            return True
        return any(s.submitted_at is None or any(abs((s.submitted_at - datetime.fromisoformat(o.intent_at)).total_seconds()) < 900
                                                 for o in self.unknown_orders(key)) for s in alive)

    def unknown_orders(self, key: str) -> list[OrderRecord]:
        return [o for o in self.journal.open_orders() if o.holding_key == key and o.status == B.ST_UNKNOWN]

    def abandon(self, o: OrderRecord) -> None:
        """사용자가 증권사 앱에서 확인했다고 밝힌 결과 불명 주문을 종결한다."""
        self.journal.append("state", o.key, status=ST_ABANDONED, message="사용자 확인 후 종결")


@contextlib.contextmanager
def _keep_awake():
    """감시 중 Windows 절전 방지(화면은 꺼져도 된다). 다른 OS에서는 아무 일도 하지 않는다."""
    k32 = None
    if os.name == "nt":
        with contextlib.suppress(Exception):
            import ctypes

            k32 = ctypes.windll.kernel32
            k32.SetThreadExecutionState(0x80000001)     # ES_CONTINUOUS | ES_SYSTEM_REQUIRED
    try:
        yield
    finally:
        if k32 is not None:
            with contextlib.suppress(Exception):
                k32.SetThreadExecutionState(0x80000000)
