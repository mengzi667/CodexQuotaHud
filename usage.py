"""Read-only data access for the Codex quota window."""

import hashlib
import json
import os
import queue
import subprocess
import threading
import time
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from pathlib import Path


METHODS = {"initialize", "initialized", "account/read", "account/rateLimits/read", "account/usage/read"}
WEEK_MINUTES = 7 * 24 * 60
WEEK_SECONDS = WEEK_MINUTES * 60
FIVE_HOUR_MINUTES = 5 * 60
FIVE_HOUR_SECONDS = FIVE_HOUR_MINUTES * 60
RESET_CLOCK_TOLERANCE = 60
MAX_FORECAST_SAMPLE_GAP = 15 * 60
WEEKLY_PROJECTION_SECONDS = 24 * 3600
MIN_WEEKLY_PROJECTION_SECONDS = 6 * 3600
WEEKLY_PROJECTION_EDGE_SECONDS = 30 * 60
WEEKLY_ACCELERATION_SECONDS = 6 * 3600
MIN_WEEKLY_ACCELERATION_SECONDS = 270 * 60
WEEKLY_ACCELERATION_WEIGHT = 0.25


def number(value):
    return type(value) in (int, float) and 0 <= value < float("inf")


def _usable_interval(seconds, decline):
    return decline >= 0 and (decline == 0 or seconds <= MAX_FORECAST_SAMPLE_GAP)


def _weekly_edge_discount(distance):
    # Area of the remaining triangular weight discount at either window edge.
    return max(0, WEEKLY_PROJECTION_EDGE_SECONDS - distance) ** 2 / (2 * WEEKLY_PROJECTION_EDGE_SECONDS)


@dataclass(frozen=True)
class Quota:
    remaining: float
    reset_at: int


def weekly_quota(data):
    return quota_window(data, WEEK_MINUTES)


def quota_window(data, minutes):
    buckets = data.get("rateLimitsByLimitId") or {}
    core = buckets.get("codex") if isinstance(buckets, dict) else None
    for bucket in (core, data.get("rateLimits")):
        if not isinstance(bucket, dict) or bucket.get("limitId", "codex") not in (None, "codex"):
            continue
        for side in ("primary", "secondary"):
            window = bucket.get(side)
            if not isinstance(window, dict) or window.get("windowDurationMins") != minutes:
                continue
            used = window.get("usedPercent")
            reset = window.get("resetsAt")
            if number(used) and used <= 100 and type(reset) is int and reset > 0:
                return Quota(100 - used, reset)
    return None


def account_usage(data, today):
    indexed = {}
    for entry in data.get("dailyUsageBuckets") or []:
        if isinstance(entry, dict) and isinstance(entry.get("startDate"), str):
            total = entry.get("tokens")
            if type(total) is int and total >= 0:
                indexed[entry["startDate"]] = total
    days = [today - timedelta(days=offset) for offset in range(6, -1, -1)]
    return [(day, indexed.get(day.isoformat())) for day in days]


def reset_cards(data):
    value = data.get("rateLimitResetCredits")
    if not isinstance(value, dict):
        return None, None
    count = value.get("availableCount")
    rows = value.get("credits")
    if type(count) is not int or count < 0:
        return None, None
    deadlines = None
    if isinstance(rows, list):
        deadlines = sorted(
            (row["expiresAt"] for row in rows if isinstance(row, dict)
             and row.get("status") == "available" and type(row.get("expiresAt")) is int and row["expiresAt"] > 0)
        )[:count]
    return count, deadlines


@dataclass
class AccountSnapshot:
    key: str | None = None
    weekly: Quota | None = None
    five_hour: Quota | None = None
    days: list = field(default_factory=list)
    total_tokens: int | None = None
    cards: tuple = (None, None)
    quota_fetched_at: float | None = None
    tokens_fetched_at: float | None = None
    status: str = "读取中"

    def update(self, key, result):
        if key != self.key:
            self.key = key
            self.weekly = None
            self.five_hour = None
            self.days = []
            self.total_tokens = None
            self.cards = (None, None)
            self.quota_fetched_at = None
            self.tokens_fetched_at = None
        if "weekly" in result:
            self.weekly = result["weekly"]
            self.five_hour = result.get("five_hour")
            self.cards = result.get("cards", (None, None))
            self.quota_fetched_at = result.get("at", time.time())
        if "days" in result:
            self.days = result["days"]
            self.tokens_fetched_at = result.get("at", time.time())
        if "total_tokens" in result:
            self.total_tokens = result["total_tokens"]
        self.status = result.get("status", "")


@dataclass(frozen=True)
class Estimate:
    empty_at: float | None
    at_reset: float
    basis_seconds: float | None = None
    rate_per_hour: float | None = None
    using_last_rate: bool = False
    idle_seconds: float = 0
    uses_long_window: bool = False


