"""화면 매뉴얼(docs/화면-매뉴얼.md)과 연혁·구성 문서의 그림을 다시 만든다 → docs/img/manual/*.png, docs/img/history/*.png

    python tools/manual_shots.py                # 전부
    python tools/manual_shots.py desk live      # 묶음만: screener | desk | perf | confirm | live | mobile | diagrams

실계좌와 무관하다.
- 보유·출구 / 주문 / 엔진 화면: tests/_desk_world.py의 **지어낸 장부**와 가짜 증권사(페이퍼, 또는 실전 모양의 가짜)로 띄운다.
  종목·수량·금액은 전부 예시다. 주문은 어디에도 나가지 않는다.
- 성과 화면: 자산 기록·입출금·지수·매도 원장도 지어낸 값이다(tests/_perf_samples_*.py). 출구 규칙 시험만 저장소의 실제 백테스트 결과다.
- 스크리너 화면: 공개된 야간 스캔 스냅샷(data 브랜치)을 읽는다. 누구나 받을 수 있는 시장 데이터다.
시험(tests/test_trading_pages.py)이 쓰는 서버 띄우기·브라우저 도우미를 그대로 쓴다. playwright와 chromium이 있어야 한다.
"""
from __future__ import annotations

import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
import test_trading_pages as T  # noqa: E402  (Tab, _serve, W = 지어낸 무대)

OUT = ROOT / "docs" / "img" / "manual"
SNAPSHOT = "https://raw.githubusercontent.com/mechanic-eee/stock-screener/data/candidates.parquet"
QUIET = {"STREAMLIT_CLIENT_TOOLBAR_MODE": "minimal"}       # 개발자용 Deploy 버튼을 숨긴다
W_DESK, W_WIDE = 1280, 1360


def box(t: "T.Tab", *selectors: str, pad: int = 10) -> dict:
    """그 요소들을 모두 감싸는 사각형(화면 좌표)."""
    bs = []
    for s in selectors:
        loc = t.p.locator(s).first
        loc.wait_for(timeout=20_000)
        bs.append(loc.bounding_box())
    x0, y0 = min(b["x"] for b in bs), min(b["y"] for b in bs)
    x1, y1 = max(b["x"] + b["width"] for b in bs), max(b["y"] + b["height"] for b in bs)
    vw = t.p.viewport_size["width"]
    x0, y0 = max(0, x0 - pad), max(0, y0 - pad)
    return {"x": x0, "y": y0, "width": min(vw, x1 + pad) - x0, "height": y1 + pad - y0}


def tall(t: "T.Tab", h: int) -> "T.Tab":
    """스크롤 없이 한 번에 찍히도록 창을 길게 한다."""
    t.top()
    t.p.set_viewport_size({"width": t.p.viewport_size["width"], "height": h})
    t.p.wait_for_timeout(900)
    return t


FAILED: list[str] = []


def snap(t: "T.Tab", name: str, clip=None) -> None:
    """clip은 사각형이거나 사각형을 돌려주는 함수. 한 장이 안 찍혀도 나머지는 계속 찍고, 끝에서 모아 알린다."""
    try:
        area = clip() if callable(clip) else clip
        t.p.screenshot(path=str(OUT / name), **({"clip": area} if area else {}))
        print("  저장", name)
    except Exception as e:  # noqa: BLE001
        FAILED.append(name)
        print("  실패", name, "—", str(e).splitlines()[0][:150])


# ---------------------------------------------------------------- 스크리너(공개 스냅샷)
def between(t: "T.Tab", first, last, x: tuple[float, float], pad: int = 12) -> dict:
    """first 요소의 위에서 last 요소의 아래까지, 가로는 x 범위."""
    a, b = first.bounding_box(), last.bounding_box()
    y0 = max(0, a["y"] - pad)
    return {"x": x[0], "y": y0, "width": x[1] - x[0], "height": b["y"] + b["height"] + pad - y0}


