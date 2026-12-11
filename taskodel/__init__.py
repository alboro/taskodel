# SPDX-License-Identifier: MIT
# Copyright (c) 2026 alboro <alboro@users.noreply.github.com>

"""Taskodel: a task board and a daemon that starts a fresh agent on each task."""

from __future__ import annotations

from pathlib import Path

#: The board's command. Taskodel is not installed: a project calls it by this path.
SCRIPT = Path(__file__).resolve().parents[1] / "bin" / "taskodel"


def board_command(word: str) -> str:
    """The board's command *word* as a hint shows it, ready to paste in the project's folder."""
    home = Path.home()
    script = f"~/{SCRIPT.relative_to(home)}" if home in SCRIPT.parents else str(SCRIPT)
    return f"{script} {word}"
