"""바깥 감시(healthchecks.io 같은 dead-man 서비스)에 일일 점검의 시작과 끝을 알린다.

    python scripts/healthcheck.py start
    python scripts/healthcheck.py ok   --note "review=0 trader=0 track=0 monitor=0"
    python scripts/healthcheck.py fail --note "review=0 trader=1 track=0 monitor=0"

왜 따로 있나: 예전에는 review.py가 텔레그램 전송 직후에 신호를 보냈다. 그 뒤에 도는 trader(손절·익절 점검)가 멈추거나 죽어도
바깥에서는 정상으로 보였다. 이제 daily.ps1이 맨 처음에 start, 모든 단계가 끝난 뒤에 ok/fail을 보낸다. 시작만 오고 끝이 안 오면
감시 서비스가 '끝나지 않음'으로, 아무것도 안 오면 'PC가 꺼져 있었음'으로 알린다.

- .env의 HEALTHCHECK_URL이 비어 있으면 아무것도 하지 않는다(선택 기능).
- 언제나 종료 코드 0: 감시 서비스가 안 닿는다고 일일 점검이 실패가 되면 안 된다.
- 보내는 것은 주소와 --note(단계 이름·종료 코드)뿐이다. 보유 종목·금액·계좌 같은 개인 정보는 보내지 않는다.
- 주소는 화면·기록에 찍지 않는다 — 주소를 아는 사람은 누구나 신호를 보낼 수 있다.
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path
from typing import Callable, Optional

ROOT = Path(__file__).resolve().parents[1]
SUFFIX = {"start": "/start", "ok": "", "fail": "/fail"}     # healthchecks.io의 신호 주소 규칙
TRIES, WAIT_SEC, TIMEOUT_SEC, NOTE_MAX = 2, 3.0, 10.0, 1000


def _post(url: str, data: bytes, timeout: float) -> int:
    import requests

    return requests.post(url, data=data, timeout=timeout).status_code


def ping(kind: str, note: str = "", *, url: Optional[str] = None, post: Callable[[str, bytes, float], int] = _post,
         sleep: Callable[[float], None] = time.sleep) -> str:
    """신호 한 번. 결과는 "off"(주소 없음) | "bad-url" | "sent" | "failed" — 예외를 던지지 않는다."""
    url = (os.getenv("HEALTHCHECK_URL", "") if url is None else url).strip().rstrip("/")
    if not url:
        return "off"
    if kind not in SUFFIX or not url.lower().startswith(("https://", "http://")):
        return "bad-url"
    for i in range(TRIES):
        try:
            if 200 <= post(url + SUFFIX[kind], note.encode("utf-8")[:NOTE_MAX], TIMEOUT_SEC) < 300:
                return "sent"
        except Exception:  # noqa: BLE001 — 예외 문구에 주소가 들어 있다. 찍지 않고 버린다
            pass
        if i + 1 < TRIES:
            sleep(WAIT_SEC)
    return "failed"


SAID = {"off": "healthcheck: not configured (HEALTHCHECK_URL is empty) - skipped",
        "bad-url": "healthcheck: HEALTHCHECK_URL is not a http(s) address - skipped",
        "sent": "healthcheck: sent ({kind})",
        "failed": "healthcheck: could not reach the monitor ({kind}) - the daily run goes on"}


def main(argv: Optional[list[str]] = None, **how) -> int:
    """``how``: 시험이 전송·대기 함수를 바꿔 끼울 때 쓴다(ping의 post·sleep)."""
    ap = argparse.ArgumentParser(description="바깥 감시에 일일 점검의 시작·끝을 알린다(.env의 HEALTHCHECK_URL)")
    ap.add_argument("kind", choices=sorted(SUFFIX))
    ap.add_argument("--note", default="", help="단계 이름과 종료 코드. 개인 정보를 넣지 않는다")
    a = ap.parse_args(argv)
    try:
        from dotenv import load_dotenv

        load_dotenv(ROOT / ".env")
    except Exception:  # noqa: BLE001
        pass
    print(SAID[ping(a.kind, a.note, **how)].format(kind=a.kind))
    return 0


if __name__ == "__main__":
    sys.exit(main())
