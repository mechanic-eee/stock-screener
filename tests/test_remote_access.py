"""휴대폰(밖)에서 매매 화면을 여는 길의 시험: 비밀번호 관문, 켜고 끄는 스크립트, 실행 파일.

    python tests/test_remote_access.py

Tailscale은 가짜로 대신한다(설치·로그인·네트워크 없음). 스크립트와 실행 파일 부분은 Windows에서만,
브라우저 부분은 Playwright와 chromium이 있을 때만 돈다.
"""
from __future__ import annotations

import contextlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_trading_pages as P  # noqa: E402
from _trading_helpers import ROOT, run  # noqa: E402

from screener.ui.desk import remote as R  # noqa: E402

PHONE = {"Host": "stock-pc.tail0000.ts.net:8501", "X-Forwarded-For": "100.64.0.7", "Tailscale-User-Login": "someone"}
PW = "right-horse-9"


def test_only_this_pcs_browser_is_local():
    for h in ("localhost:8501", "127.0.0.1:8501", "[::1]:8501", "LOCALHOST", "localhost"):
        assert not R.is_remote({"Host": h}), h
    for h in ("stock-pc:8501", "stock-pc.tail0000.ts.net:8501", "192.168.0.10:8501", "localhost.evil.example:8501", "127.0.0.1.evil.example"):
        assert R.is_remote({"Host": h}), h
    assert R.is_remote({"host": "127.0.0.1:8501", "x-forwarded-for": "100.64.0.7"})       # 프록시가 주소를 바꿔 넘겨도
    assert R.is_remote({"HOST": "localhost:8501", "TAILSCALE-USER-LOGIN": "someone"})
    assert R.is_remote({}) and R.is_remote(None)                                           # 모르면 밖이다


@contextlib.contextmanager
def _outside(password=None, headers=PHONE):
    """밖에서 온 접속처럼. .env는 시험용 파일로 바꾼다(실제 비밀번호를 읽지 않는다)."""
    keep, env = (R._headers, R.ENV_FILE), os.environ.pop("REMOTE_PASSWORD", None)
    with tempfile.TemporaryDirectory() as d:
        R.ENV_FILE = Path(d) / ".env"
        if password is not None:
            R.ENV_FILE.write_text(f"DART_API_KEY=x\nREMOTE_PASSWORD={password}\n", encoding="utf-8")
        R._headers = lambda: dict(headers)
        R._failures.clear()
        try:
            yield
        finally:
            R._headers, R.ENV_FILE = keep
            R._failures.clear()
            if env is not None:
                os.environ["REMOTE_PASSWORD"] = env


def _shut(a) -> bool:
    """보유 내역도, 다른 화면으로 가는 버튼도, 띠도 없다."""
    return not a.at.button and not a.at.dataframe and "dk-" not in a.html() and "desk.ticket" not in a.ss


def test_gate_asks_and_opens_every_page():
    with P.desk(), _outside(PW):
        for page in ("holdings", "orders", "engine", ""):
            a = P.App(page)
            assert _shut(a) and len(a.at.text_input) == 1, page
        a = P.App("holdings").set("text_input", "_remote_pw", "wrong-horse-9")
        assert "틀렸습니다" in a.text("error") and _shut(a)
        a.set("text_input", "_remote_pw", PW)
        assert a.has(f"desk.pick.{P.KR}") and not a.at.text_input
        a.go("engine")                                       # 한 번 열면 다른 화면에서 다시 묻지 않는다
        assert not _shut(a) and "비밀번호" not in a.text("error")


def test_no_or_short_password_never_opens():
    for pw in (None, "", "short"):
        with P.desk(), _outside(pw):
            a = P.App("holdings")
            assert _shut(a) and not a.at.text_input and "비밀번호가 필요합니다" in a.text("error"), pw


def test_lost_connection_counts_as_outside():
    """접속이 막 끊긴 순간에는 헤더가 비어 있다. 그 틈에 그린 화면이 다음 접속에 넘어가면 안 된다."""
    with P.desk(), _outside(PW, headers={}):
        assert _shut(P.App("holdings"))


def test_repeated_failures_lock_everyone_out():
    with P.desk(), _outside(PW):
        a = P.App("holdings")
        for i in range(R.MAX_FAILS):
            a.set("text_input", "_remote_pw", f"wrong-guess-{i}")
        b = P.App("holdings")                                # 새로 접속해도 횟수가 지워지지 않는다
        assert "시도가 너무 많습니다" in b.text("error") and not b.at.text_input and _shut(b)
        R._failures()["until"] = 0.0
        b = P.App("holdings").set("text_input", "_remote_pw", PW)
        assert b.has(f"desk.pick.{P.KR}") and R._failures()["fails"] == 0


