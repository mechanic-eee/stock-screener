"""equity.py — 자산 곡선: 쌓인 계좌 평가액의 수익률·낙폭·지수 비교를 글로 보고, 예전 기록을 되살린다. (docs/자산-곡선.md)

  python scripts/equity.py report [--usd] [--with-backfill] [--no-index]
  python scripts/equity.py backfill --repo <일지 저장소> [--path data/account_state.json] [--dry-run]
  python scripts/equity.py flow list
  python scripts/equity.py flow add --date 2026-12-29 (--krw 1000000 | --usd 700) [--note "월급"]    입금은 +, 출금은 −
  python scripts/equity.py flow remove --id <id>

기록은 scripts/trader.py daily(매일 21시)가 한다. 지금 한 번 적으려면 python scripts/trader.py equity.
읽고 쓰는 파일은 지금 모드(페이퍼·실전)의 것이다. 종료 코드: 0 정상 / 1 오류.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

from screener import equity as E  # noqa: E402
from screener.trading import market_hours as mh  # noqa: E402
from screener.trading import service  # noqa: E402

INDEX_KO = {"kospi": "KOSPI", "sp500": "S&P 500"}


def _fail(errors) -> int:
    for e in errors or ["알 수 없는 오류"]:
        print(f"❌ {e}")
    return 1


def _pct(v, sign: bool = True) -> str:
    return "—" if v is None else f"{v * 100:{'+' if sign else ''}.1f}%"


def _day(iso) -> str:
    return f"{int(iso[5:7])}/{int(iso[8:10])}" if iso else "—"


def _metric(m: dict, text: str = "") -> str:
    """값이 없으면 이유를 보여 준다(숫자를 지어내지 않는다)."""
    return f"— ({m['reason']})" if m["value"] is None else text or _pct(m["value"])


def report_lines(rep: dict, cur: str = E.KRW) -> list[str]:
    """report()의 결과를 사람이 읽는 줄로. 화면의 숫자와 같은 dict에서 나온다."""
    d, m, last = rep["days"], rep["metrics"][cur], rep["last"]
    out = [f"기록 {d['all']}일 (계산에 쓴 날 {d['usable']} · 불완전 {d['incomplete']} · 되살린 기록 {d['backfill']})"]
    if last:
        krw = "—" if last["total_krw"] is None else f"{last['total_krw']:,.0f}원"
        out.append(f"계좌 평가액        {krw} (${last['total_usd']:,.0f}) · {_day(last['date'])} 기록"
                   + (f" · 환율 {last['fx']:,.0f}" if last["fx"] else "")
                   + (" · 되살린 기록" if last["kind"] == E.BACKFILL else "")
                   + (f" · 불완전: {'; '.join(last['incomplete'])}" if last["incomplete"] else ""))
    out.append(f"[{'원화' if cur == E.KRW else '달러'} 기준]")
    p = m["period_return"]
    out.append("기간 수익률        " + _metric(p, p["value"] is not None and f"{_pct(p['value'])} ({_day(p['from'])}~{_day(p['to'])}, {p['days']}일, 입출금 제외)"))
    w = m["money_weighted"]
    out.append("금액가중 수익률    " + _metric(w, w["value"] is not None and f"{_pct(w['value'])} ({'연환산' if w['annualized'] else '기간 전체, 연환산 아님'})"))
    for name, v in m["vs"].items():
        out.append(f"{INDEX_KO[name]} 대비".ljust(15) + _metric(v, v["value"] is not None and
                   f"{v['value'] * 100:+.1f}%p (계좌 {_pct(v['account'])} · 지수 {_pct(v['index'])}, {_day(v['from'])}~{_day(v['to'])})"))
    x = m["max_drawdown"]
    if x["value"]:
        tail = f"{_day(x['recovered'])} 회복" if x["recovered"] else "아직 회복 전"
        out.append(f"최대 낙폭          {_pct(x['value'])} ({_day(x['peak'])} 고점 → {_day(x['trough'])} 저점, {tail})")
    else:
        out.append("최대 낙폭          " + _metric(x, "없음"))
    out.append("현재 낙폭          " + _metric(m["current_drawdown"]))
    for key, ko in (("best", "가장 좋았던 구간"), ("worst", "가장 나빴던 구간")):
        b = m[key]
        out.append(f"{ko}   " + _metric(b, b["value"] is not None and f"{_pct(b['value'])} ({_day(b['from'])}~{_day(b['to'])})"))
    out.append("연환산 변동성      " + _metric(m["volatility"], _pct(m["volatility"]["value"], sign=False)))
    if rep["flows"]:
        out.append(f"입출금 {len(rep['flows'])}건")
        out += [f"  {f['date']}  {_money(f)}  {f['note']}".rstrip() + (f"  ({f['why']})" if f["why"] else "") + f"  id={f['id']}" for f in rep["flows"]]
    if rep["hints"]:
        out.append("입출금이었는지 확인할 것")
        out += [f"  • {h['text']}" for h in rep["hints"]]
    out += [f"※ {n}" for n in rep["notes"]]
    return out


def _money(f: dict) -> str:
    parts = ([f"{f['krw']:+,.0f}원"] if f["krw"] else []) + ([f"{'+' if f['usd'] > 0 else '-'}${abs(f['usd']):,.2f}"] if f["usd"] else [])
    return " ".join(parts)


def cmd_report(a) -> int:
    cfg = service.deps.config()
    off = {"kospi": [], "sp500": [], "usdkrw": []} if a.no_index else {}
    rep = E.report(cfg.equity_path, cfg.flows_path, mode=cfg.mode, include_backfill=a.with_backfill, index_timeout=60.0, **off)
    if not rep["ok"]:
        return _fail(rep["errors"])
    print(f"=== 자산 곡선 {cfg.badge} ===")
    if not rep["days"]["all"]:
        print("아직 기록이 없습니다. 매일 21시 점검이 한 줄씩 쌓습니다. 지금 적으려면: python scripts/trader.py equity")
        return 0
    print("\n".join(report_lines(rep, E.USD if a.usd else E.KRW)))
    return 0


def cmd_backfill(a) -> int:
    cfg = service.deps.config()
    got = E.backfill_from_git(a.repo, a.path)
    if not got["ok"]:
        return _fail(got["errors"])
    rows = got["rows"]
    if not rows:
        print(f"{a.path} 의 git 이력에서 되살릴 날을 찾지 못했습니다(커밋 {got['commits']}개).")
        return 0
    print(f"git 이력 {got['commits']}개 커밋에서 {len(rows)}일을 찾았습니다: {rows[0]['date']} ~ {rows[-1]['date']}"
          + (f" (읽지 못한 커밋 {got['skipped']}개)" if got["skipped"] else ""))
    if a.dry_run:
        for r in rows:
            print(f"  {r['date']}  ${r['total_usd']:,.0f}" + ("  불완전" if r["incomplete"] else ""))
        print("미리보기만 했습니다. 아무것도 적지 않았습니다.")
        return 0
    try:
        res = E.save_rows(cfg.equity_path, rows, overwrite=False, lock_timeout=cfg.lock_timeout_sec)
    except (E.StoreError, ValueError) as e:
        return _fail([str(e)])
    print(f"{cfg.badge} {cfg.equity_path.name}: 새로 {res['added']}일, 고쳐 쓴 되살린 기록 {res['replaced']}일, "
          f"이미 기록이 있어 그대로 둔 날 {res['kept']}일")
    print("되살린 날은 현금이 손으로 적은 값이고 입출금을 몰라, 곡선에는 점선으로 그리고 수익률 계산에서는 뺍니다.")
    return 0


def cmd_flow(a) -> int:
    cfg = service.deps.config()
    if a.what == "add":
        today = mh.local_date("KR", service.deps.clock())
        r = E.add_flow(cfg.flows_path, a.date, krw=a.krw or 0, usd=a.usd or 0, note=a.note, today=today, lock_timeout=cfg.lock_timeout_sec)
        if not r["ok"]:
            return _fail(r["errors"])
        f = {"usd": 0, **r["flow"]}
        print(f"✅ {cfg.badge} {f['date']} {_money(f)} 기록 (id={f['id']})")
        return 0
    if a.what == "remove":
        r = E.remove_flow(cfg.flows_path, a.id, lock_timeout=cfg.lock_timeout_sec)
        if not r["ok"]:
            return _fail(r["errors"])
        print("✅ 지웠습니다" if r["removed"] else "그 id의 입출금 기록이 없습니다")
        return 0 if r["removed"] else 1
    try:
        flows = E.list_flows(cfg.flows_path)
    except E.StoreError as e:
        return _fail([str(e)])
    for f in flows:
        print(f"{f['date']}  {_money(f)}  {f['note']}".rstrip() + f"  id={f['id']}")
    if not flows:
        print("입출금 기록 없음")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("report")
    p.set_defaults(fn=cmd_report)
    p.add_argument("--usd", action="store_true", help="달러 기준으로")
    p.add_argument("--with-backfill", action="store_true", help="되살린 기록도 수익률 계산에 넣는다(부정확)")
    p.add_argument("--no-index", action="store_true", help="지수를 받지 않는다(네트워크 없음)")
    p = sub.add_parser("backfill")
    p.set_defaults(fn=cmd_backfill)
    p.add_argument("--repo", required=True, help="account_state.json의 이력이 있는 git 저장소")
    p.add_argument("--path", default="data/account_state.json", help="저장소 안의 파일 경로")
    p.add_argument("--dry-run", action="store_true")
    p = sub.add_parser("flow")
    p.set_defaults(fn=cmd_flow)
    fs = p.add_subparsers(dest="what", required=True)
    fs.add_parser("list")
    q = fs.add_parser("add")
    q.add_argument("--date", required=True, help="YYYY-MM-DD. 밤 9시 기록 뒤에 넣은 돈은 다음 날 날짜로")
    g = q.add_mutually_exclusive_group(required=True)
    g.add_argument("--krw", type=float, help="원. 입금 +, 출금 −")
    g.add_argument("--usd", type=float, help="달러. 그날 기록의 환율로 환산한다")
    q.add_argument("--note", default="")
    fs.add_parser("remove").add_argument("--id", required=True)
    a = ap.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    raise SystemExit(main())