def screener(browser, folder: Path) -> None:
    T.W.write_data(folder)
    with T._serve(folder, SNAPSHOT_URL=SNAPSHOT, **QUIET) as url:
        t = T.Tab(browser, url, W_WIDE, 940, color_scheme="light")
        t.p.goto(url + "/")
        t.p.get_by_role("button", name="기본 모델").first.wait_for(timeout=300_000)
        t.idle(1500)
        t.p.get_by_role("button", name="기본 모델").first.click()
        t.idle(2500)
        snap(t, "01-screener-main.png")
        tall(t, 3600)
        text = lambda s, **k: t.p.get_by_text(s, **k).first                                   # noqa: E731
        side, main = t.p.locator("[data-testid=stSidebar]").bounding_box(), t.p.locator("[data-testid=stMainBlockContainer]").bounding_box()
        sx, mx = (0, side["width"]), (main["x"] + 60, main["x"] + main["width"] - 60)
        head = lambda s: t.p.get_by_role("heading", name=re.compile(s)).first                 # noqa: E731
        snap(t, "02-screener-top.png", lambda: between(t, head("폭락주 스크리너"), text("이 스크리너의 일일 알림"), mx, 26))
        snap(t, "03-screener-table.png", lambda: between(t, head("^결과 "), t.button("결과 CSV").first, mx))
        snap(t, "04-screener-score.png", lambda: between(t, head("점수 분해"), text("가중치 × 점수"), mx, 22))
        snap(t, "05-screener-basics.png", lambda: between(t, text("기본 스크린"), t.p.locator("[data-testid=stSidebar] [data-baseweb=select]").nth(1), sx, 16))
        snap(t, "06-screener-indicators.png", lambda: between(t, text("보조지표", exact=True), text("발행주식수"), sx, 16))
        chart = t.p.locator("[data-testid=stExpander]", has_text="가격 차트").first
        try:
            chart.locator("summary").first.click()
            t.idle(3000)
            snap(t, "07-screener-chart.png", lambda: between(t, chart, chart, mx))
            chart.locator("summary").first.click()
            t.idle(600)
        except Exception as e:  # noqa: BLE001
            FAILED.append("07-screener-chart.png"); print("  실패 07 —", str(e).splitlines()[0][:150])
        guide = t.p.locator("[data-testid=stExpander]", has_text="점수는 어떻게 매겨지나").first
        try:
            guide.locator("summary").click()
            t.idle(1200)
            snap(t, "08-screener-guide.png", lambda: between(t, guide, guide, mx))
        except Exception as e:  # noqa: BLE001
            FAILED.append("08-screener-guide.png"); print("  실패 08 —", str(e).splitlines()[0][:150])


# ---------------------------------------------------------------- 보유·출구 / 주문 / 엔진(지어낸 장부, 페이퍼)
def desk(browser, folder: Path) -> None:
    T.W.showcase(folder)
    with T._serve(folder, **QUIET) as url:
        t = T.Tab(browser, url, W_DESK, 960, color_scheme="light")
        t.open().click("가상바이오 선택")
        tall(t, 2100)
        chart, guard = t.p.locator("iframe[title*='bracket_chart']").first, t.p.locator(".dk-guard").first
        main = t.p.locator("[data-testid=stMainBlockContainer]").bounding_box()
        mx = (main["x"] + 20, main["x"] + main["width"] - 20)
        right = chart.bounding_box()
        rx = (right["x"] - 14, right["x"] + right["width"] + 14)

        def upto_guard(first) -> dict:      # first의 위에서 '서버 감시' 줄 바로 위까지
            y0, y1 = first.bounding_box()["y"] - 12, guard.bounding_box()["y"] - 10
            return {"x": rx[0], "y": y0, "width": rx[1] - rx[0], "height": y1 - y0}

        snap(t, "10-desk-top.png", lambda: box(t, ".st-key-desk_band", ".dk-tiles", pad=14))
        snap(t, "11-desk-list.png", lambda: box(t, ".st-key-desk_list", ".st-key-desk-refresh", pad=14))
        snap(t, "12-desk-chart.png", lambda: upto_guard(t.p.locator(".st-key-desk_list").first))
        t.click("가격 바꾸기").drag_stop(-22)
        tall(t, 2100)
        snap(t, "13-desk-drag.png", lambda: upto_guard(chart))
        snap(t, "14-desk-rules.png", lambda: between(t, guard, t.p.locator(".dk-rule").last, rx, 20))
        t.click("그만두기")
        t.p.set_viewport_size({"width": W_DESK, "height": 960})
        t.top()
        try:
            t.p.locator(".st-key-desk-add button").first.click()
            t.p.get_by_role("dialog").wait_for(timeout=20_000)
            t.p.wait_for_timeout(700)
            snap(t, "16-desk-add.png", lambda: box(t, "[role=dialog]", pad=8))
            t.p.keyboard.press("Escape"); t.idle()
        except Exception as e:  # noqa: BLE001
            FAILED.append("16-desk-add.png"); print("  실패 16 —", str(e).splitlines()[0][:150])

        t.open("orders")
        t.p.get_by_label("티커").fill("ZZNEW"); t.p.get_by_label("티커").press("Enter"); t.idle()
        t.click("권장 수량 넣기")
        tall(t, 1700)
        snap(t, "20-orders-ticket.png", lambda: between(t, t.p.locator(".st-key-desk_band").first, t.button("미리보기").first, mx, 60))
        snap(t, "21-orders-list.png", lambda: between(t, t.p.get_by_text(re.compile(r"^미체결 \d+건")).first, t.p.locator(".dk-orders").last, mx, 18))
        t.p.set_viewport_size({"width": W_DESK, "height": 960})
        t.top().click("미리보기")
        t.p.get_by_role("dialog").wait_for(timeout=20_000)
        t.p.wait_for_timeout(600)
        snap(t, "22-orders-confirm.png", lambda: box(t, "[role=dialog]", pad=8))
        t.p.keyboard.press("Escape"); t.idle()

        t.open("engine").click("점검 미리보기")
        t.p.get_by_text("아직 아무것도 바꾸지 않았습니다").wait_for(timeout=90_000)
        tall(t, 1500)
        # 이 화면의 아래쪽에는 이 PC의 폴더 경로가 보인다 → 그 부분은 찍지 않는다
        snap(t, "23-engine-check.png", lambda: between(t, t.p.locator(".st-key-desk_band").first, t.p.get_by_role("button", name="닫기", exact=True).first, mx, 16))
        head = t.p.get_by_role("heading", name=re.compile("토스증권 연결")).first
        snap(t, "24-engine-connect.png", lambda: between(t, head, t.p.get_by_text(re.compile("^한도")).first, (head.bounding_box()["x"] - 12, mx[1]), 14))
        t.p.set_viewport_size({"width": W_DESK, "height": 960})
        t.top().click("전체 정지")
        t.p.locator(".dk-kill").first.wait_for(timeout=20_000)
        t.idle(600)
        snap(t, "25-engine-stopped.png", lambda: box(t, ".st-key-desk_band", ".dk-kill", pad=14))


