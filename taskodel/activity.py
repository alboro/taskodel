# SPDX-License-Identifier: MIT
# Copyright (c) 2026 alboro <alboro@users.noreply.github.com>

"""Read board run events, Codex's own session logs, and probe current Claude subscription limits."""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from . import runners


FIVE_HOUR_WINDOW = "five_hour"
SEVEN_DAY_WINDOW = "seven_day"
#: Not a subscription window: the runner could not reach its API (no network, DNS, a server error).
#: The run is no fault of the task's: the runner rests a few minutes and the task stays in the queue.
OUTAGE_WINDOW = "outage"
#: Not a subscription window either: the runner ended the run with an error in words nobody has listed
#: (Codex's «workspace routing discovery failed», an API error of the request itself). Whatever the words,
#: the task is not to blame: the runner rests, longer after each break in a row, and the task stays in the queue.
BREAK_WINDOW = "break"
#: Codex's windows by their length in minutes, named as Claude names its own.
CODEX_WINDOWS = {300: FIVE_HOUR_WINDOW, 10080: SEVEN_DAY_WINDOW}
#: «You’ve hit your usage limit. … try again at 2:55 AM.»: the ChatGPT subscription is spent
#: (or a workspace's credits and spend cap, in Codex's other words for it).
CODEX_USAGE_LIMIT = re.compile(
    r"hit your usage limit|reached your usage limit|usage limit reached|out of credits|hit your spend cap"
    r"|reached your spend limit",
    re.IGNORECASE,
)
#: «try again at 2:55 AM» (the same day) or «try again at Dec 22nd, 2026 2:55 AM»: Codex's local time.
CODEX_RETRY_AT = re.compile(
    r"try again at\s+(?:(?P<month>[A-Za-z]{3})[A-Za-z]*\.?\s+(?P<day>\d{1,2})(?:st|nd|rd|th)?,?\s+(?P<year>\d{4}),?"
    r"\s+(?:at\s+)?)?(?P<hour>\d{1,2}):(?P<minute>\d{2})(?:\s*(?P<half>[AaPp])\.?[Mm]\.?)?",
    re.IGNORECASE,
)
#: A Codex run that lost its connection: its stream dropped, DNS failed, or the server answered 5xx.
CODEX_OUTAGE = re.compile(
    r"stream disconnected|error sending request|dns error|failed to lookup address|connection (?:refused|reset)"
    r"|failed to connect|unexpected status 5\d\d|service unavailable|bad gateway|gateway time-?out|overloaded",
    re.IGNORECASE,
)
#: The line of plain text (its stderr) with which Claude Code ends a run whose background work did not
#: finish in ``runners.CLAUDE_BACKGROUND_WAIT``: the result it writes after it looks like a success.
CLAUDE_BACKGROUND_STOPPED = "Background tasks still running"
#: «try again in 2 days 3 hours 5 minutes»: older versions of Codex.
CODEX_RETRY_IN = re.compile(r"try again in\s+(?P<span>[^.]*)", re.IGNORECASE)
SPAN_PART = re.compile(r"(\d+)\s*(day|hour|hr|minute|min|second|sec)", re.IGNORECASE)
SPAN_SECONDS = {"day": 86400, "hour": 3600, "hr": 3600, "minute": 60, "min": 60, "second": 1, "sec": 1}
MONTHS = {name: number for number, name in enumerate(
    ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), start=1)}


@dataclass(frozen=True)
class SubscriptionUse:
    """How much of the subscription's windows is spent: the log's latest ``rate_limit_event``.

    Runs go under the owner's subscription (a ``claude setup-token`` token), so this is
    what a run really spends; the price in dollars is only Claude Code's estimate.
    """

    five_hour: float | None
    five_hour_resets: int
    seven_day: float | None
    seven_day_resets: int


@dataclass(frozen=True)
class LimitHit:
    """A runner's spent subscription: when it resets (Unix time; 0 — the runner did not say) and its window.

    Also a run that failed with the subscription not spent: a lost connection (``OUTAGE_WINDOW``) or a
    break (``BREAK_WINDOW``); ``resets_at`` is then when the runner is tried again.
    """

    resets_at: int
    window: str | None
    #: What the runner said when it broke the run: the status shows it.
    detail: str | None = None

    @property
    def is_five_hour(self) -> bool:
        return self.window == FIVE_HOUR_WINDOW

    @property
    def is_outage(self) -> bool:
        return self.window == OUTAGE_WINDOW

    @property
    def is_break(self) -> bool:
        return self.window == BREAK_WINDOW

    @property
    def is_failure(self) -> bool:
        """The run failed and the subscription is not spent: the runner rests for minutes, not until a reset."""
        return self.window in (OUTAGE_WINDOW, BREAK_WINDOW)


