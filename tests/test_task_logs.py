"""예약 작업이 남기는 기록 파일의 시험: 파일이 한도를 넘은 날에도 그날 기록이 남아야 한다.

    python tests/test_task_logs.py

Windows에서만 돈다. 스크립트를 임시 폴더에 복사해 그대로 실행하고, 스크립트가 부르는 파이썬 단계는
한 줄만 찍는 가짜로 바꾼다. 임시 폴더에는 .env도 깃 저장소도 없어 전송도 커밋도 하지 않는다.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _trading_helpers import ROOT, run  # noqa: E402


def _go(script: str, log: str, limit: int, keep: int, *args: str, shell: str = "pwsh", old: str = "옛 기록", steps=(), bodies=None) -> tuple[int, str]:
    """한도를 넘은 옛 기록이 있는 상태에서 script를 실행한다 → (종료 코드, 새 기록). 옛 기록은 마지막 keep줄만 남아야 한다.
    ``bodies``: {단계: 가짜 단계의 파이썬 코드} — 없으면 한 줄만 찍는다."""
    n = limit // 10
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
        scripts, path = Path(d) / "app/scripts", Path(d) / "stock-investing" / log
        scripts.mkdir(parents=True)
        path.parent.mkdir()
        shutil.copyfile(ROOT / "scripts" / script, scripts / script)
        for s in steps:
            (scripts / f"{s}.py").write_text((bodies or {}).get(s) or f"print('{s} 단계 실행')", encoding="utf-8")
        path.write_text("".join(f"{old} {i}\n" for i in range(n)), encoding="utf-8", newline="")
        assert path.stat().st_size > limit
        env = {**os.environ, "PATH": f"{Path(sys.executable).parent};{os.environ['PATH']}"}
        r = subprocess.run([shell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(scripts / script), *args],
                           env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=90)
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    assert lines[:keep] == [f"{old} {i}" for i in range(n - keep, n)], (len(lines), lines[:1], lines[-1:])
    return r.returncode, "\n".join(lines[keep:])


def test_daily_run_is_logged_when_the_log_is_full():
    steps = ("review", "trader", "track", "monitor")
    code, new = _go("daily.ps1", "monitor-log.txt", 200 * 1024, 500, steps=steps)
    assert code == 0 and [s for s in steps if f"{s} 단계 실행" in new] == list(steps), new


def test_daily_run_tells_the_outside_monitor_after_the_last_step():
    """바깥 감시(HEALTHCHECK_URL)는 trader까지 끝난 결과를 받아야 한다. review 직후에 보내던 때는 trader가 죽어도 정상으로 보였다."""
    steps = ("healthcheck", "review", "trader", "track", "monitor")
    echo = "import sys; print('healthcheck', *sys.argv[1:])"
    code, new = _go("daily.ps1", "monitor-log.txt", 200 * 1024, 500, steps=steps, bodies={"healthcheck": echo})
    marks = ["healthcheck start", "review 단계 실행", "trader 단계 실행", "track 단계 실행", "monitor 단계 실행",
             "healthcheck ok --note review=0 trader=0 track=0 monitor=0"]
    at = [new.find(m) for m in marks]
    assert code == 0 and -1 not in at and at == sorted(at), (code, at, new)
    dead = "import sys; print('trader 단계 실행'); sys.exit(3)"         # trader가 실패로 끝난 날
    code, new = _go("daily.ps1", "monitor-log.txt", 200 * 1024, 500, steps=steps, bodies={"healthcheck": echo, "trader": dead})
    assert code == 1 and "healthcheck fail --note review=0 trader=3 track=0 monitor=0" in new and "healthcheck ok" not in new, (code, new)
    assert new.find("monitor 단계 실행") < new.find("healthcheck fail")     # 실패해도 남은 단계는 돌고, 신호는 맨 끝에 간다


def test_daily_run_sends_the_tax_notice_without_making_it_a_step():
    """12월 세금 알림(ledger.py --notify)은 텔레그램을 켠 실행에서만, 모든 단계 뒤·바깥 신호 앞에 돈다. 실패해도 그날 실행은 성공이다."""
    steps = ("healthcheck", "review", "trader", "track", "monitor", "ledger")
    echo = "import sys; print('healthcheck', *sys.argv[1:])"
    led = "import sys; print('ledger', *sys.argv[1:]); sys.exit(3)"
    code, new = _go("daily.ps1", "monitor-log.txt", 200 * 1024, 500, "-Telegram", steps=steps, bodies={"healthcheck": echo, "ledger": led})
    at = [new.find(m) for m in ("monitor 단계 실행", "ledger --notify", "healthcheck ok --note review=0 trader=0 track=0 monitor=0")]
    assert code == 0 and -1 not in at and at == sorted(at), (code, at, new)
    code, new = _go("daily.ps1", "monitor-log.txt", 200 * 1024, 500, steps=steps, bodies={"healthcheck": echo, "ledger": led})
    assert code == 0 and "ledger --notify" not in new, (code, new)          # 텔레그램 없이 돌리면 알림도 없다
    code, new = _go("daily.ps1", "monitor-log.txt", 200 * 1024, 500, "-Telegram", steps=steps[:-1], bodies={"healthcheck": echo})
    assert code == 0 and "healthcheck ok" in new, (code, new)               # ledger.py가 없는 옛 폴더에서도 그대로 돈다


def test_daily_run_records_the_paper_arms_without_making_it_a_step():
    """페이퍼 병행 기록(paper_arms.py)은 텔레그램을 켜든 끄든, 모든 단계 뒤·바깥 신호 앞에 돈다. 실패해도 그날 실행은 성공이다."""
    steps = ("healthcheck", "review", "trader", "track", "monitor", "paper_arms")
    echo = "import sys; print('healthcheck', *sys.argv[1:])"
    pa = "import sys; print('paper_arms 실행', *sys.argv[1:], '끝'); sys.exit(3)"
    ok = "healthcheck ok --note review=0 trader=0 track=0 monitor=0"
    for args in ((), ("-Telegram",)):
        code, new = _go("daily.ps1", "monitor-log.txt", 200 * 1024, 500, *args, steps=steps, bodies={"healthcheck": echo, "paper_arms": pa})
        at = [new.find(m) for m in ("monitor 단계 실행", "paper_arms 실행 --operating-source 끝", ok)]   # 운영 스크립트와 같은 공개 스냅샷을 읽게 부른다
        assert code == 0 and -1 not in at and at == sorted(at), (code, at, new)
    code, new = _go("daily.ps1", "monitor-log.txt", 200 * 1024, 500, steps=steps[:-1], bodies={"healthcheck": echo})
    assert code == 0 and ok in new and "PAPER ARMS" not in new, (code, new)       # paper_arms.py가 없는 옛 폴더에서도 그대로 돈다


def test_brief_is_logged_when_the_log_is_full():
    code, new = _go("brief.ps1", "brief-log.txt", 200 * 1024, 500, "-Kind", "x", steps=("brief",))
    assert code == 0 and "brief 단계 실행" in new, new


def test_watchdog_leaves_its_trace_when_the_log_is_full():
    code, new = _go("watchdog.ps1", "watchdog-log.txt", 50 * 1024, 200, "-DryRun", shell="powershell", old="old line")
    assert code == 1 and "watchdog: DRYRUN-alert" in new, new              # 점검 흔적이 없는 폴더라 경보 판정이 맞다


if __name__ == "__main__":
    if sys.platform != "win32":
        print("건너뜀: Windows 전용(예약 작업 스크립트)")
    else:
        run(globals(), "예약 작업 기록")