@dataclass(frozen=True)
class _Pace:
    rate: float  # Percentage points per second.
    basis_seconds: float
    idle_seconds: float
    using_last_rate: bool = False


class QuotaHistory:
    def __init__(self, path, *, window_seconds=WEEK_SECONDS, forecast_seconds=3 * 3600):
        self.path = path
        self.window_seconds = window_seconds
        self.forecast_seconds = forecast_seconds
        self.accounts = {}
        try:
            stored = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(stored, dict):
            return
        accounts = stored.get("accounts")
        if not isinstance(accounts, dict):
            scope = stored.get("scope")
            accounts = {scope: stored.get("points")} if isinstance(scope, str) else {}
        for scope, rows in accounts.items():
            if isinstance(scope, str) and isinstance(rows, list):
                self.accounts[scope] = sorted(self.valid_points(rows))

    def valid_points(self, rows):
        for row in rows:
            if not isinstance(row, (list, tuple)) or len(row) != 3:
                continue
            stamp, reset, remaining = row
            if (number(stamp) and type(reset) is int and reset - self.window_seconds <= stamp < reset
                    and number(remaining) and remaining <= 100):
                yield stamp, reset, remaining

    def record(self, scope, quota, stamp):
        if quota.reset_at - self.window_seconds <= stamp < quota.reset_at:
            self.merge(scope, [(stamp, quota.reset_at, quota.remaining)], stamp)

    def merge(self, scope, points, now):
        if not scope:
            return
        cutoff = now - self.window_seconds
        updated = {}
        for key, rows in self.accounts.items():
            recent = [row for row in rows if row[0] >= cutoff]
            if recent:
                updated[key] = recent
        current = {(stamp, reset): remaining for stamp, reset, remaining in updated.get(scope, [])}
        for stamp, reset, remaining in self.valid_points(points):
            if stamp >= cutoff:
                current[stamp, reset] = remaining
        if current:
            updated[scope] = sorted((stamp, reset, remaining) for (stamp, reset), remaining in current.items())
        self.path.parent.mkdir(exist_ok=True, parents=True)
        temp = self.path.with_suffix(".tmp")
        temp.write_text(json.dumps({"accounts": updated}), encoding="utf-8")
        temp.replace(self.path)
        self.accounts = updated

    def samples(self, scope, quota):
        if not scope or not quota:
            return []
        selected = {}
        for stamp, reset, value in self.accounts.get(scope, []):
            distance = abs(reset - quota.reset_at)
            if distance > RESET_CLOCK_TOLERANCE or not quota.reset_at - self.window_seconds <= stamp < quota.reset_at:
                continue
            previous = selected.get(stamp)
            if previous is None or distance < previous[0]:
                selected[stamp] = (distance, value)
        return sorted((stamp, value) for stamp, (_, value) in selected.items())

    def forecast(self, scope, quota, now):
        if now >= quota.reset_at:
            return None
        if quota.remaining == 0:
            return Estimate(now, 0)
        samples = [(stamp, value) for stamp, value in self.samples(scope, quota) if stamp <= now]
        if not samples:
            return None
        latest_stamp, latest_balance = samples[-1]
        if latest_balance != quota.remaining or now - latest_stamp > MAX_FORECAST_SAMPLE_GAP:
            return None

        recent = self._recent_pace(samples)
        long_window = self._weekly_pace(scope, quota, samples) if self.window_seconds == WEEK_SECONDS else None
        projection = long_window or recent
        if projection is None:
            return None

        empty_at = None
        reset_balance = quota.remaining
        if projection.rate > 0:
            time_to_empty = quota.remaining / projection.rate
            projection_start = now if latest_stamp + time_to_empty <= now else latest_stamp
            empty_at = projection_start + time_to_empty
            reset_balance = max(0, quota.remaining - (quota.reset_at - projection_start) * projection.rate)
        return Estimate(
            empty_at, reset_balance, projection.basis_seconds,
            rate_per_hour=recent.rate * 3600 if recent else None,
            using_last_rate=recent.using_last_rate if recent else False,
            idle_seconds=projection.idle_seconds, uses_long_window=long_window is not None,
        )

    def _recent_pace(self, samples):
        minimum_span = min(3600, self.forecast_seconds / 2)
        latest_stamp = samples[-1][0]
        anchor = None
        for index in range(len(samples) - 1, 0, -1):
            stamp, balance = samples[index]
            previous_balance = samples[index - 1][1]
            if balance == previous_balance:
                continue
            if anchor is None:
                anchor = stamp
            if balance < previous_balance:
                # Confirmed idle after the latest drop can complete the observation period.
                idle_after_drop = latest_stamp - stamp if stamp == anchor else 0
                measured = self._rate_ending_at(samples, index, minimum_span - idle_after_drop)
                if measured is not None:
                    break
        else:
            flat_since = samples[0][0] if anchor is None else anchor
            idle_seconds = latest_stamp - flat_since
            if idle_seconds < minimum_span:
                return None
            return _Pace(0, idle_seconds, idle_seconds)

        span, weighted_seconds, weighted_decline = measured
        # Keep confirmed observations since the trusted rate, including those before a new drop.
        observed_seconds = observed_decline = idle_seconds = 0
        for cursor in range(index + 1, len(samples)):
            stamp, balance = samples[cursor]
            previous_stamp, previous_balance = samples[cursor - 1]
            seconds = stamp - previous_stamp
            decline = previous_balance - balance
            if not _usable_interval(seconds, decline):
                continue
            observed_seconds += seconds
            observed_decline += decline
            if decline == 0:
                idle_seconds += seconds
        rate = (weighted_decline + observed_decline) / (weighted_seconds + observed_seconds)
        return _Pace(rate, span + observed_seconds, idle_seconds, using_last_rate=anchor != samples[index][0])

    def _weekly_pace(self, scope, quota, samples):
        latest_stamp = samples[-1][0]
        cutoff = latest_stamp - WEEKLY_PROJECTION_SECONDS
        first_stamp = samples[0][0]
        preceding = {}
        if first_stamp > cutoff:
            preceding = {stamp: (stamp, reset, balance) for stamp, reset, balance in self.accounts.get(scope, [])
                         if stamp < first_stamp and abs(quota.reset_at - reset) > RESET_CLOCK_TOLERANCE}
        points = [*preceding.values(), *((stamp, quota.reset_at, balance) for stamp, balance in samples)]
        baseline = self._projection_pace(points, cutoff, MIN_WEEKLY_PROJECTION_SECONDS)
        if baseline is None:
            return None
        six_hour = self._projection_pace(points, latest_stamp - WEEKLY_ACCELERATION_SECONDS,
                                        MIN_WEEKLY_ACCELERATION_SECONDS)
        if six_hour is None or six_hour.rate <= baseline.rate:
            return baseline
        coverage = (six_hour.basis_seconds - MIN_WEEKLY_ACCELERATION_SECONDS) / (
            WEEKLY_ACCELERATION_SECONDS - MIN_WEEKLY_ACCELERATION_SECONDS
        )
        adjusted_rate = baseline.rate + (six_hour.rate - baseline.rate) * WEEKLY_ACCELERATION_WEIGHT * coverage
        return replace(baseline, rate=adjusted_rate)

    @staticmethod
    def _projection_pace(points, cutoff, minimum_span):
        latest_stamp = points[-1][0]
        observed_seconds = weighted_seconds = weighted_decline = idle_seconds = 0
        for index in range(len(points) - 1, 0, -1):
            stamp, reset, balance = points[index]
            previous_stamp, previous_reset, previous_balance = points[index - 1]
            if stamp <= cutoff:
                break
            if abs(reset - previous_reset) > RESET_CLOCK_TOLERANCE:
                continue
            decline = previous_balance - balance
            if decline < 0:
                break
            duration = stamp - previous_stamp
            if decline and duration > WEEKLY_PROJECTION_SECONDS:
                continue
            interval_start = max(previous_stamp, cutoff)
            seconds = stamp - interval_start
            # Prorate the net change in a closed interval and taper its contribution at both edges.
            weight = seconds - (_weekly_edge_discount(interval_start - cutoff) - _weekly_edge_discount(stamp - cutoff))
            weight -= _weekly_edge_discount(latest_stamp - stamp) - _weekly_edge_discount(latest_stamp - interval_start)
            observed_seconds += seconds
            weighted_seconds += weight
            weighted_decline += decline * weight / duration
            if decline == 0:
                idle_seconds += seconds
        if observed_seconds < minimum_span:
            return None
        return _Pace(weighted_decline / weighted_seconds, observed_seconds, idle_seconds)

    def _rate_ending_at(self, samples, index, minimum_span):
        anchor, end_balance = samples[index]
        baseline = (anchor, end_balance)
        weighted_seconds = 0
        weighted_decline = 0
        for cursor in range(index, 0, -1):
            stamp, balance = samples[cursor]
            previous_stamp, previous_balance = samples[cursor - 1]
            if not _usable_interval(stamp - previous_stamp, previous_balance - balance):
                break
            if anchor - previous_stamp > self.forecast_seconds:
                break
            # Fade older intervals out before they cross the lookback boundary.
            age = anchor - (previous_stamp + stamp) / 2
            weight = min(1, 2 * (1 - age / self.forecast_seconds))
            weighted_seconds += (stamp - previous_stamp) * weight
            weighted_decline += (previous_balance - balance) * weight
            baseline = (previous_stamp, previous_balance)

        span = anchor - baseline[0]
        decline = baseline[1] - end_balance
        if span < minimum_span or decline < 2:
            return None
        return span, weighted_seconds, weighted_decline


