# SPDX-License-Identifier: MIT
# Copyright (c) 2026 alboro <alboro@users.noreply.github.com>

"""A strategy that is a program, in any language: Taskodel runs it and reads the JSON it prints."""

from __future__ import annotations

import importlib
import json
import os
import shutil
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.support import DEMO_INI

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
NAME = "board/tracker"

#: The demo board on a program: its own section instead of ``[folders]``.
INI = DEMO_INI.replace("rules = docs/tasks/README.md", f"strategy = {NAME}\nrules = docs/tasks/README.md") \
    .split("[folders]")[0] + f"[{NAME}]\nfile = board.json\n"

#: A tracker in sh: the board is a file; each word it is run with is written down.
TRACKER = """\
#!/bin/sh
echo "$@" >> asked.txt
case "$1" in
  tasks) cat "$STRATEGY_FILE" ;;
  move) sed "s/\\"place\\": \\"[a-z]*\\"/\\"place\\": \\"$3\\"/" "$STRATEGY_FILE" > new.json && mv new.json "$STRATEGY_FILE" ;;
  *) exit 64 ;;
esac
"""


def _write(project, source: str = TRACKER, tasks: object = (), ini: str = INI) -> None:
    path = project.dir / NAME
    path.parent.mkdir(exist_ok=True)
    path.write_text(source, encoding="utf-8")
    path.chmod(0o755)
    project.write_ini(ini)
    _tell(project, tasks)


def _tell(project, tasks: object) -> None:
    (project.dir / "board.json").write_text(json.dumps({"tasks": list(tasks)}), encoding="utf-8")


def _asked(project) -> list[str]:
    path = project.dir / "asked.txt"
    return path.read_text(encoding="utf-8").splitlines() if path.exists() else []


FULL = {
    "key": "T-12", "place": "reviewer", "number": 12, "label": "T-12", "name": "Поменять подпись",
    "column": "Review", "locator": "https://tracker.example/T-12", "sections": ["Технический план (черновик)"],
    "fingerprint": 1796603400, "depends_on": [7, 9], "waits_for_owner": "ответ\nна вопрос", "priority": "raised",
    "models": {"reviewer": "opus"}, "epic": "fast-tests", "fault": "нет описания",
}


# ---------------------------------------------------------------- what it answers


def test_a_task_is_told_with_everything_the_daemon_asks(project, strategy):
    _write(project, tasks=[FULL])
    made = project.strategy()

    [task] = made.tasks("reviewer")

    assert strategy.missing_answers(made) == []
    assert task == strategy.Task(
        key="T-12", label="T-12", number=12, place="Review", name="Поменять подпись", owner_wait="ответ на вопрос",
        raised=True, depends_on=(7, 9), models=(("reviewer", "opus"),), epic="fast-tests", fault="нет описания",
    )
    assert made.where(12) == "reviewer" and made.where(13) is None
    assert made.locator(task) == "https://tracker.example/T-12"
    assert made.has_section(task, "Технический план") and not made.has_section(task, "Техничес")


def test_a_key_and_a_place_are_enough(project, strategy):
    _write(project, tasks=[{"key": "T-1", "place": "planner", "epic": None}, {"key": "x", "place": "planner", "number": 5}])
    made = project.strategy()

    first, second = made.tasks("planner")

    assert first == strategy.Task(key="T-1", label="T-1", number=None, place="planner", name="T-1")
    assert (second.label, second.name, made.locator(second)) == ("5", "5", "x")


def test_the_programs_order_is_kept_and_the_raised_ones_go_first(project):
    _write(project, tasks=[{"key": key, "place": "planner", "priority": priority}
                           for key, priority in (("b", None), ("a", "low"), ("d", "raised"), ("c", "raised"))])

    assert [task.key for task in project.strategy().tasks("planner")] == ["d", "c", "b", "a"]


def test_it_hears_the_settings_of_its_section_and_the_roles(project):
    source = ('#!/bin/sh\nprintf \'{"tasks": [{"key": "%s|%s|%s", "place": "done"}]}\' '
              '"$STRATEGY_FILE" "$TASKODEL_ROLES" "$(pwd -P)"\n')
    _write(project, source)

    assert project.strategy().tasks("done")[0].key == \
        f"board.json|specifier planner realizator reviewer|{project.dir.resolve()}"


