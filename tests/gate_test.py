# SPDX-License-Identifier: MIT
# Copyright (c) 2026 alboro <alboro@users.noreply.github.com>

"""The test gate: the project's tests run once, after the role's agent has moved its task on.

Green — the same agent session finishes the task; red — the same session fixes it, twice at
most; still red — the task goes back to the role before on the board. The gate is a real
shell command here; the agents are not: a resumed session is a fake process.
"""

from __future__ import annotations

import pytest

from tests.support import DEMO_INI, EndedProcess, event, rate_limit
from tests.daemon_test import _ended_run, _ready, _record

#: The demo board whose reviewer's work passes a gate: ``{gate}`` is its command.
GATED_INI = DEMO_INI.replace("[role.reviewer]\ntitle = ревьюер\n", "[role.reviewer]\ntitle = ревьюер\ngate = {gate}\n")


@pytest.fixture
def gated(project, gate, runners, monkeypatch):
    """The demo project with a gated reviewer; the agents' sessions are recorded, not run."""
    monkeypatch.setattr(runners, "check", _ready(runners))
    monkeypatch.setattr(gate, "keep_awake", lambda pid: None)
    resumed = []

    def start_agent(command, log, board, access, lock):
        resumed.append((command, log.name))
        log.write_text("", encoding="utf-8")
        act = getattr(start_agent, "act", None)
        if act:
            act(command[command.index("-p") + 1] if "-p" in command else command[-1])
        return EndedProcess()

    monkeypatch.setattr(gate, "start_agent", start_agent)
    return project, resumed, start_agent


def _reviewer_moves(project, daemon, state, name: str, to: str):
    """A ``launch`` whose reviewer moves task *name* from ``4-review`` to *to* and ends."""

    def launch(job, lock, board, strategy):
        run = _ended_run(daemon, state, job, lock, strategy)
        target = project.tasks / to / name
        target.parent.mkdir(parents=True, exist_ok=True)
        if to != "4-review":
            (project.tasks / "4-review" / name).rename(target)
        (board.logs / "run.jsonl").write_text(event(type="assistant", message={"content": []}), encoding="utf-8")
        return run

    return launch


def _serve(project, daemon, settings):
    board = project.board()
    strategy = project.strategy(board)
    assert daemon.serve(board, strategy, settings.assignments(board), interval=0, once=True) == 0
    return board, strategy


def _prompts(resumed):
    return [command[command.index("-p") + 1] for command, _ in resumed]


def test_a_green_gate_is_told_to_the_same_session_which_finishes_the_task(gated, daemon, state, settings, monkeypatch):
    project, resumed, _ = gated
    project.write_ini(GATED_INI.format(gate="echo 12 passed"))
    project.task("4-review", "300-a.md")
    monkeypatch.setattr(daemon, "launch", _reviewer_moves(project, daemon, state, "300-a.md", "5-done"))

    _serve(project, daemon, settings)

    assert len(resumed) == 1
    command, log = resumed[0]
    assert command[command.index("--resume") + 1] == "session-1"
    assert _prompts(resumed) == ["The test gate is green: `echo 12 passed` passed. Finish the task by your role's "
                                 "rules: if they have you push after a green gate, push `main` now."]
    assert log == "run.green.jsonl"
    assert (project.logs / "run.gate1.log").read_text(encoding="utf-8") == "12 passed\n"
    saved = state.load_state(project.logs)
    assert (saved.last.stage, saved.last.moved, saved.runs, saved.returns) == ("green", True, [], {})
    assert (project.tasks / "5-done" / "300-a.md").exists()


def test_a_red_gate_is_fixed_by_the_same_session_and_the_gate_runs_again(gated, daemon, state, settings,
                                                                          monkeypatch):
    project, resumed, agent = gated
    project.write_ini(GATED_INI.format(gate="test -f fixed || { echo FAILED test_sum; exit 1; }"))
    project.task("4-review", "300-a.md")
    monkeypatch.setattr(daemon, "launch", _reviewer_moves(project, daemon, state, "300-a.md", "5-done"))
    agent.act = lambda prompt: (project.dir / "fixed").write_text("", encoding="utf-8")

    _serve(project, daemon, settings)

    fix, green = _prompts(resumed)
    assert fix.startswith("The test gate after your work is red: `test -f fixed || ")
    assert "ended with code 1" in fix and "FAILED test_sum" in fix and "Try 1 of 2." in fix
    assert "run.gate1.log" in fix
    assert green.startswith("The test gate is green")
    assert [log for _, log in resumed] == ["run.fix1.jsonl", "run.green.jsonl"]
    assert state.load_state(project.logs).last.fixes == 1


