"""장부(holdings.json)·상태 파일·원장의 읽기/쓰기.

- 원자적 쓰기: 같은 폴더의 임시 파일 → fsync → ``os.replace``.
- 읽기-수정-쓰기는 프로세스 간 잠금 안에서 **파일을 다시 읽어** 한다(화면과 엔진이 동시에 쓴다).
- 모르는 필드·키 순서를 보존한다(UTF-8, BOM 없음, ``ensure_ascii=False``, 들여쓰기 2칸).
- 읽을 수 없는 파일은 절대 빈 파일로 덮지 않는다 — ``StoreError``로 멈춘다.

잠금은 OS 파일 잠금이라 프로세스가 죽으면 자동으로 풀린다(오래된 잠금 파일이 남아도 막히지 않는다).
"""
from __future__ import annotations

import contextlib
import json
import os
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Callable, Iterator, Optional


class StoreError(Exception):
    """장부·상태 파일을 읽거나 쓸 수 없다."""


class LockTimeout(StoreError):
    """다른 프로세스가 잠금을 쥐고 있다."""


# ---------------------------------------------------------------- 잠금
_LOCK_BYTE = 1 << 30        # 파일 앞부분(보유자 정보)은 다른 프로세스가 읽을 수 있게 먼 곳을 잠근다
_registry: dict[str, "threading.RLock"] = {}
_held: dict[str, list] = {}   # path → [fd, depth]
_registry_guard = threading.Lock()


