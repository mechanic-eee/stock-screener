"""review.py — 개인 보유종목 '규율 대시보드' (매일 줏을 거·버릴 거를 *규칙으로* 판정).

핵심 철학: 없는 타이밍 신호를 지어내지 않는다(백테스트서 타이밍은 기각 —
off_lows t-5.5). 대신 **내가 이미 정해둔 규칙이 오늘 걸렸는지**를 본다:
손절거리·손절선 미설정·점수랭킹 강등·위험공시(DART/EDGAR)·손실·테마 집중·
계획된 추가(2차 트랜치 등). '추가(줏기)'는 매일 딥 추격이 아니라 *미리 계획된
추가*만 알리며, 청산검토(🔴) 플래그가 있으면 **억제**한다(물타기 방지).

  python scripts/review.py                 # 콘솔 대시보드
  python scripts/review.py --telegram      # 요약을 텔레그램으로 (daily.ps1 21:00, 2026-09-24까지 08:10)
  python scripts/review.py --no-rank       # 스냅샷 랭킹 조회 생략(빠름)

데이터: ../stock-investing/data/holdings.json (비공개 저장소 정본; 옛 data/holdings.json 폴백). monitor/track 헬퍼 재사용.
견고성(멀티에이전트 감사 2026-07-22 반영): 종목별 오류 격리·손상 입력에도
--telegram이면 반드시 하트비트 1회 전송(monitor는 --no-heartbeat라 review가 유일한 맥박).
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
import alert_memory as amem  # 이미 알린 경고는 주 1회만 다시  # noqa: E402
import monitor  # reuse _distress / _edgar_filings / _filter_new_filings  # noqa: E402
import track  # reuse _current_price / _fmt  # noqa: E402

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

try:
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).resolve().parent.parent / ".env")
except Exception:
    pass

ROOT = Path(__file__).resolve().parents[1]
INVESTING_DATA = ROOT.parent / "stock-investing" / "data"   # 비공개 저장소 — 개인 JSON 정본(2026-09-06)
HOLDINGS = (INVESTING_DATA / "holdings.json") if (INVESTING_DATA / "holdings.json").exists() \
    else ROOT / "data" / "holdings.json"
# review 전용 EDGAR seen — monitor와 파일을 공유하면 먼저 도는 monitor가 신규
# accession을 소비해 review가 '이미 본 것'으로 걸러버린다(감사 finding 1/22).
_SEEN_PATH = ROOT / "data" / "review_edgar_seen.json"
# 일일 맥박의 증거. '전송 성공' 직후에만 쓴다 — 워치독은 트랜스크립트(파이썬 실행 전에
# 이미 생김)가 아니라 이 파일로 "폰에 도착했다"를 판정한다(시스템-평가 2026-09-05 P0-3).
_HEARTBEAT_PATH = ROOT / "data" / "last_heartbeat.json"
# 계좌 수준 상태(히트·보유수·신규 차단) — recommend.py가 읽어 체크리스트 헤더에 표시.
_STATE_PATH = HOLDINGS.parent / "account_state.json"   # holdings 옆(비공개 저장소) — recommend는 PORTFOLIO.parent로 읽음
# 설계 §1 단계6 [재량]: 총 오픈리스크 Σ(가격−손절)×수량 ≤ 계좌 6%, 동시 보유 ≤ 6종.
# 지금까지 어느 스크립트도 계산하지 않았다 — 시스템 픽 R1% 옆에 레거시 10R가 앉아 있어도
# 매일 "테마 경고"만 찍혔다(시스템-평가 2026-09-05 P1).
HEAT_CAP_PCT = 6.0
MAX_POSITIONS = 6


def _send(text: str) -> bool:
    """텔레그램 전송(best-effort). review가 유일한 일일 맥박이라 실패해도 죽지 않는다."""
    try:
        from screener.notify.telegram import send_message
        return bool(send_message(text))
    except Exception:  # noqa: BLE001
        return False


def _send_heartbeat(text: str, kind: str = "review") -> bool:
    """텔레그램 전송 + **성공 시에만** last_heartbeat.json 기록.

    실패는 기록하지 않는다 — '보냈다'와 '보내려 했다'를 구분하는 것이 이 파일의 존재
    이유다. 바깥 감시(HEALTHCHECK_URL) 신호는 여기서 보내지 않는다: review 뒤에 도는
    trader가 멈춰도 정상으로 보였기 때문이다. daily.ps1이 모든 단계가 끝난 뒤
    scripts/healthcheck.py로 보낸다."""
    ok = _send(text)
    if not ok:
        return False
    now = dt.datetime.now()
    try:
        _atomic_write_json(_HEARTBEAT_PATH, {"date": now.date().isoformat(),
                                             "time": now.strftime("%H:%M:%S"), "kind": kind})
    except Exception:  # noqa: BLE001
        pass
    return True


def _run_label(today: dt.date, now: "dt.datetime | None" = None) -> str:
    """'2026-09-05 08:10' — 정규 시각(20~22시, 2026-09-24부터 — 이전 07~09시) 밖이면 '(catch-up)'을 붙여
    다음날 아침 재가동 같은 catch-up 실행이 21:00 정규 실행과 똑같이 읽히지 않게 한다."""
    now = now or dt.datetime.now()
    tag = "" if 20 <= now.hour <= 22 else " · catch-up"
    return f"{today.isoformat()} {now:%H:%M}{tag}"


def _atomic_write_json(path: Path, obj) -> None:
    """temp+os.replace 원자 교체 — read-modify-write 중단 시 파일 절단 방지(finding 13)."""
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj), encoding="utf-8")
    os.replace(tmp, path)


def _verdict(h: dict, price, rank, distress, edgar_new, today: dt.date,
             loss_alert: float = 35.0, stop_near_pct: float = 8.0,
             price_note: "str | None" = None) -> dict:
    """(순수 함수 — 테스트 대상) 한 종목의 규율 판정.

    입력은 이미 조회된 값(가격/랭킹/위험/EDGAR)만 받아 IO와 분리. 반환:
      tag   : 🟢 유지 / 🟠 축소·재평가 / 🔴 청산검토 / ⚪ 정보없음
      flags : 조치가 필요한 규칙 위반, adds : 계획된 추가(🔵, 🔴 있으면 억제),
      soft  : 참고 정보, ret / vs_stop : 수익률 / 손절여유(%)
    rank=(rk,n,score)|None, distress=list|None, edgar_new=list[(sev,form,date)]|None."""
    cost = h.get("cost")
    stop = h.get("stop")
    if stop is not None and stop <= 0:   # 0/음수 = 미설정으로 정규화(finding 10)
        stop = None
    flags: list[str] = []
    soft: list[str] = []
    adds: list[str] = []

    if price is None:
        # price_note: track._current_quote의 사유('시세 정지 N영업일…' 등) — 조회 실패와
        # '피드는 살았는데 봉이 멈춤'을 구분해 보여준다(P0-2).
        return {"tag": "⚪ 정보없음",
                "flags": [f"{price_note or '가격조회 실패'} — 거래정지·상폐·데이터장애 확인"],
                "adds": [], "soft": [], "ret": None, "vs_stop": None}

    ret = ((price - cost) / cost * 100.0) if cost else None
    vs_stop = ((price - stop) / price * 100.0) if (stop and price) else None  # price 0 방어(finding 18)

    # --- 손절 규율 ---
    if stop is None:
        flags.append("⚠️ 손절선 미설정 — 출구 규칙 없음(지금 정하기)")
    elif price <= stop:
        flags.append(f"🔴 손절이탈(현재 {track._fmt(h['market'], price)} ≤ 손절 {track._fmt(h['market'], stop)})")
    elif vs_stop is not None and vs_stop <= stop_near_pct:
        flags.append(f"🟠 손절근접(여유 {vs_stop:+.0f}%)")

    # --- 위험공시(DART/펀더) ---
    if distress is None:
        soft.append("⚪ 위험 재점검 미수행")
    else:
        for x in distress:
            flags.append(f"🔴 {x}")

    # --- EDGAR 신규공시(US) ---
    if edgar_new is not None:
        for sev, form, fdate in edgar_new:
            flags.append(f"{sev} EDGAR 신규 {form} ({fdate.strftime('%m/%d')}) — 내용 확인")

    # --- 스크리너 랭킹 강등(참고) ---
    if rank is not None:
        rk, n, _score = rank
        if rk is not None and n and rk > n * 0.5:
            flags.append(f"🟠 스크리너 랭킹 하위 50% 강등({rk}/{n}) — thesis 재평가")

    # --- 깊은 손실(재평가 신호, 청산 신호는 아님) ---
    if ret is not None and ret <= -abs(loss_alert):
        flags.append(f"🟠 손실 {ret:+.0f}% — thesis 재평가")

    has_red = any(f.startswith("🔴") for f in flags)

    # --- 계획된 추가(줏기) — 미리 정한 것만, 그리고 🔴 있으면 억제(물타기 방지, finding 4) ---
    pa = h.get("planned_add")
    if isinstance(pa, dict) and pa.get("date"):
        try:
            pad = dt.date.fromisoformat(str(pa["date"]))
            dleft = (pad - today).days
            if -3 <= dleft <= 7:
                note = pa.get("note", "")
                if has_red:
                    soft.append(f"⏸ 계획된 추가 보류 — 청산검토 플래그 활성({note})")
                else:
                    lbl = f"D-{dleft}" if dleft >= 0 else "지남"
                    adds.append(f"🔵 계획된 추가 {lbl} ({pad.strftime('%m/%d')}): {note}")
        except (ValueError, TypeError):   # 숫자/형식 오류 표면화(finding 7)
            flags.append("⚠️ planned_add 날짜 형식 오류 — 확인")

    has_amber = any(f.startswith(("🟠", "⚠️")) for f in flags)
    tag = "🔴 청산검토" if has_red else ("🟠 축소·재평가" if has_amber else "🟢 유지")
    return {"tag": tag, "flags": flags, "adds": adds, "soft": soft,
            "ret": ret, "vs_stop": vs_stop}


def _watch_verdict(w: dict, price, today: dt.date, ctx: dict | None = None):
    """(순수 함수 — 테스트 대상) 워치 항목 1건 판정.

    상방 트리거·재상정일은 손절과 달리 아무 코드도 감시하지 않던 갭(NVO $47.06
    재탈환, 브이티 8/12 재상정 등 — 사람 기억에만 존재)의 자동화. 반환:
    None(미발동) / 문자열(발동 메시지 — 항목을 watch에서 지울 때까지 매일 표시).
    type: price_above | price_below | date | tranche2 | rank_check.

    tranche2 (2026-09-06, "때 되면 알려줘"): 판정일(date) 이후 종가가 level(1차 진입가)
    이상이고 랭킹이 상위 25% 안이면 R1% 사이징으로 2차 제안까지 계산해 보낸다. 미달이면
    소멸 확정문. ctx = {"rank": (rk, n) | None, "account": float, "risk": %, "max_pos": %,
    "block_new": bool}. rank_check: 판정일 이후 스냅샷 랭킹이 top 이내인지."""
    if not isinstance(w, dict):
        return f"⚠️ 워치 항목 형식 오류({w!r}) — 확인"
    t = w.get("type")
    label = w.get("note") or w.get("ticker", "?")
    ctx = ctx or {}
    if t in ("tranche2", "rank_check"):
        try:
            d = dt.date.fromisoformat(str(w.get("date")))
        except (ValueError, TypeError):
            return f"⚠️ 워치 날짜 형식 오류({w.get('ticker','?')}: {w.get('date')!r}) — 확인"
        if today < d:
            return None
        tkr = w.get("ticker", "?")
        rk = ctx.get("rank")
        rk, n = (rk if isinstance(rk, (tuple, list)) and len(rk) >= 2 else (None, 0))
        rank_txt = (f"랭킹 {rk}/{n}" if rk else ("유니버스 밖" if n else "랭킹 미확인"))
        if t == "rank_check":
            top = int(w.get("top") or 15)
            if rk is None:
                return f"🗓 {tkr} 재랭킹 확인 — {rank_txt} → 보류 종료 후보 ({label})"
            if rk <= top:
                return f"✅ {tkr} 재랭킹 {rk}/{n} — 상위 {top} 유지 → 페이퍼 채택 검토 대상 ({label})"
            return f"❌ {tkr} 재랭킹 {rk}/{n} — 상위 {top} 밖 → 보류 종료 ({label})"
        # tranche2
        try:
            lvl = float(w["level"])
        except (KeyError, TypeError, ValueError):
            return f"⚠️ 워치 level 미설정/형식 오류({tkr}) — 확인"
        if price is None:
            return f"⚪ {tkr} 2차 판정 불능(가격 없음) — 수동 확인"
        tag = "D-DAY" if today == d else f"D+{(today - d).days}"
        if price < lvl:
            return (f"❌ {tkr} 2차 트랜치 소멸 확정 ({tag}) — 종가 {price:,.2f} < {lvl:,.2f}. "
                    f"1차 {w.get('shares_1st', '?')}주·손절 {float(w.get('stop', 0)):,.2f} 유지. 워치 제거 요망")
        rank_ok = bool(rk and n and rk <= n * 0.25)
        if not rank_ok:
            return (f"⚠️ {tkr} 2차 ({tag}) 가격 조건 충족({price:,.2f} ≥ {lvl:,.2f})이나 {rank_txt} — "
                    f"상위 25% 조건 미충족 → 2차 취소(규칙). 1차 유지")
        try:
            import position_size as ps
            stop = float(w.get("stop"))
            acct = float(ctx.get("account") or 0)
            r = ps.size_position(price, stop, acct, float(ctx.get("risk") or 1.0),
                                 float(ctx.get("max_pos") or 15.0))
            sh1 = int(w.get("shares_1st") or 0)
            cap_left = max(0.0, acct * float(ctx.get("max_pos") or 15.0) / 100.0 - sh1 * price)
            shares = min(int(r.get("shares") or 0), int(cap_left // price)) if r.get("ok") else 0
            risk_amt = (price - stop) * shares
            tot_pct = ((sh1 + shares) * price / acct * 100.0) if acct else 0.0
            plan = (f"제안 2차 {shares}주 @≈{price:,.2f} · 손절 {stop:,.2f} 유지 · 추가 리스크 "
                    f"${risk_amt:,.0f}({risk_amt / acct * 100 if acct else 0:.2f}%) · 합산 비중 {tot_pct:.1f}%"
                    if shares > 0 else "제안 0주(최대비중 한도 소진 또는 사이징 불가) → 2차 없이 1차 유지")
        except Exception as e:  # noqa: BLE001
            plan = f"사이징 계산 실패({e}) — 수동 계산"
        block = " ⛔ 계좌 히트 차단 중 — 실계좌 집행은 축소가 먼저(사용자 결정)" if ctx.get("block_new") else ""
        return (f"✅ {tkr} 2차 트랜치 조건 충족 ({tag}): 종가 {price:,.2f} ≥ {lvl:,.2f} · {rank_txt}(상위 25% 내). "
                f"{plan}.{block} 승인 시 '2차 N주 체결' 알려주면 기록")
    if t in ("price_above", "price_below"):
        # level 검증 — 결측·비숫자면 무장된 듯 보이나 영구 미발동(블라인드)이므로 표면화(감사 F8)
        if w.get("level") is None:
            return f"⚠️ 워치 level 미설정({w.get('ticker','?')}) — 확인"
        try:
            lvl = float(w["level"])
        except (TypeError, ValueError):
            return f"⚠️ 워치 level 형식 오류({w.get('ticker','?')}: {w.get('level')!r}) — 확인"
        if price is None:
            return None  # 조회 실패 표면화는 _run이 담당(미도달과 구분)
        if t == "price_above" and price >= lvl:
            return f"🔔 {w.get('ticker')} {price:,.2f} ≥ {lvl:,.2f} 도달 — {label}"
        if t == "price_below" and price <= lvl:
            return f"🔔 {w.get('ticker')} {price:,.2f} ≤ {lvl:,.2f} 도달 — {label}"
        return None
    if t == "date":
        try:
            d = dt.date.fromisoformat(str(w.get("date")))
        except (ValueError, TypeError):
            return f"⚠️ 워치 날짜 형식 오류({w.get('ticker','?')}: {w.get('date')!r}) — 확인"
        if today >= d:
            tag = "D-DAY" if today == d else f"D+{(today - d).days}"
            return f"🗓 {tag} {w.get('ticker','')} — {label}"
        return None
    return f"⚠️ 워치 type 미상({t!r}) — 확인"


def _load_rows_offline(rec):
    """랭킹용 스냅샷 로드 — **네트워크 펀더/밸류 조회 금지**.

    사이드카(원격 스냅샷)와 로컬 DB 캐시만 본다. 2026-09-08: 사이드카가 갱신되지 않은
    상태(CI 실패)에서 라이브 폴백이 종목마다 DART 13콜을 때려 review 1회가 4시간이 됐다.
    감시 스크립트는 '오늘의 랭킹'이 없으면 랭킹 없이 도는 게 맞다(하트비트가 우선)."""
    from screener import fundamentals as fmod, valuation as vmod

    fmod.set_offline(True)
    vmod.set_offline(True)
    try:
        return rec._load_rows(rec.twl.DEFAULT_SNAPSHOT, 50, 5)
    finally:
        fmod.set_offline(False)
        vmod.set_offline(False)


def _rank_map(holdings: list[dict]):
    """보유 종목의 현 스냅샷 enrichment 랭킹 {ticker: (rank|None, n, score|None)}.
    스냅샷 원격 로드 — 실패나 유니버스 밖(ETF·낙폭<50%)이면 (None,n,None). None=전체 미수행."""
    try:
        import recommend as rec
        from screener.cooldown import SCORE_KEY  # 엔진은 점수를 '점수' 키로 저장(finding 9)

        rows, _ = _load_rows_offline(rec)
        out = {}
        for mk in {h["market"] for h in holdings}:
            lst = [r for r in rows if r.get("market") == mk
                   and r.get("_security_type", "common") in ("common", "preferred")]
            tickers = [r["ticker"] for r in lst]
            for h in holdings:
                if h["market"] != mk:
                    continue
                if h["ticker"] in tickers:
                    i = tickers.index(h["ticker"])
                    out[h["ticker"]] = (i + 1, len(lst), lst[i].get(SCORE_KEY))
                else:
                    out[h["ticker"]] = (None, len(lst), None)
        return out
    except Exception:  # noqa: BLE001
        return None


def _account_heat(rows: list[dict], fx: float, cash_krw=0.0, cash_usd=0.0,
                  cap_pct: float = HEAT_CAP_PCT, max_pos: int = MAX_POSITIONS) -> tuple[dict, str]:
    """(state, line) — 계좌 히트 = Σ max(0, 가격−손절)×수량 / 총자산(보유 평가 + 현금), USD 환산.

    손절선이 없거나 이미 손절선 아래인 종목은 평가액 전부를 오픈리스크로 센다(지켜 줄 손절이 없음 = 전액이 리스크).
    가격 조회 실패 종목은 분모·분자 모두에서 빠지고 state["skipped"]에 남는다.
    block_new = 히트 > 한도 또는 보유수 ≥ 상한 → 신규 실계좌 진입 차단 플래그."""
    total = risk = 0.0
    n = 0
    per: list[tuple[float, str]] = []
    skipped: list[str] = []
    for r in rows:
        h = r["h"]
        price, sh = r.get("price"), (h.get("shares") or 0)
        if not price or sh <= 0:
            if sh > 0:
                skipped.append(h.get("ticker", "?"))
            continue
        n += 1
        conv = (1.0 / fx) if h.get("market") == "KR" else 1.0
        val = price * sh * conv
        total += val
        try:
            stop = float(h.get("stop")) if h.get("stop") else None
        except (TypeError, ValueError):
            stop = None
        # 손절가를 이미 지나친 채 들고 있으면 그 손절은 더 이상 지켜 주지 않는다 → 손절 없음과 같이 전액.
        # 예전엔 0으로 세서, 손절을 어긴 종목이 많을수록 히트가 낮게 나왔다(2026-12-22).
        orisk = (price - stop) * sh * conv if (stop and 0 < stop < price) else val
        risk += orisk
        per.append((orisk, h.get("ticker", "?")))
    total += float(cash_krw or 0) / fx + float(cash_usd or 0)
    heat = (risk / total * 100.0) if total > 0 else None
    reasons = []
    if heat is not None and heat > cap_pct:
        reasons.append(f"히트 {heat:.1f}% > {cap_pct:.0f}%")
    if n >= max_pos:
        reasons.append(f"보유 {n} ≥ {max_pos}")
    worst = max(per) if per else None
    state = {"date": dt.date.today().isoformat(),
             "heat_pct": None if heat is None else round(heat, 2), "cap_pct": cap_pct,
             "n_positions": n, "max_positions": max_pos,
             "total_usd": round(total), "open_risk_usd": round(risk),
             "worst": {"ticker": worst[1], "open_risk_usd": round(worst[0])} if worst else None,
             "block_new": bool(reasons), "reasons": reasons, "skipped": skipped}
    if heat is None:
        line = "🔥 계좌 히트 산출 불가(가격 없음)"
    else:
        line = (f"🔥 계좌 히트 {heat:.1f}% (한도 {cap_pct:.0f}%) · 오픈리스크 ${risk:,.0f} / 총자산 ${total:,.0f}"
                f" · 보유 {n}/{max_pos}")
        if worst:
            line += f" · 최대 {worst[1]} ${worst[0]:,.0f}"
        line += (" → ⛔ 신규 실계좌 진입 차단" if reasons else " · 신규 여력 있음")
        if skipped:
            line += f" (제외: {','.join(skipped)})"
    return state, line


NO_THEME = "테마 미지정"


def _theme_concentration(rows: list[dict], themes: dict) -> list[tuple[bool, str]]:
    """테마별 평가액 비중 vs comfort_max_pct — 낸드 47% 같은 집중을 매일 표면에.
    rows의 value_usd는 이미 USD 환산됨(main에서). 반환 [(over, 라인)].

    테마가 비어 있는 종목(증권사에서 가져온 보유는 theme이 null이다)은 "테마 미지정"으로 묶는다.
    예전에는 null이 그대로 이름이 되어 "None: 42%"로 찍혔다(2026-12-30 발견)."""
    tot = 0.0
    by_theme: dict[str, float] = {}
    for r in rows:
        val = r["value_usd"]
        if val is None:
            continue
        tot += val
        th = str(r["h"].get("theme") or "").strip() or NO_THEME
        by_theme[th] = by_theme.get(th, 0.0) + val
    out: list[tuple[bool, str]] = []
    if tot <= 0:
        return out
    for th, v in sorted(by_theme.items(), key=lambda x: -x[1]):
        pct = v / tot * 100
        cfg = themes.get(th, {})
        cap = cfg.get("comfort_max_pct")
        label = cfg.get("label", th)
        over = (cap is not None and pct > cap)
        out.append((over, f"{label}: {pct:.0f}%" + (f" ⚠️ 초과(한도 {cap}%)" if over else "")))
    return out


def _watch_key(w, msg: str) -> "str | None":
    """워치 발동 메시지의 기억 이름표. None이면 매일 알린다(형식이 깨진 항목, 가격을 못 읽어 판정하지
    못한 것처럼 지금 손봐야 하는 것). 메시지의 첫 글자(✅ ❌ ⚠ 🗓 🔔)가 들어가므로 판정이 바뀌면 새것이다."""
    if not isinstance(w, dict) or not msg or msg.startswith("⚪"):
        return None
    return "watch:" + ":".join(str(w.get(k, "")) for k in ("type", "ticker", "date", "level")) + ":" + msg[:1]


def _compose(mem, header: str, act: list[dict], adds: list[str], hits: list[tuple], over: list[str],
             hline: str, overdue: list[dict], upcoming: list[str], all_clear: bool) -> tuple[list[str], list[str]]:
    """텔레그램 한 통의 줄과, 전송에 성공하면 '알렸다'로 적을 기억 이름표.

    2026-12-31까지는 걸려 있는 것을 매일 밤 전부 다시 보냈다: 기한이 지난 계획 17건, 날짜가 지난 워치
    4건, 몇 달째 같은 손실 경고가 매일 한 통에 실렸고 새로 생긴 일이 그 속에 묻혔다.
      · 매일 보내는 것 — 손절 이탈·근접, 시세 끊김, 새 공시, 계획된 추가, 임박(D-3) 일정, 계좌 히트.
      · 처음 + 매주 첫 점검 때만 — 큰 손실·랭킹 강등 같은 이어지는 보유 경고, 조건에 닿은 채인 워치,
        기한이 지난 계획, 테마 초과. 그 사이의 날에는 맨 끝 한 줄로 개수만 알린다(alert_memory)."""
    msg = [header]
    keys: list[str] = []
    quiet: list[str] = []
    n_rows = 0
    for r in act:
        h = r["h"]
        due, texts, ks = amem.judge(mem, f"review:{h.get('market', '?')}:{h.get('ticker', '?')}", r["flags"])
        if due or not r["flags"]:
            nm = h.get("name") or h.get("ticker", "?")
            msg.append(f"{r['tag']} {nm}({h.get('ticker', '?')}) — " + " · ".join(texts))
            keys += ks
        else:
            n_rows += 1
    if n_rows:
        quiet.append(f"보유 경고 {n_rows}건")
    if adds:
        msg.append("── 계획된 추가 ──")
        msg += adds
    due_hits = []
    for key, text in hits:
        if key is None:
            due_hits.append(text)
        elif mem.see(key):
            due_hits.append(text)
            keys.append(key)
    if due_hits:
        msg.append("── 🔔 워치 도달 ──")
        msg += due_hits
    if len(hits) > len(due_hits):
        quiet.append(f"워치 {len(hits) - len(due_hits)}건")
    due_over = []
    for line in over:
        key = "theme:" + line.split(":")[0]
        if mem.see(key):
            due_over.append(line)
            keys.append(key)
    if due_over:
        msg.append("⚠️ 테마 초과: " + " · ".join(due_over))
    if len(over) > len(due_over):
        quiet.append(f"테마 초과 {len(over) - len(due_over)}건")
    msg.append(hline)
    due_od, quiet_od = [], []
    for o in overdue:
        key = o.get("key")
        if key is None or mem.see(key):
            due_od.append(o)
            if key is not None:
                keys.append(key)
        else:
            quiet_od.append(o)
    if due_od or upcoming:
        msg.append("── 📅 계획 이벤트 ──")
        msg += [o["line"] for o in due_od] + upcoming
    if quiet_od:
        quiet.append(f"기한 지난 계획 {len(quiet_od)}건(가장 오래된 것 {max(o.get('days', 0) for o in quiet_od)}일)")
    if quiet:
        msg.append("⏳ 이미 알렸고 그대로인 것: " + " · ".join(quiet) + " — 전체 목록은 매주 첫 점검 때 다시 보냅니다")
    if all_clear:
        msg.append("🟢 개인 보유 규칙 이상 없음 · 조치 불필요")
    return msg, keys


def _run(holdings, themes, fx, today, args, watch=None) -> "bool | None":
    """본체 — main()의 try 안에서 호출(예외는 main이 폴백 핑으로 처리)."""
    watch = watch or []
    # 랭킹은 보유 + 랭킹 조건 워치(tranche2·rank_check) 대상까지 한 번에 조회
    rank_targets = holdings + [w for w in watch if isinstance(w, dict) and w.get("type") in ("tranche2", "rank_check")
                               and w.get("ticker")]
    ranks = None if args.no_rank else _rank_map(rank_targets)
    edgar_seen: dict[str, list] = {}
    if not args.no_edgar and _SEEN_PATH.exists():
        try:
            edgar_seen = json.loads(_SEEN_PATH.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            edgar_seen = {}

    rows = []
    for h in holdings:
        try:
            mkt, tkr = h["market"], h["ticker"]
            price, _bar, price_note = track._current_quote(mkt, tkr)  # 캐시 수명·정지 판정은 track 단일 소스(P0-2)
            distress = None if args.no_distress else monitor._distress(mkt, tkr)
            edgar_new = None
            # ETN/ETP 티커는 CIK가 발행 은행으로 매핑돼(예: GDXU→Bank of Montreal)
            # 은행의 일상 424B2 홍수가 전부 🔴로 유입된다 — holdings의 "edgar": false로 차단.
            if mkt == "US" and not args.no_edgar and h.get("edgar", True):
                got = monitor._edgar_filings(tkr)
                if got is not None:
                    forms, dates, accs = got
                    prev = set(edgar_seen.get(tkr, []))
                    edgar_new = ([(s, f, d) for s, f, d, _ in
                                  monitor._filter_new_filings(forms, dates, accs, prev)] if prev else [])
                    edgar_seen[tkr] = (list(prev) + [a for a in accs if a not in prev])[-80:]
            rk = ranks.get(tkr) if ranks else None
            v = _verdict(h, price, rk, distress, edgar_new, today,
                         loss_alert=args.loss_alert, stop_near_pct=args.stop_near,
                         price_note=price_note)
            sh = h.get("shares") or 0
            val_native = (price * sh) if (price and sh > 0) else None
            val_usd = None if val_native is None else (val_native / fx if mkt == "KR" else val_native)
            rows.append({"h": h, "price": price, "value_usd": val_usd, **v})
        except Exception as e:  # noqa: BLE001 — 한 종목 오류가 전체·하트비트를 죽이지 않게(finding 5/17)
            rows.append({"h": h, "price": None, "value_usd": None, "tag": "⚪ 정보없음",
                         "flags": [f"처리 오류: {e}"], "adds": [], "soft": [], "ret": None, "vs_stop": None})

    # 콘솔 대시보드
    print("\n📋 보유종목 규율 점검")
    order = {"🔴 청산검토": 0, "🟠 축소·재평가": 1, "🟢 유지": 2, "⚪ 정보없음": 3}
    for r in sorted(rows, key=lambda x: order.get(x["tag"], 9)):
        h = r["h"]
        nm = h.get("name") or h.get("ticker", "?")
        ps = (f"{track._fmt(h['market'], r['price'])} · {r['ret']:+.1f}%"
              if r["ret"] is not None else "가격없음")
        vs = f" · 손절여유 {r['vs_stop']:+.0f}%" if r["vs_stop"] is not None else ""
        sysmk = " [시스템]" if h.get("system") else ""
        print(f"  {r['tag']}  {nm}({h.get('ticker','?')}){sysmk}  {ps}{vs}")
        for f in r["flags"]:
            print(f"       └ {f}")
        for a in r["adds"]:
            print(f"       └ {a}")

    tconc = _theme_concentration(rows, themes)
    if tconc:
        print("\n🎯 테마 집중도:")
        for _over, line in tconc:
            print("  · " + line)

    # 계좌 히트·보유수 — 설계 §1 단계6의 첫 자동 계산(P1). 현금은 portfolio.json.
    try:
        import position_size as _ps
        _cfg = _ps._load_portfolio()
    except Exception:  # noqa: BLE001
        _cfg = {}
    hstate, hline = _account_heat(rows, fx, _cfg.get("cash_krw", 0), _cfg.get("cash_usd", 0))
    print("\n" + hline)

    # 계획이벤트: 기한 경과(조치 필요)·임박(D-3) — 준수율의 입력이 되는 표를 매일 앞에 둔다(P1).
    overdue_items: list[dict] = []   # [{key, days, line}] — key가 None이면 매일 알린다(조회 실패)
    upcoming_ev: list[str] = []
    try:
        import compliance
        overdue_items, upcoming_ev = compliance.alert_items(today)
    except Exception as e:  # noqa: BLE001
        overdue_items = [{"key": None, "days": 0, "line": f"⚠️ 계획이벤트 조회 실패: {e}"}]
    overdue_ev = [o["line"] for o in overdue_items]
    if overdue_ev or upcoming_ev:
        print("\n📅 계획 이벤트:")
        for ln in overdue_ev + upcoming_ev:
            print("  " + ln)
    try:
        _atomic_write_json(_STATE_PATH, hstate)
    except Exception:  # noqa: BLE001
        pass

    # 워치(재진입 트리거·재상정일) — 보유 아님, 조건 도달 시에만 알림.
    # 가격은 보유 조회분 재사용, 비보유 티커(예: 청산 후 NVO)는 별도 조회.
    price_by_tkr = {r["h"]["ticker"]: r["price"] for r in rows}
    hit_items: list[tuple] = []   # (기억 이름표 | None, 메시지)
    for w in watch:
        try:  # 항목별 격리 — 손상 워치 1건이 요약·하트비트를 죽이지 않게(감사 F2/F7)
            px = None
            fetch_failed = False
            wctx = None
            if isinstance(w, dict) and w.get("type") in ("price_above", "price_below", "tranche2"):
                tkr = w.get("ticker")
                px = price_by_tkr.get(tkr)
                if px is None and tkr:
                    try:
                        px = track._current_price(w.get("market", "US"), tkr)
                    except Exception:  # noqa: BLE001
                        px = None
                    fetch_failed = px is None
            if isinstance(w, dict) and w.get("type") in ("tranche2", "rank_check"):
                mk = w.get("market", "US")
                rk = ranks.get(w.get("ticker")) if ranks else None
                wctx = {"rank": (rk[0], rk[1]) if rk else None,
                        "account": _cfg.get("account_krw" if mk == "KR" else "account_usd"),
                        "risk": _cfg.get("risk_pct", 1.0), "max_pos": _cfg.get("max_pos_pct", 15),
                        "block_new": hstate.get("block_new")}
            msg = _watch_verdict(w, px, today, wctx)
            if msg:
                hit_items.append((_watch_key(w, msg), msg))
            elif fetch_failed:
                # 미도달이 아니라 '판정 불능' — 무장된 듯 보이는 블라인드 상태 표면화(감사 F8)
                hit_items.append((None, f"⚪ 워치 가격조회 실패({w.get('ticker','?')}) — 판정 불능"))
        except Exception as e:  # noqa: BLE001
            hit_items.append((None, f"⚠️ 워치 처리 오류({(w or {}).get('ticker','?') if isinstance(w, dict) else '?'}: {e})"))
    hits = [text for _key, text in hit_items]
    if hits:
        print("\n🔔 워치 조건 도달:")
        for m in hits:
            print("  · " + m)

    # 텔레그램 요약: 조치 필요(🔴/🟠/⚪) + 계획된 추가 + 테마 초과.
    # system:true(NVO 등)는 monitor가 알림 소유 → 이중 전송 방지 위해 제외(finding 3).
    sent = None  # None=전송 안 함(콘솔 실행) / True·False=전송 결과
    if args.telegram:
        act = [r for r in rows if r["tag"].startswith(("🔴", "🟠", "⚪")) and not r["h"].get("system")]
        adds = [a for r in rows if not r["h"].get("system") for a in r["adds"]]
        over = [line for o, line in tconc if o]
        all_clear = (not act and not adds and not over and not hits and not hstate.get("block_new")
                     and not overdue_ev)
        mem = amem.Memory(amem.PATH, today=today)
        msg, mem_keys = _compose(
            mem, f"📋 보유 규율 점검 ({_run_label(today)}) · {len(holdings)}종목",
            sorted(act, key=lambda x: order.get(x["tag"], 9)), adds, hit_items, over, hline,
            overdue_items, upcoming_ev, all_clear)
        # 폰에 간 글을 기록에도 남긴다: 화면 대시보드와 달리 이미 알린 것은 한 줄로 묶여 나간다.
        print("\n📨 텔레그램으로 보내는 내용:")
        for ln in msg:
            print("  " + ln)
        sent = _send_heartbeat("\n".join(msg))
        print("\n(텔레그램 전송됨 · 하트비트 기록)" if sent else "\n(⚠️ 텔레그램 전송 실패 — 하트비트 미기록)")
        if sent:
            mem.mark_sent(mem_keys)   # 보내지 못한 것은 '알린 것'이 아니다 — 내일 다시 온다
        try:
            mem.save()
        except Exception as e:  # noqa: BLE001 — 기억을 못 써도 점검은 끝난 것이다(내일 한 번 더 알릴 뿐)
            print(f"(알림 기억 저장 실패: {e})")

    if not args.no_edgar:
        try:
            _SEEN_PATH.parent.mkdir(exist_ok=True)
            _atomic_write_json(_SEEN_PATH, edgar_seen)
        except Exception:  # noqa: BLE001
            pass
    return sent


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--telegram", action="store_true", help="요약을 텔레그램으로 전송")
    ap.add_argument("--no-distress", action="store_true", help="DART/펀더 위험 재점검 생략")
    ap.add_argument("--no-edgar", action="store_true", help="EDGAR 신규공시 감시 생략")
    ap.add_argument("--no-rank", action="store_true", help="스냅샷 랭킹 조회 생략(빠름)")
    ap.add_argument("--loss-alert", type=float, default=35.0, help="이 %% 이상 손실이면 재평가 플래그(기본 35)")
    ap.add_argument("--stop-near", type=float, default=8.0, help="손절여유 이 %% 이하면 근접 경고(기본 8)")
    ap.add_argument("--holdings", default=str(HOLDINGS), help="holdings.json 경로")
    args = ap.parse_args()
    today = dt.date.today()

    # 하트비트 보장: monitor가 --no-heartbeat라 review가 유일한 일일 맥박 →
    # 파일 부재·공백·손상·예외에도 --telegram이면 반드시 한 번은 신호를 보낸다(finding 2).
    path = Path(args.holdings)
    if not path.exists():
        msg = f"⚪ 규율 점검 스킵 — holdings.json 없음 ({path.name})"
        print(msg)
        if args.telegram and not _send_heartbeat(msg):
            return 2
        return 0
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as e:  # noqa: BLE001
        msg = f"⚠️ 규율 점검 실패 — holdings.json 파싱 오류: {e}"
        print(msg)
        if args.telegram:
            _send_heartbeat(msg)
        return 1
    holdings = data.get("holdings", [])
    if not holdings:
        msg = "⚪ 규율 점검 — holdings.json에 종목 없음"
        print(msg)
        if args.telegram and not _send_heartbeat(msg):
            return 2
        return 0

    raw = data.get("usdkrw")   # null/0/비숫자 방어(finding 6)
    try:
        fx = float(raw) if raw is not None else 1460.0
    except (TypeError, ValueError):
        fx = 1460.0
    if fx <= 0:
        fx = 1460.0
    from screener.fx import usdkrw
    fx = usdkrw(fx)            # 장부의 고정 환율은 조회 실패 때만
    themes = data.get("themes", {})

    print(f"보유 {len(holdings)}종목 규율 점검 — 현재가/위험/랭킹 조회 중...", flush=True)
    try:
        sent = _run(holdings, themes, fx, today, args, watch=data.get("watch", []))
    except Exception as e:  # noqa: BLE001 — 어떤 예외에도 하트비트는 나간다
        msg = f"⚠️ review 실패: {e}"
        print(msg)
        if args.telegram:
            _send_heartbeat(msg)
        return 1
    # 전송 실패는 더 이상 exit 0이 아니다 — daily.ps1의 $fail → Task Scheduler
    # 'Last Run Result' ≠ 0, 그리고 하트비트 파일이 안 쓰여 워치독이 경보한다(P0-3).
    if sent is False:
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
