# SPDX-License-Identifier: MIT
# Copyright (c) 2026 alboro <alboro@users.noreply.github.com>

"""What a run's log says it did, and how much of the Claude subscription is left.

The runs go under the subscription, not the API; the log tells how much of it they spend.
"""

from __future__ import annotations

import os
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from tests.support import (
    BACKGROUND_STOPPED, CODEX_BREAK_LOG, CODEX_BREAK_MESSAGE, CODEX_LIMIT_LOG, CODEX_LIMIT_MESSAGE, codex_rate_limits,
    event, rate_limit,
)


def test_the_log_tells_what_the_run_did_and_what_it_cost(activity, tmp_path):
    log = tmp_path / "run.jsonl"
    log.write_text("\n".join([
        event(type="system", subtype="init"),
        event(type="assistant", message={"content": [
            {"type": "text", "text": "Читаю задачу."},
            {"type": "tool_use", "name": "Read", "input": {"file_path": "docs/tasks/README.md"}},
        ]}),
        event(type="user", message={"content": [{"type": "tool_result", "content": "…"}]}),
        event(type="assistant", message={"content": [
            {"type": "tool_use", "name": "Bash", "input": {"command": "pytest -q", "description": "Run the tests"}},
        ]}),
        event(type="rate_limit_event", rate_limit_info={"unifiedWindows": {
            "five_hour": {"utilization": 0.1, "resetsAt": 1796603400},
            "seven_day": {"utilization": 0.09, "resetsAt": 1796972400},
        }}),
        event(type="result", subtype="success", result="Ревью закончено.", total_cost_usd=1.5),
        '{"type": "assistant", "mess',  # the line the run is writing now
    ]), encoding="utf-8")

    seen = activity.activity(log)

    assert (seen.tool_calls, seen.last_tool, seen.last_text) == (2, "Bash: Run the tests", "Читаю задачу.")
    assert (seen.result, seen.cost_usd) == ("Ревью закончено.", 1.5)
    assert seen.subscription == activity.SubscriptionUse(0.1, 1796603400, 0.09, 1796972400)


def test_the_log_tells_when_the_window_the_run_ran_out_of_resets(activity, tmp_path):
    log = tmp_path / "run.jsonl"
    log.write_text("\n".join([rate_limit("allowed", 100), rate_limit("rejected", 1796603400)]), encoding="utf-8")
    assert activity.activity(log).limit_hit == activity.LimitHit(1796603400, "five_hour")

    log.write_text("\n".join([rate_limit("rejected", 100), rate_limit("allowed", 200)]), encoding="utf-8")
    assert activity.activity(log).limit_hit is None


def test_codex_log_shows_progress_outcome_and_failures(activity, tmp_path):
    log = tmp_path / "run.jsonl"
    tool = {"id": "item_1", "type": "command_execution", "command": "/bin/zsh -lc 'pytest -q'"}
    log.write_text("\n".join([
        event(type="thread.started", thread_id="session"),
        event(type="item.started", item=tool),
        event(type="item.completed", item={**tool, "status": "completed"}),
        event(type="item.completed", item={"id": "item_2", "type": "agent_message", "text": "Реализация готова."}),
        event(type="turn.completed", usage={"input_tokens": 2, "output_tokens": 1}),
    ]), encoding="utf-8")

    seen = activity.activity(log, "codex")

    assert (seen.tool_calls, seen.last_tool) == (1, "command_execution: /bin/zsh -lc 'pytest -q'")
    assert seen.result == "Реализация готова."
    assert seen.cost_usd is None
    log.write_text(event(type="turn.failed", error={"message": "Codex could not connect."}), encoding="utf-8")
    assert activity.activity(log, "codex").result == "Codex could not connect."
    log.write_text(event(type="error", message="Codex exited early."), encoding="utf-8")
    assert activity.activity(log, "codex").result == "Codex exited early."


