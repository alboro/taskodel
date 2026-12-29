# SPDX-License-Identifier: MIT
# Copyright (c) 2026 alboro <alboro@users.noreply.github.com>

"""``check`` and ``init``: is the board's settings complete, and the structure its strategy needs."""

from __future__ import annotations

from .settings import Board
from .strategy import PREPARE, Strategy, StrategyError, has_heading, refresh


def problems(board: Board, strategy: Strategy) -> list[str]:
    """What the settings lack, in words; empty — the board is complete.

    The strategy has answered every question by the time it is loaded (``load_strategy``),
    so what is left to check is the rules a run reads: each file is there, and each role a
    daemon plays has its section in one of them. A role a person plays needs none. A strategy
    that is a program is asked for the board too: only then is it known to answer.
    """
    found: list[str] = []
    try:
        refresh(strategy)
    except StrategyError as error:
        found.append(f"the board cannot be read: {error}")
    texts: list[str] = []
    for rule in board.rules:
        path = board.project_dir / rule
        if path.is_file():
            texts.append(path.read_text(encoding="utf-8"))
        else:
            found.append(f"no rules file {rule}")
    where = ", ".join(board.rules)
    for role in board.roles:
        if role.runs and not any(has_heading(text, role.section) for text in texts):
            found.append(f"the rules ({where}) have no section «{role.section}» (role {role.key})")
    return found


def init_board(board: Board, strategy: Strategy) -> list[str]:
    """Ask the strategy to make the structure it keeps its tasks in; what it made, as it names it.

    The folders strategy makes the folders of ``[folders]``; a project's own strategy makes
    what it needs, or nothing (it has no ``prepare``). Taskodel invents no names of its own.
    """
    prepare = getattr(strategy, PREPARE, None)
    return list(prepare()) if callable(prepare) else []


def report(found: list[str]) -> int:
    """Print what ``problems`` found; the exit code of ``check``."""
    if not found:
        print("Board settings: everything is in place")
        return 0
    print("Board settings — missing:")
    for problem in found:
        print(f"  {problem}")
    return 1
