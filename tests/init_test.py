# SPDX-License-Identifier: MIT
# Copyright (c) 2026 alboro <alboro@users.noreply.github.com>

"""``init``: the person writes ``taskodel.ini``, Taskodel checks it and the strategy makes its board.

The person writes the settings first; ``init`` checks them and asks the strategy to make
what it keeps its tasks in. Taskodel invents no folder, role or account of its own.
"""

from __future__ import annotations

import shutil
from pathlib import Path

from tests.support import DEMO_INI, ONE_ROLE_INI

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"

PREPARES = '''\
from pathlib import Path

from taskodel.strategy import Task


class Tracker:
    def __init__(self, project_dir):
        self.project_dir = project_dir

    def tasks(self, role):
        return []

    def where(self, number):
        return None

    def has_section(self, task, title):
        return False

    def fingerprint(self, key):
        return None

    def locator(self, task):
        return task.key

    def prepare(self):
        target = Path(self.project_dir) / "tracker.json"
        if target.exists():
            return []
        target.write_text("{}", encoding="utf-8")
        return ["tracker.json"]


def make_strategy(settings, project_dir, roles):
    return Tracker(project_dir)
'''


def test_a_new_board_from_the_examples(tmp_path, home, no_accounts, settings, strategy, status, cli, runners,
                                       capsys):
    new = tmp_path / "example"
    new.mkdir()
    shutil.copy(EXAMPLES / "taskodel.ini", new / "taskodel.ini")
    board = settings.load_board(new)
    rules = new / board.rules[0]
    rules.parent.mkdir(parents=True)
    shutil.copy(EXAMPLES / "rules.md", rules)

    assert cli.main(["init", "--project", str(new)]) == 0

    out = capsys.readouterr().out.splitlines()
    folders = [board.strategy_settings[stage] for stage in board.stages]
    assert out[:-1] == [f"made: {board.strategy_settings['root']}/{folder}/.gitkeep" for folder in folders]
    assert out[-1] == "Board settings: everything is in place"
    made = strategy.load_strategy(board)
    lines = status.status_lines(board, made, settings.assignments(board), new / "agent.plist")
    assert "Next in the queue: nothing to take" in lines
    assert not any("codex" in line.lower() for line in lines)
    assert board.accounts.claude["claude"] == runners.SecretRef("keychain", "example-board-claude-token")

    reviewer = board.strategy_settings[board.queue_roles[0].key]
    (new / board.strategy_settings["root"] / reviewer / "1-first.md").write_text("# 1. Первая\n", encoding="utf-8")
    lines = status.status_lines(board, made, settings.assignments(board), new / "agent.plist")
    assert f"Next in the queue: {reviewer}/1-first.md (the runner is not available)" in lines


def test_the_folders_strategy_makes_a_folder_for_every_stage(project):
    assert project.strategy().prepare() == [
        "docs/tasks/0-backlog/.gitkeep", "docs/tasks/1-spec/.gitkeep", "docs/tasks/2-plan/.gitkeep",
        "docs/tasks/3-code/.gitkeep", "docs/tasks/4-review/.gitkeep", "docs/tasks/5-done/.gitkeep",
    ]
    assert project.strategy().prepare() == []


def test_a_role_at_the_board_root_keeps_its_tasks_in_the_root(project):
    project.write_ini(ONE_ROLE_INI)

    assert project.strategy().prepare() == [
        "docs/tasks/backlog/.gitkeep", "docs/tasks/.gitkeep", "docs/tasks/done/.gitkeep",
    ]


def test_init_keeps_what_is_there(project, cli, capsys):
    task = project.task("4-review", "287-b.md")
    keep = project.tasks / "2-plan" / ".gitkeep"
    keep.parent.mkdir()
    keep.write_text("своё", encoding="utf-8")

    assert cli.main(["init", "--project", str(project.dir)]) == 0
    assert cli.main(["init", "--project", str(project.dir)]) == 0

    second = capsys.readouterr().out.splitlines()[-2:]
    assert second == ["nothing to make", "Board settings: everything is in place"]
    assert keep.read_text(encoding="utf-8") == "своё"
    assert task.exists()


def test_init_of_broken_settings_makes_nothing(project, cli):
    project.write_ini(DEMO_INI.replace("planner = 2-plan\n", ""))

    assert cli.main(["init", "--project", str(project.dir)]) == 1
    assert not (project.tasks / "0-backlog").exists()


def test_the_projects_own_strategy_makes_what_it_needs(project, cli, capsys):
    (project.dir / "board").mkdir()
    (project.dir / "board" / "tracker.py").write_text(PREPARES, encoding="utf-8")
    project.write_ini(DEMO_INI.replace("rules = docs/tasks/README.md",
                                       "strategy = board/tracker.py\nrules = docs/tasks/README.md")
                      .split("[folders]")[0])

    assert cli.main(["init", "--project", str(project.dir)]) == 0

    assert capsys.readouterr().out.splitlines()[0] == "made: tracker.json"
    assert (project.dir / "tracker.json").exists()
    assert not (project.tasks / "0-backlog").exists()


def test_a_strategy_without_prepare_makes_nothing(project, cli, capsys):
    (project.dir / "board").mkdir()
    (project.dir / "board" / "tracker.py").write_text(PREPARES.replace("    def prepare", "    def _prepare"),
                                                      encoding="utf-8")
    project.write_ini(DEMO_INI.replace("rules = docs/tasks/README.md",
                                       "strategy = board/tracker.py\nrules = docs/tasks/README.md")
                      .split("[folders]")[0])

    assert cli.main(["init", "--project", str(project.dir)]) == 0
    assert capsys.readouterr().out.splitlines()[0] == "nothing to make"
