"""앱을 켤 때 이미 떠 있는 앱을 끄는 일(scripts/app_guard.py, run_app.bat).  python tests/test_app_guard.py

앞부분은 지어낸 프로세스 표로 판단만 본다(어느 운영체제에서나). 뒷부분은 Windows에서만, 빈 포트를 하나 골라
가짜 앱을 실제로 띄우고 끈다. 8501번(진짜 앱의 주소)은 어떤 시험도 건드리지 않는다.
"""
from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import types
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _trading_helpers import ROOT, run  # noqa: E402

sys.path.insert(0, str(ROOT / "scripts"))
import app_guard as G  # noqa: E402

APP = '".venv\\Scripts\\python.exe"  -m streamlit run app.py --server.address 127.0.0.1 --server.port 8501'
BAT = 'C:\\WINDOWS\\system32\\cmd.exe /c ""C:\\work\\stock-screener\\run_app.bat" "'
T0 = int(datetime(2026, 12, 25, 23, 20).timestamp())


def proc(pid, ppid, name, cmd="", started=T0):
    return {"pid": pid, "ppid": ppid, "name": name, "cmd": cmd, "started": started}


def copy_of_app(base, started=T0):
    """run_app.bat 창 → 가상환경 실행기 → 본래 파이썬(이것이 듣는다). 번호는 base, base+1, base+2."""
    return [proc(base, 1, "cmd.exe", BAT, started), proc(base + 1, base, "python.exe", APP, started),
            proc(base + 2, base + 1, "python.exe", APP, started)]


ME = [proc(900, 1, "cmd.exe", BAT, T0 + 500), proc(901, 900, "python.exe", '".venv\\Scripts\\python.exe" "scripts\\app_guard.py" --port 8501', T0 + 500),
      proc(902, 901, "python.exe", '".venv\\Scripts\\python.exe" "scripts\\app_guard.py" --port 8501', T0 + 500)]


class World:
    """지어낸 PC. 끈 프로세스는 더 듣지 않는다(stubborn에 든 것은 꺼지지 않는다)."""

    def __init__(self, procs, listening, stubborn=(), netstat=True, table=True):
        self.procs = {p["pid"]: p for p in list(procs) + ME}
        self.listening, self.stubborn = set(listening), set(stubborn)
        self.netstat, self.table_ok = netstat, table
        self.killed, self.said, self.slept, self.asked = [], [], 0.0, 0

    def listeners(self, port):
        return set(self.listening) if self.netstat else None

    def table(self, pids):
        self.asked += 1
        if not self.table_ok:
            raise RuntimeError("no powershell")
        return self.procs

    def kill(self, pid):
        self.killed.append(pid)
        if pid not in self.stubborn:
            self.listening.discard(pid)

    def sleep(self, sec):
        self.slept += sec

    def go(self, **kw):
        return G.check(8501, listeners=self.listeners, table=self.table, kill=self.kill, sleep=self.sleep,
                       say=self.said.append, me=902, **kw)

    @property
    def text(self):
        return "\n".join(self.said)


# ---------------------------------------------------------------- 읽기
def test_netstat_gives_only_the_listeners_of_that_port():
    text = """
활성 연결

  프로토콜  로컬 주소              외부 주소              상태            PID
  TCP    0.0.0.0:135            0.0.0.0:0              LISTENING       1480
  TCP    127.0.0.1:8501         0.0.0.0:0              LISTENING       15272
  TCP    127.0.0.1:8501         0.0.0.0:0              ABH\xd6REN         42092
  TCP    127.0.0.1:8501         127.0.0.1:53012        ESTABLISHED     15272
  TCP    127.0.0.1:53012        127.0.0.1:8501         ESTABLISHED     7000
  TCP    127.0.0.1:18501        0.0.0.0:0              LISTENING       8000
  TCP    [::1]:8501             [::]:0                 LISTENING       29616
  TCP    127.0.0.1:8502         0.0.0.0:0              LISTENING       9000
"""
    assert G.parse_netstat(text, 8501) == {15272, 42092, 29616}       # 상태 글자가 다른 언어여도, 주소가 IPv6여도
    assert G.parse_netstat(text, 8503) == set() and G.parse_netstat("", 8501) == set()


