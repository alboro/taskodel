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

from . import activity, board_command, gate, keeper, old_lines, queue, runners
from .daemon import in_flight
from .limits import active_limits, break_words, limit_of, reset_time
from .locks import DAEMON_LOCK, held_lanes, is_held
from .settings import BACKLOG, DONE, Board, Role
from .state import RunRecord, load_state
from .strategy import Strategy, Task

#: How much of what a task waits for from the owner ``status`` shows.
OWNER_WAIT_SHOWN = 90
#: How many tasks «Next in the queue» names.
QUEUE_SHOWN = 3
#: The two labels a terminal paints in a colour of their own, and what stands for «no run» and «no task».
RUN, OWNER, NONE = "Run", "Waiting for the owner", "none"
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
    windows = (("5 hours", use.five_hour, use.five_hour_resets), ("week", use.seven_day, use.seven_day_resets))
    parts = []
    for window, used, resets in windows:
        if used is not None and not (since and resets <= since):
            reset = f" (resets {datetime.fromtimestamp(resets):%d.%m %H:%M})" if resets else ""
            parts.append(f"{window} — {round(used * 100)} % spent{reset}")
    return parts


def _subscription_line(use: activity.SubscriptionUse, account: str) -> str:
    return f"{runners.account_name(account)} subscription: " + ", ".join(_subscription_parts(use))


def _codex_use_line(account: str, seen: activity.CodexUse, moment: float) -> str | None:
    """The windows of a Codex account as its last session saw them; ``None`` — every one of them has reset since."""
    parts = _subscription_parts(seen.use, since=moment)
    when = f"{datetime.fromtimestamp(seen.seen_at):%d.%m %H:%M}"
    return f"{runners.account_name(account)} subscription (as of its session {when}): " + ", ".join(parts) if parts else None


def _limits_line(accounts: list[str], limits: Mapping[str, activity.LimitHit]) -> str:
    """Whose subscription is spent and until when, for each account the daemon's roles may play under."""
    parts = []
    for account in accounts:
        hit = limit_of(limits, account)
        if hit is None:
            told = "not spent"
        elif hit.is_break:
            told = f"the run broke, trying again after {reset_time(hit)} ({break_words(hit)})"
        else:
            told = f"no connection until {reset_time(hit)}" if hit.is_outage else f"spent until {reset_time(hit)}"
        parts.append(f"{runners.account_name(account)} — {told}")
    return "Limits: " + ", ".join(parts)


