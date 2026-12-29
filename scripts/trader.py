"""trader.py — 보유 출구 규칙(손절·익절) 점검·감시·주문 CLI. 계약: docs/trading-architecture.md §5.

  python scripts/trader.py status [--ping]
  python scripts/trader.py daily  [--dry-run] [--telegram]
  python scripts/trader.py watch  [--interval 15] [--telegram]
  python scripts/trader.py arm    --ticker U --kind stop|tp [--confirm-immediate] [--confirm-live]
  python scripts/trader.py disarm --ticker U [--kind stop|tp]
  python scripts/trader.py kill on|off [--reason "..."]
  python scripts/trader.py sync   [--apply]
  python scripts/trader.py order  --ticker U --market US --side sell --qty 10 [--limit 44.5 | --market-order]
                                  [--when now|next_open|close] [--stop 40] [--yes]
  python scripts/trader.py orders [--open] [--days 14]
  python scripts/trader.py protect [--ticker U] [--cancel]   서버 보호주문 상태(--cancel: 걷어내기)
  python scripts/trader.py broker-check                      증권사 연결 확인(읽기만)
  python scripts/trader.py equity                            오늘 계좌 평가액을 자산 곡선에 기록(daily가 끝에 스스로 한다)

기본은 페이퍼(실제 주문 없음). --telegram 없이는 표준출력만. 종료 코드: 0 정상 / 1 실행 오류 / 2 설정 오류.
"""
from __future__ import annotations

import argparse
import os
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

from screener.trading import service  # noqa: E402
from screener.trading.config import MODE_BADGE  # noqa: E402
from screener.trading.ticks import fmt_price  # noqa: E402


def _print_notifier(text: str) -> bool:
    print("\n" + text)
    return True


def _telegram_notifier(text: str) -> bool:
    from screener.notify.telegram import send_message

    ok = send_message(text)
    if not (os.environ.get("TELEGRAM_BOT_TOKEN") and os.environ.get("TELEGRAM_CHAT_ID")):
        return True         # 미설정이면 화면에 찍힌 것으로 끝(대기열에 계속 쌓지 않는다)
    print("telegram: " + ("sent" if ok else "FAILED (다음 점검에서 다시 보냅니다)"))
    return ok


def _fail(r: dict) -> int:
    for e in r.get("errors") or ["알 수 없는 오류"]:
        print(f"❌ {e}")
    for w in r.get("warnings") or []:
        print(f"   {w}")
    if r.get("needs_confirm") is True:
        print("   → 확인했으면 --confirm-immediate 를 붙여 다시 실행하세요.")
    if r.get("needs_confirm_live"):
        print("   → 실제 돈으로 자동 매도됩니다. 동의하면 --confirm-live 를 붙여 다시 실행하세요.")
    return 1


def _key(ticker: str, market: str | None = None) -> str:
    """장부에서 티커를 찾아 'US:U' 키로. 두 시장에 같은 티커가 있으면 --market으로 구분."""
    t = ticker.strip().upper()
    eng = service.make_engine()
    hits = [k for k in (f"{h.get('market')}:{h.get('ticker')}" for h in eng.store.read_book().holdings)
            if k.split(":", 1)[1].upper() == t and (market is None or k.startswith(market))]
    if len(hits) != 1:
        raise SystemExit(f"❌ 장부에서 {t} 를 {'찾을 수 없습니다' if not hits else '특정할 수 없습니다(--market 지정)'}")
    return hits[0]


def cmd_status(a) -> int:
    s = service.status(ping=a.ping)
    if "mode" not in s:
        return _fail(s)
    k, w, d = s["kill"], s["watch"], s["last_daily"]
    print(f"모드      {s['mode_label']}")
    print(f"증권사    {s['broker']['name']} — {'OK' if s['broker']['ok'] else '사용 불가'} · {s['broker']['message']}")
    print(f"킬 스위치 {'🛑 켜짐 ' + (k.get('reason') or '') if k.get('on') else '꺼짐'}")
    print(f"마지막 점검 {d['at'] + ('' if d['ok'] else ' (오류)') if d else '없음'}")
    print(f"실시간 감시 {'실행 중 (pid ' + str(w['pid']) + ')' if w['running'] else '중지 — 장중(touch) 규칙은 감시가 돌 때만 바로 동작'}")
    for m, x in s["session"].items():
        print(f"{m} 정규장  {'열림' if x['open'] else '닫힘'} · 다음 개장 {x['next']}")
    print(f"장부      {s['book_path']}")
    for x in s["config_warnings"]:
        print(f"⚠️ {x}")
    for x in s["config_errors"]:
        print(f"❌ 설정 오류: {x}")
    return 2 if s["config_errors"] else 0