@pytest.mark.parametrize(("window", "remaining"), [("five_hour", 0), ("seven_day", None)])
def test_quota_probe_only_uses_five_hour_rejections(activity, runners, monkeypatch, window, remaining):
    def claude(command, **kwargs):
        assert command[0] == "/bin/claude"
        assert command[command.index("--model") + 1] == "sonnet"
        assert command[command.index("--tools") + 1] == ""
        assert "--no-session-persistence" in command
        assert "--safe-mode" in command
        assert kwargs["env"]["CLAUDE_CODE_OAUTH_TOKEN"] == "test-token"
        # Outside every project: the probe reads no project's instructions.
        assert Path(kwargs["cwd"]).name.startswith("taskodel-quota-")
        return activity.subprocess.CompletedProcess(command, 1, rate_limit("rejected", 1796603400, window), "")

    monkeypatch.setattr(activity.subprocess, "run", claude)
    quota = activity.probe_claude_quota(
        "sonnet", runners.Access("/bin/claude", {"CLAUDE_CODE_OAUTH_TOKEN": "test-token"}),
    )

    assert quota.remaining_percent == remaining
    assert quota.below(20) == (window == "five_hour")
    # A spent week is the weekly window's: the quota switch may watch it too.
    assert quota.below(10, week=True) == (window == "seven_day")


# Codex says when its limit lifts in local time: a bare time is on the day of the message.
@pytest.mark.parametrize(("message", "written", "expected"), [
    (CODEX_LIMIT_MESSAGE, datetime(2026, 12, 21, 0, 31, 40), datetime(2026, 12, 21, 2, 55)),
    # The time has passed on the day the log was read: it is the next such moment.
    (CODEX_LIMIT_MESSAGE, datetime(2026, 12, 21, 3, 10), datetime(2026, 12, 22, 2, 55)),
    # The reset falls inside the minute of the message: still today.
    (CODEX_LIMIT_MESSAGE, datetime(2026, 12, 21, 2, 55, 30), datetime(2026, 12, 21, 2, 55)),
    ("You’ve hit your usage limit. Try again at 12:05 PM.", datetime(2026, 12, 21, 9, 0),
     datetime(2026, 12, 21, 12, 5)),
    ("You’ve hit your usage limit or try again at 12:30 AM.", datetime(2026, 12, 21, 23, 0),
     datetime(2026, 12, 22, 0, 30)),
    ("You've hit your usage limit. Visit https://chatgpt.com/settings/usage to purchase more credits "
     "or try again at Dec 22nd, 2026 2:55 AM.", datetime(2026, 12, 21, 0, 31), datetime(2026, 12, 22, 2, 55)),
    ("You've hit your usage limit. Try again at Jan 1st, 2027 9:15 PM.", datetime(2026, 12, 21),
     datetime(2027, 1, 1, 21, 15)),
    ("You've hit your usage limit. Try again in 2 days 3 hours 5 minutes.", datetime(2026, 12, 21, 10, 0),
     datetime(2026, 12, 23, 13, 5)),
    ("You've hit your usage limit. Try again in 3 hours.", datetime(2026, 12, 21, 10, 0),
     datetime(2026, 12, 21, 13, 0)),
])
def test_a_codex_limit_names_its_reset_in_local_time(activity, message, written, expected):
    assert activity.codex_limit(message, written) == activity.LimitHit(int(expected.timestamp()), None)


def test_a_codex_limit_without_a_time_has_no_reset_and_other_errors_are_no_limit(activity):
    written = datetime(2026, 12, 21, 0, 31)

    assert activity.codex_limit("You’ve hit your usage limit. Try again later.", written) == activity.LimitHit(0, None)
    assert activity.codex_limit("Your workspace is out of credits. Add credits to continue.", written) == \
        activity.LimitHit(0, None)
    assert activity.codex_limit("Codex could not connect.", written) is None
    assert activity.codex_limit("stream error: try again at 2:55 AM", written) is None


