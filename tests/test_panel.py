import re
import unittest
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from app import chart_data
from usage import Quota, QuotaHistory

try:
    from playwright.sync_api import expect, sync_playwright
except ImportError:
    sync_playwright = None


EDGE = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")
PANEL = Path(__file__).resolve().parents[1] / "panel.html"
SHADOW_MARGIN = 16
BOTTOM_SHADOW_MARGIN = 6


@unittest.skipUnless(sync_playwright and EDGE.is_file(), "Edge and Playwright are required for panel tests")
class PanelTests(unittest.TestCase):
    def test_popup_slides_the_full_viewport_and_can_reverse(self):
        with sync_playwright() as runtime:
            browser = runtime.chromium.launch(executable_path=str(EDGE))
            page = browser.new_page(viewport={"width": 395, "height": 500})
            page.add_init_script("""
                window.slideCompletions = [];
                window.qt = {webChannelTransport: {}};
                window.QWebChannel = function (_, ready) {
                    ready({objects: {hud: {
                        resize() {},
                        setPopupMaskHeight() {},
                        popupSlideFinished(...args) { window.slideCompletions.push(args); },
                    }}});
                };
            """)
            page.goto(PANEL.as_uri() + "?layout=popup&slide=1")
            self.assertEqual(page.evaluate("typeof window.hudSetPopupOpen"), "function")
            top = "() => document.querySelector('.cq-window').getBoundingClientRect().top"
            self.assertGreaterEqual(page.evaluate(top), 500)
            resting_top = 500 - BOTTOM_SHADOW_MARGIN - page.locator(".cq-window").bounding_box()["height"]
            opening = page.evaluate("""
                async () => {
                    const shell = document.querySelector('.cq-window');
                    await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
                    window.hudSetPopupOpen(true, 1);
                    const style = getComputedStyle(shell);
                    const timing = { duration: style.transitionDuration, easing: style.transitionTimingFunction };
                    const frames = [];
                    for (let frame = 0; frame < 600; frame++) {
                        await new Promise(requestAnimationFrame);
                        frames.push([performance.now(), shell.getBoundingClientRect().top]);
                        if (window.slideCompletions.some(([, revision]) => revision === 1)) break;
                    }
                    return { timing, frames };
                }
            """)
            self.assertEqual(opening["timing"]["duration"], "0.345s")
            self.assertEqual(opening["timing"]["easing"], "cubic-bezier(0.25, 0.65, 0.35, 1)")
            frames = opening["frames"]
            tops = [top_y for _, top_y in frames]
            self.assertGreater(len(set(tops)), 3)
            self.assertEqual(tops, sorted(tops, reverse=True))
            self.assertAlmostEqual(tops[-1], resting_top, delta=1)
            moving = [(t, y) for t, y in frames if resting_top + 1 < y < tops[0] - 1]
            if len(moving) >= 4:
                v_early = (moving[0][1] - moving[1][1]) / max(1, moving[1][0] - moving[0][0])
                v_late = (moving[-2][1] - moving[-1][1]) / max(1, moving[-1][0] - moving[-2][0])
                self.assertGreater(v_early, v_late)
            page.evaluate("window.hudSetPopupOpen(false, 2)")
            page.wait_for_function("""restingTop => {
                const top = document.querySelector('.cq-window').getBoundingClientRect().top;
                return top > restingTop + 35 && top < 460;
            }""", arg=resting_top)
            page.evaluate("window.hudSetPopupOpen(true, 3)")
            page.wait_for_function("() => window.slideCompletions.some(([, revision]) => revision === 3)")
            self.assertFalse(page.evaluate("window.slideCompletions.some(([, revision]) => revision === 2)"))
            page.evaluate("window.hudSetPopupOpen(false, 4)")
            page.wait_for_function("() => window.slideCompletions.some(([, revision]) => revision === 4)")
            self.assertGreaterEqual(page.evaluate(top), 500)
            browser.close()

    def test_reset_cards_reveal_height_smoothly_and_keep_existing_rows(self):
        now = 1796200000
        snapshot = {"now": now, "cards": [2, [now + 86400, now + 172800]]}
        with sync_playwright() as runtime:
            browser = runtime.chromium.launch(executable_path=str(EDGE))
            page = browser.new_page(viewport={"width": 395, "height": 720})
            page.add_init_script("""
                window.resizeReports = [];
                window.maskReports = [];
                window.qt = {webChannelTransport: {}};
                window.QWebChannel = function (_, ready) {
                    ready({objects: {hud: {
                        resize(height) { window.resizeReports.push(height); },
                        setPopupMaskHeight(height) { window.maskReports.push(height); },
                        popupSlideFinished() {},
                    }}});
                };
            """)
            page.goto(PANEL.as_uri() + "?layout=popup&slide=1")
            page.evaluate("window.hudSetData", snapshot)
            page.evaluate("window.hudSetPopupOpen(true, 1, false)")
            collapsed_height = page.evaluate("() => Math.ceil(document.querySelector('.cq-window').getBoundingClientRect().height)")
            self.assertEqual(page.evaluate("window.maskReports.at(-1)"), collapsed_height)
            page.evaluate("() => { window.resizeReports.length = 0; window.maskReports = window.maskReports.slice(-1); }")
            heights = """
                async () => {
                    const panel = document.getElementById('codex-quota-charts');
                    const surface = panel.querySelector('.cq-window');
                    const details = panel.querySelector('.cq-resets');
                    const height = () => Math.ceil(surface.getBoundingClientRect().height);
                    const start = height();
                    const wasOpen = details.open;
                    const targetBlock = wasOpen ? 0 : details.querySelector('#card-list').getBoundingClientRect().height;
                    const frames = [start];
                    await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
                    details.querySelector('summary').click();
                    for (let frame = 0; frame < 600; frame++) {
                        await new Promise(requestAnimationFrame);
                        const current = height();
                        frames.push(current);
                        const blockSize = parseFloat(getComputedStyle(details, '::details-content').blockSize);
                        const settled = wasOpen ? blockSize === 0 : Math.abs(blockSize - targetBlock) < 0.5;
                        if (settled && current !== start && current === frames[frames.length - 2]) break;
                    }
                    return frames;
                }
            """
            opening = page.evaluate(heights)
            self.assertGreater(opening[-1], opening[0])
            self.assertGreater(len(set(opening)), 3)
            self.assertEqual(opening, sorted(opening))
            self.assertAlmostEqual(
                page.locator(".cq-window").evaluate("node => node.getBoundingClientRect().bottom"),
                720 - BOTTOM_SHADOW_MARGIN,
                delta=1,
            )
            page.evaluate("""() => { window.firstCard = document.querySelector('#card-list li'); }""")
            page.evaluate("window.hudSetData", {**snapshot, "now": now + 5})
            self.assertTrue(page.evaluate("window.firstCard === document.querySelector('#card-list li')"))
            closing = page.evaluate(heights)
            self.assertEqual(closing[-1], opening[0])
            self.assertGreater(len(set(closing)), 3)
            self.assertEqual(closing, sorted(closing, reverse=True))
            self.assertEqual(page.evaluate("window.resizeReports"), [])
            mask_values = page.evaluate("window.maskReports")
            self.assertEqual(mask_values[0], collapsed_height)
            self.assertEqual(mask_values, [collapsed_height, 0, collapsed_height])
            expect(page.get_by_role("button", name="收起", exact=True)).to_be_visible(timeout=1500)
            browser.close()

    def test_five_hour_view_switches_trend_and_honors_account_preference(self):
        now = int(datetime.fromisoformat("2026-12-03T16:00:00+08:00").timestamp())
        snapshot = {
            "now": now, "plot_start": now - 86400, "account_revision": 1, "show_five_hour": True,
            "quota": {"remaining": 68, "reset_at": now + 477000},
            "estimate": {"basis_seconds": 10800, "rate_per_hour": 0.4, "empty_at": now + 612000, "at_reset": 15},
            "points": [[now - 600, 69], [now - 300, 68]],
            "five_hour": {
                "window_seconds": 18000, "plot_start": now - 9000,
                "quota": {"remaining": 64, "reset_at": now + 9000},
                "estimate": {"basis_seconds": 3600, "rate_per_hour": 32, "empty_at": now + 7200, "at_reset": 0},
                "points": [[now - 3600, 96], [now - 300, 67]],
            },
        }
        with sync_playwright() as runtime:
            browser = runtime.chromium.launch(executable_path=str(EDGE))
            page = browser.new_page(viewport={"width": 320, "height": 720})
            page.add_init_script("""
                window.preferenceWrites = [];
                window.qt = { webChannelTransport: {} };
                window.QWebChannel = function (_, ready) {
                    ready({objects: {hud: {
                        resize() {},
                        setFiveHourVisible(...args) { window.preferenceWrites.push(args); },
                    }}});
                };
            """)
            page.goto(PANEL.as_uri() + "?layout=popup")
            page.evaluate("window.hudSetData", snapshot)
            switch = page.get_by_role("switch", name="显示 5 小时额度")
            weekly_tile = page.locator("#tile-weekly")
            five_tile = page.locator("#tile-five")
            expect(switch).to_be_checked(timeout=1500)
            expect(page.locator("#pro-quota-row")).to_be_hidden()
            expect(page.locator("#plus-quota-row")).to_be_visible()
            self.assertEqual(page.locator(".cq-chart-windows").count(), 0)
            expect(weekly_tile).to_have_attribute("aria-pressed", "true")
            expect(five_tile).to_have_attribute("aria-pressed", "false")
            expect(page.locator("#plus-weekly-balance")).to_have_text("68")
            expect(page.locator("#five-hour-balance")).to_have_text("64")
            expect(page.locator("#plus-weekly-reset")).to_have_text("12/09 04:30")
            expect(page.locator("#five-hour-reset-time")).to_have_text("12/03 18:30")
            expect(page.locator("#forecast-status")).to_have_text("周额度 · 重置时约剩")
            expect(page.locator("#forecast-remainder")).to_have_text("15%")
            expect(page.locator("#forecast-rate")).to_have_text("速率 0.4%/h")
            expect(page.locator("#forecast-deadline")).to_be_hidden()
            self.assertIsNotNone(page.locator("#axis-exhaustion-tick").get_attribute("hidden"))
            expect(page.locator("#exhaustion-dot")).to_be_hidden()
            expect(page.locator("#chart-exhaustion")).to_be_hidden()
            expect(page.locator("#axis-reset > span")).to_have_text(["12/09", "04:30"])
            weekly_path = page.locator("#plot-observed").get_attribute("d")

            five_tile.click()
            expect(five_tile).to_have_attribute("aria-pressed", "true")
            expect(weekly_tile).to_have_attribute("aria-pressed", "false")
            forecast_label = page.locator("#forecast-status")
            forecast_deadline = page.locator("#forecast-deadline")
            expect(forecast_label).to_have_text("5 小时 · 预计耗尽")
            expect(forecast_deadline).to_have_text("12/03 18:00")
            self.assertGreaterEqual(
                forecast_deadline.bounding_box()["y"],
                forecast_label.bounding_box()["y"] + forecast_label.bounding_box()["height"],
            )
            expect(page.locator("#forecast-remainder")).to_be_hidden()
            expect(page.locator("#forecast-rate")).to_have_text("速率 32%/h")
            expect(page.locator("#axis-start > span")).to_have_text(["12/03", "13:30"])
            expect(page.locator("#axis-exhaustion > span")).to_have_text(["12/03", "18:00"])
            expect(page.locator("#axis-reset > span")).to_have_text(["12/03", "18:30"])
            self.assertIsNone(page.locator("#axis-exhaustion-tick").get_attribute("hidden"))
            expect(page.locator("#exhaustion-dot")).to_be_visible()
            expect(page.locator("#chart-exhaustion")).to_have_text("预计耗尽")
            self.assertNotEqual(page.locator("#plot-observed").get_attribute("d"), weekly_path)
            self.assertEqual(page.evaluate("document.documentElement.scrollWidth"), 320)

            switch.uncheck()
            expect(page.locator("#plus-quota-row")).to_be_hidden()
            expect(page.locator("#pro-quota-row")).to_be_visible()
            expect(page.locator("#five-hour-balance")).to_be_hidden()
            expect(page.locator("#pro-forecast-status")).to_have_text("重置时约剩")
            expect(page.locator("#pro-forecast-remainder")).to_have_text("15%")
            expect(page.locator("#pro-rate")).to_have_text("速率 0.4%/h")
            expect(page.locator("#pro-forecast-deadline")).to_be_hidden()
            self.assertEqual(page.evaluate("window.preferenceWrites"), [[False, 1]])

            page.reload()
            page.evaluate("window.hudSetData", {**snapshot, "show_five_hour": False})
            expect(switch).not_to_be_checked()
            expect(page.locator("#plus-quota-row")).to_be_hidden()
            expect(page.locator("#pro-quota-row")).to_be_visible()

            page.evaluate("window.hudSetData", {**snapshot, "account_revision": 2, "five_hour": None})
            expect(switch).to_be_hidden()
            expect(page.locator("#plus-quota-row")).to_be_hidden()
            expect(page.locator("#weekly-reset-time")).to_be_visible()
            browser.close()

    def test_plot_hover_shows_samples_gap_endpoints_and_forecast(self):
        with sync_playwright() as runtime:
            browser = runtime.chromium.launch(executable_path=str(EDGE))
            page = browser.new_page(viewport={"width": 488, "height": 720})
            page.goto(PANEL.as_uri() + "?layout=popup")
            now = 1796200000
            snapshot = {
                "now": now, "plot_start": now - 86400,
                "quota": {"remaining": 80, "reset_at": now + 86400},
                "points": [[now - 23 * 3600, 84], [now - 18 * 3600, 83], [now - 300, 80]],
                "estimate": {"basis_seconds": 3600, "rate_per_hour": 4, "empty_at": now + 72000, "at_reset": 0},
            }
            page.evaluate("window.hudSetData", snapshot)
            expect(page.locator("#pro-quota-row")).to_be_visible()
            expect(page.locator("#plus-quota-row")).to_be_hidden()
            self.assertEqual(page.locator("#speed-dial").count(), 0)
            expect(page.locator("#weekly-label")).to_have_text("周额度")
            expect(page.locator("#quota-ring #quota-balance")).to_have_text("80", timeout=1000)
            expect(page.locator("#pro-rate")).to_have_text("速率 4%/h")
            snapshot["estimate"]["rate_per_hour"] = 0.4
            snapshot["estimate"]["using_last_rate"] = True
            page.evaluate("window.hudSetData", snapshot)
            expect(page.locator("#pro-rate")).to_have_text("上次速率 0.4%/h")
            expect(page.locator("#forecast-span")).to_have_text("按上次速率")
            snapshot["estimate"].update(using_last_rate=False, basis_seconds=7200, idle_seconds=3600)
            page.evaluate("window.hudSetData", snapshot)
            expect(page.locator("#pro-rate")).to_have_text("速率 0.4%/h")
            expect(page.locator("#forecast-span")).to_have_text("2 小时 · 含空闲")

            plot = page.locator("#quota-plot")
            bounds = plot.bounding_box()

            def path_points(selector):
                return [(float(x), float(y)) for x, y in re.findall(
                    r"[ML]([\d.]+),([\d.]+)", page.locator(selector).get_attribute("d")
                )]

            def hover_at(point):
                page.mouse.move(bounds["x"] + point[0], bounds["y"] + 2)

            first, second, *_ = path_points("#plot-observed")
            tip = page.locator("#plot-hover")
            hover_at(first)
            expect(tip).to_contain_text("实测")
            expect(tip).to_contain_text("84%")
            expect(page.locator("#plot-hover-mark")).to_be_visible()
            guide = page.locator("#plot-hover-guide")
            self.assertEqual(guide.get_attribute("x1"), guide.get_attribute("x2"))
            self.assertGreater(float(guide.get_attribute("y2")), float(guide.get_attribute("y1")))
            hover_at(tuple((a + b) / 2 for a, b in zip(first, second)))
            expect(tip).to_contain_text("采样间隔")
            expect(tip).to_contain_text("84%")
            expect(tip).to_contain_text("83%")
            first, second = path_points("#plot-forecast")
            hover_at(tuple((a + b) / 2 for a, b in zip(first, second)))
            expect(tip).to_contain_text("预测")
            page.mouse.move(0, 0)
            expect(tip).to_be_hidden()
            browser.close()

    def test_quota_gap_crossing_plot_start_connects_if_the_balance_is_stable(self):
        with TemporaryDirectory() as directory, sync_playwright() as runtime:
            now = 1796200000
            start = now - 86400
            quota = Quota(73, now + 3 * 86400)
            history = QuotaHistory(Path(directory) / "history.json")
            earlier = now - 36 * 3600
            later = now - 2 * 3600
            history.record("sample", Quota(79, quota.reset_at), earlier - 120)
            history.record("sample", Quota(74, quota.reset_at), earlier)
            history.record("sample", quota, later)
            history.record("sample", quota, now - 120)
            payload = chart_data(history, "sample", quota, None, now, start)
            self.assertEqual(payload["points"][0], (earlier, 74))
            browser = runtime.chromium.launch(executable_path=str(EDGE))
            page = browser.new_page(viewport={"width": 488, "height": 720})
            page.goto(PANEL.as_uri() + "?layout=popup")
            page.evaluate("window.hudSetData", {**payload, "now": now})
            path = page.locator("#plot-observed")
            self.assertTrue(path.get_attribute("d").startswith("M6,"))
            plot = page.locator("#quota-plot").bounding_box()
            page.mouse.move(plot["x"] + 22, plot["y"] + 2)
            expect(page.locator("#plot-hover")).to_contain_text("采样间隔")
            expect(page.locator("#plot-hover-value")).to_contain_text("74%")
            expect(page.locator("#plot-hover-value")).to_contain_text("73%")

            history.record("sample", Quota(74.1, quota.reset_at), earlier)
            payload = chart_data(history, "sample", quota, None, now, start)
            page.evaluate("window.hudSetData", {**payload, "now": now})
            self.assertFalse(path.get_attribute("d").startswith("M6,"))
            browser.close()

    def test_pro_isolation_and_container_query_breakpoints_follow_card_width(self):
        now = 1796200000
        snapshot = {
            "now": now, "plot_start": now - 86400,
            "quota": {"remaining": 80, "reset_at": now + 86400},
            "estimate": {"basis_seconds": 10800, "rate_per_hour": 0.25, "empty_at": now + 720000, "at_reset": 74},
        }
        with sync_playwright() as runtime:
            browser = runtime.chromium.launch(executable_path=str(EDGE))
            # Viewport 488px => 456px card width (above 390px container breakpoint).
            page = browser.new_page(viewport={"width": 488, "height": 720}, reduced_motion="reduce")
            page.goto(PANEL.as_uri() + "?layout=popup")
            page.evaluate("window.hudSetData", snapshot)
            expect(page.locator("#pro-quota-row")).to_be_visible(timeout=1500)
            expect(page.locator("#plus-quota-row")).to_be_hidden()
            expect(page.locator("#five-hour-toggle")).to_be_hidden()
            expect(page.locator("#pro-rate")).to_have_text("速率 0.25%/h")
            expect(page.locator("#pro-forecast-status")).to_have_text("重置时约剩")
            expect(page.locator("#pro-forecast-remainder")).to_have_text("74%")
            self.assertIsNotNone(page.locator("#axis-exhaustion-tick").get_attribute("hidden"))
            expect(page.locator("#exhaustion-dot")).to_be_hidden()
            self.assertEqual(page.locator(".cq-alert-dot").count(), 0)
            self.assertEqual(page.locator("#speed-dial").count(), 0)
            self.assertEqual(
                page.locator("#pro-quota-row").evaluate("el => getComputedStyle(el).flexDirection"),
                "row",
            )
            # Viewport 410px is > 390px, but card width is 410 - 32 = 378px (<= 390px container breakpoint).
            page.set_viewport_size({"width": 410, "height": 720})
            self.assertEqual(
                page.locator("#pro-quota-row").evaluate("el => getComputedStyle(el).flexDirection"),
                "column",
            )
            browser.close()

    def test_event_dates_and_times_are_on_two_axis_lines(self):
        with sync_playwright() as runtime:
            browser = runtime.chromium.launch(executable_path=str(EDGE))
            page = browser.new_page(viewport={"width": 488, "height": 720})
            page.goto(PANEL.as_uri() + "?layout=popup")
            now = 1796200000
            for reset_hours, empty_hours, at_reset, show_warn, date, time in (
                (144, 1, 0, True, "12/02", "17:26"),
                (60, 64, 5, False, None, None),
                (60, 1440, 72, False, None, None),
            ):
                with self.subTest(empty_hours=empty_hours):
                    page.evaluate("window.hudSetData", {
                        "now": now, "plot_start": now - 24 * 3600,
                        "quota": {"remaining": 75, "reset_at": now + reset_hours * 3600},
                        "points": [[now - hours * 3600, balance] for hours, balance in
                                   [(30, 92), (18, 86), (12, 84), (6, 79)]],
                        "estimate": {"empty_at": now + empty_hours * 3600, "at_reset": at_reset},
                    })
                    expect(page.locator(".cq-chart-events #chart-reset")).to_have_text("重置")
                    expect(page.locator("#axis-start > span")).to_have_text(["12/01", "16:26"], timeout=1000)
                    if show_warn:
                        expect(page.locator(".cq-chart-events #chart-exhaustion")).to_have_text("预计耗尽")
                    else:
                        expect(page.locator(".cq-chart-events #chart-exhaustion")).to_be_hidden()
                    chart = page.locator("#quota-plot").bounding_box()
                    reset_stamp = ["12/08", "16:26"] if reset_hours == 144 else ["12/05", "04:26"]
                    labels = [("axis-reset", reset_stamp)]
                    if date:
                        labels.append(("axis-exhaustion", [date, time]))
                    for label_id, stamp in labels:
                        label = page.locator(".cq-xlabels #" + label_id)
                        rows = label.locator(":scope > span")
                        expect(rows).to_have_text(stamp)
                        self.assertGreaterEqual(rows.first.bounding_box()["y"], chart["y"] + chart["height"])
                        self.assertGreater(rows.last.bounding_box()["y"], rows.first.bounding_box()["y"])
                    reset_dot = page.locator("#quota-plot circle#reset-dot")
                    exhaustion_dot = page.locator("#quota-plot circle#exhaustion-dot")
                    start_x = float(page.locator("#axis-start-tick").get_attribute("x1"))
                    reset_x = float(reset_dot.get_attribute("cx"))
                    unit = (reset_x - start_x) / (24 + reset_hours)
                    actual = page.locator("#plot-observed").get_attribute("d")
                    coordinates = [float(x) for x in re.findall(r"[ML]([^,]+),", actual)]
                    self.assertEqual(len(coordinates), 4)
                    for hour, x in zip((6, 12, 18, 24), coordinates):
                        self.assertAlmostEqual(x, start_x + hour * unit)
                    forecast = page.locator("#plot-forecast").get_attribute("d")
                    endpoint = float(forecast.rsplit("L", 1)[1].split(",", 1)[0])
                    markers = [(reset_dot, "reset")]
                    if date:
                        self.assertAlmostEqual(endpoint, start_x + (24 + empty_hours) * unit)
                        markers.append((exhaustion_dot, "exhaustion"))
                    else:
                        self.assertAlmostEqual(endpoint, reset_x)
                        expect(page.locator("#axis-exhaustion, #axis-exhaustion-tick, #exhaustion-dot").filter(visible=True)).to_have_count(0)
                    for marker, name in markers:
                        tick = page.locator("#axis-" + name + "-tick")
                        self.assertEqual(tick.get_attribute("x1"), marker.get_attribute("cx"))
                        self.assertEqual(tick.get_attribute("x1"), tick.get_attribute("x2"))
                        self.assertEqual(float(tick.get_attribute("y1")), 6)
                        self.assertEqual(float(tick.get_attribute("y2")), chart["height"] - 2)
                        expect(tick).to_have_css("stroke-width", "1px")
                    expect(page.locator("#axis-exhaustion-tick")).to_have_css("stroke", "rgb(184, 93, 10)")
            browser.close()

    def test_popup_only_renders_details(self):
        with TemporaryDirectory() as directory, sync_playwright() as runtime:
            now = 1796200000
            quota = Quota(75, 1796791500)
            history = QuotaHistory(Path(directory) / "history.json")
            for stamp, remaining in ((now - 240, 76), (now - 120, 75), (now + 120, 99)):
                history.record("sample", Quota(remaining, quota.reset_at), stamp)
            payload = chart_data(history, "sample", quota, None, now, now - 86400)
            self.assertEqual(payload["points"], [(now - 240, 76), (now - 120, 75)])
            browser = runtime.chromium.launch(executable_path=str(EDGE))
            page = browser.new_page(viewport={"width": 488, "height": 720})
            page.goto(PANEL.as_uri() + "?layout=popup")
            page.evaluate("window.hudSetAppearance", {"dark": True, "popupBackground": "#232323"})
            page.evaluate("window.hudSetData", {**payload, "now": now})
            expect(page.locator(".cq-titlebar")).to_be_hidden()
            expect(page.locator("#cq-panel")).to_be_visible()
            expect(page.locator("#pro-forecast-status")).to_have_text("暂无法估算")
            expect(page.locator("#quota-trend")).to_be_visible()
            self.assertIn("L", page.locator("#plot-observed").get_attribute("d"))
            self.assertEqual(page.locator("#plot-forecast").get_attribute("d"), "")
            expect(page.locator("#axis-reset > span")).to_have_text(["12/09", "12:45"])
            expect(page.locator("#chart-exhaustion")).to_be_hidden()
            expect(page.locator(".cq-ylabels > span")).to_have_text(["80%", "75%", "70%"], timeout=1000)
            self.assertEqual(page.locator("#plot-grid").get_attribute("d").count("M"), 3)
            self.assertEqual(page.locator("#plot-grid-minor").count(), 0)
            self.assertEqual(float(page.locator("#axis-start-tick").get_attribute("x1")), 6)
            self.assertLessEqual(page.locator(".cq-ylabels").bounding_box()["width"], 31)
            self.assertEqual(page.locator("html").evaluate("(el)=>getComputedStyle(el).colorScheme"), "dark")
            self.assertTrue(
                page.locator("#codex-quota-charts").evaluate("el => getComputedStyle(el).fontFamily")
                .startswith('"Segoe UI Variable Text"')
            )
            self.assertEqual(
                page.locator(".cq-window").evaluate("(el)=>getComputedStyle(el).backgroundColor"),
                "rgb(35, 35, 35)",
            )
            self.assertIn("inset", page.locator(".cq-window").evaluate("(el)=>getComputedStyle(el).boxShadow"))
            browser.close()

    def test_account_totals_and_short_forecast_render_in_details(self):
        with sync_playwright() as runtime:
            browser = runtime.chromium.launch(executable_path=str(EDGE))
            page = browser.new_page(viewport={"width": 586, "height": 720})
            page.goto(PANEL.as_uri())
            expect(page.locator("#today-total")).to_have_text("待同步")
            now = 1796200000
            snapshot = {
                "today": 23400, "total": 240_000_000, "days": [
                    ["2026-11-26", 0], ["2026-11-27", None], ["2026-11-28", 2300],
                    ["2026-11-29", 9999], ["2026-11-30", 123_456_789], ["2026-12-01", 12345],
                    ["2026-12-02", 23400],
                ],
                "now": now, "plot_start": now - 86400, "quota": {"remaining": 80, "reset_at": now + 6 * 86400},
                "points": [[now - 3600, 84], [now - 300, 81]],
                "estimate": {"basis_seconds": 3600, "empty_at": now + 72000, "at_reset": 0},
            }
            page.evaluate("window.hudSetData", snapshot)
            page.locator(".cq-launcher").click()
            expect(page.locator("#cq-panel")).to_be_visible()
            expect(page.locator("#daily-bars .cq-bar-value")).to_have_text(
                ["0", "—", "2300", "9999", "1.2亿", "1.2万", "2.3万"]
            )
            expect(page.locator("#daily-bars button").last.locator(".cq-bar-value")).to_have_css("opacity", "1")
            expect(page.locator("#daily-bars button").first.locator(".cq-bar-value")).to_have_css("opacity", "0")
            expect(page.locator("#today-total")).to_have_text("2.3万")
            expect(page.locator("#account-total")).to_have_text("2.4亿")
            # Today selected by default => #day-caption stays hidden to avoid repeating 账号今日.
            expect(page.locator("#day-caption")).to_be_hidden()
            page.locator("#daily-bars button").first.click()
            expect(page.locator("#day-caption")).to_be_visible()
            expect(page.locator("#day-caption")).to_have_text("11-26 · 0")
            page.locator("#daily-bars button").last.click()
            expect(page.locator("#day-caption")).to_be_hidden()
            self.assertEqual(page.locator(".cq-reset-icon").count(), 0)
            expect(page.locator("#card-count")).to_have_css("font-size", "13px")
            expect(page.locator("#cq-panel")).not_to_contain_text("当前会话")
            expect(page.locator("#forecast-key")).to_contain_text("近 1 小时")
            expect(page.locator(".cq-ylabels > span")).to_have_text(["90%", "45%", "0%"])
            actual = page.locator("#plot-observed").get_attribute("d")
            self.assertEqual(actual.count("M"), 2)
            for previous_balance in (81, 82, 80):
                with self.subTest(previous_balance=previous_balance):
                    snapshot["points"] = [[now - 3600, previous_balance], [now - 300, 81]]
                    page.evaluate("window.hudSetData", snapshot)
                    actual = page.locator("#plot-observed").get_attribute("d")
                    self.assertEqual(actual.count("M"), 1)
                    self.assertEqual(actual.count("L"), 2)
                    levels = re.findall(r"[ML][^,]+,([^ML]+)", actual)
                    self.assertEqual(levels[0] == levels[1], previous_balance == 81)
            self.assertIn("L", page.locator("#plot-forecast").get_attribute("d"))
            expect(page.locator(".cq-legend")).not_to_contain_text("时间轴末段压缩")
            page.locator(".cq-launcher").click()
            expect(page.locator("#cq-panel")).to_be_hidden()
            self.assertLessEqual(page.locator("#codex-quota-charts").bounding_box()["height"], 28)
            expect(page.locator(".cq-app")).to_be_hidden()
            expect(page.locator(".cq-launcher")).not_to_contain_text("2.3万")
            page.evaluate("window.hudSetData", {"today": None})
            page.locator(".cq-launcher").click()
            expect(page.locator("#today-total")).to_have_text("待同步")
            browser.close()

    def test_single_window_five_hour_exhausted_does_not_show_weekly_copy(self):
        now = int(datetime.fromisoformat("2026-12-03T16:00:00+08:00").timestamp())
        snapshot = {
            "now": now, "plot_start": now - 86400, "account_revision": 1, "show_five_hour": True,
            "quota": {"remaining": 20, "reset_at": now - 60},
            "points": [[now - 3600, 25], [now - 300, 20]],
            "five_hour": {
                "window_seconds": 18000, "plot_start": now - 9000,
                "quota": {"remaining": 0, "reset_at": now + 9000},
                "estimate": {"empty_at": now, "at_reset": 0},
                "points": [[now - 3600, 35], [now - 300, 0]],
            },
        }
        with sync_playwright() as runtime:
            browser = runtime.chromium.launch(executable_path=str(EDGE))
            page = browser.new_page(viewport={"width": 488, "height": 720})
            page.goto(PANEL.as_uri() + "?layout=popup")
            page.evaluate("window.hudSetData", snapshot)

            expect(page.locator("#pro-quota-row")).to_be_visible(timeout=1500)
            expect(page.locator("#plus-quota-row")).to_be_hidden()
            expect(page.locator("#weekly-label")).to_have_text("5 小时额度")
            expect(page.locator("#pro-reset-label")).to_have_text("5 小时重置")
            expect(page.locator("#quota-balance")).to_have_text("0")
            expect(page.locator("#pro-forecast-status")).to_have_text("额度已耗尽")
            expect(page.locator("#pro-forecast-status")).not_to_contain_text("本周额度已耗尽")
            expect(page.locator("#pro-forecast-deadline")).to_be_hidden()
            expect(page.locator("#pro-forecast-remainder")).to_be_hidden()
            expect(page.locator("#pro-forecast-col")).to_have_attribute("data-forecast", "early")
            expect(page.locator("#quota-trend")).to_be_visible()
            expect(page.locator("#quota-trend")).to_have_attribute("aria-label", "5 小时额度趋势")

            # Weekly single-window exhaustion still reports weekly copy accurately.
            page.evaluate("window.hudSetData", {
                **snapshot,
                "show_five_hour": False,
                "quota": {"remaining": 0, "reset_at": now + 86400},
                "estimate": {"empty_at": now, "at_reset": 0},
            })
            expect(page.locator("#pro-quota-row")).to_be_visible()
            expect(page.locator("#weekly-label")).to_have_text("周额度")
            expect(page.locator("#pro-reset-label")).to_have_text("周额度重置")
            expect(page.locator("#pro-forecast-status")).to_have_text("本周额度已耗尽")

            # Dual-window mode keeps 5-hour exhausted copy prefixed and restores section label.
            page.evaluate("window.hudSetData", {
                **snapshot,
                "show_five_hour": True,
                "quota": {"remaining": 68, "reset_at": now + 477000},
                "estimate": {"basis_seconds": 10800, "rate_per_hour": 0.4, "empty_at": now + 612000, "at_reset": 15},
            })
            expect(page.locator("#plus-quota-row")).to_be_visible()
            page.locator("#tile-five").click()
            expect(page.locator("#forecast-status")).to_have_text("5 小时 · 额度已耗尽")
            self.assertEqual(page.locator("#weekly-label").text_content(), "周额度")
            browser.close()

    def test_reset_cards_summary_and_chevron_stay_within_narrow_card_bounds(self):
        now = int(datetime.fromisoformat("2026-12-03T16:00:00+08:00").timestamp())
        base = {
            "now": now, "plot_start": now - 86400, "account_revision": 1, "show_five_hour": True,
            "quota": {"remaining": 68, "reset_at": now + 477000},
            "estimate": {"basis_seconds": 10800, "rate_per_hour": 0.4, "empty_at": now + 612000, "at_reset": 15},
            "points": [[now - 600, 69], [now - 300, 68]],
            "five_hour": {
                "window_seconds": 18000, "plot_start": now - 9000,
                "quota": {"remaining": 64, "reset_at": now + 9000},
                "estimate": {"basis_seconds": 3600, "rate_per_hour": 2.5, "empty_at": now + 90000, "at_reset": 58},
                "points": [[now - 3600, 96], [now - 300, 67]],
            },
            "cards": [2, [now + 86400, now + 172800]],
        }
        with sync_playwright() as runtime:
            browser = runtime.chromium.launch(executable_path=str(EDGE))
            page = browser.new_page(viewport={"width": 456 + SHADOW_MARGIN * 2, "height": 720}, reduced_motion="reduce")
            page.goto(PANEL.as_uri() + "?layout=popup")
            for state_name, five_override in (
                ("through", {}),
                ("early", {"estimate": {"basis_seconds": 3600, "rate_per_hour": 32, "empty_at": now + 7200, "at_reset": 0}}),
                ("exhausted", {"quota": {"remaining": 0, "reset_at": now + 9000}, "estimate": {"empty_at": now, "at_reset": 0}}),
            ):
                snapshot = {**base, "five_hour": {**base["five_hour"], **five_override}}
                page.evaluate("window.hudSetData", snapshot)
                page.locator("#tile-five").click()
                expect(page.locator("#tile-five")).to_have_attribute("aria-pressed", "true", timeout=1500)
                for card_width in (456, 393, 250):
                    page.set_viewport_size({"width": card_width + SHADOW_MARGIN * 2, "height": 720})
                    for expanded in (False, True):
                        page.locator(".cq-resets").evaluate("(el, open) => { el.open = open; }", expanded)
                        page.evaluate("() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
                        with self.subTest(state=state_name, card_width=card_width, expanded=expanded):
                            metrics = page.evaluate("""() => {
                                const win = document.querySelector('.cq-window');
                                const panel = document.querySelector('.cq-panel');
                                const resets = document.querySelector('.cq-resets');
                                const summary = resets.querySelector('summary');
                                const main = summary.querySelector('.cq-ticket-main');
                                const title = main.querySelector('strong');
                                const stub = summary.querySelector('.cq-ticket-stub');
                                const chevron = stub.querySelector('.cq-chevron');
                                const box = el => {
                                    const r = el.getBoundingClientRect();
                                    return { left: r.left, right: r.right, width: r.width };
                                };
                                return {
                                    win: box(win),
                                    resets: box(resets),
                                    summary: box(summary),
                                    main: box(main),
                                    stub: box(stub),
                                    chevron: box(chevron),
                                    winOverflow: win.scrollWidth - win.clientWidth,
                                    panelOverflow: panel.scrollWidth - panel.clientWidth,
                                    resetsOverflow: resets.scrollWidth - resets.clientWidth,
                                    summaryOverflow: summary.scrollWidth - summary.clientWidth,
                                    stubOverflow: stub.scrollWidth - stub.clientWidth,
                                    titleTruncated: title.scrollWidth > title.clientWidth,
                                };
                            }""")
                            self.assertAlmostEqual(metrics["win"]["width"], card_width, delta=0.5)
                            self.assertLessEqual(metrics["winOverflow"], 0)
                            self.assertLessEqual(metrics["panelOverflow"], 0)
                            self.assertLessEqual(metrics["resetsOverflow"], 0)
                            self.assertLessEqual(metrics["summaryOverflow"], 0)
                            self.assertLessEqual(metrics["stubOverflow"], 0)
                            self.assertFalse(metrics["titleTruncated"])
                            card_inner_left = metrics["win"]["left"] + 1
                            card_inner_right = metrics["win"]["right"] - 1
                            self.assertGreaterEqual(metrics["summary"]["left"], card_inner_left)
                            self.assertLessEqual(metrics["summary"]["right"], card_inner_right)
                            self.assertLessEqual(metrics["summary"]["right"], metrics["resets"]["right"] + 0.01)
                            self.assertLessEqual(metrics["main"]["right"], metrics["stub"]["left"] + 0.01)
                            self.assertLessEqual(metrics["stub"]["right"], metrics["summary"]["right"] + 0.01)
                            self.assertLessEqual(metrics["stub"]["right"], card_inner_right)
                            self.assertGreaterEqual(metrics["chevron"]["left"], metrics["summary"]["left"])
                            self.assertLessEqual(metrics["chevron"]["right"], metrics["summary"]["right"] + 0.01)
                            self.assertLessEqual(metrics["chevron"]["right"], card_inner_right)
            browser.close()