def perf(browser, folder: Path) -> None:
    """성과: 자산 곡선 · 세금 원장 · 출구 규칙 시험."""
    T.W.showcase(folder)
    with T._serve(folder, DESK_TEST_PERF="1", **QUIET) as url:
        t = T.Tab(browser, url, W_DESK, 960, color_scheme="light")
        t.open("performance")
        tall(t, 2600)
        main = t.p.locator("[data-testid=stMainBlockContainer]").bounding_box()
        mx = (main["x"] + 20, main["x"] + main["width"] - 20)
        text = lambda s, **k: t.p.get_by_text(s, **k).first                                   # noqa: E731
        head = lambda s: t.p.get_by_role("heading", name=re.compile(s)).first                 # noqa: E731
        band, views = t.p.locator(".st-key-desk_band").first, t.p.locator(".st-key-desk-perf-view").first

        def view(name: str) -> None:
            views.get_by_text(name, exact=True).click()
            t.idle(1800)
            t.top()

        snap(t, "50-perf-equity.png", lambda: between(t, band, text("표로 보기"), mx, 14))
        snap(t, "51-perf-flows.png", lambda: between(t, head("입출금 기록"), t.button("기록").last, mx, 16))
        view("세금 원장")
        snap(t, "52-perf-tax.png", lambda: between(t, views, text("결제일 기준입니다"), mx, 14))
        snap(t, "53-perf-tax-rows.png", lambda: between(t, head("^매도 "), text("참고용입니다"), mx, 14))
        view("출구 규칙 시험")
        snap(t, "54-perf-exits.png", lambda: between(t, views, t.p.locator(".dk-exits").first, mx, 14))


def confirm(browser, folder: Path) -> None:
    """자동 매도를 켤 때의 확인 창(페이퍼)."""
    T.W.write_data(folder)
    with T._serve(folder, **QUIET) as url:
        t = T.Tab(browser, url, W_DESK, 960, color_scheme="light")
        t.open().click("예시로보틱스 선택")
        t.radio("desk-mode-stop-US-EXRB", "자동 매도")
        t.p.get_by_role("dialog").wait_for(timeout=20_000)
        t.p.wait_for_timeout(600)
        snap(t, "15-desk-auto-confirm.png", lambda: box(t, "[role=dialog]", pad=8))


