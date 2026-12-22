"""test_trading_chaos.py 전용 도구: 합성 시세(Tape), 토스처럼 동작하는 가짜 증권사(TossSim), 무작위 시나리오(Scenario·Arena),
죽음·디스크 오류·끼어들기 주입(Hooks), 메모리 파일(memory_files), 줄이기(shrink).

원칙: 옳고 그름은 **엔진 밖에서 따로** 계산한다. 증권사의 실제 잔고·주문과 시세 테이프가 정답이고, 엔진이 적은 상태는 검사 대상이다.
합성 데이터만 쓴다. 네트워크·실제 시계는 쓰지 않는다."""
from __future__ import annotations

import bisect
import contextlib
import json
import os
import random
import tempfile
from collections import Counter, namedtuple
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

from _trading_helpers import KEYS, ROOT, B, Clock, World  # noqa: F401  (src 경로 설정 포함)
from screener.broker import paper as PB
from screener.trading import engine as EN
from screener.trading import journal as JR
from screener.trading import market_hours as mh
from screener.trading import service as S
from screener.trading import store as ST
from screener.trading import ticks
from screener.trading.bars import BarSource, build_series
from screener.trading.config import load_config
from screener.trading.store import holding_key, read_json, shares_of

UTC = timezone.utc
Tick = namedtuple("Tick", "ts key ses px")
CAPS = PB._TOSS_CAPS        # 어댑터(toss.py)와 따로 두는 사본 — 가짜 증권사는 이 표대로만 받는다


# ================================================================ 파일 층
def fast_io() -> None:
    """시험에서만: fsync를 생략한다(정전 내구성은 여기서 보지 않는다)."""
    os.fsync = lambda fd: None


@contextlib.contextmanager
def memory_files():
    """파일 대신 메모리에 쓴다(시나리오를 수천 번 돌리기 위해). 읽기·원자 쓰기·저널 한 줄의 의미는 그대로다.
    잠금은 한 스레드에서만 쓰므로 없앤다. 잠금은 실제 프로세스를 쓰는 시험이 본다."""
    fs: dict = {}
    mods = [m for m in (ST, JR, EN, S, PB) if hasattr(m, "file_lock")]
    names = [(ST, "_read_text"), (ST, "atomic_write_text"), (JR.Journal, "_append_unlocked"), (JR.Journal, "events"), (World, "write_book")]
    old = [(o, n, getattr(o, n)) for o, n in names + [(m, "file_lock") for m in mods]]

    @contextlib.contextmanager
    def no_lock(path, timeout=10.0):
        yield

    def append(jr, event, key, fields):
        rec = {"ts": jr.clock().isoformat(timespec="seconds"), "event": event, "key": key, **JR.redact(fields)}
        fs.setdefault(str(jr.path), []).append(json.loads(json.dumps(rec, ensure_ascii=False, default=str)))

    def events(jr):
        jr.bad_lines = 0
        return list(fs.get(str(jr.path), ()))
    ST._read_text = lambda path: fs.get(str(path))
    ST.atomic_write_text = lambda path, text: fs.__setitem__(str(path), text)
    JR.Journal._append_unlocked, JR.Journal.events = append, events
    World.write_book = lambda w, hs: ST.atomic_write_text(w.cfg.book_path, json.dumps(
        {"_note": "메모", "holdings": hs, "watch": [{"ticker": "NVO"}]}, ensure_ascii=False, indent=2) + "\n")
    for m in mods:
        m.file_lock = no_lock
    chmod = os.chmod            # 리눅스에서는 토큰 파일의 권한을 좁힌다 — 메모리 파일에는 디스크에 실체가 없다
    os.chmod = lambda path, *a, **k: None if str(path) in fs else chmod(path, *a, **k)
    try:
        yield fs
    finally:
        os.chmod = chmod
        for o, n, v in old:
            setattr(o, n, v)


# ================================================================ 죽음·디스크 오류·끼어들기
class Crash(BaseException):
    """프로세스가 그 자리에서 죽은 것을 흉내 낸다. 죽은 뒤에는 어떤 쓰기·호출도 되지 않는다(finally도 못 쓴다)."""


CALLS = ("place_order", "place_protect", "cancel_order", "get_order", "get_positions", "list_protects", "list_open_orders", "list_fills",
         "get_quote", "process", "on_quote")


class Hooks:
    """모든 파일 쓰기(장부·상태·원장·페이퍼)·저널 기록·증권사 호출의 **앞과 뒤**에 지점을 두고 센다.

    ``at``번째 지점에서 how="die": 죽는다 / "disk": 그 쓰기만 실패한다 / ``act``가 있으면: 다른 화면이 끼어든다.
    torn=True면 죽을 때 저널 줄이 반만 쓰인다(정전, 실제 파일에서만)."""

    def __init__(self, broker, at=None, how="die", act=None, torn=False):
        self.broker, self.at, self.how, self.act, self.torn = broker, at, how, act, torn
        self.n, self.dead, self.names = 0, False, []

    def point(self, name: str, write: bool = False) -> None:
        if self.dead:
            raise Crash(name)
        self.n += 1
        self.names.append(name)
        if self.n != self.at:
            return
        if self.act:
            self.act(name)
        elif self.how == "die":
            self.dead = True
            raise Crash(name)
        elif self.how == "disk" and write:
            raise ST.StoreError(f"파일을 쓸 수 없습니다(시험: {name})")

    def __enter__(self):
        self.old = [(ST, "atomic_write_text", ST.atomic_write_text), (JR.Journal, "_append_unlocked", JR.Journal._append_unlocked)]
        real_write, real_append, me = ST.atomic_write_text, JR.Journal._append_unlocked, self

        def write(path, text):
            me.point(f"쓰기 전 {Path(path).name}", True)
            real_write(path, text)
            me.point(f"쓴 뒤 {Path(path).name}")

        def append(jr, event, key, fields):
            try:
                me.point(f"저널 전 {event}", True)
            except Crash:
                if me.torn and jr.path.exists():
                    with open(jr.path, "ab") as f:
                        f.write(b'{"ts": "2026-12-22T12:00:00+00:00", "event": "' + event.encode() + b'", "ke')
                raise
            real_append(jr, event, key, fields)
            me.point(f"저널 뒤 {event}")
        ST.atomic_write_text, JR.Journal._append_unlocked = write, append
        self.calls = [n for n in CALLS if getattr(self.broker, n, None) is not None]
        for name in self.calls:
            def wrap(*a, _fn=getattr(self.broker, name), _name=name, **k):
                me.point(f"호출 전 {_name}")
                r = _fn(*a, **k)
                me.point(f"호출 뒤 {_name}")
                return r
            setattr(self.broker, name, wrap)
        return self

    def __exit__(self, *exc):
        for o, n, v in self.old:
            setattr(o, n, v)
        for name in self.calls:
            delattr(self.broker, name)


# ================================================================ 합성 시세
def _at(market: str, d: date, hh: int, mm: int = 0) -> datetime:
    return datetime.combine(d, time(hh, mm), mh.TZ[market]).astimezone(UTC)


