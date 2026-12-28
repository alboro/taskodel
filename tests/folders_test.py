# SPDX-License-Identifier: MIT
# Copyright (c) 2026 alboro <alboro@users.noreply.github.com>

"""The folders strategy: a folder per role, the task's properties in the header of its file.

The tests that write a task with ``project.task`` tell of the bridge: a numbered file without a header
is still read by its old lines.
"""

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
def test_dependencies_are_the_numbers_before_any_explanation(old_lines, line, numbers):
    assert old_lines.depends_on(f"# 1. T\n\n{line}\n") == numbers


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


def test_the_properties_of_a_task_are_read_from_its_header(project):
    project.headed("3-code", "297-b.md", 'depends_on: [249, 257]\nwaits_for_owner: "этап 4 — разрешение на запись"\n'
                   "priority: raised\nmodels: {reviewer: fable}")

    [task] = project.strategy().tasks("realizator")

    assert (task.key, task.label, task.number, task.place, task.name) == (
        "docs/tasks/3-code/297-b.md", "297", 297, "3-code", "297-b.md",
    )
    assert task.depends_on == (249, 257)
    assert task.owner_wait == "этап 4 — разрешение на запись"
    assert task.raised is True
    assert task.models == (("reviewer", "fable"),)
    assert (task.fault, task.old_header) == (None, False)


# The header alone: whatever the sections of the task say, in whichever words, the queue does not hear it.
def test_no_phrase_in_the_sections_of_a_task_with_a_header_reaches_the_queue(project):
    project.headed("3-code", "297-b.md", text="О зависимостях: 249 и 257 меняют те же файлы.\n\n## Слова владельца\n\n"
                   "**Зависит от:** 249, 257.\n\n**Ждёт владельца:** ответа.\n\n"
                   "**Приоритет:** вне порядка.\n\n**Модель:** ревьюер — fable.")

    [task] = project.strategy().tasks("realizator")

    assert (task.depends_on, task.owner_wait, task.raised, task.models) == ((), None, False, ())
    assert (task.fault, task.old_header) == (None, False)


# While the boards are being moved, somebody who still knows the old rules may write an old line into a
# task that has its header already. Which of the two is true nobody can tell: the task is not taken.
def test_an_old_line_under_the_title_of_a_task_with_a_header_is_the_fault_of_the_task(project):
    project.headed("3-code", "297-b.md", "depends_on: [249]", text="**Зависит от:** 249, 257.\n\n"
                   "**Ждёт владельца:** ответа.\n\nТекст.\n\n## Слова владельца\n\n**Приоритет:** в тексте раздела.")

    [task] = project.strategy().tasks("realizator")

    assert task.fault == ("the task has its header and still the old lines «Зависит от», «Ждёт владельца» under its "
                          "title: put what they say into the header and take them away")
    assert (task.depends_on, task.owner_wait, task.raised, task.models, task.old_header) == ((), None, False, (), False)


def test_one_old_line_beside_the_header_is_named_alone(project):
    project.headed("3-code", "297-b.md", text="**Модели:** ревьюер — fable.")

    [task] = project.strategy().tasks("realizator")

    assert task.fault == ("the task has its header and still the old line «Модели» under its title: put what it "
                          "says into the header and take it away")


def test_raised_tasks_of_the_header_go_before_the_others(project):
    project.headed("4-review", "287-b.md")
    project.headed("4-review", "290-c.md", "depends_on: []\npriority: raised")
    (project.tasks / "4-review" / "label.md").write_text("Поменять подпись.\n", encoding="utf-8")

    tasks = project.strategy().tasks("reviewer")

    assert [(task.label, task.raised) for task in tasks] == [("label", False), ("290", True), ("287", False)]


def test_low_tasks_of_the_header_go_after_the_others(project):
    project.headed("4-review", "72-a.md", "depends_on: []\npriority: low")
    project.headed("4-review", "80-b.md")
    project.headed("4-review", "90-c.md", "depends_on: []\npriority: raised")

    tasks = project.strategy().tasks("reviewer")

    assert [(task.label, task.raised, task.low) for task in tasks] == [
        ("90", True, False), ("80", False, False), ("72", False, True)]


