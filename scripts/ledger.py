"""ledger.py — 실현손익 원장: 한 해의 실현 손익과 해외주식 양도세 어림(참고용).

"올해 실현 얼마?"를 손으로 합산하던 것의 자동화(고도화 ③, 2026-08-09).
연말 절세 결정(이익 실현을 올해 할까 내년 할까 / 손실 통산 여유)이 직결 소비처.

  python scripts/ledger.py                # 가장 최근 귀속 연도
  python scripts/ledger.py --year 2026
  python scripts/ledger.py --fx 1460      # 환율 하나로 전부 계산(건별 결제일 환율을 쓰지 않는다)
  python scripts/ledger.py --notify       # 12월 알림을 텔레그램으로(보내는 날에만, 하루 한 번, 언제나 종료 코드 0)

데이터: ../stock-investing/data/realized_ledger.json (비공개 저장소 정본). 자동 매도는 엔진이, 수동 청산은 decide.py가 적는다.
같은 폴더의 fx_rates.json({"2026-12-30": 1449.5})에 고시 환율을 적으면 시장 환율보다 먼저 쓴다.
계산은 src/screener/tax.py, 규칙과 근사는 docs/세금-원장.md:
- 해외(US) 주식: 건별로 매도는 매도 결제일 환율, 원가는 매수 결제일 환율로 바꾸고 수수료를 뺀다.
  귀속 연도는 결제일. 한 해를 통산 → 기본공제 250만원 → 넘은 금액의 22%(지방세 포함). 손실 이월 없음.
- 국내(KR) 주식: 소액주주 상장주식 양도차익 비과세 — 보여 주기만 하고 세금 계산에서 뺀다.
- 결제일·환율을 모르는 줄은 근사로 계산하고 어느 줄이 왜 근사인지 적는다. 신고는 증권사 자료가 기준.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

from screener import fx as fxmod  # noqa: E402
from screener import tax  # noqa: E402
from screener.trading import market_hours as mh  # noqa: E402
from screener.trading.store import StoreError, atomic_write_text, read_json  # noqa: E402

INVESTING_DATA = ROOT.parent / "stock-investing" / "data"   # 비공개 저장소 — 개인 JSON 정본(2026-09-06)
LEDGER = (INVESTING_DATA / "realized_ledger.json") if (INVESTING_DATA / "realized_ledger.json").exists() \
    else ROOT / "data" / "realized_ledger.json"
EXEMPTION_KRW = tax.EXEMPTION_KRW
TAX_RATE = tax.TAX_RATE
DEFAULT_FX = 1460.0
NOTICE_STATE = "tax_notice_state.json"      # 원장 옆: 12월 알림을 마지막으로 보낸 날


def _summary(trades: list[dict], fx: float, year: int) -> dict:
    """환율 하나로 계산한 연도 요약(옛 호출 형태 — tests/test_recommend.py). 귀속은 결제일 기준이다.

    반환: rows + tax.report의 totals(us_total_usd, us_total_krw, kr_total_krw, taxable_krw,
    est_tax_krw, exemption_left_krw — 음수면 공제를 넘었다 …)."""
    rep = tax.report(trades, year, single_fx=fx)
    return {"rows": rep["rows"], **rep["totals"]}


def _trades(path: Path) -> list:
    """원장의 trades. 파일이 없으면 빈 목록, 읽을 수 없으면 StoreError."""
    data = read_json(path, {"trades": []})
    trades = data.get("trades", []) if isinstance(data, dict) else None
    if not isinstance(trades, list):
        raise StoreError(f"{path.name} 구조가 예상과 다릅니다(trades 목록이 없음)")
    return trades


def _fallback_fx(rates, folder: Path) -> float:
    """결제일 환율을 못 구한 줄에 쓸 환율: 가장 최근 시장 환율 → 장부에 적힌 값 → 1460."""
    if getattr(rates, "latest", None):
        return rates.latest
    try:
        book = json.loads((folder / "holdings.json").read_text(encoding="utf-8"))
        return fxmod.sane(book.get("usdkrw")) or DEFAULT_FX
    except Exception:  # noqa: BLE001
        return DEFAULT_FX


def _report(path: Path, year, today: date, rates=None, single_fx=None) -> dict:
    trades = _trades(path)
    if single_fx is not None:
        return tax.report(trades, year, single_fx=single_fx, today=today)
    rates = rates or fxmod.history(path.parent, asof=today)
    return tax.report(trades, year, fx_on=rates.on, fallback_fx=_fallback_fx(rates, path.parent), today=today)


def _print(rep: dict, today: date) -> None:
    t, year = rep["totals"], rep["year"]
    print(f"📒 실현손익 원장 — {year}년 귀속 (결제일 기준, 참고용)")
    print(f"{'결제일':<9}{'티커':<7}{'수량':>6}  {'손익':>12}  {'수익률':>6}  {'환율 매도/매수':>12}  {'손익(원)':>11}  근사")
    for r in rep["rows"]:
        us = r["market"] == "US"
        gain = tax.usd(r["gain"], sign=True) if us else tax.won(r["gain"], sign=True)
        rate = f"{r['fx_sell']:,.1f}/{r['fx_buy']:,.1f}" if us else "—"
        pct = f"{r['pct']:+.1f}%" if r["pct"] is not None else "—"
        marks = ", ".join(tax.FLAGS[f][0] for f in r["flags"])
        print(f"{r['settle_date']}{'*' if r['settle_estimated'] else ' '} {r['ticker']:<8}{r['qty']:>6g}  {gain:>13}  {pct:>8}  "
              f"{rate:>17}  {tax.won(r['gain_krw'], sign=True):>13}  {marks}")
    if not rep["rows"]:
        print("  (이 해에 귀속되는 매도가 없습니다)")
    print()
    fees = f" (수수료·세금 {tax.usd(t['us_fees_usd'])} 뺌)" if t["us_fees_usd"] else ""
    print(f"해외(US) 합계: {tax.usd(t['us_total_usd'], sign=True)} → {tax.won(t['us_total_krw'], sign=True)}{fees}")
    if t["n_kr"]:
        print(f"국내(KR) 실현: {tax.won(t['kr_total_krw'], sign=True)} (소액주주 비과세 — 세금 계산에서 뺌)")
    print(tax.tax_line(t))
    print("손실은 내년으로 넘어가지 않습니다. 같은 해의 이익과 손실만 서로 상쇄됩니다.")
    dl = rep["deadline"]
    if dl and not dl["passed"]:
        print(f"{year}년 귀속 마감(추정): {dl['label']}, {dl['window']}"
              + (f" · 남은 미국 거래일 {dl['days_left']}일" if year == today.year else "") + " — 증권사마다 다릅니다")
    if rep["approx"]:
        print(f"\n근사로 계산한 줄 {t['n_approx']}건 (* = 결제일 추정):")
        for a in rep["approx"]:
            print(f"  · {a['label']} {a['count']}건 — {a['why']}")
    print("\n알아 둘 점:")
    for n in rep["notes"]:
        print(f"  · {n}")
    others = [str(y) for y in rep["years"] if y != year]
    if others:
        print(f"  · 다른 해의 기록: {', '.join(others)} (--year 로 봅니다)")
    print(rep["disclaimer"])


def _send(text: str) -> bool:
    """텔레그램 전송(review.py와 같은 길: .env → screener.notify.telegram). 실패해도 예외를 내지 않는다."""
    try:
        from dotenv import load_dotenv

        load_dotenv(ROOT / ".env")
    except Exception:  # noqa: BLE001
        pass
    try:
        from screener.notify.telegram import send_message

        return bool(send_message(text))
    except Exception:  # noqa: BLE001
        return False


def notify(path: Path, today: date, send=_send, rates=None, single_fx=None) -> int:
    """12월 알림: 보내는 날에만, 하루 한 번. 무슨 일이 있어도 0(야간 작업을 실패로 만들지 않는다)."""
    try:
        if not tax.notice_due(today):
            print("세금 알림: 오늘은 보내는 날이 아닙니다(12월의 월요일과 귀속 마감 전 마지막 미국 거래일 5일).")
            return 0
        state = path.with_name(NOTICE_STATE)
        last = read_json(state, {})
        if isinstance(last, dict) and last.get("sent") == today.isoformat():
            print("세금 알림: 오늘은 이미 보냈습니다.")
            return 0
        text = tax.december_notice(_report(path, today.year, today, rates, single_fx), today)
        if text and send(text):
            atomic_write_text(state, json.dumps({"sent": today.isoformat()}) + "\n")
            print("세금 알림: 보냈습니다.")
        elif text:
            print("세금 알림: 보내지 못했습니다. 다음 실행에서 다시 보냅니다.")
    except Exception as e:  # noqa: BLE001 — 이유의 종류만 적는다(주소·토큰이 섞일 수 있는 문구는 찍지 않는다)
        print(f"세금 알림: 만들지 못했습니다({e.__class__.__name__}).")
    return 0


def main(argv=None, *, today: date | None = None, send=None, rates=None) -> int:
    """``today``·``send``·``rates``는 시험이 바꿔 끼운다(오늘 날짜, 전송 함수, 환율 이력)."""
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--fx", type=float, default=None, help="이 환율 하나로 전부 계산 (기본: 건별 결제일 환율)")
    ap.add_argument("--year", type=int, default=None, help="귀속 연도 (기본: 기록이 있는 가장 최근 연도)")
    ap.add_argument("--ledger", default=str(LEDGER))
    ap.add_argument("--notify", action="store_true", help="12월 알림을 텔레그램으로(보내는 날에만, 하루 한 번)")
    args = ap.parse_args(argv)
    today = today or datetime.now(mh.TZ["KR"]).date()
    path = Path(args.ledger)
    if args.fx is not None and fxmod.sane(args.fx) is None:
        print("❌ --fx 는 원/달러 환율입니다(예: 1460).")
        return 0 if args.notify else 1
    if args.notify:
        return notify(path, today, send or _send, rates, args.fx)

    if not path.exists():
        print(f"원장이 없습니다: {path}\n매도가 체결되거나 decide.py --action 청산 으로 기록하면 여기서 통산됩니다.")
        return 0
    try:
        rep = _report(path, args.year, today, rates, args.fx)
    except StoreError as e:
        print(f"❌ 원장을 읽을 수 없습니다: {e}")
        return 1
    if not rep["rows"] and not rep["years"]:
        print("원장에 거래가 없습니다.")
        return 0
    _print(rep, today)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