# The gate stays red: the task goes back to the role before the reviewer on the board, the
# realizator. The agent is asked to send it; when it does not, the daemon moves it itself.
def test_a_gate_still_red_after_two_fixes_sends_the_task_to_the_role_before(gated, daemon, state, settings,
                                                                           monkeypatch, capsys):
    project, resumed, _ = gated
    project.write_ini(GATED_INI.format(gate="echo FAILED test_sum; exit 1"))
    project.task("4-review", "300-a.md")
    monkeypatch.setattr(daemon, "launch", _reviewer_moves(project, daemon, state, "300-a.md", "5-done"))

    _serve(project, daemon, settings)

    first, second, back = _prompts(resumed)
    assert "Try 1 of 2." in first and "Try 2 of 2." in second
    assert back.startswith("The test gate is still red after 2 fixes: `echo FAILED test_sum; exit 1` "
                           "ended with code 1, the whole output is `run.gate3.log`")
    assert back.endswith("and send it back to the role «реализатор» by the board's rules.")
    assert (project.tasks / "3-code" / "300-a.md").exists()
    assert not (project.tasks / "5-done" / "300-a.md").exists()
    assert ("task 300 — the gate is red, the agent did not send the task back; "
            "the daemon moved it back to the role «реализатор»") in capsys.readouterr().out
    saved = state.load_state(project.logs)
    assert (saved.last.stage, saved.returns) == ("back", {"300": 1})
    assert [path.name for path in sorted(project.logs.glob("run.gate*.log"))] == [
        "run.gate1.log", "run.gate2.log", "run.gate3.log"]


# A ping-pong between the roles may well end in better code: the gate does not stop it, it
# tells the agent how many times the task has come back.
def test_the_agent_who_sends_a_task_back_hears_how_many_times_it_has_come_back(gated, daemon, gate, state, settings,
                                                                              monkeypatch):
    project, resumed, agent = gated
    project.write_ini(GATED_INI.format(gate="exit 3"))
    project.task("4-review", "300-a.md")
    state.save_state(project.logs, state.State(returns={"300": 1}))
    monkeypatch.setattr(gate, "FIX_TRIES", 0)
    monkeypatch.setattr(daemon, "launch", _reviewer_moves(project, daemon, state, "300-a.md", "5-done"))

    def send_back(prompt):
        (project.tasks / "3-code").mkdir(exist_ok=True)
        (project.tasks / "5-done" / "300-a.md").rename(project.tasks / "3-code" / "300-a.md")

    agent.act = send_back
    _serve(project, daemon, settings)

    assert _prompts(resumed)[0].endswith("This is the 2nd time the gate sends this task back.")
    assert state.load_state(project.logs).returns == {"300": 2}
    assert (project.tasks / "3-code" / "300-a.md").exists()


@pytest.mark.parametrize(("time", "said"), [
    (2, "2nd"), (3, "3rd"), (4, "4th"), (11, "11th"), (12, "12th"), (13, "13th"), (21, "21st"), (22, "22nd"),
    (103, "103rd"), (111, "111th"),
])
def test_the_agent_hears_which_time_the_task_comes_back(project, gate, state, time, said):
    board = project.board()
    record = _record(state, role="reviewer", place="4-review", gate="make test")

    told = gate.back_prompt(board, board.role("reviewer"), record, 1, time - 1)

    assert told.endswith(f"by the board's rules. This is the {said} time the gate sends this task back.")
    assert gate.back_prompt(board, board.role("reviewer"), record, 1, 0).endswith("by the board's rules.")


@pytest.mark.parametrize("to", ["4-review", "3-code", "0-backlog"])
def test_no_gate_when_the_task_did_not_go_on(gated, daemon, state, settings, monkeypatch, to):
    project, resumed, _ = gated
    project.write_ini(GATED_INI.format(gate="exit 1"))
    project.task("4-review", "300-a.md")
    monkeypatch.setattr(daemon, "launch", _reviewer_moves(project, daemon, state, "300-a.md", to))

    _serve(project, daemon, settings)

    assert resumed == []
    assert list(project.logs.glob("*.gate*")) == []
    assert state.load_state(project.logs).last.stage == "agent"