def test_one_look_is_one_request(project, strategy):
    _write(project, tasks=[FULL])
    made = project.strategy()
    assert _asked(project) == []  # ``stop`` or ``pin`` need no tracker

    [task] = made.tasks("reviewer")
    made.where(12), made.fingerprint("T-12"), made.has_section(task, "x"), made.tasks("planner")
    assert _asked(project) == ["tasks"]

    strategy.refresh(made)
    assert _asked(project) == ["tasks", "tasks"]


@pytest.mark.parametrize("change", [{"place": "done"}, {"fingerprint": 2}, {"priority": "low"}, {"depends_on": []}])
def test_any_change_of_a_task_is_seen_at_the_next_look(project, strategy, change):
    _write(project, tasks=[FULL])
    made = project.strategy()
    before = made.fingerprint("T-12")
    strategy.refresh(made)
    assert made.fingerprint("T-12") == before

    _tell(project, [{**FULL, **change}])
    strategy.refresh(made)

    assert made.fingerprint("T-12") not in (before, None)
    assert made.fingerprint("T-13") is None


# ---------------------------------------------------------------- a slip in the answer

STAGES = ("backlog", "specifier", "planner", "realizator", "reviewer", "done")


@pytest.mark.parametrize(("tasks", "said"), [
    ([{"place": "planner"}], r"tasks\[0\]\.key — the field is required"),
    ([{"key": "a"}], r"tasks\[0\]\.place — the field is required"),
    ([{"key": "a", "place": "review"}], r'tasks\[0\]\.place — needs a role key, backlog or done, not "review"'),
    ([{"key": "a", "place": "done"}, {"key": "b", "place": "done", "depend_on": []}],
     r"tasks\[1\]\.depend_on — unknown field"),
    ([{"key": "a", "place": "done", "number": "12"}], r'tasks\[0\]\.number — needs a whole number, not "12"'),
    ([{"key": "a", "place": "done", "number": True}], r"tasks\[0\]\.number"),
    ([{"key": "a", "place": "done", "priority": "high"}], r"tasks\[0\]\.priority — needs raised or low"),
    ([{"key": "a", "place": "done", "depends_on": ["7"]}], r"tasks\[0\]\.depends_on"),
    ([{"key": "a", "place": "done", "waits_for_owner": " "}], r"tasks\[0\]\.waits_for_owner"),
    ([{"key": "a", "place": "done", "models": ["opus"]}], r"tasks\[0\]\.models"),
    ([{"key": "a", "place": "done", "epic": "Быстрые"}], r"tasks\[0\]\.epic"),
    ([{"key": "a", "place": "done"}, {"key": "a", "place": "planner"}], "two tasks have the key a"),
    ([{"key": "a", "place": "done", "number": 1}, {"key": "b", "place": "done", "number": 1}],
     "two tasks have the number 1"),
    (["a"], r"tasks\[0\] — needs an object"),
])
def test_a_slip_is_named_and_not_guessed_at(program, tasks, said):
    with pytest.raises(ValueError, match=f"^{said}"):
        program.entries(json.dumps({"tasks": tasks}).encode(), STAGES)


@pytest.mark.parametrize("printed", ["", "done", "[]", '{"tasks": {}}', '{"tasks": [], "next": 2}'])
def test_an_answer_of_another_shape_is_an_error(program, printed):
    with pytest.raises(ValueError, match="^the answer "):
        program.entries(printed.encode(), STAGES)


def test_a_wrong_answer_is_told_with_the_program_it_came_from(project, strategy):
    _write(project, tasks=[{"key": "a", "place": "review"}])

    with pytest.raises(strategy.StrategyError, match=rf"^{NAME} tasks: tasks\[0\]\.place — needs a role key"):
        project.strategy().tasks("planner")


# ---------------------------------------------------------------- a program that fails


def test_a_failed_program_is_told_with_its_code_and_its_last_words(project, strategy):
    _write(project, "#!/bin/sh\necho trying >&2\necho 'curl: (6) Could not resolve host' >&2\nexit 6\n")

    with pytest.raises(strategy.StrategyError) as error:
        project.strategy().tasks("planner")

    assert str(error.value) == f"{NAME} tasks: exit code 6: curl: (6) Could not resolve host"