class Tape:
    """종목별 하루 체결 흐름. 미국은 데이·프리·정규·애프터마켓, 국내는 정규장. 일봉은 정규장 체결로만 만든다.
    갭·급등락·튀는 체결·거래정지·분할·병합이 섞인다. 휴장·조기 폐장·서머타임은 달력(market_hours)을 따른다."""

    def __init__(self, rng: random.Random, keys: list[str], first: date, days: int, *, wild: float = 1.0, history: int = 40):
        self.ticks: list[Tick] = []
        self.rows: dict[str, list] = {k: [] for k in keys}              # (날짜, 시, 고, 저, 종, 단위)
        self.splits: dict[str, tuple[date, float, str]] = {}            # 종목 → (날짜, 1주가 몇 주로, 소스가 과거 봉을 다루는 방식)
        self.regular: dict[tuple[str, date], list[Tick]] = {}
        for k in keys:
            self._make(rng, k, first, days, wild, history)
        self.ticks.sort(key=lambda t: t.ts)
        self._ts = [t.ts for t in self.ticks]

    @staticmethod
    def _snap(m, x):
        return ticks.round_nearest(m, max(x, 0.02 if m == "US" else 20))

    def _make(self, rng, key, first, days, wild, history):
        m, p = key[:2], 45.0 if key[:2] == "US" else 70000.0
        d, hist = first - timedelta(days=1), []
        while len(hist) < history:
            if mh.is_trading_day(m, d):
                hist.insert(0, d)
            d -= timedelta(days=1)
        path = [1.0]
        for _ in hist[1:]:
            path.append(path[-1] * (1 + rng.gauss(0, 0.012)))
        for d, c in zip(hist, path):
            c *= p / path[-1]
            r = [self._snap(m, x) for x in (c * rng.uniform(0.992, 1.008), c * 1.012, c * 0.988, c)]
            self.rows[key].append((d, r[0], max(r), min(r), r[3], 1.0))
        halted, last = 0, p
        for i in range(days):
            d = first + timedelta(days=i)
            if not mh.is_trading_day(m, d):
                continue
            r = rng.random()
            if halted or r < 0.015 * wild:          # 거래정지: 체결은 없지만 당일 주문은 그날로 끝난다
                halted = halted - 1 if halted else rng.randint(0, 3)
                self.ticks.append(self._end_of_day(m, d, key))
                continue
            if r < 0.03 * wild and key not in self.splits and i > 2:
                f = rng.choice([2, 4, 5, 8, 10, 0.1, 0.2] if m == "US" else [5, 10, 0.1])
                self.splits[key] = (d, f, rng.choice(["rewrite", "adj", "raw"]))
                last /= f
                self.ticks.append(Tick(self.split_at(key), key, "split", f))
            gap = rng.gauss(0, 0.008 * wild)
            if rng.random() < 0.10 * wild:
                gap += rng.choice([-1, -1, 1]) * rng.uniform(0.04, 0.16)
            last = self._day(rng, key, m, d, last, gap, 0.012 * wild)

    def split_at(self, key) -> datetime | None:
        """새 단위로 거래가 시작되는 시각."""
        s = self.splits.get(key)
        return None if not s else _at("US", s[0] - timedelta(days=1), 20, 1) if key[:2] == "US" else _at("KR", s[0], 8)

    @staticmethod
    def _end_of_day(m, d, key) -> Tick:
        return Tick(_at(m, d, 20) if m == "US" else mh.close_time(m, d) + timedelta(minutes=5), key, "eod", 0.0)

    def _day(self, rng, key, m, d, prev, gap, sigma) -> float:
        ses, out = mh.session_for(m, d), []

        def px(x):
            return self._snap(m, min(max(x, prev * 0.701), prev * 1.299) if m == "KR" else x)     # 국내는 가격제한폭
        op = prev * (1 + gap)
        if m == "US":
            q = prev
            for hh, dd, s in ((21, -1, "day"), (5, 0, "pre"), (7, 0, "pre"), (9, 0, "pre")):
                q += (op - q) * rng.uniform(0.1, 0.7)
                spike = q * (1 + rng.choice([-1, 1]) * rng.uniform(0.02, 0.07)) if rng.random() < 0.04 else q
                out.append(Tick(_at(m, d + timedelta(days=dd), hh, rng.randint(1, 25)), key, s, px(spike)))
        n, span, q, reg = 6, ses.close - ses.open, op, []
        for i in range(n):
            reg.append(Tick(ses.open + span * i / n + timedelta(seconds=1 if i == 0 else rng.randint(5, 900)), key, "reg", px(q)))
            q *= 1 + rng.gauss(0, sigma)
        reg.append(Tick(ses.close - timedelta(seconds=1), key, "auc", px(q)))
        self.regular[(key, d)] = reg
        if m == "US":
            a = reg[-1].px
            for hh in (17, 19):
                a *= 1 + rng.gauss(0, sigma / 2)
                if _at(m, d, hh, 5) > ses.close:
                    out.append(Tick(_at(m, d, hh, 5), key, "after", px(a)))
        self.ticks += out + reg + [self._end_of_day(m, d, key)]
        ps, s = [t.px for t in reg], self.splits.get(key)
        self.rows[key].append((d, ps[0], max(ps), min(ps), ps[-1], s[1] if s else 1.0))
        return ps[-1]

    def between(self, a: datetime, b: datetime) -> list[Tick]:
        return self.ticks[bisect.bisect_right(self._ts, a):bisect.bisect_right(self._ts, b)]

    def bars(self, key: str, now: datetime) -> list[tuple]:
        """지금 시세 소스가 줄 일봉(장중이면 부분봉 포함). 분할 뒤에는 소스 방식대로 과거 봉이 다시 쓰인다."""
        s, out = self.splits.get(key), []
        fresh = s and any(t.ts <= now for t in self.regular.get((key, s[0]), ()))
        for d, o, h, lo, c, unit in self.rows.get(key, ()):
            reg = self.regular.get((key, d))
            if reg is not None:
                seen = [t.px for t in reg if t.ts <= now]
                if not seen:
                    break
                o, h, lo, c = seen[0], max(seen), min(seen), seen[-1]
            adj = c
            if fresh and unit == 1.0:
                if s[2] == "rewrite":
                    o, h, lo, c = (x / s[1] for x in (o, h, lo, c))
                    adj = c
                elif s[2] == "adj":
                    adj = c / s[1]
            out.append((d, o, h, lo, c, adj))
        return out


class TapeBars(BarSource):
    def __init__(self, tape: Tape):
        self.tape, self._memo = tape, {}

    def get(self, market, ticker, now):
        k = (f"{market}:{ticker}", now)
        if k not in self._memo:
            if len(self._memo) > 40:
                self._memo.clear()
            self._memo[k] = build_series(market, ticker, self.tape.bars(k[0], now), now)
        return self._memo[k]


class TapeQuotes:
    """페이퍼용 시세: 장중이면 마지막 체결, 아니면 마지막 완료 종가(실제 InfraQuotes와 같은 모양)."""

    def __init__(self, tape: Tape):
        self.tape = tape

    def get(self, market, ticker, now):
        key = f"{market}:{ticker}"
        if mh.is_open(market, now):
            seen = [t for t in self.tape.regular.get((key, mh.local_date(market, now)), ()) if t.ts <= now]
            return B.Quote(market, ticker, seen[-1].px, now, delayed=True) if seen else None
        rows = [r for r in self.tape.bars(key, now) if mh.is_completed(market, r[0], now)]
        return B.Quote(market, ticker, rows[-1][4], mh.close_time(market, rows[-1][0]), delayed=True) if rows else None


