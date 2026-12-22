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
role plays on its preset of the other runner meanwhile. Nor is a run that could not reach
its runner's API (no network, a server error): the runner rests ``OUTAGE_REST_SECONDS``. Projects do not know of each
other: each has its own logs folder, its own locks and its own daemon.
"""

from __future__ import annotations

import os
import re
import signal
import subprocess
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path

from . import activity, board_command, queue, runners
from .locks import DAEMON_LOCK, is_held, lane_lock, try_lock
from .settings import Board, Role
from .state import RunRecord, State, load_state, now, save_state, stuck_to_keep
from .strategy import Strategy, Task

#: How long after a runner's subscription window resets the daemon gives it tasks again.
RESUME_MARGIN_SECONDS = 60
#: How long a runner rests after a limit whose reset it did not name («try again later»).
UNKNOWN_RESET_SECONDS = 30 * 60
#: How long a runner rests after a run that could not reach its API (``activity.OUTAGE_WINDOW``).
OUTAGE_REST_SECONDS = 5 * 60
NOT_A_FILE_NAME = re.compile(r"[^\w.\-]")


def say(message: str) -> None:
    print(f"{datetime.now():%H:%M:%S} {message}", flush=True)


def in_flight(task: Task, running: Sequence[RunRecord]) -> bool:
    """Whether a run is busy with *task*: a run moves its task on (or back) before it ends."""
    return any(task.key == record.task or task.label == record.label for record in running)


def role_prompt(role: Role, task: Task, rules: Sequence[str], locator: str) -> str:
    """What the agent is told: its role, where the rules are and which task is its own."""
    where = ", ".join(f"`{rule}`" for rule in rules)
    return (
        f"Ты — {role.title} на доске задач, колонка `{task.place}`. Прочти {where}: "
        f"общие правила и раздел «{role.section}». Твоя задача — `{locator}`; её выбрал демон "
        f"доски, другие задачи не бери. Сделай по ней работу своей роли и перенеси её по правилам доски."
    )


def log_name(started: datetime, task: Task) -> str:
    """The run's log file: its time, the place of the task and the task's label."""
    where, label = (NOT_A_FILE_NAME.sub("-", part) for part in (task.place, task.label))
    return f"{started:%Y%m%d-%H%M%S}-{where}-{label}.jsonl"


# ---------------------------------------------------------------- the subscription limits


def run_activity(logs: Path, record: RunRecord) -> activity.Activity | None:
    """What the run's log says of it; ``None`` — there is no log."""
    log = logs / record.log
    return activity.activity(log, record.provider) if log.exists() else None


def limit_hit(logs: Path, record: RunRecord) -> activity.LimitHit | None:
    """The limit the run ran into, Claude's or Codex's, with its reset when the log names one."""
    seen = run_activity(logs, record)
    return seen.limit_hit if seen else None


def with_reset(hit: activity.LimitHit | None) -> activity.LimitHit | None:
    """*hit* with a reset: a runner that did not name one rests for ``UNKNOWN_RESET_SECONDS``;
    one that could not reach its API, for ``OUTAGE_REST_SECONDS``."""
    if hit is not None and hit.is_outage:
        return replace(hit, resets_at=int(time.time()) + OUTAGE_REST_SECONDS)
    if hit is None or hit.resets_at:
        return hit
    return replace(hit, resets_at=int(time.time()) + UNKNOWN_RESET_SECONDS)


def active_limits(limits: Mapping[str, activity.LimitHit], moment: float) -> dict[str, activity.LimitHit]:
    """The runners whose window has not reset by *moment* (with ``RESUME_MARGIN_SECONDS``)."""
    return {provider: hit for provider, hit in limits.items() if moment < hit.resets_at + RESUME_MARGIN_SECONDS}


def reset_time(hit: activity.LimitHit) -> str:
    return f"{datetime.fromtimestamp(hit.resets_at):%d.%m %H:%M}"


def limit_message(provider: str, hit: activity.LimitHit) -> str:
    name = runners.NAMES.get(provider, provider)
    if hit.is_outage:
        return f"нет связи с {name}, следующая попытка после {reset_time(hit)}"
    return f"лимит {name} исчерпан до {reset_time(hit)}"