def test_a_role_without_a_gate_ends_with_its_agent(gated, daemon, state, settings, monkeypatch):
    project, resumed, _ = gated
    project.task("4-review", "300-a.md")
    monkeypatch.setattr(daemon, "launch", _reviewer_moves(project, daemon, state, "300-a.md", "5-done"))

    _serve(project, daemon, settings)

    assert resumed == []
    assert state.load_state(project.logs).last.stage == "agent"


# The session cannot go on (here: Codex, and its log names no session): the task is left to a
# fresh run of the reviewer, back in the reviewer's place.
def test_a_session_that_cannot_go_on_leaves_the_task_to_its_role(gated, daemon, state, settings, monkeypatch,
                                                                 capsys):
    project, resumed, _ = gated
    project.write_ini(GATED_INI.format(gate="true"))
    project.task("4-review", "300-a.md")
    moves = _reviewer_moves(project, daemon, state, "300-a.md", "5-done")

    def launch(job, lock, board, strategy):
        run = moves(job, lock, board, strategy)
        run.record = state.RunRecord(**{**run.record.__dict__, "provider": "codex", "session": None})
        return run

    monkeypatch.setattr(daemon, "launch", launch)
    _serve(project, daemon, settings)

    assert resumed == []
    assert (project.tasks / "4-review" / "300-a.md").exists()
    assert ("the session cannot go on (do not know which session to go on with); "
            "the daemon moved it back to the role «ревьюер»") in capsys.readouterr().out


def test_codex_goes_on_with_the_session_its_log_names(gated, daemon, gate, state, settings, monkeypatch):
    project, resumed, _ = gated
    project.write_ini(GATED_INI.format(gate="true"))
    project.task("4-review", "300-a.md")
    moves = _reviewer_moves(project, daemon, state, "300-a.md", "5-done")

    def launch(job, lock, board, strategy):
        run = moves(job, lock, board, strategy)
        (board.logs / "run.jsonl").write_text(event(type="thread.started", thread_id="thread-7") + "\n",
                                               encoding="utf-8")
        run.record = state.RunRecord(**{**run.record.__dict__, "provider": "codex", "model": "gpt-6.2-astra",
                                        "session": None})
        return run

    monkeypatch.setattr(daemon, "launch", launch)
    _serve(project, daemon, settings)

    command, _ = resumed[0]
    assert command[command.index("resume"):] == [
        "resume", "thread-7",
        "The test gate is green: `true` passed. Finish the task by your role's rules: if they have you push after "
        "a green gate, push `main` now."]
    assert command[command.index("--model") + 1] == "gpt-6.2-astra"


# A fix that ends on Claude's limit: the task goes back to the reviewer's place, and Claude rests.
def test_a_fix_cut_short_by_a_limit_leaves_the_task_to_a_fresh_run(gated, daemon, state, settings, activity,
                                                                   monkeypatch):
    project, resumed, agent = gated
    project.write_ini(GATED_INI.format(gate="exit 1"))
    project.task("4-review", "300-a.md")
    resets_at = int(daemon.time.time()) + 3600
    monkeypatch.setattr(daemon, "launch", _reviewer_moves(project, daemon, state, "300-a.md", "5-done"))
    agent.act = lambda prompt: (project.logs / "run.fix1.jsonl").write_text(rate_limit("rejected", resets_at),
                                                                           encoding="utf-8")

    _serve(project, daemon, settings)

    assert [log for _, log in resumed] == ["run.fix1.jsonl"]
    assert (project.tasks / "4-review" / "300-a.md").exists()
    saved = state.load_state(project.logs)
    assert saved.limits == {"claude": activity.LimitHit(resets_at, "five_hour")}
    assert saved.runs == []


# The daemon was restarted while the gate ran: the next one reads the gate's exit code and goes on.
def test_a_gate_that_ended_while_no_daemon_watched_is_gone_on_with(gated, daemon, state, settings):
    project, resumed, _ = gated
    project.write_ini(GATED_INI.format(gate="true"))
    project.task("5-done", "300-a.md")
    record = _record(state, role="reviewer", place="4-review", task="docs/tasks/4-review/300-a.md", number=300,
                     session="session-9", stage="gate", step_log="run.gate1.log", gate="true")
    project.logs.mkdir(parents=True, exist_ok=True)
    (project.logs / "run.gate1.log").write_text("ok\n", encoding="utf-8")
    (project.logs / "run.gate1.code").write_text("0\n", encoding="utf-8")
    state.save_state(project.logs, state.State(runs=[record]))

    _serve(project, daemon, settings)

    command, log = resumed[0]
    assert (command[command.index("--resume") + 1], log) == ("session-9", "run.green.jsonl")
    assert state.load_state(project.logs).last.stage == "green"


