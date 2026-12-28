# SPDX-License-Identifier: MIT
# Copyright (c) 2026 alboro <alboro@users.noreply.github.com>

"""An epic: tasks that name one in their headers are tested as a whole and pushed once.

While the epic has other tasks to do, a task of it passes the role's ``epic_gate`` (or no gate) and
is not pushed; the epic's last task passes ``gate`` itself, for the work of them all.
"""

from __future__ import annotations

import pytest

from tests.daemon_test import _record
from tests.gate_test import GATED_INI, _prompts, _reviewer_moves, _serve, gated  # noqa: F401  (gated: a fixture)
from tests.support import DEMO_INI

#: The gated demo board whose reviewer also has a gate for a task of an unfinished epic.
EPIC_INI = GATED_INI.replace("gate = {gate}\n", "gate = {gate}\nepic_gate = {epic_gate}\n")


def _part(project, folder: str, name: str, epic: str = "speed"):
    """A task that names its epic, in a board folder."""
    return project.headed(folder, name, f"depends_on: []\nepic: {epic}")


def _reviewed(project, daemon, state, monkeypatch, name: str = "300-a.md") -> None:
    """The reviewer's agent moves task *name* to ``5-done`` and ends."""
    monkeypatch.setattr(daemon, "launch", _reviewer_moves(project, daemon, state, name, "5-done"))


# ---------------------------------------------------------------- the header and the settings


def test_a_task_names_its_epic_in_its_header(properties):
    read = properties.parse("---\ndepends_on: [5]\nepic: fast-tests\n---\n# 12. T\n")

    assert read == properties.Properties(depends_on=(5,), epic="fast-tests")
    assert properties.render(read) == "---\ndepends_on: [5]\nepic: fast-tests\n---\n"
    assert properties.parse("---\ndepends_on: []\n---\n# 12. T\n").epic is None


@pytest.mark.parametrize("value", ["Fast", "fast tests", '"fast"', "-fast", "быстро", "[fast]"])
def test_the_name_of_an_epic_is_lowercase_latin_letters_digits_hyphens_and_underscores(properties, value):
    with pytest.raises(properties.HeaderError) as caught:
        properties.parse(f"---\ndepends_on: []\nepic: {value}\n---\n# 12. T\n")

    assert caught.value.line == 3 and "epic — the name of the epic the task is a part of" in caught.value.problem


def test_the_epic_comes_last_in_a_written_header(properties):
    given = properties.Properties(depends_on=(7,), raised=True, models=(("reviewer", "fable"),), epic="speed_2")

    assert properties.render(given) == ("---\ndepends_on: [7]\npriority: raised\nmodels: {reviewer: fable}\n"
                                        "epic: speed_2\n---\n")


def test_the_folders_strategy_tells_the_epic_of_a_task(project):
    _part(project, "4-review", "300-a.md")
    project.headed("4-review", "301-b.md")

    assert [(task.number, task.epic) for task in project.strategy().tasks("reviewer")] == [(300, "speed"), (301, None)]


def test_the_gate_of_an_epic_is_read_whole(project):
    project.write_ini(EPIC_INI.format(gate="make test", epic_gate="make test-touched ARGS=-q; echo"))

    reviewer = project.board().role("reviewer")

    assert (reviewer.gate, reviewer.epic_gate) == ("make test", "make test-touched ARGS=-q; echo")
    assert project.board().role("realizator").epic_gate is None


@pytest.mark.parametrize("ini", [
    DEMO_INI.replace("title = ревьюер\n", "title = ревьюер\nepic_gate = make test-touched\n"),
    GATED_INI.format(gate="make test").replace("gate = make test\n", "gate = make test\nepic_gate =\n"),
])
def test_the_gate_of_an_epic_is_a_command_beside_the_gate(project, settings, ini):
    project.write_ini(ini)

    with pytest.raises(settings.SettingsError, match=r"\[role\.reviewer\] epic_gate"):
        project.board()


# ---------------------------------------------------------------- the gate


def test_a_task_of_an_unfinished_epic_passes_the_epic_s_gate_and_is_not_pushed(gated, daemon, state, settings,
                                                                             monkeypatch, capsys):
    project, resumed, _ = gated
    project.write_ini(EPIC_INI.format(gate="echo the whole suite; exit 1", epic_gate="echo 3 passed"))
    _part(project, "4-review", "300-a.md")
    _part(project, "3-code", "301-b.md")
    _part(project, "0-backlog", "302-c.md")
    _part(project, "3-code", "303-d.md", epic="other")
    _reviewed(project, daemon, state, monkeypatch)

    _serve(project, daemon, settings)

    assert _prompts(resumed) == [
        "The gate of the epic «speed» is green: `echo 3 passed` passed. The epic has other tasks to do: 302, 301. "
        "Finish the task by your role's rules, but do not push `main`: the whole epic is tested and pushed once, "
        "after its last task."]
    assert (project.logs / "run.gate1.log").read_text(encoding="utf-8") == "3 passed\n"
    assert ("task 300 — the gate of the epic «speed» (left: 302, 301) `echo 3 passed`, output run.gate1.log"
            in capsys.readouterr().out)
    saved = state.load_state(project.logs)
    assert (saved.last.stage, saved.last.partial, saved.last.epic, saved.runs) == ("green", True, "speed", [])


