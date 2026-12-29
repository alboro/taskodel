# SPDX-License-Identifier: MIT
# Copyright (c) 2026 alboro <alboro@users.noreply.github.com>

"""Which task each role takes: the board's rules over the answers of its strategy.

The board is a line of roles; a task moves along it. The daemon takes the work nearest
the end of the line first, so a task is finished before another is begun.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass

from .runners import Assignment
from .settings import Board, Role
from .state import AGENT, RunRecord
from .strategy import Strategy, Task


def dependencies_reached(board: Board, strategy: Strategy, number: int, target: str) -> bool:
    """Whether task *number* has come at least as far along the board as *target*."""
    place = strategy.where(number)
    if place is None or place not in board.stages:
        return False
    return board.stages.index(place) >= board.stages.index(target)


def missing_dependencies(board: Board, strategy: Strategy, role: Role, task: Task) -> tuple[int, ...]:
    """The tasks *task* depends on that are not yet where *role* needs them (``deps_reached``) to take it."""
    target = role.deps_reached
    if not target:
        return ()
    return tuple(number for number in task.depends_on if not dependencies_reached(board, strategy, number, target))


def waits_for_gate_of(board: Board, role: Role, task: Task, running: Sequence[RunRecord]) -> tuple[RunRecord, ...]:
    """The runs whose gate must speak before *role* takes *task*.

    - The run at the lane of the role's own gate: what the role would commit now would lie above the commit
      under test, and that one could no longer be amended or taken back.
    - The run of a task *task* depends on. Its agent has moved it on, but a red gate may send it back: while the
      gate has not spoken it counts as lying in the place of the role that plays it.
    """
    target = board.stages.index(role.deps_reached) if role.deps_reached else 0
    return tuple(
        record for record in running
        if (role.gate_lane and record.gate_lane == role.gate_lane and record.stage != AGENT)
        or (record.gate and record.number in task.depends_on
            and record.role in board.stages and board.stages.index(record.role) < target)
    )


@dataclass(frozen=True)
class NamedModels:
    """What a task says of its own models: role key → preset, or why it cannot be played."""

    presets: Mapping[str, str]
    problem: str | None = None


def _named_role(board: Board, task: Task, named: str) -> Role | None:
    """The role the daemon plays that *task* calls *named*: by its key; a task of the old kind by its title too."""
    for role in board.roles:
        if role.runs and named.lower() in ((role.key, role.title.lower()) if task.old_header else (role.key,)):
            return role
    return None


def models_of(board: Board, task: Task) -> NamedModels:
    """The presets *task* names, checked whole: a slip for one role is not left for that role to meet."""
    presets: dict[str, str] = {}
    for named, preset in task.models:
        if not preset:
            return NamedModels({}, f"need «<role> — <preset>», not «{named}»")
        role = _named_role(board, task, named)
        if role is None:
            known = ", ".join(role.title if task.old_header else role.key for role in board.roles if role.runs)
            return NamedModels({}, f"no role «{named}», there are: {known}")
        if preset not in role.presets:
            return NamedModels(
                {}, f"the role «{role.title}» has no preset «{preset}», there are: {', '.join(role.presets)}")
        if role.key in presets:
            return NamedModels({}, f"the role «{role.title}» is named twice")
        presets[role.key] = preset
    return NamedModels(presets)


def assignment(board: Board, role: Role, task: Task, usual: Assignment) -> Assignment:
    """Who plays *task* in *role*: the preset the task names, and only it (no standby, no quota switch), else *usual*."""
    preset = models_of(board, task).presets.get(role.key)
    return role.presets[preset] if preset else usual


def named_models(board: Board, strategy: Strategy) -> list[tuple[Role, Task, NamedModels]]:
    """The tasks on the board that name their own models, role by role."""
    return [(role, task, models_of(board, task)) for role in board.roles for task in strategy.tasks(role.key) if task.models]


def takeable(board: Board, strategy: Strategy, role: Role, stuck: Mapping[str, str]) -> Iterator[Task]:
    """The tasks of *role* it may take now, in the order it takes them."""
    for task in strategy.tasks(role.key):
        if task.fault is not None:
            continue  # never by a guess at what its properties meant: ``status`` tells what is wrong
        if task.owner_wait is not None:
            continue
        fingerprint = strategy.fingerprint(task.key)
        if fingerprint is not None and stuck.get(task.key) == fingerprint:
            continue
        if role.needs_section and not strategy.has_section(task, role.needs_section):
            continue
        if missing_dependencies(board, strategy, role, task):
            continue
        if models_of(board, task).problem:
            continue  # never on a model nobody asked for: ``status`` tells what is wrong
        yield task


def next_task(board: Board, strategy: Strategy, role: Role, stuck: Mapping[str, str]) -> Task | None:
    return next(takeable(board, strategy, role, stuck), None)


def queue(
    board: Board, strategy: Strategy, stuck: Mapping[str, str], lane: str | None = None,
) -> Iterator[tuple[Role, Task]]:
    """Every task the board (or one *lane* of it) may take, in the order it takes them.

    The end of the board first; a low task only after the others of every role: it is for the hours
    when there is nothing else.
    """
    low: list[tuple[Role, Task]] = []
    for role in board.queue_roles:
        if lane is not None and role.lane != lane:
            continue
        for task in takeable(board, strategy, role, stuck):
            if task.low:
                low.append((role, task))
            else:
                yield role, task
    yield from low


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


def faulty(board: Board, strategy: Strategy) -> list[tuple[Role, Task]]:
    """The tasks of every role that nobody takes for a slip in the way they tell their properties."""
    return [(role, task) for role in board.roles for task in strategy.tasks(role.key) if task.fault is not None]


def old_headers(board: Board, strategy: Strategy) -> list[tuple[Role, Task]]:
    """The tasks of every role that still tell their properties the old way: those left to move."""
    return [(role, task) for role in board.roles for task in strategy.tasks(role.key) if task.old_header]


def waiting_for_owner(board: Board, strategy: Strategy) -> list[tuple[Role, Task]]:
    """The tasks of every role that wait for the owner: a waiting task stays in its own place,
    so the owner is shown them role by role, a raw task first, then by number."""
    return [
        (role, task)
        for role in board.roles
        for task in sorted(strategy.tasks(role.key), key=lambda t: (t.number is not None, t.number or 0, t.name))
        if task.owner_wait is not None
    ]