def test_a_codex_run_that_ran_out_of_the_subscription_tells_its_reset(activity, tmp_path):
    log = tmp_path / "run.jsonl"
    log.write_text(CODEX_LIMIT_LOG, encoding="utf-8")
    ended = datetime(2026, 12, 21, 0, 31, 41)
    os.utime(log, (ended.timestamp(), ended.timestamp()))

    seen = activity.activity(log, "codex")

    assert seen.limit_hit == activity.LimitHit(int(datetime(2026, 12, 21, 2, 55).timestamp()), None)
    assert seen.result == CODEX_LIMIT_MESSAGE
    # A completed turn is no limit, whatever an earlier error said.
    log.write_text(CODEX_LIMIT_LOG + event(type="turn.completed", usage={}), encoding="utf-8")
    assert activity.activity(log, "codex").limit_hit is None


def _session(codex_home: Path, name: str, *lines: str) -> Path:
    path = codex_home / "sessions" / "2026" / "12" / name[8:10] / f"rollout-2026-12-{name}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


# Codex's own session log tells how much of its windows is spent; the newest session that saw
# them counts: a session that ran into the limit (windows unknown) tells nothing.
def test_codex_use_is_the_last_known_windows_of_the_newest_session(activity, tmp_path):
    soon = int((datetime.now() + timedelta(hours=2)).timestamp())
    week = int((datetime.now() + timedelta(days=3)).timestamp())
    _session(tmp_path, "09T00-20-29-a", codex_rate_limits(
        "2026-12-08T22:33:18.654Z", {"used_percent": 99.0, "window_minutes": 300, "resets_at": soon}, None))
    _session(
        tmp_path, "15T02-31-46-b",
        event(timestamp="2026-12-15T00:31:46.000Z", type="session_meta", payload={"id": "b"}),
        codex_rate_limits("2026-12-15T00:31:51.988Z", {"used_percent": 1.0, "window_minutes": 300, "resets_at": soon},
                          {"used_percent": 0.0, "window_minutes": 10080, "resets_at": week}),
        codex_rate_limits("2026-12-15T00:46:37.428Z", {"used_percent": 14.0, "window_minutes": 300, "resets_at": soon},
                          {"used_percent": 100.0, "window_minutes": 10080, "resets_at": week}),
        codex_rate_limits("2026-12-15T00:47:00.000Z", None, None),
    )
    _session(tmp_path, "21T00-31-41-c", codex_rate_limits("2026-12-20T22:31:42.930Z", None, None))

    seen = activity.codex_use(tmp_path)

    assert seen.seen_at == int(datetime.fromisoformat("2026-12-15T00:46:37.428+00:00").timestamp())
    assert seen.use == activity.SubscriptionUse(0.14, soon, 1.0, week)
    assert seen.limit(datetime.now().timestamp()) == activity.LimitHit(week, "seven_day")
    assert seen.limit(week + 1) is None
    assert activity.codex_use(tmp_path / "nowhere") is None
    assert activity.codex_use(None) is None


def _claude_failure(status=None, text="API Error: Can't reach the API server — check your internet or DNS (ENOTFOUND)"):
    return event(type="result", subtype="success", is_error=True, terminal_reason="api_error",
                 api_error_status=status, result=text)


# 21 Dec 2026: the network dropped for twenty minutes; three planner runs ended on
# «Can't reach the API server» and the daemon skipped their tasks as ones that did not move.
@pytest.mark.parametrize("status", [None, 500, 529])
def test_a_claude_run_that_could_not_reach_the_api_reports_an_outage(activity, tmp_path, status):
    log = tmp_path / "run.jsonl"
    log.write_text(_claude_failure(status), encoding="utf-8")
    assert activity.activity(log).limit_hit == activity.LimitHit(0, activity.OUTAGE_WINDOW)


@pytest.mark.parametrize("status", [400, 401, 403])
def test_a_claude_api_error_of_the_request_itself_is_a_break_and_no_outage(activity, tmp_path, status):
    log = tmp_path / "run.jsonl"
    log.write_text(_claude_failure(status, "API Error: 401 invalid token"), encoding="utf-8")
    hit = activity.activity(log).limit_hit
    assert hit == activity.LimitHit(0, activity.BREAK_WINDOW, "API Error: 401 invalid token")
    assert hit.is_break and hit.is_failure and not hit.is_outage


