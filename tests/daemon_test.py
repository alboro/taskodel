# SPDX-License-Identifier: MIT
# Copyright (c) 2026 alboro <alboro@users.noreply.github.com>

"""The daemon: one run at a time on a project's board, a fresh agent per task.

One run at a time on a board, so that agents do not get in each other's way (running the
tests, say); the boards of different projects run side by side.
"""

from __future__ import annotations

import json
from datetime import datetime

import pytest

from tests.support import DEMO_INI, EndedProcess, rate_limit


def _ready(runners, access=None):
    """``runners.check`` that finds every runner ready with *access*."""
    given = access or runners.Access("/bin/agent", {})
    return lambda provider, accounts, identify=False: runners.Readiness("Готов", given)


def _ended_run(daemon, state, job, lock, strategy, log="run.jsonl"):
    """What ``launch`` returns for a run that has already ended."""
    record = state.RunRecord(
        role=job.role.key, place=job.task.place, task=job.task.key, label=job.task.label,
        fingerprint=strategy.fingerprint(job.task.key), provider=job.assignment.provider,
        model=job.assignment.model, effort=job.assignment.effort, pid=1, log=log, started=state.now(),
    )
    return daemon.Run(job.role, job.task, EndedProcess(), lock, record)


def test_one_run_on_the_whole_board(daemon, tmp_path):
    first = daemon.try_lock(tmp_path)
    try:
        assert first is not None
        assert daemon.try_lock(tmp_path) is None
    finally:
        daemon.os.close(first)
    again = daemon.try_lock(tmp_path)
    assert again is not None
    daemon.os.close(again)


@pytest.mark.parametrize(("folder", "role_key", "model", "effort", "title"), [
    ("2-plan", "planner", "opus", "xhigh", "планировщик"),
    ("4-review", "reviewer", "opus", "high", "ревьюер"),
])
def test_claude_runs_its_model_with_its_effort_on_the_given_task(
    project, daemon, runners, settings, folder, role_key, model, effort, title,
):
    project.task(folder, "300-a.md", "**Зависит от:** —")
    board = project.board()
    strategy = project.strategy(board)
    role = board.role(role_key)
    [task] = strategy.tasks(role_key)

    prompt = daemon.role_prompt(role, task, board.rules, strategy.locator(task))
    command = runners.command(settings.assignments(board)[role_key], "claude", prompt, "board 300")

    assert command[:2] == ["claude", "-p"]
    assert command[command.index("--model") + 1] == model
    assert command[command.index("--effort") + 1] == effort
    assert command[command.index("--permission-mode") + 1] == "auto"
    assert json.loads(command[command.index("--settings") + 1]) == {"outputStyle": "default"}
    assert f"docs/tasks/{folder}/300-a.md" in command[2]
    # The role named in the prompt is what the agent does.
    assert f"Ты — {title}" in command[2]


def test_the_prompt_names_the_role_its_rules_and_one_task(project, daemon):
    project.write_ini(DEMO_INI.replace("rules = docs/tasks/README.md", "rules = docs/tasks/README.md, docs/roles.md"))
    project.task("2-plan", "300-a.md")
    board = project.board()
    strategy = project.strategy(board)
    [task] = strategy.tasks("planner")

    prompt = daemon.role_prompt(board.role("planner"), task, board.rules, strategy.locator(task))

    assert prompt == (
        "Ты — планировщик на доске задач, колонка `2-plan`. Прочти `docs/tasks/README.md`, `docs/roles.md`: "
        "общие правила и раздел «2. Планировщик». Твоя задача — `docs/tasks/2-plan/300-a.md`; её выбрал демон "
        "доски, другие задачи не бери. Сделай по ней работу своей роли и перенеси её по правилам доски."
    )


@pytest.mark.parametrize(("place", "label", "name"), [
    ("4-review", "label", "20261211-100507-4-review-label.jsonl"),
    ("In Progress", "PROJ/12", "20261211-100507-In-Progress-PROJ-12.jsonl"),
])
def test_the_run_log_is_named_by_its_time_place_and_task(daemon, strategy, place, label, name):
    task = strategy.Task(key="k", label=label, number=None, place=place, name="n")

    assert daemon.log_name(datetime(2026, 12, 11, 10, 5, 7), task) == name


