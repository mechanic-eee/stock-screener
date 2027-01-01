"""Tests for the draggable bracket chart (screener/ui/bracket_chart).

Always run: tick table JS == Python, tick stepping, input normalization.
Run only where Playwright + chromium exist (skipped on CI): the demo page is served
and driven for real — mouse, touch, keyboard, Python -> chart sync, dark theme.

    python tests/test_bracket_chart.py                 # everything available here
    python tests/test_bracket_chart.py --screenshots   # also refresh docs/img/bracket-chart-*.png
"""
from __future__ import annotations

import ast
import json
import os
import random
import re
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HTML = ROOT / "src/screener/ui/bracket_chart/frontend/index.html"
IMG = ROOT / "docs/img"


# ---------------------------------------------------------------- pure logic
def test_js_table_matches_python() -> None:
    from screener.trading import ticks
    src = HTML.read_text(encoding="utf-8")

    def const(name: str):
        m = re.search(rf"\b{name} = (\[\[.*?\]\]|[\d.]+)", src)
        assert m, f"{name} missing in index.html"
        return json.loads(m.group(1))

    assert [tuple(r) for r in const("KR_TICKS")] == list(ticks.KR_TICKS)
    assert const("KR_TICK_TOP") == ticks.KR_TICK_TOP
    assert const("US_TICK") == float(ticks.US_TICK)
    assert const("US_TICK_SUB_DOLLAR") == float(ticks.US_TICK_SUB_DOLLAR)
    assert not re.search(r"""(src|href)\s*=\s*["']https?:""", src), "component must not load anything external"


def test_preset_notes_match_python() -> None:
    """프리셋 버튼의 설명(2027-01 검증 결과)은 화면의 도움말과 같은 문장이다: screener/evidence.py 가 원본."""
    from screener import evidence
    src = HTML.read_text(encoding="utf-8")
    assert f'"2.5×ATR": "{evidence.STOP_NOTE}"' in src and f'"+2R": "{evidence.HALF_TP_NOTE}"' in src
    assert '"' not in evidence.STOP_NOTE + evidence.HALF_TP_NOTE       # 버튼의 title="…" 안에 들어간다


def test_step() -> None:
    from screener.ui import ticks as ui
    assert ui.step("KR", 1999, 1) == 2000 and ui.step("KR", 2000, 1) == 2005
    assert ui.step("KR", 2000, -1) == 1999 and ui.step("KR", 500_000, -1) == 499_500
    assert ui.step("KR", 499_500, 2) == 501_000
    assert ui.step("US", 0.9999, 1) == 1.0 and ui.step("US", 1.0, -1) == 0.9999
    assert ui.step("US", 36.58, -10) == 36.48 and ui.step("US", 0.0001, -5) == 0.0001


def test_normalization() -> None:
    import numpy as np
    import pandas as pd
    from screener.ui import bracket_chart as pkg
    df = pd.DataFrame({"Open": [2, 1, np.nan], "High": [3, 2, 2], "Low": [1, 1, 1], "Close": [2, 2, 2]},
                      index=pd.to_datetime(["2026-01-03", "2026-01-02", "2026-01-05"]))
    assert pkg._bars(df) == [["2026-01-02", 1, 2, 1, 2], ["2026-01-03", 2, 3, 1, 2]]   # sorted, NaN row dropped
    assert pkg._bars([{"date": "2026-01-02", "open": 1, "high": 2, "low": 1, "close": 2}]) == [["2026-01-02", 1, 2, 1, 2]]
    assert pkg._bars(None) == []
    assert pkg._level("US", 36.584) == 36.58 and pkg._level("KR", 81_440) == 81_400
    assert pkg._level("US", 0) is None and pkg._level("US", float("nan")) is None and pkg._level("US", None) is None
    assert pkg._date(pd.NaT) is None and pkg._date(pd.Timestamp("2026-03-02")) == "2026-03-02"