@dataclass(frozen=True)
class Activity:
    """What a run's stream-json log says it has done so far."""

    tool_calls: int
    last_tool: str | None
    last_text: str | None
    #: The run's final answer, once it has ended.
    result: str | None
    #: Claude Code's estimate at API prices — not a charge: the runs go under the subscription.
    cost_usd: float | None
    subscription: SubscriptionUse | None = None
    limit_hit: LimitHit | None = None
    #: Claude Code stopped the agent's background work and ended the run: the task is half done.
    background_stopped: bool = False


@dataclass(frozen=True)
class CodexUse:
    """How much of Codex's windows was spent, as the newest session of the board's Codex profile last saw it.

    ``codex exec --json`` tells nothing of the windows; Codex's own session log does
    (``rate_limits`` of its ``token_count`` events), as of the time of that session.
    """

    #: When the session saw it: Unix time.
    seen_at: int
    use: SubscriptionUse

    def limit(self, moment: float) -> LimitHit | None:
        """A window spent to the end that has not reset by *moment*: Codex is limited until then."""
        spent = [
            LimitHit(resets, window)
            for window, used, resets in (
                (FIVE_HOUR_WINDOW, self.use.five_hour, self.use.five_hour_resets),
                (SEVEN_DAY_WINDOW, self.use.seven_day, self.use.seven_day_resets),
            )
            if used is not None and used >= 1 and resets > moment
        ]
        return max(spent, key=lambda hit: hit.resets_at, default=None)


@dataclass(frozen=True)
class ClaudeQuota:
    """Utilization of the five-hour and the weekly window, as fractions."""

    utilization: float | None = None
    week_utilization: float | None = None

    @staticmethod
    def _left(used: float | None) -> float | None:
        return round(max(0.0, 100 - 100 * used), 2) if used is not None else None

    @property
    def remaining_percent(self) -> float | None:
        return self._left(self.utilization)

    @property
    def week_remaining_percent(self) -> float | None:
        return self._left(self.week_utilization)

    def below(self, percent: int | None, *, week: bool = False) -> bool:
        """Whether less than *percent* is left of the five-hour window (of the weekly one with *week*)."""
        used = self.week_utilization if week else self.utilization
        return percent is not None and used is not None and used > (100 - percent) / 100


def _short(text: str, limit: int = 160) -> str:
    line = " ".join(text.split())
    return line if len(line) <= limit else line[: limit - 1] + "…"


def _tool(use: dict) -> str:
    given = use.get("input") or {}
    detail = next(
        (given[key] for key in ("description", "file_path", "command", "pattern", "prompt") if given.get(key)), ""
    )
    name = str(use.get("name", "?"))
    return f"{name}: {_short(str(detail), 120)}" if detail else name


def _events(lines: Iterable[str]) -> Iterable[dict]:
    for line in lines:
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue  # stderr or an unfinished line
        if isinstance(event, dict):
            yield event


def claude_outage(result_event: dict) -> LimitHit | None:
    """The outage a Claude run's final ``result`` reports: it ended on an API error that is not the request's own.

    ``terminal_reason == "api_error"`` with no HTTP status (no network, DNS) or a 5xx one; a 4xx
    (a bad token, a refused request, 429 — the limit, told by ``rate_limit_event``) is no outage.
    """
    if not result_event.get("is_error") or result_event.get("terminal_reason") != "api_error":
        return None
    status = result_event.get("api_error_status")
    if status is None or (isinstance(status, int) and status >= 500):
        return LimitHit(0, OUTAGE_WINDOW)
    return None


def codex_outage(message: str) -> LimitHit | None:
    """The outage a failed Codex turn's *message* reports: the connection, not the task."""
    return LimitHit(0, OUTAGE_WINDOW) if CODEX_OUTAGE.search(message) else None


def runner_break(message: str) -> LimitHit:
    """The break of a run its runner ended with an error that is neither a limit nor a lost connection."""
    return LimitHit(0, BREAK_WINDOW, _short(message, 200) or None)


def claude_break(result_event: dict) -> LimitHit | None:
    """The break a Claude run's final ``result`` reports: it ended on an error (``claude_outage`` is asked first)."""
    return runner_break(str(result_event.get("result", ""))) if result_event.get("is_error") else None


