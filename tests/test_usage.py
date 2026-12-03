import json
import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory

from usage import (
    AccountSnapshot, Quota, QuotaHistory,
    account_usage, installed_cli, rpc_message, weekly_quota,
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
