# SPDX-License-Identifier: MIT
# Copyright (c) 2026 alboro <alboro@users.noreply.github.com>

"""The daemon: one run at a time in a lane of a project's board, a fresh agent per task.

One run at a time in a lane, so that the agents who change the code do not get in each
other's way (running the tests, say); a role in a lane of its own (the planner, who writes
into its task) runs beside them, and the boards of different projects run side by side.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
from datetime import datetime
from types import SimpleNamespace

import pytest

from tests.support import (
    BACKGROUND_STOPPED, CODEX_BREAK_AFTER_WORK_LOG, CODEX_BREAK_LOG, CODEX_BREAK_MESSAGE,
    CODEX_LIMIT_LOG, CODEX_LIMIT_MESSAGE, DEMO_INI, FABLE_INI, ONE_ROLE_INI, EndedProcess, GoingProcess,
    codex_rate_limits, event, rate_limit,
)


def _ready(runners, access=None):
    """``runners.check`` that finds every runner ready with *access*."""
    given = access or runners.Access("/bin/agent", {})
    return lambda provider, accounts, identify=False: runners.Readiness("Ready", given)


def _ended_run(daemon, state, job, lock, strategy, log="run.jsonl", process=None):
    """What ``launch`` returns for a run that has already ended (or for *process*)."""
    record = state.RunRecord(
        role=job.role.key, place=job.task.place, task=job.task.key, label=job.task.label,
        fingerprint=strategy.fingerprint(job.task.key), provider=job.assignment.provider,
        model=job.assignment.model, effort=job.assignment.effort, pid=1, log=log, started=state.now(),
        lane=job.role.lane, number=job.task.number, session="session-1", gate=job.role.gate,
        epic=job.task.epic, epic_gate=job.role.epic_gate, account=job.access.account if job.access else None,
    )
    return daemon.Run(job.role, job.task, process or EndedProcess(), lock, record)


def _record(state, **fields):
    """A run as the state file keeps it: the realizator's, on task 300."""
    given = dict(role="realizator", place="3-code", task="docs/tasks/3-code/300-a.md", label="300", fingerprint="-",
                 provider="claude", model="sonnet", effort="high", pid=1, log="run.jsonl", started=state.now())
    given.update(fields)
    return state.RunRecord(**given)


def _stop(seconds):
    """``time.sleep`` that stops the daemon (Ctrl-C) after its first pass over the board."""
    raise KeyboardInterrupt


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
    assert f"You play the role «{title}»" in command[2]


