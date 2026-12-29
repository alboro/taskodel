# SPDX-License-Identifier: MIT
# Copyright (c) 2026 alboro <alboro@users.noreply.github.com>

"""Who holds a board: the daemon's lock, and each lane's lock that a run holds until it exits.

The locks are ``flock`` files in the project's logs folder. A run inherits its lane's lock
and keeps it after the daemon is stopped, so a restarted daemon still sees the lane busy.
"""

from __future__ import annotations

import fcntl
import os
from collections.abc import Sequence
from pathlib import Path

from .settings import DEFAULT_LANE, Board
from .state import RunRecord

BOARD_LOCK = "board"
DAEMON_LOCK = "daemon"


def try_lock(lock_dir: Path, name: str = BOARD_LOCK) -> int | None:
    """The lock *name* as an open descriptor, or ``None`` while another process holds it."""
    lock_dir.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock_dir / f"{name}.lock", os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        return None
    return fd


def is_held(lock_dir: Path, name: str) -> bool:
    """Whether another process holds the lock *name* now."""
    fd = try_lock(lock_dir, name)
    if fd is None:
        return True
    os.close(fd)
    return False


def lane_lock(lane: str) -> str:
    """The lock a run of *lane* holds: ``board`` for the common lane, as when a board had one lane only."""
    return BOARD_LOCK if lane == DEFAULT_LANE else f"{BOARD_LOCK}-{lane}"


def held_lanes(board: Board, records: Sequence[RunRecord] = ()) -> list[str]:
    """The lanes a run holds now: of the board's lanes, those of its gates, and of the runs *records* names."""
    lanes = dict.fromkeys((*board.lanes, *board.gate_lanes, *(record.lane for record in records)))
    return [lane for lane in lanes if is_held(board.logs, lane_lock(lane))]