def _remember_limit(state: State, provider: str, hit: activity.LimitHit | None) -> None:
    if hit is not None and hit.resets_at:
        state.limits[provider] = hit


def _forget_reset_limits(state: State) -> None:
    for provider, hit in list(state.limits.items()):
        if time.time() >= hit.resets_at + RESUME_MARGIN_SECONDS:
            del state.limits[provider]
            name = runners.NAMES.get(provider, provider)
            say(f"{name}: пробую снова после сбоя связи" if hit.is_outage else f"лимит {name} сброшен — снова даю ему задачи")


@dataclass
class Availability:
    """What one pass of the daemon knows of the runners: which is ready and whose subscription is spent."""

    board: Board
    #: The state's limits, already without those that have reset; a limit learned here is kept in them.
    limits: dict[str, activity.LimitHit]
    readiness: dict[runners.Provider, runners.Readiness] = field(default_factory=dict)
    codex_looked: bool = False

    def limit(self, provider: runners.Provider) -> activity.LimitHit | None:
        if provider == "codex" and not self.codex_looked and "codex" not in self.limits:
            # Codex's own session log may already tell that its window is spent.
            self.codex_looked = True
            seen = activity.codex_use(self.board.accounts.codex_home)
            learned = seen.limit(time.time()) if seen else None
            if learned is not None:
                self.limits["codex"] = learned
                say(f"{limit_message('codex', learned)} (по журналу его последней сессии)")
        return self.limits.get(provider)

    def access(self, provider: runners.Provider) -> runners.Access | None:
        """How to run *provider* now; ``None`` — its subscription is spent, or it is not ready."""
        if self.limit(provider) is not None:
            return None
        if provider not in self.readiness:
            self.readiness[provider] = runners.check(provider, self.board.accounts)
        return self.readiness[provider].access

    def why_not(self, provider: runners.Provider) -> str:
        hit = self.limit(provider)
        if hit is not None:
            return limit_message(provider, hit)
        ready = self.readiness.get(provider)
        return ready.message if ready else f"{runners.NAMES.get(provider, provider)} недоступен"


# ---------------------------------------------------------------- choosing what to run


@dataclass(frozen=True)
class RunnableJob:
    role: Role
    task: Task
    assignment: runners.Assignment
    access: runners.Access
    #: Why the role plays on this preset and not its own: the daemon's log tells it.
    note: str | None = None


@dataclass
class Run:
    role: Role
    task: Task
    process: subprocess.Popen
    lock: int
    record: RunRecord


def selection(
    assignment: runners.Assignment, available: Availability,
) -> tuple[runners.Assignment, runners.Access, str | None] | None:
    """Who plays the role now, how to run it and why it is not the role's own preset.

    The role's own preset, while its runner is ready and its subscription not spent; else the
    role's preset on the other runner (``standby``), if that one can. ``None`` — neither can
    now: the task waits for whichever comes back first. The quota switch: with both at hand,
    Claude's role plays on Codex when little is left of Claude's five-hour window.
    """
    standby = assignment.standby
    own = available.access(assignment.provider)
    if own is None:
        other = available.access(standby.provider) if standby is not None else None
        if other is None:
            return None
        return standby, other, f"{available.why_not(assignment.provider)} — играет {standby.label}"
    fallback = assignment.quota_fallback
    if fallback is None or standby is None or (other := available.access(standby.provider)) is None:
        return assignment, own, None
    quota = activity.probe_claude_quota(assignment.model, own)
    if quota.below(fallback.below_percent):
        left = f"{quota.remaining_percent:g} % < {fallback.below_percent} %"
        return standby, other, f"остаток 5-часового лимита Claude {left}"
    if quota.remaining_percent is None:
        return assignment, own, "Claude не сообщил остаток 5-часового лимита, используется выбранная модель"
    return assignment, own, None