def test_process_list_reads_one_row_many_rows_and_none():
    one = '{"pid":12,"ppid":11,"name":"python.exe","cmd":"x -m streamlit run app.py","started":1798000000}'
    assert G.parse_table(one)[12]["ppid"] == 11
    many = G.parse_table("[" + one + ',{"pid":5,"ppid":0,"name":"cmd.exe","cmd":null,"started":null}]')
    assert many[5] == {"pid": 5, "ppid": 0, "name": "cmd.exe", "cmd": "", "started": 0} and G.is_app(many[12]) and not G.is_app(many[5])
    assert G.parse_table("  \n") == {}


# ---------------------------------------------------------------- 판단
def test_nothing_listening_is_silent_and_asks_nothing_else():
    w = World([], [], table=False)
    assert w.go() == 0 and w.said == [] and w.asked == 0 and w.killed == []


def test_running_copy_is_stopped_window_first_and_named_by_its_start_time():
    w = World(copy_of_app(10), [12])
    assert w.go() == 0
    assert w.killed == [10, 11, 12], w.killed                 # 창 → 실행기 → 앱. 이 스크립트를 부른 창(900~902)은 없다
    assert "끄고 새로 켭니다" in w.said[0] and "12/25 23:20에 켠 앱 — 껐습니다" in w.text, w.text


def test_every_old_copy_is_stopped():
    """2026-12-29에 있었던 일: 창 셋이 남아 있었다."""
    w = World(copy_of_app(10, T0 - 200_000) + copy_of_app(20, T0 - 60_000) + copy_of_app(30), [12, 22, 32])
    assert w.go() == 0 and w.killed == [10, 11, 12, 20, 21, 22, 30, 31, 32], w.killed
    assert w.text.count("껐습니다") == 3 and not w.listening


def test_app_started_from_a_terminal_keeps_the_terminal():
    rows = copy_of_app(10)
    rows[0] = proc(10, 1, "cmd.exe", "C:\\WINDOWS\\system32\\cmd.exe")          # 사람이 직접 연 터미널
    w = World(rows, [12])
    assert w.go() == 0 and w.killed == [11, 12], w.killed


def test_a_number_reused_by_a_later_window_is_not_taken_for_the_parent():
    rows = copy_of_app(10)
    rows[0] = proc(10, 1, "cmd.exe", BAT, T0 + 3600)          # 부모가 끝난 뒤 그 번호를 다른 run_app 창이 받았다
    w = World(rows, [12])
    assert w.go() == 0 and w.killed == [11, 12], w.killed


def test_the_window_that_runs_the_guard_is_never_stopped():
    plan = G.make_plan([12], {p["pid"]: p for p in copy_of_app(10)}, own={10, 11})
    assert plan["ours"][0]["stop"] == [12], plan
    table = {p["pid"]: p for p in ME}
    assert G.ancestors(table, 902) == {900, 901, 902} and G.ancestors(table, 12345) == {12345}


def test_another_program_on_the_address_is_left_alone_and_nothing_starts():
    w = World([proc(70, 1, "node.exe", "node server.js")], [70])
    assert w.go() == 1 and w.killed == []
    assert "node.exe (PID 70)" in w.text and "다른 프로그램" in w.text, w.text
    both = World(copy_of_app(10) + [proc(70, 1, "node.exe", "node server.js")], [12, 70])
    assert both.go() == 1 and both.killed == []               # 비울 수 없는 주소라면 우리 앱도 그대로 둔다
    plain = World([proc(80, 1, "python.exe", "python -m http.server 8501")], [80])
    assert plain.go() == 1 and plain.killed == []             # 파이썬이라도 이 앱이 아니면 끄지 않는다
    gone = World([], [4321])                                   # 표에 없는 번호
    assert gone.go() == 1 and gone.killed == [] and "? (PID 4321)" in gone.text


def test_a_copy_that_will_not_stop_blocks_the_start():
    w = World(copy_of_app(10), [12], stubborn=[12])
    assert w.go(patience=1.0) == 1 and w.slept >= 1.0
    assert "끄지 못했습니다" in w.text and "검은 창을 직접 닫" in w.text, w.text


