# SPDX-License-Identifier: MIT
# Copyright (c) 2026 alboro <alboro@users.noreply.github.com>

"""The gate's own lane: while the tests of one task run, the lane of its role goes on with the next one.

The daemon's loop, its locks and its state are real; the agents and the gates are processes the test ends itself.
"""

from __future__ import annotations

import os
import subprocess
from types import SimpleNamespace

import pytest

from tests.daemon_test import _ready
from tests.gate_test import GATED_INI

LANE_INI = GATED_INI.replace("gate = {gate}\n", "gate = make check\ngate_lane = gate\n")


class Process:
    """An agent or a gate: it goes on until the test ends it."""

    pid = 7

    def __init__(self, name: str) -> None:
        self.name, self.returncode = name, None

    def poll(self):
        return self.returncode

    def wait(self):
        assert self.returncode is not None, f"{self.name} goes on"
        return self.returncode


class Going:
    """The demo board with a daemon that looks at it when the test says so."""

    def __init__(self, project, daemon, gate, state, settings, monkeypatch) -> None:
        self.project, self.daemon, self.state, self.settings = project, daemon, state, settings
        #: Everything started, in its order: «reviewer 300», «gate 300», «fix 300».
        self.started: list[str] = []
        self.processes: dict[str, Process] = {}
        self.prompts: dict[str, str] = {}
        self.locks: dict[str, int] = {}
        self.commits = iter(f"{number:040x}" for number in range(1, 100))
        self.once = False

        def launch(job, lock, board, strategy):
            process = self._process(f"{job.role.key} {job.task.label}")
            self.locks[process.name] = lock
            return daemon.Run(job.role, job.task, process, lock, state.RunRecord(
                role=job.role.key, place=job.task.place, task=job.task.key, label=job.task.label,
                fingerprint=strategy.fingerprint(job.task.key), provider=job.assignment.provider,
                model=job.assignment.model, effort=job.assignment.effort, pid=7, log=f"run-{job.task.label}.jsonl",
                started=state.now(), lane=job.role.lane, number=job.task.number, session="session-1",
                gate=job.role.gate, epic=job.task.epic, epic_gate=job.role.epic_gate, gate_lane=job.role.gate_lane,
            ))

        def start_agent(command, log, board, access, lock):
            _, label, stage, _ = log.name.replace("-", ".").split(".")
            name = f"{stage.rstrip('0123456789')} {label}"
            self.prompts[name] = command[command.index("-p") + 1]
            return self._process(name)

        monkeypatch.setattr(daemon, "launch", launch)
        monkeypatch.setattr(gate, "start_agent", start_agent)
        monkeypatch.setattr(gate, "start", lambda board, record, lock: self._process(f"gate {record.label}"))
        monkeypatch.setattr(gate, "result", lambda logs, record: (self._code(record.label), "FAILED test_sum"))
        monkeypatch.setattr(gate, "last_commit", lambda project_dir: next(self.commits))
        monkeypatch.setattr(gate, "keep_awake", lambda pid: None)
        project.logs.mkdir(exist_ok=True)

    def _process(self, name: str) -> Process:
        self.started.append(name)
        self.processes[name] = Process(name)
        return self.processes[name]

    def _code(self, label: str) -> int:
        return self.processes[f"gate {label}"].returncode

    def end(self, name: str, code: int = 0, *, to: str | None = None) -> None:
        """End the process *name*; its agent has moved its task into the folder *to* first."""
        if to:
            label = name.split()[1]
            [path] = self.project.tasks.glob(f"*/{label}-*.md")
            (self.project.tasks / to).mkdir(exist_ok=True)
            path.rename(self.project.tasks / to / path.name)
        self.processes[name].returncode = code

    def serve(self, *steps) -> list[list[str]]:
        """Run a daemon; after each of its looks the next of *steps* happens. What each look started."""
        board = self.project.board()
        coming, seen = iter(steps), []

        def sleep(seconds):
            seen.append(self.started[sum(map(len, seen)) + self.before:])
            step = next(coming, None)
            if step is None:
                raise KeyboardInterrupt
            step()

        self.before = len(self.started)
        kept, self.daemon.time = self.daemon.time, SimpleNamespace(sleep=sleep)
        try:
            assert self.daemon.serve(board, self.project.strategy(board), self.settings.assignments(board), 0,
                                     self.once) == 0
        finally:
            self.daemon.time = kept
        return seen

    @property
    def saved(self):
        return self.state.load_state(self.project.logs)


@pytest.fixture
def going(project, daemon, gate, state, settings, runners, monkeypatch):
    monkeypatch.setattr(runners, "check", _ready(runners))
    project.write_ini(LANE_INI)
    return Going(project, daemon, gate, state, settings, monkeypatch)