def test_without_a_gate_of_its_own_a_task_of_an_unfinished_epic_has_no_gate(gated, daemon, state, settings,
                                                                           monkeypatch, capsys):
    project, resumed, _ = gated
    project.write_ini(GATED_INI.format(gate="exit 1"))
    _part(project, "4-review", "300-a.md")
    _part(project, "2-plan", "301-b.md")
    _reviewed(project, daemon, state, monkeypatch)

    _serve(project, daemon, settings)

    assert resumed == [] and list(project.logs.glob("*.gate*")) == []
    assert "task 300 — a part of the epic «speed»: no gate until its last task, left: 301" in capsys.readouterr().out
    saved = state.load_state(project.logs)
    assert (saved.last.stage, saved.last.moved, saved.runs) == ("agent", True, [])
    assert (project.tasks / "5-done" / "300-a.md").exists()


def test_the_last_task_of_an_epic_passes_the_whole_gate_and_its_push_takes_the_epic(gated, daemon, state, settings,
                                                                                  monkeypatch, capsys):
    project, resumed, _ = gated
    project.write_ini(EPIC_INI.format(gate="echo 12 passed", epic_gate="exit 1"))
    _part(project, "5-done", "299-z.md")
    _part(project, "4-review", "300-a.md")
    _part(project, "3-code", "303-d.md", epic="other")
    _reviewed(project, daemon, state, monkeypatch)

    _serve(project, daemon, settings)

    assert _prompts(resumed) == [
        "The test gate is green: `echo 12 passed` passed. It tested the whole epic «speed», this task is its last: "
        "the push takes the work of all its tasks. Finish the task by your role's rules: if they have you push "
        "after a green gate, push `main` now."]
    assert "task 300 — test gate of the whole epic «speed» `echo 12 passed`, output run.gate1.log" in (
        capsys.readouterr().out)
    assert state.load_state(project.logs).last.partial is False


def test_a_task_of_no_epic_passes_the_whole_gate_as_ever(gated, daemon, state, settings, monkeypatch):
    project, resumed, _ = gated
    project.write_ini(EPIC_INI.format(gate="echo 12 passed", epic_gate="exit 1"))
    project.headed("4-review", "300-a.md")
    _part(project, "3-code", "301-b.md")
    _reviewed(project, daemon, state, monkeypatch)

    _serve(project, daemon, settings)

    assert _prompts(resumed) == ["The test gate is green: `echo 12 passed` passed. Finish the task by your role's "
                                 "rules: if they have you push after a green gate, push `main` now."]


def test_a_red_gate_of_an_epic_is_fixed_and_run_again(gated, daemon, state, settings, monkeypatch):
    project, resumed, agent = gated
    project.write_ini(EPIC_INI.format(gate="exit 1", epic_gate="test -f fixed || { echo FAILED test_sum; exit 1; }"))
    _part(project, "4-review", "300-a.md")
    _part(project, "3-code", "301-b.md")
    _reviewed(project, daemon, state, monkeypatch)
    agent.act = lambda prompt: (project.dir / "fixed").write_text("", encoding="utf-8")

    _serve(project, daemon, settings)

    fix, green = _prompts(resumed)
    assert fix.startswith("The gate of the epic «speed» after your work is red: `test -f fixed || ")
    assert "FAILED test_sum" in fix and "Do not fix a test of another task: write that it fails. Try 1 of 2." in fix
    assert green.startswith("The gate of the epic «speed» is green") and "do not push `main`" in green
    assert [log for _, log in resumed] == ["run.fix1.jsonl", "run.green.jsonl"]


def test_what_the_whole_gate_of_an_epic_finds_in_any_of_its_tasks_is_the_last_run_s_to_fix(project, gate, state):
    record = _record(state, role="reviewer", place="4-review", gate="make test", epic="speed", epic_gate="make quick")

    told = gate.fix_prompt(record, 1, "FAILED test_other")

    assert told.startswith("The test gate of the whole epic «speed» after your work is red: `make test` ended with "
                           "code 1.")
    assert ("It tested the work of every task of the epic: fix what fails in any of them. Do not fix a test of a "
            "task outside the epic: write that it fails. Try 1 of 2.") in told
    back = gate.back_prompt(project.board(), project.board().role("reviewer"),
                            state.RunRecord(**{**record.__dict__, "partial": True}), 1, 0)
    assert back.startswith("The test gate is still red after 2 fixes: `make quick` ended with code 1")