# ---------------------------------------------------------------- 실전 모양(가짜 증권사) — 빨간 띠, 동의 체크, 잔고 맞추기
def live(browser, folder: Path) -> None:
    import json

    T.W.write_data(folder, "live")
    book = folder / "holdings.json"
    d = json.loads(book.read_text(encoding="utf-8"))
    next(h for h in d["holdings"] if h["ticker"] == "EXPH")["shares"] = 20          # 증권사에는 25주 — 잔고와 다른 장부
    book.write_text(json.dumps(d, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    with T._serve(folder, "live", **QUIET) as url:
        t = T.Tab(browser, url, W_DESK, 960, color_scheme="light")
        t.open().click("가상바이오 선택")
        t.radio("desk-in-stop_basis-KR-999010", "장중 도달").radio("desk-mode-stop-KR-999010", "자동 매도")
        dlg = t.p.get_by_role("dialog")
        dlg.wait_for(timeout=20_000)
        t.p.wait_for_timeout(600)
        snap(t, "30-live-confirm.png", lambda: box(t, "[role=dialog]", pad=8))
        dlg.get_by_text("실제 계좌에서 자동으로 매도되는 것에 동의합니다").click(); t.idle()
        t.click("자동 매도 켜기")
        tall(t, 2100)
        snap(t, "31-live-top.png", lambda: box(t, ".st-key-desk_band", ".dk-tiles", pad=14))
        snap(t, "32-live-list.png", lambda: box(t, ".st-key-desk_list", pad=14))
        t.p.set_viewport_size({"width": W_DESK, "height": 960})
        t.top()
        if t.button("비교하고 맞추기").count():
            t.click("비교하고 맞추기")
            t.p.get_by_role("dialog").wait_for(timeout=30_000)
            t.p.wait_for_timeout(800)
            snap(t, "33-live-sync.png", lambda: box(t, "[role=dialog]", pad=8))
        else:
            print("  (잔고 차이 안내가 보이지 않아 33번은 건너뜀)")


# ---------------------------------------------------------------- 휴대폰, 밖에서 들어올 때의 비밀번호
PHONE_HOST = "stock-pc.tail0000.ts.net"         # 지어낸 이름. 브라우저가 이 이름을 이 PC로 풀게 한다(main의 host-resolver-rules)


def mobile(browser, folder: Path) -> None:
    T.W.showcase(folder)
    phone = dict(device_scale_factor=2, has_touch=True, is_mobile=True, color_scheme="light")
    with T._serve(folder, REMOTE_PASSWORD="example-password-2026", **QUIET) as url:
        port = url.rsplit(":", 1)[1]
        t = T.Tab(browser, f"http://{PHONE_HOST}:{port}", 390, 844, **phone)
        t.p.goto(t.url + "/holdings")
        t.p.get_by_label("비밀번호").wait_for(timeout=60_000)
        t.p.wait_for_timeout(500)
        t.p.screenshot(path=str(OUT / "40-phone-password.png"), clip={"x": 0, "y": 0, "width": 390, "height": 420})
        print("  저장 40-phone-password.png")
        t.p.get_by_label("비밀번호").fill("example-password-2026"); t.p.get_by_label("비밀번호").press("Enter")
        t.p.locator(".dk-band").first.wait_for(timeout=60_000)
        t.idle(800)
        t.p.set_viewport_size({"width": 390, "height": 1130})
        t.p.wait_for_timeout(900)
        snap(t, "41-phone-holdings.png")


# ---------------------------------------------------------------- 구성도·연혁 그림(tools/diagrams/*.html → docs/img/history/*.png)
def diagrams(browser, folder: Path) -> None:
    out = ROOT / "docs" / "img" / "history"
    out.mkdir(parents=True, exist_ok=True)
    page = browser.new_context(viewport={"width": 1300, "height": 900}, device_scale_factor=2, color_scheme="light").new_page()
    for src in sorted((ROOT / "tools" / "diagrams").glob("*.html")):
        page.goto(src.as_uri())
        page.wait_for_timeout(300)
        page.locator(".sheet").screenshot(path=str(out / f"{src.stem}.png"))
        print("  저장", f"history/{src.stem}.png")


PARTS = {"screener": screener, "desk": desk, "perf": perf, "confirm": confirm, "live": live, "mobile": mobile, "diagrams": diagrams}


def main(argv: list[str]) -> int:
    from playwright.sync_api import sync_playwright

    OUT.mkdir(parents=True, exist_ok=True)
    want = [a for a in argv if a in PARTS] or list(PARTS)
    with sync_playwright() as p:
        browser = p.chromium.launch(args=[f"--host-resolver-rules=MAP {PHONE_HOST} 127.0.0.1"])
        try:
            for name in want:
                print(name)
                with tempfile.TemporaryDirectory(prefix=f"manual-{name}-", ignore_cleanup_errors=True) as d:     # 예시 장부는 찍고 나면 지운다
                    try:
                        PARTS[name](browser, Path(d))
                    except Exception as e:  # noqa: BLE001 — 한 묶음이 멈춰도 다음 묶음은 찍는다
                        FAILED.append(name)
                        print("  묶음 중단", name, "—", str(e).splitlines()[0][:200])
        finally:
            browser.close()
    if FAILED:
        print("찍지 못한 것:", ", ".join(FAILED))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
