# SPDX-License-Identifier: MIT
# Copyright (c) 2026 alboro <alboro@users.noreply.github.com>

"""The folders strategy: a folder per role, the task's lines in its file."""

from __future__ import annotations

import pytest

from tests.support import DEMO_INI, ONE_ROLE_INI


def test_a_roles_tasks_are_the_task_files_of_its_folder(project):
    project.task("2-plan", "300-later.md", "**Зависит от:** —")
    project.task("2-plan", "41-earlier.md", "**Зависит от:** —")
    (project.tasks / "2-plan" / "7-notes.patch").write_text("x", encoding="utf-8")
    (project.tasks / "2-plan" / ".gitkeep").write_text("", encoding="utf-8")

    tasks = project.strategy().tasks("planner")

    assert [task.label for task in tasks] == ["41", "300"]
    first = tasks[0]
    assert (first.key, first.number, first.place, first.name) == (
        "docs/tasks/2-plan/41-earlier.md", 41, "2-plan", "41-earlier.md",
    )


# A person may put a raw task straight into a role's folder: it goes first.
def test_a_raw_task_first_then_raised_ones_then_by_number(project):
    project.task("4-review", "287-b.md", "**Зависит от:** —")
    project.task("4-review", "290-c.md", "**Зависит от:** —\n\n**Приоритет:** вне порядка — слова владельца.")
    (project.tasks / "4-review" / "label.md").write_text("Поменять подпись.\n", encoding="utf-8")
    (project.tasks / "4-review" / "README.md").write_text("не задача", encoding="utf-8")

    tasks = project.strategy().tasks("reviewer")

    assert [(task.label, task.number, task.raised) for task in tasks] == [
        ("label", None, False), ("290", 290, True), ("287", 287, False),
    ]


def test_the_lines_of_a_task_are_read_from_its_header(project):
    project.task("3-code", "297-b.md", "**Зависит от:** 249, 257 (контракты).\n\n"
                 "**Ждёт владельца:** этап 4 —\nразрешение на запись.")
    path = project.tasks / "3-code" / "297-b.md"
    path.write_text(path.read_text(encoding="utf-8") + "\n**Ждёт владельца:** не в шапке.\n", encoding="utf-8")

    [task] = project.strategy().tasks("realizator")

    assert task.depends_on == (249, 257)
    assert task.owner_wait == "этап 4 — разрешение на запись."
    assert task.raised is False


@pytest.mark.parametrize(("line", "numbers"), [
    ("**Зависит от:** 249, 257 (их контракты переписываются 26 ноября 2026 года).", (249, 257)),
    ("**Зависит от:** 246, 247, 248, 249.", (246, 247, 248, 249)),
    ("**Зависит от:** —", ()),
    ("**Зависит от:** нет. Рядом: [284](../0-backlog/284-x.md)", ()),
])
def test_dependencies_are_the_numbers_before_any_explanation(folders, line, numbers):
    assert folders.depends_on(f"# 1. T\n\n{line}\n") == numbers


def test_where_a_task_lies_is_a_stage_of_the_board(project):
    project.task("0-backlog", "150-a.md")
    project.task("1-spec", "151-b.md")
    project.task("3-code", "152-c.md")
    project.task("5-done", "153-d.md")
    project.task("5-done", "epic-stress/154-e.md")
    project.task("epic-ideas", "155-f.md")
    strategy = project.strategy()

    assert [strategy.where(n) for n in (150, 151, 152, 153, 154, 155, 156)] == [
        "backlog", "specifier", "realizator", "done", "done", None, None,
    ]


def test_a_section_is_a_heading_of_the_task(project):
    project.task("3-code", "300-a.md", plan=True)
    without = project.task("3-code", "301-b.md")
    without.write_text(without.read_text(encoding="utf-8") + "\n## Технический планировщик\n", encoding="utf-8")
    strategy = project.strategy()
    tasks = {task.number: task for task in strategy.tasks("realizator")}

    assert strategy.has_section(tasks[300], "Технический план") is True
    assert strategy.has_section(tasks[301], "Технический план") is False


def test_the_fingerprint_changes_with_the_task_and_is_gone_when_it_moves(project):
    path = project.task("4-review", "287-b.md", "**Зависит от:** —")
    strategy = project.strategy()
    [task] = strategy.tasks("reviewer")
    before = strategy.fingerprint(task.key)

    assert before is not None
    assert strategy.fingerprint(task.key) == before
    path.write_text(path.read_text(encoding="utf-8") + "\nОтвет владельца.\n", encoding="utf-8")
    assert strategy.fingerprint(task.key) not in (None, before)
    (project.tasks / "5-done").mkdir()
    path.rename(project.tasks / "5-done" / "287-b.md")
    assert strategy.fingerprint(task.key) is None


def test_the_agent_finds_the_task_by_its_path_in_the_project(project):
    project.task("4-review", "287-b.md")
    strategy = project.strategy()
    [task] = strategy.tasks("reviewer")

    assert strategy.locator(task) == "docs/tasks/4-review/287-b.md"


def test_a_role_whose_folder_is_the_board_root(project):
    project.write_ini(ONE_ROLE_INI)
    project.task(".", "12-x.md")
    project.task("backlog", "13-y.md")
    project.task("done", "11-z.md")
    project.task("human", "14-w.md")
    strategy = project.strategy()

    [task] = strategy.tasks("doer")

    assert (task.key, task.label, task.place, task.name) == ("docs/tasks/12-x.md", "12", "tasks", "12-x.md")
    assert [strategy.where(n) for n in (11, 12, 13, 14)] == ["done", "doer", "backlog", None]


@pytest.mark.parametrize(("old", "new", "pattern"), [
    ("planner = 2-plan\n", "", r"\[folders\] planner"),
    ("root = docs/tasks\n", "", r"\[folders\] root"),
    ("backlog = 0-backlog\n", "", r"\[folders\] backlog"),
    ("done = 5-done\n", "", r"\[folders\] done"),
    ("reviewer = 4-review\n", "reviewer = 4-review\nreview = 9-extra\n", r"\[folders\] review\b"),
    ("reviewer = 4-review\n", "reviewer = 3-code\n", r"\[folders\].*3-code"),
])
def test_the_folders_section_names_a_folder_for_every_stage(project, settings, old, new, pattern):
    project.write_ini(DEMO_INI.replace(old, new, 1))

    with pytest.raises(settings.SettingsError, match=pattern):
        project.strategy()


@pytest.mark.parametrize(("line", "named"), [
    ("**Модель:** ревьюер — fable.", (("ревьюер", "fable"),)),
    ("**Модель:** ревьюер — fable (владелец, 22 декабря: очень важная задача, а не — opus).", (("ревьюер", "fable"),)),
    ("**Модель:** Планировщик: codex, reviewer - fable-xhigh.", (("Планировщик", "codex"), ("reviewer", "fable-xhigh"))),
    ("**Модель:** fable", (("fable", ""),)),
    ("**Модель:**", (("", ""),)),
    ("**Зависит от:** —", ()),
])
def test_the_models_a_task_names_for_its_roles(project, line, named):
    project.task("4-review", "375-a.md", line)

    [task] = project.strategy().tasks("reviewer")

    assert task.models == named