# ---------------------------------------------------------------- browser
def _free_port() -> int:
    with socket.socket() as s:         # from the OS, so parallel test runs never share a server
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _result(page, market: str = "US"):
    """The dict bracket_chart() returned to Python, as printed by the demo."""
    t = page.get_by_text(re.compile(rf"^{market} result = ")).first.inner_text()
    return ast.literal_eval(t.split(" = ", 1)[1])


def _wait(page, cond, what: str, market: str = "US"):
    end = time.time() + 15
    r = None
    while time.time() < end:
        r = _result(page, market)
        if r and cond(r):
            page.wait_for_timeout(250)     # let the echo of this run reach the chart
            return r
        page.wait_for_timeout(100)
    raise AssertionError(f"{what}: timed out, last result {r}")


def _runs(page) -> int:
    return int(re.search(r"runs=(\d+)", page.get_by_text(re.compile("runs=")).inner_text()).group(1))


def _open(page, url: str):
    page.goto(url)
    for t in ("US", "KR"):
        page.get_by_text(re.compile(rf"^{t} result = ")).wait_for(timeout=60_000)
    us, kr = (page.frame_locator("iframe[title*='bracket_chart']").nth(i) for i in (0, 1))
    us.locator(".handle.stop .pill").wait_for()
    kr.locator(".handle.tp .pill").wait_for()
    page.wait_for_timeout(500)
    return us, kr


def _line(fr, kind: str) -> float:
    return float(fr.locator(f".handle.{kind}").get_attribute("aria-valuenow"))


def _mid(loc):
    b = loc.bounding_box()
    return b["x"] + b["width"] / 2, b["y"] + b["height"] / 2


def _check_tick_parity(page) -> None:
    from screener.ui import ticks as ui
    rng = random.Random(3)
    cases = [("KR", p) for b, _ in ui.KR_TICKS for p in (b - 1, b - 0.5, b, b + 1, b * 1.0123)]
    cases += [("KR", round(10 ** rng.uniform(1, 6.3), 2)) for _ in range(600)]
    cases += [("US", p) for p in (0.00001, 0.0001, 0.29, 0.99994, 0.99995, 0.99999, 1.0, 1.005, 36.585, 1234.565)]
    cases += [("US", max(0.0001, round(10 ** rng.uniform(-3, 3.5), rng.choice((2, 3, 4, 6))))) for _ in range(1200)]
    page.goto(HTML.as_uri())
    js = page.evaluate("""cs => cs.map(([m, p]) => { const T = BracketTicks;
        return [T.tickSize(m, p), T.down(m, p), T.up(m, p), T.nearest(m, p), T.step(m, p, 3), T.step(m, p, -3)]; })""",
                       [list(c) for c in cases])
    for (m, p), got in zip(cases, js):
        want = [ui.tick_size(m, p), ui.round_down(m, p), ui.round_up(m, p), ui.round_nearest(m, p),
                ui.step(m, p, 3), ui.step(m, p, -3)]
        assert got == want, f"{m} {p!r}: js={got} py={want}"
    print(f"  ok  tick functions: JS == Python on {len(cases)} prices")