def runnable_job(
    board: Board, strategy: Strategy, stuck: Mapping[str, str], assignments: Mapping[str, runners.Assignment],
    readiness: dict[runners.Provider, runners.Readiness], *, limits: dict[str, activity.LimitHit] | None = None,
    lane: str | None = None, running: Sequence[RunRecord] = (),
) -> RunnableJob | None:
    """The first task, role by role from the end of the board, that one of its role's runners can take now.

    Only the roles of *lane*, when it is given; a task one of the runs *running* is busy with is passed over.
    """
    available = Availability(board, limits if limits is not None else {}, readiness)
    for role in board.queue_roles:
        if lane is not None and role.lane != lane:
            continue
        task = next((task for task in queue.takeable(board, strategy, role, stuck) if not in_flight(task, running)),
                    None)
        if task is None:
            continue
        chosen = selection(assignments[role.key], available)
        if chosen is not None:
            assignment, access, note = chosen
            return RunnableJob(role, task, assignment, access, note)
    return None


# ---------------------------------------------------------------- a run


def launch(job: RunnableJob, lock: int, board: Board, strategy: Strategy) -> Run:
    role, task, assignment, access = job.role, job.task, job.assignment, job.access
    fingerprint = strategy.fingerprint(task.key) or ""
    prompt = role_prompt(role, task, board.rules, strategy.locator(task))
    command = runners.command(assignment, access.executable, prompt, f"board {task.place} {task.label}")
    board.logs.mkdir(parents=True, exist_ok=True)
    log = board.logs / log_name(datetime.now(), task)
    with log.open("wb") as out:
        process = subprocess.Popen(
            command, cwd=board.project_dir, stdin=subprocess.DEVNULL,
            stdout=out, stderr=subprocess.STDOUT, env=access.environment,
            # The run keeps the lock and lives on when the daemon is stopped.
            start_new_session=True, pass_fds=(lock,),
        )
    # The Mac does not doze off in the middle of a run; caffeinate ends with it.
    try:
        subprocess.Popen(
            ["caffeinate", "-i", "-w", str(process.pid)], stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
        )
    except OSError as error:
        say(f"caffeinate: {error}")
    say(f"{task.place}: задача {task.label} → {assignment.label}, журнал {log.name}")
    if job.note:
        say(f"{role.title}: {job.note}")
    record = RunRecord(
        role=role.key, place=task.place, task=task.key, label=task.label, fingerprint=fingerprint,
        provider=assignment.provider, model=assignment.model, effort=assignment.effort,
        pid=process.pid, log=log.name, started=now(), lane=role.lane,
    )
    return Run(role, task, process, lock, record)


def finish(
    run: Run, stuck: dict[str, str], strategy: Strategy, limit: activity.LimitHit | None = None,
    background_stopped: bool = False,
) -> RunRecord:
    """Release the run's lock and record how it ended; a task that did not move is marked skipped.

    *background_stopped*: Claude Code cut the run short, though its exit code says it went well.
    """
    os.close(run.lock)
    code = run.process.returncode
    fingerprint = strategy.fingerprint(run.task.key)
    moved = fingerprint != run.record.fingerprint
    place, label = run.task.place, run.task.label
    if background_stopped:
        say(f"{place}: задача {label} — прогон оборван: фоновая работа агента не закончилась в срок")
    if limit is not None and limit.is_outage:
        # Not the task's fault either: the runner could not reach its API.
        name = runners.NAMES.get(run.record.provider, run.record.provider)
        say(f"{place}: задача {label} — нет связи с {name} (код {code}); задача остаётся в очереди, "
            f"следующая попытка после {reset_time(limit)}")
    elif limit is not None:
        # Not the task's fault: it is taken again on the other runner, or once the window resets.
        reset = f", сброс до {reset_time(limit)}" if limit.resets_at else ""
        name = runners.NAMES.get(run.record.provider, run.record.provider)
        say(f"{place}: задача {label} — кончился лимит {name} (код {code}){reset}; задача остаётся в очереди")
    elif moved:
        say(f"{place}: задача {label} — прогон закончен (код {code})")
    else:
        stuck[run.task.key] = run.record.fingerprint
        say(f"{place}: задача {label} не сдвинулась (код {code}) — пропускаю, пока её файл не изменится")
    return replace(run.record, finished=now(), exit_code=code, moved=moved)