def _print_daily(r: dict) -> None:
    for h in r.get("holdings", []):
        px = fmt_price(h["key"][:2], h["close"]) if h["close"] else "—"
        print(f"  {h['key']:<11} {h['name'][:12]:<12} 종가 {px} ({h['bar_date'] or '—'}) | {h['text']}")


def cmd_daily(a) -> int:
    code = _daily(a)
    if not a.dry_run:
        _record_equity_quietly()        # 자산 곡선 기록: 여기서 무슨 일이 나도 점검의 출력과 종료 코드는 그대로다
    return code


def _daily(a) -> int:
    r = service.run_daily(dry_run=a.dry_run, notifier=_telegram_notifier if a.telegram else _print_notifier)
    print(f"=== 트레이딩 점검 {'(점검만 — 아무것도 바꾸지 않음) ' if a.dry_run else ''}{r.get('mode', '')} {r.get('at', '')} ===")
    _print_daily(r)
    if a.dry_run:
        print(f"\n알림이 나갔을 사건 {len(r.get('events', []))}건:")
        for e in r.get("events", []):
            print(f"  • {e['text']}")
        print(f"냈을 주문 {len(r.get('orders', []))}건:")
        for o in r.get("orders", []):
            print(f"  • {_order_line(o)}")
    elif not r.get("events") and r.get("ok"):
        print("새 트리거·주문·체결 없음")
    if r.get("skipped"):
        print("⏭ " + "; ".join(r["errors"]))
        return 1
    if not r.get("ok"):
        return _fail(r)
    return 2 if r.get("config_errors") else 0


def _equity_line(r: dict) -> str:
    row = r["row"]
    left = f" · 불완전({'; '.join(row['incomplete'])}): 수익률 계산에서 건너뜁니다" if row["incomplete"] else ""
    if r.get("written") is False:
        left = " · " + "; ".join(r.get("warnings") or ["앞서 적은 기록을 그대로 두었습니다"])
    return f"자산 기록 {row['date']} {MODE_BADGE.get(row['mode'], row['mode'])} {row['total_krw']:,.0f}원 (${row['total_usd']:,.0f}){left}"


def _record_equity_quietly() -> None:
    """성공하면 표준출력에 한 줄, 실패하면 표준오류에 한 줄. 예외를 밖으로 내보내지 않는다."""
    try:
        r = service.record_equity()
        if r.get("ok"):
            print(_equity_line(r))
        else:
            print("자산 기록 실패(점검 결과와 무관): " + "; ".join(r.get("errors") or ["알 수 없는 오류"]), file=sys.stderr)
    except Exception as e:  # noqa: BLE001 — 기록은 덤이다. 점검을 실패로 만들지 않는다
        try:
            print(f"자산 기록 실패(점검 결과와 무관): {e.__class__.__name__}", file=sys.stderr)
        except Exception:  # noqa: BLE001
            pass


def cmd_equity(a) -> int:
    r = service.record_equity()
    if not r["ok"]:
        return _fail(r)
    print("✅ " + _equity_line(r))
    return 0


def cmd_watch(a) -> int:
    st = service.status()
    if st.get("config_errors"):
        return cmd_status(argparse.Namespace(ping=False))
    print("실시간 감시 시작 — Ctrl+C로 종료. 정규장이 닫히면 스스로 끝납니다.")
    r = service.run_watch(a.interval, notifier=_telegram_notifier if a.telegram else _print_notifier)
    print(f"감시 종료 (틱 {r.get('ticks', 0)}회)")
    return 0 if r["ok"] else _fail(r)