# ================================================================ 토스처럼 동작하는 증권사
class TossSim(B.Broker):
    """- 접수 응답은 언제나 ST_NEW. 체결은 그 뒤에(장중 시장가는 거의 동시에) 일어난다.
    - 조건주문은 스스로 발동해 자식 매도 주문을 만든다. 미국은 모든 시간대, 국내는 정규장만 감시한다. OCO는 한쪽이 발동하면 끝이다.
    - 지정가 하한 아래로 갭이 나면 자식 주문이 미체결로 남고, 그날이 끝나면 만료된다.
    - 보유(− 미체결 매도)를 넘는 매도는 거부한다. 발동했는데 수량이 모자라면 감시로 돌아가거나 거부로 끝난다(시드에 따라).
    - ``faults``에 넣어 둔 이상 동작을 한 번씩 쓴다: 응답 유실(접수됨/안 됨), 거절, 취소 실패·지연·유실, 조회 실패."""
    name, mode = "toss-sim", "live"

    def __init__(self, arena, rng: random.Random):
        self.a, self.clock, self.rng = arena, arena.clock, rng
        self.pos: dict[str, float] = {}
        self.avg: dict[str, float] = {}
        self.px: dict[str, float] = {}
        self.o: dict[str, dict] = {}
        self.last = arena.clock()
        self.faults: dict[str, list] = {}
        self.back_to_watch = rng.random() < 0.7
        self.loc_always = rng.random() < 0.5        # LOC를 정규장 전에도 받는가. 아니면 session 거절
        self.partial = rng.choice([0.0, 0.0, 0.3])
        self.stat = Counter()

    # ---- 시장 진행 ----
    def advance(self):
        now = self.clock()
        if now > self.last:
            todo, self.last = self.a.tape.between(self.last, now), now
            for t in todo:
                self._tick(t)

    def _tick(self, t: Tick):
        k, m = t.key, t.key[:2]
        mine = [o for o in self.o.values() if o["key"] == k]
        if t.ses == "split":
            self.pos[k], self.avg[k] = ST.norm_qty(self.pos.get(k, 0) * t.px), self.avg.get(k, 0) / t.px
            self.px[k] = self.px.get(k, 0) / t.px
            for o in mine:                          # 증권사가 옛 단위 주문을 걷어낸다
                if o["st"] in ("watch", "new"):
                    o["st"] = "cancelled"
            self.a.oob.add(k)
            return
        if t.ses == "eod":
            for o in mine:
                if o["st"] == "new" and o["at"] < t.ts:
                    o["st"], o["end"] = "expired", t.ts
            return
        self.px[k] = t.px
        for o in mine:
            if o["st"] != "watch" or (m == "KR" and t.ses not in ("reg", "auc")):
                continue
            r = o["req"]
            if mh.local_date(m, t.ts) > r.expires:
                o["st"] = "expired"
            elif r.stop_trigger is not None and t.px <= r.stop_trigger:
                self._fire(o, B.LEG_STOP, t)
            elif r.tp_trigger is not None and t.px >= r.tp_trigger:
                self._fire(o, B.LEG_TP, t)
        for o in mine:
            if o["st"] == "new" and o["at"] < t.ts:
                self._match(o, t)

    def _locked(self, k):
        return sum(o["qty"] - o["filled"] for o in self.o.values() if o["key"] == k and o["st"] == "new" and o["side"] == "sell")

    def new(self, **f):
        oid = ("c:" if f["cond"] else "o:") + str(len(self.o) + 1)
        self.o[oid] = {"oid": oid, "filled": 0, "avg": None, "st": "watch" if f["cond"] else "new", "leg": "", "child": "", "parent": "",
                       "end": None, "filled_at": None, "foreign": False, "at": self.clock(), **f}
        return self.o[oid]

    def _fire(self, o, leg, t):
        r = o["req"]
        self.stat["조건주문 발동"] += 1
        if o["qty"] > self.pos.get(o["key"], 0) - self._locked(o["key"]) + 1e-9:
            self.stat["발동했지만 수량 부족"] += 1
            if not self.back_to_watch:
                o["st"], o["leg"], o["end"] = "rejected", leg, t.ts
            return
        c = self.new(cond=False, key=o["key"], side="sell", qty=o["qty"], limit=r.stop_limit if leg == B.LEG_STOP else r.tp_limit,
                     when="now", parent=o["oid"], foreign=o["foreign"], req=r)
        c["at"] = t.ts
        o["leg"], o["child"], o["st"] = leg, c["oid"], "fired"
        self._match(c, t)

    def _match(self, o, t: Tick):
        if o["when"] == "close":
            if t.ses == "auc":
                if t.px >= o["limit"]:
                    self._fill(o, o["qty"] - o["filled"], t.px, t.ts)
                else:
                    o["st"], o["end"] = "expired", t.ts
            return
        if o["key"][:2] == "KR" and t.ses not in ("reg", "auc"):
            return
        if o["limit"] is None or (t.px >= o["limit"] if o["side"] == "sell" else t.px <= o["limit"]):
            left = o["qty"] - o["filled"]
            self._fill(o, self.rng.randint(1, left) if left > 1 and self.rng.random() < self.partial else left, t.px, t.ts)

    def _fill(self, o, q, px, ts):
        k = o["key"]
        o["avg"], o["filled_at"] = ((o["avg"] or 0) * o["filled"] + px * q) / (o["filled"] + q), ts
        o["filled"] += q
        if o["filled"] >= o["qty"]:
            o["st"], o["end"] = "filled", ts
        old, sign = self.pos.get(k, 0), -1 if o["side"] == "sell" else 1
        if sign > 0:
            self.avg[k] = (self.avg.get(k, 0) * old + px * q) / (old + q)
        self.pos[k] = ST.norm_qty(old + sign * q)
        assert self.pos[k] >= -1e-9, "가짜 증권사 버그: 없는 주식이 팔렸다"
        self.stat["체결"] += 1
        if o["foreign"]:
            self.a.oob.add(k)

    # ---- 밖에서 보는 진실 ----
    def engine_live(self, k) -> int:
        """우리가 낸 살아 있는 매도 수량의 합. OCO는 한 건, 발동한 조건주문은 자식의 남은 수량."""
        return sum(o["qty"] if o["st"] == "watch" else o["qty"] - o["filled"] for o in self.o.values()
                   if o["key"] == k and not o["foreign"] and o["side"] == "sell" and o["st"] in ("watch", "new"))

    def guards(self, k, kind=None) -> list[dict]:
        """살아 있는 우리 조건주문(감시 중이거나 자식이 살아 있는 것)."""
        return [o for o in self.o.values() if o["key"] == k and o["cond"] and not o["foreign"] and self._alive(o)
                and (kind is None or getattr(o["req"], f"{kind}_trigger") is not None)]

    def _alive(self, o):
        return o["st"] in ("watch", "new") or (o["st"] == "fired" and self.o[o["child"]]["st"] == "new")

    def app_cancel(self, oid):
        """사용자가 토스 앱에서 취소."""
        o = self.o[oid]
        o = self.o[o["child"]] if o["st"] == "fired" else o
        if o["st"] in ("watch", "new"):
            o["st"], o["end"] = "cancelled", self.clock()

    # ---- 포트 ----
    def _fault(self, name):
        q = self.faults.get(name)
        if q:
            self.a.noise = True
            return q.pop(0)
        return None

    def _ask(self, name):
        self.advance()
        if self._fault("net:" + name):
            raise B.BrokerError(f"{name} 조회 실패(시험)", retryable=True)

    def capabilities(self): return CAPS
    def ping(self): return True, "시험용"
    def get_cash(self): return {"KRW": 1e8, "USD": 1e6}

    def get_quote(self, m, t):
        self._ask("quote")
        if not self.px.get(f"{m}:{t}"):
            raise B.BrokerError("시세 없음")
        return B.Quote(m, t, self.px[f"{m}:{t}"], self.clock())

    def get_positions(self):
        self._ask("positions")
        return [B.BrokerPosition(*k.split(":"), q, self.avg.get(k, 10.0), max(0, q - self._locked(k)), k[3:]) for k, q in self.pos.items() if q > 0]

    def _rej(self, msg, reason=""):
        self.stat["거절"] += 1
        return B.OrderAck(B.ST_REJECTED, message=msg, code="sim", reason=reason)

    def place_order(self, req):
        self.advance()
        self.a.audit(req)
        mode = self._fault("place")
        if mode == "lost":
            return B.OrderAck(B.ST_UNKNOWN, message="응답 없음")
        ack = self._accept(req)
        if mode == "lost_accepted":
            raise B.BrokerError("응답 없음", unknown_outcome=True)
        return ack

    def _accept(self, req):
        now, k, m = self.clock(), f"{req.market}:{req.ticker}", req.market
        ses = mh.current_session(m, now)
        if self._fault("reject"):
            return self._rej("일시적인 거절")
        if req.when == B.WHEN_NOW and not ses:
            return self._rej("정규장이 아님", B.REJ_SESSION)
        if req.when == B.WHEN_CLOSE and (m == "KR" or (not ses and not self.loc_always)):
            return self._rej("LOC 접수 시간이 아님", B.REJ_SESSION)
        if req.when == B.WHEN_NEXT_OPEN:            # 토스의 당일 주문: 그 거래일의 데이마켓이 열린 뒤에만
            day = (now.astimezone(mh.TZ["US"]) + timedelta(hours=4)).date()
            if m == "KR" or req.order_type != B.TYPE_LIMIT or day != mh.next_session(m, now).date:
                return self._rej("이 시간에 받지 않는 주문", B.REJ_SESSION)
        if req.side == "sell" and req.qty > self.pos.get(k, 0) - self._locked(k):
            return self._rej("매도 가능 수량 부족")
        o = self.new(cond=False, key=k, side=req.side, qty=req.qty, limit=req.limit_price if req.order_type == B.TYPE_LIMIT else None, when=req.when, req=req)
        if ses and req.when == B.WHEN_NOW and k in self.px:
            self._match(o, Tick(now, k, "reg", self.px[k]))
        return B.OrderAck(B.ST_NEW, o["oid"])

    def place_protect(self, req):
        self.advance()
        req.validate()
        self.a.audit(req)
        mode, k = self._fault("protect"), f"{req.market}:{req.ticker}"
        p = self.px.get(k)
        if mode == "lost":
            raise B.BrokerError("응답 없음", unknown_outcome=True)
        if self._fault("reject") or not p:
            return self._rej("일시적인 거절")
        if (req.stop_trigger is not None and p <= req.stop_trigger) or (req.tp_trigger is not None and p >= req.tp_trigger):
            return self._rej("감시가를 이미 지났음", B.REJ_ALREADY_MET)
        if req.is_oco and any(o["st"] == "watch" and o["key"] == k and o["req"].is_oco for o in self.o.values()):
            return self._rej("OCO 중복", B.REJ_DUPLICATE)
        if req.qty > self.pos.get(k, 0):
            return self._rej("보유 수량 부족")
        o = self.new(cond=True, key=k, side="sell", qty=req.qty, limit=None, when="server", req=req)
        self.stat["조건주문 접수"] += 1
        if mode == "lost_accepted":
            raise B.BrokerError("응답 없음", unknown_outcome=True)
        return B.OrderAck(B.ST_NEW, o["oid"])

    def cancel_order(self, oid):
        self.advance()
        mode, o = self._fault("cancel"), self.o[oid]
        if mode == "fail":
            raise B.BrokerError("취소 요청 실패")
        c = self.o[o["child"]] if o["st"] == "fired" else o
        if c["st"] not in ("watch", "new"):
            return B.OrderAck({"filled": B.ST_FILLED, "cancelled": B.ST_CANCELLED, "expired": B.ST_EXPIRED, "rejected": B.ST_REJECTED}[c["st"]], oid, "이미 끝남")
        if mode == "stuck":
            return B.OrderAck(B.ST_NEW, oid, "취소 처리 중")
        c["st"], c["end"] = "cancelled", self.clock()
        if mode == "lost":
            raise B.BrokerError("응답 없음", unknown_outcome=True)
        return B.OrderAck(B.ST_CANCELLED, oid)

    def _state(self, o) -> B.OrderState:
        r, src = o["req"], self.o[o["child"]] if o["st"] == "fired" else o
        st = {"watch": B.ST_NEW, "new": B.ST_PARTIAL if src["filled"] else B.ST_NEW, "filled": B.ST_FILLED, "cancelled": B.ST_CANCELLED,
              "expired": B.ST_EXPIRED, "rejected": B.ST_REJECTED}[src["st"]]
        return B.OrderState(o["oid"], o["key"][:2], o["key"][3:], o["side"], o["qty"], src["filled"], src["avg"], st,
                            B.TYPE_PROTECT if o["cond"] else B.TYPE_MARKET if o["limit"] is None else B.TYPE_LIMIT, o["limit"], o["at"],
                            src["filled_at"] or src["end"], leg=o["leg"], child_order_id=o["child"],
                            stop_trigger=getattr(r, "stop_trigger", None), tp_trigger=getattr(r, "tp_trigger", None))

    def get_order(self, oid):
        self._ask("order")
        return self._state(self.o[oid]) if oid in self.o else None

    def list_open_orders(self):
        self._ask("open")
        return [self._state(o) for o in self.o.values() if o["st"] == "new"]

    def list_protects(self):
        self._ask("protects")
        return [self._state(o) for o in self.o.values() if o["cond"] and self._alive(o)]

    def list_fills(self, since):
        self._ask("fills")
        return [B.Fill(o["oid"], o["key"][:2], o["key"][3:], o["side"], o["filled"], o["avg"], o["filled_at"], mh.local_date(o["key"][:2], o["filled_at"]))
                for o in self.o.values() if not o["cond"] and o["filled"] and mh.local_date(o["key"][:2], o["filled_at"]) >= since]


