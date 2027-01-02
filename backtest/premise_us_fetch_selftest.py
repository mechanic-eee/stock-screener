#!/usr/bin/env python3
"""premise_us_fetch_selftest.py — premise_us_fetch_sec.py 를 **네트워크 없이** 시험한다(가짜 응답). 환경변수의 실제 값을 읽지 않는다.

  python premise_us_fetch_selftest.py        (같은 폴더에 premise_us_fetch_sec.py 가 있어야 한다)

확인하는 것
  1. --dry-run 은 환경변수 없이도 개수만 찍고 요청을 보내지 않는다.
  2. 환경변수 SEC_USER_AGENT 가 비어 있으면 한 줄을 찍고 요청 없이 끝난다(종료 코드 2).
  3. 정상 실행: 파일을 기존 이름(CIK##########.json)으로 쓰고, 404 는 `null` 로 남기고, 임시 파일이 남지 않으며, 끝에 한 줄 요약·종료 코드 0.
     모든 요청에 머리말이 실려 가지만 출력·기록 파일 어디에도 그 값이 없다.
  4. 같은 명령으로 다시 돌리면 남은 것만 받는다(이어받기). --max-files 에서 멈춘다.
  5. HTTP 403, 429 가 오면 그 자리에서 멈춘다(그 뒤 요청 0).
  6. 오류가 다섯 번 이어지면 멈춘다. 예외 원문(주소가 든 글)은 출력에 없다.
  7. CIK 가 비어 있는 종목은 첫 요청으로 받은 SEC 표에서 찾아 이어서 받는다.
  8. --slim 은 정해 둔 계정만 남긴다. 요청 사이에 0.25초 이상 쉰다(--pause 를 더 짧게 줘도).
  9. '없음'이 25번 이어지면 이상으로 보고 멈추며 그 구간은 캐시에 쓰지 않는다.
 10. 쓴 파일을 이 연구의 추출 코드(premise_us_facts.extract_facts)가 읽는다(그 파일이 옆에 있을 때만).
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

import premise_us_fetch_sec as F  # noqa: E402

SENTINEL = "SELFTEST-AGENT-VALUE-7f3a91"           # 가짜 머리말 값(출력에 나타나면 안 된다)
SECRET_URL_BIT = "data.sec.gov"


def facts(cik: int) -> dict:
    def unit(v):
        return [{"start": "2019-01-01", "end": "2019-12-31", "val": v, "accn": "0000000000-20-000001", "fy": 2019, "fp": "FY",
                 "form": "10-K", "filed": "2020-02-20"},
                {"start": "2020-01-01", "end": "2020-12-31", "val": v * 1.1, "accn": "0000000000-21-000001", "fy": 2020, "fp": "FY",
                 "form": "10-K", "filed": "2021-02-20"}]

    def inst(v):
        return [{"end": "2019-12-31", "val": v, "accn": "0000000000-20-000001", "fy": 2019, "fp": "FY", "form": "10-K", "filed": "2020-02-20"},
                {"end": "2020-12-31", "val": v * 1.05, "accn": "0000000000-21-000001", "fy": 2020, "fp": "FY", "form": "10-K",
                 "filed": "2021-02-20"}]
    g = {"Revenues": {"units": {"USD": unit(1000.0)}}, "CostOfRevenue": {"units": {"USD": unit(600.0)}},
         "OperatingIncomeLoss": {"units": {"USD": unit(120.0)}}, "NetIncomeLoss": {"units": {"USD": unit(90.0)}},
         "NetCashProvidedByUsedInOperatingActivities": {"units": {"USD": unit(150.0)}}, "Assets": {"units": {"USD": inst(2000.0)}},
         "AssetsCurrent": {"units": {"USD": inst(900.0)}}, "LiabilitiesCurrent": {"units": {"USD": inst(500.0)}},
         "StockholdersEquity": {"units": {"USD": inst(1200.0)}}, "RetainedEarningsAccumulatedDeficit": {"units": {"USD": inst(700.0)}},
         "CommonStockSharesOutstanding": {"units": {"shares": inst(100.0)}}, "SomeUnusedTag": {"units": {"USD": inst(1.0)}}}
    return {"cik": cik, "entityName": f"Test Co {cik}", "facts": {"us-gaap": g, "dei": {"EntityCommonStockSharesOutstanding": {
        "units": {"shares": inst(100.0)}}, "EntityRegistrantName": {"units": {"pure": []}}}}}


class Resp:
    def __init__(self, code=200, payload=None):
        self.status_code = code
        self.content = b"" if payload is None else (payload if isinstance(payload, bytes) else json.dumps(payload).encode("utf-8"))


class FakeSession:
    def __init__(self, script):
        self.script, self.log = script, []

    def get(self, url, headers=None, timeout=None):
        self.log.append((url, dict(headers or {})))
        return self.script(url, len(self.log))


class Sleeps:
    def __init__(self):
        self.calls = []

    def __call__(self, s):
        self.calls.append(float(s))


def run(argv: list[str], session: FakeSession | None, ua: str | None = SENTINEL) -> tuple[int, str, Sleeps]:
    import requests

    old_sess, old_sleep, old_argv, old_env = requests.Session, F.time.sleep, sys.argv, os.environ.get(F.ENV_UA)
    sl = Sleeps()
    requests.Session = (lambda: session) if session is not None else (lambda: (_ for _ in ()).throw(AssertionError("요청이 나가면 안 된다")))
    F.time.sleep = sl
    sys.argv = ["premise_us_fetch_sec.py", *argv]
    if ua is None:
        os.environ.pop(F.ENV_UA, None)
    else:
        os.environ[F.ENV_UA] = ua
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            try:
                rc = F.main()
            except SystemExit as e:
                rc = int(e.code or 0)
    finally:
        requests.Session, F.time.sleep, sys.argv = old_sess, old_sleep, old_argv
        if old_env is None:
            os.environ.pop(F.ENV_UA, None)
        else:
            os.environ[F.ENV_UA] = old_env
    return rc, buf.getvalue(), sl


def cik_of(url: str) -> str:
    return url.rsplit("CIK", 1)[1][:10]


def write_universe(fp: Path, ciks: list[str], nocik: list[str] = ()) -> None:
    lines = ["priority,ticker,cik,n_dates,tickers"]
    for i, c in enumerate(ciks, 1):
        lines.append(f"{i},T{i},{c},100,T{i}")
    for j, t in enumerate(nocik, len(ciks) + 1):
        lines.append(f"{j},{t},,50,{t}")
    fp.write_text("\n".join(lines) + "\n", encoding="utf-8")


def clean(out: str, tmp: Path) -> None:
    assert SENTINEL not in out, "머리말 값이 출력에 나타났다"
    assert "User-Agent" not in out and "https://" not in out and SECRET_URL_BIT not in out, "머리말 이름이나 주소가 출력에 나타났다"
    for p in tmp.rglob("*"):
        if p.is_file():
            assert SENTINEL.encode() not in p.read_bytes(), f"머리말 값이 파일에 쓰였다: {p.name}"
            assert not p.name.endswith(".part"), f"임시 파일이 남았다: {p.name}"


def main() -> int:
    checks = []

    def ok(name: str, cond: bool, note: str = "") -> None:
        checks.append((name, bool(cond), note))
        print(f"  {'통과' if cond else '실패'}  {name}{(' — ' + note) if note else ''}", flush=True)

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        ciks = [f"{i:010d}" for i in range(1, 7)]
        uni = tmp / "u.csv"
        write_universe(uni, ciks)
        have = tmp / "have.txt"
        have.write_text("0000000006\n", encoding="utf-8")

        # 1. dry-run (환경변수 없음, 요청 없음)
        c1 = tmp / "c1"
        rc, out, _ = run(["--cache", str(c1), "--universe", str(uni), "--have-list", str(have), "--dry-run"], None, ua=None)
        ok("dry-run: 요청 없이 개수만", rc == 0 and "받을 회사 파일 5개" in out and not c1.exists(), out.strip()[:80])

        # 2. 환경변수 없음
        rc, out, _ = run(["--cache", str(c1), "--universe", str(uni)], None, ua=None)
        ok("환경변수가 비면 한 줄 찍고 끝(종료 코드 2)", rc == 2 and out.count("\n") == 1 and "no_user_agent" in out and not c1.exists())
        rc, out, _ = run(["--cache", str(c1), "--universe", str(uni)], None, ua="   ")
        ok("빈칸뿐인 값도 같다", rc == 2 and "no_user_agent" in out)

        # 3. 정상 실행 (4번 회사는 404)
        def script_ok(url, i):
            c = cik_of(url)
            return Resp(404) if c == "0000000004" else Resp(200, facts(int(c)))
        s = FakeSession(script_ok)
        rc, out, sl = run(["--cache", str(c1), "--universe", str(uni), "--have-list", str(have), "--pause", "0.01"], s)
        files = sorted(p.name for p in c1.glob("CIK*.json"))
        last = out.strip().splitlines()[-1]
        ok("정상: 5번 요청, 종료 코드 0, 끝줄이 요약", rc == 0 and len(s.log) == 5 and last.startswith("요약: 상태=done"), last[:90])
        ok("정상: 파일 이름·내용", files == [f"CIK{c}.json" for c in ciks[:5]]
           and json.loads((c1 / "CIK0000000001.json").read_text(encoding="utf-8"))["cik"] == 1
           and (c1 / "CIK0000000004.json").read_text(encoding="utf-8") == "null")
        ok("정상: 요약의 개수(저장 4 · 없음 1 · 남은 0)", "저장 4" in last and "없음 1" in last and "남은 회사 파일 0" in last)
        ok("모든 요청에 머리말이 실렸다", all(h.get("User-Agent") == SENTINEL for _, h in s.log))
        ok("요청마다 0.25초 이상 쉰다(--pause 0.01 을 줘도)", len(sl.calls) == 5 and min(sl.calls) >= 0.25)
        clean(out, tmp)
        ok("출력·파일에 머리말 값·주소 없음, 임시 파일 없음", True)
        st = json.loads((c1 / "_fetch_state.json").read_text(encoding="utf-8"))
        ok("실행 기록은 개수뿐", st["requests_total"] == 5 and st["runs"][-1]["saved"] == 4)

        # 4. 이어받기와 --max-files
        s = FakeSession(script_ok)
        rc, out, _ = run(["--cache", str(c1), "--universe", str(uni), "--have-list", str(have)], s)
        ok("이어받기: 다시 돌리면 요청 0", rc == 0 and len(s.log) == 0 and "남은 회사 파일 0" in out)
        c2 = tmp / "c2"
        s = FakeSession(script_ok)
        rc, out, _ = run(["--cache", str(c2), "--universe", str(uni), "--max-files", "2"], s)
        ok("--max-files 2: 2번 요청하고 멈춤", rc == 0 and len(s.log) == 2 and "상태=limit" in out and "남은 회사 파일 4" in out)
        s = FakeSession(script_ok)
        rc, out, _ = run(["--cache", str(c2), "--universe", str(uni)], s)
        ok("이어받기: 남은 4개만", rc == 0 and len(s.log) == 4 and [cik_of(u) for u, _ in s.log] == ciks[2:] and "상태=done" in out)
        clean(out, tmp)

        # 5. 403, 429
        for code, word in ((403, "refused_403"), (429, "rate_limited_429")):
            cx = tmp / f"c{code}"
            s = FakeSession(lambda url, i, code=code: Resp(code) if i == 3 else Resp(200, facts(int(cik_of(url)))))
            rc, out, _ = run(["--cache", str(cx), "--universe", str(uni)], s)
            ok(f"HTTP {code}: 세 번째에서 바로 멈춤", rc == 0 and len(s.log) == 3 and f"상태={word}" in out
               and len(list(cx.glob("CIK*.json"))) == 2 and "남은 회사 파일 4" in out)
            clean(out, tmp)

        # 6. 오류 다섯 번
        def script_err(url, i):
            raise ConnectionError(f"failed to reach https://{SECRET_URL_BIT}/x with agent {SENTINEL}")
        ce = tmp / "ce"
        s = FakeSession(script_err)
        rc, out, _ = run(["--cache", str(ce), "--universe", str(uni)], s)
        ok("오류 5번이면 멈춤, 쓴 파일 없음", rc == 0 and len(s.log) == 5 and "상태=errors" in out and not list(ce.glob("CIK*.json"))
           and "ConnectionError" in out)
        clean(out, tmp)
        cb = tmp / "cb"
        s = FakeSession(lambda url, i: Resp(200, b"<html>busy</html>") if i % 2 else Resp(500))
        rc, out, _ = run(["--cache", str(cb), "--universe", str(uni)], s)
        ok("깨진 답·5xx 도 오류로 세고 쓰지 않는다", rc == 0 and "상태=errors" in out and not list(cb.glob("CIK*.json")))
        clean(out, tmp)

        # 7. CIK 없는 종목: 첫 요청이 SEC 표
        u2 = tmp / "u2.csv"
        write_universe(u2, ciks[:2], nocik=["AAA", "BBB", "ZZZ"])
        table = {"0": {"cik_str": 11, "ticker": "AAA", "title": "A"}, "1": {"cik_str": 2, "ticker": "BBB", "title": "B"}}

        def script_tbl(url, i):
            if url.endswith("company_tickers.json"):
                return Resp(200, table)
            return Resp(200, facts(int(cik_of(url))))
        ct = tmp / "ct"
        s = FakeSession(script_tbl)
        rc, out, _ = run(["--cache", str(ct), "--universe", str(u2)], s)
        got = sorted(p.name for p in ct.glob("CIK*.json"))
        ex = json.loads((ct / "_cik_map_extra.json").read_text(encoding="utf-8"))
        ok("첫 요청이 종목 표", s.log[0][0].endswith("company_tickers.json") and len(s.log) == 4)
        ok("찾은 회사를 이어서 받는다(이미 목록에 있는 회사는 한 번만)", got == ["CIK0000000001.json", "CIK0000000002.json", "CIK0000000011.json"]
           and ex == {"AAA": "0000000011", "BBB": "0000000002", "ZZZ": None} and "찾은 종목 2" in out)
        s = FakeSession(script_tbl)
        rc, out, _ = run(["--cache", str(ct), "--universe", str(u2)], s)
        ok("다시 돌리면 표도 다시 받지 않는다", len(s.log) == 0)
        s = FakeSession(script_tbl)
        cn = tmp / "cn"
        rc, out, _ = run(["--cache", str(cn), "--universe", str(u2), "--no-ticker-table"], s)
        ok("--no-ticker-table: 표를 받지 않는다", len(s.log) == 2 and "못 찾은 종목 3" in out)
        clean(out, tmp)

        # 8. --slim
        cs = tmp / "cs"
        s = FakeSession(script_ok)
        rc, out, _ = run(["--cache", str(cs), "--universe", str(uni), "--slim", "--max-files", "1"], s)
        sj = json.loads((cs / "CIK0000000001.json").read_text(encoding="utf-8"))
        ok("--slim: 정해 둔 계정만", "SomeUnusedTag" not in sj["facts"]["us-gaap"] and "Assets" in sj["facts"]["us-gaap"]
           and list(sj["facts"]["dei"]) == ["EntityCommonStockSharesOutstanding"] and sj["entityName"] == "Test Co 1")

        # 9. '없음'이 이어지면
        many = [f"{i:010d}" for i in range(100, 140)]
        u3 = tmp / "u3.csv"
        write_universe(u3, many)
        c9 = tmp / "c9"
        s = FakeSession(lambda url, i: Resp(404))
        rc, out, _ = run(["--cache", str(c9), "--universe", str(u3)], s)
        ok("'없음' 25번이면 멈추고 그 구간은 쓰지 않는다", rc == 0 and len(s.log) == 25 and "상태=suspicious_not_found" in out
           and not list(c9.glob("CIK*.json")) and "남은 회사 파일 40" in out)
        clean(out, tmp)

        # 10. 연구의 추출 코드가 읽는다
        try:
            import premise_us_facts as PF
        except Exception:  # noqa: BLE001 — 단독 사본에는 그 파일이 없다
            PF = None
        if PF is not None:
            rows = PF.extract_facts(json.loads((c1 / "CIK0000000001.json").read_text(encoding="utf-8")), "0000000001")
            tags = {r[1] for r in rows}
            ok("추출 코드가 읽는다", len(rows) >= 20 and {"Assets", "Revenues", "NetIncomeLoss"} <= tags, f"{len(rows)}행")
        else:
            print("  건너뜀  추출 코드(premise_us_facts.py)가 옆에 없다", flush=True)

    bad = [c for c in checks if not c[1]]
    print(f"self-test: {len(checks) - len(bad)}/{len(checks)} 통과")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
