# SPDX-License-Identifier: MIT
# Copyright (c) 2026 alboro <alboro@users.noreply.github.com>

"""What the daemon remembers between restarts: ``state.json`` in the project's logs folder."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

from . import runners
from .activity import LimitHit
from .settings import DEFAULT_LANE
from .strategy import Strategy, StrategyError

STATE = "state.json"
#: What the agent of a run does first; the test gate's stages follow it (``gate.py``).
AGENT = "agent"
#: What a run does while it waits (``gate_lane.py``): for the gate, and, with the gate red, for its role's lane.
GATE_QUEUE, LANE_QUEUE = "gate_queue", "lane_queue"


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


@dataclass(frozen=True)
class RunRecord:
    """One agent run, as the state file keeps it."""

    #: The role key the run played.
    role: str
    #: Where the task lay when the run began (``status`` and the log name show it).
    place: str
    #: The strategy's key of the task.
    task: str
    label: str
    #: The task's fingerprint when the run began: another one at the end — the task moved.
    fingerprint: str
    provider: runners.Provider
    model: str
    effort: str
    pid: int
    #: The run's stream-json log, a file name in the logs folder.
    log: str
    started: str
    finished: str | None = None
    exit_code: int | None = None
    #: Whether the task changed in the run; ``None`` — nobody compared it.
    moved: bool | None = None
    #: The lane the run is in, whose lock it holds: its role's, or its gate's (``gate_lane``).
    lane: str = DEFAULT_LANE
    #: The task's number when the run began (``None`` — a raw task): where it went is asked by it.
    number: int | None = None
    #: The agent's session, to go on with it after the test gate: Claude's id; Codex's, once read from the log.
    session: str | None = None
    #: What the run does now (``gate.py``): ``agent``, then ``gate``, ``fix``, ``green`` or ``back``; or it waits.
    stage: str = "agent"
    #: The log of the stage after the agent's own (the gate's output, a resumed session's stream).
    step_log: str | None = None
    #: How many times the agent has fixed what the gate found in this run.
    fixes: int = 0
    #: The role's gate when the run began: a run checks only the gate its agent's rules were written for.
    gate: str | None = None
    #: The task's epic when the run began (``None`` — it is in none), and the role's gate for a task whose epic
    #: has other tasks to do (``None`` — such a task has no gate).
    epic: str | None = None
    epic_gate: str | None = None
    #: The gate the run is at (or was last at) is the epic's own, not the whole one: nothing is pushed after it.
    partial: bool = False
    #: The lane of the role's gate when the run began; ``None`` — the gate runs in the role's own lane.
    gate_lane: str | None = None
    #: The commit the gate tests (or last tested): the project's last one when the gate began.
    commit: str | None = None
    #: The account the run goes under (``runners.account_key``); ``None`` — a run of an earlier version.
    account: str | None = None

    @property
    def account_key(self) -> str:
        """The account whose limits the run spends, as ``State.limits`` calls it."""
        return self.account or self.provider

    @property
    def waits(self) -> bool:
        """Whether the run waits for a lane: it has no process and holds no lock."""
        return self.stage in (GATE_QUEUE, LANE_QUEUE)


@dataclass
class State:
    """What ``status`` reads."""

    daemon_pid: int | None = None
    daemon_started: str | None = None
    #: The runs going now: one at most in each lane.
    runs: list[RunRecord] = field(default_factory=list)
    last: RunRecord | None = None
    #: Tasks that did not change in their run: key → fingerprint.
    stuck: dict[str, str] = field(default_factory=dict)
    #: Account (``runners.account_key``: the runner's name, «claude.<alias>» for one with an alias) → its spent
    #: subscription: until when (Unix time) and the window, from the log of a run that ran out of it (or,
    #: for Codex, its own session log). Gone once the window resets.
    limits: dict[str, LimitHit] = field(default_factory=dict)
    #: The assignments of the running daemon, including any startup overrides: role key → who plays it.
    assignments: dict[str, runners.Assignment] = field(default_factory=dict)
    #: Task label → how many times the test gate has sent it back; gone once its gate is green.
    returns: dict[str, int] = field(default_factory=dict)
    #: Task label → the runner whose run of it ended on a limit midway: the next run goes on with its work.
    cut: dict[str, str] = field(default_factory=dict)
    #: Account → how many of its runs in a row its runner broke (``activity.BREAK_WINDOW``): its rest grows with it.
    runner_breaks: dict[str, int] = field(default_factory=dict)
    #: Task label → how many of its runs in a row broke after their agent had begun to work.
    task_breaks: dict[str, int] = field(default_factory=dict)


def _record(value: dict | None) -> RunRecord | None:
    return RunRecord(**value) if value else None


def _runs(data: dict) -> list[RunRecord]:
    if "runs" in data:
        return [RunRecord(**value) for value in data["runs"] or ()]
    earlier = _record(data.get("run"))  # a state of an earlier version: one run, in the lane of every role
    return [earlier] if earlier else []


def _limits(data: dict) -> dict[str, LimitHit]:
    limits = {
        account: LimitHit(int(given["resets_at"]), given.get("window"), given.get("detail"))
        for account, given in (data.get("limits") or {}).items() if runners.provider_of(account) in runners.PROVIDERS
    }
    if "limits" not in data and data.get("paused_until"):  # a state of an earlier version: Claude's limit only
        limits["claude"] = LimitHit(int(data["paused_until"]), data.get("paused_window"))
    return limits


def load_state(logs: Path) -> State:
    """The saved state; no file, a file that is not JSON or one of another shape — an empty state."""
    try:
        data = json.loads((logs / STATE).read_text(encoding="utf-8"))
        return State(
            daemon_pid=data.get("daemon_pid"),
            daemon_started=data.get("daemon_started"),
            runs=_runs(data),
            last=_record(data.get("last")),
            stuck=dict(data.get("stuck") or {}),
            limits=_limits(data),
            assignments={role: runners.recorded_assignment(assignment)
                         for role, assignment in (data.get("assignments") or {}).items()},
            returns={label: int(times) for label, times in (data.get("returns") or {}).items()},
            cut=dict(data.get("cut") or {}),
            runner_breaks={account: int(times) for account, times in (data.get("runner_breaks") or {}).items()},
            task_breaks={label: int(times) for label, times in (data.get("task_breaks") or {}).items()},
        )
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return State()


def save_state(logs: Path, state: State) -> None:
    logs.mkdir(parents=True, exist_ok=True)
    temporary = logs / f"{STATE}.tmp"
    temporary.write_text(json.dumps(asdict(state), ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(logs / STATE)


def stuck_to_keep(stuck: dict[str, str], strategy: Strategy) -> dict[str, str]:
    """The skipped tasks for the state file: those still unchanged since their run."""
    try:
        return {key: fingerprint for key, fingerprint in stuck.items() if strategy.fingerprint(key) == fingerprint}
    except StrategyError:  # the board has not been read yet: nobody knows whether they changed
        return dict(stuck)