def test_the_prompt_names_the_role_its_rules_and_one_task(project, daemon):
    project.write_ini(DEMO_INI.replace("rules = docs/tasks/README.md", "rules = docs/tasks/README.md, docs/roles.md"))
    project.task("2-plan", "300-a.md")
    board = project.board()
    strategy = project.strategy(board)
    [task] = strategy.tasks("planner")

    prompt = daemon.role_prompt(board.role("planner"), task, board.rules, strategy.locator(task))

    assert prompt == (
        "You play the role «планировщик» on the task board, column `2-plan`. Read `docs/tasks/README.md`, "
        "`docs/roles.md`: the common rules and the section «2. Планировщик». Your task is "
        "`docs/tasks/2-plan/300-a.md`; the board's daemon chose it, take no other task. Do your role's work on it "
        "and move it by the board's rules."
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

    monkeypatch.setattr(subprocess, "Popen", popen)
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


# «stop» sends SIGTERM beside the keeper's own: the daemon was cut short in the middle of its last words.
def test_a_second_signal_does_not_cut_the_stop_short(project, daemon, state, settings, monkeypatch, capsys):
    board = project.board()
    said = daemon.say

    def say(message):
        os.kill(os.getpid(), signal.SIGTERM)
        said(message)

    monkeypatch.setattr(daemon, "say", say)
    monkeypatch.setattr(daemon, "time", SimpleNamespace(sleep=lambda seconds: os.kill(os.getpid(), signal.SIGTERM)))
    before = signal.getsignal(signal.SIGTERM)

    assert daemon.serve(board, project.strategy(board), settings.assignments(board), 0, False) == 0

    assert "the daemon is stopped; no run is going" in capsys.readouterr().out
    assert state.load_state(project.logs).daemon_pid is None
    assert signal.getsignal(signal.SIGTERM) == before


# A state file the daemon cannot read (an older shape, say) is a clean start, not an error.
def test_a_state_file_of_another_shape_is_an_empty_state(project, state):
    project.logs.mkdir()
    (project.logs / "state.json").write_text(json.dumps({"last": {
        "folder": "4-review", "number": 300, "model": "opus", "effort": "high", "pid": 42,
        "log": "old.jsonl", "started": "2026-12-08T10:00:00",
    }}), encoding="utf-8")

    assert state.load_state(project.logs) == state.State()


# A state file of the version with one run on a board: that run is the common lane's.
def test_the_one_run_of_an_earlier_state_file_is_the_common_lane_s(project, state):
    project.logs.mkdir()
    (project.logs / "state.json").write_text(json.dumps({"run": {
        "role": "reviewer", "place": "4-review", "task": "docs/tasks/4-review/287-b.md", "label": "287",
        "fingerprint": "-", "provider": "claude", "model": "opus", "effort": "high", "pid": 42, "log": "old.jsonl",
        "started": "2026-12-08T10:00:00",
    }}), encoding="utf-8")

    [run] = state.load_state(project.logs).runs

    assert (run.label, run.lane) == ("287", "main")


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
    assert (saved.runs, saved.daemon_pid) == ([], None)
    assert not daemon.is_held(project.logs, daemon.DAEMON_LOCK)


def test_without_the_pinned_account_the_daemon_takes_no_task(project, daemon, locks, state, settings, monkeypatch):
    project.task("4-review", "287-b.md", "**Зависит от:** —")
    monkeypatch.setattr(daemon, "launch", lambda *args: pytest.fail("launched without the account"))
    board = project.board()

    assert daemon.serve(board, project.strategy(board), settings.assignments(board), interval=0, once=True) == 0

    assert state.load_state(project.logs).runs == []
    assert locks.held_lanes(board) == []


def _launches(daemon, state, *, stop_after: int | None = None, log=None):
    """A ``launch`` that records each job and returns a run already ended; *log* writes the run's log.

    The run number *stop_after* + 1 stops the daemon instead (Ctrl-C), so a looping ``serve`` ends.
    """
    taken = []

    def launch(job, lock, board, strategy):
        if stop_after is not None and len(taken) == stop_after:
            taken.append(job)
            raise KeyboardInterrupt
        taken.append(job)
        name = f"run-{len(taken)}.jsonl"
        (board.logs / name).write_text(log(job) if log else "", encoding="utf-8")
        return _ended_run(daemon, state, job, lock, strategy, log=name)

    return launch, taken


def _played(jobs):
    return [(job.task.name, job.assignment.label) for job in jobs]


# A run that ran out of the subscription window is not the task's fault: the task is not
# marked, and Claude rests until the window resets.
def test_a_run_out_of_claude_does_not_mark_the_task_and_claude_rests_until_the_reset(
    project, daemon, state, status, settings, activity, runners, monkeypatch,
):
    task_path = project.task("2-plan", "206-a.md", "**Зависит от:** —")
    resets_at = int(daemon.time.time()) + 3600
    monkeypatch.setattr(runners, "secret", lambda ref: "sk-ant-oat01-test")
    launch, taken = _launches(daemon, state, log=lambda job: rate_limit("rejected", resets_at))
    monkeypatch.setattr(daemon, "launch", launch)
    board = project.board()
    strategy = project.strategy(board)
    assignments = settings.assignments(board)
    assert daemon.serve(board, strategy, assignments, interval=0, once=True) == 0

    saved = state.load_state(project.logs)
    assert saved.limits == {"claude": activity.LimitHit(resets_at, "five_hour")}
    assert saved.stuck == {}
    lines = status.status_lines(board, strategy, assignments, project.dir / "agent.plist")
    reset = daemon.reset_time(saved.limits["claude"])
    assert f"Limits: Claude — spent until {reset}, Codex — not spent" in lines
    assert f"Next in the queue: 2-plan/206-a.md (waits for the limit reset until {reset})" in lines

    # Codex has no sign-in here: the task waits for Claude's reset.
    monkeypatch.setattr(daemon, "launch", lambda *args: pytest.fail("took a task before the reset"))
    assert daemon.serve(board, strategy, assignments, interval=0, once=True) == 0
    assert task_path.exists()


# 21 Dec 2026: the realizator went to Codex on Claude's last per cent, Codex had run out of
# its own subscription, and the task was marked as one that did not move — for 17 hours.
def test_a_run_out_of_codex_is_not_marked_and_its_task_is_taken_again_at_once_on_claude(
    project, daemon, state, status, settings, activity, runners, monkeypatch,
):
    task = project.task("3-code", "360-llm.md", "**Зависит от:** —", plan=True)
    project.logs.mkdir()
    monkeypatch.setattr(runners, "check", _ready(runners))
    probes = []
    monkeypatch.setattr(activity, "probe_claude_quota", lambda model, access: probes.append(model) or
                        activity.ClaudeQuota(0.99))
    launch, taken = _launches(daemon, state, stop_after=1,
                              log=lambda job: CODEX_LIMIT_LOG if job.assignment.provider == "codex" else "")
    monkeypatch.setattr(daemon, "launch", launch)
    board = project.board()
    strategy = project.strategy(board)
    assignments = settings.assignments(board)

    # Not once: the daemon goes on after the run, as it does under launchd.
    assert daemon.serve(board, strategy, assignments, interval=0, once=False) == 0

    assert _played(taken) == [("360-llm.md", "codex gpt-6.2-sol/high"), ("360-llm.md", "claude sonnet/high")]
    assert probes == ["sonnet"]
    saved = state.load_state(project.logs)
    assert saved.stuck == {}
    assert saved.last.provider == "codex" and saved.last.moved is False
    ended = datetime.fromtimestamp((project.logs / "run-1.jsonl").stat().st_mtime)
    expected = activity.codex_reset(CODEX_LIMIT_MESSAGE, ended)
    assert saved.limits == {"codex": activity.LimitHit(expected, None)}
    assert datetime.fromtimestamp(expected).strftime("%H:%M") == "02:55"
    assert task.exists()
    assert any(line.startswith("Limits: Claude — not spent, Codex — spent until ")
               for line in status.status_lines(board, strategy, assignments, project.dir / "agent.plist"))


def test_a_limit_with_no_reset_named_rests_the_runner_for_a_while(project, daemon, state, settings, activity, runners,
                                                                 monkeypatch):
    project.task("3-code", "300-code.md", plan=True)
    project.logs.mkdir()
    monkeypatch.setattr(runners, "check", _ready(runners))
    later = "You’ve hit your usage limit. Try again later."
    launch, taken = _launches(daemon, state, log=lambda job: event(type="turn.failed", error={"message": later}))
    monkeypatch.setattr(daemon, "launch", launch)
    board = project.board()
    before = int(daemon.time.time())

    assert daemon.serve(board, project.strategy(board), settings.assignments(board, {"realizator": "codex"}),
                        interval=0, once=True) == 0

    saved = state.load_state(project.logs)
    assert saved.stuck == {}
    assert before + daemon.UNKNOWN_RESET_SECONDS <= saved.limits["codex"].resets_at <= int(daemon.time.time()) + \
        daemon.UNKNOWN_RESET_SECONDS


# 21 Dec 2026: the network dropped; three planner runs ended on «Can't reach the API server»
# and their tasks were skipped until somebody changed their files.
def test_a_run_that_lost_its_connection_keeps_its_task_and_rests_the_runner_a_few_minutes(
    project, daemon, state, status, settings, activity, runners, monkeypatch,
):
    task = project.task("2-plan", "317-a.md", "**Зависит от:** —")
    monkeypatch.setattr(runners, "secret", lambda ref: "sk-ant-oat01-test")
    failure = event(type="result", subtype="success", is_error=True, terminal_reason="api_error",
                    api_error_status=None, result="API Error: Can't reach the API server (ENOTFOUND)")
    launch, taken = _launches(daemon, state, log=lambda job: failure)
    monkeypatch.setattr(daemon, "launch", launch)
    board = project.board()
    strategy = project.strategy(board)
    assignments = settings.assignments(board)
    before = int(daemon.time.time())

    assert daemon.serve(board, strategy, assignments, interval=0, once=True) == 0

    saved = state.load_state(project.logs)
    assert saved.stuck == {}
    rest = saved.limits["claude"]
    assert rest.window == activity.OUTAGE_WINDOW
    assert before + daemon.OUTAGE_REST_SECONDS <= rest.resets_at <= int(daemon.time.time()) + daemon.OUTAGE_REST_SECONDS
    lines = status.status_lines(board, strategy, assignments, project.dir / "agent.plist")
    assert f"Limits: Claude — no connection until {daemon.reset_time(rest)}, Codex — not spent" in lines
    assert f"Next in the queue: 2-plan/317-a.md (waits for the connection until {daemon.reset_time(rest)})" in lines
    assert task.exists()


# 23 Dec 2026: Codex ended task 392's run on «workspace routing discovery failed» before its agent did
# anything. The words were in no list, so the task was skipped as one that did not move, and twenty-eight
# tasks waited behind it for a day. Whatever a runner says when it breaks a run, the task is not to blame.
def test_a_run_its_runner_broke_keeps_its_task_which_is_taken_again_at_once_on_the_other_runner(
    project, daemon, state, status, settings, activity, runners, monkeypatch, capsys,
):
    task = project.task("3-code", "392-layers.md", "**Зависит от:** —", plan=True)
    project.logs.mkdir()
    monkeypatch.setattr(runners, "check", _ready(runners))
    monkeypatch.setattr(activity, "probe_claude_quota", lambda model, access: activity.ClaudeQuota(0.99))
    launch, taken = _launches(daemon, state, stop_after=1,
                              log=lambda job: CODEX_BREAK_LOG if job.assignment.provider == "codex" else "")
    monkeypatch.setattr(daemon, "launch", launch)
    board = project.board()
    strategy = project.strategy(board)
    assignments = settings.assignments(board)
    before = int(daemon.time.time())

    assert daemon.serve(board, strategy, assignments, interval=0, once=False) == 0

    assert _played(taken) == [("392-layers.md", "codex gpt-6.2-sol/high"), ("392-layers.md", "claude sonnet/high")]
    saved = state.load_state(project.logs)
    assert saved.stuck == {}
    rest = saved.limits["codex"]
    assert (rest.window, rest.detail) == (activity.BREAK_WINDOW, CODEX_BREAK_MESSAGE)
    assert before + daemon.OUTAGE_REST_SECONDS <= rest.resets_at <= int(daemon.time.time()) + daemon.OUTAGE_REST_SECONDS
    assert saved.runner_breaks == {"codex": 1}
    # Its agent did nothing: there is no work to go on with, and nothing was spent on the task.
    assert saved.cut == {} and saved.task_breaks == {}
    assert task.exists()
    assert f"task 392 — the Codex run broke (code 1): {CODEX_BREAK_MESSAGE}" in capsys.readouterr().out
    lines = status.status_lines(board, strategy, assignments, project.dir / "agent.plist")
    assert (f"Limits: Claude — not spent, Codex — the run broke, trying again after {daemon.reset_time(rest)} "
            f"({CODEX_BREAK_MESSAGE})") in lines


def test_a_runner_rests_longer_after_each_break_in_a_row_up_to_an_hour(daemon):
    assert [daemon.break_rest(before) for before in range(6)] == [300, 600, 1200, 2400, 3600, 3600]


def _codex_realizator_once(project, daemon, state, settings, runners, monkeypatch, log, saved=None):
    """One pass of the daemon whose realizator plays on Codex and whose run leaves *log*; the state after it."""
    project.task("3-code", "300-code.md", plan=True)
    project.logs.mkdir()
    if saved is not None:
        state.save_state(project.logs, saved)
    monkeypatch.setattr(runners, "check", _ready(runners))
    launch, taken = _launches(daemon, state, log=lambda job: log)
    monkeypatch.setattr(daemon, "launch", launch)
    board = project.board()
    assert daemon.serve(board, project.strategy(board), settings.assignments(board, {"realizator": "codex"}),
                        interval=0, once=True) == 0
    return state.load_state(project.logs)


def test_the_rest_after_a_break_counts_the_breaks_of_that_runner_in_a_row(project, daemon, state, settings, runners,
                                                                         monkeypatch):
    before = int(daemon.time.time())

    saved = _codex_realizator_once(project, daemon, state, settings, runners, monkeypatch, CODEX_BREAK_LOG,
                                   state.State(runner_breaks={"codex": 2}))

    assert saved.runner_breaks == {"codex": 3}
    assert before + 1200 <= saved.limits["codex"].resets_at <= int(daemon.time.time()) + 1200
    assert saved.stuck == {}


def test_a_run_that_ended_with_no_break_forgets_the_breaks_before_it(project, daemon, state, settings, runners,
                                                                    monkeypatch):
    ended_well = event(type="turn.completed", usage={"input_tokens": 2, "output_tokens": 1})

    saved = _codex_realizator_once(project, daemon, state, settings, runners, monkeypatch, ended_well,
                                   state.State(runner_breaks={"codex": 2}, task_breaks={"300": 2}))

    assert saved.runner_breaks == {} and saved.task_breaks == {}
    # A run that ended well and left its task as it was is the old case: no running in circles.
    assert list(saved.stuck) == ["docs/tasks/3-code/300-code.md"]


def test_a_run_that_broke_after_some_work_keeps_its_task_and_the_next_run_goes_on_with_it(
    project, daemon, state, settings, runners, monkeypatch,
):
    saved = _codex_realizator_once(project, daemon, state, settings, runners, monkeypatch, CODEX_BREAK_AFTER_WORK_LOG)

    assert saved.stuck == {}
    assert saved.task_breaks == {"300": 1}
    assert saved.cut == {"300": "codex"}


# Work costs money: a task whose runs break after some work again and again is not taken for ever.
def test_a_task_whose_runs_broke_after_some_work_three_times_in_a_row_is_skipped(
    project, daemon, state, settings, runners, monkeypatch, capsys,
):
    saved = _codex_realizator_once(project, daemon, state, settings, runners, monkeypatch, CODEX_BREAK_AFTER_WORK_LOG,
                                   state.State(task_breaks={"300": 2}))

    assert list(saved.stuck) == ["docs/tasks/3-code/300-code.md"]
    assert saved.task_breaks == {}
    assert (f"task 300 — the run broke 3 times in a row after work had begun ({CODEX_BREAK_MESSAGE}) — "
            f"skipping it until its file changes") in capsys.readouterr().out


def test_a_break_at_the_end_of_a_run_that_moved_its_task_is_no_break(project, daemon, state, settings, runners,
                                                                    monkeypatch):
    task = project.task("3-code", "300-code.md", plan=True)
    project.logs.mkdir()
    monkeypatch.setattr(runners, "check", _ready(runners))

    def launch(job, lock, board, strategy):
        (board.logs / "run.jsonl").write_text(CODEX_BREAK_LOG, encoding="utf-8")
        run = _ended_run(daemon, state, job, lock, strategy)
        task.write_text(task.read_text(encoding="utf-8") + "\nСделано.\n", encoding="utf-8")
        return run

    monkeypatch.setattr(daemon, "launch", launch)
    board = project.board()

    assert daemon.serve(board, project.strategy(board), settings.assignments(board, {"realizator": "codex"}),
                        interval=0, once=True) == 0

    saved = state.load_state(project.logs)
    assert saved.limits == {} and saved.runner_breaks == {} and saved.stuck == {}
    assert saved.last.moved is True


def test_the_state_file_keeps_what_the_runner_said_of_a_break(project, state, activity):
    project.logs.mkdir()
    hit = activity.LimitHit(1796603400, activity.BREAK_WINDOW, CODEX_BREAK_MESSAGE)
    state.save_state(project.logs, state.State(limits={"codex": hit}, runner_breaks={"codex": 1},
                                               task_breaks={"300": 1}))

    saved = state.load_state(project.logs)

    assert saved.limits == {"codex": hit}
    assert (saved.runner_breaks, saved.task_breaks) == ({"codex": 1}, {"300": 1})


def test_a_run_whose_background_work_was_stopped_says_so(
    project, daemon, state, status, settings, runners, monkeypatch, capsys,
):
    project.task("3-code", "375-queue.md", plan=True)
    monkeypatch.setattr(runners, "secret", lambda ref: "sk-ant-oat01-test")
    ended = event(type="result", subtype="success", is_error=False, terminal_reason="completed", result="Жду форк.")
    launch, taken = _launches(daemon, state, log=lambda job: f"{BACKGROUND_STOPPED}\n{ended}\n")
    monkeypatch.setattr(daemon, "launch", launch)
    board = project.board()
    strategy = project.strategy(board)
    assignments = settings.assignments(board, {"realizator": "sonnet"})
    monkeypatch.setattr(daemon.activity, "probe_claude_quota", lambda model, access: daemon.activity.ClaudeQuota(0.1))

    assert daemon.serve(board, strategy, assignments, interval=0, once=True) == 0

    assert ("task 375 — the run was cut short: the agent's background work did not finish in time"
            in capsys.readouterr().out)
    assert list(state.load_state(project.logs).stuck) == ["docs/tasks/3-code/375-queue.md"]
    lines = status.status_lines(board, strategy, assignments, project.dir / "agent.plist")
    last = next(line for line in lines if line.startswith("Last run: "))
    assert "cut short: the background work did not finish in time" in last


def test_unavailable_claude_sends_its_roles_to_their_codex_presets(project, daemon, locks, state, settings, runners,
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
            return runners.Readiness("No Claude token")
        return runners.Readiness("Codex is signed in", access)

    def completed(job, lock, given_board, given_strategy):
        assert job.task.key == "docs/tasks/4-review/299-review.md"
        assert job.assignment.label == "codex gpt-6.2-astra/high"
        assert job.access == access
        assert job.note.startswith("No Claude token — plays on codex")
        prompt = daemon.role_prompt(job.role, job.task, given_board.rules, given_strategy.locator(job.task))
        assert "You play the role «ревьюер»" in prompt and "4-review/299-review.md" in prompt
        assert daemon.is_held(given_board.logs, locks.BOARD_LOCK)
        return _ended_run(daemon, state, job, lock, given_strategy)

    monkeypatch.setattr(runners, "check", check)
    monkeypatch.setattr(daemon, "launch", completed)

    assert daemon.serve(board, strategy, chosen, interval=0, once=True) == 0
    assert checked == ["claude", "codex"]
    saved = state.load_state(project.logs)
    assert saved.last.provider == "codex"
    assert review.exists() and implementation.exists()


@pytest.mark.parametrize("window", ["five_hour", "seven_day"])
def test_a_claude_limit_moves_every_role_with_a_codex_preset_to_codex(project, daemon, state, settings, activity,
                                                                       runners, monkeypatch, window):
    project.task("3-code", "300-code.md", plan=True)
    project.task("2-plan", "301-plan.md")
    resets_at = int(daemon.time.time()) + 3600
    state.save_state(project.logs, state.State(limits={"claude": activity.LimitHit(resets_at, window)}))
    monkeypatch.setattr(runners, "check", _ready(runners))
    monkeypatch.setattr(activity, "probe_claude_quota", lambda *args: pytest.fail("probed a spent Claude"))
    launch, taken = _launches(daemon, state)
    monkeypatch.setattr(daemon, "launch", launch)
    board = project.board()

    assert daemon.serve(board, project.strategy(board), settings.assignments(board), interval=0, once=True) == 0
    assert _played(taken) == [("300-code.md", "codex gpt-6.2-sol/high")]
    assert state.load_state(project.logs).limits["claude"].resets_at == resets_at


# Both runners spent: the task waits for whichever comes back first, and goes to it.
def test_with_both_runners_spent_a_task_waits_for_the_earliest_reset(project, daemon, state, status, settings,
                                                                     activity, runners, monkeypatch):
    project.task("3-code", "300-code.md", plan=True)
    moment = int(daemon.time.time())
    claude, codex = activity.LimitHit(moment + 7200, "five_hour"), activity.LimitHit(moment + 3600, None)
    state.save_state(project.logs, state.State(limits={"claude": claude, "codex": codex}))
    monkeypatch.setattr(runners, "check", _ready(runners))
    launch, taken = _launches(daemon, state)
    monkeypatch.setattr(daemon, "launch", launch)
    board = project.board()
    strategy = project.strategy(board)
    assignments = settings.assignments(board)

    assert daemon.serve(board, strategy, assignments, interval=0, once=True) == 0
    assert taken == []
    lines = status.status_lines(board, strategy, assignments, project.dir / "agent.plist")
    assert (f"Next in the queue: 3-code/300-code.md (waits for the limit reset until {daemon.reset_time(codex)})"
            in lines)

    real_time = daemon.time.time
    monkeypatch.setattr(daemon.time, "time", lambda: real_time() + 3600 + daemon.RESUME_MARGIN_SECONDS + 1)
    assert daemon.serve(board, strategy, assignments, interval=0, once=True) == 0
    assert _played(taken) == [("300-code.md", "codex gpt-6.2-sol/high")]
    assert state.load_state(project.logs).limits == {"claude": claude}


def test_a_role_with_one_runner_waits_for_its_reset(project, daemon, state, status, settings, activity, runners,
                                                    monkeypatch):
    project.write_ini(ONE_ROLE_INI)
    project.task(".", "12-x.md")
    hit = activity.LimitHit(int(daemon.time.time()) + 600, "five_hour")
    state.save_state(project.logs, state.State(limits={"claude": hit}))
    monkeypatch.setattr(runners, "check", _ready(runners))
    monkeypatch.setattr(daemon, "launch", lambda *args: pytest.fail("took a task before the reset"))
    board = project.board()
    strategy = project.strategy(board)

    assert daemon.serve(board, strategy, settings.assignments(board), interval=0, once=True) == 0
    lines = status.status_lines(board, strategy, settings.assignments(board), project.dir / "agent.plist")
    assert f"Limits: Claude — spent until {daemon.reset_time(hit)}" in lines
    assert f"Next in the queue: tasks/12-x.md (waits for the limit reset until {daemon.reset_time(hit)})" in lines


# Codex's own session log may tell before any run that its window is spent.
def test_codex_spent_by_its_own_session_log_keeps_the_role_on_claude(project, daemon, state, settings, activity,
                                                                     runners, home, monkeypatch):
    project.task("3-code", "300-code.md", plan=True)
    week = int(daemon.time.time()) + 86400
    session = home / ".codex-demo-board" / "sessions" / "2026" / "12" / "20" / "rollout-2026-12-20T10-00-00-x.jsonl"
    session.parent.mkdir(parents=True)
    session.write_text(codex_rate_limits("2026-12-20T08:00:00.000Z", None, {
        "used_percent": 100.0, "window_minutes": 10080, "resets_at": week}) + "\n", encoding="utf-8")
    monkeypatch.setattr(runners, "check", _ready(runners))
    launch, taken = _launches(daemon, state)
    monkeypatch.setattr(daemon, "launch", launch)
    board = project.board()

    assert daemon.serve(board, project.strategy(board), settings.assignments(board, {"realizator": "codex"}),
                        interval=0, once=True) == 0

    assert _played(taken) == [("300-code.md", "claude sonnet/high")]
    assert state.load_state(project.logs).limits == {"codex": activity.LimitHit(week, "seven_day")}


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
        return subprocess.CompletedProcess(command, 0, line, "")

    monkeypatch.setattr(subprocess, "run", claude)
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


def test_a_spent_claude_selects_codex_without_another_probe(project, daemon, activity, settings, runners,
                                                            monkeypatch):
    project.task("4-review", "299-review.md")
    project.task("3-code", "300-code.md", plan=True)
    monkeypatch.setattr(runners, "check", _ready(runners, runners.Access("/bin/codex", {})))
    monkeypatch.setattr(activity, "probe_claude_quota", lambda *args: pytest.fail("unwanted quota probe"))
    board = project.board()

    job = daemon.runnable_job(board, project.strategy(board), {}, settings.assignments(board), {},
                              limits={"claude": activity.LimitHit(1796603400, "five_hour")})

    assert (job.task.name, job.assignment.label) == ("299-review.md", "codex gpt-6.2-astra/high")
    assert job.note.startswith("the Claude limit is spent until ")


# The quota switch saves Claude's last per cent, but not at the price of waiting: with its
# Codex preset unavailable the realizator plays on Claude, and Claude is not probed.
def test_with_its_codex_unavailable_the_realizator_plays_on_claude_without_a_probe(
    project, daemon, activity, settings, runners, monkeypatch,
):
    project.task("3-code", "300-code.md", plan=True)
    project.task("2-plan", "301-plan.md")
    monkeypatch.setattr(runners, "check", lambda provider, accounts, identify=False: {
        "claude": runners.Readiness("Ready", runners.Access("/bin/claude", {})),
        "codex": runners.Readiness("Codex: needs a sign-in"),
    }[provider])
    monkeypatch.setattr(activity, "probe_claude_quota", lambda *args: pytest.fail("unwanted quota probe"))
    board = project.board()

    job = daemon.runnable_job(board, project.strategy(board), {}, settings.assignments(board), {},
                              limits={"codex": activity.LimitHit(int(daemon.time.time()) + 600, None)})

    assert (job.task.name, job.assignment.label) == ("300-code.md", "claude sonnet/high")


# The boards of different projects run side by side: each its own locks, state and logs.
def test_two_projects_run_side_by_side(project, daemon, locks, state, settings, runners, tmp_path, monkeypatch):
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
    busy = [daemon.try_lock(project.logs, daemon.DAEMON_LOCK), daemon.try_lock(project.logs, locks.BOARD_LOCK)]
    try:
        board = other.board()
        assert daemon.serve(board, other.strategy(board), settings.assignments(board), interval=0, once=True) == 0
    finally:
        for fd in busy:
            daemon.os.close(fd)

    assert taken == [("other", "12-theirs.md")]
    assert state.load_state(project.logs).last is None


# The planner writes into its own task: it runs beside the reviewer and the realizator, who
# change the code and wait for each other.
def test_the_planner_runs_beside_the_roles_that_change_the_code(project, daemon, locks, state, status, settings,
                                                                runners, monkeypatch, capsys):
    project.task("4-review", "299-review.md")
    project.task("3-code", "300-code.md", plan=True)
    project.task("2-plan", "301-plan.md")
    monkeypatch.setattr(runners, "check", _ready(runners))
    started = []

    def launch(job, lock, board, strategy):
        started.append(_ended_run(daemon, state, job, lock, strategy, process=GoingProcess()))
        return started[-1]

    monkeypatch.setattr(daemon, "launch", launch)
    monkeypatch.setattr(daemon.time, "sleep", _stop)
    board = project.board()
    strategy = project.strategy(board)
    assignments = settings.assignments(board)
    try:
        assert daemon.serve(board, strategy, assignments, interval=0, once=False) == 0

        assert [(run.task.name, run.record.lane) for run in started] == [("299-review.md", "main"),
                                                                         ("301-plan.md", "plan")]
        assert "the daemon is stopped; tasks 299, 301 finish their runs" in capsys.readouterr().out
        assert [record.label for record in state.load_state(project.logs).runs] == ["299", "301"]
        assert locks.held_lanes(board) == ["main", "plan"]
        lines = status.status_lines(board, strategy, assignments, project.dir / "agent.plist")
        assert [line.split(", going for")[0] for line in lines if line.startswith("Run: ")] == [
            "Run: 4-review, task 299 (claude opus/high)", "Run: 2-plan, task 301 (claude opus/xhigh)",
        ]
        assert "Lanes: main — ревьюер, реализатор; plan — планировщик" in lines
        assert "Next in the queue: 3-code/300-code.md" in lines

        # A daemon started again finds both lanes busy and starts nothing.
        monkeypatch.setattr(daemon, "launch", lambda *args: pytest.fail("started a second run in a lane"))
        assert daemon.serve(board, strategy, assignments, interval=0, once=True) == 0
        assert len(state.load_state(project.logs).runs) == 2
    finally:
        for run in started:
            daemon.os.close(run.lock)


# A run moves its task on before it ends: the realizator has sent task 300 back to the
# planner and is still writing its question. The planner leaves the task until that run ends.
def test_a_task_a_run_is_still_busy_with_is_taken_by_no_other_lane(project, daemon, locks, state, settings, runners,
                                                                   monkeypatch):
    project.task("2-plan", "300-a.md")
    project.task("2-plan", "301-b.md")
    state.save_state(project.logs, state.State(runs=[_record(state)]))
    monkeypatch.setattr(runners, "check", _ready(runners))
    launch, taken = _launches(daemon, state)
    monkeypatch.setattr(daemon, "launch", launch)
    board = project.board()
    held = daemon.try_lock(project.logs, locks.lane_lock("main"))
    try:
        assert daemon.serve(board, project.strategy(board), settings.assignments(board), interval=0, once=True) == 0
    finally:
        daemon.os.close(held)

    assert _played(taken) == [("301-b.md", "claude opus/xhigh")]
    assert [record.label for record in state.load_state(project.logs).runs] == ["300"]


def test_a_run_an_earlier_daemon_started_ends_in_its_own_lane(project, daemon, locks, state, settings, monkeypatch):
    going = _record(state, label="300")
    ended = _record(state, role="planner", place="2-plan", task="docs/tasks/2-plan/301-b.md", label="301", lane="plan")
    state.save_state(project.logs, state.State(runs=[going, ended]))
    monkeypatch.setattr(daemon, "launch", lambda *args: pytest.fail("nothing to take"))
    board = project.board()
    held = daemon.try_lock(project.logs, locks.lane_lock("main"))
    try:
        assert daemon.serve(board, project.strategy(board), settings.assignments(board), interval=0, once=True) == 0
    finally:
        daemon.os.close(held)

    saved = state.load_state(project.logs)
    assert saved.runs == [going]
    assert (saved.last.label, saved.last.lane) == ("301", "plan") and saved.last.finished is not None


def test_a_task_that_names_its_model_runs_on_it(project, daemon, state, status, settings, runners, monkeypatch, capsys):
    project.write_ini(FABLE_INI)
    project.task("4-review", "375-queue.md", "**Модель:** ревьюер — fable (владелец, 22 декабря).")
    monkeypatch.setattr(runners, "check", _ready(runners))
    launch, taken = _launches(daemon, state)
    monkeypatch.setattr(daemon, "launch", launch)
    board = project.board()
    strategy = project.strategy(board)
    assignments = settings.assignments(board)

    lines = status.status_lines(board, strategy, assignments, project.dir / "agent.plist")
    assert daemon.serve(board, strategy, assignments, interval=0, once=True) == 0

    assert _played(taken) == [("375-queue.md", "claude claude-fable-5-2/high")]
    assert taken[0].note == "the task names its model"
    at = lines.index("Tasks with a model of their own: 1")
    assert lines[at + 1] == "  4-review/375-queue.md — ревьюер: fable (claude claude-fable-5-2/high)"


# A model a person asked for is not swapped for the standby: the task waits, the others go on.
def test_a_task_that_names_its_model_waits_for_it_while_the_others_go_on(project, daemon, state, status, settings,
                                                                          activity, runners, monkeypatch):
    project.write_ini(FABLE_INI)
    project.task("4-review", "375-queue.md", "**Модель:** ревьюер — fable.")
    project.task("4-review", "376-other.md", "**Зависит от:** —")
    spent = activity.LimitHit(int(daemon.time.time()) + 3600, "five_hour")
    state.save_state(project.logs, state.State(limits={"claude": spent}))
    monkeypatch.setattr(runners, "check", _ready(runners))
    launch, taken = _launches(daemon, state)
    monkeypatch.setattr(daemon, "launch", launch)
    board = project.board()
    strategy = project.strategy(board)
    assignments = settings.assignments(board)

    lines = status.status_lines(board, strategy, assignments, project.dir / "agent.plist")
    assert daemon.serve(board, strategy, assignments, interval=0, once=True) == 0

    assert _played(taken) == [("376-other.md", "codex gpt-6.2-astra/high")]
    assert (f"Next in the queue: 4-review/375-queue.md (waits for the limit reset until {daemon.reset_time(spent)}), "
            "4-review/376-other.md (goes to Codex)") in lines


@pytest.mark.parametrize(("seven_day", "expected", "note"), [
    (0.95, "codex", "left of Claude's weekly limit: 5 % < 10 %"),
    (0.85, "claude", None),
])
def test_the_realizator_goes_to_codex_when_little_is_left_of_the_week(
    project, daemon, settings, runners, monkeypatch, seven_day, expected, note,
):
    project.write_ini(DEMO_INI.replace("quota_below = 20\n", "quota_below = 20\nweek_below = 10\n"))
    project.task("3-code", "300-code.md", plan=True)
    monkeypatch.setattr(runners, "check", _ready(runners))
    line = json.dumps({"type": "rate_limit_event", "rate_limit_info": {"status": "allowed", "unifiedWindows": {
        "five_hour": {"utilization": 0.3}, "seven_day": {"utilization": seven_day}}}})
    monkeypatch.setattr(subprocess, "run", lambda command, **kwargs: subprocess.CompletedProcess(command, 0, line, ""))
    board = project.board()

    job = daemon.runnable_job(board, project.strategy(board), {}, settings.assignments(board), {})

    assert (job.assignment.provider, job.note) == (expected, note)


# A run that did some work and then ran out of Claude: the next run of the task, on Codex,
# goes on with what is in the working tree instead of beginning anew.
def test_the_next_run_goes_on_with_the_work_of_a_run_cut_short(project, daemon, state, settings, runners,
                                                              monkeypatch):
    project.task("2-plan", "206-a.md")
    resets_at = int(daemon.time.time()) + 3600
    monkeypatch.setattr(runners, "check", _ready(runners))
    work = event(type="assistant", message={"content": [{"type": "tool_use", "name": "Edit", "input": {}}]})
    launch, taken = _launches(daemon, state, log=lambda job: f"{work}\n{rate_limit('rejected', resets_at)}"
                              if len(taken) == 1 else "")
    monkeypatch.setattr(daemon, "launch", launch)
    board = project.board()
    strategy = project.strategy(board)
    assignments = settings.assignments(board)

    assert daemon.serve(board, strategy, assignments, interval=0, once=True) == 0
    assert state.load_state(project.logs).cut == {"206": "claude"}
    assert daemon.serve(board, strategy, assignments, interval=0, once=True) == 0

    first, second = taken
    assert (first.cut_by, second.cut_by, second.assignment.provider) == (None, "claude", "codex")
    prompt = daemon.role_prompt(second.role, second.task, board.rules, second.task.key, second.cut_by)
    assert "The last run of this task (Claude) was cut short in the middle of its work" in prompt
    assert "`git diff` of its files and go on, do not begin anew." in prompt
    # That run ended as usual: the task's next run begins as any other.
    assert state.load_state(project.logs).cut == {}


def test_a_run_cut_short_before_it_did_anything_leaves_no_note(project, daemon, state, settings, runners,
                                                              monkeypatch):
    project.task("2-plan", "206-a.md")
    monkeypatch.setattr(runners, "check", _ready(runners))
    launch, _ = _launches(daemon, state, log=lambda job: rate_limit("rejected", int(daemon.time.time()) + 3600))
    monkeypatch.setattr(daemon, "launch", launch)
    board = project.board()

    assert daemon.serve(board, project.strategy(board), settings.assignments(board), interval=0, once=True) == 0
    assert state.load_state(project.logs).cut == {}
