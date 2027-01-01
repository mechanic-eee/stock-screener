#!/usr/bin/env python3
"""premise_fetch_dart.py — 전제 검증 2부용 재무 수집: 계획(premise_fetch_plan.py)이 적은 (회사, 회계연도)의 사업보고서 재무제표와
주식수를 공시 시스템(DART OpenAPI)에서 받아 캐시에 쓴다. 이어받기 가능. 표준 라이브러리와 requests 만 쓴다(단독 실행 가능).

  python backtest/premise_fetch_dart.py --cache <캐시 폴더> --universe <fetch_universe.csv> --max-calls <n> [--dry-run]

지키는 것
  · API 키는 **환경변수 DART_API_KEY 에서만** 읽는다. 파일을 읽지 않고, 키를 어디에도 쓰거나 찍지 않는다.
  · 요청을 **한 번 보낼 때마다 센다**(재시도와 별도재무제표 재요청 포함). --max-calls 에 닿으면 멈춘다.
  · 요청 제한 응답(상태 020 또는 HTTP 429)이 **처음 오면 그 자리에서 멈춘다.** 키·권한 오류(010·011·012·901)도 멈춘다.
  · 진행 줄에는 **개수만** 찍는다. 주소(URL)와 예외 원문은 찍지 않는다(주소에 키가 들어 있다). 예외는 유형 이름만 센다.
  · 이미 캐시에 있는 것(자료 파일 또는 '자료 없음' 표시 `[]`)은 건너뛴다 → 같은 명령으로 이어받는다.
  · 끝나면 한 줄 요약(상태, 요청 수, 남은 건수)을 찍고 종료 코드 0.

캐시 형식(기존 exports/dart_cache 와 같다 — backtest/wopt_oos_panel.DartSource 가 그대로 읽는다)
  <캐시>/<회사 고유번호 8자리>_<회계연도>.json   재무제표(사업보고서 11011, 연결 우선·없으면 별도). 행의 목록:
        {account_id, account, sj, thstrm, frmtrm, add, currency}  — screener.fundamentals._dart_report 와 같은 모양.
        자료가 없다는 답(상태 013)을 연결·별도 모두에서 받으면 `[]`.
  <캐시>/shares/<회사 고유번호>_<회계연도>.json   주식의 총수 현황(stockTotqySttus, 사업보고서). 응답의 list 그대로. 없으면 `[]`.
  <캐시>/_fetch_state.json                       누적 요청 수와 실행 기록(개수만).

--universe 파일(csv): priority, ticker, corp_code, status, n_dates, fs_years, share_years, share_years_prev
  (연도는 빈칸으로 나눈 목록). 순서: ① 모든 종목의 재무제표(파일의 줄 순서) ② 주식수 share_years ③ 주식수 share_years_prev.
"""
from __future__ import annotations

import argparse
import csv
import json
import logging
import os
import sys
import time
from pathlib import Path

BASE = "https://opendart.fss.or.kr/api"
REPRT = "11011"                      # 사업보고서
STOP_STATUS = {"020": "rate_limited", "010": "key_error", "011": "key_error", "012": "key_error", "901": "key_error",
               "101": "key_error"}
MAX_CONSEC_ERRORS = 5                # 연달아 이만큼 실패하면 멈춘다(점검·차단)
MAX_PENDING_EMPTY = 40               # '자료 없음'이 연달아 이만큼이면 이상으로 보고 멈춘다(그 구간은 캐시에 쓰지 않는다)

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass
for _name in ("urllib3", "requests"):          # 디버그 로그에 주소가 찍히지 않게 한다
    logging.getLogger(_name).setLevel(logging.ERROR)


def parse_won(s):
    """screener.fundamentals._parse_won 과 같다."""
    if s in (None, "", "-"):
        return None
    try:
        return float(str(s).replace(",", ""))
    except ValueError:
        return None


def fs_rows(items: list) -> list[dict]:
    """screener.fundamentals._dart_report 와 같은 정규화."""
    return [{"account_id": (it.get("account_id") or "").strip(), "account": (it.get("account_nm") or "").strip(),
             "sj": it.get("sj_div"), "thstrm": parse_won(it.get("thstrm_amount")), "frmtrm": parse_won(it.get("frmtrm_amount")),
             "add": parse_won(it.get("thstrm_add_amount")), "currency": (it.get("currency") or "").strip() or None}
            for it in items]


class Stop(Exception):
    def __init__(self, why: str):
        super().__init__(why)
        self.why = why


