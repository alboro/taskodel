# SPDX-License-Identifier: MIT
# Copyright (c) 2026 alboro <alboro@users.noreply.github.com>

"""What a run's log says it did, and how much of the Claude subscription is left.

The runs go under the subscription, not the API; the log tells how much of it they spend.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.support import event, rate_limit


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