def _os_lock(fd: int) -> bool:
    try:
        if os.name == "nt":
            import msvcrt

            os.lseek(fd, _LOCK_BYTE, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def _os_unlock(fd: int) -> None:
    try:
        if os.name == "nt":
            import msvcrt

            os.lseek(fd, _LOCK_BYTE, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_UN)
    except OSError:
        pass


@contextlib.contextmanager
def file_lock(path: Path, timeout: float = 10.0) -> Iterator[None]:
    """프로세스 간·스레드 간 배타 잠금. 같은 스레드에서는 재진입할 수 있다."""
    path = Path(path)
    key = os.path.normcase(os.path.abspath(path))
    with _registry_guard:
        rlock = _registry.setdefault(key, threading.RLock())
    if not rlock.acquire(timeout=max(0.0, timeout)):
        raise LockTimeout(f"잠금을 얻지 못했습니다: {path.name} (이 프로그램의 다른 작업이 사용 중)")
    try:
        if key in _held:
            _held[key][1] += 1
            try:
                yield
            finally:
                _held[key][1] -= 1
            return
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(str(path), os.O_RDWR | os.O_CREAT, 0o644)
        except OSError as e:
            raise StoreError(f"잠금 파일을 열 수 없습니다: {path.name} ({e.__class__.__name__})") from e
        try:
            deadline = time.monotonic() + max(0.0, timeout)
            while not _os_lock(fd):
                if time.monotonic() >= deadline:
                    holder = ""
                    with contextlib.suppress(OSError):
                        os.lseek(fd, 0, os.SEEK_SET)
                        holder = os.read(fd, 64).decode("ascii", "ignore").strip()
                    raise LockTimeout(f"잠금을 얻지 못했습니다: {path.name}" + (f" (보유: {holder})" if holder else ""))
                time.sleep(0.05)
            try:
                with contextlib.suppress(OSError):
                    os.lseek(fd, 0, os.SEEK_SET)
                    os.write(fd, f"pid={os.getpid()}".ljust(32).encode("ascii"))
                _held[key] = [fd, 1]
                yield
            finally:
                _held.pop(key, None)
                _os_unlock(fd)
        finally:
            os.close(fd)
    finally:
        rlock.release()


# ---------------------------------------------------------------- 파일
def atomic_write_text(path: Path, text: str) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        with open(tmp, "w", encoding="utf-8", newline="") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        for attempt in range(20):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:     # Windows: 다른 프로세스가 잠깐 읽는 중
                if attempt == 19:
                    raise
                time.sleep(0.05)
    except OSError as e:
        raise StoreError(f"파일을 쓸 수 없습니다: {path.name} ({e.__class__.__name__})") from e
    finally:
        with contextlib.suppress(OSError):
            tmp.unlink()


def _read_text(path: Path) -> Optional[str]:
    for attempt in range(20):
        try:
            with open(path, encoding="utf-8-sig", newline="") as f:
                return f.read()
        except FileNotFoundError:
            return None
        except (PermissionError, UnicodeDecodeError, OSError) as e:
            if isinstance(e, PermissionError) and attempt < 19:
                time.sleep(0.05)
                continue
            raise StoreError(f"파일을 읽을 수 없습니다: {Path(path).name} ({e.__class__.__name__})") from e
    return None


def read_json(path: Path, default=None):
    """JSON 읽기. 파일이 없으면 default, 깨졌으면 StoreError(빈 값으로 넘어가지 않는다)."""
    text = _read_text(path)
    if text is None:
        return default
    try:
        return json.loads(text)
    except ValueError as e:
        raise StoreError(f"{Path(path).name} 의 JSON 형식이 깨졌습니다: {e}") from e


def _dump(obj, like: Optional[str]) -> str:
    """기존 파일의 줄바꿈·끝 개행 습관을 따른다(git diff 최소화)."""
    text = json.dumps(obj, ensure_ascii=False, indent=2)
    if like is None or like.endswith("\n"):
        text += "\n"
    if like is not None and "\r\n" in like:
        text = text.replace("\n", "\r\n")
    return text


def write_json(path: Path, obj) -> None:
    text = _read_text(path)
    new = _dump(obj, text)
    if new != text:
        atomic_write_text(path, new)


def holding_key(h: dict) -> str:
    return f"{str(h.get('market', '')).strip().upper()}:{str(h.get('ticker', '')).strip()}"


def parse_key(key: str) -> tuple[str, str]:
    m, _, t = str(key).partition(":")
    if m not in ("KR", "US") or not t:
        raise StoreError(f"종목 키 형식이 잘못됐습니다: {key!r} (예: US:U)")
    return m, t


def norm_qty(v) -> float:
    """수량 정리: 소수 6자리, 정수면 int로(장부에 40.0이 아니라 40으로 남게)."""
    f = round(float(v), 6)
    return int(f) if f == int(f) else f


def shares_of(h: Optional[dict]) -> float:
    """장부의 원래 수량(소수점 보유 포함). 읽을 수 없으면 0."""
    v = (h or {}).get("shares")
    try:
        f = 0.0 if v is None or isinstance(v, bool) else float(v)
        return norm_qty(f) if 0 < f < float("inf") else 0
    except (TypeError, ValueError):
        return 0


def to_number(v) -> Optional[float]:
    """사람이 적은 숫자("1,200")도 읽는다. 읽을 수 없으면 None."""
    try:
        f = None if v is None or isinstance(v, bool) else float(str(v).replace(",", ""))
    except ValueError:
        return None
    return f if f is not None and f == f and abs(f) != float("inf") else None


def same_symbol(a: str, b: str) -> bool:
    """클래스주 표기 차이(BRK-B / BRK.B / BRK/B)를 무시하고 같은 종목인가."""
    return canon_key(a) == canon_key(b)


def canon_key(key: str) -> str:
    m, _, t = str(key).partition(":")
    return f"{m}:{t.upper().replace('-', '.').replace('/', '.').replace(' ', '.')}" if m == "US" else key


class Book:
    """잠금 안에서 열린 장부. ``data``는 파일 원본 dict 그대로다."""

    def __init__(self, data: dict):
        self.data = data

    @property
    def holdings(self) -> list[dict]:
        return self.data["holdings"]

    def find(self, key: str) -> Optional[dict]:
        for h in self.holdings:
            if isinstance(h, dict) and holding_key(h) == key:
                return h
        return None

    def remove(self, key: str) -> bool:
        before = len(self.holdings)
        self.holdings[:] = [h for h in self.holdings if not (isinstance(h, dict) and holding_key(h) == key)]
        return len(self.holdings) != before


def _empty_state() -> dict:
    return {"version": 1, "kill": {"on": False, "reason": "", "at": None}, "rules": {},
            "last_daily": None, "watch": {}, "alerts": {}, "outbox": [],
            "settled": {}, "protect": {}, "gone": {}, "shrink": {}}      # settled: 규칙에 반영을 마친 보호주문 / protect: 종목별 최근 결과(화면용)


FIRST_LIVE_REASON = "실전 첫 연결 — 잔고와 규칙을 확인한 뒤 해제하세요"


class Store:
    """한 모드의 장부·상태·원장에 대한 접근(경로는 cfg가 정한다)."""

    def __init__(self, cfg):
        self.cfg = cfg
        self._txn: Optional[tuple[int, dict]] = None     # (스레드, 열려 있는 상태) — edit_state의 중첩을 한 번의 쓰기로 묶는다

    def _lock(self, path: Path):
        return file_lock(path.with_name(path.name + ".lock"), self.cfg.lock_timeout_sec)

    # ---- 장부 ----
    @staticmethod
    def _check_book(data, name: str) -> dict:
        if not isinstance(data, dict) or not isinstance(data.get("holdings", []), list):
            raise StoreError(f"{name} 구조가 예상과 다릅니다(holdings 목록이 없음)")
        data.setdefault("holdings", [])
        return data

    def read_book(self) -> Book:
        p = self.cfg.book_path
        return Book(self._check_book(read_json(p, {"holdings": []}), p.name))

    @contextlib.contextmanager
    def edit_book(self) -> Iterator[Book]:
        """잠금 → 최신 파일 읽기 → 수정 → (바뀌었으면) 원자 쓰기. 예외가 나면 쓰지 않는다."""
        p = self.cfg.book_path
        with self._lock(p):
            data = self._check_book(read_json(p, {"holdings": []}), p.name)
            before = json.dumps(data, ensure_ascii=False)
            yield Book(data)
            if json.dumps(data, ensure_ascii=False) != before or not p.exists():
                write_json(p, data)

    # ---- 상태 ----
    def read_state(self) -> dict:
        if self._txn is not None and self._txn[0] == threading.get_ident():
            return self._txn[1]
        p = self.cfg.state_path
        st = read_json(p, None)
        if st is None:
            st = _empty_state()
            if self.cfg.mode == "live":     # 실전 첫 연결은 사람이 확인할 때까지 주문을 막고 시작한다(§10.2)
                st["kill"] = {"on": True, "reason": FIRST_LIVE_REASON, "at": None}
            return st
        if not isinstance(st, dict) or not isinstance(st.get("rules", {}), dict):
            raise StoreError(f"{p.name} 구조가 예상과 다릅니다")
        for k, v in _empty_state().items():
            st.setdefault(k, v)
            if k not in ("last_daily", "kill") and not isinstance(st[k], type(v)):
                st[k] = v           # null 등으로 망가진 칸 하나가 점검 전체를 죽이지 않게(킬 스위치는 G2가 '켜짐'으로 본다)
        for key, kinds in st["rules"].items():
            if not isinstance(kinds, dict) or not all(isinstance(r, dict) for r in kinds.values()):
                raise StoreError(f"{p.name} 의 규칙 상태({key})를 읽을 수 없습니다")
        return st

    @contextlib.contextmanager
    def edit_state(self) -> Iterator[dict]:
        """잠금 → 읽기 → 수정 → 한 번의 원자 쓰기. 중첩하면 가장 바깥에서 한 번만 쓴다(여러 규칙·알림을 함께 바꿀 때).

        안에서 네트워크를 부르지 않는다. 예외가 나면 아무것도 쓰지 않는다."""
        me = threading.get_ident()
        if self._txn is not None and self._txn[0] == me:
            yield self._txn[1]
            return
        p = self.cfg.state_path
        with self._lock(p):
            st = self.read_state()
            before = json.dumps(st, ensure_ascii=False)
            self._txn = (me, st)
            try:
                yield st
            finally:
                self._txn = None
            if json.dumps(st, ensure_ascii=False) != before:
                write_json(p, st)

    def rule(self, key: str, kind: str) -> dict:
        return dict(self.read_state()["rules"].get(key, {}).get(kind, {}))

    def update_rule(self, key: str, kind: str, **fields) -> dict:
        """규칙 상태의 일부 필드만 고친다(None을 주면 그 필드를 지운다)."""
        with self.edit_state() as st:
            r = st["rules"].setdefault(key, {}).setdefault(kind, {})
            for k, v in fields.items():
                if v is None:
                    r.pop(k, None)
                else:
                    r[k] = v
            return dict(r)

    # ---- 원장 ----
    def append_ledger(self, row: dict, tag: str) -> bool:
        """realized_ledger.json에 한 줄. note에 든 tag로 중복을 막는다. 이미 있으면 False."""
        p = self.cfg.ledger_path
        with self._lock(p):
            data = read_json(p, {"trades": []})
            if not isinstance(data, dict) or not isinstance(data.setdefault("trades", []), list):
                raise StoreError(f"{p.name} 구조가 예상과 다릅니다(trades 목록이 없음)")
            if any(tag in str(t.get("note", "")) for t in data["trades"] if isinstance(t, dict)):
                return False
            data["trades"].append(row)
            write_json(p, data)
            return True


def apply_fill_to_holding(book: Book, key: str, side: str, qty: int, price: Optional[float],
                          new_entry: Optional[Callable[[], dict]] = None) -> tuple[float, float]:
    """체결 수량을 장부에 반영하고 (이전 수량, 이후 수량)을 돌려준다. 소수 부분과 ``watch`` 항목은 보존한다."""
    h = book.find(key)
    before = shares_of(h)
    if side == "sell":
        after = norm_qty(max(0, before - qty))
        if h is not None:
            if after == 0:
                book.remove(key)
            else:
                h["shares"] = after
        return before, after
    after = norm_qty(before + qty)
    if h is None:
        entry = new_entry() if new_entry else {}
        m, t = parse_key(key)
        h = {"ticker": t, "market": m, "name": entry.get("name") or t, "shares": 0, "cost": 0.0,
             "stop": entry.get("stop"), "stop_basis": entry.get("stop_basis") or "close",
             "buy_date": entry.get("buy_date"), "thesis": entry.get("thesis", "")}
        book.holdings.append(h)
    if price:
        old_cost = to_number(h.get("cost")) or 0.0
        h["cost"] = round((old_cost * before + price * qty) / after, 4 if key.startswith("US") else 2)
    h["shares"] = after
    return before, after


def iso(dt: Optional[datetime]) -> Optional[str]:
    return None if dt is None else dt.isoformat(timespec="seconds")
