# SPDX-License-Identifier: MIT
# Copyright (c) 2026 alboro <alboro@users.noreply.github.com>

"""The daemon: a fresh Claude Code or Codex session for each task of a project's board.

Every ``interval`` seconds the daemon takes the next task of the board (``queue.py``) for
each lane with no run going and starts one agent on it. One run at a time in a lane: the
roles of a lane (``lane`` in ``taskodel.ini``; one common lane without it) wait for each
other, the lanes run side by side, and a task some run is busy with is taken by nobody
else. The run holds its lane's lock (``locks.py``) until it exits, even when the daemon is
stopped or restarted. A task that did not change in its run is skipped until somebody
changes it, also across restarts (``state.json``). A run that ran out of its runner's
subscription is not the task's fault: the runner rests until its window resets, and the
role plays under the runner's next account or on its preset of the other runner meanwhile. Nor is a run that could not reach
its runner's API (no network, a server error): the runner rests ``OUTAGE_REST_SECONDS``. Nor
is a run its runner broke in any other words: the runner rests, longer after each break in a
row, and the task stays in the queue. A role
with a test gate has its run go on after its agent (``gate.py``): the tests, then the same
agent session; the gate may have a lane of its own (``gate_lane.py``), and then the role's lane
goes on meanwhile. Projects do not know of each other: each has its own logs folder, its own
locks and its own daemon.
"""

from __future__ import annotations

import os
import signal
import time
from collections.abc import Mapping, Sequence

from . import activity, board_command, gate, queue, runners, say
from .limits import (  # noqa: F401  (status and the tests find the limits here too)
    OUTAGE_REST_SECONDS, RESUME_MARGIN_SECONDS, UNKNOWN_RESET_SECONDS, Availability, active_limits, break_rest,
    count_break, forget_reset_limits, limit_message, remember_limit, reset_time, selection, with_reset,
)
from .gate_lane import take_lane
from .locks import DAEMON_LOCK, is_held, lane_lock, try_lock
from .run import (  # noqa: F401  (the tests find a run's pieces here too)
    AGENT, Run, RunnableJob, done, ended_unseen, finish, launch, log_name, role_prompt, run_activity,
)
from .settings import Board
from .state import RunRecord, State, load_state, now, save_state, stuck_to_keep
from .strategy import Strategy, StrategyError, Task, refresh


def in_flight(task: Task, running: Sequence[RunRecord]) -> bool:
    """Whether a run is busy with *task*: a run moves its task on (or back) before it ends."""
    return any(task.key == record.task or task.label == record.label for record in running)


# ---------------------------------------------------------------- choosing what to run


def runnable_job(
    board: Board, strategy: Strategy, stuck: Mapping[str, str], assignments: Mapping[str, runners.Assignment],
    readiness: dict[str, runners.Readiness], *, limits: dict[str, activity.LimitHit] | None = None,
    lane: str | None = None, running: Sequence[RunRecord] = (), cut: Mapping[str, str] | None = None,
) -> RunnableJob | None:
    """The first task in the order of ``queue.queue``, that one of its role's runners can take now.

    Only the roles of *lane*, when it is given; a task one of the runs *running* is busy with is passed over.
    So is one that must wait for the gate of another (``queue.waits_for_gate_of``).
    A task that names its own model waits for that model while the role's next tasks go on. *cut*: the
    tasks whose last run ended on a limit midway (label → its runner).
    """
    available = Availability(board, limits if limits is not None else {}, readiness)
    for role, task in queue.queue(board, strategy, stuck, lane):
        if in_flight(task, running) or queue.waits_for_gate_of(board, role, task, running):
            continue
        usual = assignments[role.key]
        wanted = queue.assignment(board, role, task, usual)
        chosen = selection(wanted, available)
        if chosen is not None:
            assignment, access, note = chosen
            if wanted is not usual:
                note = "the task names its model" + (f"; {note}" if note else "")
            return RunnableJob(role, task, assignment, access, note, (cut or {}).get(task.label))
    return None


# ---------------------------------------------------------------- the loop


