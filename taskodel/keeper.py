# SPDX-License-Identifier: MIT
# Copyright (c) 2026 alboro <alboro@users.noreply.github.com>

"""Who keeps a project's daemon running on this machine: launchd on macOS, systemd on Linux.

A keeper is a module with ``NAME``, ``agent_file``, ``start`` and ``stop`` (``launchd.py``, ``systemd.py``);
what the two have in common is here.
"""

from __future__ import annotations

import os
import signal
from collections.abc import Mapping
from pathlib import Path
from types import ModuleType

from . import host, say
from .locks import DAEMON_LOCK, held_lanes, is_held
from .settings import Board
from .state import load_state


def of_this_machine() -> ModuleType:
    """The module that keeps the daemon running here."""
    if host.is_mac():
        from . import launchd

        return launchd
    from . import systemd

    return systemd


def daemon_command(board: Board, python: str, script: Path, overrides: Mapping[str, str] | None) -> list[str]:
    """The command the keeper runs: the daemon with the presets chosen for it, so that they survive a restart."""
    flags = [f"--{role}={preset}" for role, preset in (overrides or {}).items()]
    return [python, str(script), "run", "--project", str(board.project_dir), *flags]


def daemon_environment(path_env: str, home: Path) -> dict[str, str]:
    """What the daemon has of the environment ``start`` was called in: a keeper gives next to nothing itself."""
    return {"PATH": path_env, "HOME": str(home), "PYTHONIOENCODING": "utf-8"}


def runs_in_a_terminal(board: Board, agent: Path) -> bool:
    """Whether the board's daemon runs without its keeper; then says so."""
    if agent.exists() or not is_held(board.logs, DAEMON_LOCK):
        return False
    say(f"the daemon is already running in a terminal (pid {load_state(board.logs).daemon_pid}): stop it there first")
    return True


def stopped(board: Board) -> int:
    """The keeper has let the daemon go: stop one started in a terminal too, and say what is left to finish."""
    pid = load_state(board.logs).daemon_pid
    if is_held(board.logs, DAEMON_LOCK) and pid:
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
    held = len(held_lanes(board, load_state(board.logs).runs))
    busy = "; the started run finishes" if held == 1 else "; the started runs finish" if held else ""
    say(f"the daemon is stopped and off until start{busy}")
    return 0