def test_when_the_port_list_cannot_be_read_the_app_still_starts():
    w = World(copy_of_app(10), [12], netstat=False)
    assert w.go() == 0 and w.killed == [] and w.asked == 0 and "확인하지 못했습니다" in w.text


def test_an_unknown_occupant_is_not_stopped_and_nothing_starts():
    w = World(copy_of_app(10), [12], table=False)
    assert w.go() == 1 and w.killed == [] and "무엇인지 확인하지 못해" in w.text


def test_dry_run_only_reports():
    w = World(copy_of_app(10), [12])
    assert w.go(dry=True) == 0 and w.killed == [] and w.listening == {12}
    assert "12/25 23:20에 켠 앱" in w.text and "[10, 11, 12]" in w.text


def test_a_crash_inside_the_guard_does_not_keep_the_app_from_starting():
    real_os, real_check, said = G.os, G.check, []

    def boom(*a, **k):
        raise ValueError("x")

    G.os, G.check = types.SimpleNamespace(name="nt", getpid=os.getpid), boom
    real_print = G.print if hasattr(G, "print") else None
    G.print = lambda *a, **k: said.append(" ".join(map(str, a)))
    try:
        assert G.main(["--port", "8501"]) == 0 and "그대로 켭니다" in said[0], said
        G.os = types.SimpleNamespace(name="posix", getpid=os.getpid)
        assert G.main([]) == 0 and len(said) == 1                 # 다른 운영체제에서는 아무것도 하지 않는다
    finally:
        G.os, G.check = real_os, real_check
        if real_print is None:
            del G.print


def test_launcher_runs_the_guard_before_the_app_and_stops_when_it_fails():
    lines = (ROOT / "run_app.bat").read_text(encoding="ascii").splitlines()      # 한글이 들어가면 여기서 실패한다
    code = [x.strip() for x in lines if not x.strip().upper().startswith("REM")]
    guard = next(i for i, x in enumerate(code) if "app_guard.py" in x and x.startswith('"'))
    app = next(i for i, x in enumerate(code) if "-m streamlit run app.py" in x)
    assert guard < app and "--port 8501" in code[guard] and "--server.port 8501" in code[app]
    assert code[guard - 1] == 'if exist "scripts\\app_guard.py" (', code[guard - 1]   # 스크립트가 없는 폴더에서도 켜진다
    assert code[guard + 1] == "if errorlevel 1 (" and "exit /b 1" in code[guard + 1:app], code[guard:app]


# ---------------------------------------------------------------- 실제 프로세스 (Windows, 빈 포트)
# 진짜 앱처럼 SO_REUSEADDR를 켠다: 먼저 뜬 것이 있어도 오류 없이 같은 주소에 붙는다
FAKE_APP = """import os, socket, sys, time
port = int(sys.argv[sys.argv.index("--server.port") + 1])
s = socket.socket()
s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
s.bind(("127.0.0.1", port))
s.listen(5)
time.sleep(180)
"""


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    assert port != 8501
    return port


def _until(fn, sec=40.0):
    end = time.time() + sec
    while time.time() < end:
        got = fn()
        if got:
            return got
        time.sleep(0.2)
    return fn()


def _end(*procs):
    for p in procs:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)], capture_output=True)
    for p in procs:
        try:
            p.wait(timeout=15)
        except subprocess.TimeoutExpired:
            pass


def _fake_app_folder(d) -> Path:
    f = Path(d) / "폴더 이름"                                 # 한글·공백 경로
    (f / "streamlit").mkdir(parents=True)
    (f / "streamlit/__init__.py").write_text("", encoding="ascii")     # 없으면 설치된 진짜 streamlit이 먼저 잡힌다
    (f / "streamlit/__main__.py").write_text(FAKE_APP, encoding="ascii")
    return f


