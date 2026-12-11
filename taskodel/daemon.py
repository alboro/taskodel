# SPDX-License-Identifier: MIT
# Copyright (c) 2026 alboro <alboro@users.noreply.github.com>

"""The daemon: a fresh Claude Code or Codex session for each task of a project's board.

Every ``interval`` seconds, when no run is going, the daemon takes the next task of the
board (``queue.py``) and starts one agent on it. One run at a time on a project: the run
holds the project's lock (``flock``) until it exits, even when the daemon is stopped or
restarted. A task that did not change in its run is skipped until somebody changes it, also
across restarts (``state.json``). Projects do not know of each other: each has its own
logs folder, its own lock and its own daemon.
"""

from __future__ import annotations

import fcntl
import os
import re
import signal
import subprocess
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path

from . import activity, board_command, queue, runners
from .settings import Board, Role
from .state import RunRecord, State, load_state, now, save_state, stuck_to_keep
from .strategy import Strategy, Task

BOARD_LOCK = "board"
DAEMON_LOCK = "daemon"
#: How long after the subscription window resets the daemon takes Claude's tasks again.
RESUME_MARGIN_SECONDS = 60
NOT_A_FILE_NAME = re.compile(r"[^\w.\-]")


def say(message: str) -> None:
    print(f"{datetime.now():%H:%M:%S} {message}", flush=True)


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


# ---------------------------------------------------------------- the subscription limit


def limit_hit(logs: Path, record: RunRecord) -> activity.LimitHit | None:
    """Claude's exhausted subscription window and its reset, if the log reported a limit."""
    log = logs / record.log
    return activity.activity(log).limit_hit if record.provider == "claude" and log.exists() else None


def current_pause(state: State) -> activity.LimitHit | None:
    if state.paused_until is None or time.time() >= state.paused_until + RESUME_MARGIN_SECONDS:
        return None
    return activity.LimitHit(state.paused_until, state.paused_window)


def pause_message(pause: activity.LimitHit) -> str:
    return f"Лимит подписки Claude кончился — её очередь ждёт до {datetime.fromtimestamp(pause.resets_at):%d.%m %H:%M}"


def _remember_limit(state: State, hit: activity.LimitHit | None) -> None:
    if hit and hit.resets_at:
        state.paused_until, state.paused_window = hit.resets_at, hit.window


# ---------------------------------------------------------------- choosing what to run


@dataclass(frozen=True)
class RunnableJob:
    role: Role
    task: Task
    assignment: runners.Assignment
    access: runners.Access
    quota_note: str | None = None


@dataclass
class Run:
    role: Role
    task: Task
    process: subprocess.Popen
    lock: int
    record: RunRecord


def _ready(
    provider: runners.Provider, readiness: dict[runners.Provider, runners.Readiness], board: Board,
) -> runners.Access | None:
    if provider not in readiness:
        readiness[provider] = runners.check(provider, board.accounts)
    return readiness[provider].access


def _quota_selection(
    assignment: runners.Assignment, claude: runners.Access | None, claude_pause: activity.LimitHit | None,
) -> tuple[runners.Assignment, str | None]:
    """Claude's role plays on Codex when what is left of the five-hour window is below the role's threshold."""
    fallback = assignment.quota_fallback
    if fallback is None:
        return assignment, None
    if claude_pause and claude_pause.is_five_hour:
        return fallback.assignment, "5-часовой лимит Claude исчерпан"
    if claude is None:
        return assignment, None
    quota = activity.probe_claude_quota(assignment.model, claude)
    if quota.below(fallback.below_percent):
        return fallback.assignment, f"остаток 5-часового лимита Claude {quota.remaining_percent:g} % < {fallback.below_percent} %"
    if quota.remaining_percent is None:
        return assignment, "Claude не сообщил остаток 5-часового лимита, используется выбранная модель"
    return assignment, None