def test_a_program_that_hangs_is_ended_with_what_it_started(project, strategy, program, monkeypatch):
    # The pipe is held by ``sleep``, a child of the shell: ending the shell alone would leave the daemon waiting.
    _write(project, "#!/bin/sh\nsleep 30 & echo $! > child\nsleep 30 | cat\n")
    monkeypatch.setattr(program, "TIMEOUT", 0.5)
    began = time.monotonic()

    with pytest.raises(strategy.StrategyError, match="no answer in 0.5 seconds"):
        project.strategy().tasks("planner")

    assert time.monotonic() - began < 10
    child = int((project.dir / "child").read_text())
    for _ in range(50):  # init (or launchd) buries it a moment later
        try:
            os.kill(child, 0)
        except ProcessLookupError:
            break
        time.sleep(0.1)
    else:
        # A container with no init leaves a dead child unburied: dead it is all the same.
        assert Path(f"/proc/{child}/stat").read_text().split()[2] == "Z"


def test_a_file_the_system_cannot_run_is_told(project, strategy):
    _write(project, "\x00\x01 no interpreter line")

    with pytest.raises(strategy.StrategyError, match=f"^{NAME} tasks: "):
        project.strategy().tasks("planner")


@pytest.mark.parametrize(("spoil", "said"), [
    (lambda path: path.unlink(), rf"\[board\] strategy — no file {NAME}: needs folders, "),
    (lambda path: path.chmod(0o644), rf"is not executable: chmod \+x {NAME}"),
])
def test_a_program_that_cannot_be_run_is_an_error_of_the_settings(project, settings, spoil, said):
    _write(project)
    spoil(project.dir / NAME)

    with pytest.raises(settings.SettingsError, match=said):
        project.strategy()


def test_a_setting_that_is_no_name_of_a_variable_is_refused(project, settings):
    _write(project, ini=INI + "base-url = x\n")

    with pytest.raises(settings.SettingsError, match=rf"\[{NAME}\] base-url"):
        project.strategy()


@pytest.mark.parametrize("name", ["", "board", "role.planner"])
def test_a_strategy_cannot_be_named_like_a_section_of_the_settings(project, settings, name):
    project.write_ini(DEMO_INI.replace("rules = ", f"strategy = {name}\nrules = ", 1))

    with pytest.raises(settings.SettingsError, match=r"\[board\] strategy — needs folders, "):
        project.board()


# ---------------------------------------------------------------- move and prepare


def test_the_program_moves_a_task(project):
    _write(project, tasks=[FULL])
    made = project.strategy()
    assert made.where(12) == "reviewer"

    made.move(12, "planner")

    assert _asked(project) == ["tasks", "move 12 planner", "tasks"]
    assert made.where(12) == "planner"


def test_a_moved_task_that_is_not_seen_again_is_left_alone_until_the_next_look(project, strategy):
    _write(project, TRACKER.replace("tasks) ", "tasks) [ ! -e moved ] || exit 1; ").replace("move) ", "move) touch moved; "),
           tasks=[FULL, {"key": "b", "place": "planner"}])
    made = project.strategy()
    before = made.fingerprint("T-12")

    made.move(12, "planner")

    assert made.tasks("reviewer") == [] and [task.key for task in made.tasks("planner")] == ["b"]
    assert made.fingerprint("T-12") != before


def test_a_program_may_not_know_how_to_move_or_prepare(project, strategy):
    _write(project, TRACKER.replace("move) ", "carry) "))
    made = project.strategy()

    assert made.prepare() == []
    with pytest.raises(strategy.StrategyError, match="does not know the word move"):
        made.move(12, "planner")


def test_a_program_makes_what_it_needs(project, strategy, cli, capsys):
    _write(project, TRACKER.replace("*)", "prepare) echo '{\"made\": [\"tracker.db\"]}' ;;\n  *)"))
    assert cli.main(["init", "--project", str(project.dir)]) == 0
    assert capsys.readouterr().out.splitlines() == ["made: tracker.db", "Board settings: everything is in place"]

    _write(project, TRACKER.replace("*)", "prepare) echo tracker.db ;;\n  *)"))
    with pytest.raises(strategy.StrategyError, match='prepare: the answer needs the key "made"'):
        project.strategy().prepare()


# ---------------------------------------------------------------- the commands and the daemon


def test_status_and_check_of_a_board_in_a_tracker(project, cli, capsys):
    _write(project, tasks=[{**FULL, "waits_for_owner": None, "fault": None, "depends_on": []}])

    assert cli.main(["check", "--project", str(project.dir)]) == 0
    assert cli.main(["status", "--project", str(project.dir)]) == 0

    assert "Next in the queue: Review/Поменять подпись (the runner is not available)" in capsys.readouterr().out
    assert _asked(project) == ["tasks", "tasks"]