def _claude_activity(events: Iterable[dict]) -> Activity:
    tool_calls, last_tool, last_text, result, cost, subscription, hit = 0, None, None, None, None, None, None
    outage: LimitHit | None = None
    broke: LimitHit | None = None
    for event in events:
        if event.get("type") == "assistant":
            for part in event.get("message", {}).get("content", []):
                if part.get("type") == "tool_use":
                    tool_calls += 1
                    last_tool = _tool(part)
                elif part.get("type") == "text" and part.get("text", "").strip():
                    last_text = _short(part["text"])
        elif event.get("type") == "result":
            result = _short(str(event.get("result", "")), 400)
            cost = event.get("total_cost_usd")
            outage = claude_outage(event)
            broke = None if outage else claude_break(event)
        elif event.get("type") == "rate_limit_event":
            info = event.get("rate_limit_info") or {}
            hit = LimitHit(info.get("resetsAt") or 0, info.get("rateLimitType")) if info.get("status") == "rejected" else None
            windows = info.get("unifiedWindows") or {}
            five, week = windows.get(FIVE_HOUR_WINDOW) or {}, windows.get("seven_day") or {}
            if "utilization" in five or "utilization" in week:
                subscription = SubscriptionUse(
                    five.get("utilization"), five.get("resetsAt", 0), week.get("utilization"), week.get("resetsAt", 0),
                )
    # A spent subscription is told by its own event and wins over the API error the run ended on.
    return Activity(tool_calls, last_tool, last_text, result, cost, subscription, hit or outage or broke)


CODEX_TOOLS = {"command_execution": "command", "file_change": "changes", "mcp_tool_call": "tool", "web_search": "query"}


def codex_reset(message: str, written: datetime) -> int | None:
    """When the Codex limit of *message* lifts: Unix time, or ``None`` when the message does not say.

    Codex names the local time: «try again at 2:55 AM» on the day of the message, «try again at
    Dec 22nd, 2026 2:55 AM» on another day; older versions «try again in 2 days 3 hours 5 minutes».
    *written* is when the message was written: a bare time is the first such moment from then on.
    """
    at = CODEX_RETRY_AT.search(message)
    if at:
        hour, minute = int(at["hour"]), int(at["minute"])
        if at["half"]:
            if not 1 <= hour <= 12:
                return None
            hour = hour % 12 + (12 if at["half"].lower() == "p" else 0)
        if hour > 23 or minute > 59:
            return None
        if at["year"]:
            month = MONTHS.get(at["month"].lower())
            try:
                moment = datetime(int(at["year"]), month or 0, int(at["day"]), hour, minute)
            except ValueError:
                return None
            return int(moment.timestamp())
        moment = written.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if moment + timedelta(minutes=1) <= written:  # the minute has passed today: it is tomorrow's
            moment += timedelta(days=1)
        return int(moment.timestamp())
    within = CODEX_RETRY_IN.search(message)
    if within:
        span = within["span"]
        seconds = sum(int(number) * SPAN_SECONDS[unit.lower()] for number, unit in SPAN_PART.findall(span))
        if not seconds and "less than a minute" in span.lower():
            seconds = 60
        if seconds:
            return int((written + timedelta(seconds=seconds)).timestamp())
    return None


def codex_limit(message: str, written: datetime) -> LimitHit | None:
    """The Codex usage limit *message* reports, with its reset if it names one (0 — it does not)."""
    if not CODEX_USAGE_LIMIT.search(message):
        return None
    return LimitHit(codex_reset(message, written) or 0, None)


def _codex_activity(events: Iterable[dict], written: datetime) -> Activity:
    tools_seen: set[str] = set()
    last_tool = last_text = result = error = hit = broke = None
    for event in events:
        event_type = event.get("type")
        if event_type in ("item.started", "item.updated", "item.completed"):
            item = event["item"]
            kind = item["type"]
            if kind in CODEX_TOOLS and item["id"] not in tools_seen:
                tools_seen.add(item["id"])
                detail = item.get(CODEX_TOOLS[kind])
                if kind == "file_change":
                    detail = ", ".join(change["path"] for change in detail or ())
                last_tool = f"{kind}: {_short(detail, 120)}" if detail else kind
            elif event_type == "item.completed" and kind == "agent_message":
                last_text = item["text"]
        elif event_type == "turn.completed":
            hit = broke = None
            if last_text:
                result = _short(last_text, 400)
        elif event_type in ("turn.failed", "error"):
            message = str((event.get("error") or {}).get("message", "") if event_type == "turn.failed"
                          else event.get("message", ""))
            hit = codex_limit(message, written) or hit
            if event_type == "turn.failed":
                # Only the failed turn says the connection is gone: «Reconnecting…» errors before it are retries.
                hit = hit or codex_outage(message)
                # In any other words the failed turn is a break: the runner ended the run, not the task.
                broke = runner_break(message)
                result = _short(message, 400)
            else:
                error = _short(message, 400)
    return Activity(len(tools_seen), last_tool, _short(last_text) if last_text else None, result or error, None,
                    limit_hit=hit or broke)


