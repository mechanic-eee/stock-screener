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


def _go(script: str, log: str, limit: int, keep: int, *args: str, shell: str = "pwsh", old: str = "옛 기록", steps=()) -> tuple[int, str]:
    """한도를 넘은 옛 기록이 있는 상태에서 script를 실행한다 → (종료 코드, 새 기록). 옛 기록은 마지막 keep줄만 남아야 한다."""
    n = limit // 10
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
        scripts, path = Path(d) / "app/scripts", Path(d) / "stock-investing" / log
        scripts.mkdir(parents=True)
        path.parent.mkdir()
        shutil.copyfile(ROOT / "scripts" / script, scripts / script)
        for s in steps:
            (scripts / f"{s}.py").write_text(f"print('{s} 단계 실행')", encoding="utf-8")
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
