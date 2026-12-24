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

from . import activity, runners, say
from .limits import break_words, limit_message, remember_limit, reset_time, with_reset
from .settings import Board, Role
from .state import RunRecord, State, now
from .strategy import Strategy, Task

NOT_A_FILE_NAME = re.compile(r"[^\w.\-]")
#: What the agent of a run does first; the test gate's stages follow it (``gate.py``).
AGENT = "agent"
#: How many runs of a task in a row may break after their agent had begun to work; then the task is skipped.
BREAKS_WITH_WORK = 3


def role_prompt(role: Role, task: Task, rules: Sequence[str], locator: str, cut_by: str | None = None) -> str:
    """What the agent is told: its role, where the rules are and which task is its own.

    *cut_by*: the runner on which the task's last run ended midway (a limit, a lost connection); this one
    goes on with its work.
    """
    where = ", ".join(f"`{rule}`" for rule in rules)
    told = (
        f"Ты — {role.title} на доске задач, колонка `{task.place}`. Прочти {where}: "
        f"общие правила и раздел «{role.section}». Твоя задача — `{locator}`; её выбрал демон "
        f"доски, другие задачи не бери. Сделай по ней работу своей роли и перенеси её по правилам доски."
    )
    if cut_by:
        told += (
            f" Прошлый прогон этой задачи ({runners.NAMES.get(cut_by, cut_by)}) оборвался посреди работы: кончился "
            f"лимит или пропала связь. Его правки — в рабочем дереве: прочти, что записано в задаче, посмотри "
            f"`git diff` по её файлам и продолжи, а не начинай заново."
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
    """A run this daemon watches: the process of its current stage, and the lane lock it holds to the end."""

    role: Role
    task: Task | None
    process: subprocess.Popen | None
    lock: int
    record: RunRecord


def keep_awake(pid: int) -> None:
    """The Mac does not doze off in the middle of a run; caffeinate ends with the process *pid*."""
    try:
        subprocess.Popen(
            ["caffeinate", "-i", "-w", str(pid)], stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
        )
    except OSError as error:
        say(f"caffeinate: {error}")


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
    say(f"{task.place}: задача {task.label} → {assignment.label}, журнал {log.name}")
    if job.note:
        say(f"{role.title}: {job.note}")
    record = RunRecord(
        role=role.key, place=task.place, task=task.key, label=task.label, fingerprint=fingerprint,
        provider=assignment.provider, model=assignment.model, effort=assignment.effort,
        pid=process.pid, log=log.name, started=now(), lane=role.lane, number=task.number, session=session,
        gate=role.gate,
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
    os.close(run.lock)
    record = run.record
    code = run.process.returncode if run.process is not None else None
    moved = strategy.fingerprint(record.task) != record.fingerprint
    place, label = record.place, record.label
    if background_stopped:
        say(f"{place}: задача {label} — прогон оборван: фоновая работа агента не закончилась в срок")
    if limit is not None and limit.is_break and given_up:
        stuck[record.task] = record.fingerprint
        say(f"{place}: задача {label} — прогон оборвался {BREAKS_WITH_WORK} раза подряд после начатой работы "
            f"({break_words(limit)}) — пропускаю, пока её файл не изменится")
    elif limit is not None and limit.is_break:
        # Not the task's fault, whatever the runner said: the task waits for the runner or goes to the other one.
        name = runners.NAMES.get(record.provider, record.provider)
        say(f"{place}: задача {label} — прогон {name} оборвался (код {code}): {break_words(limit)}; "
            f"задача остаётся в очереди, следующая попытка после {reset_time(limit)}")
    elif limit is not None and limit.is_outage:
        # Not the task's fault either: the runner could not reach its API.
        name = runners.NAMES.get(record.provider, record.provider)
        say(f"{place}: задача {label} — нет связи с {name} (код {code}); задача остаётся в очереди, "
            f"следующая попытка после {reset_time(limit)}")
    elif limit is not None:
        # Not the task's fault: it is taken again on the other runner, or once the window resets.
        reset = f", сброс до {reset_time(limit)}" if limit.resets_at else ""
        name = runners.NAMES.get(record.provider, record.provider)
        say(f"{place}: задача {label} — кончился лимит {name} (код {code}){reset}; задача остаётся в очереди")
    elif moved:
        say(f"{place}: задача {label} — прогон закончен (код {code})")
    else:
        stuck[record.task] = record.fingerprint
        say(f"{place}: задача {label} не сдвинулась (код {code}) — пропускаю, пока её файл не изменится")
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
            say(f"{record.place}: задача {record.label} — прогон кончился на лимите: "
                f"{limit_message(record.provider, limited)}")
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
        say(f"{record.place}: задача {record.label} — прогон кончился на лимите: "
            f"{limit_message(record.provider, limited)}")
    remember_limit(state, record.provider, limited)
    _note_cut(state, record, limited, seen)
    state.last = replace(record, finished=now())
    state.runs.remove(record)