def activity(log: Path, provider: runners.Provider = "claude") -> Activity:
    with log.open(encoding="utf-8", errors="replace") as stream:
        events = _events(stream)
        if provider == "codex":
            # A bare «try again at 2:55 AM» is counted from when the log was last written: the run's end.
            return _codex_activity(events, datetime.fromtimestamp(log.stat().st_mtime))
        seen = _claude_activity(events)
        stream.seek(0)
        return replace(seen, background_stopped=any(line.startswith(CLAUDE_BACKGROUND_STOPPED) for line in stream))


def _unix_time(text: object) -> int | None:
    try:
        return int(datetime.fromisoformat(str(text).replace("Z", "+00:00")).timestamp())
    except ValueError:
        return None


#: How many of Codex's newest sessions ``codex_use`` looks through for one that saw the windows.
CODEX_SESSIONS_READ = 5


def codex_use(codex_home: Path | None) -> CodexUse | None:
    """Codex's windows as the newest session of the board's profile that saw them; ``None`` — none did.

    Only reads ``<codex_home>/sessions``: a run of Codex writes its session there. A session that
    ran into the limit tells nothing of its windows: an earlier one is read then.
    """
    sessions = codex_home / "sessions" if codex_home is not None else None
    if sessions is None or not sessions.is_dir():
        return None
    newest = sorted(sessions.rglob("rollout-*.jsonl"), key=lambda path: path.name, reverse=True)
    for session in newest[:CODEX_SESSIONS_READ]:
        seen = _codex_session_use(session)
        if seen is not None:
            return seen
    return None


def _codex_session_use(session: Path) -> CodexUse | None:
    seen: CodexUse | None = None
    try:
        with session.open(encoding="utf-8", errors="replace") as stream:
            for event in _events(line for line in stream if '"rate_limits"' in line):
                payload = event.get("payload")
                limits = payload.get("rate_limits") if isinstance(payload, dict) else None
                if not isinstance(limits, dict):
                    continue
                windows = {}
                for name in ("primary", "secondary"):
                    window = limits.get(name)
                    if isinstance(window, dict) and window.get("window_minutes") in CODEX_WINDOWS:
                        windows[CODEX_WINDOWS[window["window_minutes"]]] = window
                at = _unix_time(event.get("timestamp"))
                if not windows or at is None:
                    continue
                five, week = windows.get(FIVE_HOUR_WINDOW) or {}, windows.get(SEVEN_DAY_WINDOW) or {}
                seen = CodexUse(at, SubscriptionUse(
                    _fraction(five.get("used_percent")), int(five.get("resets_at") or 0),
                    _fraction(week.get("used_percent")), int(week.get("resets_at") or 0),
                ))
    except OSError:
        return None
    return seen


def _fraction(percent: object) -> float | None:
    return float(percent) / 100 if isinstance(percent, (int, float)) else None


def probe_claude_quota(model: str, access: runners.Access) -> ClaudeQuota:
    """Ask the pinned Claude Code account for a short response and read its limit events."""
    command = [
        access.executable, "--safe-mode", "-p", "Reply with OK.",
        "--model", model, "--effort", "low", "--tools", "", "--no-session-persistence",
        "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
        "--system-prompt", "Reply with OK.", "--output-format", "stream-json", "--verbose",
    ]
    try:
        with TemporaryDirectory(prefix="taskodel-quota-") as directory:
            result = subprocess.run(
                command, cwd=directory, env=access.environment, stdin=subprocess.DEVNULL,
                capture_output=True, text=True, timeout=20,
            )
    except (OSError, subprocess.TimeoutExpired):
        return ClaudeQuota()
    seen = _claude_activity(_events(result.stdout.splitlines()))
    use, hit = seen.subscription, seen.limit_hit
    five = 1.0 if hit and hit.is_five_hour else (use.five_hour if use else None)
    return ClaudeQuota(five, 1.0 if hit and hit.window == SEVEN_DAY_WINDOW else (use.seven_day if use else None))
