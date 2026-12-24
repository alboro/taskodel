# SPDX-License-Identifier: MIT
# Copyright (c) 2026 alboro <alboro@users.noreply.github.com>

"""The runners' subscriptions: which one is spent and until when, and who plays a role meanwhile.

A run that ran out of its runner's subscription is not the task's fault: the runner rests
until its window resets, and the role plays on its preset of the other runner meanwhile.
Nor is a run that could not reach its runner's API (no network, a server error): the runner
rests ``OUTAGE_REST_SECONDS``. Nor is a run its runner broke in any other words: the runner
rests ``break_rest`` — longer after each break in a row.
"""

from __future__ import annotations

import time
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime

from . import activity, runners, say
from .settings import Board
from .state import State

#: How long after a runner's subscription window resets the daemon gives it tasks again.
RESUME_MARGIN_SECONDS = 60
#: How long a runner rests after a limit whose reset it did not name («try again later»).
UNKNOWN_RESET_SECONDS = 30 * 60
#: How long a runner rests after a run that could not reach its API (``activity.OUTAGE_WINDOW``).
OUTAGE_REST_SECONDS = 5 * 60
#: The longest rest of a runner that breaks run after run (``activity.BREAK_WINDOW``).
BREAK_REST_MAX_SECONDS = 60 * 60


def break_rest(breaks_before: int) -> int:
    """How long a runner rests after a break: ``OUTAGE_REST_SECONDS``, twice as long after each break in a
    row before this one, an hour at most. A runner that fails every time is tried about once an hour."""
    return min(OUTAGE_REST_SECONDS * 2 ** min(breaks_before, 16), BREAK_REST_MAX_SECONDS)


def with_reset(hit: activity.LimitHit | None, breaks_before: int = 0) -> activity.LimitHit | None:
    """*hit* with a reset: a runner that did not name one rests for ``UNKNOWN_RESET_SECONDS``;
    one that could not reach its API, for ``OUTAGE_REST_SECONDS``; one that broke the run, for
    ``break_rest(breaks_before)`` — *breaks_before* is how many of its runs in a row broke before this one."""
    if hit is not None and hit.is_outage:
        return replace(hit, resets_at=int(time.time()) + OUTAGE_REST_SECONDS)
    if hit is not None and hit.is_break:
        return replace(hit, resets_at=int(time.time()) + break_rest(breaks_before))
    if hit is None or hit.resets_at:
        return hit
    return replace(hit, resets_at=int(time.time()) + UNKNOWN_RESET_SECONDS)


def active_limits(limits: Mapping[str, activity.LimitHit], moment: float) -> dict[str, activity.LimitHit]:
    """The runners whose window has not reset by *moment* (with ``RESUME_MARGIN_SECONDS``)."""
    return {provider: hit for provider, hit in limits.items() if moment < hit.resets_at + RESUME_MARGIN_SECONDS}


def reset_time(hit: activity.LimitHit) -> str:
    return f"{datetime.fromtimestamp(hit.resets_at):%d.%m %H:%M}"


def break_words(hit: activity.LimitHit) -> str:
    """What the runner said when it broke the run."""
    return hit.detail or "the runner gave no reason"


def count_break(state: State, provider: str, hit: activity.LimitHit | None) -> None:
    """Keep how many runs of *provider* in a row broke: one more after a break, none after a run that ended
    with nothing of the kind; a limit or a lost connection leaves the count as it is."""
    if hit is None:
        state.runner_breaks.pop(provider, None)
    elif hit.is_break:
        state.runner_breaks[provider] = state.runner_breaks.get(provider, 0) + 1


def limit_message(provider: str, hit: activity.LimitHit) -> str:
    name = runners.NAMES.get(provider, provider)
    if hit.is_outage:
        return f"no connection to {name}, the next try after {reset_time(hit)}"
    if hit.is_break:
        return f"the {name} run broke ({break_words(hit)}), the next try after {reset_time(hit)}"
    return f"the {name} limit is spent until {reset_time(hit)}"


def remember_limit(state: State, provider: str, hit: activity.LimitHit | None) -> None:
    if hit is not None and hit.resets_at:
        state.limits[provider] = hit


def forget_reset_limits(state: State) -> None:
    for provider, hit in list(state.limits.items()):
        if time.time() >= hit.resets_at + RESUME_MARGIN_SECONDS:
            del state.limits[provider]
            name = runners.NAMES.get(provider, provider)
            if hit.is_break:
                say(f"{name}: trying again after a broken run")
            else:
                say(f"{name}: trying again after a lost connection" if hit.is_outage
                    else f"the {name} limit has reset — giving it tasks again")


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
                say(f"{limit_message('codex', learned)} (by the log of its last session)")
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
        return ready.message if ready else f"{runners.NAMES.get(provider, provider)} is not available"


def selection(
    assignment: runners.Assignment, available: Availability,
) -> tuple[runners.Assignment, runners.Access, str | None] | None:
    """Who plays the role now, how to run it and why it is not the role's own preset.

    The role's own preset, while its runner is ready and its subscription not spent; else the
    role's preset on the other runner (``standby``), if that one can. ``None`` — neither can
    now: the task waits for whichever comes back first. The quota switch: with both at hand,
    Claude's role plays on Codex when little is left of Claude's five-hour or weekly window.
    """
    standby = assignment.standby
    own = available.access(assignment.provider)
    if own is None:
        other = available.access(standby.provider) if standby is not None else None
        if other is None:
            return None
        return standby, other, f"{available.why_not(assignment.provider)} — plays on {standby.label}"
    fallback = assignment.quota_fallback
    if fallback is None or standby is None or (other := available.access(standby.provider)) is None:
        return assignment, own, None
    quota = activity.probe_claude_quota(assignment.model, own)
    if quota.below(fallback.below_percent):
        left = f"{quota.remaining_percent:g} % < {fallback.below_percent} %"
        return standby, other, f"left of Claude's 5-hour limit: {left}"
    if quota.below(fallback.week_below, week=True):
        left = f"{quota.week_remaining_percent:g} % < {fallback.week_below} %"
        return standby, other, f"left of Claude's weekly limit: {left}"
    watched = [left for left, percent in ((quota.remaining_percent, fallback.below_percent),
                                          (quota.week_remaining_percent, fallback.week_below)) if percent is not None]
    if all(left is None for left in watched):
        return assignment, own, "Claude did not tell what is left of its limits, the chosen model is used"
    return assignment, own, None