# A simple task may go straight to the last role, without a number: its run is named
# after the file.
def test_a_raw_task_runs_under_its_file_name(project, daemon, runners, settings, monkeypatch):
    path = project.tasks / "4-review" / "label.md"
    path.parent.mkdir(parents=True)
    path.write_text("Поменять подпись.\n", encoding="utf-8")
    project.logs.mkdir()
    board = project.board()
    strategy = project.strategy(board)
    [task] = strategy.tasks("reviewer")
    role = board.role("reviewer")
    job = daemon.RunnableJob(role, task, settings.assignments(board)["reviewer"], runners.Access("claude", {}))
    calls = []

    def popen(command, **kwargs):
        calls.append(command)
        return type("Process", (), {"pid": 42})()

    monkeypatch.setattr(daemon.subprocess, "Popen", popen)
    run = daemon.launch(job, 0, board, strategy)

    command = calls[0]
    assert command[command.index("--name") + 1] == "board 4-review label"
    assert "docs/tasks/4-review/label.md" in command[2]
    assert run.record.log.endswith("-4-review-label.jsonl")
    assert (run.record.role, run.record.task, run.record.label) == ("reviewer", "docs/tasks/4-review/label.md", "label")
    assert run.record.fingerprint == strategy.fingerprint(task.key)


def test_a_task_that_did_not_change_in_its_run_is_skipped_by_its_fingerprint(project, daemon, state, settings):
    path = project.task("4-review", "287-b.md", "**Зависит от:** —")
    board = project.board()
    strategy = project.strategy(board)
    [task] = strategy.tasks("reviewer")
    job = daemon.RunnableJob(board.role("reviewer"), task, settings.assignments(board)["reviewer"], None)
    lock = daemon.try_lock(project.logs)
    stuck = {}

    record = daemon.finish(_ended_run(daemon, state, job, lock, strategy), stuck, strategy)

    assert record.moved is False
    assert stuck == {task.key: strategy.fingerprint(task.key)}

    lock = daemon.try_lock(project.logs)
    run = _ended_run(daemon, state, job, lock, strategy)
    path.write_text("ответ владельца", encoding="utf-8")
    stuck = {}
    assert daemon.finish(run, stuck, strategy).moved is True
    assert stuck == {}


def test_a_skipped_task_stays_skipped_after_a_restart_until_its_file_changes(project, state):
    unchanged = project.task("4-review", "287-b.md", "**Зависит от:** —")
    changed = project.task("2-plan", "204-a.md", "**Зависит от:** —")
    strategy = project.strategy()
    stuck = {
        "docs/tasks/4-review/287-b.md": strategy.fingerprint("docs/tasks/4-review/287-b.md"),
        "docs/tasks/2-plan/204-a.md": strategy.fingerprint("docs/tasks/2-plan/204-a.md"),
    }
    changed.write_text("ответ владельца", encoding="utf-8")

    state.save_state(project.logs, state.State(stuck=state.stuck_to_keep(stuck, strategy)))

    assert state.load_state(project.logs).stuck == {
        "docs/tasks/4-review/287-b.md": strategy.fingerprint("docs/tasks/4-review/287-b.md"),
    }
    assert unchanged.exists()


# A state file the daemon cannot read (an older shape, say) is a clean start, not an error.
def test_a_state_file_of_another_shape_is_an_empty_state(project, state):
    project.logs.mkdir()
    (project.logs / "state.json").write_text(json.dumps({"last": {
        "folder": "4-review", "number": 300, "model": "opus", "effort": "high", "pid": 42,
        "log": "old.jsonl", "started": "2026-12-08T10:00:00",
    }}), encoding="utf-8")

    assert state.load_state(project.logs) == state.State()


def test_a_second_daemon_does_not_start(project, daemon, settings):
    board = project.board()
    first = daemon.try_lock(project.logs, daemon.DAEMON_LOCK)
    try:
        assert daemon.serve(board, project.strategy(board), settings.assignments(board), interval=0, once=True) == 0
    finally:
        daemon.os.close(first)

    assert not (project.logs / "state.json").exists()


def test_a_pass_over_an_empty_board_starts_nothing_and_leaves_the_state(project, daemon, state, settings):
    project.task("1-spec", "300-a.md", "**Зависит от:** —")
    board = project.board()

    assert daemon.serve(board, project.strategy(board), settings.assignments(board), interval=0, once=True) == 0

    saved = state.load_state(project.logs)
    assert (saved.run, saved.daemon_pid) == (None, None)
    assert not daemon.is_held(project.logs, daemon.DAEMON_LOCK)


def test_without_the_pinned_account_the_daemon_takes_no_task(project, daemon, state, settings, monkeypatch):
    project.task("4-review", "287-b.md", "**Зависит от:** —")
    monkeypatch.setattr(daemon, "launch", lambda *args: pytest.fail("launched without the account"))
    board = project.board()

    assert daemon.serve(board, project.strategy(board), settings.assignments(board), interval=0, once=True) == 0

    assert state.load_state(project.logs).run is None
    assert not daemon.is_held(project.logs, daemon.BOARD_LOCK)