def _desktop(browser, url: str, shots: bool) -> None:
    page = browser.new_page(viewport={"width": 1180, "height": 980}, color_scheme="light")
    _check_tick_parity(page)
    us, kr = _open(page, url)
    assert _result(page) is None, "no action yet -> None"

    # 1) mouse drag of the stop; Python hears about it once, on release
    x, y = _mid(us.locator(".handle.stop .pill"))
    before, runs = _line(us, "stop"), _runs(page)
    page.mouse.move(x, y); page.mouse.down()
    for i in range(1, 13):
        page.mouse.move(x, y + 3 * i)
    page.wait_for_timeout(600)
    mid = _line(us, "stop")
    assert mid < before and _result(page) is None and _runs(page) == runs, "nothing may be sent while dragging"
    assert us.locator(".handle.stop .more").is_visible()
    page.mouse.up()
    r = _wait(page, lambda r: r["event"] == "drag_end", "drag stop")
    assert r["stop"] == mid == _line(us, "stop") and r["seq"] == 1 and r["take_profit"] is None, r
    assert _runs(page) == runs + 1
    assert float(page.get_by_label("손절가").first.input_value()) == r["stop"]
    print(f"  ok  mouse drag: {before} -> {r['stop']}, one rerun")

    # 1b) drag by the line itself, far from the label; Escape gives the old value back
    b = us.locator(".handle.stop .strip").bounding_box()
    page.mouse.move(b["x"] + b["width"] - 120, b["y"] + 7); page.mouse.down()
    page.mouse.move(b["x"] + b["width"] - 120, b["y"] + 60, steps=5)
    assert _line(us, "stop") != r["stop"]
    page.keyboard.press("Escape"); page.mouse.up()
    page.wait_for_timeout(500)
    assert _line(us, "stop") == r["stop"] and _result(page)["seq"] == 1
    print("  ok  Escape cancels a drag")

    # 2) add / drag / remove the take-profit
    us.get_by_role("button", name="익절선 추가").click()
    r = _wait(page, lambda r: r["event"] == "add_tp", "add tp")
    assert r["take_profit"] > 44.10
    x, y = _mid(us.locator(".handle.tp .pill"))
    page.mouse.move(x, y); page.mouse.down(); page.mouse.move(x, y + 25, steps=5); page.mouse.up()
    r2 = _wait(page, lambda q: q["seq"] > r["seq"], "drag tp")
    assert r2["take_profit"] < r["take_profit"] and r2["stop"] == r["stop"]
    us.locator("#card-tp").get_by_role("button", name="삭제").click()
    r = _wait(page, lambda r: r["event"] == "clear_tp", "clear tp")
    assert r["take_profit"] is None and "익절 없음" in us.locator(".handle.tp.ghost .pill").inner_text()
    print("  ok  take-profit add / drag / remove")

    # 2b) the plot itself: press above the price = take-profit, below = stop; the line follows the mouse
    plot = us.locator("canvas")
    b = plot.bounding_box()
    now_y = b["y"] + us.locator("body").evaluate("() => yOf(A.last)")
    right = b["x"] + b["width"] * .62
    page.mouse.move(right, now_y - 60)
    page.wait_for_timeout(150)
    seq, runs = r["seq"], _runs(page)
    page.mouse.down()
    first = _line(us, "tp")
    page.mouse.move(right, now_y - 95, steps=6)
    assert _line(us, "tp") > first > 44.10 and _runs(page) == runs, "the line follows; nothing is sent while dragging"
    page.mouse.move(right, now_y + 80, steps=8)          # dragged past the current price: stays a target, one tick above
    assert _line(us, "tp") == 44.11
    page.mouse.move(right, now_y - 70, steps=6); page.mouse.up()
    r = _wait(page, lambda q: q["seq"] == seq + 1, "press above the price")
    assert r["event"] == "drag_end" and r["take_profit"] == _line(us, "tp") > 44.10, r
    old_stop = r["stop"]
    page.mouse.click(right, now_y + 70)                   # a plain click is enough, and it lands where it was clicked
    r = _wait(page, lambda q: q["seq"] == seq + 2, "click below the price")
    want = us.locator("body").evaluate("(_, y) => BracketTicks.nearest(A.market, pAt(y))", now_y + 70 - b["y"])
    assert r["stop"] != old_stop and abs(r["stop"] - want) <= 0.03 * want and r["stop"] < 44.10, (r, want)
    page.mouse.move(right, now_y + 40); page.mouse.down(); page.mouse.move(right, now_y + 90, steps=4)
    page.keyboard.press("Escape"); page.mouse.up(); page.wait_for_timeout(400)
    assert _line(us, "stop") == r["stop"] and _result(page)["seq"] == r["seq"], "Escape gives the old value back"
    us.locator("#card-tp").get_by_role("button", name="삭제").click()
    r = _wait(page, lambda q: q["event"] == "clear_tp" and q["seq"] > r["seq"], "clear tp 2")

    # 2c) the dashed label of a missing line can be picked up where it waits
    x, y = _mid(us.locator(".handle.tp.ghost .pill"))
    page.mouse.move(x, y); page.mouse.down(); page.mouse.move(x, now_y + 60, steps=8)
    assert _line(us, "tp") == 44.11, "a new target cannot be dragged below the current price"
    page.mouse.move(x, y - 20, steps=6); page.mouse.up()
    r = _wait(page, lambda q: q["seq"] > r["seq"], "ghost pick-up")
    assert r["take_profit"] == _line(us, "tp") > 44.10 and us.locator(".handle.tp.ghost").count() == 0, r
    h = us.locator("#app").evaluate("e => e.getBoundingClientRect().height")
    page.mouse.move(right, now_y - 20); page.wait_for_timeout(200)
    assert "종" in us.locator("#hover").inner_text() and us.locator("#tip").is_hidden()
    assert us.locator("#app").evaluate("e => e.getBoundingClientRect().height") == h, "hovering must not move the chart"
    page.mouse.move(5, 5)
    us.locator("#card-tp").get_by_role("button", name="삭제").click()
    r = _wait(page, lambda q: q["event"] == "clear_tp" and q["seq"] > r["seq"], "clear tp 3")
    print("  ok  press or click anywhere on the chart; dashed label of a missing line; Escape")

    # 3) presets (US: stop above entry -> R measured from the current price)
    us.get_by_role("button", name="2.5×ATR").click()
    r = _wait(page, lambda r: r["event"] == "preset", "preset stop")
    assert r["stop"] == 39.52, r                       # 44.10 - 2.5*1.83 = 39.525 -> down
    us.get_by_role("button", name="+2R").click()
    r = _wait(page, lambda r: r["take_profit"], "preset +2R")
    assert r["take_profit"] == 53.26, r                # 44.10 + 2*4.58
    assert "1 : 2.0" in us.locator("#rr").inner_text()
    us.locator("#card-stop").get_by_role("button", name="본전").click()
    r = _wait(page, lambda r: r["stop"] == 21.36, "preset breakeven")
    kr.get_by_role("button", name="+3R").click()       # KR: stop below entry -> R = 77,900 - 74,700
    k = _wait(page, lambda r: r["event"] == "preset", "KR +3R", "KR")
    assert k["take_profit"] == 87_500, k
    us.locator("#reset").click()
    r = _wait(page, lambda r: r["event"] == "reset", "reset")
    assert (r["stop"], r["take_profit"]) == (36.58, None)
    print("  ok  presets and 되돌리기")

    # 4) Python -> chart
    box = page.get_by_label("손절가").first
    box.fill("37.25"); box.press("Enter")
    page.wait_for_timeout(1200)
    assert _line(us, "stop") == 37.25
    box.fill("44.80"); box.press("Enter")
    page.wait_for_timeout(1200)
    assert "바로 매도" in us.locator("#card-stop .chip").inner_text()
    # a stop above the price can no longer be the sale price: show the result of selling now, not at 44.80
    now = us.locator("#card-stop dd b").first.inner_text()
    assert "지금 팔면" in us.locator("#card-stop").inner_text() and now == "+$909.60", now      # (44.10 - 21.36) * 40
    assert "지금 팔면" in us.locator(".handle.stop .pill").inner_text()
    page.get_by_role("button", name="변경 취소").first.click()
    page.wait_for_timeout(1200)
    assert _line(us, "stop") == 36.58
    page.get_by_label("익절가").first.fill("150"); page.get_by_label("익절가").first.press("Enter")
    page.wait_for_timeout(1200)                         # far away: edge label, candles keep their scale
    assert "▲ 익절" in us.locator(".handle.tp .pill").inner_text()
    us.locator("#reset").click()
    _wait(page, lambda r: r["event"] == "reset" and r["take_profit"] is None, "reset 2")
    print("  ok  number input / 변경 취소 move the line; edge label when out of range")

    # 5) keyboard: a burst of presses is one update
    s0, h = _result(page)["seq"], us.locator(".handle.stop")
    h.focus()
    for _ in range(3):
        page.keyboard.press("ArrowUp")
    page.keyboard.press("Shift+ArrowDown")
    r = _wait(page, lambda r: r["seq"] > s0, "keyboard")
    assert r["stop"] == 36.51 and r["seq"] == s0 + 1, r
    print("  ok  keyboard: ticks, one update per burst")

    # 6) two quick drags: the echo of the first must not pull the line back
    s0 = _result(page)["seq"]
    for dy in (20, 30):
        x, y = _mid(us.locator(".handle.stop .pill"))
        page.mouse.move(x, y); page.mouse.down(); page.mouse.move(x, y + dy, steps=3); page.mouse.up()
    want = _line(us, "stop")
    r = _wait(page, lambda r: r["seq"] == s0 + 2, "two drags")
    assert r["stop"] == want == _line(us, "stop")

    # 7) locked
    page.get_by_text("자동 매도 켜짐 (잠금)").first.click()
    us.locator("#lock").wait_for()
    x, y = _mid(us.locator(".handle.stop .pill"))
    page.mouse.move(x, y); page.mouse.down(); page.mouse.move(x, y - 40, steps=4); page.mouse.up()
    page.wait_for_timeout(500)
    assert _line(us, "stop") == want and _result(page)["seq"] == s0 + 2
    page.get_by_text("자동 매도 켜짐 (잠금)").first.click()
    us.locator("#lock").wait_for(state="hidden")
    print("  ok  rapid drags keep the last value; locked chart ignores drags")

    if shots:
        us.locator("#reset").click()
        us.get_by_role("button", name="+2R").click()
        page.wait_for_timeout(800)
        x, y = _mid(us.locator(".handle.stop .pill"))
        page.mouse.move(x, y); page.mouse.down(); page.mouse.move(x, y + 18, steps=4)
        page.wait_for_timeout(200)
        page.screenshot(path=IMG / "bracket-chart-desktop.png")
        page.mouse.up()
    page.close()