# A person puts a raw task straight into a role's folder and writes no header: it is taken as it is,
# and its text is words, not properties.
def test_a_raw_task_needs_no_header(project):
    path = project.tasks / "4-review" / "label.md"
    path.parent.mkdir(parents=True)
    path.write_text("Поменять подпись.\n\n**Приоритет:** вне порядка.\n", encoding="utf-8")

    [task] = project.strategy().tasks("reviewer")

    assert (task.label, task.number) == ("label", None)
    assert (task.depends_on, task.owner_wait, task.raised, task.models) == ((), None, False, ())
    assert (task.fault, task.old_header) == (None, False)


def test_a_raw_task_may_have_a_header(project):
    path = project.tasks / "4-review" / "label.md"
    path.parent.mkdir(parents=True)
    path.write_text('---\ndepends_on: [41]\nwaits_for_owner: "макет"\n---\nПоменять подпись.\n', encoding="utf-8")

    [task] = project.strategy().tasks("reviewer")

    assert (task.number, task.depends_on, task.owner_wait, task.fault) == (None, (41,), "макет", None)


# A typo in a key must not turn into «no dependencies»: the task tells what is wrong and has no properties.
@pytest.mark.parametrize(("name", "numbered"), [("290-a.md", True), ("label.md", False)])
def test_a_slip_in_the_header_is_the_fault_of_the_task(project, name, numbered):
    project.headed("4-review", name, 'depend_on: [249]\nwaits_for_owner: "ответ"', text="**Зависит от:** 249.")

    [task] = project.strategy().tasks("reviewer")

    assert task.fault == ("line 2: unknown key «depend_on», there are: depends_on, waits_for_owner, priority, "
                          "models, epic")
    assert (task.depends_on, task.owner_wait, task.raised, task.models, task.old_header) == ((), None, False, (), False)
    assert (task.number is not None) is numbered


# The bridge, while the boards are being moved: a numbered file without a header tells its
# properties by the old lines, and says that it does.
def test_a_numbered_task_without_a_header_is_read_by_its_old_lines(project):
    project.task("3-code", "297-b.md", "**Зависит от:** 249, 257 (контракты).\n\n**Ждёт владельца:** этап 4 —\n"
                 "разрешение на запись.\n\n**Приоритет:** вне порядка.\n\n**Модель:** ревьюер — fable (почему).")
    project.task("3-code", "298-c.md")
    project.headed("3-code", "299-d.md")

    old, bare, new = project.strategy().tasks("realizator")

    assert (old.depends_on, old.owner_wait, old.raised, old.models) == (
        (249, 257), "этап 4 — разрешение на запись.", True, (("ревьюер", "fable"),),
    )
    assert (old.fault, old.old_header) == (None, True)
    assert (bare.label, bare.depends_on, bare.old_header) == ("298", (), True)
    assert (new.label, new.old_header) == ("299", False)


def test_the_numbered_task_files_of_the_board_are_those_of_its_stages(project):
    project.task("0-backlog", "150-a.md")
    project.task("1-spec", "151-b.md")
    project.headed("3-code", "152-c.md")
    project.task("5-done", "153-d.md")
    project.task("5-done", "epic-stress/154-e.md")
    project.task("epic-ideas", "155-f.md")
    project.task("3-code", "nested/156-g.md")
    for name in ("label.md", "README.md", "157-notes.patch"):
        (project.tasks / "3-code" / name).write_text("x", encoding="utf-8")

    found = project.strategy().numbered_files()

    assert [path.relative_to(project.tasks).as_posix() for path in found] == [
        "0-backlog/150-a.md", "1-spec/151-b.md", "3-code/152-c.md", "5-done/153-d.md", "5-done/epic-stress/154-e.md",
    ]
