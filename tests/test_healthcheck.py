"""바깥 감시 신호(scripts/healthcheck.py) — 네트워크 0.  python tests/test_healthcheck.py

전송 함수만 가짜로 바꾼다. 주소는 지어낸 값이다."""
from __future__ import annotations

import contextlib
import io
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _trading_helpers import ROOT, run  # noqa: E402

sys.path.insert(0, str(ROOT / "scripts"))
import healthcheck as H  # noqa: E402

URL = "https://hc.example/ping/11111111-2222-3333-4444-555555555555"


class Net:
    """보낸 요청을 적고, 정해 둔 응답(상태 코드 또는 예외)을 차례로 돌려준다. 다 쓰면 200."""

    def __init__(self, *answers):
        self.sent, self.answers, self.slept = [], list(answers), []

    def post(self, url, data, timeout):
        self.sent.append((url, data, timeout))
        a = self.answers.pop(0) if self.answers else 200
        if isinstance(a, Exception):
            raise a
        return a


def go(kind, note="", url=URL, net=None):
    net = net or Net()
    return H.ping(kind, note, url=url, post=net.post, sleep=net.slept.append), net


def test_start_ok_and_fail_go_to_their_own_addresses():
    for kind, tail in (("start", "/start"), ("ok", ""), ("fail", "/fail")):
        how, net = go(kind, "review=0 trader=1")
        assert how == "sent" and net.sent == [(URL + tail, b"review=0 trader=1", H.TIMEOUT_SEC)], (kind, net.sent)
    how, net = go("ok", url=URL + "/ ")                 # 끝의 빗금·공백은 사용자가 붙여 넣다 생긴다
    assert how == "sent" and net.sent[0][0] == URL
    how, net = go("fail", "가" * 5000)                  # 긴 메모는 잘라 보낸다
    assert how == "sent" and len(net.sent[0][1]) == H.NOTE_MAX


def test_nothing_is_sent_without_an_address():
    for url in ("", "   "):
        how, net = go("ok", url=url)
        assert how == "off" and net.sent == []
    for url in ("hc.example/ping/x", "ftp://hc.example/x", "javascript:alert(1)"):       # 주소가 아닌 값으로는 나가지 않는다
        how, net = go("ok", url=url)
        assert how == "bad-url" and net.sent == [], url
    how, net = go("done")                               # 모르는 신호
    assert how == "bad-url" and net.sent == []


def test_a_dead_monitor_never_breaks_the_daily_run():
    how, net = go("ok", net=Net(ConnectionError(f"cannot reach {URL}"), 200))
    assert how == "sent" and len(net.sent) == 2 and net.slept == [H.WAIT_SEC]           # 한 번 더 해 본다
    how, net = go("fail", net=Net(500, TimeoutError(URL)))
    assert how == "failed" and len(net.sent) == H.TRIES
    # 명령으로 돌려도: 종료 코드 0, 주소는 어디에도 찍히지 않는다
    old, out, err = os.environ.get("HEALTHCHECK_URL"), io.StringIO(), io.StringIO()
    net = Net(ConnectionError(f"cannot reach {URL}"), RuntimeError(URL))
    os.environ["HEALTHCHECK_URL"] = URL
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = H.main(["fail", "--note", "review=0 trader=1"], post=net.post, sleep=net.slept.append)
    finally:
        os.environ.pop("HEALTHCHECK_URL", None) if old is None else os.environ.__setitem__("HEALTHCHECK_URL", old)
    said = out.getvalue() + err.getvalue()
    assert code == 0 and len(net.sent) == H.TRIES and "could not reach the monitor (fail)" in said, said
    assert "hc.example" not in said and "11111111" not in said, said


def test_review_no_longer_signals_before_the_trader_runs():
    """review.py가 신호를 보내면 그 뒤의 trader가 멈춰도 바깥에서는 정상으로 보인다 — 신호는 daily.ps1의 맨 끝 한 곳에서만 나간다."""
    code = lambda name: (ROOT / "scripts" / name).read_text(encoding="utf-8")      # noqa: E731
    assert 'getenv("HEALTHCHECK_URL"' not in code("review.py") and 'getenv("HEALTHCHECK_URL"' in code("healthcheck.py")
    daily = code("daily.ps1")
    steps = [daily.index(f'"{s}.py"') for s in ("review", "trader", "track", "monitor")]
    assert daily.index("$hc start") < min(steps) and max(steps) < daily.index("$hc $how --note")


if __name__ == "__main__":
    run(globals(), "바깥 감시 신호")