class PaperTap(PB.PaperBroker):
    """감사 갈고리만 단 페이퍼 브로커."""
    arena = None

    def place_order(self, req):
        self.arena.audit(req)
        return super().place_order(req)

    def place_protect(self, req):
        self.arena.audit(req)
        return super().place_protect(req)

    def _live(self, k):
        return [o for o in self._load()["orders"].values() if o["status"] in B.WORKING and f"{o['market']}:{o['ticker']}" == k and o["side"] == "sell"]

    def engine_live(self, k): return sum(o["qty"] for o in self._live(k))

    def guards(self, k, kind=None):
        return [o for o in self._live(k) if o["order_type"] == B.TYPE_PROTECT and (kind is None or o[f"{kind}_trigger"] is not None)]


# ================================================================ 시나리오
WINDOWS = [date(2026, 10, 26), date(2026, 11, 16), date(2026, 11, 23), date(2026, 12, 17), date(2026, 12, 28), date(2027, 3, 8),
           date(2026, 9, 18), date(2027, 2, 3), date(2026, 6, 29), date(2026, 8, 10)]     # 서머타임 전환 2번, 수능일, 조기 폐장, 연말연시, 추석, 설, 7/3 휴장
WEIGHTS = {"bracket": 8, "disarm": 2, "arm": 2, "kill_on": 1, "kill_off": 2, "sell": 3, "buy": 1, "cancel": 1, "app_cancel": 2, "app_sell": 1, "app_buy": 1,
           "app_guard": 1, "sync": 2, "edit": 2, "fault": 4, "daily": 3, "save_shares": 1, "unguard": 0.5}
FAULTS = [("place", "lost"), ("place", "lost_accepted"), ("protect", "lost"), ("protect", "lost_accepted"), ("reject", 1), ("reject", 1), ("cancel", "fail"),
          ("cancel", "stuck"), ("cancel", "lost"), ("net:positions", 1), ("net:order", 1), ("net:protects", 1), ("net:quote", 1), ("net:open", 1)]
KILLABLE = ("daily", "watch", "bracket", "arm", "disarm", "sync", "sell", "buy", "cancel", "unguard")