def _nothing():
    pass


def test_the_next_task_goes_on_while_the_gate_runs(going, project):
    project.task("4-review", "300-a.md")
    project.task("3-code", "301-b.md", plan=True)

    seen = going.serve(
        lambda: going.end("reviewer 300", to="5-done"),
        lambda: going.end("gate 300"),
        lambda: going.end("green 300"),
        _nothing,
    )

    # The implementer begins at the very look the gate does, and is not disturbed by the push.
    assert seen == [["reviewer 300"], ["gate 300", "realizator 301"], ["green 300"], [], []]
    assert [record.label for record in going.saved.runs] == ["301"]
    assert (going.saved.last.label, going.saved.last.stage) == ("300", "green")
    assert going.prompts["green 300"] == (
        f"The test gate is green: `make check` passed on the commit `{1:040x}`. Finish the task by your role's rules: "
        f"if they have you push after a green gate, push that commit to `main` now, and not those above it; a push "
        f"that is rejected is left as it is: say so and end. Another agent is at work in the same working tree: "
        f"change no file, leave the index and the local branch as they are, no pull and no rebase."
    )


# A fix changes the code, and so does the run in the lane: it waits for its end, and goes before any new task.
def test_a_red_gate_waits_for_the_lane_and_goes_before_a_new_task(going, project, capsys):
    project.task("4-review", "300-a.md")
    project.task("3-code", "301-b.md", plan=True)
    project.task("3-code", "302-c.md", plan=True)

    seen = going.serve(
        lambda: going.end("reviewer 300", to="5-done"),
        lambda: going.end("gate 300", 1),
        _nothing,
        lambda: going.end("realizator 301", to="4-review"),
        lambda: going.end("fix 300"),
        lambda: going.end("gate 300"),
        _nothing,
    )

    # The reviewer leaves 301 alone until 300 is through: its commit would lie above the one under test.
    assert seen == [["reviewer 300"], ["gate 300", "realizator 301"], [], [], ["fix 300"],
                    ["gate 300", "realizator 302"], ["green 300"], []]
    assert "Look at `git log` and `git status` first." in going.prompts["fix 300"]
    assert f"(the gate tested `{1:040x}`)" in going.prompts["fix 300"]
    assert f"`{2:040x}`" in going.prompts["green 300"]  # the commit with the fix, not the first one
    assert capsys.readouterr().out.count("the gate is red (code 1), waits for the lane main to go on") == 1


def test_a_gate_that_stays_red_sends_the_task_back_in_the_lane_of_the_role(going, project):
    project.task("4-review", "300-a.md")

    seen = going.serve(
        lambda: going.end("reviewer 300", to="5-done"),
        lambda: going.end("gate 300", 1), lambda: going.end("fix 300"),
        lambda: going.end("gate 300", 1), lambda: going.end("fix 300"),
        lambda: going.end("gate 300", 1),
        lambda: going.end("back 300", to="3-code"),
    )

    assert seen == [["reviewer 300"], ["gate 300"], ["fix 300"], ["gate 300"], ["fix 300"], ["gate 300"],
                    ["back 300"], []]
    assert "Look at `git log` and `git status` first." in going.prompts["back 300"]
    assert going.saved.returns == {"300": 1} and going.saved.runs == []


# What it would commit meanwhile would lie above the commit under test, which then could not be amended.
def test_a_role_takes_no_other_task_until_its_gate_is_free(going, project, status, settings):
    for number in (300, 301):
        project.task("4-review", f"{number}-a.md")
    shown = []

    def look():
        board = project.board()
        shown.extend(status.status_lines(board, project.strategy(board), settings.assignments(board),
                                         project.dir / "agent.plist"))

    seen = going.serve(
        lambda: going.end("reviewer 300", to="5-done"),
        look,
        lambda: going.end("gate 300"),
        lambda: going.end("green 300"),
        _nothing,
    )

    assert seen == [["reviewer 300"], ["gate 300"], [], ["green 300"], ["reviewer 301"], []]
    assert "Next in the queue: 4-review/301-a.md (waits for the test gate of 300)" in shown


#: Two roles of different lanes that share a gate: the planner's work passes it too.
SHARED_INI = LANE_INI.replace("lane = plan\n", "lane = plan\ngate = make check\ngate_lane = gate\n")


