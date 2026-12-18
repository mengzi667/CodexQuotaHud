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
            for offset, balance in [(3600, 96), (2700, 88), (1800, 80), (900, 72)]:
                history.record("a", Quota(balance, reset), now - offset)
            quota = Quota(64, reset)
            history.record("a", quota, now)
            history = QuotaHistory(path, window_seconds=18000, forecast_seconds=3600)
            self.assertEqual(history.samples("a", quota)[0], (now - 7200, 100))
            self.assertEqual(len(history.samples("a", quota)), 6)
            estimate = history.forecast("a", quota, now)
            self.assertEqual(estimate.rate_per_hour, 32)
            self.assertEqual(estimate.empty_at, now + 7200)
            self.assertEqual(estimate.at_reset, 0)

    def test_forecast_only_uses_samples_from_same_reset_window(self):
        with TemporaryDirectory() as directory:
            history = QuotaHistory(Path(directory) / "history.json")
            now = 3000000
            reset = now + 66 * 3600
            quota = Quota(68, reset)
            for offset, balance in [(3600, 72), (2700, 71), (1800, 70), (900, 69)]:
                history.record("a", Quota(balance, reset - 100), now - offset)
            history.record("a", quota, now)
            self.assertIsNone(history.forecast("a", quota, now))
            for offset, balance in [(3600, 72), (2700, 71), (1800, 70), (900, 69)]:
                history.record("a", Quota(balance, reset), now - offset)
            estimate = history.forecast("a", quota, now)
            self.assertEqual(estimate.empty_at, now + 17 * 3600)
            self.assertEqual(estimate.at_reset, 0)
            self.assertIsNone(history.forecast("b", quota, now))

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
            for offset, balance in [(3600, 73), (2700, 72), (1800, 72), (900, 70)]:
                history.record("a", Quota(balance, reset), now - offset)
            quota = Quota(69, reset + 22)
            history.record("a", quota, now)
            self.assertEqual(history.samples("a", quota)[0], (now - 3600, 73))
            self.assertEqual(history.forecast("a", quota, now).basis_seconds, 3600)

    def test_forecast_can_start_with_measurable_short_window(self):
        with TemporaryDirectory() as directory:
            history = QuotaHistory(Path(directory) / "history.json")
            now = 3000000
            reset = now + 66 * 3600
            quota = Quota(80, reset)
            for offset, balance in [(3600, 84), (2700, 83), (1800, 82), (900, 81)]:
                history.record("a", Quota(balance, reset), now - offset)
            history.record("a", quota, now)
            estimate = history.forecast("a", quota, now)
            self.assertEqual(estimate.empty_at, now + 20 * 3600)
            self.assertEqual(estimate.basis_seconds, 3600)
            self.assertEqual(estimate.rate_per_hour, 4)

    def test_forecast_qualifies_when_idle_completes_the_observation_period(self):
        with TemporaryDirectory() as directory:
            history = QuotaHistory(Path(directory) / "history.json")
            start = 3000000
            reset = start + 72 * 3600
            for minutes, balance in [(0, 80), (15, 78), (30, 76), (45, 76), (59, 76)]:
                history.record("a", Quota(balance, reset), start + minutes * 60)
            quota = Quota(76, reset)
            self.assertIsNone(history.forecast("a", quota, start + 59 * 60))

            now = start + 3600
            history.record("a", quota, now)
            estimate = history.forecast("a", quota, now)
            self.assertIsNotNone(estimate)
            self.assertEqual(estimate.basis_seconds, 3600)
            self.assertEqual(estimate.idle_seconds, 1800)
            self.assertEqual(estimate.rate_per_hour, 4)

    def test_forecast_lowers_the_rate_as_measured_idle_time_accumulates(self):
        with TemporaryDirectory() as directory:
            history = QuotaHistory(Path(directory) / "history.json")
            start = 3000000
            reset = start + 72 * 3600
            first = Quota(80, reset)
            history.record("a", Quota(90, reset), start - 72 * 3600)
            history.record("a", first, start)
            self.assertIsNone(history.forecast("a", first, start))
            for minutes, balance in [(15, 80), (30, 79), (45, 79), (60, 78)]:
                history.record("a", Quota(balance, reset), start + minutes * 60)
            quota = Quota(78, reset)
            last_drop = start + 3600
            estimate = history.forecast("a", quota, last_drop)
            self.assertEqual(estimate.empty_at, last_drop + 39 * 3600)
            self.assertIsNone(history.forecast("a", quota, last_drop + 901))
            deadline = estimate.empty_at
            for minutes in (15, 30, 45, 60):
                history.record("a", quota, last_drop + minutes * 60)
                adjusted = history.forecast("a", quota, last_drop + minutes * 60)
                self.assertGreater(adjusted.empty_at, deadline)
                self.assertEqual(adjusted.idle_seconds, minutes * 60)
                deadline = adjusted.empty_at
            resumed = last_drop + 3 * 3600
            history.record("a", quota, resumed)
            reused = history.forecast("a", quota, resumed)
            self.assertEqual(reused.idle_seconds, 3 * 3600)
            self.assertEqual(reused.rate_per_hour, .5)
            self.assertEqual(reused.empty_at, resumed + 156 * 3600)

    def test_forecast_counts_idle_time_when_samples_outlast_the_original_deadline(self):
        with TemporaryDirectory() as directory:
            history = QuotaHistory(Path(directory) / "history.json")
            now = 3000000
            reset = now + 24 * 3600
            quota = Quota(2, reset)
            for offset, balance in [(3600, 10), (2700, 8), (1800, 6), (900, 4), (0, 2)]:
                history.record("a", Quota(balance, reset), now - offset)
            self.assertEqual(history.forecast("a", quota, now).empty_at, now + 900)
            history.record("a", quota, now + 960)
            revised = history.forecast("a", quota, now + 960)
            self.assertIsNotNone(revised)
            self.assertEqual(revised.empty_at, now + 2100)
            history.record("a", quota, now + 1080)
            self.assertEqual(history.forecast("a", quota, now + 1080).empty_at, now + 2250)

    def test_forecast_includes_an_unchanged_gap_before_consumption_resumes(self):
        with TemporaryDirectory() as directory:
            history = QuotaHistory(Path(directory) / "history.json")
            now = 3000000
            reset = now + 24 * 3600
            quota = Quota(78, reset)
            for offset, balance in [(3600, 80), (900, 80), (0, 78)]:
                history.record("a", Quota(balance, reset), now - offset)
            estimate = history.forecast("a", quota, now)
            self.assertIsNotNone(estimate)
            self.assertEqual(estimate.rate_per_hour, 2)

    def test_forecast_keeps_confirmed_idle_when_a_single_new_drop_needs_the_previous_rate(self):
        with TemporaryDirectory() as directory:
            history = QuotaHistory(Path(directory) / "history.json")
            now = 3000000
            reset = now + 60 * 3600
            for offset, balance in [(3600, 82), (2700, 81), (1800, 80), (900, 79), (0, 78)]:
                history.record("a", Quota(balance, reset), now - offset)
            resumed = now + 12 * 3600
            history.record("a", Quota(78, reset), resumed - 120)
            quota = Quota(77, reset)
            history.record("a", quota, resumed)
            estimate = history.forecast("a", quota, resumed)
            self.assertTrue(estimate.using_last_rate)
            self.assertEqual(estimate.idle_seconds, 12 * 3600 - 120)
            self.assertAlmostEqual(estimate.rate_per_hour, 5 / 13)

    def test_forecast_discards_samples_before_a_balance_increase(self):
        with TemporaryDirectory() as directory:
            history = QuotaHistory(Path(directory) / "history.json")
            now = 3000000
            reset = now + 24 * 3600
            quota = Quota(65, reset)
            for offset, balance in [(4500, 72), (3600, 69), (2700, 66), (1800, 68), (900, 68), (0, 65)]:
                history.record("a", Quota(balance, reset), now - offset)
            self.assertIsNone(history.forecast("a", quota, now))

    def test_old_decline_fades_before_leaving_the_forecast_window(self):
        with TemporaryDirectory() as directory:
            history = QuotaHistory(Path(directory) / "history.json")
            now = 3000000
            reset = now + 24 * 3600
            history.record("a", Quota(74, reset), now - 3 * 3600)
            for offset in range(165, 0, -15):
                history.record("a", Quota(72, reset), now - offset * 60)
            history.record("a", Quota(71, reset), now)
            previous = history.forecast("a", Quota(71, reset), now)
            history.record("a", Quota(70, reset), now + 900)
            current = history.forecast("a", Quota(70, reset), now + 900)
            self.assertGreater(current.rate_per_hour, previous.rate_per_hour)
            self.assertLess(current.empty_at, previous.empty_at)

    def test_flat_window_projects_remaining_quota_without_an_exhaustion_date(self):
        with TemporaryDirectory() as directory:
            history = QuotaHistory(Path(directory) / "history.json")
            now = 3000000
            quota = Quota(84, now + 66 * 3600)
            history.record("a", quota, now - 3600)
            history.record("a", quota, now)
            self.assertEqual(len(history.samples("a", quota)), 2)
            estimate = history.forecast("a", quota, now)
            self.assertIsNone(estimate.empty_at)
            self.assertEqual(estimate.rate_per_hour, 0)
            self.assertEqual(estimate.at_reset, quota.remaining)

    def test_weekly_deadline_uses_prior_cycles_without_changing_recent_speed(self):
        with TemporaryDirectory() as directory:
            history = QuotaHistory(Path(directory) / "history.json")
            now = 3000000
            previous_reset = now - 5 * 3600
            reset = previous_reset + 7 * 24 * 3600
            for hours_ago, balance in [(10, 95), (9.75, 94), (6, 94), (5.25, 94)]:
                history.record("a", Quota(balance, previous_reset), now - hours_ago * 3600)
            for hours_ago, balance in [(4, 80), (1, 80), (0.75, 78), (0.5, 76), (0.25, 74), (0, 72)]:
                history.record("a", Quota(balance, reset), now - hours_ago * 3600)

            estimate = history.forecast("a", Quota(72, reset), now)
            self.assertEqual(estimate.rate_per_hour, 8)
            self.assertTrue(estimate.uses_long_window)
            self.assertEqual(estimate.basis_seconds, 8.75 * 3600)
            self.assertEqual(estimate.idle_seconds, 7.5 * 3600)
            daily_rate = 7 / 8.5
            six_hour_rate = 6 / 4.25
            partial_weight = 0.25 * (4.75 - 4.5) / (6 - 4.5)
            self.assertAlmostEqual(estimate.empty_at,
                                   now + 72 * 3600 / (daily_rate + partial_weight * (six_hour_rate - daily_rate)))

    def test_weekly_deadline_prorates_closed_gaps_with_known_net_usage(self):
        with TemporaryDirectory() as directory:
            history = QuotaHistory(Path(directory) / "history.json")
            now = 3000000
            reset = now + 72 * 3600
            for hours_ago, balance in [(25, 100), (18, 93), (15, 90), (3, 90), (0, 89)]:
                history.record("a", Quota(balance, reset), now - hours_ago * 3600)

            estimate = history.forecast("a", Quota(89, reset), now)
            self.assertIsNotNone(estimate)
            self.assertTrue(estimate.uses_long_window)
            self.assertIsNone(estimate.rate_per_hour)
            self.assertEqual(estimate.basis_seconds, 24 * 3600)
            self.assertEqual(estimate.idle_seconds, 12 * 3600)
            self.assertAlmostEqual(estimate.at_reset, 89 - 72 * (58 / 141))

    def test_weekly_projection_remains_stable_at_sampling_gap_boundary(self):
        with TemporaryDirectory() as directory:
            history = QuotaHistory(Path(directory) / "history.json")
            now = 3000000
            reset = now + 96 * 3600
            for hours_ago, balance in [(24, 80), (10, 79), (4, 79), (3, 75), (1, 72), (0, 72)]:
                history.record("a", Quota(balance, reset), now - hours_ago * 3600)

            quota = Quota(72, reset)
            before = history.forecast("a", quota, now)
            history.record("a", quota, now + 120)
            after = history.forecast("a", quota, now + 120)
            self.assertEqual(after.basis_seconds, 24 * 3600)
            self.assertLess(abs(after.at_reset - before.at_reset), 0.1)

    def test_weekly_projection_does_not_extrapolate_a_new_quota_step_immediately(self):
        with TemporaryDirectory() as directory:
            history = QuotaHistory(Path(directory) / "history.json")
            now = 3000000
            reset = now + 96 * 3600
            for hours_ago, balance in [(24, 85), (12, 80), (0, 80)]:
                history.record("a", Quota(balance, reset), now - hours_ago * 3600)

            before = history.forecast("a", Quota(80, reset), now)
            quota = Quota(79, reset)
            history.record("a", quota, now + 120)
            after = history.forecast("a", quota, now + 120)
            self.assertLess(abs(after.at_reset - (before.at_reset - 1)), 0.3)

            history.record("a", quota, now + 32 * 60)
            settled = history.forecast("a", quota, now + 32 * 60)
            self.assertLess(settled.at_reset, after.at_reset - 2.5)

    def test_weekly_projection_accounts_for_faster_consumption_over_six_hours(self):
        with TemporaryDirectory() as directory:
            history = QuotaHistory(Path(directory) / "history.json")
            now = 3000000
            reset = now + 96 * 3600
            history.record("a", Quota(90, reset), now - 24 * 3600)
            for step in range(25):
                history.record("a", Quota(90 - step / 4, reset), now - 6 * 3600 + step * 900)

            estimate = history.forecast("a", Quota(84, reset), now)
            daily_rate = 5.75 / 23.5
            self.assertAlmostEqual(estimate.rate_per_hour, 1)
            self.assertAlmostEqual(estimate.at_reset, 84 - 96 * (0.75 * daily_rate + 0.25))


if __name__ == "__main__":
    unittest.main()
