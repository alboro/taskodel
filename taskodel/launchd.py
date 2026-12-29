# SPDX-License-Identifier: MIT
# Copyright (c) 2026 alboro <alboro@users.noreply.github.com>

"""launchd keeps a project's daemon running: one job per project, named after it."""

from __future__ import annotations

import os
import plistlib
import subprocess
import sys
import time
from collections.abc import Mapping
from pathlib import Path

from . import SCRIPT, say
from .keeper import daemon_command, daemon_environment, runs_in_a_terminal, stopped
from .settings import Board

NAME = "launchd"


def agent_file(board: Board) -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{board.label}.plist"


def launch_agent(
    board: Board, python: str, script: Path, path_env: str, home: Path, overrides: Mapping[str, str] | None = None,
) -> dict:
    """The launchd job that keeps the project's daemon running."""
    log = str(board.logs / "daemon.log")
    return {
        "Label": board.label,
        "ProgramArguments": daemon_command(board, python, script, overrides),
        "WorkingDirectory": str(board.project_dir),
        "EnvironmentVariables": daemon_environment(path_env, home),
        "RunAtLoad": True,
        # Back after a crash; a clean stop (SIGTERM, «already running») stays stopped.
        "KeepAlive": {"SuccessfulExit": False},
        # A run lives in its own session: launchd must not take it down with the daemon.
        "AbandonProcessGroup": True,
        "StandardOutPath": log,
        "StandardErrorPath": log,
    }


def _launchctl(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["launchctl", *args], capture_output=True, text=True)


def start(
    board: Board, agent: Path, overrides: Mapping[str, str] | None = None, *, python: str | None = None,
) -> int:
    if runs_in_a_terminal(board, agent):
        return 1
    board.logs.mkdir(parents=True, exist_ok=True)
    agent.parent.mkdir(parents=True, exist_ok=True)
    job = launch_agent(board, python or sys.executable, SCRIPT, os.environ["PATH"], Path.home(), overrides)
    with agent.open("wb") as out:
        plistlib.dump(job, out)
    domain = f"gui/{os.getuid()}"
    _launchctl("bootout", f"{domain}/{board.label}")  # an earlier copy; a started run lives on
    # launchd forgets the old job a moment later; a bootstrap before that fails with error 5.
    for _ in range(50):
        if _launchctl("print", f"{domain}/{board.label}").returncode != 0:
            break
        time.sleep(0.2)
    done = _launchctl("bootstrap", domain, str(agent))
    if done.returncode != 0:
        say(f"launchctl bootstrap: {done.stderr.strip()}")
        return 1
    say(f"the daemon is on: launchd keeps it running; the daemon's log {board.logs / 'daemon.log'}")
    return 0


def stop(board: Board, agent: Path) -> int:
    _launchctl("bootout", f"gui/{os.getuid()}/{board.label}")
    agent.unlink(missing_ok=True)
    return stopped(board)