# ---------------------------------------------------------------- Windows: 스크립트와 실행 파일
def _ps(folder: Path, *args: str, state: str = "Running", ask=(), magic: bool = True):
    """가짜 tailscale로 remote-access.ps1을 실행한다. ask = 비밀번호 물음에 차례로 넣을 값."""
    (folder / "scripts").mkdir(exist_ok=True)
    (folder / "bin").mkdir(exist_ok=True)
    script = folder / "scripts" / "remote-access.ps1"
    shutil.copyfile(ROOT / "scripts" / "remote-access.ps1", script)
    (folder / "status.json").write_text(json.dumps({
        "BackendState": state, "Self": {"DNSName": "Stock-PC.tail0000.ts.net.", "HostName": "주식 PC"},
        "CurrentTailnet": {"MagicDNSEnabled": magic}}, ensure_ascii=False), encoding="utf-8")
    (folder / "bin" / "tailscale.cmd").write_text(
        "@echo off\r\nif \"%1\"==\"status\" (type \"%~dp0..\\status.json\" & exit /b 0)\r\n"
        "if \"%2\"==\"status\" (if exist \"%~dp0..\\on\" (echo {\"TCP\":{\"8501\":{\"HTTP\":true}}}) else (echo {}) & exit /b 0)\r\n"
        "echo %*>>\"%~dp0..\\calls.txt\"\r\nif \"%2\"==\"--bg\" (echo 1>\"%~dp0..\\on\") else (del \"%~dp0..\\on\" 2>nul)\r\n", encoding="ascii")
    env = {**os.environ, "PATH": f"{folder / 'bin'};{os.environ['PATH']}"}
    if ask:                                                  # Read-Host를 대신하는 함수 → 스크립트는 그대로다
        env["REMOTE_ACCESS_ASK"] = "1"
        seq = ",".join(f"'{a}'" for a in ask)
        cmd = (f"$global:q=[Collections.Queue]@({seq}); function global:Read-Host($p,[switch]$AsSecureString)"
               f"{{ $s=New-Object Security.SecureString; foreach($c in ([string]$global:q.Dequeue()).ToCharArray()){{$s.AppendChar($c)}}; $s }}; "
               f"& '{script}' {' '.join(args)}; exit $LASTEXITCODE")
        argv = ["-Command", cmd]
    else:
        argv = ["-File", str(script), *args]
    r = subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", *argv], env=env, stdin=subprocess.DEVNULL,
                       capture_output=True, timeout=60)
    calls = folder / "calls.txt"
    return r.returncode, r.stdout.decode("utf-8", "replace") + r.stderr.decode("utf-8", "replace"), calls.read_text().split("\n") if calls.exists() else []


def test_script_on_off_status():
    if sys.platform != "win32":
        return print("  건너뜀: Windows 전용(remote-access.ps1)")
    with tempfile.TemporaryDirectory() as d:
        f = Path(d)
        env = f / ".env"
        env.write_text("DART_API_KEY=keep-me\r\nREMOTE_PASSWORD=\r\n# 끝 줄\r\n", encoding="utf-8", newline="")
        code, out, calls = _ps(f, "on")                      # 물어볼 수 없는 창 + 비밀번호 없음 → 켜지 않는다
        assert code == 1 and "비밀번호가 없어" in out and not calls, out
        code, out, calls = _ps(f, "on", state="NeedsLogin")
        assert code == 1 and "로그인되어 있지 않습니다" in out and not calls, out
        code, out, calls = _ps(f, "on", magic=False)
        assert code == 1 and "MagicDNS" in out and not calls, out

        code, out, calls = _ps(f, "on", ask=("", "", ""))                                # 아무것도 넣지 않으면 저장도 켜기도 없다
        assert code == 1 and "저장했습니다" not in out and not calls and b"REMOTE_PASSWORD=\r\n" in env.read_bytes(), out
        code, out, calls = _ps(f, "on", ask=("short", PW, "not-the-same", PW, PW))      # 짧음 → 불일치 → 성공
        assert code == 0 and "http://stock-pc.tail0000.ts.net:8501" in out and PW not in out, out
        assert calls[0].strip() == "serve --bg --http=8501 http://127.0.0.1:8501", calls
        assert env.read_bytes().decode("utf-8") == f"DART_API_KEY=keep-me\r\nREMOTE_PASSWORD={PW}\r\n# 끝 줄\r\n"
        from dotenv import dotenv_values
        assert dotenv_values(env, interpolate=False)["REMOTE_PASSWORD"] == PW            # 앱이 읽는 값과 같다

        code, out, _ = _ps(f)
        assert code == 0 and "켜짐" in out and "설정됨" in out and PW not in out, out
        code, out, calls = _ps(f, "off", state="NeedsLogin")                             # 로그인이 풀려도 끌 수 있다
        assert code == 0 and calls[-2].strip() == "serve --http=8501 http://127.0.0.1:8501 off", (out, calls)
        assert "꺼짐" in _ps(f)[1]