class Look:
    """The daemon's looks at the board: each reads it anew. While it cannot be read, no run is started or judged."""

    def __init__(self, strategy: Strategy) -> None:
        self.strategy = strategy
        #: Why the last look failed: said once, not every minute.
        self.failure: str | None = None

    def taken(self) -> bool:
        """Look at the board; whether it was read."""
        try:
            refresh(self.strategy)
        except StrategyError as error:
            if str(error) != self.failure:
                say(f"the board cannot be read, no task is taken until it can: {error}")
            self.failure = str(error)
            return False
        if self.failure is not None:
            say("the board is read again")
        self.failure = None
        return True


def _hit(seen: activity.Activity | None, record: RunRecord, strategy: Strategy) -> activity.LimitHit | None:
    """What ended the stage that is no fault of its task: a spent subscription, a lost connection, a break.

    A break counts only against an agent that left its task as it was. One that did its work before the
    runner's error goes on as if it had ended well (to the gate, if its role has one).
    """
    hit = seen.limit_hit if seen else None
    if hit is not None and hit.is_break and (
        record.stage != AGENT or strategy.fingerprint(record.task) != record.fingerprint
    ):
        return None
    return hit


def _ended(state: State, run: Run, stuck: dict[str, str], board: Board, strategy: Strategy,
           available: Availability, *, watched: bool = True) -> Run | None:
    """The current stage of *run* has ended: its next stage in the same run (``gate.py``), or ``None`` — the
    run has ended. *watched*: this daemon started the stage (an earlier one did otherwise)."""
    record = run.record
    if record.stage == gate.GATE:
        return gate.gate_ended(state, run, stuck, board, strategy, available, watched)
    seen = run_activity(board.logs, record)
    limited = with_reset(_hit(seen, record, strategy), state.runner_breaks.get(record.account_key, 0))
    if record.stage == AGENT:
        count_break(state, record.account_key, limited)
    remember_limit(state, record.account_key, limited)
    if record.stage != AGENT:
        return gate.session_ended(state, run, stuck, board, strategy, limited, watched)
    if limited is None and record.gate and gate.went_on(board, strategy, record):
        try:
            going = gate.start_gate(state, run, board, strategy)
        except OSError as error:
            gate.put(board, strategy, record, run.role.key, f"the gate did not start ({error})")
        else:
            if going is not None:
                return going
    done(state, run, stuck, strategy, watched, limited, seen)
    return None


def _unseen(state: State, record: RunRecord, board: Board) -> Run | None:
    """A stage of a run an earlier daemon started has ended. A run that goes on (its role has a gate) is
    returned, holding its lane again, for ``_ended``; ``None`` — the run has ended."""
    role = next((role for role in board.roles if role.key == record.role), None)
    if role is None or (record.stage == AGENT and not record.gate):
        ended_unseen(state, record, board.logs)
        return None
    lock = try_lock(board.logs, lane_lock(record.lane))
    return Run(role, None, None, lock, record) if lock is not None else None


def _follow(runs: dict[str, Run], run: Run | None) -> None:
    """Keep the run's next stage in the lane it goes in; a run that has ended or waits is in none."""
    if run is not None and not run.record.waits:
        runs[run.record.lane] = run


def _go_on(state: State, runs: dict[str, Run], stuck: dict[str, str], board: Board, strategy: Strategy,
           available: Availability, look: Look) -> bool:
    """Look at the board and have every run whose stage has ended, or whose turn has come, go on.

    ``False`` — the board cannot be read, and nothing has been judged by it.
    """
    # The stages that have ended are found before the look: a run moves its task before it ends, so the
    # board that is read after its end tells whether it did.
    ended = [lane for lane, run in runs.items() if run.process.poll() is not None]
    unseen = [record for record in state.runs if not record.waits
              and record.lane not in runs and not is_held(board.logs, lane_lock(record.lane))]
    if not look.taken():
        return False
    for lane in ended:
        _follow(runs, _ended(state, runs.pop(lane), stuck, board, strategy, available))
    for record in unseen:
        found = _unseen(state, record, board)
        if found is not None:
            _follow(runs, _ended(state, found, stuck, board, strategy, available, watched=False))
    # Before any new task: a run that waits for a lane has work that is nearly done.
    for record in [record for record in state.runs if record.waits]:
        if any(role.key == record.role for role in board.roles):
            _follow(runs, gate.turn_come(state, record, stuck, board, strategy, available))
        else:  # the settings have lost its role meanwhile
            ended_unseen(state, record, board.logs)
    return True