class Client:
    def __init__(self, key: str, max_calls: int, pause: float):
        import requests

        self._key, self.max_calls, self.pause = key, max_calls, pause
        self._s = requests.Session()
        self.calls = 0
        self.errors: dict[str, int] = {}
        self._consec = 0

    def get(self, endpoint: str, corp: str, year: int, **extra) -> tuple[str, list]:
        """(상태 코드, list). 예외·HTTP 오류는 유형만 세고 ('ERR', []) 를 돌려준다. 멈춰야 하면 Stop 을 던진다."""
        for attempt in range(2):
            if self.calls >= self.max_calls:
                raise Stop("limit")
            self.calls += 1
            tag = None
            try:
                r = self._s.get(f"{BASE}/{endpoint}.json", timeout=30,
                                params={"crtfc_key": self._key, "corp_code": corp, "bsns_year": str(year), "reprt_code": REPRT, **extra})
                if r.status_code == 429:
                    raise Stop("rate_limited")
                if r.status_code != 200:
                    tag = f"HTTP{r.status_code}"
                else:
                    data = r.json()
                    if not isinstance(data, dict):
                        tag = "BadJSON"
            except Stop:
                raise
            except Exception as e:  # noqa: BLE001 — 유형 이름만 남긴다(원문에는 주소와 키가 들어 있다)
                tag = type(e).__name__
            time.sleep(self.pause)
            if tag is None:
                st = str(data.get("status"))
                if st in STOP_STATUS:
                    raise Stop(STOP_STATUS[st])
                if st in ("000", "013"):
                    self._consec = 0
                    return st, (data.get("list") or [])
                tag = f"status{st}"
            self.errors[tag] = self.errors.get(tag, 0) + 1
            self._consec += 1
            if self._consec >= MAX_CONSEC_ERRORS:
                raise Stop("errors")
            time.sleep(2.0)
        return "ERR", []