def cmd_arm(a) -> int:
    r = service.arm_rule(_key(a.ticker, a.market), a.kind, confirm_immediate=a.confirm_immediate, confirm_live=a.confirm_live)
    if not r["ok"]:
        return _fail(r)
    print(f"✅ {a.ticker} {'손절' if a.kind == 'stop' else '익절'} 자동 매도 승인"
          + ("" if r["armed"] else " (이미 같은 가격으로 승인되어 있음)"))
    for x in r["warnings"] + r["notes"]:
        print(f"   {x}")
    _print_protection(r["protection"])
    return 0


def _print_protection(p: dict, name: str = "") -> None:
    if not p["supported"]:
        if name:
            print(f"  {name:<11} 이 증권사 연결은 서버 보호주문을 지원하지 않습니다")
        return
    print(f"  {name or '서버 보호':<11} [{p['status']}] {p['detail']}")
    for o in p["orders"]:
        f = lambda v: "—" if v is None else f"{v:,g}"     # noqa: E731
        print(f"      {o['qty']}주 · 손절 {f(o['stop'])}(지정가 {f(o['stop_limit'])}) · 익절 {f(o['tp'])} · 만료 {o['expires']}")


def cmd_protect(a) -> int:
    key = _key(a.ticker, a.market) if a.ticker else None
    if a.cancel:
        r = service.cancel_protection(key)
        for k in r.get("cancelled", []):
            print(f"✅ {k} 서버 보호주문 취소 — 다시 쓰려면 재승인하세요")
        if r["ok"] and not r["cancelled"]:
            print("걸려 있는 서버 보호주문이 없습니다")
        return 0 if r["ok"] else _fail(r)
    r = service.protection(key)
    if not r["ok"]:
        return _fail(r)
    for k, p in r["protection"].items():
        _print_protection(p, k)
    return 0


def cmd_broker_check(a) -> int:
    r = service.broker_check()
    rep = r.get("report")
    for k, v in (rep.items() if isinstance(rep, dict) else [("결과", rep)] if rep else []):
        print(f"  {k}: {v}")
    if r["ok"]:
        print("✅ 연결 확인됨(주문은 내지 않았습니다)")
        return 0
    _fail(r)
    return 2 if service.status().get("config_errors") else 1


def cmd_disarm(a) -> int:
    r = service.disarm_rule(_key(a.ticker, a.market), a.kind)
    if not r["ok"]:
        return _fail(r)
    print(f"✅ {a.ticker} 알림만으로 전환")
    for x in r["events"]:
        print(f"   {x}")
    return 0


def cmd_kill(a) -> int:
    r = service.set_kill(a.state == "on", a.reason, register=True)
    if not r["ok"]:
        return _fail(r)
    print("🛑 킬 스위치 켬 — 새 주문을 내지 않습니다(알림은 계속)" if a.state == "on" else "킬 스위치 끔")
    for w in r["warnings"]:
        print(f"⚠️ {w}")
    return 0


def cmd_sync(a) -> int:
    r = service.sync_apply() if a.apply else service.sync_preview()
    if not r["ok"]:
        return _fail(r)
    if r.get("supported") is False:
        print(r["message"])
        return 0
    rows = r.get("applied" if a.apply else "diffs", [])
    print(("반영" if a.apply else "차이") + f" {len(rows)}건")
    for d in rows:
        if d["kind"] == "split":
            print(f"  {d['key']} 분할·병합 감지: 1주 → {d['factor']:g}주. 손절가·익절가도 환산되고 자동 매도는 재승인이 필요합니다")
        print(f"  {d['key']} [{d['kind']}] 장부 {d['book']} → 증권사 {d['broker']}")
    return 0


def _order_line(o: dict) -> str:
    px = fmt_price(o["market"], o["limit_price"]) if o["limit_price"] else "시장가"
    fill = f" · 체결 {o['filled_qty']}주 @ {fmt_price(o['market'], o['avg_fill_price'])}" if o["filled_qty"] else ""
    if o["kind"] == "protect":
        f = lambda v: "—" if v is None else fmt_price(o["market"], v)     # noqa: E731
        return (f"{o['at'][:16]} {o['market']}:{o['ticker']} 서버 보호주문 {o['qty']}주 손절 {f(o['stop_trigger'])} · "
                f"익절 {f(o['tp_trigger'])} · 만료 {o['expires']} [{o['status']}{' ' + o['leg'] if o['leg'] else ''}]{fill}")
    return (f"{o['at'][:16]} {o['market']}:{o['ticker']} {o['kind']} {o['side']} {o['qty']}주 {px} "
            f"{o['when']}({o['session']}) [{o['status']}]{fill}")