# A run that ran out of the subscription window is not the task's fault: the
# daemon waits for the reset and takes the task again.
def test_a_run_out_of_the_subscription_pauses_the_board_and_does_not_mark_the_task(
    project, daemon, state, status, settings, runners, monkeypatch,
):
    task_path = project.task("2-plan", "206-a.md", "**Зависит от:** —")
    resets_at = int(daemon.time.time()) + 3600
    monkeypatch.setattr(runners, "secret", lambda ref: "sk-ant-oat01-test")

    def ran_out(job, lock, board, strategy):
        (board.logs / "run.jsonl").write_text(rate_limit("rejected", resets_at), encoding="utf-8")
        return _ended_run(daemon, state, job, lock, strategy)

    monkeypatch.setattr(daemon, "launch", ran_out)
    board = project.board()
    strategy = project.strategy(board)
    assignments = settings.assignments(board)
    assert daemon.serve(board, strategy, assignments, interval=0, once=True) == 0

    saved = state.load_state(project.logs)
    assert saved.paused_until == resets_at
    assert saved.paused_window == "five_hour"
    assert saved.stuck == {}
    assert any(line.startswith("Лимит подписки Claude кончился — её очередь ждёт до ")
               for line in status.status_lines(board, strategy, assignments, project.dir / "agent.plist"))

    monkeypatch.setattr(daemon, "launch", lambda *args: pytest.fail("took a task before the reset"))
    assert daemon.serve(board, strategy, assignments, interval=0, once=True) == 0
    assert task_path.exists()


def test_unavailable_claude_does_not_block_codex_in_the_same_board(project, daemon, state, settings, runners,
                                                                    monkeypatch):
    review = project.task("4-review", "299-review.md")
    implementation = project.task("3-code", "300-code.md", plan=True)
    board = project.board()
    strategy = project.strategy(board)
    chosen = settings.assignments(board, {"realizator": "codex"})
    access = runners.Access("/bin/codex", {"CODEX_HOME": "codex"})
    checked = []

    def check(provider, accounts, identify=False):
        checked.append(provider)
        if provider == "claude":
            return runners.Readiness("Нет токена Claude")
        return runners.Readiness("Codex вошёл", access)

    def completed(job, lock, given_board, given_strategy):
        assert job.task.key == "docs/tasks/3-code/300-code.md"
        assert job.access == access
        prompt = daemon.role_prompt(job.role, job.task, given_board.rules, given_strategy.locator(job.task))
        assert "Ты — реализатор" in prompt and "3-code/300-code.md" in prompt
        assert daemon.is_held(given_board.logs, daemon.BOARD_LOCK)
        return _ended_run(daemon, state, job, lock, given_strategy)

    monkeypatch.setattr(runners, "check", check)
    monkeypatch.setattr(daemon, "launch", completed)

    assert daemon.serve(board, strategy, chosen, interval=0, once=True) == 0
    assert checked == ["claude", "codex"]
    saved = state.load_state(project.logs)
    assert saved.last.provider == "codex"
    assert "docs/tasks/4-review/299-review.md" not in saved.stuck
    assert review.exists() and implementation.exists()


def test_claude_limit_does_not_pause_codex(project, daemon, state, settings, runners, monkeypatch):
    project.task("4-review", "299-review.md")
    project.task("3-code", "300-code.md", plan=True)
    board = project.board()
    strategy = project.strategy(board)
    monkeypatch.setattr(runners, "check", _ready(runners))
    state.save_state(project.logs, state.State(paused_until=int(daemon.time.time()) + 3600, paused_window="five_hour"))
    taken = []

    def completed(job, lock, given_board, given_strategy):
        taken.append(job.task.key)
        return _ended_run(daemon, state, job, lock, given_strategy)

    monkeypatch.setattr(daemon, "launch", completed)

    assert daemon.serve(board, strategy, settings.assignments(board, {"realizator": "codex"}),
                        interval=0, once=True) == 0
    assert taken == ["docs/tasks/3-code/300-code.md"]


def test_a_weekly_rejection_does_not_switch_the_realizator_to_codex(project, daemon, state, settings, runners,
                                                                    monkeypatch):
    project.task("3-code", "300-code.md", plan=True)
    resets_at = int(daemon.time.time()) + 3600
    state.save_state(project.logs, state.State(paused_until=resets_at, paused_window="seven_day"))
    monkeypatch.setattr(runners, "check", _ready(runners))
    monkeypatch.setattr(daemon, "launch", lambda *args: pytest.fail("weekly pause switched to Codex"))
    board = project.board()

    assert daemon.serve(board, project.strategy(board), settings.assignments(board), interval=0, once=True) == 0
    assert state.load_state(project.logs).paused_until == resets_at