def test_a_tracker_that_does_not_answer_is_named_by_the_commands(project, cli, capsys):
    _write(project, "#!/bin/sh\necho 'no network' >&2\nexit 1\n")

    assert cli.main(["check", "--project", str(project.dir)]) == 1
    assert f"the board cannot be read: {NAME} tasks: exit code 1: no network" in capsys.readouterr().out
    assert cli.main(["status", "--project", str(project.dir)]) == 1
    assert capsys.readouterr().err == f"Board: {NAME} tasks: exit code 1: no network\n"


#: A tracker that answers only while the file ``network`` is there, and an agent that moves its task.
ON_AND_OFF = TRACKER.replace('tasks) cat', 'tasks) [ -e network ] || { echo "no network" >&2; exit 1; }; cat')
AGENT = """\
#!/bin/sh
echo "$2" >> prompts.txt
[ ! -e moves ] || board/tracker move 12 done
"""


@pytest.fixture
def agent(project, runners, monkeypatch):
    """A stand-in for Claude Code: a real process, so a real end of a run."""
    path = project.dir / "agent"
    path.write_text(AGENT, encoding="utf-8")
    path.chmod(0o755)
    access = runners.Access(str(path), {**os.environ, "STRATEGY_FILE": "board.json"})
    monkeypatch.setattr(runners, "check", lambda provider, accounts, **kwargs: runners.Readiness("ready", access))
    monkeypatch.setattr(importlib.import_module("taskodel.run"), "keep_awake", lambda pid: None)
    return path


def _serve(project, daemon, settings, looks, *, once=False):
    """Serve the board; before its look number N the daemon sleeps, and *looks*[N] happens meanwhile."""
    board = project.board()
    coming = iter(looks)

    def sleep(seconds):
        happens = next(coming, None)
        if happens is None:
            raise KeyboardInterrupt
        happens()

    # Only the daemon's own clock: ``Popen.wait`` sleeps too.
    daemon.time, kept = SimpleNamespace(sleep=sleep), daemon.time
    try:
        return daemon.serve(board, project.strategy(board), settings.assignments(board), 0, once)
    finally:
        daemon.time = kept


ONE = {"key": "T-12", "place": "reviewer", "number": 12, "locator": "https://tracker.example/T-12"}


def test_a_run_of_a_task_in_a_tracker_from_its_start_to_its_end(project, daemon, state, settings, agent):
    _write(project, tasks=[ONE])
    (project.dir / "moves").touch()

    assert _serve(project, daemon, settings, [], once=True) == 0

    last = state.load_state(project.logs).last
    assert (last.label, last.moved, last.exit_code) == ("12", True, 0)
    assert "Your task is `https://tracker.example/T-12`" in (project.dir / "prompts.txt").read_text(encoding="utf-8")


def test_a_task_that_did_not_move_is_skipped_by_what_the_tracker_says(project, daemon, state, settings, agent):
    _write(project, tasks=[ONE])

    assert _serve(project, daemon, settings, [], once=True) == 0
    assert list(state.load_state(project.logs).stuck) == ["T-12"]
    assert _serve(project, daemon, settings, [], once=True) == 0
    assert (project.dir / "prompts.txt").read_text(encoding="utf-8").count("T-12") == 1

    _tell(project, [{**ONE, "fingerprint": "an answer of the owner"}])
    assert _serve(project, daemon, settings, [], once=True) == 0
    assert (project.dir / "prompts.txt").read_text(encoding="utf-8").count("T-12") == 2


# A run is judged by the board read after its end; with the tracker away it waits, and is not lost.
def test_with_the_tracker_away_no_task_is_taken_and_a_run_is_not_judged(
    project, daemon, state, settings, agent, monkeypatch, capsys,
):
    _write(project, ON_AND_OFF, tasks=[ONE])
    network = project.dir / "network"
    (project.dir / "moves").touch()
    agent.write_text(AGENT.replace("[ ! -e moves ] ||", "rm network;"), encoding="utf-8")
    seen, started, launch = [], [], daemon.launch
    monkeypatch.setattr(daemon, "launch", lambda *given: started.append(launch(*given)) or started[-1])

    def the_run_ends():
        assert started[0].process.wait(timeout=10) == 0

    def look():
        seen.append([record.label for record in state.load_state(project.logs).runs])

    _serve(project, daemon, settings, [
        look, network.touch,        # away from the start: nothing is taken; then it answers, the run starts
        the_run_ends, look, look,   # it moves its task and takes the network with it: twice the board is not read
        network.touch, look,        # and the run is judged once it is
    ])

    out = capsys.readouterr().out
    assert seen == [[], ["12"], ["12"], []]
    assert out.count("the board cannot be read, no task is taken until it can: board/tracker tasks: exit code 1: "
                     "no network") == 2  # once for each time it went away
    assert out.count("the board is read again") == 2
    last = state.load_state(project.logs).last
    assert (last.label, last.moved, last.exit_code) == ("12", True, 0)


