# SPDX-License-Identifier: MIT
# Copyright (c) 2026 alboro <alboro@users.noreply.github.com>

"""The gate's own lane: a run at the test gate lets the lane of its role go on with the next task.

A role with ``gate_lane`` in ``taskodel.ini`` has its gate run there. The run changes lanes as it goes: its
agent works in the lane of its role; the gate, and the session that pushes after a green one, go in the gate's
lane; a session that fixes or sends back changes the code, so it goes in the role's lane again.

The gate takes one run at a time, from its gate to its end, and the role takes no other task meanwhile
(``queue.waits_for_gate_of``): the commit under test stays the last one, so it can be amended or taken back. The
role's lane has the tasks of its other roles. Roles of different lanes may share a gate, and then a run may come
to it while it is busy: it waits (``GATE_QUEUE``). With the gate red a run may have to wait for its role's lane
(``LANE_QUEUE``). A run that waits holds no lock and has no process: ``state.json`` keeps it, over a restart too.
"""

from __future__ import annotations

import os
from dataclasses import replace

from .locks import lane_lock, try_lock
from .run import AGENT, Run, replaced
from .settings import Board
from .state import GATE_QUEUE, RunRecord, State


def take_lane(state: State, board: Board, lane: str) -> int | None:
    """The lock of *lane*, or ``None`` while a run is in it: one that goes, or one whose end is not recorded yet."""
    if any(record.lane == lane and not record.waits for record in state.runs):
        return None
    return try_lock(board.logs, lane_lock(lane))


def first_in_line(state: State, record: RunRecord) -> bool:
    """Whether the gate is *record*'s now: no other run is at it, and none came before."""
    others = [other for other in state.runs if other is not record and other.gate_lane == record.gate_lane]
    if any(other.stage not in (AGENT, GATE_QUEUE) for other in others):
        return False
    if record.stage not in (AGENT, GATE_QUEUE):
        return True  # it is at the gate already: a fix goes back to it before anybody else
    came = [state.runs.index(other) for other in others if other.stage == GATE_QUEUE]
    return not came or (record.stage == GATE_QUEUE and state.runs.index(record) < min(came))


def change_lane(state: State, run: Run, board: Board, lane: str) -> bool:
    """Have *run* go on in *lane* and let its own go; ``False`` — *lane* is busy, and nothing has changed."""
    if run.lock is not None and run.record.lane == lane:
        return True
    lock = take_lane(state, board, lane)
    if lock is None:
        return False
    if run.lock is not None:
        os.close(run.lock)
    run.lock, run.record = lock, replaced(state, run.record, replace(run.record, lane=lane))
    return True


def wait(state: State, run: Run, stage: str) -> Run:
    """Put *run* aside in *stage* (``GATE_QUEUE``, ``LANE_QUEUE``): it holds nothing while it waits."""
    if run.lock is not None:
        os.close(run.lock)
    run.process = run.lock = None
    run.record = replaced(state, run.record, replace(run.record, stage=stage, lane=run.record.gate_lane))
    return run
