"""바탕화면 앱을 켜기 직전에, 같은 주소에 이미 떠 있는 앱을 끈다.  python scripts/app_guard.py --port 8501

Windows는 한 주소(127.0.0.1:8501)에 여러 프로그램이 동시에 붙는 것을 막지 않는다. 앱을 끄지 않고 또 켜면 새
앱이 오류 없이 뜨지만 브라우저는 먼저 켠 앱에 붙고, 프로그램을 갱신한 뒤라면 화면이 옛 코드로 나온다
(2026-12-29: 검은 창 네 개가 떠 있었고 화면은 엿새 전에 켠 앱이었다). run_app.bat이 앱을 켜기 직전에 부른다.

    종료 코드 0   그 주소가 비었다(원래 비었거나, 떠 있던 이 앱을 껐다) → run_app.bat이 새로 켠다
    종료 코드 1   비우지 못했다(다른 프로그램이 쓰고 있거나 끄지 못했다) → run_app.bat이 켜지 않고 멈춘다

확인 자체를 못 했으면(netstat이 없거나 응답이 없음) 알리고 0으로 끝낸다. 켜는 일을 이 스크립트가 막지 않는다.
끄는 것은 그 주소에서 듣고 있는 ``streamlit run app.py`` 프로세스와 그것을 띄운 run_app.bat 창뿐이다.
표준 라이브러리만 쓰고 프로젝트 코드는 불러오지 않는다(.env · 장부 · 계좌에 닿지 않는다).

    --dry-run   무엇을 끌지 보여 주기만 하고 끄지 않는다
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime
from typing import Callable, Optional

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

TAG = "[앱]"
PATIENCE_SEC = 10.0                    # 끈 뒤 주소가 비기를 기다리는 시간
LISTEN_REMOTE = ("0.0.0.0:0", "[::]:0", "*:*")      # netstat에서 듣는 소켓의 상대 주소(상태 글자는 언어마다 다르다)
PYTHONS = ("python.exe", "pythonw.exe")

_PS = (
    "[Console]::OutputEncoding=[Text.Encoding]::UTF8;"
    "$ids=@(%s);"
    "Get-CimInstance Win32_Process | Where-Object { $_.Name -match '^(python|pythonw|cmd)\\.exe$' -or $ids -contains $_.ProcessId } | "
    "ForEach-Object { [pscustomobject]@{ pid=[int]$_.ProcessId; ppid=[int]$_.ParentProcessId; name=[string]$_.Name; "
    "cmd=[string]$_.CommandLine; started=$(if ($_.CreationDate) { [DateTimeOffset]::new($_.CreationDate).ToUnixTimeSeconds() } else { 0 }) } } | "
    "ConvertTo-Json -Compress"
)


# ---------------------------------------------------------------- 읽기
def parse_netstat(text: str, port: int) -> set[int]:
    """``netstat -ano -p TCP``의 글에서 그 포트를 듣고 있는 프로세스 번호들."""
    out: set[int] = set()
    for line in text.splitlines():
        t = line.split()
        if len(t) < 4 or t[0].upper() != "TCP" or t[2] not in LISTEN_REMOTE:
            continue
        if t[1].rsplit(":", 1)[-1] == str(port) and t[-1].isdigit() and int(t[-1]) > 0:
            out.add(int(t[-1]))
    return out


def listening_pids(port: int) -> Optional[set[int]]:
    """그 포트를 듣고 있는 프로세스 번호들. 알아내지 못했으면 None."""
    try:
        r = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0:
        return None
    return parse_netstat(r.stdout.decode("latin-1"), port)


def parse_table(text: str) -> dict[int, dict]:
    """PowerShell이 돌려준 JSON → {pid: {pid, ppid, name, cmd, started}}. 하나뿐이면 목록이 아니라 객체로 온다."""
    text = text.strip()
    if not text:
        return {}
    rows = json.loads(text)
    rows = rows if isinstance(rows, list) else [rows]
    return {int(r["pid"]): {"pid": int(r["pid"]), "ppid": int(r.get("ppid") or 0), "name": str(r.get("name") or ""),
                            "cmd": str(r.get("cmd") or ""), "started": int(r.get("started") or 0)} for r in rows}


def process_table(pids) -> dict[int, dict]:
    """파이썬 · cmd 프로세스와 ``pids``의 이름 · 부모 · 명령줄 · 켠 시각. 실패하면 예외."""
    script = _PS % ",".join(str(int(p)) for p in sorted(pids))
    r = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script], capture_output=True, timeout=60)
    if r.returncode != 0:
        raise RuntimeError("process list unavailable")
    return parse_table(r.stdout.decode("utf-8", "replace"))


def stop_pid(pid: int) -> None:
    subprocess.run(["taskkill", "/F", "/PID", str(int(pid))], capture_output=True, timeout=20)


# ---------------------------------------------------------------- 판단
def is_app(p: Optional[dict]) -> bool:
    c = ((p or {}).get("cmd") or "").lower()
    return bool(p) and p["name"].lower() in PYTHONS and "streamlit" in c and "app.py" in c


def _parent(procs: dict[int, dict], p: dict) -> Optional[dict]:
    """부모 프로세스. 번호가 재사용되어 자식보다 늦게 켜진 것은 부모가 아니다."""
    q = procs.get(p.get("ppid") or 0)
    if q and q["started"] and p["started"] and q["started"] > p["started"] + 2:
        return None
    return q


def ancestors(procs: dict[int, dict], pid: int) -> set[int]:
    """자기 자신과 조상들. 이 스크립트를 부른 창을 끄지 않으려고 쓴다."""
    seen: set[int] = set()
    cur = procs.get(pid)
    while cur and cur["pid"] not in seen:
        seen.add(cur["pid"])
        cur = _parent(procs, cur)
    return seen | {pid}


def make_plan(listeners, procs: dict[int, dict], own=frozenset()) -> dict:
    """{"ours": [{pid, started, stop: [끌 번호들, 창부터]}], "foreign": [{pid, name}]}

    듣고 있는 프로세스가 이 앱이면 그것과, 그것을 띄운 가상환경 실행기, run_app.bat 창을 끈다. 창을 먼저 꺼야
    배치 파일이 "Server stopped" 뒤 pause로 남지 않는다. 직접 연 터미널에서 띄운 앱이면 터미널은 두고 앱만 끈다."""
    ours, foreign = [], []
    for pid in sorted(listeners):
        p = procs.get(pid)
        if not is_app(p):
            foreign.append({"pid": pid, "name": (p or {}).get("name") or "?"})
            continue
        chain = [pid]
        up = _parent(procs, p)
        if is_app(up):                                   # .venv\Scripts\python.exe가 본래 파이썬을 자식으로 띄운다
            chain.insert(0, up["pid"])
            up = _parent(procs, up)
        if up and up["name"].lower() == "cmd.exe" and "run_app" in up["cmd"].lower():
            chain.insert(0, up["pid"])
        ours.append({"pid": pid, "started": p["started"], "stop": [x for x in chain if x not in own]})
    return {"ours": ours, "foreign": foreign}


def when(started: int) -> str:
    if not started:
        return "켠 시각을 모르는 앱"
    d = datetime.fromtimestamp(started)
    return f"{d.month}/{d.day} {d:%H:%M}에 켠 앱"


# ---------------------------------------------------------------- 실행
def check(port: int, *, dry: bool = False, listeners: Callable = listening_pids, table: Callable = process_table,
          kill: Callable = stop_pid, sleep: Callable = time.sleep, say: Callable = print, me: Optional[int] = None,
          patience: float = PATIENCE_SEC) -> int:
    found = listeners(port)
    if found is None:
        say(f"{TAG} 이미 켜진 앱이 있는지 확인하지 못했습니다. 화면이 옛 모습이면 검은 창을 모두 닫고 다시 켜 주세요.")
        return 0
    if not found:
        return 0
    try:
        procs = table(found)
    except Exception:  # noqa: BLE001 — 무엇인지 모르는 것은 끄지 않는다
        say(f"{TAG} {port}번 주소를 이미 쓰는 프로그램이 있는데 무엇인지 확인하지 못해 앱을 켜지 않았습니다.")
        say("     작업 표시줄의 검은 창을 모두 닫은 뒤 다시 켜 주세요.")
        return 1
    plan = make_plan(found, procs, ancestors(procs, os.getpid() if me is None else me))
    if plan["foreign"]:
        names = ", ".join(f"{f['name']} (PID {f['pid']})" for f in plan["foreign"])
        say(f"{TAG} {port}번 주소를 다른 프로그램이 쓰고 있어 앱을 켜지 않았습니다: {names}")
        say("     그 프로그램을 닫은 뒤 다시 켜 주세요.")
        return 1
    if dry:
        for o in plan["ours"]:
            say(f"{TAG} {when(o['started'])}이 켜져 있습니다. 실제로 켤 때는 이 앱을 끄고 새로 켭니다 (끌 프로세스 {o['stop']}).")
        return 0
    say(f"{TAG} 이미 켜져 있는 앱을 끄고 새로 켭니다.")
    for o in plan["ours"]:
        for pid in o["stop"]:
            try:
                kill(pid)
            except Exception:  # noqa: BLE001 — 아래에서 주소가 비었는지로 판정한다
                pass
    waited, left = 0.0, set(found)
    while True:
        now = listeners(port)
        left = set(found) if now is None else set(found) & now
        if not left or waited >= patience:
            break
        sleep(0.25)
        waited += 0.25
    for o in plan["ours"]:
        say(f"     · {when(o['started'])} — " + ("끄지 못했습니다" if o["pid"] in left else "껐습니다"))
    if left:
        say(f"{TAG} 끄지 못한 앱이 있어 새로 켜지 않았습니다. 작업 표시줄의 검은 창을 직접 닫은 뒤 다시 켜 주세요.")
        return 1
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", type=int, default=8501)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    if os.name != "nt":                                  # 다른 운영체제는 같은 주소를 두 번 열지 못한다
        return 0
    try:
        return check(a.port, dry=a.dry_run)
    except Exception as e:  # noqa: BLE001 — 이 스크립트의 고장이 앱을 못 켜게 해서는 안 된다
        print(f"{TAG} 이미 켜진 앱이 있는지 확인하다 멈췄습니다({e.__class__.__name__}). 그대로 켭니다.")
        return 0


if __name__ == "__main__":
    sys.exit(main())
