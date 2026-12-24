# SPDX-License-Identifier: MIT
# Copyright (c) 2026 alboro <alboro@users.noreply.github.com>

"""``status``: what the daemon is doing, what comes next, what waits for the owner."""

from __future__ import annotations

import subprocess
import time
from collections.abc import Mapping
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from . import activity, board_command, gate, queue, runners
from .daemon import in_flight
from .limits import active_limits, break_words, reset_time
from .locks import DAEMON_LOCK, held_lanes, is_held
from .settings import BACKLOG, DONE, Board, Role
from .state import RunRecord, load_state
from .strategy import Strategy, Task

#: How much of what a task waits for from the owner ``status`` shows.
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


def _subscription_parts(use: activity.SubscriptionUse, since: float = 0) -> list[str]:
    """How much of each window is spent; a window that has reset by *since* (when given) is left out."""
    windows = (("5 часов", use.five_hour, use.five_hour_resets), ("неделю", use.seven_day, use.seven_day_resets))
    parts = []
    for window, used, resets in windows:
        if used is not None and not (since and resets <= since):
            reset = f" (сброс {datetime.fromtimestamp(resets):%d.%m %H:%M})" if resets else ""
            parts.append(f"за {window} израсходовано {round(used * 100)} %{reset}")
    return parts


def _subscription_line(use: activity.SubscriptionUse) -> str:
    return "Подписка Claude: " + ", ".join(_subscription_parts(use))


def _codex_use_line(seen: activity.CodexUse, moment: float) -> str | None:
    """Codex's windows as its last session saw them; ``None`` — every one of them has reset since."""
    parts = _subscription_parts(seen.use, since=moment)
    when = f"{datetime.fromtimestamp(seen.seen_at):%d.%m %H:%M}"
    return f"Подписка Codex (по сессии {when}): " + ", ".join(parts) if parts else None


def _limits_line(providers: list[str], limits: Mapping[str, activity.LimitHit]) -> str:
    """Whose subscription is spent and until when, for each runner the daemon's roles may play on."""
    parts = []
    for provider in providers:
        hit = limits.get(provider)
        if hit is None:
            told = "не исчерпан"
        elif hit.is_break:
            told = f"прогон оборвался, пробую снова после {reset_time(hit)} ({break_words(hit)})"
        else:
            told = f"нет связи до {reset_time(hit)}" if hit.is_outage else f"исчерпан до {reset_time(hit)}"
        parts.append(f"{runners.NAMES.get(provider, provider)} — {told}")
    return "Лимиты: " + ", ".join(parts)