def test_launcher_listens_on_this_pc_only():
    """run_app.bat을 실제로 실행한다. streamlit만 받은 인자를 적는 가짜로 바꾼다.

    scripts 폴더는 일부러 만들지 않는다. 있으면 run_app.bat이 app_guard.py로 8501번에 떠 있는 진짜 앱을 끈다
    (그 동작은 test_app_guard.py가 빈 포트에서 따로 본다)."""
    if sys.platform != "win32":
        return print("  건너뜀: Windows 전용(run_app.bat)")
    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / "폴더 이름"                             # 한글·공백 경로
        (f / ".venv/Scripts").mkdir(parents=True)
        (f / "streamlit").mkdir()
        (f / "streamlit/__main__.py").write_text(
            "import json, os, sys; open('argv.json', 'w').write(json.dumps([sys.argv[1:], os.environ['TRADING_UI']]))", encoding="ascii")
        # venv의 python.exe + pyvenv.cfg만 있으면 같은 파이썬으로 뜬다
        venv = Path(sys.prefix)
        shutil.copyfile(venv / "Scripts/python.exe", f / ".venv/Scripts/python.exe")
        shutil.copyfile(venv / "pyvenv.cfg", f / ".venv/pyvenv.cfg")
        text = (ROOT / "run_app.bat").read_text(encoding="ascii")
        (f / "run_app.bat").write_bytes(text.replace("\n", "\r\n").encode("ascii"))        # 깃이 Windows에 내려주는 모양
        r = subprocess.run(["cmd.exe", "/d", "/c", str(f / "run_app.bat")], stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
        assert (f / "argv.json").exists(), r.stdout.decode("mbcs", "replace") + r.stderr.decode("mbcs", "replace")
        argv, flag = json.loads((f / "argv.json").read_text())
        assert flag == "1" and argv[:2] == ["run", "app.py"], argv
        assert argv[argv.index("--server.address") + 1] == "127.0.0.1" and argv[argv.index("--server.port") + 1] == "8501", argv


# ---------------------------------------------------------------- 브라우저(있을 때만)
def _phone_flow(browser, folder: Path) -> None:
    """휴대폰 크기의 실제 브라우저가 PC 이름으로 들어온다. 비밀번호 → 열려던 보유 화면."""
    P.W.write_data(folder)
    name = "stock-pc.tail0000.ts.net"
    phone = dict(device_scale_factor=2, has_touch=True, is_mobile=True)
    with P._serve(folder, REMOTE_PASSWORD=PW) as url:
        port = url.rsplit(":", 1)[1]
        t = P.Tab(browser, f"http://{name}:{port}", 390, 844, **phone)
        t.p.goto(t.url + "/holdings")
        box = t.p.get_by_label("비밀번호")
        box.wait_for(timeout=60_000)
        assert "가상바이오" not in t.p.content() and t.p.locator(".dk-band").count() == 0
        box.fill("wrong-horse-9"); box.press("Enter")
        t.p.get_by_text("비밀번호가 틀렸습니다").wait_for(timeout=30_000)
        assert "가상바이오" not in t.p.content()
        box.fill(PW); box.press("Enter")
        t.p.locator(".dk-band").first.wait_for(timeout=60_000)
        t.idle()
        assert "가상바이오" in t.p.content() and t.p.get_by_label("비밀번호").count() == 0
        t.fits()
        assert not t.errors, t.errors
        local = P.Tab(browser, url).open()                    # 같은 서버라도 이 PC에서는 묻지 않는다
        assert local.p.get_by_label("비밀번호").count() == 0
        # 다른 웹사이트가 자기 주소를 이 PC로 돌려(DNS 리바인딩) 앱을 몰래 열어도 비밀번호에서 막힌다
        other = P.Tab(browser, f"http://evil.example:{port}")
        other.p.goto(other.url + "/holdings")
        other.p.get_by_label("비밀번호").wait_for(timeout=60_000)
        assert "가상바이오" not in other.p.content() and other.p.locator(".dk-band").count() == 0
    print("  ok  휴대폰 화면: 비밀번호를 넣어야 열려던 화면이 나오고, 이 PC에서는 묻지 않고, 남의 주소로 들어와도 비밀번호에서 막힌다")


def browser_tests() -> bool:
    try:
        from playwright.sync_api import Error, sync_playwright
    except ImportError:
        print("  브라우저 시험 건너뜀: playwright 없음")
        return False
    with sync_playwright() as p, tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
        try:
            browser = p.chromium.launch(args=["--host-resolver-rules=MAP *.ts.net 127.0.0.1, MAP evil.example 127.0.0.1"])
        except Error as e:
            print("  브라우저 시험 건너뜀: chromium 없음 (" + str(e).splitlines()[0][:80] + ")")
            return False
        try:
            _phone_flow(browser, Path(d))
        finally:
            browser.close()
    return True


if __name__ == "__main__":
    run(globals(), "휴대폰 접속")
    done = browser_tests()
    print("✅ 휴대폰 접속 시험 통과" + ("" if done else " (브라우저 부분 건너뜀)"))
