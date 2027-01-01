#!/usr/bin/env python3
"""premise_fetch_selftest.py — premise_fetch_dart.py 를 **네트워크 없이** 시험한다(가짜 응답). 키를 읽지 않는다.

  python backtest/premise_fetch_selftest.py

확인하는 것
  1. 재무제표 행의 정규화가 운영 함수(screener.fundamentals._dart_report)와 같은 결과를 낸다.
  2. 연결(CFS)이 '자료 없음'이면 별도(OFS)를 다시 묻고, 둘 다 없으면 `[]` 를 쓴다.
  3. 요청 수를 세고 --max-calls 에서 멈춘다. 이어서 돌리면 남은 것만 받는다.
  4. 요청 제한 응답(020)이 오면 그 자리에서 멈춘다.
  5. 예외가 나도 출력에 주소와 키가 찍히지 않는다.
  6. 쓴 캐시를 기존 패널 코드(wopt_oos_panel.DartSource)가 읽어 재무 신호를 만든다.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

import premise_fetch_dart as F  # noqa: E402

FAKE_KEY = "SELFTESTKEY0000000000000000000000000000"


def fake_items(scale: float) -> list[dict]:
    rows = [("ifrs-full_Revenue", "매출액", "CIS", 1000), ("ifrs-full_CostOfSales", "매출원가", "CIS", 600),
            ("ifrs-full_GrossProfit", "매출총이익", "CIS", 400), ("dart_OperatingIncomeLoss", "영업이익", "CIS", 120),
            ("ifrs-full_ProfitLoss", "당기순이익", "CIS", 90), ("ifrs-full_Assets", "자산총계", "BS", 2000),
            ("ifrs-full_CurrentAssets", "유동자산", "BS", 900), ("ifrs-full_CurrentLiabilities", "유동부채", "BS", 500),
            ("ifrs-full_Liabilities", "부채총계", "BS", 800), ("ifrs-full_Equity", "자본총계", "BS", 1200),
            ("ifrs-full_RetainedEarnings", "이익잉여금", "BS", 700),
            ("ifrs-full_CashFlowsFromUsedInOperatingActivities", "영업활동현금흐름", "CF", 150)]
    return [{"account_id": a, "account_nm": n, "sj_div": s, "thstrm_amount": f"{int(v * scale * 1e8):,}",
             "frmtrm_amount": f"{int(v * scale * 0.9e8):,}", "thstrm_add_amount": "", "currency": "KRW"} for a, n, s, v in rows]


class Resp:
    def __init__(self, payload, code=200):
        self._p, self.status_code = payload, code

    def json(self):
        if isinstance(self._p, Exception):
            raise self._p
        return self._p


class FakeSession:
    """corp 별 시나리오. 요청의 params 를 기록한다."""

    def __init__(self, script):
        self.script, self.log = script, []

    def get(self, url, timeout=None, params=None):
        self.log.append((url, dict(params)))
        corp, year, fs = params["corp_code"], int(params["bsns_year"]), params.get("fs_div")
        ep = url.rsplit("/", 1)[1].split(".")[0]
        return self.script(ep, corp, year, fs)


def run(argv: list[str], session: FakeSession) -> tuple[int, str]:
    import requests

    old = requests.Session
    requests.Session = lambda: session          # type: ignore[assignment]
    buf = io.StringIO()
    old_argv = sys.argv
    sys.argv = ["premise_fetch_dart.py", *argv]
    try:
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            rc = F.main()
    finally:
        requests.Session = old                   # type: ignore[assignment]
        sys.argv = old_argv
    return rc, buf.getvalue()


def main() -> int:
    ok = True

    def check(name: str, cond: bool, extra: str = "") -> None:
        nonlocal ok
        ok &= bool(cond)
        print(f"  [{'통과' if cond else '실패'}] {name} {extra}")

    # 1. 정규화가 운영 함수와 같은가
    from screener import fundamentals as fund
    import requests

    items = fake_items(1.0)
    real_get = requests.get
    requests.get = lambda url, params=None, timeout=None: Resp({"status": "000", "list": items})   # type: ignore[assignment]
    try:
        ref = fund._dart_report("x", "00000001", 2023, "11011")
    finally:
        requests.get = real_get                  # type: ignore[assignment]
    check("정규화 == screener.fundamentals._dart_report", F.fs_rows(items) == ref, f"(행 {len(ref)})")

    F.time.sleep = lambda s: None                # 시험에서는 쉬지 않는다
    os.environ["DART_API_KEY"] = FAKE_KEY
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        uni = td / "u.csv"
        uni.write_text("priority,ticker,corp_code,status,n_dates,fs_years,share_years,share_years_prev\n"
                       "1,000001,00000001,listed,50,2022 2023,2023,2022\n"
                       "2,000002,00000002,listed,40,2022 2023,2023,2022\n"
                       "3,000003,00000003,listed,30,2023,2023,\n"
                       "4,000004,,delisted,20,2023,2023,\n", encoding="utf-8")
        cache = td / "cache"

        def script(ep, corp, year, fs):
            if ep == "stockTotqySttus":
                return Resp({"status": "000", "list": [{"se": "보통주", "istc_totqy": "1,000", "stlm_dt": f"{year}-12-31"}]})
            if corp == "00000001":
                return Resp({"status": "000", "list": fake_items(1.0 + (year - 2022) * 0.1)})
            if corp == "00000002":               # 연결 없음 → 별도
                return Resp({"status": "013", "message": "no data"}) if fs == "CFS" else Resp({"status": "000", "list": fake_items(0.5)})
            return Resp({"status": "013", "message": "no data"})      # 00000003: 자료 없음

        rc, out = run(["--cache", str(cache), "--universe", str(uni), "--max-calls", "100", "--dry-run"], FakeSession(script))
        check("dry-run: 요청을 보내지 않고 개수만", rc == 0 and "재무제표 (회사·연도) 5건" in out and "주식수 (회사·연도) 5건" in out and not cache.exists(), out.strip()[:90])
        s = FakeSession(script)
        rc, out = run(["--cache", str(cache), "--universe", str(uni), "--max-calls", "5"], s)
        check("--max-calls 5 에서 멈춤(두 번 물을 여유가 없으면 시작하지 않는다)", rc == 0 and "상태=limit" in out and len(s.log) == 4, f"(보낸 요청 {len(s.log)})")
        s2 = FakeSession(script)
        rc, out = run(["--cache", str(cache), "--universe", str(uni), "--max-calls", "100"], s2)
        files = sorted(p.name for p in cache.glob("*.json") if not p.name.startswith("_"))
        check("이어받기 뒤 상태=done, 남은 것 0", "상태=done" in out and "남은 재무 (회사·연도) 0 · 남은 주식수 0" in out, out.strip().splitlines()[-1][:120])
        check("재무 파일 5개(자료 4 + 빈 것 1)", files == ["00000001_2022.json", "00000001_2023.json", "00000002_2022.json", "00000002_2023.json", "00000003_2023.json"])
        check("자료 없음은 `[]`", (cache / "00000003_2023.json").read_text(encoding="utf-8") == "[]")
        check("주식수 파일 5개", len(list((cache / "shares").glob("*.json"))) == 5)
        total = len(s.log) + len(s2.log)
        # 재무: corp1 2건×1 + corp2 2건×2 + corp3 1건×2 = 8, 주식수 5 → 13
        check("요청 수 합계 = 13 (연결 없음·자료 없음은 2번씩)", total == 13, f"(실제 {total})")
        st = json.loads((cache / "_fetch_state.json").read_text(encoding="utf-8"))
        check("누적 요청 수 기록", st["calls_total"] == total)
        s3 = FakeSession(script)
        rc, out = run(["--cache", str(cache), "--universe", str(uni), "--max-calls", "100"], s3)
        check("다시 돌리면 요청 0", len(s3.log) == 0 and "요청 0" in out)
        check("기록된 요청에 키가 params 로만 들어갔다", all(p.get("crtfc_key") == FAKE_KEY for _, p in s.log + s2.log))

        # 4. 요청 제한
        cache2 = td / "cache2"
        calls = {"n": 0}

        def limited(ep, corp, year, fs):
            calls["n"] += 1
            return Resp({"status": "020", "message": "limit"}) if calls["n"] >= 3 else script(ep, corp, year, fs)

        s4 = FakeSession(limited)
        rc, out = run(["--cache", str(cache2), "--universe", str(uni), "--max-calls", "100"], s4)
        check("상태 020 에서 즉시 멈춤", rc == 0 and "상태=rate_limited" in out and len(s4.log) == 3, f"(보낸 요청 {len(s4.log)})")

        # 5. 예외: 주소와 키가 출력에 없다
        cache3 = td / "cache3"

        def boom(ep, corp, year, fs):
            raise ConnectionError(f"HTTPSConnectionPool: Max retries exceeded with url: /api/{ep}.json?crtfc_key={FAKE_KEY}&corp_code={corp}")

        s5 = FakeSession(boom)
        rc, out = run(["--cache", str(cache3), "--universe", str(uni), "--max-calls", "100"], s5)
        check("예외가 나도 키·주소가 출력에 없다", FAKE_KEY not in out and "http" not in out.lower() and "crtfc" not in out, out.strip().splitlines()[-1][:110])
        check("연속 실패 5번에서 멈춤, 캐시에 아무것도 쓰지 않음", "상태=errors" in out and len(s5.log) == 5 and not list(cache3.glob("0*.json")), f"(보낸 요청 {len(s5.log)})")

        # 6. 기존 패널 코드가 읽는가
        import pandas as pd
        import wopt_oos_panel as W

        W.OPS_DART, W.OWN_DART = cache, td / "none"
        src = W.DartSource("cache")
        src.cmap = {"000001": "00000001", "000002": "00000002"}
        fb = src.bundle("000001", "2024-06-30")
        check("DartSource 가 새 캐시를 읽어 재무 묶음을 만든다", bool(fb.available) and fb.period == "2023-12-31", f"(period {fb.period}, F-score {fb.f_score})")
        del pd
    os.environ.pop("DART_API_KEY", None)
    rc, out = run(["--cache", "x", "--universe", str(ROOT / "README.md"), "--max-calls", "1"], FakeSession(lambda *a: None))
    check("키가 없으면 요청 없이 끝난다", rc == 2 and "no_key" in out)
    print("전체:", "통과" if ok else "실패")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