# ---------------------------------------------------------------- the loop


def _ended(state: State, run: Run, stuck: dict[str, str], strategy: Strategy, logs: Path) -> None:
    """Record that this daemon's *run* has ended: the last run, and its runner's limit if it ran out of it."""
    seen = run_activity(logs, run.record)
    limited = with_reset(seen.limit_hit if seen else None)
    state.last = finish(run, stuck, strategy, limited, bool(seen and seen.background_stopped))
    state.runs.remove(run.record)
    _remember_limit(state, state.last.provider, limited)


def _ended_unseen(state: State, record: RunRecord, logs: Path) -> None:
    """Record that a run an earlier daemon started has ended."""
    limited = with_reset(limit_hit(logs, record))
    if limited is not None:
        say(f"{record.place}: задача {record.label} — прогон кончился на лимите: "
            f"{limit_message(record.provider, limited)}")
    _remember_limit(state, record.provider, limited)
    state.last = replace(record, finished=now())
    state.runs.remove(record)


def serve(
    board: Board, strategy: Strategy, assignments: Mapping[str, runners.Assignment], interval: int, once: bool,
) -> int:
    logs = board.logs
    daemon_lock = try_lock(logs, DAEMON_LOCK)
    if daemon_lock is None:
        say(f"демон уже запущен — что он делает: {board_command('status')}")
        return 0
    # launchd stops a job with SIGTERM: end the same way as Ctrl-C.
    previous = signal.signal(signal.SIGTERM, signal.default_int_handler)
    state = load_state(logs)
    state.daemon_pid, state.daemon_started = os.getpid(), now()
    state.assignments = dict(assignments)
    stuck = dict(state.stuck)
    #: Lane → the run this daemon started in it.
    runs: dict[str, Run] = {}
    last_failures: dict[runners.Provider, str] = {}
    try:
        while True:
            for lane, run in list(runs.items()):
                if run.process.poll() is not None:
                    _ended(state, runs.pop(lane), stuck, strategy, logs)
            for record in list(state.runs):
                if record.lane not in runs and not is_held(logs, lane_lock(record.lane)):
                    _ended_unseen(state, record, logs)
            _forget_reset_limits(state)
            readiness: dict[runners.Provider, runners.Readiness] = {}
            for lane in board.lanes:
                # --once takes one task in all.
                if (once and runs) or any(record.lane == lane for record in state.runs):
                    continue
                lock = try_lock(logs, lane_lock(lane))
                if lock is None:
                    continue
                try:
                    # A task whose run has just run out of its runner is taken again at once on the other one.
                    job = runnable_job(board, strategy, stuck, assignments, readiness, limits=state.limits,
                                       lane=lane, running=state.runs)
                    if job is not None:
                        runs[lane] = launch(job, lock, board, strategy)
                        state.runs.append(runs[lane].record)
                except OSError as error:
                    say(f"прогон не запустился ({error})")
                    if once:
                        return 1
                finally:
                    if lane not in runs:
                        os.close(lock)
            failures = {provider: ready.message for provider, ready in readiness.items() if ready.access is None}
            for provider, message in failures.items():
                if last_failures.get(provider) != message:
                    say(message)
            last_failures = failures
            state.stuck = stuck_to_keep(stuck, strategy)
            save_state(logs, state)
            if once:
                for lane, run in list(runs.items()):
                    run.process.wait()
                    _ended(state, runs.pop(lane), stuck, strategy, logs)
                return 0
            time.sleep(interval)
    except KeyboardInterrupt:
        going = ", ".join(record.label for record in state.runs)
        left = f"задача {going} доработает" if len(state.runs) == 1 else f"задачи {going} доработают"
        say(f"демон остановлен; {left if going else 'прогонов нет'}")
        return 0
    finally:
        signal.signal(signal.SIGTERM, previous)
        state.daemon_pid = state.daemon_started = None
        state.assignments = {}
        state.stuck = stuck_to_keep(stuck, strategy)
        save_state(logs, state)
        os.close(daemon_lock)