def read_universe(path: Path) -> list[dict]:
    with open(path, encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    out = []
    for r in rows:
        corp = (r.get("corp_code") or "").strip()
        if not corp or corp.lower() == "nan":
            continue
        corp = corp.split(".")[0].zfill(8)
        ys = lambda k: [int(x) for x in (r.get(k) or "").split()]      # noqa: E731
        out.append({"ticker": r.get("ticker"), "corp": corp, "fs": ys("fs_years"), "sh": ys("share_years"), "sh2": ys("share_years_prev")})
    return out


def tasks_of(uni: list[dict], cache: Path, what: str) -> tuple[list, list]:
    fs = [(u["corp"], y) for u in uni for y in u["fs"] if not (cache / f"{u['corp']}_{y}.json").exists()]
    sh = [(u["corp"], y) for key in ("sh", "sh2") for u in uni for y in u[key] if not (cache / "shares" / f"{u['corp']}_{y}.json").exists()]
    fs = list(dict.fromkeys(fs)) if what in ("all", "fs") else []
    sh = list(dict.fromkeys(sh)) if what in ("all", "shares") else []
    return fs, sh


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cache", required=True, help="받은 것을 쓰는 폴더(기존 캐시 형식)")
    ap.add_argument("--universe", required=True, help="premise_fetch_plan.py 가 만든 fetch_universe.csv")
    ap.add_argument("--max-calls", type=int, required=True, help="이번 실행에서 보낼 요청 수의 상한")
    ap.add_argument("--what", choices=["all", "fs", "shares"], default="all")
    ap.add_argument("--pause", type=float, default=0.12, help="요청 사이에 쉬는 초")
    ap.add_argument("--dry-run", action="store_true", help="요청을 보내지 않고 몇 번 보낼지만 센다(키가 없어도 된다)")
    args = ap.parse_args()
    cache = Path(args.cache)
    uni = read_universe(Path(args.universe))
    fs, sh = tasks_of(uni, cache, args.what)
    if args.dry_run:
        print(f"dry-run: 종목 {len(uni)} · 재무제표 (회사·연도) {len(fs)}건 → 요청 {len(fs)} ~ {2 * len(fs)}번 · "
              f"주식수 (회사·연도) {len(sh)}건 → 요청 {len(sh)}번 · 합계 {len(fs) + len(sh)} ~ {2 * len(fs) + len(sh)}번 "
              f"(상한 --max-calls {args.max_calls})")
        return 0
    key = (os.environ.get("DART_API_KEY") or "").strip()
    if not key:
        print("요약: 상태=no_key 요청 0 · 환경변수 DART_API_KEY 가 없다")
        return 2
    cache.mkdir(parents=True, exist_ok=True)
    (cache / "shares").mkdir(exist_ok=True)
    cl = Client(key, args.max_calls, args.pause)
    n = {"fs_saved": 0, "fs_empty": 0, "fs_failed": 0, "sh_saved": 0, "sh_empty": 0, "sh_failed": 0}
    pending: list[Path] = []
    status, t0 = "done", time.time()
    done_fs = done_sh = 0

    def flush_pending() -> None:
        for fp in pending:
            fp.write_text("[]", encoding="utf-8")
        pending.clear()

    def note_empty(fp: Path) -> None:
        pending.append(fp)
        if len(pending) >= MAX_PENDING_EMPTY:
            pending.clear()                       # 이 구간의 '자료 없음'은 믿지 않는다 — 캐시에 쓰지 않고 멈춘다
            raise Stop("suspicious_empty")

    def progress(force: bool = False) -> None:
        if force or cl.calls % 200 < 2:
            print(f"  요청 {cl.calls}/{args.max_calls} · 재무 저장 {n['fs_saved']} 없음 {n['fs_empty']} 실패 {n['fs_failed']} · "
                  f"주식수 저장 {n['sh_saved']} 없음 {n['sh_empty']} 실패 {n['sh_failed']} · {time.time() - t0:.0f}s", flush=True)

    try:
        for corp, year in fs:
            fp = cache / f"{corp}_{year}.json"
            if cl.calls + 2 > cl.max_calls:        # 연결·별도 두 번을 다 물을 여유가 없으면 시작하지 않는다(같은 요청을 두 번 쓰지 않게)
                raise Stop("limit")
            st, items = cl.get("fnlttSinglAcntAll", corp, year, fs_div="CFS")
            if st == "013" or (st == "000" and not items):
                st, items = cl.get("fnlttSinglAcntAll", corp, year, fs_div="OFS")      # 연결이 없으면 별도
            if st == "000" and items:
                flush_pending()
                fp.write_text(json.dumps(fs_rows(items), ensure_ascii=False), encoding="utf-8")
                n["fs_saved"] += 1
            elif st in ("000", "013"):
                n["fs_empty"] += 1
                note_empty(fp)
            else:
                n["fs_failed"] += 1                # 캐시에 쓰지 않는다 → 다음 실행에서 다시 묻는다
            done_fs += 1
            progress()
        flush_pending()
        for corp, year in sh:
            fp = cache / "shares" / f"{corp}_{year}.json"
            st, items = cl.get("stockTotqySttus", corp, year)
            if st == "000" and items:
                flush_pending()
                fp.write_text(json.dumps(items, ensure_ascii=False), encoding="utf-8")
                n["sh_saved"] += 1
            elif st in ("000", "013"):
                n["sh_empty"] += 1
                note_empty(fp)
            else:
                n["sh_failed"] += 1
            done_sh += 1
            progress()
        flush_pending()
    except Stop as s:
        status = s.why
        if status in ("limit", "rate_limited"):
            flush_pending()                        # 여기까지의 '자료 없음'은 정상 응답이었다
    except KeyboardInterrupt:
        status = "interrupted"
    except Exception as e:  # noqa: BLE001 — 원문을 찍지 않는다
        status = f"crashed:{type(e).__name__}"
    fs_left, sh_left = tasks_of(uni, cache, args.what)
    state_fp = cache / "_fetch_state.json"
    try:
        state = json.loads(state_fp.read_text(encoding="utf-8")) if state_fp.exists() else {"calls_total": 0, "runs": []}
    except Exception:  # noqa: BLE001
        state = {"calls_total": 0, "runs": []}
    state["calls_total"] += cl.calls
    state["runs"].append({"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "status": status, "calls": cl.calls, **n, "errors": cl.errors,
                          "fs_left": len(fs_left), "shares_left": len(sh_left), "seconds": round(time.time() - t0, 1)})
    state_fp.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"요약: 상태={status} 요청 {cl.calls} (누적 {state['calls_total']}) · 재무 저장 {n['fs_saved']} 없음 {n['fs_empty']} 실패 {n['fs_failed']} · "
          f"주식수 저장 {n['sh_saved']} 없음 {n['sh_empty']} 실패 {n['sh_failed']} · 오류 유형 {cl.errors} · "
          f"남은 재무 (회사·연도) {len(fs_left)} · 남은 주식수 {len(sh_left)}")
    return 0


if __name__ == "__main__":
    try:
        rc = main()
    except SystemExit:
        raise
    except BaseException as e:  # noqa: BLE001 — 어떤 경우에도 예외 원문(주소·키)을 찍지 않는다
        print(f"요약: 상태=crashed:{type(e).__name__}")
        rc = 1
    sys.exit(rc)
