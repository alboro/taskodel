# SPDX-License-Identifier: MIT
# Copyright (c) 2026 alboro <alboro@users.noreply.github.com>

"""Which task each role takes: the board's rules over the strategy's answers.

One simple daemon: it looks for a task in each role's place and starts an agent on it.
"""

from __future__ import annotations

import pytest

from tests.support import FABLE_INI, ONE_ROLE_INI


def _next(project, queue, role_key: str, stuck=None):
    board = project.board()
    return queue.next_task(board, project.strategy(board), board.role(role_key), stuck or {})


def test_a_task_waiting_for_the_owner_is_skipped(project, queue):
    project.task("4-review", "279-a.md", "**Зависит от:** —\n\n**Ждёт владельца:** выкат.")
    project.task("4-review", "287-b.md", "**Зависит от:** —")

    assert _next(project, queue, "reviewer").number == 287


def test_the_realizator_waits_until_every_dependency_is_done(project, queue):
    project.task("3-code", "300-a.md", "**Зависит от:** 249, 257 (контракты, 26 ноября 2026 года).", plan=True)
    project.task("5-done", "249-x.md")
    dependency = project.task("4-review", "257-y.md", "**Зависит от:** —")

    assert _next(project, queue, "realizator") is None

    dependency.rename(project.tasks / "5-done" / "257-y.md")
    assert _next(project, queue, "realizator").number == 300


def test_the_planner_needs_its_dependencies_at_least_with_the_realizator(project, queue):
    project.task("2-plan", "300-a.md", "**Зависит от:** 299.")
    dependency = project.task("2-plan", "299-b.md", "**Ждёт владельца:** ответ.")

    assert _next(project, queue, "planner") is None

    (project.tasks / "3-code").mkdir()
    dependency.rename(project.tasks / "3-code" / "299-b.md")
    assert _next(project, queue, "planner").number == 300


def test_a_done_dependency_in_an_epic_subfolder_counts(project, queue):
    project.task("3-code", "300-a.md", "**Зависит от:** 236.", plan=True)
    project.task("5-done", "epic-stress/236-x.md")

    assert _next(project, queue, "realizator").number == 300


def test_a_task_that_did_not_move_is_skipped_until_its_file_changes(project, queue):
    path = project.task("4-review", "287-b.md", "**Зависит от:** —")
    strategy = project.strategy()
    stuck = {"docs/tasks/4-review/287-b.md": strategy.fingerprint("docs/tasks/4-review/287-b.md")}

    assert _next(project, queue, "reviewer", stuck) is None

    path.write_text(path.read_text(encoding="utf-8") + "\nОтвет владельца.\n", encoding="utf-8")
    assert _next(project, queue, "reviewer", stuck).number == 287


def test_the_board_takes_review_first_then_code_then_plans(project, queue):
    project.task("2-plan", "204-a.md", "**Зависит от:** —")
    project.task("3-code", "290-b.md", "**Зависит от:** —", plan=True)
    review = project.task("4-review", "287-c.md", "**Зависит от:** —")
    board = project.board()

    role, task = queue.next_job(board, project.strategy(board), {})
    assert (role.key, task.number) == ("reviewer", 287)

    review.unlink()
    role, task = queue.next_job(board, project.strategy(board), {})
    assert (role.key, task.number) == ("realizator", 290)


def test_nothing_to_take_is_no_job(project, queue):
    project.task("4-review", "279-a.md", "**Зависит от:** —\n\n**Ждёт владельца:** выкат.")
    project.task("1-spec", "300-b.md", "**Зависит от:** —")
    board = project.board()

    assert queue.next_job(board, project.strategy(board), {}) is None


# A role that needs a section takes a task only once it is there: a plan under another
# heading does not count.
def test_the_realizator_takes_only_a_task_with_a_technical_plan(project, queue):
    old = project.task("3-code", "233-a.md", "**Зависит от:** —")
    old.write_text(old.read_text(encoding="utf-8") + "\n## План (агент, 29 ноября 2026 года)\n\nтекст\n",
                   encoding="utf-8")

    assert _next(project, queue, "realizator") is None

    old.write_text(old.read_text(encoding="utf-8") + "\n## Технический план\n\nсигнатуры\n", encoding="utf-8")
    assert _next(project, queue, "realizator").number == 233