class Scenario:
    """시드 하나 = 종목·시세·단계 목록. 단계는 가격을 비율로 적어 두어, 일부를 지워도 뜻이 남는다(줄이기용).

    ``die``: 단계마다 이 확률로 죽음·디스크 오류를 끼워 넣는다."""

    def __init__(self, seed: int, mode: str = "live", days: int = 14, die: float = 0.0, start: date | None = None, keys: list | None = None):
        rng = random.Random(seed)
        self.seed, self.mode, self.days = seed, mode, days
        self.start = start or rng.choice(WINDOWS) + timedelta(days=rng.randint(0, 4))
        self.keys = keys or ["US:AAA"] + (["KR:000010"] if rng.random() < 0.6 else []) + (["US:BBB"] if rng.random() < 0.4 else [])
        self.wild = rng.choice([1.0, 1.0, 1.6, 2.4])
        self.steps = self._steps(rng, die)

    def _steps(self, rng, die) -> list[dict]:
        out = [{"at": (0, 18 * 60 + i), "do": "bracket", "key": k, **self._bracket(rng)} for i, k in enumerate(self.keys)]
        on = rng.choice([0.9, 0.9, 0.75, 0.4])      # 21시에 PC가 켜져 있을 확률(낮으면 며칠 밀린 캐치업)
        for i in range(self.days):
            day = [(21 * 60, {"do": "daily"})] if rng.random() < on else []
            for lo, hi, p in ((9 * 60 + 5, 15 * 60 + 25, 0.35), (15 * 60 + 40, 20 * 60 + 50, 0.3), (21 * 60 + 3, 22 * 60, 0.3), (24 * 60 - 25, 29 * 60, 0.4)):
                while rng.random() < p:
                    day.append((rng.randint(lo, hi), self._act(rng)))
                    p *= 0.5
            if rng.random() < 0.18:
                day.append((rng.choice([rng.randint(24 * 60 - 20, 29 * 60), rng.randint(9 * 60, 15 * 60)]), {"do": "watch", "n": rng.randint(2, 6)}))
            out += [{"at": (i, t), **s} for t, s in sorted(day, key=lambda x: x[0])]
        for s in out[len(self.keys):]:
            if s["do"] in KILLABLE and rng.random() < die:
                s["die"], s["how"] = rng.choice([rng.randint(1, 25), rng.randint(1, 90)]), rng.choice(["die", "die", "disk"])
        return out

    def _act(self, rng) -> dict:
        do = rng.choices(list(WEIGHTS), list(WEIGHTS.values()))[0]
        s = {"do": do, "key": rng.choice(self.keys), "r": rng.random()}
        if do == "bracket":
            s.update(self._bracket(rng))
        elif do == "fault":
            s["what"] = rng.choice(FAULTS)
        elif do in ("sell", "buy"):
            s.update(frac=rng.choice([0.25, 0.5, 1.0]), otype=rng.choice(["market", "limit"]), off=rng.uniform(-0.02, 0.05))
        elif do == "edit":
            s["what"] = rng.choice(["stop", "stop", "stop_basis", "stop_mode", "tp_shares", "take_profit", "memo"])
        return s

    @staticmethod
    def _bracket(rng) -> dict:
        return {"stop_pct": rng.choice([-0.015, -0.03, -0.05, -0.08, 0.01]), "tp_pct": rng.choice([None, 0.02, 0.04, 0.08, -0.01]),
                "stop_basis": rng.choice(["touch", "touch", "close"]), "tp_basis": rng.choice(["touch", "touch", "touch", "close"]),
                "stop_mode": rng.choice(["auto", "auto", "auto", "alert"]), "tp_mode": rng.choice(["auto", "auto", "alert"]),
                "tp_frac": rng.choice([None, None, 0.25, 0.5]), "trail": rng.choice([None, None, None, 1.0, 2.5]), "now": rng.random() < 0.7}

    def when(self, at) -> datetime:
        return datetime.combine(self.start + timedelta(days=at[0]), time(0), mh.TZ["KR"]).astimezone(UTC) + timedelta(minutes=at[1])


def norm_mode(v) -> str:
    return "auto" if v == "auto" else "alert"


def norm_basis(v, kind) -> str:
    return v if v in ("close", "touch") else "close" if kind == "stop" else "touch"


LEVEL = {"stop": "stop", "tp": "take_profit"}