def runnable_job(
    board: Board, strategy: Strategy, stuck: Mapping[str, str], assignments: Mapping[str, runners.Assignment],
    readiness: dict[runners.Provider, runners.Readiness], *, claude_pause: activity.LimitHit | None = None,
) -> RunnableJob | None:
    """The first task, role by role from the end of the board, whose runner is ready to take it."""
    for role in board.queue_roles:
        task = queue.next_task(board, strategy, role, stuck)
        if task is None:
            continue
        assignment = assignments[role.key]
        primary = _ready(assignment.provider, readiness, board)
        selected, note = _quota_selection(assignment, primary, claude_pause)
        if (access := _ready(selected.provider, readiness, board)) is not None:
            return RunnableJob(role, task, selected, access, note)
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
    if job.quota_note:
        say(f"{role.title}: {job.quota_note}")
    record = RunRecord(
        role=role.key, place=task.place, task=task.key, label=task.label, fingerprint=fingerprint,
        provider=assignment.provider, model=assignment.model, effort=assignment.effort,
        pid=process.pid, log=log.name, started=now(),
    )
    return Run(role, task, process, lock, record)


def finish(
    run: Run, stuck: dict[str, str], strategy: Strategy, limit: activity.LimitHit | None = None,
) -> RunRecord:
    """Release the run's lock and record how it ended; a task that did not move is marked skipped."""
    os.close(run.lock)
    code = run.process.returncode
    fingerprint = strategy.fingerprint(run.task.key)
    moved = fingerprint != run.record.fingerprint
    place, label = run.task.place, run.task.label
    if limit is not None:
        # Not the task's fault: it is taken again once the window resets.
        reset = f", сброс до {datetime.fromtimestamp(limit.resets_at):%d.%m %H:%M}" if limit.resets_at else ""
        say(f"{place}: задача {label} — кончился лимит подписки (код {code}){reset}")
    elif moved:
        say(f"{place}: задача {label} — прогон закончен (код {code})")
    else:
        stuck[run.task.key] = run.record.fingerprint
        say(f"{place}: задача {label} не сдвинулась (код {code}) — пропускаю, пока её файл не изменится")
    return replace(run.record, finished=now(), exit_code=code, moved=moved)


# ---------------------------------------------------------------- the loop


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
    run: Run | None = None
    last_failures: dict[runners.Provider, str] = {}
    try:
        while True:
            if run is not None and run.process.poll() is not None:
                limited = limit_hit(logs, run.record)
                state.last, state.run, run = finish(run, stuck, strategy, limited), None, None
                _remember_limit(state, limited)
            elif run is None and state.run is not None and not is_held(logs, BOARD_LOCK):
                # The run an earlier daemon started has ended.
                limited = limit_hit(logs, state.run)
                state.last, state.run = replace(state.run, finished=now()), None
                _remember_limit(state, limited)
            pause = current_pause(state)
            if state.paused_until is not None and pause is None:
                say("лимит подписки Claude сброшен — снова беру её задачи")
                state.paused_until = state.paused_window = None
            free = run is None and state.run is None
            if free and (lock := try_lock(logs)) is not None:
                try:
                    readiness: dict[runners.Provider, runners.Readiness] = {}
                    if pause is not None:
                        readiness["claude"] = runners.Readiness(pause_message(pause))
                    job = runnable_job(board, strategy, stuck, assignments, readiness, claude_pause=pause)
                    failures = {provider: ready.message for provider, ready in readiness.items() if ready.access is None}
                    for provider, message in failures.items():
                        if last_failures.get(provider) != message:
                            say(message)
                    last_failures = failures
                    if job is not None:
                        run = launch(job, lock, board, strategy)
                        state.run = run.record
                except OSError as error:
                    say(f"прогон не запустился ({error})")
                    if once:
                        return 1
                finally:
                    if run is None:
                        os.close(lock)
            state.stuck = stuck_to_keep(stuck, strategy)
            save_state(logs, state)
            if once:
                if run is not None:
                    run.process.wait()
                    limited = limit_hit(logs, run.record)
                    state.last, state.run = finish(run, stuck, strategy, limited), None
                    _remember_limit(state, limited)
                return 0
            time.sleep(interval)
    except KeyboardInterrupt:
        say(f"демон остановлен; {f'задача {state.run.label} доработает' if state.run else 'прогонов нет'}")
        return 0
    finally:
        signal.signal(signal.SIGTERM, previous)
        state.daemon_pid = state.daemon_started = None
        state.assignments = {}
        state.stuck = stuck_to_keep(stuck, strategy)
        save_state(logs, state)
        os.close(daemon_lock)
