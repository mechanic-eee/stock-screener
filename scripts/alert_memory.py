"""alert_memory.py — 이미 알린 경고를 기억해, 같은 내용이 매일 밤 되풀이되지 않게 한다.

monitor.py(시스템 포지션)와 review.py(개인 보유 규율 점검)가 함께 쓴다. 2026-12-31까지는 두
스크립트 모두 "어제도 보냈다"를 몰랐다. 한번 걸린 경고(랭킹 강등, 큰 손실, 기한 지난 계획,
날짜가 지난 워치)는 풀릴 때까지 매일 밤 똑같이 갔고, 알림이 고장 난 것처럼 보였으며 새 알림이
그 사이에 묻혔다.

규칙
  · 처음 나타난 날에는 알린다.
  · 그대로 이어지면 매주 첫 점검 때 한 번 다시 알린다(월요일. 그날 PC가 꺼져 있었으면 그 주에 처음 돈 날).
  · STREAK_GAP_DAYS일 넘게 안 보이다가 다시 나타나면 새것이다. 그 안에 사라졌다 돌아온 것은 같은
    것으로 본다(경계에서 오락가락할 때 매번 울리지 않게).
  · 지금 움직여야 하는 것(손절 이탈·손절 근접·시세 끊김·처리 오류·새 공시)은 여기 넣지 않는다.
    lasting_kind()가 None을 돌려주고, 부르는 쪽은 그런 것을 매일 보낸다. 모르는 종류도 매일 보낸다.
  · 🔴(청산 검토: 자본잠식·감사의견·위험공시 등)는 전부 매일 보낸다. 규칙이 "당일 청산 검토"인 경고를
    한 주에 한 번으로 줄이지 않는다. 주 1회로 줄이는 것은 🟠·⚠️ 가운데 아래에 적은 종류뿐이다.

상태 파일: ../stock-investing/data/alert_memory.json (비공개 저장소 — 종목 이름이 들어간다).
그 폴더가 없으면 data/alert_memory.json(.gitignore). "보냈다"는 전송이 성공한 뒤에만 적는다.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_PRIVATE = ROOT.parent / "stock-investing" / "data"
PATH = (_PRIVATE if _PRIVATE.is_dir() else ROOT / "data") / "alert_memory.json"
STREAK_GAP_DAYS = 7     # 이만큼 넘게 안 보이면 이어지던 것이 끊긴 것
KEEP_DAYS = 60          # 이만큼 넘게 안 보인 기억은 지운다

# (flag에 들어 있는 글, 종류) — 한번 걸리면 며칠이고 그대로인 경고(🔴는 여기 오지 않는다).
_LASTING = (
    ("랭킹 하위 50%", "rank"),
    ("손절선 미설정", "nostop"),
    ("planned_add 날짜 형식", "planfmt"),
)
_LOSS = re.compile(r"손실 [+-]?(\d+)%")


def _today() -> dt.date:   # 시험에서 날짜를 바꿔 끼우는 자리
    return dt.date.today()


def week_start(d: dt.date) -> dt.date:
    return d - dt.timedelta(days=d.weekday())


def lasting_kind(flag: str) -> str | None:
    """상태가 이어지는 경고면 그 종류, 매일 알려야 하는 것이면 None.

    손실은 10%p 칸으로 나눈다: -31%와 -38%는 같은 경고지만 -41%는 더 나빠진 새 경고다.
    🔴로 시작하는 것은 무엇이든 매일이다."""
    if flag.lstrip().startswith("🔴"):
        return None
    for needle, kind in _LASTING:
        if needle in flag:
            return kind
    m = _LOSS.search(flag)
    if m:
        return f"loss{int(m.group(1)) // 10 * 10}"
    return None


def _date(s) -> dt.date | None:
    try:
        return dt.date.fromisoformat(str(s)[:10]) if s else None
    except ValueError:
        return None


class Memory:
    """경고 이름표(key)마다 처음 본 날·마지막으로 본 날·마지막으로 알린 날.

    path=None이면 기억 없이 돈다(손으로 돌린 콘솔 실행): 전부 알릴 차례이고 아무것도 쓰지 않는다.
    파일이 없거나 깨졌으면 빈 기억으로 시작한다 = 한 번 더 알리는 쪽으로 틀린다."""

    def __init__(self, path: "Path | None" = None, today: dt.date | None = None):
        self.path = Path(path) if path is not None else None
        self.today = today or _today()
        self.items: dict[str, dict] = {}
        if self.path is not None:
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                items = raw.get("items", {}) if isinstance(raw, dict) else {}
                self.items = {str(k): dict(v) for k, v in items.items() if isinstance(v, dict)}
            except Exception:  # noqa: BLE001
                self.items = {}

    def see(self, key: str) -> bool:
        """오늘 이 경고가 걸려 있다고 적고, 오늘 알릴 차례인지 돌려준다."""
        it = self.items.get(key)
        seen = _date(it.get("seen")) if it else None
        if it is None or seen is None or abs((self.today - seen).days) > STREAK_GAP_DAYS:
            it = {"first": self.today.isoformat(), "sent": None}
        it["seen"] = self.today.isoformat()
        self.items[key] = it
        sent = _date(it.get("sent"))
        return sent is None or sent > self.today or sent < week_start(self.today)

    def days(self, key: str) -> int:
        """이어진 지 며칠째인가(처음 본 날 = 1)."""
        first = _date((self.items.get(key) or {}).get("first"))
        return max(1, (self.today - first).days + 1) if first else 1

    def mark_sent(self, keys) -> None:
        for k in keys:
            if k in self.items:
                self.items[k]["sent"] = self.today.isoformat()

    def save(self) -> None:
        if self.path is None:
            return
        keep = {}
        for k, it in self.items.items():
            seen = _date(it.get("seen"))
            if seen is not None and (self.today - seen).days <= KEEP_DAYS:
                keep[k] = it
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text(json.dumps({"version": 1, "items": keep}, ensure_ascii=False, indent=1),
                       encoding="utf-8")
        os.replace(tmp, self.path)


def judge(mem: Memory, prefix: str, flags: list[str]) -> tuple[bool, list[str], list[str]]:
    """한 종목의 flag 묶음 → (오늘 알릴 것인가, 보여줄 글, 기억 이름표).

    매일 알리는 flag가 하나라도 있거나, 이어지는 flag 가운데 오늘이 차례인 것이 있으면 알린다.
    알릴 때는 그 종목의 flag를 모두 보여준다(이어지는 것에는 며칠째인지 붙여서): 새 경고가 뜬 날
    그 종목의 사정이 한 줄에 다 보여야 한다. 보여준 이어지는 flag는 모두 '알린 것'이 된다."""
    due = False
    shown: list[str] = []
    keys: list[str] = []
    for f in flags:
        kind = lasting_kind(f)
        if kind is None:
            due = True
            shown.append(f)
            continue
        key = f"{prefix}:{kind}"
        keys.append(key)
        if mem.see(key):
            due = True
        n = mem.days(key)
        shown.append(f + (f" ({n}일째)" if n > 1 else ""))
    return due, shown, keys
