# SPDX-License-Identifier: MIT
# Copyright (c) 2026 alboro <alboro@users.noreply.github.com>

"""Which task each role takes: the board's rules over the answers of its strategy.

The board is a line of roles; a task moves along it. The daemon takes the work nearest
the end of the line first, so a task is finished before another is begun.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping

from .settings import Board, Role
from .strategy import Strategy, Task


def dependencies_reached(board: Board, strategy: Strategy, number: int, target: str) -> bool:
    """Whether task *number* has come at least as far along the board as *target*."""
    place = strategy.where(number)
    if place is None or place not in board.stages:
        return False
    return board.stages.index(place) >= board.stages.index(target)


def missing_dependencies(board: Board, strategy: Strategy, role: Role, task: Task) -> tuple[int, ...]:
    """The tasks of «Зависит от» that are not yet where *role* needs them (``deps_reached``) to take *task*."""
    target = role.deps_reached
    if not target:
        return ()
    return tuple(number for number in task.depends_on if not dependencies_reached(board, strategy, number, target))


def takeable(board: Board, strategy: Strategy, role: Role, stuck: Mapping[str, str]) -> Iterator[Task]:
    """The tasks of *role* it may take now, in the order it takes them."""
    for task in strategy.tasks(role.key):
        if task.owner_wait is not None:
            continue
        fingerprint = strategy.fingerprint(task.key)
        if fingerprint is not None and stuck.get(task.key) == fingerprint:
            continue
        if role.needs_section and not strategy.has_section(task, role.needs_section):
            continue
        if missing_dependencies(board, strategy, role, task):
            continue
        yield task


def next_task(board: Board, strategy: Strategy, role: Role, stuck: Mapping[str, str]) -> Task | None:
    return next(takeable(board, strategy, role, stuck), None)


def queue(board: Board, strategy: Strategy, stuck: Mapping[str, str]) -> Iterator[tuple[Role, Task]]:
    """Every task the board may take, in the order it takes them."""
    for role in board.queue_roles:
        for task in takeable(board, strategy, role, stuck):
            yield role, task


def next_job(board: Board, strategy: Strategy, stuck: Mapping[str, str]) -> tuple[Role, Task] | None:
    return next(queue(board, strategy, stuck), None)


def blocked(board: Board, strategy: Strategy) -> list[tuple[Role, Task, tuple[int, ...]]]:
    """The tasks that wait for other tasks, in the order the board takes them, each with those it waits for.

    A task that also waits for the owner is not here: ``waiting_for_owner`` names it.
    """
    return [
        (role, task, missing)
        for role in board.queue_roles
        for task in strategy.tasks(role.key)
        if task.owner_wait is None and (missing := missing_dependencies(board, strategy, role, task))
    ]


def waiting_for_owner(board: Board, strategy: Strategy) -> list[tuple[Role, Task]]:
    """The tasks of every role with «Ждёт владельца»: a waiting task stays in its own place,
    so the owner is shown them role by role, a raw task first, then by number."""
    return [
        (role, task)
        for role in board.roles
        for task in sorted(strategy.tasks(role.key), key=lambda t: (t.number is not None, t.number or 0, t.name))
        if task.owner_wait is not None
    ]