def _since(iso: str) -> str:
    minutes = int((datetime.now() - datetime.fromisoformat(iso)).total_seconds() // 60)
    return f"{minutes // 60} ч {minutes % 60} мин" if minutes >= 60 else f"{minutes} мин"


def _run_name(record: RunRecord) -> str:
    return f"{record.place}, задача {record.label} ({record.provider} {record.model}/{record.effort})"


def _quota_words(fallback: runners.QuotaFallback) -> str:
    """When the quota switch sends a Claude role to Codex: «при остатке за 5 ч < 20 % или за неделю < 10 %»."""
    windows = (("за 5 ч", fallback.below_percent), ("за неделю", fallback.week_below))
    return "при остатке " + " или ".join(f"{window} < {percent} %" for window, percent in windows if percent is not None)


def _role_label(role: Role, assignment: runners.Assignment) -> str:
    fallback, standby = assignment.quota_fallback, assignment.standby
    if standby is not None:
        quota = f", он же {_quota_words(fallback)}" if fallback else ""
        extra = f" (запасной — {standby.label}{quota})"
    elif fallback is not None:  # what a daemon of an earlier version recorded
        extra = f" ({_quota_words(fallback)} — {fallback.assignment.label})"
    else:
        extra = ""
    return f"{role.title} — {assignment.label}{extra}"


def _lanes_line(board: Board) -> str:
    """Which roles wait for each other: one run at a time in a lane, the lanes side by side."""
    return "Полосы: " + "; ".join(
        f"{lane} — {', '.join(role.title for role in board.queue_roles if role.lane == lane)}" for lane in board.lanes
    )


def _shown_wait(task: Task) -> str:
    wait = task.owner_wait or "—"
    return wait if len(wait) <= OWNER_WAIT_SHOWN else wait[: OWNER_WAIT_SHOWN - 1].rstrip() + "…"


def _waiting_reason(
    assignment: runners.Assignment, limits: Mapping[str, activity.LimitHit], ready: Mapping[str, runners.Readiness],
) -> str:
    """Why a task does not go to its role's own preset now, or ``""``; as the daemon chooses, but with no probe."""
    def can(provider: str) -> bool:
        return provider not in limits and bool(ready[provider].access)

    if can(assignment.provider):
        return ""
    standby = assignment.standby
    if standby is not None and can(standby.provider):
        return f"пойдёт на {runners.NAMES.get(standby.provider, standby.provider)}"
    spent = [limits[preset.provider] for preset in (assignment, standby) if preset and preset.provider in limits]
    if spent:
        first = min(spent, key=lambda hit: hit.resets_at)
        if first.is_break:
            return f"ждёт до {reset_time(first)}: прогон оборвался"
        return f"ждёт связи до {reset_time(first)}" if first.is_outage else f"ждёт сброса лимита до {reset_time(first)}"
    return "раннер недоступен"


def _what_comes_next(
    board: Board, strategy: Strategy, assignments: Mapping[str, runners.Assignment],
    stuck: Mapping[str, str], running: list[RunRecord], limits: Mapping[str, activity.LimitHit],
    ready: Mapping[str, runners.Readiness],
) -> str:
    waiting = []
    for role, task in queue.queue(board, strategy, stuck):
        if in_flight(task, running):
            continue
        reason = _waiting_reason(queue.assignment(board, role, task, assignments[role.key]), limits, ready)
        waiting.append(f"{task.place}/{task.name}" + (f" ({reason})" if reason else ""))
        if len(waiting) == QUEUE_SHOWN:
            break
    return "Дальше по очереди: " + (", ".join(waiting) if waiting else "брать нечего")


def _place_name(board: Board, strategy: Strategy, number: int) -> str:
    """Whose task *number* is now: the title of its role, or the board's end it lies in."""
    stage = strategy.where(number)
    if stage is None:
        return "нет на доске"
    return "бэклог" if stage == BACKLOG else board.role(stage).title


def _blocked_line(board: Board, strategy: Strategy, role: Role, task: Task, missing: tuple[int, ...]) -> str:
    """What *task* waits for: how far the others must come for its role, and where each of them is now."""
    target = role.deps_reached
    waits = "ждёт закрытия" if target == DONE else f"ждёт, пока до роли «{board.role(target).title}» дойдёт"
    others = ", ".join(f"{number} ({_place_name(board, strategy, number)})" for number in missing)
    return f"  {task.place}/{task.name} — {role.title} {waits}: {others}"


def _named_model_line(board: Board, task: Task, named: queue.NamedModels) -> str:
    """The presets a task names for its roles, with what they stand for, or why nobody takes the task."""
    if named.problem:
        where = "строке «Модель»" if task.old_header else "models"
        told = f"ОШИБКА в {where}, задачу не берут: {named.problem}"
    else:
        told = ", ".join(f"{board.role(key).title}: {preset} ({board.role(key).presets[preset].label})"
                         for key, preset in named.presets.items())
    return f"  {task.place}/{task.name} — {told}"


def _slips_and_old_headers(board: Board, strategy: Strategy) -> list[str]:
    """The tasks nobody takes for a slip in their header, and the tasks that have no header yet, place by place."""
    lines = []
    if faulty := queue.faulty(board, strategy):
        lines.append(f"Ошибка в шапке, задачу не берут: {len(faulty)}")
        lines.extend(f"  {task.place}/{task.name} — {task.fault}" for _, task in faulty)
    if old := queue.old_headers(board, strategy):
        lines.append(f"Старая шапка: {len(old)} (перенос — {board_command('migrate')})")
        for place in dict.fromkeys(task.place for _, task in old):
            lines.append(f"  {place}: {', '.join(task.label for _, task in old if task.place == place)}")
    return lines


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
    for assignment in assignments.values():
        if assignment.standby is not None:
            providers.setdefault(assignment.standby.provider)
    if any(assignment.quota_fallback for assignment in assignments.values()):
        providers.setdefault("codex")
    ready = {provider: runners.check(provider, board.accounts, identify=True) for provider in providers}
    lines.extend(readiness.message for readiness in ready.values())
    lines.append("Роли: " + ", ".join(_role_label(role, assignments[role.key]) for role in board.queue_roles))
    if len(board.lanes) > 1:
        lines.append(_lanes_line(board))
    moment = time.time()
    limits = active_limits(state.limits, moment)
    codex_seen = activity.codex_use(board.accounts.codex_home) if "codex" in providers else None
    if codex_seen is not None and "codex" not in limits and (learned := codex_seen.limit(moment)):
        limits["codex"] = learned
    lines.append(_limits_line([provider for provider in runners.PROVIDERS if provider in providers], limits))

    held = held_lanes(board, state.runs)
    use: activity.SubscriptionUse | None = None
    running = [record for record in state.runs if record.lane in held]
    if not held:
        lines.append("Прогон: нет")
    for lane in held:
        record = next((record for record in running if record.lane == lane), None)
        if record is None:
            busy = "доска занята" if len(board.lanes) == 1 else f"полоса {lane} занята"
            lines.append(f"Прогон: {busy}, но демон не записал чем")
            continue
        stage = f", {gate.STAGE_WORDS[record.stage]}" if record.stage in gate.STAGE_WORDS else ""
        log = record.step_log or record.log
        lines.append(f"Прогон: {_run_name(record)}{stage}, идёт {_since(record.started)}, журнал {log}")
        if record.stage == gate.GATE:
            lines.append(f"  шлюз: `{record.gate}`, попытка {record.fixes + 1} из {gate.FIX_TRIES + 1}")
        elif (logs / log).exists():
            now = activity.activity(logs / log, record.provider)
            use = use or now.subscription
            lines.append(f"  вызовов инструментов: {now.tool_calls}; последний — {now.last_tool or 'нет'}")
            if now.last_text:
                lines.append(f"  последние слова: «{now.last_text}»")

    last = state.last
    unseen = [record for record in state.runs if record.lane not in held]
    if unseen:  # it ended while no daemon watched it
        last = replace(max(unseen, key=lambda record: record.started), finished="пока демон был выключен")
    if last is not None:
        if last.moved is None:  # nobody compared the task: does it still look as the run found it?
            last = replace(last, moved=strategy.fingerprint(last.task) != last.fingerprint)
        moved = {True: "задача сдвинулась", False: "задача не сдвинулась"}
        # The words of its last session: the agent's, or those of the session the gate went on with.
        said = last.step_log if last.step_log and last.step_log.endswith(".jsonl") else last.log
        ended = activity.activity(logs / said, last.provider) if (logs / said).exists() else None
        price = f", по ценам API ≈ ${ended.cost_usd:.2f}" if ended and ended.cost_usd is not None else ""
        use = use or (ended.subscription if ended else None)
        code = f", код {last.exit_code}" if last.exit_code is not None else ""
        cut = ", оборван: фоновая работа не закончилась в срок" if ended and ended.background_stopped else ""
        stage = f", {gate.STAGE_WORDS[last.stage]}" if last.stage in gate.STAGE_WORDS else ""
        lines.append(f"Прошлый прогон: {_run_name(last)}, закончен {last.finished}{code}{cut}{stage}, "
                     f"{moved[last.moved]}{price}")
        if ended and ended.result:
            lines.append(f"  итог: «{ended.result}»")

    for key in state.stuck:
        lines.append(f"Пропущена, пока файл не изменится: {key}")
    if state.returns:
        lines.append("Возвращены шлюзом тестов: " + ", ".join(
            f"{label} ({times} раз{'а' if 2 <= times % 10 <= 4 and times % 100 // 10 != 1 else ''})"
            for label, times in state.returns.items()))
    if state.cut:
        lines.append("Продолжат работу оборванного прогона: " + ", ".join(
            f"{label} ({runners.NAMES.get(provider, provider)})" for label, provider in state.cut.items()))

    lines.append(_what_comes_next(board, strategy, assignments, state.stuck, running, limits, ready))
    lines.extend(_slips_and_old_headers(board, strategy))
    if own := queue.named_models(board, strategy):
        lines.append(f"Своя модель у задач: {len(own)}")
        lines.extend(_named_model_line(board, task, named) for _, task, named in own)
    blocked = queue.blocked(board, strategy)
    lines.append(f"Заблокированы другими задачами: {len(blocked) or 'нет'}")
    lines.extend(_blocked_line(board, strategy, *found) for found in blocked)
    owner = queue.waiting_for_owner(board, strategy)
    lines.append(f"Ждут владельца: {len(owner) or 'нет'}")
    lines.extend(f"  {task.place}/{task.name} — {_shown_wait(task)}" for _, task in owner)

    if use is not None:
        lines.append(_subscription_line(use))
    if codex_seen is not None and (codex_line := _codex_use_line(codex_seen, moment)):
        lines.append(codex_line)

    ahead = unpushed(board.project_dir, board.remote, board.branch)
    if ahead:
        lines.append(f"Не запушено коммитов в {board.branch}: {ahead}")
    return lines
