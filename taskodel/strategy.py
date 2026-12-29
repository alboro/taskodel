# SPDX-License-Identifier: MIT
# Copyright (c) 2026 alboro <alboro@users.noreply.github.com>

"""Where the tasks come from: what a strategy answers, and the strategy a board's settings name."""

from __future__ import annotations

import importlib.util
import os
import re
import sys
import typing
from dataclasses import dataclass
from pathlib import Path

from .settings import BACKLOG, DONE, SETTINGS_FILE, Board, SettingsError  # noqa: F401  (the places are named here too)

#: What a strategy must answer: the methods of ``Strategy``.
ANSWERS = ("tasks", "where", "has_section", "fingerprint", "locator")
#: The method a strategy may have to make the structure it keeps its tasks in (``init``).
PREPARE = "prepare"
#: The method a strategy may have to put a task into another place (the test gate sends a task back).
MOVE = "move"
#: The method a strategy may have that looks at the board anew: the daemon calls it before each of its looks, a
#: strategy that keeps what it has read between the questions reads it again.
REFRESH = "refresh"
#: The function a project's own strategy file defines to make its strategy.
MAKER = "make_strategy"
#: The module name a project's strategy file is loaded under.
MODULE = "taskodel_project_strategy"


class StrategyError(RuntimeError):
    """The board cannot be read (or changed) now: a tracker does not answer, say. The daemon tries again later."""


@dataclass(frozen=True)
class Task:
    """A task as a strategy tells it to the daemon."""

    #: The strategy's key of the task where it lies now (``folders``: its path); the daemon keeps it.
    key: str
    #: The task's number, or the name of a raw task without one: what logs and ``status`` call it.
    label: str
    number: int | None
    #: Where it lies, for ``status`` and for the name of a run's log.
    place: str
    #: How ``status`` names it.
    name: str
    #: What the task waits for from the owner; ``None`` — nothing.
    owner_wait: str | None = None
    raised: bool = False
    #: Taken only when no role of the lane has another task.
    low: bool = False
    depends_on: tuple[int, ...] = ()
    #: Who a person wants to play the task: the role's key → the preset's name, unchecked
    #: (``queue.named_models`` checks them).
    models: tuple[tuple[str, str], ...] = ()
    #: The epic the task is a part of: the test gate tests an epic as a whole, once its last task is done
    #: (``gate.py``); ``None`` — none.
    epic: str | None = None
    #: What is wrong with the way the task tells its properties (``folders``: a slip in its header, with
    #: the line): nobody takes such a task, and ``status`` names it; ``None`` — nothing.
    fault: str | None = None
    #: The task tells its properties the old way (``folders``: by lines under its title, not by a header).
    #: Only then may ``models`` name a role by its title, and a piece that is no pair has an empty preset.
    old_header: bool = False


class Strategy(typing.Protocol):
    """The five answers the daemon asks of a source of tasks, and three more a source may give."""

    def tasks(self, role: str) -> list[Task]:
        """The tasks of the role, in the order it takes them; those waiting for the owner too."""

    def where(self, number: int) -> str | None:
        """The place of task *number*: a role key, ``backlog`` or ``done``; ``None`` — not on the board."""

    def has_section(self, task: Task, title: str) -> bool:
        """Whether the task has the section *title*."""

    def fingerprint(self, key: str) -> str | None:
        """A string that changes with every edit of the task and with its move; ``None`` — no task by this key.

        Another fingerprint at the end of a run is how the daemon learns the task moved on.
        """

    def locator(self, task: Task) -> str:
        """What the agent gets as «your task»."""

    # Optional: ``prepare() -> list[str]`` makes the strategy's structure and returns what it made.
    # Optional: ``move(number, place) -> None`` puts task *number* into *place* (a role key, ``backlog``, ``done``).
    # Optional: ``refresh() -> None`` looks at the board anew; ``StrategyError`` — it cannot be read now.


def has_heading(text: str, title: str) -> bool:
    """Whether the Markdown *text* has the section ``## <title>``; words may follow the title."""
    return re.search(rf"^## {re.escape(title)}(?!\S)", text, re.M) is not None


def refresh(strategy: Strategy) -> None:
    """Have *strategy* look at the board anew, if it keeps what it has read; ``StrategyError`` — it cannot now."""
    again = getattr(strategy, REFRESH, None)
    if callable(again):
        again()


def missing_answers(candidate: object) -> list[str]:
    """The questions of ``ANSWERS`` the *candidate* cannot answer."""
    return [name for name in ANSWERS if not callable(getattr(candidate, name, None))]


def _load_module(path: Path, label: str):
    spec = importlib.util.spec_from_file_location(MODULE, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[MODULE] = module  # a dataclass in the file looks its module up by name
    try:
        spec.loader.exec_module(module)
    except Exception as error:  # the project's code: whatever it raises is a problem of the settings
        raise SettingsError(f"{label}: {type(error).__name__}: {error}") from error
    return module


def _own_strategy(board: Board) -> Strategy:
    path = board.project_dir / os.path.expanduser(board.strategy)
    if not path.is_file():
        raise SettingsError(f"{SETTINGS_FILE}: [board] strategy — no file {board.strategy}")
    maker = getattr(_load_module(path, board.strategy), MAKER, None)
    if not callable(maker):
        raise SettingsError(f"{board.strategy}: no function {MAKER}")
    try:
        return maker(board.strategy_settings, board.project_dir, tuple(role.key for role in board.roles))
    except SettingsError:
        raise
    except Exception as error:
        raise SettingsError(f"{board.strategy}: {type(error).__name__}: {error}") from error


def load_strategy(board: Board) -> Strategy:
    """The strategy the board's settings name: ``folders``, the project's own ``.py`` file or its program."""
    roles = tuple(role.key for role in board.roles)
    if board.strategy == "folders":
        from . import folders

        made = folders.make_strategy(board.strategy_settings, board.project_dir, roles)
    elif not board.strategy.endswith(".py"):
        from . import program

        made = program.make_strategy(board.strategy, board.strategy_settings, board.project_dir, roles)
    else:
        made = _own_strategy(board)
    missing = missing_answers(made)
    if missing:
        raise SettingsError(f"{board.strategy}: the strategy does not answer: {', '.join(missing)}")
    return made
