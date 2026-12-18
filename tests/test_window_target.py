import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from app import popup_card_space, popup_window_geometry, supervise_widget
from composer_locator import ComposerLocator
from window_target import CodexWindow, app_process_path, composer_position


class WindowTargetTests(unittest.TestCase):
    def test_installed_composer_reader_runs_without_powershell(self):
        with TemporaryDirectory() as directory:
            script = Path(directory) / "composer.ps1"
            reader = script.with_name("composer-reader.exe")
            reader.touch()
            with patch("composer_locator.subprocess.Popen") as spawn, patch("composer_locator.threading.Thread"):
                self.assertTrue(ComposerLocator(script)._start())
            self.assertEqual(spawn.call_args.args[0], [str(reader)])

    def test_store_codex_path_is_recognized_but_other_chatgpt_is_not(self):
        self.assertTrue(app_process_path(
            r"C:\Program Files\WindowsApps\OpenAI.Codex_26.1120.6357.0_x64__2p2nqsd0c76g0\app\ChatGPT.exe",
            r"C:\Program Files", r"C:\Users\test\AppData\Local",
        ))
        self.assertFalse(app_process_path(
            r"C:\Users\test\Downloads\OpenAI.Codex_fake\app\ChatGPT.exe",
            r"C:\Program Files", r"C:\Users\test\AppData\Local",
        ))

    def test_compact_control_uses_the_gap_between_composer_buttons(self):
        composer = (2967, 1278, 3704, 1376)
        row = (2980, 1340, 3690, 1368)
        buttons = [(2975, 1340, 3074, 1368), (3479, 1340, 3696, 1368)]
        x, y, width, height = composer_position((2560, 0, 5120, 1392), composer, row, buttons, 1, 28, False)
        self.assertEqual((width, height), (270, 28))
        self.assertGreater(x, 3074)
        self.assertLess(x + width, 3479)
        self.assertGreaterEqual(y, 1340)
        self.assertLessEqual(y + height, 1368)

    def test_composer_background_sampling_ignores_editor_pixels(self):
        win = SimpleNamespace(
            user=SimpleNamespace(GetDC=lambda _: 1, ReleaseDC=lambda *_: None),
            gdi=SimpleNamespace(GetPixel=lambda _dc, _x, y: 0xFFFFFF if y < 100 else 0x434545),
        )
        self.assertEqual(CodexWindow.composer_color(win, (0, 40, 500, 136), (0, 100, 500, 128), 1),
                         {"background": "#454543", "dark": True})

    def test_compact_control_reserves_context_icon_space_before_it_appears(self):
        composer = (2967, 1278, 3704, 1376)
        row = (2980, 1340, 3690, 1368)
        left = (2975, 1340, 3074, 1368)
        right = (3497, 1340, 3696, 1368)
        context = (3477, 1346, 3494, 1362)
        for controls in ([left, right], [left, context, right]):
            x, y, width, height = composer_position((2560, 0, 5120, 1392), composer, row, controls, 1, 25, False)
            self.assertLessEqual(x + width, context[0] - 4)

    def test_narrow_composer_gap_keeps_a_compact_entry_without_covering_native_controls(self):
        window = (0, 0, 1100, 800)
        composer = (100, 620, 836, 765)
        row = (100, 720, 836, 748)
        left = (100, 720, 376, 748)
        right = (553, 720, 836, 748)
        x, y, width, height = composer_position(window, composer, row, [left, right], 1, 28, False)
        self.assertEqual((width, height, y), (76, 28, 720))
        self.assertGreaterEqual(x, left[2] + 4)
        self.assertLessEqual(x + width, right[0] - 32)

    @patch("app.time.sleep")
    @patch("app.subprocess.run")
    def test_supervisor_recovers_from_failure_then_respects_a_normal_exit(self, run, sleep):
        run.side_effect = [SimpleNamespace(returncode=1), SimpleNamespace(returncode=0)]
        self.assertEqual(supervise_widget(), 0)
        self.assertEqual(run.call_count, 2)
        self.assertEqual(run.call_args.args[0][-1], "--widget")
        sleep.assert_called_once_with(2)

    def test_details_open_above_composer_at_negative_monitor_coordinates(self):
        x, y, width, height = composer_position(
            (-1600, 100, 0, 900), (-1000, 720, -180, 850),
            (-990, 801, -190, 837), [], 1.25, 430, True,
        )
        self.assertLessEqual(y + round(height * 1.25), 712)
        self.assertGreaterEqual(y, 100)
        self.assertLess(x, 0)
        self.assertLessEqual(x + round(width * 1.25), -180)

    def test_popup_shadow_and_slide_viewport_stay_above_the_composer(self):
        window = (-1600, 100, 0, 900)
        composer = (-1000, 720, -180, 850)
        row = (-990, 801, -190, 837)
        for scale in (1, 1.25, 1.5, 2):
            with self.subTest(scale=scale):
                _, top, width, height = composer_position(window, composer, row, [], scale, 430, True)
                card_bottom = top + round(height * scale)
                space = popup_card_space(-480, card_bottom, width, height, scale, window)
                _, popup_top, _, popup_height = popup_window_geometry(space, 350)
                self.assertLessEqual(popup_top + popup_height, composer[1])
                self.assertGreaterEqual(popup_top, window[1])

    def test_ambiguous_or_occluded_composer_has_no_top_bar_fallback(self):
        window = (0, 0, 700, 600)
        self.assertIsNone(composer_position(window, (30, 300, 500, 500),
                                           (40, 461, 400, 490), [(30, 460, 500, 492)], 1, 25, False))
        self.assertIsNone(composer_position(window, (30, 500, 500, 800),
                                           (40, 720, 400, 750), [], 1, 25, False))
