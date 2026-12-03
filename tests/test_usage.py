import json
import unittest
from datetime import date
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from usage import (
    AccountSnapshot, Quota, QuotaHistory,
    account_usage, installed_cli, read_account, rpc_message, weekly_quota,
)


class AccountTests(unittest.TestCase):
    def test_rpc_cannot_issue_turn_or_spend_reset_credit(self):
        self.assertEqual(json.loads(rpc_message(1, "account/usage/read"))["method"], "account/usage/read")
        for method in ("turn/start", "account/rateLimitResetCredit/consume", "account/login/start"):
            with self.subTest(method=method), self.assertRaises(ValueError):
                rpc_message(1, method)

    def test_account_info_request_uses_explicit_read_only_params(self):
        self.assertEqual(json.loads(rpc_message(1, "account/read"))["params"], {"refreshToken": False})

    def test_cli_discovery_uses_official_install_locations(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "codex.exe").touch()
            self.assertIsNone(installed_cli(root, root / "Program Files"))
            managed = root / "OpenAI" / "Codex" / "bin" / "version" / "codex.exe"
            managed.parent.mkdir(parents=True)
            managed.touch()
            self.assertEqual(installed_cli(root, root / "Program Files"), managed)

    def test_daily_usage_preserves_missing_days_and_valid_zero(self):
        result = account_usage({"dailyUsageBuckets": [
            {"startDate": "2026-12-01", "tokens": 0},
            {"startDate": "2026-11-30", "tokens": 72},
            {"startDate": "2026-11-29", "tokens": True},
        ]}, date(2026, 12, 2))
        self.assertIsNone(result[-1][1])
        self.assertEqual(result[-2][1], 0)
        self.assertEqual(result[-3][1], 72)
        self.assertIsNone(result[-4][1])

    def test_token_refresh_does_not_fabricate_zero_or_discard_other_results(self):
        store = AccountSnapshot()
        store.update("a", {"weekly": Quota(28, 4000000), "days": [(date(2026, 12, 2), 100)], "total_tokens": 750})
        store.update("a", {"days": [(date(2026, 12, 2), 200)]})
        self.assertEqual(store.weekly.remaining, 28)
        self.assertEqual(store.days[-1][1], 200)
        self.assertEqual(store.total_tokens, 750)
        store.update("b", {"weekly": Quota(75, 4100000)})
        self.assertEqual(store.days, [])
        self.assertIsNone(store.total_tokens)

    def test_weekly_bucket_is_selected_by_duration_and_main_id(self):
        window = {"usedPercent": 72, "windowDurationMins": 10080, "resetsAt": 4000000}
        result = weekly_quota({"rateLimitsByLimitId": {
            "other": {"primary": {**window, "usedPercent": 100}},
            "codex": {"primary": {"windowDurationMins": 300}, "secondary": window},
        }})
        self.assertEqual(result, Quota(28, 4000000))

    def test_read_account_exposes_the_returned_five_hour_window_for_plus_only(self):
        short = {"usedPercent": 36, "windowDurationMins": 300, "resetsAt": 3100000}
        week = {"usedPercent": 32, "windowDurationMins": 10080, "resetsAt": 3600000}
        for plan, primary, expected in (
            ("plus", short, Quota(64, 3100000)),
            ("plus", None, None),
            ("plus", {**short, "resetsAt": None}, None),
            ("pro", short, None),
            ("prolite", short, None),
        ):
            with self.subTest(plan=plan, primary=primary):
                replies = [
                    {"id": 1, "result": {}},
                    {"id": 2, "result": {"account": {"type": "chatgpt", "email": "test@example.test", "planType": plan}}},
                    {"id": 3, "result": {"rateLimitsByLimitId": {
                        "other": {"primary": short},
                        "codex": {"limitId": "codex", "primary": primary, "secondary": week},
                    }}},
                    {"id": 4, "result": {"dailyUsageBuckets": [], "summary": {"lifetimeTokens": 0}}},
                ]
                process = Mock(stdin=StringIO(), stdout=StringIO("\n".join(map(json.dumps, replies))))
                with patch("usage.installed_cli", return_value=Path("codex.exe")), patch("usage.subprocess.Popen", return_value=process):
                    _, parsed = read_account(date(2026, 12, 3))
                self.assertEqual(parsed.get("five_hour"), expected)
                self.assertEqual(parsed.get("weekly"), Quota(68, 3600000))

    def test_short_window_clears_when_account_or_available_quota_changes(self):
        account = AccountSnapshot()
        short = Quota(64, 3100000)
        week = Quota(68, 3600000)
        account.update("plus-a", {"weekly": week, "five_hour": short})
        account.update("plus-a", {"days": []})
        self.assertEqual(account.five_hour, short)
        account.update("plus-a", {"weekly": week, "five_hour": None})
        self.assertIsNone(account.five_hour)
        account.update("plus-a", {"weekly": week, "five_hour": short})
        account.update("pro-a", {"days": []})
        self.assertIsNone(account.five_hour)

    def test_five_hour_forecast_filters_out_of_cycle_and_uses_the_last_hour(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "history.json"
            now = 3000000
            reset = now + 9000
            history = QuotaHistory(path, window_seconds=18000, forecast_seconds=3600)
            history.record("a", Quota(99, reset), now - 10800)
            history.record("a", Quota(99, reset - 18000), now - 10800)
            history.record("a", Quota(100, reset), now - 7200)
            history.record("a", Quota(96, reset), now - 3600)
            quota = Quota(64, reset)
            history.record("a", quota, now)
            history = QuotaHistory(path, window_seconds=18000, forecast_seconds=3600)
            self.assertEqual(history.samples("a", quota), [(now - 7200, 100), (now - 3600, 96), (now, 64)])
            estimate = history.forecast("a", quota, now)
            self.assertEqual(estimate.rate_per_hour, 32)
            self.assertEqual(estimate.empty_at, now + 7200)
            self.assertEqual(estimate.at_reset, 0)

    def test_forecast_only_uses_samples_from_same_reset_window(self):
        with TemporaryDirectory() as directory:
            history = QuotaHistory(Path(directory) / "history.json")
            now = 3000000
            reset = now + 66 * 3600
            past = now - 72 * 3600
            history.record("a", Quota(61, reset-100), past)
            history.record("a", Quota(28, reset), now)
            self.assertIsNone(history.forecast("a", Quota(28, reset), now))
            history.record("a", Quota(52, reset), past)
            estimate = history.forecast("a", Quota(28, reset), now)
            self.assertEqual(estimate.empty_at, now + 84*3600)
            self.assertEqual(estimate.at_reset, 6)
            self.assertIsNone(history.forecast("b", Quota(28, reset), now))

    def test_history_survives_a_different_reset_and_account_across_restart(self):
        with TemporaryDirectory() as directory:
            file = Path(directory) / "history.json"
            now = 3000000
            reset = now + 60 * 3600
            prior = now - 3600
            file.write_text(json.dumps({"scope": "a", "points": [[prior, reset, 72]]}), encoding="utf-8")
            history = QuotaHistory(file)
            history.record("a", Quota(48, reset + 3600), now)
            history.record("b", Quota(29, reset), now + 60)
            history = QuotaHistory(file)
            self.assertEqual(history.samples("a", Quota(70, reset)), [(prior, 72)])
            self.assertEqual(history.samples("a", Quota(48, reset + 3600)), [(now, 48)])
            self.assertEqual(history.samples("b", Quota(29, reset)), [(now + 60, 29)])

    def test_small_reset_timestamp_change_keeps_the_same_history(self):
        with TemporaryDirectory() as directory:
            history = QuotaHistory(Path(directory) / "history.json")
            now = 3000000
            reset = now + 60 * 3600
            history.record("a", Quota(72, reset), now - 1800)
            quota = Quota(69, reset + 22)
            history.record("a", quota, now)
            self.assertEqual(history.samples("a", quota), [(now - 1800, 72), (now, 69)])
            self.assertEqual(history.forecast("a", quota, now).basis_seconds, 1800)

    def test_forecast_can_start_with_measurable_short_window(self):
        with TemporaryDirectory() as directory:
            history = QuotaHistory(Path(directory) / "history.json")
            now = 3000000
            reset = now + 66 * 3600
            quota = Quota(80, reset)
            history.record("a", Quota(84, reset), now - 3600)
            history.record("a", quota, now)
            estimate = history.forecast("a", quota, now)
            self.assertEqual(estimate.empty_at, now + 20 * 3600)
            self.assertEqual(estimate.basis_seconds, 3600)
            self.assertEqual(estimate.rate_per_hour, 4)

    def test_flat_short_window_keeps_observations_without_a_countdown(self):
        with TemporaryDirectory() as directory:
            history = QuotaHistory(Path(directory) / "history.json")
            now = 3000000
            quota = Quota(84, now + 66 * 3600)
            history.record("a", quota, now - 3600)
            history.record("a", quota, now)
            self.assertEqual(len(history.samples("a", quota)), 2)
            self.assertIsNone(history.forecast("a", quota, now))


if __name__ == "__main__":
    unittest.main()