class Arena:
    """한 시나리오의 무대. 단계마다 불변식을 검사해 ``bad``에 (코드, 설명, 단계 번호, 단계 이름, 시각)을 쌓는다.

    코드가 "I8b-장부수정"처럼 꼬리가 붙은 것은 원인이 갈린 것이다(이미 아는 결함을 따로 세기 위해)."""

    def __init__(self, sc: Scenario):
        self.sc, self.tmp = sc, tempfile.TemporaryDirectory(prefix="chaos-")
        self.dir, self.clock = Path(self.tmp.name), Clock(sc.when((0, 17 * 60)))
        self.cfg = load_config({"TRADING_DATA_DIR": str(self.dir), "TRADING_MODE": sc.mode, "TRADING_LIVE_ACK": "REAL-MONEY",
                                "TRADING_CANCEL_WAIT_SEC": "2", **KEYS}, ROOT)
        assert self.cfg.ok, self.cfg.errors
        self.tape = Tape(random.Random(sc.seed * 7919 + 1), sc.keys, sc.start, sc.days + 3, wild=sc.wild)
        self.bars, self.store = TapeBars(self.tape), ST.Store(self.cfg)
        self.bad: list[tuple] = []
        self.count, self.msgs, self.sent = Counter(), [], set()
        self.oob: set[str] = set()          # 엔진 밖에서 수량이 바뀐 종목(동기화 전)
        self.half: set[str] = set()         # 주문 조회가 실패한 채 동기화한 종목
        self.bought: set[str] = set()       # 새로 산 적이 있는 종목(다 판 뒤 다시 생긴 항목에는 우리가 넣은 필드가 없다)
        self.halted: set[str] = set()       # "자동 매도를 멈췄습니다"라고 이미 알린 종목
        self.noise, self.i, self.name, self.t0 = False, -1, "", self.clock.now
        self.memo: dict = {}                # (종목, 규칙) → 지난 단계 끝에 살아 있던 서버 보호 수량
        self.said: list[str] = []           # 그 뒤로 나온 알림
        qty = {"US:AAA": 40, "US:BBB": 12.5, "KR:000010": 120}
        self.shares, self.order = {k: qty[k] for k in sc.keys}, list(sc.keys)
        hs = [{"ticker": k[3:], "zz_메모": {"b": 1, "a": [j]}, "market": k[:2], "name": f"종목{j}", "shares": qty[k], "cost": 40.0 if k[:2] == "US" else 60000,
               "stop": None, "stop_basis": "close", "모르는필드": None} for j, k in enumerate(sc.keys)]
        self.model = {k: {f: h[f] for f in ("zz_메모", "모르는필드", "name")} for k, h in zip(sc.keys, hs)}
        ST.atomic_write_text(self.cfg.book_path, json.dumps({"_note": "메모", "usdkrw": 1460, "holdings": hs, "watch": [{"ticker": "NVO"}], "뒤": 1},
                                                            ensure_ascii=False, indent=2) + "\n")
        if sc.mode == "live":
            self.broker = TossSim(self, random.Random(sc.seed * 31 + 7))
            self.broker.pos, self.broker.avg = dict(self.shares), {k: 40.0 for k in sc.keys}
            self.broker.px = {k: self.ref(k) for k in sc.keys}
            with self.store.edit_state() as st:
                st["kill"] = {"on": False, "reason": "", "at": None}
        else:
            self.broker = PaperTap(self.cfg.paper_broker_path, TapeQuotes(self.tape), self.clock, lambda: self.store.read_book().holdings,
                                   {"KRW": 1e8, "USD": 1e6}, profile="toss")
            self.broker.arena = self

    @property
    def live(self) -> bool:
        return self.sc.mode == "live"

    @contextlib.contextmanager
    def wired(self):
        S.deps.reset()
        S.deps.config, S.deps.broker, S.deps.bars = (lambda: self.cfg), (lambda cfg: self.broker), self.bars
        S.deps.clock, S.deps.sleep = self.clock, self.clock.sleep
        try:
            yield self
        finally:
            S.deps.reset()

    def flag(self, code: str, why: str) -> None:
        self.bad.append((code, why, self.i, self.name, self.clock().isoformat(timespec="minutes")))

    # ---- 읽기 ----
    def orders(self): return JR.Journal(self.cfg.journal_path, self.clock).orders()
    def ref(self, k) -> float: return self.tape.bars(k, self.clock())[-1][4]
    def cover(self, k, kind) -> int: return sum(o["qty"] for o in self.broker.guards(k, kind))

    def held(self, k) -> float:
        return self.broker.pos.get(k, 0) if self.live else (self.broker._load()["positions"].get(k) or {"qty": 0})["qty"]

    # ---- 주문이 나가는 순간의 감사(I1~I6, I10) ----
    def audit(self, req):
        st, k = self.store.read_state(), f"{req.market}:{req.ticker}"
        self.count["주문 감사"] += 1
        if st["kill"].get("on") is not False:
            self.flag("I4", f"{k} 킬 스위치가 켜진 채 주문이 나감: {req.order_type} {req.qty}주")
        if req.client_key in self.sent:
            self.flag("I5", f"같은 멱등 키로 두 번 전송: {req.client_key}")
        self.sent.add(req.client_key)
        if req.client_key.startswith("manual:"):
            return
        if req.side != B.SIDE_SELL:
            self.flag("I2", f"자동 주문이 매도가 아님: {req}")
        js = [o for o in self.orders().values() if o.holding_key == k]
        for o in js:
            if o.status == B.ST_UNKNOWN and o.side == B.SIDE_SELL and o.key != req.client_key:
                self.flag("I6", f"{k} 결과 불명 매도 주문({o.key})이 있는데 자동 주문이 나감")
        h, guard = self.store.read_book().find(k), req.order_type == B.TYPE_PROTECT
        kinds = [x for x in LEVEL if getattr(req, f"{x}_trigger") is not None] if guard else [req.client_key.split(":")[3]]
        for x in kinds:
            rule, lv = st["rules"].get(k, {}).get(x, {}), (h or {}).get(LEVEL[x])
            if h is None or norm_mode(h.get(f"{x}_mode")) != "auto" or not rule.get("armed_at") or lv is None \
                    or abs(float(rule.get("level") or 0) - float(lv)) > 1e-9:
                self.flag("I3", f"{k} {x} 승인되지 않았거나 승인가≠장부가인데 주문이 나감(장부 {lv}, 승인 {rule.get('level')}, {rule.get('armed_at')})")
                continue
            at, cut = datetime.fromisoformat(rule["armed_at"]), self.tape.split_at(k)
            if cut and not self.live:       # 페이퍼는 증권사 잔고가 없어 시세 소스가 새 단위를 보여 주기 전에는 알 수 없다
                cut = self.tape.regular[(k, self.tape.splits[k][0])][0].ts
            if cut and at < cut <= self.clock():
                raw = not self.live and self.tape.splits[k][2] == "raw"     # 소스가 분할을 반영하지 않았고 대조할 증권사 잔고도 없다
                self.flag("I10-분할" + ("-페이퍼" if raw else ""), f"{k} {x} 분할({self.tape.splits[k][1]}) 전 단위로 승인한 규칙이 주문을 냄")
            if not guard:
                self._audit_bar(k, x, rule, at)
        self.count["I1 검사"] += 1
        live, pos = self.broker.engine_live(k), self.held(k)
        if live + req.qty > pos + 1e-9:
            tail = "-종결재승인" if any(o.status == "abandoned" for o in js) else "" if self.live else "-페이퍼"
            self.flag("I1" + tail, f"{k} 살아 있는 매도 {live}주 + 새 주문 {req.qty}주 > 보유 {pos}주 ({'보호' if guard else kinds[0]})")

    def _audit_bar(self, k, x, rule, at):
        p, now, m = rule.get("pending") or {}, self.clock(), k[:2]
        if not p.get("bar_date"):
            return
        d = date.fromisoformat(p["bar_date"])
        end, ses = mh.close_time(m, d), mh.session_for(m, d)
        self.count["I10 검사"] += 1
        row = next((r for r in self.tape.bars(k, now) if r[0] == d), None)
        if row is None or end > now:
            self.flag("I10", f"{k} {x} 없거나 끝나지 않은 봉({d})으로 발동")
            return
        if end <= at and rule.get("ack_bar") != p["bar_date"]:
            self.flag("I10", f"{k} {x} 승인({at}) 전에 끝난 봉({d})으로 발동")
        touch = "장중" in p.get("reason", "") and not (ses and ses.open < at < ses.close)      # 장중에 승인했으면 그날은 종가만
        px = (row[3] if x == "stop" else row[2]) if touch else row[4]
        if (px > p["level"] + 1e-9) if x == "stop" else (px < p["level"] - 1e-9):
            self.flag("I10", f"{k} {x} 조건을 채우지 않은 봉({d}, 값 {px}, 기준 {p['level']})으로 발동")

    # ---- 단계 실행 ----
    def step(self, i: int, s: dict):
        self.i, self.noise, self.name = i, False, s["do"]
        self.clock.now = max(self.clock.now, self.sc.when(s["at"]))
        if self.live:
            self.broker.advance()
        self.t0 = self.clock.now
        before = {"rules": self.store.read_state()["rules"], "book": {holding_key(h): dict(h) for h in self.store.read_book().holdings}, "msgs": len(self.msgs)}
        self.count["단계"] += 1
        act = getattr(self, "do_" + s["do"])
        if s.get("die"):
            with contextlib.suppress(Crash), Hooks(self.broker, s["die"], s["how"]) as hk:
                act(s)
            self.count["죽음·디스크 오류"] += hk.n >= s["die"]
            self._hear(self.msgs[before["msgs"]:] + self.store.read_state()["outbox"])
            if s["do"] == "sync":
                self._synced()
            self._book_intact()
            return None
        r = act(s)
        self._after(s, before, r)
        if s["do"] != "watch":
            self.memo, self.said = {(k, x): n for k in self.sc.keys for x in LEVEL if (n := self.cover(k, x))}, []
        return r

    def note(self, t):
        self.msgs.append(t)
        return True

    def do_daily(self, s):
        self.count["일일 점검"] += 1
        return S.run_daily(notifier=self.note)

    def do_watch(self, s):
        self.count["감시"] += 1
        return S.run_watch(interval=300, notifier=self.note, max_ticks=s["n"])

    def do_bracket(self, s):
        k, h = s["key"], self.store.read_book().find(s["key"])
        if h is None:
            return None
        p, sh, hidden = self.ref(k), shares_of(h), self._hidden_tp(k)
        n = None if s["tp_frac"] is None or sh < 1 else max(1, int(sh * s["tp_frac"]))
        r = S.save_bracket(k, stop=round(p * (1 + s["stop_pct"]), 2), stop_basis=s["stop_basis"], stop_mode=s["stop_mode"],
                           take_profit=None if s["tp_pct"] is None else round(p * (1 + s["tp_pct"]), 2), tp_basis=s["tp_basis"],
                           tp_mode="alert" if s["tp_pct"] is None else s["tp_mode"], tp_shares=n, trail_atr_mult=s["trail"],
                           confirm_immediate=s["now"], confirm_live=True)
        if r["ok"] and hidden and n and "tp" in r["armed"] and (live := self.cover(k, "tp")) and live + hidden > n:
            self.flag("T1", f"{k} 서버에서 이미 익절 {hidden}주가 팔렸는데 저장하면서 {live}주를 다시 검(익절 수량 {n}주)")
        return r

    def _hidden_tp(self, k) -> int:
        """증권사에서는 체결됐지만 엔진 저널은 아직 모르는 익절 수량."""
        if not self.live:
            return 0
        js = {o.order_id: o.filled_qty for o in self.orders().values()}
        return sum(self.broker.o[o["child"]]["filled"] - js.get(o["oid"], 0) for o in self.broker.o.values()
                   if o["key"] == k and o["st"] == "fired" and not o["foreign"] and o["leg"] == "tp")

    def do_arm(self, s):
        return S.arm_rule(s["key"], "stop" if s["r"] < 0.7 else "tp", confirm_live=True, confirm_immediate=s["r"] < 0.5)

    def do_disarm(self, s):
        k, kinds = s["key"], ("stop", "tp") if s["r"] < 0.5 else ("stop",) if s["r"] < 0.8 else ("tp",)
        r = S.disarm_rule(k, None if len(kinds) == 2 else kinds[0])
        if r["ok"] and not self.noise:              # 끈 규칙의 주문이 살아 있으면 그 사실이 응답·알림에 보여야 한다
            self.count["해제 검사"] += 1
            left, said = [x for x in kinds if self.cover(k, x)], " ".join(r["events"]) + r["protection"]["detail"]
            if left and not any(w in said for w in ("취소가 확인", "앱에서 취소", "그대로", "남아")):
                self.flag("I3-해제잔존", f"{k} {left} 자동 매도를 껐는데 서버 보호주문이 살아 있음(응답: {r['protection']['status']} · {r['protection']['detail']})")
        return r

    def do_kill_on(self, s): return S.set_kill(True, "시험")
    def do_kill_off(self, s): return S.set_kill(False)
    def do_unguard(self, s): return S.cancel_protection(s["key"])

    def do_sell(self, s):
        k, h, m = s["key"], self.store.read_book().find(s["key"]), s["key"][:2]
        if h is None or shares_of(h) < 1:
            return None
        now = mh.is_open(m, self.clock())
        r = S.submit_order({"market": m, "ticker": k[3:], "side": "sell", "qty": max(1, int(shares_of(h) * s["frac"])), "order_type": s["otype"] if now else "limit",
                            "when": "now" if now else "next_open", "limit_price": ticks.round_nearest(m, self.ref(k) * (1 + s["off"]))}, confirm=True, client_id=f"s{self.i}")
        if self.live and r["ok"] and not self.noise and k not in self.oob and self.broker.engine_live(k) > self.held(k):
            self.flag("I1-수동매도", f"{k} 수동 매도 뒤 살아 있는 매도 {self.broker.engine_live(k)}주 > 보유 {self.held(k)}주(응답: {r['protection']['detail']})")
        return r

    def do_buy(self, s):
        k, m = s["key"], s["key"][:2]
        now = mh.is_open(m, self.clock())
        self.bought.add(k)
        return S.submit_order({"market": m, "ticker": k[3:], "side": "buy", "qty": 1 + int(9 * s["r"]), "order_type": s["otype"] if now else "limit",
                               "when": "now" if now else "next_open", "limit_price": ticks.round_nearest(m, self.ref(k) * (1 + s["off"]))}, confirm=True, client_id=f"b{self.i}")

    def do_cancel(self, s):
        live = S.orders(open_only=True)
        return S.cancel_order(live[int(s["r"] * len(live))]["key"]) if live else None

    def do_app_cancel(self, s):
        ids = [o["oid"] for o in self.broker.o.values() if o["key"] == s["key"] and not o["foreign"] and not o["parent"] and self.broker._alive(o)] if self.live else []
        if ids:
            self.broker.app_cancel(ids[int(s["r"] * len(ids))])

    def do_app_sell(self, s):
        b, k = self.broker, s["key"]
        free = int(b.pos.get(k, 0) - b._locked(k)) if self.live else 0
        if free >= 1:
            b.pos[k] = ST.norm_qty(b.pos[k] - max(1, int(free * s["r"])))
            self.oob.add(k)

    def do_app_buy(self, s):
        if self.live:
            self.broker.pos[s["key"]] = ST.norm_qty(self.broker.pos.get(s["key"], 0) + 1 + int(10 * s["r"]))
            self.oob.add(s["key"])
            self.bought.add(s["key"])

    def do_app_guard(self, s):
        k = s["key"]
        if self.live and self.broker.pos.get(k, 0) >= 1:
            t = ticks.round_down(k[:2], self.broker.px[k] * 0.93)
            self.broker.new(cond=True, key=k, side="sell", qty=1, limit=None, when="server", foreign=True,
                            req=B.ProtectRequest(k[:2], k[3:], 1, self.sc.start + timedelta(days=100), t, t))
            self.oob.add(k)

    def do_sync(self, s):
        r = S.sync_apply()
        if self.noise:
            self.half |= set(self.sc.keys)
        self._synced()
        return r

    def _synced(self):
        """동기화로 맞춰진 종목은 '밖에서 바뀜'에서 뺀다."""
        if not self.live:
            return
        self.oob = {k for k in self.oob if ST.norm_qty(self.broker.pos.get(k, 0)) != shares_of(self.store.read_book().find(k))}
        self.oob |= {o["key"] for o in self.broker.o.values() if o["foreign"] and o["st"] == "watch"}

    def do_edit(self, s):
        """사용자가 메모장으로 장부를 고친다."""
        k, w, r = s["key"], s["what"], s["r"]
        with self.store.edit_book() as b:
            h = b.find(k)
            if h is None:
                return
            if w in ("stop", "take_profit"):
                if h.get(w) is not None:
                    h[w] = round(float(h[w]) * (0.985 if r < 0.5 else 1.004), 2)
            elif w == "memo":
                h["zz_메모"] = {"b": r}
                if k not in self.model:         # 다시 산 항목은 맨 뒤, 증권사에서 되가져온 항목은 원래 자리
                    self.model[k] = {"모르는필드": h.get("모르는필드", "없음"), "name": h.get("name")}
                    self.order = [x for x in (holding_key(y) for y in b.holdings) if x in self.model]
                self.model[k]["zz_메모"] = {"b": r}
            else:
                h[w] = {"stop_basis": ("tuoch", "close"), "stop_mode": ("Auto", "alert"), "tp_shares": (None, 1)}[w][r >= 0.5]

    def do_save_shares(self, s):
        k, h = s["key"], self.store.read_book().find(s["key"])
        if h is None or self.live:
            return None                             # 실전에서 수량은 동기화가 맡는다
        n = max(1, int(shares_of(h) * (0.5 + s["r"])))
        r = S.save_holding({"market": k[:2], "ticker": k[3:], "shares": n}, create=False)
        if r["ok"]:
            self.shares[k] = n
        return r

    def do_fault(self, s):
        if self.live:
            self.broker.faults.setdefault(s["what"][0], []).append(s["what"][1])

    # ---- 단계 뒤 검사 ----
    def _after(self, s, before, r):
        ran = s["do"] in ("daily", "watch")
        evs = [e["text"] for e in (r or {}).get("events", [])] if ran else []
        self._hear(evs + self.msgs[before["msgs"]:] + self.store.read_state()["outbox"])
        if ran and r["errors"] and not self.noise and not r.get("skipped"):
            self.flag("E1", f"장애를 넣지 않았는데 오류: {r['errors']}")
        self._book_intact()
        if s["do"] == "daily" and r["ok"]:
            if not self.noise:
                self._quantities()
                self._not_silent(before)
            self._guards(not self.noise)

    def _hear(self, texts):
        self.said += texts
        self.halted |= {k for k in self.sc.keys if self._named(k, [t for t in "\n".join(texts).split("\n") if "멈췄습니다" in t])}

    def _named(self, k, texts=None) -> bool:
        return any(k[3:] in t or self.model.get(k, {}).get("name", "\0") in t for t in (self.said if texts is None else texts))

    def _book_intact(self):
        """I9(모르는 필드·순서·다른 항목 보존), I7(페이퍼는 수량·평단·원장을 바꾸지 않는다)."""
        self.count["I9 검사"] += 1
        d = json.loads(ST._read_text(self.cfg.book_path))
        if list(d)[:5] != ["_note", "usdkrw", "holdings", "watch", "뒤"] or d["watch"] != [{"ticker": "NVO"}]:
            self.flag("I9", f"장부 최상위 필드·순서가 바뀜: {list(d)}")
        here = {holding_key(h): h for h in d["holdings"]}
        for k in [k for k in self.model if k not in here or (k in self.bought and "zz_메모" not in here[k])]:
            del self.model[k]                   # 다 팔렸다(그 뒤 다시 산 항목은 새 항목이다)
        order = [k for k in here if k in self.model]
        tail = "-동기화" if self.half else ""
        if order != [k for k in self.order if k in self.model]:
            self.flag("I9" + tail, f"종목 순서가 바뀜: {order}")
        for h in d["holdings"]:
            k = holding_key(h)
            m = self.model.get(k)
            if m and any(h.get(f, "없음") != m[f] for f in ("zz_메모", "모르는필드", "name")):
                self.flag("I9" + tail, f"{k} 모르는 필드가 바뀜")
            if m and not self.live and (h["shares"] != self.shares[k] or h["cost"] != (40.0 if k[:2] == "US" else 60000)):
                self.flag("I7", f"{k} 페이퍼가 실장부의 수량·평단을 바꿈: {h['shares']}주")
        if not self.live and ST._read_text(self.cfg.ledger_path) is not None:
            self.flag("I7", "페이퍼가 실현손익 원장을 만듦")

    def _quantities(self):
        """I7: 원장의 합 = 우리 주문의 체결, 장부 = 증권사 잔고(밖에서 바뀌었거나 결과 불명이 있는 종목은 뺀다)."""
        if not self.live:
            return
        self.count["I7 검사"] += 1
        js, led = self.orders().values(), Counter()
        kids = {o.child_order_id for o in js if o.child_order_id}
        for t in read_json(self.cfg.ledger_path, {"trades": []})["trades"]:
            led[f"{t['market']}:{t['ticker']}"] += t["qty"]
        for k in self.sc.keys:
            mine = [o for o in self.broker.o.values() if o["key"] == k and not o["cond"] and not o["foreign"]]
            ours = [o for o in js if o.holding_key == k]
            if any(o["filled_at"] and o["filled_at"] >= self.t0 for o in mine) or any(o.status in (B.ST_UNKNOWN, "abandoned") for o in ours):
                continue                            # 이 점검이 낸 주문의 체결은 다음 점검이 안다
            tail = "-자식채택" if any(not o.is_protect and o.order_id in kids for o in ours) else \
                "-앱체결채택" if any(self.broker.o.get(o.order_id, {}).get("foreign") for o in ours) else ""
            sold = sum(o["filled"] for o in mine if o["side"] == "sell")
            if led[k] != sold:
                self.flag("I7" + tail, f"{k} 원장 {led[k]}주 ≠ 우리 주문의 체결 {sold}주")
            have, real = shares_of(self.store.read_book().find(k)), ST.norm_qty(self.broker.pos.get(k, 0))
            if k not in self.oob and have != real:
                self.flag("I7" + (tail or ("-동기화" if k in self.half else "-반영중단" if self.count["죽음·디스크 오류"] else "")), f"{k} 장부 {have}주 ≠ 증권사 {real}주")

    def _not_silent(self, before):
        """I8: 점검 전에 승인돼 있던 규칙이 새 완료 봉에서 조건을 채웠으면 주문·발동 상태·알림 중 하나는 있어야 한다."""
        now, rules = self.clock(), self.store.read_state()["rules"]
        for k, h0 in before["book"].items():
            done = [r[0] for r in self.tape.bars(k, now) if mh.is_completed(k[:2], r[0], now)]
            if mh.sessions_behind(k[:2], done[-1], mh.last_completed_session(k[:2], now).date) > self.cfg.stale_biz_days:
                continue                            # 거래정지: 판정 불가를 알리고 재개된 뒤 밀린 봉부터 본다(§3.2)
            for x in LEVEL:
                rule, lv, basis = before["rules"].get(k, {}).get(x, {}), h0.get(LEVEL[x]), norm_basis(h0.get(f"{x}_basis"), x)
                if lv is None or norm_mode(h0.get(f"{x}_mode")) != "auto" or not rule.get("armed_at") or rule.get("status") not in ("armed", "resting") \
                        or rule.get("level") != float(lv) or rule.get("basis", basis) != basis \
                        or h0.get(f"{x}_basis") not in (None, "close", "touch") or (x == "tp" and rule.get("qty") != h0.get("tp_shares")) or k in self.tape.splits or shares_of(h0) < 1 or (x == "tp" and basis == "touch"):
                    continue
                at, hit = datetime.fromisoformat(rule["armed_at"]), None
                for row in self.tape.bars(k, now):
                    if row[0].isoformat() <= (rule.get("last_bar") or "") or not mh.is_completed(k[:2], row[0], now) or mh.close_time(k[:2], row[0]) <= at:
                        continue
                    ses = mh.session_for(k[:2], row[0])
                    px = row[4] if basis == "close" or (ses and ses.open < at < ses.close) else row[3]
                    if (px <= float(lv)) if x == "stop" else (px >= float(lv)):
                        hit = (row, px)
                        break
                if hit is None:
                    continue
                self.count["I8 검사"] += 1
                status = rules.get(k, {}).get(x, {}).get("status")
                if self.store.read_book().find(k) is not None and status not in ("working", "triggered", "done", "error", "suspended") and not self._named(k):
                    veil = x == "tp" and h0.get("stop") is not None and min(hit[0][3], hit[0][4]) <= float(h0["stop"])
                    self.flag("I8-익절가림" if veil else "I8", f"{k} {x} {hit[0][0]} 봉이 조건({hit[1]} / {lv})을 채웠는데 주문도 알림도 없음(상태 {status})")

    def _guards(self, clean: bool):
        """I8: 서버 보호가 사라지면 알린다 / '서버 감시 중'은 사실이어야 한다 / 보호가 모자라면 이유가 남는다."""
        st, hurt = self.store.read_state(), self.count["죽음·디스크 오류"]
        for k in self.sc.keys:
            h = self.store.read_book().find(k)
            whole = 0 if h is None else int(min(shares_of(h), self.held(k)))
            if whole < 1:
                continue
            busy, note = self.broker.engine_live(k) - sum(o["qty"] for o in self.broker.guards(k)), str(st["protect"].get(k, {}).get("error") or "")
            for x in LEVEL:
                rule, n, lv = st["rules"].get(k, {}).get(x, {}), self.cover(k, x), h.get(LEVEL[x])
                status, touch = rule.get("status"), norm_basis(h.get(f"{x}_basis"), x) == "touch"
                auto = norm_mode(h.get(f"{x}_mode")) == "auto"
                same = lv is not None and abs(float(lv) - float(rule.get("level") or 0)) <= 1e-9 and \
                    rule.get("basis", "touch") == "touch" and (x == "stop" or rule.get("qty") == h.get("tp_shares"))     # 승인 = 가격·기준·수량
                stop_busy = st["rules"].get(k, {}).get("stop", {}).get("status") in ("working", "triggered")
                self.count["보호 검사"] += 1
                if self.memo.get((k, x)) and not n and rule.get("armed_at") and not self._named(k):
                    tail = "-체결알림유실" if status in ("done", "suspended") and hurt else "-수동전량" if busy >= whole else "-불일치중복" if note.startswith("수량 불일치") else \
                        "-손절보류" if x == "tp" and stop_busy else "-장부수정" if not (auto and touch and same) else "-형제취소" if status == "suspended" and k in self.halted else ""
                    self.flag("I8b" + tail, f"{k} {x} 서버 보호가 사라졌는데 알림이 없음(장부 {h.get(f'{x}_mode')!r}·{h.get(f'{x}_basis')!r}·{lv}, 규칙 {status}, 승인가 {rule.get('level')})")
                if clean and status == "resting" and not n:
                    self.flag("I8c" + ("-형제" if stop_busy else "-죽음" if hurt else ""), f"{k} {x} 상태는 '서버 감시 중'인데 증권사에는 보호주문이 없음")
                fired = any(o["leg"] for o in self.broker.guards(k))          # 이미 발동했으면 그 결과를 기다리는 중이다(알림이 나갔다)
                if clean and self.live and x == "stop" and auto and touch and same and rule.get("armed_at") and status in ("armed", "resting") and not fired \
                        and n < whole - max(0, busy) and not (note or (status == "armed" and rule.get("detail"))):
                    self.flag("I8d", f"{k} 손절 보호가 {whole - max(0, busy)}주 중 {n}주뿐인데 설명이 없음(상태 {status})")


