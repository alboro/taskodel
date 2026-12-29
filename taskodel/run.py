# SPDX-License-Identifier: MIT
# Copyright (c) 2026 alboro <alboro@users.noreply.github.com>

"""A run: a fresh agent on one task, the lock of its lane held to its end, and how it ended.

The run holds its lane's lock (``locks.py``) until it exits, even when the daemon is stopped
or restarted. A task that did not change in its run is skipped until somebody changes it.
A run that ended on its runner's limit midway is noted: the task's next run goes on with its
work instead of beginning anew. A run its runner broke is not held against the task, unless the
task's runs broke after some work ``BREAKS_WITH_WORK`` times in a row: work costs money.
"""

from __future__ import annotations

import os
import re
import subprocess
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path

from . import activity, host, runners, say
from .limits import break_words, limit_message, remember_limit, reset_time, with_reset
from .settings import Board, Role
from .state import AGENT, RunRecord, State, now
from .strategy import Strategy, Task

NOT_A_FILE_NAME = re.compile(r"[^\w.\-]")
#: How many runs of a task in a row may break after their agent had begun to work; then the task is skipped.
BREAKS_WITH_WORK = 3


def role_prompt(role: Role, task: Task, rules: Sequence[str], locator: str, cut_by: str | None = None) -> str:
    """What the agent is told: its role, where the rules are and which task is its own.

    *cut_by*: the runner on which the task's last run ended midway (a limit, a lost connection); this one
    goes on with its work.
    """
    where = ", ".join(f"`{rule}`" for rule in rules)
    told = (
        f"You play the role «{role.title}» on the task board, column `{task.place}`. Read {where}: "
        f"the common rules and the section «{role.section}». Your task is `{locator}`; the board's daemon "
        f"chose it, take no other task. Do your role's work on it and move it by the board's rules."
    )
    if task.epic and role.gate:
        told += (
            f" The task is a part of the epic «{task.epic}»: while the epic has other tasks to do, its work is "
            f"not pushed and the whole test gate does not run; the epic's last task passes it for them all."
        )
    if cut_by:
        told += (
            f" The last run of this task ({runners.NAMES.get(cut_by, cut_by)}) was cut short in the middle of its "
            f"work: the limit ran out or the connection was lost. Its changes are in the working tree: read what "
            f"is written in the task, look at `git diff` of its files and go on, do not begin anew."
        )
    return told


def log_name(started: datetime, task: Task) -> str:
    """The run's log file: its time, the place of the task and the task's label."""
    where, label = (NOT_A_FILE_NAME.sub("-", part) for part in (task.place, task.label))
    return f"{started:%Y%m%d-%H%M%S}-{where}-{label}.jsonl"


def run_activity(logs: Path, record: RunRecord) -> activity.Activity | None:
    """What the log of the run's agent (a resumed session's, after the gate) says of it; ``None`` — no log."""
    log = logs / (record.step_log or record.log)
    return activity.activity(log, record.provider) if log.exists() else None


@dataclass(frozen=True)
class RunnableJob:
    role: Role
    task: Task
    assignment: runners.Assignment
    access: runners.Access
    #: Why the role plays on this preset and not its own: the daemon's log tells it.
    note: str | None = None
    #: The runner on which the task's last run ended on a limit midway: this run goes on with its work.
    cut_by: str | None = None


@dataclass
class Run:
    """A run this daemon watches: the process of its current stage, and the lock of the lane it is in."""

    role: Role
    task: Task | None
    process: subprocess.Popen | None
    #: ``None`` — the run waits for a lane (``gate_lane.py``).
    lock: int | None
    record: RunRecord


def keep_awake(pid: int) -> None:
    """The machine does not doze off in the middle of a run, until the process *pid* ends."""
    command = host.awake_command(pid)
    try:
        subprocess.Popen(
            command, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
        )
    except FileNotFoundError:
        if host.is_mac():  # a Linux without it (a container, a server) does not doze off by itself
            say(f"no {command[0]}: the machine may fall asleep in the middle of a run")
    except OSError as error:
        say(f"{command[0]}: {error}")


def start_agent(command: list[str], log: Path, board: Board, access: runners.Access, lock: int) -> subprocess.Popen:
    board.logs.mkdir(parents=True, exist_ok=True)
    with log.open("wb") as out:
        process = subprocess.Popen(
            command, cwd=board.project_dir, stdin=subprocess.DEVNULL,
            stdout=out, stderr=subprocess.STDOUT, env=access.environment,
            # The run keeps the lock and lives on when the daemon is stopped.
            start_new_session=True, pass_fds=(lock,),
        )
    keep_awake(process.pid)
    return process


def launch(job: RunnableJob, lock: int, board: Board, strategy: Strategy) -> Run:
    role, task, assignment, access = job.role, job.task, job.assignment, job.access
    fingerprint = strategy.fingerprint(task.key) or ""
    prompt = role_prompt(role, task, board.rules, strategy.locator(task), job.cut_by)
    # Claude's session gets its id here, so that the test gate can go on with it; Codex's is read from its log.
    session = str(uuid.uuid4()) if assignment.provider == "claude" else None
    command = runners.command(assignment, access.executable, prompt, f"board {task.place} {task.label}", session)
    log = board.logs / log_name(datetime.now(), task)
    process = start_agent(command, log, board, access, lock)
    under = f" under {runners.account_name(access.account)}" if access.account not in (None, assignment.provider) else ""
    say(f"{task.place}: task {task.label} → {assignment.label}{under}, log {log.name}")
    if job.note:
        say(f"{role.title}: {job.note}")
    record = RunRecord(
        role=role.key, place=task.place, task=task.key, label=task.label, fingerprint=fingerprint,
        provider=assignment.provider, model=assignment.model, effort=assignment.effort,
        pid=process.pid, log=log.name, started=now(), lane=role.lane, number=task.number, session=session,
        gate=role.gate, epic=task.epic, epic_gate=role.epic_gate, gate_lane=role.gate_lane, account=access.account,
    )
    return Run(role, task, process, lock, record)