def rpc_message(request_id, method):
    if method not in METHODS:
        raise ValueError("Only read-only Codex RPC methods are supported")
    request = {"method": method}
    if request_id is not None:
        request["id"] = request_id
    if method == "initialize":
        request["params"] = {"clientInfo": {"name": "codex_quota_hud", "title": "Codex Quota HUD", "version": "0.2.1"}}
    elif method == "account/read":
        request["params"] = {"refreshToken": False}
    return json.dumps(request) + "\n"


def installed_cli(local, program_files):
    managed = Path(local) / "OpenAI" / "Codex" / "bin"
    standalone = Path(local) / "Programs" / "OpenAI" / "Codex" / "bin"
    system = Path(program_files) / "OpenAI" / "Codex" / "bin"
    for directory in (managed, standalone, system):
        candidates = []
        for path in (directory / "codex.exe", *directory.glob("*/codex.exe")):
            try:
                resolved = path.resolve(strict=True)
                if resolved.is_relative_to(directory.resolve()) and resolved.is_file():
                    candidates.append((resolved.stat().st_mtime_ns, resolved))
            except OSError:
                continue
        if candidates:
            return max(candidates, key=lambda candidate: candidate[0])[1]
    return None


def read_account(today):
    executable = installed_cli(os.environ["LOCALAPPDATA"], os.environ.get("ProgramFiles", r"C:\Program Files"))
    if not executable:
        raise RuntimeError("找不到 Codex CLI")
    env = {key: value for key, value in os.environ.items()
           if key.upper() not in {"OPENAI_API_KEY", "CODEX_API_KEY"}}
    process = subprocess.Popen(
        [str(executable), "app-server", "--listen", "stdio://"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        text=True, encoding="utf-8", env=env,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    output = queue.Queue()

    def collect():
        try:
            for line in process.stdout:
                try:
                    message = json.loads(line)
                    if isinstance(message, dict) and "id" in message:
                        output.put(message)
                except ValueError:
                    continue
        finally:
            output.put(None)

    def send(request_id, method):
        process.stdin.write(rpc_message(request_id, method))
        process.stdin.flush()

    def results(ids):
        found = {}
        until = time.monotonic() + 10
        try:
            while len(found) < len(ids):
                response = output.get(timeout=max(0, until - time.monotonic()))
                if response is None:
                    break
                if response.get("id") in ids:
                    found[response["id"]] = response.get("result")
        except queue.Empty:
            pass
        return found

    threading.Thread(target=collect, daemon=True).start()
    try:
        send(1, "initialize")
        if not isinstance(results({1}).get(1), dict):
            raise RuntimeError("Codex 连接暂不可用")
        send(None, "initialized")
        send(2, "account/read")
        send(3, "account/rateLimits/read")
        send(4, "account/usage/read")
        response = results({2, 3, 4})
        account_result = response.get(2)
        if not isinstance(account_result, dict):
            raise RuntimeError("账号状态暂不可用")
        account = account_result.get("account")
        if not isinstance(account, dict) or account.get("type") != "chatgpt":
            return None, {"status": "请用 ChatGPT 登录 Codex"}
        email = account.get("email")
        if not isinstance(email, str) or not email:
            raise RuntimeError("账号标识暂不可用")
        identity = [email.casefold(), account.get("accountId"), account.get("workspaceId"), account.get("planType")]
        scope = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
        quota, tokens = response.get(3), response.get(4)
        parsed = {"at": time.time()}
        if isinstance(quota, dict):
            five_hour = quota_window(quota, FIVE_HOUR_MINUTES) if account.get("planType") == "plus" else None
            parsed.update(weekly=weekly_quota(quota), five_hour=five_hour, cards=reset_cards(quota))
        if isinstance(tokens, dict):
            parsed["days"] = account_usage(tokens, today)
            summary = tokens.get("summary")
            total = summary.get("lifetimeTokens") if isinstance(summary, dict) else None
            parsed["total_tokens"] = total if type(total) is int and total >= 0 else None
        if not isinstance(quota, dict) or not isinstance(tokens, dict):
            parsed["status"] = "部分数据暂未刷新"
        return scope, parsed
    finally:
        try:
            process.stdin.close()
            process.wait(timeout=1)
        except (OSError, subprocess.TimeoutExpired):
            process.kill()
            process.wait(timeout=3)
        process.stdout.close()