# The epic's other task was done while the epic's gate ran (another lane, a person): this task is the last
# now, and the whole gate is its own.
def test_a_task_that_became_the_last_of_its_epic_passes_the_whole_gate_too(gated, daemon, state, settings,
                                                                          monkeypatch, capsys):
    project, resumed, _ = gated
    done_meanwhile = "mv docs/tasks/3-code/301-b.md docs/tasks/5-done/301-b.md"
    project.write_ini(EPIC_INI.format(gate="echo the whole suite", epic_gate=done_meanwhile))
    _part(project, "4-review", "300-a.md")
    _part(project, "3-code", "301-b.md")
    _reviewed(project, daemon, state, monkeypatch)

    _serve(project, daemon, settings)

    [told] = _prompts(resumed)
    assert told.startswith("The test gate is green: `echo the whole suite` passed. It tested the whole epic «speed»")
    assert "task 300 — the gate of the epic «speed» is green, and the epic has no other task left" in (
        capsys.readouterr().out)
    assert (project.logs / "run.gate1.log").read_text(encoding="utf-8") == "the whole suite\n"


def test_a_task_in_the_backlog_holds_its_epic_open(project, gate, state):
    _part(project, "0-backlog", "302-c.md")
    _part(project, "5-done", "299-z.md")
    _part(project, "5-done", "300-a.md")
    board = project.board()
    record = _record(state, role="reviewer", place="4-review", number=300, label="300", epic="speed")

    assert gate.epic_left(board, project.strategy(board), record) == ("302",)
    assert gate.epic_left(board, project.strategy(board), _record(state, label="300")) == ()


# ---------------------------------------------------------------- what the agent and the owner are told


def test_the_agent_of_a_gated_role_is_told_of_the_epic_when_its_run_begins(project, daemon):
    project.write_ini(GATED_INI.format(gate="make test"))
    _part(project, "4-review", "300-a.md")
    _part(project, "2-plan", "301-b.md")
    board = project.board()
    strategy = project.strategy(board)
    [reviewed], [planned] = strategy.tasks("reviewer"), strategy.tasks("planner")

    told = daemon.role_prompt(board.role("reviewer"), reviewed, board.rules, strategy.locator(reviewed))

    assert told.endswith(
        "and move it by the board's rules. The task is a part of the epic «speed»: while the epic has other tasks "
        "to do, its work is not pushed and the whole test gate does not run; the epic's last task passes it for "
        "them all.")
    assert "epic" not in daemon.role_prompt(board.role("planner"), planned, board.rules, strategy.locator(planned))


def test_status_names_the_epics_not_finished_and_the_gate_of_an_epic(project, daemon, locks, state, status,
                                                                    settings):
    project.write_ini(EPIC_INI.format(gate="make test", epic_gate="make quick"))
    _part(project, "5-done", "299-z.md")
    _part(project, "5-done", "300-a.md")
    _part(project, "3-code", "301-b.md")
    _part(project, "3-code", "304-e.md")
    _part(project, "0-backlog", "302-c.md")
    _part(project, "5-done", "305-f.md", epic="finished")
    record = _record(state, role="reviewer", place="4-review", task="docs/tasks/4-review/300-a.md", number=300,
                     stage="gate", step_log="run.gate1.log", gate="make test", epic="speed", epic_gate="make quick",
                     partial=True)
    state.save_state(project.logs, state.State(runs=[record]))
    board = project.board()
    held = daemon.try_lock(project.logs, locks.lane_lock("main"))
    try:
        lines = status.status_lines(board, project.strategy(board), settings.assignments(board),
                                    project.dir / "agent.plist")
    finally:
        daemon.os.close(held)

    assert "  gate: `make quick`, try 1 of 3, the epic «speed» has other tasks to do: its own gate, no push" in lines
    at = lines.index("Epics not finished: 1")
    assert lines[at + 1] == "  speed — 2 of 5 tasks done; left — 0-backlog: 302; 3-code: 301, 304"


def test_status_says_nothing_of_epics_on_a_board_without_them(project, status, settings):
    project.headed("4-review", "300-a.md")
    board = project.board()

    lines = status.status_lines(board, project.strategy(board), settings.assignments(board),
                                project.dir / "agent.plist")

    assert not any(line.startswith("Epics") for line in lines)