def cmd_order(a) -> int:
    payload = {"market": a.market, "ticker": a.ticker, "side": a.side, "qty": a.qty, "when": a.when, "stop": a.stop,
               "order_type": "market" if a.market_order else "limit", "limit_price": a.limit}
    pv = service.preview_order(payload)
    if not pv["ok"]:
        return _fail(pv)
    r = pv["request"]
    est = fmt_price(a.market, pv["est_notional"]) if pv["est_notional"] else "—"
    print(f"{service.status()['mode_label']} {r['side']} {a.market}:{r['ticker']} {r['qty']}주 "
          f"{fmt_price(a.market, r['limit_price']) if r['limit_price'] else '시장가'} {r['when']} · 예상 금액 {est}")
    for x in pv["needs_confirm"] + pv["warnings"]:
        print(f"   {x}")
    if pv["sizing"] and pv["sizing"].get("ok"):
        print(f"   권장 수량(리스크 기준) {pv['sizing']['shares']}주")
    if not a.yes:
        print("검토만 했습니다 — 실제로 내려면 --yes 를 붙이세요.")
        return 0
    res = service.submit_order(payload, confirm=True, client_id=uuid.uuid4().hex)
    if not res["ok"]:
        return _fail(res)
    print(f"✅ {res['message']}: {_order_line(res['order'])}\n   key={res['order']['key']}")
    return 0


def cmd_orders(a) -> int:
    rows = service.orders(days=a.days, open_only=a.open)
    for o in rows:
        print(_order_line(o))
    if not rows:
        print("주문 없음")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    def add(name, fn):
        p = sub.add_parser(name)
        p.set_defaults(fn=fn)
        return p

    add("status", cmd_status).add_argument("--ping", action="store_true", help="증권사 연결 확인(네트워크)")
    p = add("daily", cmd_daily)
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--telegram", action="store_true")
    p = add("watch", cmd_watch)
    p.add_argument("--interval", type=float, default=None)
    p.add_argument("--telegram", action="store_true")
    for name, fn in (("arm", cmd_arm), ("disarm", cmd_disarm)):
        p = add(name, fn)
        p.add_argument("--ticker", required=True)
        p.add_argument("--market", choices=["KR", "US"])
        p.add_argument("--kind", choices=["stop", "tp"], required=name == "arm")
        if name == "arm":
            p.add_argument("--confirm-immediate", action="store_true", help="즉시 발동 경고를 확인했음")
            p.add_argument("--confirm-live", action="store_true", help="실전 자동 매도에 동의")
    p = add("kill", cmd_kill)
    p.add_argument("state", choices=["on", "off"])
    p.add_argument("--reason", default="")
    add("sync", cmd_sync).add_argument("--apply", action="store_true")
    p = add("order", cmd_order)
    p.add_argument("--ticker", required=True)
    p.add_argument("--market", choices=["KR", "US"], required=True)
    p.add_argument("--side", choices=["buy", "sell"], required=True)
    p.add_argument("--qty", type=int, required=True)
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--limit", type=float)
    g.add_argument("--market-order", action="store_true")
    p.add_argument("--when", choices=["now", "next_open", "close"], default="now",
                   help="now=지금(정규장) · next_open=다음 정규장용(토스 미국은 접수 즉시 유효) · close=종가 지정가(LOC, 미국)")
    p.add_argument("--stop", type=float, help="매수 시 손절가(권장 수량 계산)")
    p.add_argument("--yes", action="store_true")
    p = add("protect", cmd_protect)
    p.add_argument("--ticker")
    p.add_argument("--market", choices=["KR", "US"])
    p.add_argument("--cancel", action="store_true", help="서버에 걸린 보호주문을 취소(규칙은 멈춤)")
    add("broker-check", cmd_broker_check)
    add("equity", cmd_equity)
    p = add("orders", cmd_orders)
    p.add_argument("--open", action="store_true")
    p.add_argument("--days", type=int, default=14)
    a = ap.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    raise SystemExit(main())