def _mobile(browser, url: str, shots: bool) -> None:
    ctx = browser.new_context(viewport={"width": 390, "height": 844}, device_scale_factor=2,
                              has_touch=True, is_mobile=True, color_scheme="light")
    page = ctx.new_page()
    us, kr = _open(page, url)
    cdp = ctx.new_cdp_session(page)

    def touch(kind, x=0.0, y=0.0):
        cdp.send("Input.dispatchTouchEvent",
                 {"type": kind, "touchPoints": [] if kind == "touchEnd" else [{"x": x, "y": y}]})

    def swipe(x, y, dy, end=True):
        touch("touchStart", x, y)
        for i in range(1, 11):
            touch("touchMove", x, y + dy * i / 10); page.wait_for_timeout(16)
        if end:
            touch("touchEnd")

    scroll = "() => document.querySelector('[data-testid=stMain]').scrollTop"
    kr.locator(".handle.stop .pill").scroll_into_view_if_needed()
    page.wait_for_timeout(300)
    top, before = page.evaluate(scroll), _line(kr, "stop")
    x, y = _mid(kr.locator(".handle.stop .pill"))
    swipe(x, y, 30, end=False)
    if shots:
        page.wait_for_timeout(200)
        page.screenshot(path=IMG / "bracket-chart-mobile.png")
    touch("touchEnd")
    r = _wait(page, lambda r: r["event"] == "drag_end", "touch drag", "KR")
    assert r["stop"] < before and r["stop"] == _line(kr, "stop"), r
    assert page.evaluate(scroll) == top, "dragging a label must not scroll the page"

    # a swipe that starts elsewhere on the chart scrolls and changes nothing
    c = kr.locator("canvas").bounding_box()
    swipe(c["x"] + c["width"] * .8, c["y"] + c["height"] * .35, -120)
    page.wait_for_timeout(600)
    assert page.evaluate(scroll) != top and _result(page, "KR")["seq"] == r["seq"]
    # a tap adds the missing line on that side, but never moves one that exists
    us.locator("canvas").scroll_into_view_if_needed(); page.wait_for_timeout(300)
    c, y_now = us.locator("canvas").bounding_box(), us.locator("body").evaluate("() => yOf(A.last)")
    stop = _line(us, "stop")
    page.touchscreen.tap(c["x"] + c["width"] * .6, c["y"] + y_now + 50); page.wait_for_timeout(500)
    assert _line(us, "stop") == stop and _result(page) is None
    page.touchscreen.tap(c["x"] + c["width"] * .6, c["y"] + y_now - 45)
    t = _wait(page, lambda q: q["event"] == "add_tp", "tap adds the target")
    assert t["take_profit"] == _line(us, "tp") and t["stop"] == stop, t
    for fr in (us, kr):
        over = fr.locator("body").evaluate("b => document.documentElement.scrollWidth - innerWidth")
        assert over <= 0, f"horizontal overflow {over}px at 390px"
    print(f"  ok  390px touch drag: {before} -> {r['stop']}, page scroll unaffected")
    ctx.close()


