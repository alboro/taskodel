# SPDX-License-Identifier: MIT
# Copyright (c) 2026 alboro <alboro@users.noreply.github.com>

"""Where the tasks come from: a strategy the settings name.

The folders strategy is the default; the settings may name another one.
"""

from __future__ import annotations

import pytest

from tests.support import DEMO_INI

ONE_TASK = '''\
from taskodel.strategy import Task


class OneTask:
    """A tracker with one task for the reviewer."""

    def __init__(self, settings, project_dir, roles):
        self.settings, self.project_dir, self.roles = dict(settings), project_dir, tuple(roles)

    def tasks(self, role):
        if role != "reviewer":
            return []
        return [Task(key="T-1", label="T-1", number=None, place=self.settings["column"], name="Поменять подпись")]

    def where(self, number):
        return None

    def has_section(self, task, title):
        return False

    def fingerprint(self, key):
        return "same"

    def locator(self, task):
        return "https://tracker.example/T-1"


def make_strategy(settings, project_dir, roles):
    return OneTask(settings, project_dir, roles)
'''

#: The demo board on the project's own strategy: its own section instead of ``[folders]``.
ONE_TASK_INI = DEMO_INI.replace("rules = docs/tasks/README.md", "strategy = board/one_task.py\nrules = docs/tasks/README.md") \
    .split("[folders]")[0] + "[board/one_task.py]\ncolumn = Review\n"


def _own_strategy(project, source: str = ONE_TASK) -> None:
    (project.dir / "board").mkdir(exist_ok=True)
    (project.dir / "board" / "one_task.py").write_text(source, encoding="utf-8")
    project.write_ini(ONE_TASK_INI)


def test_the_folders_strategy_answers_every_question(project, strategy):
    assert strategy.missing_answers(project.strategy()) == []
    assert strategy.ANSWERS == ("tasks", "where", "has_section", "fingerprint", "locator")


def test_the_projects_own_strategy_gets_its_section_and_the_roles(project):
    _own_strategy(project)

    made = project.strategy()

    assert made.settings == {"column": "Review"}
    assert made.project_dir == project.dir
    assert made.roles == ("specifier", "planner", "realizator", "reviewer")


def test_the_daemon_shows_and_runs_a_task_of_the_projects_strategy(project, settings, status, daemon):
    _own_strategy(project)
    board = project.board()
    made = project.strategy(board)

    lines = status.status_lines(board, made, settings.assignments(board), project.dir / "agent.plist")
    [task] = made.tasks("reviewer")

    assert "Next in the queue: Review/Поменять подпись (the runner is not available)" in lines
    assert "`https://tracker.example/T-1`" in daemon.role_prompt(board.role("reviewer"), task, board.rules,
                                                                 made.locator(task))


def test_a_strategy_that_does_not_answer_is_named_with_what_it_lacks(project, settings):
    _own_strategy(project, ONE_TASK.replace("    def has_section", "    def _has_section")
                  .replace("    def locator", "    def _locator"))

    with pytest.raises(settings.SettingsError, match="has_section, locator"):
        project.strategy()


def test_a_strategy_file_must_make_its_strategy(project, settings):
    _own_strategy(project, ONE_TASK.replace("def make_strategy", "def build"))

    with pytest.raises(settings.SettingsError, match="make_strategy"):
        project.strategy()


def test_a_missing_strategy_file_is_named(project, settings):
    project.write_ini(ONE_TASK_INI)

    with pytest.raises(settings.SettingsError, match=r"\[board\] strategy.*board/one_task\.py"):
        project.strategy()
