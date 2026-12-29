# SPDX-License-Identifier: MIT
# Copyright (c) 2026 alboro <alboro@users.noreply.github.com>

"""systemd keeps a project's daemon running on Linux: one user unit per project, named after it."""

from __future__ import annotations

import getpass
import os
import shutil
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path

from . import SCRIPT, board_command, say
from .keeper import daemon_command, daemon_environment, runs_in_a_terminal, stopped
from .settings import Board

NAME = "systemd"

UNIT = """\
[Unit]
Description=The task board of {project}

[Service]
Type=exec
ExecStart={command}
WorkingDirectory={folder}
Environment={environment}
# Back after a crash; a clean stop stays stopped.
Restart=on-failure
RestartSec=10
# A run lives on when the daemon is stopped or restarted: only the daemon itself is ended.
KillMode=process
# A run the system ends for its memory does not take the daemon with it.
OOMPolicy=continue
StandardOutput=append:{log}
StandardError=append:{log}

[Install]
WantedBy=default.target
"""


def agent_file(board: Board) -> Path:
    return Path.home() / ".config" / "systemd" / "user" / f"{board.label}.service"


def _plain(text: str) -> str:
    """*text* as the value of a whole line: a ``%`` begins a specifier."""
    return text.replace("%", "%%")


def _quoted(text: str) -> str:
    """*text* as one word of a list."""
    escaped = _plain(text).replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def unit(
    board: Board, python: str, script: Path, path_env: str, home: Path, overrides: Mapping[str, str] | None = None,
) -> str:
    """The unit that keeps the project's daemon running."""
    # In a command, and only there, a ``$`` begins a variable.
    command = [_quoted(word).replace("$", "$$") for word in daemon_command(board, python, script, overrides)]
    environment = daemon_environment(path_env, home)
    return UNIT.format(
        project=_plain(board.project), command=" ".join(command), folder=_plain(str(board.project_dir)),
        environment=" ".join(_quoted(f"{name}={value}") for name, value in environment.items()),
        log=_plain(str(board.logs / "daemon.log")),
    )


def _systemctl(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["systemctl", "--user", *args], capture_output=True, text=True)


def _lingers(user: str) -> bool | None:
    """Whether the user's units run while the user is not logged in; ``None`` — not known."""
    try:
        done = subprocess.run(["loginctl", "show-user", user, "--property=Linger", "--value"],
                              capture_output=True, text=True)
    except OSError:
        return None
    return {"yes": True, "no": False}.get(done.stdout.strip())


def start(
    board: Board, agent: Path, overrides: Mapping[str, str] | None = None, *, python: str | None = None,
) -> int:
    if runs_in_a_terminal(board, agent):
        return 1
    if shutil.which("systemctl") is None:
        say(f"there is no systemd here to keep the daemon running: run it yourself — {board_command('run')}")
        return 1
    board.logs.mkdir(parents=True, exist_ok=True)
    agent.parent.mkdir(parents=True, exist_ok=True)
    agent.write_text(unit(board, python or sys.executable, SCRIPT, os.environ["PATH"], Path.home(), overrides),
                     encoding="utf-8")
    for words in (("daemon-reload",), ("enable", agent.name), ("restart", agent.name)):
        done = _systemctl(*words)
        if done.returncode != 0:
            say(f"systemctl --user {' '.join(words)}: {done.stderr.strip()}")
            _forget(agent)
            return 1
    say(f"the daemon is on: systemd keeps it running; the daemon's log {board.logs / 'daemon.log'}")
    user = getpass.getuser()
    if _lingers(user) is False:
        say(f"it stops, with its runs, when you log out; to keep it going — loginctl enable-linger {user}")
    return 0


def _forget(agent: Path) -> None:
    _systemctl("disable", "--now", agent.name)
    agent.unlink(missing_ok=True)
    _systemctl("daemon-reload")


def stop(board: Board, agent: Path) -> int:
    if shutil.which("systemctl") is not None:
        _forget(agent)
    return stopped(board)
