# SPDX-License-Identifier: MIT
# Copyright (c) 2026 alboro <alboro@users.noreply.github.com>

"""``status``: what the daemon is doing, what comes next, what waits for the owner."""

from __future__ import annotations

import subprocess
from collections.abc import Mapping
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from . import activity, queue, runners
from .daemon import BOARD_LOCK, DAEMON_LOCK, current_pause, is_held, pause_message
from .settings import Board, Role
from .state import RunRecord, load_state
from .strategy import Strategy, Task

#: How much of a task's «Ждёт владельца» ``status`` shows.
OWNER_WAIT_SHOWN = 90
#: How many tasks «Дальше по очереди» names.
QUEUE_SHOWN = 3
#: A line's label on a terminal: the run's and the owner's (when tasks wait) in colour, the others' bold.
RUN_LABEL, OWNER_LABEL, LABEL, PLAIN = "\033[1;36m", "\033[1;33m", "\033[1m", "\033[0m"


def unpushed(project_dir: Path, remote: str, branch: str) -> int | None:
    """Commits of *branch* not yet on *remote* (as last fetched), or ``None``."""
    try:
        done = subprocess.run(
            ["git", "rev-list", "--count", f"{remote}/{branch}..{branch}"],
            cwd=project_dir, capture_output=True, text=True,
        )
    except OSError:
        return None
    return int(done.stdout) if done.returncode == 0 else None


def _subscription_line(use: activity.SubscriptionUse) -> str:
    windows = (("5 часов", use.five_hour, use.five_hour_resets), ("неделю", use.seven_day, use.seven_day_resets))
    parts = []
    for window, used, resets in windows:
        if used is not None:
            reset = f" (сброс {datetime.fromtimestamp(resets):%d.%m %H:%M})" if resets else ""
            parts.append(f"за {window} израсходовано {round(used * 100)} %{reset}")
    return "Подписка Claude: " + ", ".join(parts)


