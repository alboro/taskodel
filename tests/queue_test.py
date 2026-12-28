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


# A low task is for the hours when the board has nothing else: the usual order, the end of the board first,
# holds among the others, and only after all of them among the low ones.
def test_a_low_task_waits_until_no_role_has_another(project, queue):
    project.headed("4-review", "72-old.md", "depends_on: []\npriority: low")
    project.headed("3-code", "74-old.md", "depends_on: []\npriority: low", plan=True)
    plan = project.headed("2-plan", "80-new.md")
    board = project.board()

    assert [task.number for _, task in queue.queue(board, project.strategy(board), {})] == [80, 72, 74]

    plan.unlink()
    role, task = queue.next_job(board, project.strategy(board), {})
    assert (role.key, task.number) == ("reviewer", 72)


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
    ("ревьюер — fabel", "the role «ревьюер» has no preset «fabel», there are: opus, fable, codex"),
    ("ревьер — fable", "no role «ревьер», there are: планировщик, реализатор, ревьюер"),
    ("спецификатор — fable", "no role «спецификатор», there are: планировщик, реализатор, ревьюер"),
    ("fable", "need «<role> — <preset>», not «fable»"),
    ("", "need «<role> — <preset>», not «»"),
    ("ревьюер — fable, reviewer — opus", "the role «ревьюер» is named twice"),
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


def test_a_task_whose_header_says_it_waits_for_the_owner_is_skipped(project, queue):
    project.headed("4-review", "279-a.md", 'depends_on: []\nwaits_for_owner: "выкат"')
    project.headed("4-review", "287-b.md")
    board = project.board()

    assert _next(project, queue, "reviewer").number == 287
    assert [(role.key, task.number) for role, task in queue.waiting_for_owner(board, project.strategy(board))] == [
        ("reviewer", 279),
    ]


def test_the_dependencies_of_the_header_hold_a_task_back(project, queue):
    project.headed("3-code", "300-a.md", "depends_on: [249, 257]", plan=True)
    project.headed("5-done", "249-x.md")
    dependency = project.headed("4-review", "257-y.md")
    board = project.board()

    assert _next(project, queue, "realizator") is None
    assert [(task.number, missing) for _, task, missing in queue.blocked(board, project.strategy(board))] == [
        (300, (257,)),
    ]

    dependency.rename(project.tasks / "5-done" / "257-y.md")
    assert _next(project, queue, "realizator").number == 300


# A typo in a key must not turn into «no dependencies»: nobody takes the task until its header is right.
def test_a_task_with_a_slip_in_its_header_is_not_taken(project, queue):
    project.headed("4-review", "375-a.md", "depend_on: [999]")
    project.headed("4-review", "376-b.md")
    project.headed("1-spec", "290-c.md", "depends_on: []\npriority: high")
    board = project.board()
    strategy = project.strategy(board)

    assert [task.number for task in queue.takeable(board, strategy, board.role("reviewer"), {})] == [376]
    assert [(role.key, task.number, task.fault) for role, task in queue.faulty(board, strategy)] == [
        ("specifier", 290, "line 3: priority — raised or low; an ordinary task — no key"),
        ("reviewer", 375, "line 2: unknown key «depend_on», there are: depends_on, waits_for_owner, priority, "
                          "models, epic"),
    ]
    assert queue.blocked(board, strategy) == [] and queue.waiting_for_owner(board, strategy) == []


def test_the_header_names_the_preset_by_the_key_of_the_role(project, queue, settings):
    project.write_ini(FABLE_INI)
    project.headed("4-review", "375-a.md", "depends_on: []\nmodels: {reviewer: fable}")
    board = project.board()
    [task] = project.strategy(board).tasks("reviewer")

    chosen = queue.assignment(board, board.role("reviewer"), task, settings.assignments(board)["reviewer"])

    assert chosen.label == "claude claude-fable-5-2/high"
    assert chosen.standby is None and chosen.quota_fallback is None
    assert queue.models_of(board, task) == queue.NamedModels({"reviewer": "fable"})


@pytest.mark.parametrize(("models", "problem"), [
    ("{reviewer: fabel}", "the role «ревьюер» has no preset «fabel», there are: opus, fable, codex"),
    ("{reviwer: fable}", "no role «reviwer», there are: planner, realizator, reviewer"),
    ("{specifier: fable}", "no role «specifier», there are: planner, realizator, reviewer"),
])
def test_a_header_whose_models_cannot_be_played_stops_the_task_and_says_why(project, queue, models, problem):
    project.write_ini(FABLE_INI)
    project.headed("4-review", "375-a.md", f"depends_on: []\nmodels: {models}")
    project.headed("4-review", "376-b.md")
    board = project.board()
    strategy = project.strategy(board)

    assert [task.number for task in queue.takeable(board, strategy, board.role("reviewer"), {})] == [376]
    [(role, task, told)] = queue.named_models(board, strategy)
    assert (role.key, task.number, told.problem) == ("reviewer", 375, problem)


# A role's key does not change; its title is the project's word and may. A header knows the key only,
# an old line (the bridge) knows the title too.
def test_a_role_is_named_by_its_title_only_in_an_old_line(project, queue):
    project.write_ini(FABLE_INI.replace("title = ревьюер", "title = critic"))
    project.headed("4-review", "375-a.md", "depends_on: []\nmodels: {critic: fable}")
    project.task("4-review", "376-b.md", "**Модель:** critic — fable.")
    board = project.board()
    new, old = project.strategy(board).tasks("reviewer")

    assert queue.models_of(board, new).problem == "no role «critic», there are: planner, realizator, reviewer"
    assert queue.models_of(board, old) == queue.NamedModels({"reviewer": "fable"})


def test_the_tasks_that_still_tell_their_properties_the_old_way(project, queue):
    project.task("1-spec", "290-a.md", "**Зависит от:** 255.")
    project.task("3-code", "300-b.md")
    project.headed("3-code", "297-c.md")
    project.task("0-backlog", "150-d.md", "**Зависит от:** —")
    (project.tasks / "3-code" / "label.md").write_text("Поменять подпись.\n", encoding="utf-8")
    board = project.board()

    old = queue.old_headers(board, project.strategy(board))

    assert [(role.key, task.number) for role, task in old] == [("specifier", 290), ("realizator", 300)]