def _dark(browser, url: str, shots: bool) -> None:
    page = browser.new_page(viewport={"width": 1180, "height": 900}, color_scheme="dark")
    us, kr = _open(page, url)
    assert us.locator("html.dark").count() == 1
    bg = us.locator("body").evaluate("b => getComputedStyle(b).backgroundColor")
    host = page.locator("[data-testid=stApp]").evaluate("b => getComputedStyle(b).backgroundColor")
    assert bg == host, (bg, host)
    if shots:
        kr.locator("#plot").scroll_into_view_if_needed()
        page.get_by_text("국내 종목").scroll_into_view_if_needed()
        page.wait_for_timeout(400)
        page.screenshot(path=IMG / "bracket-chart-dark.png")
    print("  ok  dark theme follows Streamlit")
    page.close()


def browser_tests(shots: bool) -> bool:
    try:
        from playwright.sync_api import Error, sync_playwright
    except ImportError:
        print("  skip browser tests: playwright not installed")
        return False
    with sync_playwright() as p:
        try:
            browser = p.chromium.launch()
        except Error as e:
            print("  skip browser tests: no chromium (" + str(e).splitlines()[0][:90] + ")")
            return False
        port = _free_port()
        proc = subprocess.Popen(
            [sys.executable, "-m", "streamlit", "run", str(ROOT / "tools/demo_bracket.py"),
             "--server.port", str(port), "--server.address", "127.0.0.1", "--server.headless", "true",
             "--server.fileWatcherType", "none"],
            cwd=ROOT, env={**os.environ, "PYTHONIOENCODING": "utf-8"},
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            url = f"http://127.0.0.1:{port}"
            for _ in range(120):
                try:
                    urllib.request.urlopen(url + "/_stcore/health", timeout=1).read()
                    break
                except OSError:
                    assert proc.poll() is None, "streamlit exited"
                    time.sleep(0.5)
            else:
                raise AssertionError("streamlit did not start")
            for part in (_desktop, _mobile, _dark):
                part(browser, url, shots)
        finally:
            browser.close()
            proc.terminate()               # our own child only
            proc.wait(timeout=15)
    return True


def main() -> int:
    for t in (test_js_table_matches_python, test_preset_notes_match_python, test_step, test_normalization):
        t()
        print("  ok ", t.__name__)
    ran = browser_tests("--screenshots" in sys.argv)
    print("bracket chart tests passed" + ("" if ran else " (browser part skipped)"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