def _since(iso: str) -> str:
    minutes = int((datetime.now() - datetime.fromisoformat(iso)).total_seconds() // 60)
    return f"{minutes // 60} h {minutes % 60} min" if minutes >= 60 else f"{minutes} min"


def _run_name(record: RunRecord) -> str:
    under = f", under {runners.account_name(record.account_key)}" if runners.alias_of(record.account_key) else ""
    return f"{record.place}, task {record.label} ({record.provider} {record.model}/{record.effort}{under})"


def _quota_words(fallback: runners.QuotaFallback) -> str:
    """When the quota switch sends a Claude role to Codex: «when the 5-hour window has < 20 % left or the
    weekly window has < 10 % left»."""
    windows = (("the 5-hour window", fallback.below_percent), ("the weekly window", fallback.week_below))
    return "when " + " or ".join(
        f"{window} has < {percent} % left" for window, percent in windows if percent is not None)


def _role_label(role: Role, assignment: runners.Assignment) -> str:
    fallback, standby = assignment.quota_fallback, assignment.standby
    if standby is not None:
        quota = f", also {_quota_words(fallback)}" if fallback else ""
        extra = f" (standby — {standby.label}{quota})"
    elif fallback is not None:  # what a daemon of an earlier version recorded
        extra = f" ({_quota_words(fallback)} — {fallback.assignment.label})"
    else:
        extra = ""
    return f"{role.title} — {assignment.label}{extra}"


def _lanes_line(board: Board) -> str:
    """Which roles wait for each other: one run at a time in a lane, the lanes side by side."""
    return "Lanes: " + "; ".join([
        *(f"{lane} — {', '.join(role.title for role in board.queue_roles if role.lane == lane)}" for lane in board.lanes),
        *(f"{lane} — the test gate of {', '.join(role.title for role in board.queue_roles if role.gate_lane == lane)}"
          for lane in board.gate_lanes),
    ])


def _shown_wait(task: Task) -> str:
    wait = task.owner_wait or "—"
    return wait if len(wait) <= OWNER_WAIT_SHOWN else wait[: OWNER_WAIT_SHOWN - 1].rstrip() + "…"


def _waiting_reason(
    board: Board, assignment: runners.Assignment, limits: Mapping[str, activity.LimitHit],
    ready: Mapping[str, runners.Readiness],
) -> str:
    """Why a task does not go to its role's own preset under its runner's first account now, or ``""``; as the
    daemon chooses, but with no probe."""
    presets = [preset for preset in (assignment, assignment.standby) if preset is not None]
    accounts = [account for preset in presets for account in board.accounts.of(preset.provider)]
    for account in accounts:
        if limit_of(limits, account) is None and ready[account].access:
            return "" if account == accounts[0] else f"goes to {runners.account_name(account)}"
    spent = [hit for account in accounts if (hit := limit_of(limits, account)) is not None]
    if spent:
        first = min(spent, key=lambda hit: hit.resets_at)
        if first.is_break:
            return f"waits until {reset_time(first)}: the run broke"
        return (f"waits for the connection until {reset_time(first)}" if first.is_outage
                else f"waits for the limit reset until {reset_time(first)}")
    return "the runner is not available"


def _what_comes_next(
    board: Board, strategy: Strategy, assignments: Mapping[str, runners.Assignment],
    stuck: Mapping[str, str], running: list[RunRecord], limits: Mapping[str, activity.LimitHit],
    ready: Mapping[str, runners.Readiness],
) -> str:
    waiting = []
    for role, task in queue.queue(board, strategy, stuck):
        if in_flight(task, running):
            continue
        gated = queue.waits_for_gate_of(board, role, task, running)
        reason = (f"waits for the test gate of {', '.join(record.label for record in gated)}" if gated else
                  _waiting_reason(board, queue.assignment(board, role, task, assignments[role.key]), limits, ready))
        waiting.append(f"{task.place}/{task.name}" + (f" ({reason})" if reason else ""))
        if len(waiting) == QUEUE_SHOWN:
            break
    return "Next in the queue: " + (", ".join(waiting) if waiting else "nothing to take")


def _place_name(board: Board, strategy: Strategy, number: int) -> str:
    """Whose task *number* is now: the title of its role, or the board's end it lies in."""
    stage = strategy.where(number)
    if stage is None:
        return "not on the board"
    return "backlog" if stage == BACKLOG else board.role(stage).title


def _blocked_line(board: Board, strategy: Strategy, role: Role, task: Task, missing: tuple[int, ...]) -> str:
    """What *task* waits for: how far the others must come for its role, and where each of them is now."""
    target = role.deps_reached
    waits = ("waits until these are done" if target == DONE
             else f"waits until these reach the role «{board.role(target).title}»")
    others = ", ".join(f"{number} ({_place_name(board, strategy, number)})" for number in missing)
    return f"  {task.place}/{task.name} — {role.title} {waits}: {others}"


def _named_model_line(board: Board, task: Task, named: queue.NamedModels) -> str:
    """The presets a task names for its roles, with what they stand for, or why nobody takes the task."""
    if named.problem:
        where = f"the «{old_lines.MODEL_LINE}» line" if task.old_header else "models"
        told = f"ERROR in {where}, the task is not taken: {named.problem}"
    else:
        told = ", ".join(f"{board.role(key).title}: {preset} ({board.role(key).presets[preset].label})"
                         for key, preset in named.presets.items())
    return f"  {task.place}/{task.name} — {told}"


def _slips_and_old_headers(board: Board, strategy: Strategy) -> list[str]:
    """The tasks nobody takes for a slip in their header, and the tasks that have no header yet, place by place."""
    lines = []
    if faulty := queue.faulty(board, strategy):
        lines.append(f"Error in the header, the task is not taken: {len(faulty)}")
        lines.extend(f"  {task.place}/{task.name} — {task.fault}" for _, task in faulty)
    if old := queue.old_headers(board, strategy):
        lines.append(f"Old header: {len(old)} (to move them — {board_command('migrate')})")
        for place in dict.fromkeys(task.place for _, task in old):
            lines.append(f"  {place}: {', '.join(task.label for _, task in old if task.place == place)}")
    return lines


def _epic_lines(board: Board, strategy: Strategy) -> list[str]:
    """The epics that still have tasks to do: how many of each are done, and where the others lie."""
    left: dict[str, dict[str, list[str]]] = {}
    finished: list[str] = []
    for stage in board.stages:
        try:
            tasks = strategy.tasks(stage)
        except Exception:  # a project's own strategy that keeps no list of this place
            continue
        for task in tasks:
            if task.epic and stage == DONE:
                finished.append(task.epic)
            elif task.epic:
                left.setdefault(task.epic, {}).setdefault(task.place, []).append(task.label)
    lines = [f"Epics not finished: {len(left)}"] if left else []
    for epic, places in left.items():
        done = finished.count(epic)
        total = done + sum(len(labels) for labels in places.values())
        where = "; ".join(f"{place}: {', '.join(labels)}" for place, labels in places.items())
        lines.append(f"  {epic} — {done} of {total} tasks done; left — {where}")
    return lines


def painted(lines: list[str]) -> list[str]:
    """*lines* for a terminal: the label of each top-level line stands out, «Run» and «Waiting for the owner» most."""
    shown = []
    for line in lines:
        label, colon, rest = line.partition(": ")
        if not colon or line.startswith(" "):
            shown.append(line)
            continue
        paint = LABEL
        if label == RUN:
            paint = RUN_LABEL
        elif label == OWNER and rest != NONE:
            paint = OWNER_LABEL
        shown.append(f"{paint}{label}:{PLAIN} {rest}")
    return shown


def status_lines(
    board: Board, strategy: Strategy, assignments: Mapping[str, runners.Assignment], agent_file: Path,
) -> list[str]:
    """The answer to «what is the daemon busy with»."""
    logs = board.logs
    state = load_state(logs)
    lines = [f"Board: {board.project}"]
    if is_held(logs, DAEMON_LOCK):
        lines.append(f"Daemon: running (pid {state.daemon_pid}, since {state.daemon_started})")
        assignments = state.assignments or assignments
    else:
        lines.append("Daemon: not running")
    kept = "on — the daemon comes back after a crash and at login" if agent_file.exists() else "off"
    lines.append(f"{keeper.of_this_machine().NAME}: {kept}")
    providers = dict.fromkeys(assignment.provider for assignment in assignments.values())
    for assignment in assignments.values():
        if assignment.standby is not None:
            providers.setdefault(assignment.standby.provider)
    if any(assignment.quota_fallback for assignment in assignments.values()):
        providers.setdefault("codex")
    accounts = [account for provider in runners.PROVIDERS if provider in providers
                for account in board.accounts.of(provider)]
    ready = {account: runners.check(account, board.accounts, identify=True) for account in accounts}
    lines.extend(readiness.message for readiness in ready.values())
    lines.append("Roles: " + ", ".join(_role_label(role, assignments[role.key]) for role in board.queue_roles))
    if len(board.lanes) + len(board.gate_lanes) > 1:
        lines.append(_lanes_line(board))
    moment = time.time()
    limits = active_limits(state.limits, moment)
    codex_seen = {account: seen for account in accounts
                  if (seen := activity.codex_use(board.accounts.codex.get(account))) is not None}
    for account, seen in codex_seen.items():
        if account not in limits and (learned := seen.limit(moment)):
            limits[account] = learned
    lines.append(_limits_line(accounts, limits))

    held = held_lanes(board, state.runs)
    use: activity.SubscriptionUse | None = None
    used_by = "claude"  # the account whose use it is
    waiting = [record for record in state.runs if record.waits]
    running = [record for record in state.runs if record.lane in held and not record.waits]
    if not held and not waiting:
        lines.append(f"{RUN}: {NONE}")
    for lane in held:
        record = next((record for record in running if record.lane == lane), None)
        if record is None:
            busy = "the board is busy" if len(board.lanes) + len(board.gate_lanes) == 1 else f"the lane {lane} is busy"
            lines.append(f"{RUN}: {busy}, but the daemon did not record with what")
            continue
        stage = f", {gate.STAGE_WORDS[record.stage]}" if record.stage in gate.STAGE_WORDS else ""
        log = record.step_log or record.log
        lines.append(f"{RUN}: {_run_name(record)}{stage}, going for {_since(record.started)}, log {log}")
        if record.stage == gate.GATE:
            epic = ""
            if record.partial:
                epic = f", the epic «{record.epic}» has other tasks to do: its own gate, no push"
            elif record.epic:
                epic = f", for the whole epic «{record.epic}»"
            commit = f" on the commit {record.commit[:8]}" if record.commit else ""
            lines.append(f"  gate: `{gate.gate_command(record)}`{commit}, try {record.fixes + 1} of {gate.FIX_TRIES + 1}{epic}")
        elif (logs / log).exists():
            now = activity.activity(logs / log, record.provider)
            if use is None and now.subscription is not None:
                use, used_by = now.subscription, record.account_key
            lines.append(f"  tool calls: {now.tool_calls}; the last — {now.last_tool or NONE}")
            if now.last_text:
                lines.append(f"  last words: «{now.last_text}»")
    lines.extend(f"{RUN}: {_run_name(record)}, {gate.STAGE_WORDS[record.stage]}, going for {_since(record.started)}"
                 for record in waiting)

    last = state.last
    unseen = [record for record in state.runs if record.lane not in held and not record.waits]
    if unseen:  # it ended while no daemon watched it
        last = replace(max(unseen, key=lambda record: record.started), finished="while the daemon was off")
    if last is not None:
        if last.moved is None:  # nobody compared the task: does it still look as the run found it?
            last = replace(last, moved=strategy.fingerprint(last.task) != last.fingerprint)
        moved = {True: "the task moved", False: "the task did not move"}
        # The words of its last session: the agent's, or those of the session the gate went on with.
        said = last.step_log if last.step_log and last.step_log.endswith(".jsonl") else last.log
        ended = activity.activity(logs / said, last.provider) if (logs / said).exists() else None
        price = f", at API prices ≈ ${ended.cost_usd:.2f}" if ended and ended.cost_usd is not None else ""
        if use is None and ended is not None and ended.subscription is not None:
            use, used_by = ended.subscription, last.account_key
        code = f", code {last.exit_code}" if last.exit_code is not None else ""
        cut = (", cut short: the background work did not finish in time"
               if ended and ended.background_stopped else "")
        stage = f", {gate.STAGE_WORDS[last.stage]}" if last.stage in gate.STAGE_WORDS else ""
        lines.append(f"Last run: {_run_name(last)}, ended {last.finished}{code}{cut}{stage}, "
                     f"{moved[last.moved]}{price}")
        if ended and ended.result:
            lines.append(f"  result: «{ended.result}»")

    for key in state.stuck:
        lines.append(f"Skipped until its file changes: {key}")
    if state.returns:
        lines.append("Sent back by the test gate: " + ", ".join(
            f"{label} ({times} time{'' if times == 1 else 's'})" for label, times in state.returns.items()))
    if state.cut:
        lines.append("Will go on with a run cut short: " + ", ".join(
            f"{label} ({runners.NAMES.get(provider, provider)})" for label, provider in state.cut.items()))

    lines.append(_what_comes_next(board, strategy, assignments, state.stuck, running + waiting, limits, ready))
    lines.extend(_slips_and_old_headers(board, strategy))
    if own := queue.named_models(board, strategy):
        lines.append(f"Tasks with a model of their own: {len(own)}")
        lines.extend(_named_model_line(board, task, named) for _, task, named in own)
    blocked = queue.blocked(board, strategy)
    lines.append(f"Blocked by other tasks: {len(blocked) or NONE}")
    lines.extend(_blocked_line(board, strategy, *found) for found in blocked)
    owner = queue.waiting_for_owner(board, strategy)
    lines.append(f"{OWNER}: {len(owner) or NONE}")
    lines.extend(f"  {task.place}/{task.name} — {_shown_wait(task)}" for _, task in owner)
    lines.extend(_epic_lines(board, strategy))

    if use is not None:
        lines.append(_subscription_line(use, used_by))
    lines.extend(line for account, seen in codex_seen.items() if (line := _codex_use_line(account, seen, moment)))

    ahead = unpushed(board.project_dir, board.remote, board.branch)
    if ahead:
        lines.append(f"Unpushed commits on {board.branch}: {ahead}")
    return lines
