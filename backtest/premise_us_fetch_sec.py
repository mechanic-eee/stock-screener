#!/usr/bin/env python3
"""premise_us_fetch_sec.py — 전제 검증(미국)용 재무 수집: 계획(premise_us_fetch_plan.py)이 적은 회사들의 SEC 재무 파일
(companyfacts, 회사 하나에 파일 하나)을 받아 캐시 폴더에 쓴다. 이어받기 가능. 표준 라이브러리와 requests 만 쓴다(단독 실행 가능).

  python premise_us_fetch_sec.py --cache <캐시 폴더> --universe <fetch_universe_us.csv> [--have-list <ciks_cached.txt>]
         [--max-files <n>] [--pause 0.3] [--slim] [--no-ticker-table] [--dry-run]

지키는 것
  · 요청 머리말의 User-Agent 는 **환경변수 SEC_USER_AGENT 에서만** 읽는다. 기본값이 없고 파일을 읽지 않는다.
    비어 있으면 한 줄을 찍고 끝낸다(종료 코드 2). 그 값은 어디에도 찍거나 쓰지 않는다.
  · 속도: 요청 사이에 --pause 초를 쉰다(0.25초보다 짧게는 쉬지 않는다 → 초당 4번 이하).
  · **HTTP 403 이나 429 가 오면 그 자리에서 멈춘다.** 오류(시간 초과·5xx·깨진 답)가 다섯 번 이어져도 멈춘다. 다른 길로 다시 시도하지 않는다.
  · 진행 줄에는 **개수와 메가바이트만** 찍는다. 머리말·주소·예외 원문은 찍지 않는다(예외는 유형 이름만 센다).
  · 이미 캐시에 있는 회사(자료 파일 또는 '없음' 표시)는 건너뛴다 → 같은 명령으로 이어받는다. 파일은 임시 이름에 쓴 뒤 바꿔 넣는다.
  · 끝나면 한 줄 요약(상태, 저장한 파일 수, 없음, 남은 수)을 찍고 종료 코드 0.

받는 것
  · https://data.sec.gov/api/xbrl/companyfacts/CIK##########.json — 회사마다 요청 1번.
  · 목록에 CIK 가 비어 있는 종목이 있으면 **첫 요청으로** https://www.sec.gov/files/company_tickers.json (종목코드 → CIK 공개 표)를
    한 번 받아 채운다(--no-ticker-table 로 끌 수 있다). 찾은 회사는 목록 뒤에 붙여 받는다.

캐시 형식(기존 exports/edgar_cache 와 같다 — 기존 읽는 코드가 그대로 읽는다)
  <캐시>/CIK##########.json      SEC 가 준 내용 그대로. --slim 이면 패널·후속 검증이 쓰는 계정만 남긴 것(기존 wopt_edgar_cache 와 같은 모양).
                                 SEC 에 그 회사 파일이 없으면(HTTP 404: 외국 발행인 등) `null`.
  <캐시>/_cik_map_extra.json     이번에 SEC 표에서 찾은 {종목코드: CIK 또는 null}.
  <캐시>/_company_tickers.json   받은 공개 표(다시 받지 않게).
  <캐시>/_fetch_state.json       실행 기록(개수만).

--universe 파일(csv): priority, ticker, cik, n_dates, tickers  (cik 가 빈 줄 = SEC 표에서 찾을 종목). 파일의 줄 순서대로 받는다.
--have-list 파일: 이미 다른 폴더에 있는 회사 번호(줄마다 10자리). 그 회사는 받지 않는다.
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

FACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json"
TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
ENV_UA = "SEC_USER_AGENT"
MIN_PAUSE = 0.25                     # 초당 4번 이하
MAX_CONSEC_ERRORS = 5                # 연달아 이만큼 실패하면 멈춘다(점검·차단)
MAX_PENDING_NOTFOUND = 25            # '없음'이 연달아 이만큼이면 이상으로 보고 멈춘다(그 구간은 캐시에 쓰지 않는다)
STOP_HTTP = {403: "refused_403", 429: "rate_limited_429"}

# --slim 일 때 남기는 계정: 기존 패널의 계정 + 12-22 후보 지표 검증(sigcand_edgar_extract.TAGS)의 계정
SLIM_TAGS = {
    "RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues", "SalesRevenueNet",
    "RevenueFromContractWithCustomerIncludingAssessedTax", "SalesRevenueGoodsNet", "RevenuesNetOfInterestExpense",
    "CostOfGoodsAndServicesSold", "CostOfRevenue", "CostOfGoodsSold", "GrossProfit", "OperatingIncomeLoss",
    "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
    "IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments",
    "NetIncomeLoss", "ProfitLoss", "NetIncomeLossAvailableToCommonStockholdersBasic",
    "InterestExpense", "InterestExpenseDebt", "InterestAndDebtExpense", "InterestExpenseNonoperating", "InterestPaidNet",
    "IncomeTaxExpenseBenefit", "DepreciationDepletionAndAmortization", "DepreciationAndAmortization",
    "DepreciationAmortizationAndAccretionNet", "Depreciation", "ResearchAndDevelopmentExpense",
    "ResearchAndDevelopmentExpenseExcludingAcquiredInProcessCost", "NetCashProvidedByUsedInOperatingActivities",
    "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations", "PaymentsToAcquirePropertyPlantAndEquipment",
    "PaymentsToAcquireProductiveAssets", "PaymentsOfDividends", "PaymentsOfDividendsCommonStock", "PaymentsOfOrdinaryDividends",
    "PaymentsForRepurchaseOfCommonStock", "ProceedsFromIssuanceOfCommonStock", "ProceedsFromIssuanceOrSaleOfEquity",
    "WeightedAverageNumberOfSharesOutstandingBasic", "WeightedAverageNumberOfDilutedSharesOutstanding",
    "Assets", "Liabilities", "StockholdersEquity", "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest",
    "AssetsCurrent", "LiabilitiesCurrent", "RetainedEarningsAccumulatedDeficit", "CashAndCashEquivalentsAtCarryingValue",
    "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents", "Cash", "ShortTermInvestments", "MarketableSecuritiesCurrent",
    "AvailableForSaleSecuritiesDebtSecuritiesCurrent", "AvailableForSaleSecuritiesCurrent", "DebtLongtermAndShorttermCombinedAmount",
    "LongTermDebt", "LongTermDebtNoncurrent", "LongTermDebtCurrent", "DebtCurrent", "ShortTermBorrowings",
    "LongTermDebtAndCapitalLeaseObligations", "LongTermDebtAndCapitalLeaseObligationsCurrent", "LongTermNotesPayable", "NotesPayable",
    "NotesPayableCurrent", "ConvertibleNotesPayable", "ConvertibleDebtNoncurrent", "ConvertibleNotesPayableCurrent", "LineOfCredit",
    "LongTermLineOfCredit", "LinesOfCreditCurrent", "CommonStockSharesOutstanding", "CommonStockSharesIssued", "Goodwill",
    "IntangibleAssetsNetExcludingGoodwill",
}
SLIM_DEI = {"EntityCommonStockSharesOutstanding", "EntityPublicFloat"}

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass
for _name in ("urllib3", "requests"):          # 디버그 로그에 주소가 찍히지 않게 한다
    logging.getLogger(_name).setLevel(logging.ERROR)


class Stop(Exception):
    def __init__(self, why: str):
        super().__init__(why)
        self.why = why


def norm_cik(x) -> str:
    s = str(x or "").strip()
    if not s or s.lower() in ("nan", "none", "null"):
        return ""
    s = s.split(".")[0]
    return s.zfill(10) if s.isdigit() else ""


def slim(cf: dict) -> dict:
    facts = cf.get("facts") or {}
    g, dei = facts.get("us-gaap") or {}, facts.get("dei") or {}
    return {"cik": cf.get("cik"), "entityName": cf.get("entityName"),
            "facts": {"us-gaap": {k: v for k, v in g.items() if k in SLIM_TAGS}, "dei": {k: v for k, v in dei.items() if k in SLIM_DEI}}}


def atomic_write(fp: Path, data: bytes) -> None:
    tmp = fp.with_name(fp.name + ".part")
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        try:
            os.fsync(f.fileno())
        except OSError:
            pass
    os.replace(tmp, fp)


class Client:
    """요청 한 번마다 센다. 머리말은 이 객체 안에만 있고 밖으로 내보내지 않는다."""

    def __init__(self, ua: str, pause: float):
        import requests

        self._s = requests.Session()
        self._h = {"User-Agent": ua, "Accept-Encoding": "gzip, deflate"}
        self.pause = max(float(pause), MIN_PAUSE)
        self.requests = 0
        self.errors: dict[str, int] = {}
        self._consec = 0

    def get(self, url: str) -> tuple[str, bytes]:
        """('ok', 내용) | ('notfound', b'') | ('error', b''). 멈춰야 하면 Stop 을 던진다."""
        self.requests += 1
        tag, body, stop = None, b"", None
        try:
            r = self._s.get(url, headers=self._h, timeout=60)
            code = int(r.status_code)
            if code in STOP_HTTP:
                stop = STOP_HTTP[code]
            elif code == 200:
                body = r.content
            elif code == 404:
                tag = "notfound"
            else:
                tag = f"HTTP{code}"
        except Exception as e:  # noqa: BLE001 — 유형 이름만 남긴다(원문에는 주소가 들어 있다)
            tag = type(e).__name__
        time.sleep(self.pause)
        if stop:
            raise Stop(stop)
        if tag is None:
            return "ok", body                  # 내용이 멀쩡한지는 부르는 쪽이 확인하고 note_ok() 를 부른다
        if tag == "notfound":
            self._consec = 0
            return "notfound", b""
        self.note_error(tag)
        return "error", b""

    def note_ok(self) -> None:
        self._consec = 0

    def note_error(self, tag: str) -> None:
        self.errors[tag] = self.errors.get(tag, 0) + 1
        self._consec += 1
        if self._consec >= MAX_CONSEC_ERRORS:
            raise Stop("errors")


def read_universe(path: Path) -> tuple[list[str], list[str]]:
    """(받을 CIK 목록 — 파일의 줄 순서, CIK 가 비어 있는 종목코드 목록)."""
    with open(path, encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    ciks, nocik = [], []
    for r in rows:
        c = norm_cik(r.get("cik"))
        if c:
            ciks.append(c)
        else:
            t = (r.get("ticker") or "").strip().upper()
            if t:
                nocik.append(t)
    return list(dict.fromkeys(ciks)), list(dict.fromkeys(nocik))


def read_have(path: Path | None) -> set[str]:
    if path is None or not Path(path).exists():
        return set()
    return {c for c in (norm_cik(x) for x in Path(path).read_text(encoding="utf-8").split()) if c}


def load_json(fp: Path, default):
    try:
        return json.loads(fp.read_text(encoding="utf-8")) if fp.exists() else default
    except Exception:  # noqa: BLE001
        return default


def todo_of(ciks: list[str], cache: Path, have: set[str]) -> list[str]:
    return [c for c in ciks if c not in have and not (cache / f"CIK{c}.json").exists()]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cache", required=True, help="받은 것을 쓰는 폴더(기존 캐시와 같은 파일 이름)")
    ap.add_argument("--universe", required=True, help="premise_us_fetch_plan.py 가 만든 fetch_universe_us.csv")
    ap.add_argument("--have-list", default=None, help="이미 다른 곳에 있는 회사 번호 목록(ciks_cached.txt)")
    ap.add_argument("--max-files", type=int, default=0, help="이번 실행에서 보낼 회사 파일 요청 수의 상한(0 = 전부)")
    ap.add_argument("--pause", type=float, default=0.3, help="요청 사이에 쉬는 초(0.25보다 짧게는 쉬지 않는다)")
    ap.add_argument("--slim", action="store_true", help="패널이 쓰는 계정만 남겨 저장한다(파일 하나 약 0.15 MB)")
    ap.add_argument("--no-ticker-table", action="store_true", help="CIK 가 비어 있는 종목을 SEC 표에서 찾지 않는다")
    ap.add_argument("--dry-run", action="store_true", help="요청을 보내지 않고 몇 개를 받을지만 센다(환경변수가 없어도 된다)")
    args = ap.parse_args()
    cache = Path(args.cache)
    ciks, nocik = read_universe(Path(args.universe))
    have = read_have(args.have_list)
    extra = load_json(cache / "_cik_map_extra.json", {})
    extra = extra if isinstance(extra, dict) else {}
    resolved = [norm_cik(v) for t, v in extra.items() if t in set(nocik) and norm_cik(v)]
    unresolved = [t for t in nocik if t not in extra]
    want_table = bool(unresolved) and not args.no_ticker_table
    todo = todo_of(list(dict.fromkeys(ciks + resolved)), cache, have)
    limit = args.max_files if args.max_files and args.max_files > 0 else 10 ** 9
    if args.dry_run:
        n_now = min(len(todo), limit)
        print(f"dry-run: 받을 회사 파일 {len(todo)}개 (목록 {len(ciks)}개 가운데 이미 있는 것 {len(ciks) - len(todo_of(ciks, cache, have))}개는 건너뜀) · "
              f"CIK 없는 종목 {len(unresolved)}개{' → 첫 요청으로 SEC 종목 표 1번, 찾으면 그만큼 더 받는다' if want_table else ''} · "
              f"이번 실행의 요청 {n_now + (1 if want_table else 0)}번 ~ 최대 {min(len(todo) + len(unresolved), limit) + (1 if want_table else 0)}번 · "
              f"쉬는 간격 {max(args.pause, MIN_PAUSE):.2f}초 · 저장 방식 {'slim' if args.slim else 'full'}")
        return 0
    ua = (os.environ.get(ENV_UA) or "").strip()
    if not ua:
        print(f"요약: 상태=no_user_agent 요청 0 · 환경변수 {ENV_UA} 가 비어 있다(값을 넣고 다시 실행)")
        return 2
    cache.mkdir(parents=True, exist_ok=True)
    cl = Client(ua, args.pause)
    del ua
    n = {"saved": 0, "notfound": 0, "failed": 0, "table": 0, "resolved": 0}
    mb = 0.0
    pending: list[Path] = []
    status, t0, last_print = "done", time.time(), time.time()
    sent_files = 0

    def flush_pending() -> None:
        for fp in pending:
            atomic_write(fp, b"null")
        pending.clear()

    def progress(force: bool = False) -> None:
        nonlocal last_print
        if force or sent_files % 50 == 0 or time.time() - last_print > 60:
            last_print = time.time()
            print(f"  진행 {sent_files}/{min(len(todo), limit)} · 저장 {n['saved']} ({mb:.1f} MB) · 없음 {n['notfound']} · 실패 {n['failed']} · "
                  f"{time.time() - t0:.0f}s", flush=True)

    try:
        if want_table:
            tfp = cache / "_company_tickers.json"
            table = load_json(tfp, None)
            if table is None:
                kind, body = cl.get(TICKERS_URL)
                n["table"] = 1
                if kind == "ok":
                    try:
                        table = json.loads(body.decode("utf-8"))
                        if not isinstance(table, dict):
                            raise ValueError("table")
                        atomic_write(tfp, body)
                        cl.note_ok()
                    except Exception:  # noqa: BLE001
                        table = None
                        cl.note_error("BadJSON")
            if isinstance(table, dict):
                t2c = {}
                for v in table.values():
                    if isinstance(v, dict) and v.get("ticker") and v.get("cik_str") is not None:
                        t2c.setdefault(str(v["ticker"]).upper(), norm_cik(v["cik_str"]))
                for t in unresolved:
                    c = t2c.get(t) or t2c.get(t.replace(".", "-")) or ""
                    extra[t] = c or None
                    if c:
                        n["resolved"] += 1
                atomic_write(cache / "_cik_map_extra.json", json.dumps(extra, ensure_ascii=False, indent=0).encode("utf-8"))
                resolved = [norm_cik(v) for t, v in extra.items() if t in set(nocik) and norm_cik(v)]
                todo = todo_of(list(dict.fromkeys(ciks + resolved)), cache, have)
        for cik in todo:
            if sent_files >= limit:
                raise Stop("limit")
            fp = cache / f"CIK{cik}.json"
            kind, body = cl.get(FACTS_URL.format(cik=cik))
            sent_files += 1
            if kind == "ok":
                try:
                    cf = json.loads(body.decode("utf-8"))
                    good = isinstance(cf, dict) and isinstance(cf.get("facts"), dict)
                except Exception:  # noqa: BLE001
                    cf, good = None, False
                if not good:
                    n["failed"] += 1                   # 캐시에 쓰지 않는다 → 다음 실행에서 다시 묻는다
                    cl.note_error("BadJSON")
                else:
                    cl.note_ok()
                    flush_pending()                     # 앞선 '없음'은 정상 응답이었다
                    out = json.dumps(slim(cf), ensure_ascii=False).encode("utf-8") if args.slim else body
                    atomic_write(fp, out)
                    n["saved"] += 1
                    mb += len(out) / 1e6
            elif kind == "notfound":
                n["notfound"] += 1
                pending.append(fp)
                if len(pending) >= MAX_PENDING_NOTFOUND:
                    n["notfound"] -= len(pending)
                    pending.clear()                     # 이 구간의 '없음'은 믿지 않는다 — 캐시에 쓰지 않고 멈춘다
                    raise Stop("suspicious_not_found")
            else:
                n["failed"] += 1
            progress()
        flush_pending()
    except Stop as s:
        status = s.why
        if status != "suspicious_not_found":
            flush_pending()
    except KeyboardInterrupt:
        status = "interrupted"
        flush_pending()
    except Exception as e:  # noqa: BLE001 — 원문을 찍지 않는다
        status = f"crashed:{type(e).__name__}"
    left = len(todo_of(list(dict.fromkeys(ciks + resolved)), cache, have))
    left_tickers = len([t for t in nocik if t not in extra])
    state_fp = cache / "_fetch_state.json"
    state = load_json(state_fp, {"requests_total": 0, "runs": []})
    if not isinstance(state, dict) or "runs" not in state:
        state = {"requests_total": 0, "runs": []}
    state["requests_total"] = int(state.get("requests_total", 0)) + cl.requests
    state["runs"].append({"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "status": status, "requests": cl.requests, **n, "mb": round(mb, 1),
                          "errors": cl.errors, "left": left, "tickers_unresolved": left_tickers, "slim": bool(args.slim),
                          "seconds": round(time.time() - t0, 1)})
    try:
        atomic_write(state_fp, json.dumps(state, ensure_ascii=False, indent=1).encode("utf-8"))
    except Exception:  # noqa: BLE001
        pass
    print(f"요약: 상태={status} · 요청 {cl.requests} · 저장 {n['saved']} ({mb:.1f} MB) · 없음 {n['notfound']} · 실패 {n['failed']} · "
          f"오류 유형 {cl.errors} · SEC 표에서 찾은 종목 {n['resolved']} · 남은 회사 파일 {left} · CIK 를 아직 못 찾은 종목 {left_tickers}")
    return 0


if __name__ == "__main__":
    try:
        rc = main()
    except SystemExit:
        raise
    except BaseException as e:  # noqa: BLE001 — 어떤 경우에도 예외 원문(주소·머리말)을 찍지 않는다
        print(f"요약: 상태=crashed:{type(e).__name__}")
        rc = 1
    sys.exit(rc)