def test_status_tells_the_gate_a_run_is_at(project, daemon, locks, state, status, settings):
    project.write_ini(GATED_INI.format(gate="make test"))
    record = _record(state, role="reviewer", place="4-review", task="docs/tasks/4-review/300-a.md", number=300,
                     stage="gate", step_log="run.gate2.log", fixes=1, gate="make test")
    state.save_state(project.logs, state.State(runs=[record], returns={"301": 2}))
    board = project.board()
    held = daemon.try_lock(project.logs, locks.lane_lock("main"))
    try:
        lines = status.status_lines(board, project.strategy(board), settings.assignments(board),
                                    project.dir / "agent.plist")
    finally:
        daemon.os.close(held)

    assert any(line.startswith("Run: 4-review, task 300 (claude sonnet/high), test gate, going for ")
               and line.endswith("log run.gate2.log") for line in lines)
    assert "  gate: `make test`, try 2 of 3" in lines
    assert "Sent back by the test gate: 301 (2 times)" in lines


def test_folders_put_a_task_into_another_place(project):
    project.task("5-done/epic", "300-a.md")
    strategy = project.strategy()

    strategy.move(300, "realizator")

    assert strategy.where(300) == "realizator"
    assert (project.tasks / "3-code" / "300-a.md").exists()


# The gate was switched on while a run went on under the old rules: that run is not checked.
def test_a_run_begun_before_its_role_had_a_gate_ends_with_its_agent(gated, daemon, state, settings):
    project, resumed, _ = gated
    project.write_ini(GATED_INI.format(gate="true"))
    project.task("5-done", "300-a.md")
    record = _record(state, role="reviewer", place="4-review", task="docs/tasks/4-review/300-a.md", number=300)
    state.save_state(project.logs, state.State(runs=[record]))

    _serve(project, daemon, settings)

    assert resumed == [] and list(project.logs.glob("*.gate*")) == []
    assert state.load_state(project.logs).runs == []


# The agent who sends the task back may well choose another place (the planner, with a
# question to the plan): the daemon leaves the task where the agent has put it.
def test_the_daemon_leaves_a_task_where_the_agent_has_sent_it(gated, daemon, gate, state, settings, monkeypatch):
    project, resumed, agent = gated
    project.write_ini(GATED_INI.format(gate="exit 1"))
    project.task("4-review", "300-a.md")
    monkeypatch.setattr(gate, "FIX_TRIES", 0)
    monkeypatch.setattr(daemon, "launch", _reviewer_moves(project, daemon, state, "300-a.md", "5-done"))

    def ask_the_plan(prompt):
        (project.tasks / "2-plan").mkdir(exist_ok=True)
        (project.tasks / "5-done" / "300-a.md").rename(project.tasks / "2-plan" / "300-a.md")

    agent.act = ask_the_plan
    _serve(project, daemon, settings)

    assert (project.tasks / "2-plan" / "300-a.md").exists()
    assert not (project.tasks / "3-code" / "300-a.md").exists()
    assert state.load_state(project.logs).returns == {"300": 1}


# The fix found that the fault is not the task's (its own `main` is red, say): the agent has
# put the task back into its own place to wait for the owner, and the gate does not run again.
def test_no_gate_again_after_a_fix_that_sent_the_task_back(gated, daemon, state, settings, monkeypatch):
    project, resumed, agent = gated
    project.write_ini(GATED_INI.format(gate="exit 1"))
    project.task("4-review", "300-a.md")
    monkeypatch.setattr(daemon, "launch", _reviewer_moves(project, daemon, state, "300-a.md", "5-done"))

    def wait_for_the_owner(prompt):
        (project.tasks / "5-done" / "300-a.md").rename(project.tasks / "4-review" / "300-a.md")

    agent.act = wait_for_the_owner
    _serve(project, daemon, settings)

    assert [log for _, log in resumed] == ["run.fix1.jsonl"]
    assert [path.name for path in project.logs.glob("run.gate*.log")] == ["run.gate1.log"]
    saved = state.load_state(project.logs)
    assert (saved.last.stage, saved.runs, saved.returns) == ("fix", [], {})
    assert (project.tasks / "4-review" / "300-a.md").exists()