@pytest.mark.parametrize(("five_hour", "seven_day", "expected"), [
    (0.8, 0.79, "claude"),
    (0.81, 0.10, "codex"),
    (0.10, 0.81, "claude"),
    (None, 0.99, "claude"),
    (None, None, "claude"),
])
def test_the_realizator_uses_codex_only_below_twenty_percent(
    project, daemon, settings, runners, monkeypatch, five_hour, seven_day, expected,
):
    project.task("3-code", "300-code.md", plan=True)
    access = runners.Access("/bin/agent", {})
    monkeypatch.setattr(runners, "check", _ready(runners, access))
    calls = []

    def claude(command, **kwargs):
        calls.append((command[command.index("--model") + 1], kwargs["env"]))
        windows = {}
        if five_hour is not None:
            windows["five_hour"] = {"utilization": five_hour}
        if seven_day is not None:
            windows["seven_day"] = {"utilization": seven_day}
        line = json.dumps({"type": "rate_limit_event", "rate_limit_info": {"status": "allowed",
                                                                          "unifiedWindows": windows}})
        return daemon.subprocess.CompletedProcess(command, 0, line, "")

    monkeypatch.setattr(daemon.subprocess, "run", claude)
    board = project.board()

    job = daemon.runnable_job(board, project.strategy(board), {}, settings.assignments(board), {})

    assert calls == [("sonnet", access.environment)]
    assert job.task.key == "docs/tasks/3-code/300-code.md"
    assert job.assignment.provider == expected


def test_other_roles_and_explicit_codex_do_not_probe_claude(project, daemon, activity, settings, runners,
                                                            monkeypatch):
    monkeypatch.setattr(runners, "check", _ready(runners))
    monkeypatch.setattr(activity, "probe_claude_quota", lambda *args: pytest.fail("unwanted quota probe"))
    project.task("2-plan", "300-plan.md")
    board = project.board()
    chosen = settings.assignments(board, {"realizator": "codex", "planner": "opus"})

    assert daemon.runnable_job(board, project.strategy(board), {}, chosen, {}).task.name == "300-plan.md"
    project.task("3-code", "300-code.md", plan=True)
    assert daemon.runnable_job(board, project.strategy(board), {}, chosen, {}).task.name == "300-code.md"


def test_a_five_hour_pause_selects_codex_without_another_probe(project, daemon, activity, settings, runners,
                                                               monkeypatch):
    project.task("4-review", "299-review.md")
    project.task("3-code", "300-code.md", plan=True)
    monkeypatch.setattr(runners, "check", _ready(runners, runners.Access("/bin/codex", {})))
    monkeypatch.setattr(activity, "probe_claude_quota", lambda *args: pytest.fail("unwanted quota probe"))
    paused = {"claude": runners.Readiness("Жду сброса подписки")}
    hit = activity.LimitHit(1796603400, "five_hour")
    board = project.board()

    job = daemon.runnable_job(board, project.strategy(board), {}, settings.assignments(board), paused,
                              claude_pause=hit)

    assert job.task.name == "300-code.md"
    assert job.assignment.provider == "codex"


def test_the_realizator_waits_if_its_codex_fallback_is_unavailable(project, daemon, activity, settings, runners,
                                                                   monkeypatch):
    project.task("3-code", "300-code.md", plan=True)
    project.task("2-plan", "301-plan.md")
    monkeypatch.setattr(runners, "check", lambda provider, accounts, identify=False: {
        "claude": runners.Readiness("Готов", runners.Access("/bin/claude", {})),
        "codex": runners.Readiness("Codex: нужен вход"),
    }[provider])
    monkeypatch.setattr(activity, "probe_claude_quota", lambda *args: activity.ClaudeQuota(0.82))
    board = project.board()

    job = daemon.runnable_job(board, project.strategy(board), {}, settings.assignments(board), {})

    assert job.task.name == "301-plan.md"


# The boards of different projects run side by side: each its own locks, state and logs.
def test_two_projects_run_side_by_side(project, daemon, state, settings, runners, tmp_path, monkeypatch):
    other = type(project)(tmp_path / "other", project.settings, project.strategy_module)
    other.dir.mkdir()
    other.write_ini(DEMO_INI.replace("project = demo", "project = other"))
    other.write_rules((project.tasks / "README.md").read_text(encoding="utf-8"))
    project.task("4-review", "287-mine.md")
    other.task("4-review", "12-theirs.md")
    monkeypatch.setattr(runners, "check", _ready(runners))
    taken = []

    def completed(job, lock, board, strategy):
        taken.append((board.project, job.task.name))
        return _ended_run(daemon, state, job, lock, strategy)

    monkeypatch.setattr(daemon, "launch", completed)
    busy = [daemon.try_lock(project.logs, daemon.DAEMON_LOCK), daemon.try_lock(project.logs, daemon.BOARD_LOCK)]
    try:
        board = other.board()
        assert daemon.serve(board, other.strategy(board), settings.assignments(board), interval=0, once=True) == 0
    finally:
        for fd in busy:
            daemon.os.close(fd)

    assert taken == [("other", "12-theirs.md")]
    assert state.load_state(project.logs).last is None