def test_real_copy_on_a_spare_port_is_found_and_stopped():
    if sys.platform != "win32":
        return print("  건너뜀: Windows 전용(실제 프로세스)")
    quiet = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    with tempfile.TemporaryDirectory() as d:
        f, port = _fake_app_folder(d), _free_port()
        app = subprocess.Popen([sys.executable, "-m", "streamlit", "run", "app.py", "--server.port", str(port)], cwd=f, **quiet)
        other_port = _free_port()
        other = subprocess.Popen([sys.executable, "-c", "import socket,time; s=socket.socket(); "
                                  f"s.bind(('127.0.0.1',{other_port})); s.listen(1); time.sleep(180)"], **quiet)
        try:
            assert _until(lambda: G.listening_pids(port)), "가짜 앱이 뜨지 않았다"
            assert _until(lambda: G.listening_pids(other_port)), "다른 프로그램이 뜨지 않았다"
            said = []
            assert G.check(other_port, say=said.append) == 1 and other.poll() is None, said     # 남의 프로그램은 그대로
            assert "다른 프로그램" in said[0] and "python.exe" in said[0], said
            said = []
            assert G.check(port, dry=True, say=said.append) == 0 and G.listening_pids(port), said
            said = []
            assert G.check(port, say=said.append) == 0, said
            assert G.listening_pids(port) == set() and "껐습니다" in "\n".join(said), said
            app.wait(timeout=15)
            assert os.getpid() and other.poll() is None                                          # 이 시험과 옆 프로세스는 살아 있다
        finally:
            _end(app, other)
    print("  ok  빈 포트의 가짜 앱을 찾아서 끄고, 같은 PC의 다른 프로그램은 건드리지 않는다")


def test_second_launch_replaces_the_first():
    """run_app.bat을 두 번 실제로 실행한다(포트만 빈 번호로 바꾼 사본). 두 번째가 첫 번째를 끄고 뜬다."""
    if sys.platform != "win32":
        return print("  건너뜀: Windows 전용(run_app.bat)")
    venv = Path(sys.prefix)
    if not (venv / "pyvenv.cfg").exists():
        return print("  건너뜀: 가상환경에서 돌릴 때만(run_app.bat은 .venv의 파이썬을 쓴다)")
    with tempfile.TemporaryDirectory() as d:
        f, port = _fake_app_folder(d), _free_port()
        (f / ".venv/Scripts").mkdir(parents=True)
        (f / "scripts").mkdir()
        shutil.copyfile(venv / "Scripts/python.exe", f / ".venv/Scripts/python.exe")
        shutil.copyfile(venv / "pyvenv.cfg", f / ".venv/pyvenv.cfg")
        shutil.copyfile(ROOT / "scripts/app_guard.py", f / "scripts/app_guard.py")
        text = (ROOT / "run_app.bat").read_text(encoding="ascii").replace("8501", str(port))
        assert "8501" not in text and str(port) in text
        (f / "run_app.bat").write_bytes(text.replace("\n", "\r\n").encode("ascii"))
        logs = [open(f / f"out{i}.txt", "wb") for i in (1, 2)]

        def launch(i):
            return subprocess.Popen(["cmd.exe", "/d", "/c", str(f / "run_app.bat")], stdin=subprocess.DEVNULL,
                                    stdout=logs[i], stderr=subprocess.STDOUT)

        first = launch(0)
        second = None
        try:
            a = _until(lambda: G.listening_pids(port))
            assert a, "첫 번째 앱이 뜨지 않았다"
            second = launch(1)
            b = _until(lambda: (G.listening_pids(port) or set()) - a)
            out2 = (f / "out2.txt").read_bytes().decode("utf-8", "replace")
            assert b, "두 번째 앱이 뜨지 않았다:\n" + out2
            assert not (G.listening_pids(port) & a), "첫 번째 앱이 아직 듣고 있다"
            first.wait(timeout=15)                                                   # 첫 번째 창도 닫혔다
            assert "끄고 새로 켭니다" in out2 and "껐습니다" in out2 and "[STOP]" not in out2, out2
            assert second.poll() is None
        finally:
            _end(*(p for p in (first, second) if p))
            for h in logs:
                h.close()
    print("  ok  run_app.bat을 다시 실행하면 먼저 뜬 앱과 그 창이 꺼지고 새 앱만 남는다")


if __name__ == "__main__":
    run(globals(), "앱 중복 실행 막기")