# ================================================================ 실행·줄이기
def play(sc: Scenario, steps=None, tolerate=()) -> tuple:
    """시나리오를 돌려 (첫 새 위반 또는 None, 무대, 이미 아는 결함 횟수)를 돌려준다."""
    old, sc.steps = sc.steps, sc.steps if steps is None else steps
    a, known = Arena(sc), Counter()
    try:
        with a.wired():
            for i, s in enumerate(sc.steps):
                a.step(i, s)
                known.update(b[0] for b in a.bad if b[0] in tolerate)
                a.bad = [b for b in a.bad if b[0] not in tolerate]
                if a.bad:
                    return a.bad[0], a, known
        return None, a, known
    finally:
        sc.steps = old
        a.tmp.cleanup()


def shrink(sc: Scenario, code: str, tolerate=(), budget: int = 300) -> list[dict]:
    """같은 코드의 위반이 나는 짧은 단계 목록을 찾는다(덩어리로 지워 보고, 안 되면 하나씩)."""
    steps, n, size = list(sc.steps), 0, max(1, len(sc.steps) // 2)
    while size >= 1:
        i = 0
        while i < len(steps) and n < budget:
            cand, n = steps[:i] + steps[i + size:], n + 1
            hit = play(sc, cand, tolerate)[0] if cand else None
            if hit and hit[0] == code:
                steps = cand
            else:
                i += size
        size //= 2
    return steps