def test_roles_that_share_a_gate_pass_it_one_by_one(going, project, capsys):
    project.write_ini(SHARED_INI)
    project.task("4-review", "300-a.md")
    project.task("2-plan", "301-b.md")

    seen = going.serve(
        lambda: going.end("reviewer 300", to="5-done"),
        lambda: going.end("planner 301", to="1-spec") or going.end("gate 300", 1),
        lambda: going.end("fix 300"),
        lambda: going.end("gate 300"),
        lambda: going.end("green 300"),
        _nothing,
    )

    # 301 went back, so it has no gate. The gate of 300 is its own again after the fix.
    assert seen == [["reviewer 300", "planner 301"], ["gate 300"], ["fix 300"], ["gate 300"], ["green 300"], [], []]
    assert "waits for the test gate" not in capsys.readouterr().out


def test_a_run_that_comes_to_a_busy_gate_waits_for_its_turn(going, project, capsys):
    project.write_ini(SHARED_INI)
    project.task("4-review", "300-a.md")
    project.task("2-plan", "301-b.md")

    seen = going.serve(
        lambda: going.end("reviewer 300", to="5-done"),
        lambda: going.end("planner 301", to="3-code"),
        lambda: going.end("gate 300", 1),
        lambda: going.end("fix 300"),       # 300 goes back to its gate before 301 gets it
        lambda: going.end("gate 300"),
        lambda: going.end("green 300"),
        _nothing,
    )

    assert seen == [["reviewer 300", "planner 301"], ["gate 300"], [], ["fix 300"], ["gate 300"], ["green 300"],
                    ["gate 301"], []]
    assert capsys.readouterr().out.count("waits for the test gate: it is busy with another task") == 1


# «Done» means it has passed: a red gate may still send the task back.
def test_a_task_that_depends_on_one_at_the_gate_waits_for_it(going, project, status, settings):
    project.task("4-review", "300-a.md")
    project.task("3-code", "301-b.md", "**Зависит от:** 300", plan=True)
    project.task("2-plan", "303-d.md", "**Зависит от:** 300")
    shown = []

    def look():
        board = project.board()
        shown.extend(status.status_lines(board, project.strategy(board), settings.assignments(board),
                                         project.dir / "agent.plist"))

    seen = going.serve(
        lambda: going.end("reviewer 300", to="5-done"),
        look,
        lambda: going.end("gate 300"),
        lambda: going.end("green 300"),
        _nothing,
    )

    # The planner needs 300 only as far as the implementer: a gate cannot take it further back.
    assert seen == [["reviewer 300", "planner 303"], ["gate 300"], [], ["green 300"], ["realizator 301"], []]
    assert "Next in the queue: 3-code/301-b.md (waits for the test gate of 300)" in shown
    assert "Lanes: main — ревьюер, реализатор; plan — планировщик; gate — the test gate of ревьюер" in shown
    assert "  gate: `make check` on the commit 00000000, try 1 of 3" in shown


def test_status_names_the_runs_that_wait(going, project, status, settings):
    project.write_ini(SHARED_INI)
    project.task("4-review", "300-a.md")
    project.task("2-plan", "301-a.md")
    project.task("3-code", "302-b.md", plan=True)
    shown = []

    def look():
        board = project.board()
        shown.append([line for line in status.status_lines(board, project.strategy(board), settings.assignments(board),
                                                           project.dir / "agent.plist") if line.startswith("Run: ")])

    going.serve(
        lambda: going.end("reviewer 300", to="5-done"),
        lambda: going.end("planner 301", to="3-code"),
        look,
        lambda: going.end("gate 300", 1),
        look,
    )

    assert [line.split(", going")[0] for line in shown[0]] == [
        "Run: 3-code, task 302 (claude sonnet/high)",
        "Run: 4-review, task 300 (claude opus/high), test gate",
        "Run: 2-plan, task 301 (claude opus/xhigh), waiting for the test gate",
    ]
    assert [line.split(", going")[0] for line in shown[1]] == [
        "Run: 3-code, task 302 (claude sonnet/high)",
        "Run: 4-review, task 300 (claude opus/high), the test gate is red, waiting for the lane of its role",
        "Run: 2-plan, task 301 (claude opus/xhigh), waiting for the test gate",
    ]


def test_a_daemon_started_again_goes_on_with_the_runs_that_wait(going, project, capsys):
    project.write_ini(SHARED_INI)
    project.task("4-review", "300-a.md")
    project.task("2-plan", "301-a.md")
    project.task("3-code", "302-b.md", plan=True)
    going.serve(
        lambda: going.end("reviewer 300", to="5-done"),
        lambda: going.end("planner 301", to="3-code"),
        lambda: going.end("gate 300", 1),
        _nothing,
    )
    assert [(record.label, record.stage) for record in going.saved.runs] == [
        ("300", "lane_queue"), ("301", "gate_queue"), ("302", "agent")]
    assert "task 302 finishes its run; at the gate until start: 300, 301" in capsys.readouterr().out

    # The implementer has ended meanwhile, and its lock with it: the fix goes first.
    os.close(going.locks["realizator 302"])
    seen = going.serve(lambda: going.end("fix 300"), lambda: going.end("gate 300"), lambda: going.end("green 300"),
                       _nothing)

    assert seen[0] == ["fix 300"]
    assert [name for look in seen[1:] for name in look if not name.startswith("realizator")] == [
        "gate 300", "green 300", "gate 301"]