# ---------------------------------------------------------------- the examples


@pytest.mark.skipif(shutil.which("node") is None, reason="no node here")
def test_the_example_for_node(project, cli, strategy, capsys):
    _write(project, (EXAMPLES / "strategy.js").read_text(encoding="utf-8"))
    (project.dir / "board.json").unlink()

    assert cli.main(["init", "--project", str(project.dir)]) == 0
    assert capsys.readouterr().out.splitlines()[0] == "made: board.json"

    _tell(project, [FULL])
    made = project.strategy()
    made.move(12, "done")
    assert made.where(12) == "done"
    with pytest.raises(strategy.StrategyError, match="move: exit code 1: no task 13"):
        made.move(13, "done")


#: What GitHub answers: an issue in a role's place, a closed one, one with no place, and a pull request.
ISSUES = [
    {"number": 9, "title": "Готово", "state": "closed", "body": None, "labels": [{"name": "board"}]},
    {"number": 12, "title": "Подпись", "state": "open", "body": "Зачем\r\nDepends on: #7, #9\r\n## Технический план\r\nx",
     "labels": [{"name": "board"}, {"name": "reviewer"}, {"name": "raised"}, {"name": "bug"}]},
    {"number": 7, "title": "Потом", "state": "open", "body": "",
     "labels": [{"name": "board"}, {"name": "waits for owner"}]},
    {"number": 13, "title": "PR", "state": "open", "body": "", "labels": [{"name": "board"}], "pull_request": {}},
]


@pytest.mark.skipif(shutil.which("jq") is None, reason="no jq here")
def test_the_example_in_sh(project, strategy, monkeypatch, tmp_path):
    issues = [{**issue, "html_url": f"https://github.example/{issue['number']}", "updated_at": "2026-12-29T10:00:00Z"}
              for issue in ISSUES]
    (tmp_path / "issues.json").write_text(json.dumps(issues), encoding="utf-8")
    (tmp_path / "issue.json").write_text(json.dumps(issues[1]), encoding="utf-8")
    curl = tmp_path / "bin" / "curl"
    curl.parent.mkdir()
    curl.write_text(f'#!/bin/sh\nfor last; do :; done\necho "$*" >> {tmp_path}/curl.txt\n'
                    f'case "$last" in *\\?*) cat {tmp_path}/issues.json ;; *) cat {tmp_path}/issue.json ;; esac\n',
                    encoding="utf-8")
    curl.chmod(0o755)
    monkeypatch.setenv("PATH", f"{curl.parent}:{os.environ['PATH']}")
    _write(project, (EXAMPLES / "strategy.sh").read_text(encoding="utf-8"),
           ini=INI.replace("file = board.json", "repo = me/demo\nheader = /secret/header"))
    made = project.strategy()

    [task] = made.tasks("reviewer")
    assert (task.key, task.number, task.name, task.raised, task.depends_on) == ("#12", 12, "#12 Подпись", True, (7, 9))
    assert made.has_section(task, "Технический план")
    assert made.locator(task) == "https://github.example/12"
    assert made.where(9) == "done" and made.where(7) == "backlog" and made.where(13) is None
    assert made.tasks("backlog")[0].owner_wait == "an answer in the issue"

    made.move(12, "planner")
    [change] = [line for line in (tmp_path / "curl.txt").read_text(encoding="utf-8").split("-H @/secret/header")
                if "PATCH" in line]
    sent = json.loads(change[change.index("{"):change.rindex("}") + 1])
    assert sent == {"state": "open", "labels": ["board", "bug", "raised", "planner"]} or \
        (sent["state"], sorted(sent["labels"])) == ("open", ["board", "bug", "planner", "raised"])
    assert made.prepare() == []


def test_the_example_programs_can_be_run():
    for name in ("strategy.sh", "strategy.js"):
        assert os.access(EXAMPLES / name, os.X_OK), name