def test_a_claude_run_that_ended_well_reports_no_break(activity, tmp_path):
    log = tmp_path / "run.jsonl"
    log.write_text(event(type="result", subtype="success", is_error=False, terminal_reason="completed",
                         result="Готово."), encoding="utf-8")
    assert activity.activity(log).limit_hit is None


def test_a_claude_limit_stays_a_limit_when_the_run_also_ends_on_an_api_error(activity, tmp_path):
    log = tmp_path / "run.jsonl"
    log.write_text("\n".join([rate_limit("rejected", 1796603400),
                              _claude_failure(429, "You've hit your 5-hour limit")]), encoding="utf-8")
    assert activity.activity(log).limit_hit == activity.LimitHit(1796603400, "five_hour")


@pytest.mark.parametrize("message", [
    "stream disconnected before completion: error sending request for url (https://chatgpt.com/backend-api/codex/responses)",
    "Reconnecting... 5/5 (stream disconnected before completion: dns error: failed to lookup address information)",
    "unexpected status 503 Service Unavailable",
    "unexpected status 502 Bad Gateway: upstream connect error",
])
def test_a_codex_run_that_lost_its_connection_reports_an_outage(activity, tmp_path, message):
    log = tmp_path / "run.jsonl"
    log.write_text(event(type="turn.failed", error={"message": message}), encoding="utf-8")
    assert activity.activity(log, "codex").limit_hit == activity.LimitHit(0, activity.OUTAGE_WINDOW)


def test_a_codex_failure_of_the_request_itself_is_a_break_and_no_outage(activity, tmp_path):
    message = "unexpected status 400 Bad Request: invalid model"
    log = tmp_path / "run.jsonl"
    log.write_text(event(type="turn.failed", error={"message": message}), encoding="utf-8")
    hit = activity.activity(log, "codex").limit_hit
    assert hit == activity.LimitHit(0, activity.BREAK_WINDOW, message)
    assert hit.is_break and not hit.is_outage


# 23 Dec 2026: Codex ended a run on «workspace routing discovery failed» before its agent did anything.
# The words were not in the list of lost connections: the task was skipped as one that did not move,
# and twenty-eight tasks waited behind it for a day.
def test_a_codex_run_that_failed_in_words_nobody_has_listed_reports_a_break(activity, tmp_path):
    log = tmp_path / "run.jsonl"
    log.write_text(CODEX_BREAK_LOG, encoding="utf-8")
    seen = activity.activity(log, "codex")
    assert seen.limit_hit == activity.LimitHit(0, activity.BREAK_WINDOW, CODEX_BREAK_MESSAGE)
    assert seen.tool_calls == 0


def test_a_codex_turn_that_failed_and_then_went_through_is_no_break(activity, tmp_path):
    log = tmp_path / "run.jsonl"
    log.write_text("\n".join([
        event(type="turn.failed", error={"message": CODEX_BREAK_MESSAGE}),
        event(type="item.completed", item={"id": "item_2", "type": "agent_message", "text": "Готово."}),
        event(type="turn.completed", usage={"input_tokens": 2, "output_tokens": 1}),
    ]), encoding="utf-8")
    assert activity.activity(log, "codex").limit_hit is None


def test_a_lost_connection_stays_an_outage_with_no_words_kept(activity):
    assert activity.LimitHit(0, activity.OUTAGE_WINDOW).is_failure
    assert not activity.LimitHit(0, activity.OUTAGE_WINDOW).is_break
    assert not activity.LimitHit(1796603400, "five_hour").is_failure


def test_a_claude_run_whose_background_work_was_stopped_tells_it(activity, tmp_path):
    ended = event(type="result", subtype="success", is_error=False, terminal_reason="completed", result="Жду форк.")
    log = tmp_path / "run.jsonl"
    log.write_text(f"{BACKGROUND_STOPPED}\n{ended}\n", encoding="utf-8")
    seen = activity.activity(log)
    assert seen.background_stopped
    assert seen.result == "Жду форк."

    quoted = event(type="assistant", message={"content": [{"type": "text", "text": BACKGROUND_STOPPED}]})
    log.write_text(f"{quoted}\n{ended}\n", encoding="utf-8")
    assert not activity.activity(log).background_stopped