def test_a_task_taken_away_while_its_run_waits_has_no_gate(going, project):
    project.write_ini(SHARED_INI)
    project.task("4-review", "300-a.md")
    project.task("2-plan", "301-a.md")

    seen = going.serve(
        lambda: going.end("reviewer 300", to="5-done"),
        lambda: going.end("planner 301", to="3-code"),
        lambda: (project.tasks / "3-code" / "301-a.md").rename(project.tasks / "0-backlog" / "301-a.md"),
        lambda: going.end("gate 300"),
        lambda: going.end("green 300"),
        _nothing,
    )

    assert seen == [["reviewer 300", "planner 301"], ["gate 300"], [], [], ["green 300"], [], []]
    assert going.saved.runs == []


@pytest.fixture(autouse=True)
def backlog(project):
    (project.tasks / "0-backlog").mkdir(parents=True)


def test_a_task_of_an_unfinished_epic_with_no_gate_does_not_wait_for_one(going, project):
    for number in (301, 302):
        project.headed("4-review", f"{number}-e.md", "depends_on: []\nepic: fast")

    seen = going.serve(lambda: going.end("reviewer 301", to="5-done"), lambda: going.end("reviewer 302", to="5-done"),
                       _nothing)

    # 301 is a part of the epic, and the role has no gate for a part; 302 is its last task and has the whole one.
    assert seen == [["reviewer 301"], ["reviewer 302"], ["gate 302"], []]


def test_once_takes_one_task_through_its_gate(gate, going, project, monkeypatch):
    project.task("4-review", "300-a.md")
    project.task("3-code", "301-b.md", plan=True)
    going.once = True
    made = going._process

    def ended(name):
        process = made(name)
        going.end(name, to="5-done" if name.startswith("reviewer") else None,
                  code=1 if going.started == ["reviewer 300", "gate 300"] else 0)
        return process

    monkeypatch.setattr(going, "_process", ended)

    going.serve()

    assert going.started == ["reviewer 300", "gate 300", "fix 300", "gate 300", "green 300"]
    assert going.saved.runs == [] and going.saved.last.stage == "green"


# ---------------------------------------------------------------- the settings and the commit


@pytest.mark.parametrize(("old", "new", "said"), [
    ("gate_lane = gate", "gate_lane = main", r"\[role.reviewer\] gate_lane — needs a lane no role is in: main"),
    ("gate_lane = gate", "gate_lane = plan", r"\[role.reviewer\] gate_lane — needs a lane no role is in: plan"),
    ("gate_lane = gate", "gate_lane = The Gate", r"\[role.reviewer\] gate_lane — the lane of the gate"),
    ("gate = make check\n", "", r"\[role.reviewer\] gate_lane — the lane of the gate, only together with gate"),
])
def test_the_lane_of_a_gate_is_its_own(project, settings, old, new, said):
    project.write_ini(LANE_INI.replace(old, new, 1))

    with pytest.raises(settings.SettingsError, match=said):
        project.board()


def test_a_board_knows_the_lanes_of_its_gates(project):
    assert project.board().gate_lanes == ()

    project.write_ini(LANE_INI)

    assert (project.board().lanes, project.board().gate_lanes) == (("main", "plan"), ("gate",))


def test_the_gate_learns_the_commit_it_tests(project, gate, state, daemon):
    project.write_ini(GATED_INI.format(gate="echo on $TASKODEL_COMMIT"))
    assert gate.last_commit(project.dir) is None
    for words in (["init", "-q"], ["-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q",
                                   "--allow-empty", "-m", "a"]):
        subprocess.run(["git", *words], cwd=project.dir, check=True)
    commit = gate.last_commit(project.dir)
    project.logs.mkdir()
    record = state.RunRecord(role="reviewer", place="4-review", task="t", label="300", fingerprint="", pid=1,
                             provider="claude", model="opus", effort="high", log="run.jsonl", started=state.now(),
                             gate=project.board().role("reviewer").gate, commit=commit)

    gate.start(project.board(), record, daemon.try_lock(project.logs)).wait()

    assert gate.result(project.logs, record) == (0, f"on {commit}")