def test_the_planner_and_the_reviewer_need_no_technical_plan(project, queue):
    project.task("2-plan", "260-a.md", "**Зависит от:** —")
    project.task("4-review", "279-b.md", "**Зависит от:** —")

    assert _next(project, queue, "planner").number == 260
    assert _next(project, queue, "reviewer").number == 279


def test_a_board_of_one_role_takes_the_tasks_of_its_root_only(project, queue):
    project.write_ini(ONE_ROLE_INI)
    project.task(".", "12-x.md")
    project.task("backlog", "13-y.md")
    board = project.board()
    strategy = project.strategy(board)

    role, task = queue.next_job(board, strategy, {})

    assert (role.key, task.name) == ("doer", "12-x.md")
    assert [t.name for _, t in queue.queue(board, strategy, {})] == ["12-x.md"]


# A task waiting for the owner stays in its own place; the queue tells them role by role.
def test_the_tasks_waiting_for_the_owner_role_by_role(project, queue):
    project.task("1-spec", "290-a.md", "**Зависит от:** 255.\n\n**Ждёт владельца:** какие правила первыми.")
    project.task("3-code", "300-b.md", "**Ждёт владельца:** этап 4.\n\n**Приоритет:** вне порядка.")
    project.task("3-code", "297-c.md", "**Ждёт владельца:** разрешение.")
    project.task("4-review", "287-d.md", "**Зависит от:** —")
    project.task("0-backlog", "150-e.md", "**Ждёт владельца:** когда-нибудь.")
    project.task("5-done", "100-f.md", "**Ждёт владельца:** выкат.")
    board = project.board()

    waiting = queue.waiting_for_owner(board, project.strategy(board))

    assert [(role.key, task.number) for role, task in waiting] == [
        ("specifier", 290), ("realizator", 297), ("realizator", 300),
    ]


def _assignment(project, queue, settings, header: str, role_key: str = "reviewer"):
    project.write_ini(FABLE_INI)
    project.task("4-review", "375-a.md", header)
    board = project.board()
    [task] = project.strategy(board).tasks("reviewer")
    return queue.assignment(board, board.role(role_key), task, settings.assignments(board)[role_key])


def test_a_task_names_the_preset_that_plays_its_role(project, queue, settings):
    chosen = _assignment(project, queue, settings, "**Модель:** ревьюер — fable (владелец).")

    assert chosen.label == "claude claude-fable-5-2/high"
    # Exactly the named one: neither the standby preset nor the quota switch takes its place.
    assert chosen.standby is None and chosen.quota_fallback is None


def test_the_other_roles_of_such_a_task_keep_their_own_preset(project, queue, settings):
    chosen = _assignment(project, queue, settings, "**Модель:** ревьюер — fable.", "realizator")

    assert chosen.label == "claude sonnet/high" and chosen.standby.label == "codex gpt-6.2-sol/high"


@pytest.mark.parametrize(("line", "problem"), [
    ("ревьюер — fabel", "у роли «ревьюер» нет пресета «fabel», есть: opus, fable, codex"),
    ("ревьер — fable", "нет роли «ревьер», есть: планировщик, реализатор, ревьюер"),
    ("спецификатор — fable", "нет роли «спецификатор», есть: планировщик, реализатор, ревьюер"),
    ("fable", "нужно «<роль> — <пресет>», а не «fable»"),
    ("", "нужно «<роль> — <пресет>», а не «»"),
    ("ревьюер — fable, reviewer — opus", "роль «ревьюер» названа дважды"),
])
def test_a_line_that_cannot_be_played_stops_the_task_and_says_why(project, queue, settings, line, problem):
    project.write_ini(FABLE_INI)
    project.task("4-review", "375-a.md", f"**Модель:** {line}")
    project.task("4-review", "376-b.md", "**Зависит от:** —")
    board = project.board()
    strategy = project.strategy(board)

    # The task is not played on a model nobody asked for; the next one goes on.
    assert [task.number for task in queue.takeable(board, strategy, board.role("reviewer"), {})] == [376]
    [(role, task, told)] = queue.named_models(board, strategy)
    assert (role.key, task.number, told.problem) == ("reviewer", 375, problem)