def _stop(signum: int, frame: object) -> None:
    """End the daemon the same way as Ctrl-C, once: ``stop`` and the keeper send a signal each, and the second
    must not cut short what the daemon does on its way out."""
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    raise KeyboardInterrupt


def serve(
    board: Board, strategy: Strategy, assignments: Mapping[str, runners.Assignment], interval: int, once: bool,
) -> int:
    logs = board.logs
    daemon_lock = try_lock(logs, DAEMON_LOCK)
    if daemon_lock is None:
        say(f"the daemon is already running — what it is doing: {board_command('status')}")
        return 0
    previous = signal.signal(signal.SIGTERM, _stop)  # what launchd and systemd stop the daemon with
    state = load_state(logs)
    state.daemon_pid, state.daemon_started = os.getpid(), now()
    state.assignments = dict(assignments)
    stuck = dict(state.stuck)
    #: Lane → the run this daemon started in it.
    runs: dict[str, Run] = {}
    last_failures: dict[str, str] = {}
    look = Look(strategy)
    try:
        while True:
            forget_reset_limits(state)
            readiness: dict[str, runners.Readiness] = {}
            available = Availability(board, state.limits, readiness)
            if not _go_on(state, runs, stuck, board, strategy, available, look):
                save_state(logs, state)
                if once:
                    return 1
                time.sleep(interval)
                continue
            for lane in board.lanes:
                # --once takes one task in all.
                if once and (runs or any(record.waits for record in state.runs)):
                    continue
                lock = take_lane(state, board, lane)
                if lock is None:
                    continue
                try:
                    # A task whose run has just run out of its runner is taken again at once on the other one.
                    job = runnable_job(board, strategy, stuck, assignments, readiness, limits=state.limits,
                                       lane=lane, running=state.runs, cut=state.cut)
                    if job is not None:
                        runs[lane] = launch(job, lock, board, strategy)
                        state.runs.append(runs[lane].record)
                except OSError as error:
                    say(f"the run did not start ({error})")
                    if once:
                        return 1
                finally:
                    if lane not in runs:
                        os.close(lock)
            failures = {account: ready.message for account, ready in readiness.items() if ready.access is None}
            for account, message in failures.items():
                if last_failures.get(account) != message:
                    say(message)
            last_failures = failures
            state.stuck = stuck_to_keep(stuck, strategy)
            save_state(logs, state)
            if once:
                # The whole run: its agent, and the gate's stages after it.
                while runs or any(record.waits for record in state.runs):
                    if runs:
                        next(iter(runs.values())).process.wait()
                    else:  # it waits for a lane an earlier daemon's run is in
                        time.sleep(interval)
                    while not _go_on(state, runs, stuck, board, strategy, available, look):
                        time.sleep(interval)
                    save_state(logs, state)
                return 0
            time.sleep(interval)
    except KeyboardInterrupt:
        going = [record.label for record in state.runs if not record.waits]
        left = (f"task {going[0]} finishes its run" if len(going) == 1
                else f"tasks {', '.join(going)} finish their runs" if going else "no run is going")
        waiting = [record.label for record in state.runs if record.waits]
        say(f"the daemon is stopped; {left}" + (f"; at the gate until start: {', '.join(waiting)}" if waiting else ""))
        return 0
    finally:
        signal.signal(signal.SIGTERM, previous)
        state.daemon_pid = state.daemon_started = None
        state.assignments = {}
        state.stuck = stuck_to_keep(stuck, strategy)
        save_state(logs, state)
        os.close(daemon_lock)