def _since(iso: str) -> str:
    minutes = int((datetime.now() - datetime.fromisoformat(iso)).total_seconds() // 60)
    return f"{minutes // 60} ч {minutes % 60} мин" if minutes >= 60 else f"{minutes} мин"


def _run_name(record: RunRecord) -> str:
    return f"{record.place}, задача {record.label} ({record.provider} {record.model}/{record.effort})"


def _role_label(role: Role, assignment: runners.Assignment) -> str:
    fallback = assignment.quota_fallback
    quota = f" (при остатке за 5 ч < {fallback.below_percent} % — {fallback.assignment.label})" if fallback else ""
    return f"{role.title} — {assignment.label}{quota}"


def _shown_wait(task: Task) -> str:
    wait = task.owner_wait or "—"
    return wait if len(wait) <= OWNER_WAIT_SHOWN else wait[: OWNER_WAIT_SHOWN - 1].rstrip() + "…"


def _what_comes_next(
    board: Board, strategy: Strategy, assignments: Mapping[str, runners.Assignment],
    stuck: Mapping[str, str], running: RunRecord | None, pause: activity.LimitHit | None,
    ready: Mapping[str, runners.Readiness],
) -> str:
    waiting = []
    for role, task in queue.queue(board, strategy, stuck):
        if running is not None and task.key == running.task:
            continue
        assignment = assignments[role.key]
        fallback = assignment.quota_fallback if pause and pause.is_five_hour else None
        provider = fallback.assignment.provider if fallback else assignment.provider
        reason = "лимит Claude" if provider == "claude" and pause else ""
        if not ready[provider].access:
            reason = "раннер недоступен"
        waiting.append(f"{task.place}/{task.name}" + (f" ({reason})" if reason else ""))
        if len(waiting) == QUEUE_SHOWN:
            break
    return "Дальше по очереди: " + (", ".join(waiting) if waiting else "брать нечего")


def painted(lines: list[str]) -> list[str]:
    """*lines* for a terminal: the label of each top-level line stands out, «Прогон» and «Ждут владельца» most."""
    shown = []
    for line in lines:
        label, colon, rest = line.partition(": ")
        if not colon or line.startswith(" "):
            shown.append(line)
            continue
        paint = LABEL
        if label == "Прогон":
            paint = RUN_LABEL
        elif label == "Ждут владельца" and rest != "нет":
            paint = OWNER_LABEL
        shown.append(f"{paint}{label}:{PLAIN} {rest}")
    return shown


def status_lines(
    board: Board, strategy: Strategy, assignments: Mapping[str, runners.Assignment], agent_file: Path,
) -> list[str]:
    """The answer to «чем демон занят»."""
    logs = board.logs
    state = load_state(logs)
    lines = [f"Доска: {board.project}"]
    if is_held(logs, DAEMON_LOCK):
        lines.append(f"Демон: работает (pid {state.daemon_pid}, с {state.daemon_started})")
        assignments = state.assignments or assignments
    else:
        lines.append("Демон: не запущен")
    lines.append(
        "launchd: включён — демон поднимается после сбоя и при входе в систему"
        if agent_file.exists()
        else "launchd: выключен"
    )
    providers = dict.fromkeys(assignment.provider for assignment in assignments.values())
    if any(assignment.quota_fallback for assignment in assignments.values()):
        providers["codex"] = None
    ready = {provider: runners.check(provider, board.accounts, identify=True) for provider in providers}
    lines.extend(readiness.message for readiness in ready.values())
    lines.append("Роли: " + ", ".join(_role_label(role, assignments[role.key]) for role in board.queue_roles))
    pause = current_pause(state)
    if pause is not None:
        lines.append(pause_message(pause))

    busy = is_held(logs, BOARD_LOCK)
    use: activity.SubscriptionUse | None = None
    running = state.run if busy else None
    if busy and running is None:
        lines.append("Прогон: доска занята, но демон не записал чем")
    elif running is None:
        lines.append("Прогон: нет")
    else:
        lines.append(f"Прогон: {_run_name(running)}, идёт {_since(running.started)}, журнал {running.log}")
        if (logs / running.log).exists():
            now = activity.activity(logs / running.log, running.provider)
            use = now.subscription
            lines.append(f"  вызовов инструментов: {now.tool_calls}; последний — {now.last_tool or 'нет'}")
            if now.last_text:
                lines.append(f"  последние слова: «{now.last_text}»")

    last = state.last
    if not busy and state.run is not None:  # it ended while no daemon watched it
        last = replace(state.run, finished="пока демон был выключен")
    if last is not None:
        if last.moved is None:  # nobody compared the task: does it still look as the run found it?
            last = replace(last, moved=strategy.fingerprint(last.task) != last.fingerprint)
        moved = {True: "задача сдвинулась", False: "задача не сдвинулась"}
        ended = activity.activity(logs / last.log, last.provider) if (logs / last.log).exists() else None
        price = f", по ценам API ≈ ${ended.cost_usd:.2f}" if ended and ended.cost_usd is not None else ""
        use = use or (ended.subscription if ended else None)
        code = f", код {last.exit_code}" if last.exit_code is not None else ""
        lines.append(f"Прошлый прогон: {_run_name(last)}, закончен {last.finished}{code}, {moved[last.moved]}{price}")
        if ended and ended.result:
            lines.append(f"  итог: «{ended.result}»")

    for key in state.stuck:
        lines.append(f"Пропущена, пока файл не изменится: {key}")

    lines.append(_what_comes_next(board, strategy, assignments, state.stuck, running, pause, ready))
    owner = queue.waiting_for_owner(board, strategy)
    lines.append(f"Ждут владельца: {len(owner) or 'нет'}")
    lines.extend(f"  {task.place}/{task.name} — {_shown_wait(task)}" for _, task in owner)

    if use is not None:
        lines.append(_subscription_line(use))

    ahead = unpushed(board.project_dir, board.remote, board.branch)
    if ahead:
        lines.append(f"Не запушено коммитов в {board.branch}: {ahead}")
    return lines