def finish(
    run: Run, stuck: dict[str, str], strategy: Strategy, limit: activity.LimitHit | None = None,
    background_stopped: bool = False, given_up: bool = False,
) -> RunRecord:
    """Release the run's lock and record how it ended; a task that did not move is marked skipped.

    *background_stopped*: Claude Code cut the run short, though its exit code says it went well.
    *given_up*: the run broke, and so did the task's runs before it, each after some work
    (``BREAKS_WITH_WORK`` in a row): the task is skipped like one that did not move.
    """
    if run.lock is not None:
        os.close(run.lock)
    record = run.record
    code = run.process.returncode if run.process is not None else None
    moved = strategy.fingerprint(record.task) != record.fingerprint
    place, label = record.place, record.label
    if background_stopped:
        say(f"{place}: task {label} — the run was cut short: the agent's background work did not finish in time")
    if limit is not None and limit.is_break and given_up:
        stuck[record.task] = record.fingerprint
        say(f"{place}: task {label} — the run broke {BREAKS_WITH_WORK} times in a row after work had begun "
            f"({break_words(limit)}) — skipping it until its file changes")
    elif limit is not None and limit.is_break:
        # Not the task's fault, whatever the runner said: the task waits for the runner or goes to the other one.
        name = runners.account_name(record.account_key)
        say(f"{place}: task {label} — the {name} run broke (code {code}): {break_words(limit)}; "
            f"the task stays in the queue, the next try after {reset_time(limit)}")
    elif limit is not None and limit.is_outage:
        # Not the task's fault either: the runner could not reach its API.
        name = runners.NAMES.get(record.provider, record.provider)
        say(f"{place}: task {label} — no connection to {name} (code {code}); the task stays in the queue, "
            f"the next try after {reset_time(limit)}")
    elif limit is not None:
        # Not the task's fault: it is taken again under a spare account, on the other runner, or once the window resets.
        reset = f", resets {reset_time(limit)}" if limit.resets_at else ""
        name = runners.account_name(record.account_key)
        say(f"{place}: task {label} — the {name} limit ran out (code {code}){reset}; the task stays in the queue")
    elif moved:
        say(f"{place}: task {label} — the run has ended (code {code})")
    else:
        stuck[record.task] = record.fingerprint
        say(f"{place}: task {label} did not move (code {code}) — skipping it until its file changes")
    return replace(record, finished=now(), exit_code=code, moved=moved)


def replaced(state: State, old: RunRecord, new: RunRecord) -> RunRecord:
    """Put the run's record of its next stage in place of *old* among the runs going."""
    state.runs[state.runs.index(old)] = new
    return new


def _note_cut(state: State, record: RunRecord, limited: activity.LimitHit | None,
              seen: activity.Activity | None) -> None:
    """A run whose agent did some work and then ended on a limit: the task's next run goes on with it."""
    if record.stage != AGENT:
        return
    if limited is not None and seen is not None and seen.tool_calls:
        state.cut[record.label] = record.provider
    elif limited is None:
        state.cut.pop(record.label, None)


def _note_break(state: State, record: RunRecord, limited: activity.LimitHit | None,
                seen: activity.Activity | None) -> bool:
    """Count the task's runs that broke after some work; whether this one is the last the task is given.

    A break before the agent did anything spent nothing on the task and is not counted; a run that
    ended with no limit, lost connection or break forgets the count.
    """
    if record.stage != AGENT:
        return False
    if limited is None:
        state.task_breaks.pop(record.label, None)
    elif limited.is_break and seen is not None and seen.tool_calls:
        times = state.task_breaks.get(record.label, 0) + 1
        if times >= BREAKS_WITH_WORK:
            state.task_breaks.pop(record.label, None)
            return True
        state.task_breaks[record.label] = times
    return False


def done(state: State, run: Run, stuck: dict[str, str], strategy: Strategy, watched: bool,
         limited: activity.LimitHit | None = None, seen: activity.Activity | None = None) -> None:
    """Record that *run* has ended, and how; *watched* — this daemon saw its last stage end."""
    record = run.record
    _note_cut(state, record, limited, seen)
    given_up = _note_break(state, record, limited, seen)
    if watched:
        state.last = finish(run, stuck, strategy, limited, bool(seen and seen.background_stopped), given_up)
    else:  # it ended while no daemon watched: nobody knows its exit code, and its task is not marked
        if limited is not None:
            say(f"{record.place}: task {record.label} — the run ended on a limit: "
                f"{limit_message(record.account_key, limited)}")
        if run.lock is not None:
            os.close(run.lock)
        state.last = replace(record, finished=now())
    state.runs.remove(record)


def ended_unseen(state: State, record: RunRecord, logs: Path) -> None:
    """Record that a run an earlier daemon started has ended."""
    seen = run_activity(logs, record)
    hit = seen.limit_hit if seen else None
    # Nobody saw whether the run moved its task, and its task is not marked: a break is not held against anyone.
    limited = with_reset(None if hit is not None and hit.is_break else hit)
    if limited is not None:
        say(f"{record.place}: task {record.label} — the run ended on a limit: "
            f"{limit_message(record.account_key, limited)}")
    remember_limit(state, record.account_key, limited)
    _note_cut(state, record, limited, seen)
    state.last = replace(record, finished=now())
    state.runs.remove(record)
