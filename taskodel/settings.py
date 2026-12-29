# SPDX-License-Identifier: MIT
# Copyright (c) 2026 alboro <alboro@users.noreply.github.com>

"""``taskodel.ini``: a project's roles, the runners that play them, its accounts and its strategy."""

from __future__ import annotations

import configparser
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path

from .runners import PROVIDERS, Accounts, Assignment, QuotaFallback, SecretRef

SETTINGS_FILE = "taskodel.ini"
DEFAULT_STRATEGY = "folders"
BOARD_KEYS = ("project", "strategy", "rules", "logs", "branch", "remote")
ACCOUNT_KEYS = ("claude_token", "claude_token.<name>", "codex_home")
ROLE_KEYS = (
    "title", "deps_reached", "needs_section", "lane", "default", "preset.<name>", "quota_below", "week_below",
    "quota_switch_to", "gate", "epic_gate", "gate_lane",
)
#: Words a role key may not be: the places of the board and the options of ``bin/taskodel``.
RESERVED_ROLE_KEYS = ("backlog", "done", "root", "project", "interval", "once", "write", "account", "help")
PROJECT_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
ROLE_KEY = re.compile(r"[a-z][a-z0-9_]*")
ROLE_SECTION = "role."
PRESET_PREFIX = "preset."
#: A spare Claude account: its name follows.
SPARE_PREFIX = "claude_token."
SPARE_NAME = re.compile(r"[a-z][a-z0-9_-]*")
BACKLOG = "backlog"
DONE = "done"
#: The lane of a role without ``lane``: the roles of one lane run one at a time, lanes side by side.
DEFAULT_LANE = "main"


class SettingsError(ValueError):
    """The settings, or the strategy they name, are not usable."""


@dataclass(frozen=True)
class Role:
    """One role of the board: who plays it, which task it takes, which section of the rules is its own."""

    key: str
    title: str
    #: The place in the board's list, from 1: the number of the role's section in the rules.
    number: int
    #: Name → who plays it, in the order of the file. Empty — a person plays the role.
    presets: Mapping[str, Assignment]
    default: str | None
    quota: QuotaFallback | None
    #: Where a task's dependencies must already be: a role key or ``done``; ``None`` — no rule.
    deps_reached: str | None
    #: A section the task must have for the role to take it.
    needs_section: str | None
    #: The roles of one lane run one at a time; a role in a lane of its own runs beside the others.
    lane: str = DEFAULT_LANE
    #: The test gate (``gate.py``): the command the role's work must pass once its task has moved on.
    gate: str | None = None
    #: The gate of a task whose epic has other tasks to do, in place of ``gate``; ``None`` — such a task has no gate.
    epic_gate: str | None = None
    #: The lane of the gate itself (``gate_lane.py``): the role's own lane goes on meanwhile. ``None`` — the gate
    #: holds the role's lane.
    gate_lane: str | None = None

    @property
    def section(self) -> str:
        return f"{self.number}. {self.title.capitalize()}"

    @property
    def runs(self) -> bool:
        return bool(self.presets)

    def assignment(self, name: str | None = None) -> Assignment:
        """The preset *name* (the role's default without a name), with the quota switch and the standby of the role."""
        chosen = name or self.default
        if chosen not in self.presets:
            raise SettingsError(f"{self.key} — available: {', '.join(self.presets)}, got {chosen!r}")
        assignment = self.presets[chosen]
        quota = self.quota if self.quota is not None and assignment.provider == "claude" else None
        return replace(assignment, quota_fallback=quota, standby=self.standby(assignment))

    def standby(self, playing: Assignment) -> Assignment | None:
        """The role's preset on the other runner: it plays while *playing*'s runner is limited or not ready.

        The preset of ``quota_switch_to`` when the quota switch applies; else the role's default, when it
        is on the other runner; else the first preset of the other runner in the order of the file.
        ``None`` — the role has no preset on another runner and waits for its own.
        """
        if self.quota is not None and playing.provider == "claude":
            return self.quota.assignment
        default = self.presets.get(self.default or "")
        if default is not None and default.provider != playing.provider:
            return default
        return next((preset for preset in self.presets.values() if preset.provider != playing.provider), None)


@dataclass(frozen=True)
class Board:
    """A project's board as its ``taskodel.ini`` describes it."""

    project_dir: Path
    project: str
    strategy: str
    rules: tuple[str, ...]
    logs: Path
    branch: str
    remote: str
    accounts: Accounts
    roles: tuple[Role, ...]
    #: The keys of the section named after the strategy; the strategy checks them itself.
    strategy_settings: Mapping[str, str]

    @property
    def label(self) -> str:
        return f"local.{self.project}.board-daemon"

    @property
    def queue_roles(self) -> tuple[Role, ...]:
        """The roles a daemon plays, the one nearest the end of the board first."""
        return tuple(role for role in reversed(self.roles) if role.runs)

    @property
    def lanes(self) -> tuple[str, ...]:
        """The lanes of the roles a daemon plays, in the order of ``queue_roles``: one run at a time in each."""
        return tuple(dict.fromkeys(role.lane for role in self.queue_roles))

    @property
    def gate_lanes(self) -> tuple[str, ...]:
        """The lanes of the gates that have one: no role is in them."""
        return tuple(dict.fromkeys(role.gate_lane for role in self.queue_roles if role.gate_lane))

    @property
    def stages(self) -> tuple[str, ...]:
        """The places of a task from the start of the board to its end."""
        return (BACKLOG, *(role.key for role in self.roles), DONE)

    def role(self, key: str) -> Role:
        for role in self.roles:
            if role.key == key:
                return role
        raise KeyError(key)


def _fail(section: str, key: str, problem: str) -> SettingsError:
    return SettingsError(f"{SETTINGS_FILE}: [{section}] {key} — {problem}")


def _read(path: Path) -> dict[str, dict[str, str]]:
    parser = configparser.ConfigParser(interpolation=None, inline_comment_prefixes=None)
    parser.optionxform = str  # keys as written
    try:
        parser.read_string(path.read_text(encoding="utf-8"), source=SETTINGS_FILE)
    except configparser.Error as error:
        raise SettingsError(f"{SETTINGS_FILE}: {error}") from error
    if parser.defaults():
        raise SettingsError(f"{SETTINGS_FILE}: unknown section [DEFAULT]")
    return {name: dict(parser.items(name)) for name in parser.sections()}


def _only(section: str, given: Mapping[str, str], allowed: tuple[str, ...]) -> None:
    for key in given:
        if key not in allowed:
            raise _fail(section, key, "unknown key")


def _need(section: str, given: Mapping[str, str], key: str) -> str:
    value = given.get(key, "").strip()
    if not value:
        raise _fail(section, key, "the key is required")
    return value


def _preset(section: str, key: str, text: str) -> Assignment:
    words = text.split()
    if len(words) != 3 or words[0] not in PROVIDERS:
        runner = " or ".join(PROVIDERS)
        raise _fail(section, key, f"needs a runner ({runner}), a model and an effort, spaces between them")
    return Assignment(words[0], words[1], words[2])


def _percent(section: str, given: Mapping[str, str], key: str) -> int | None:
    text = given.get(key)
    if text is None:
        return None
    if not (text.isascii() and text.isdigit()) or not 1 <= int(text) <= 100:
        raise _fail(section, key, "needs a whole number from 1 to 100")
    return int(text)


def _quota(section: str, given: Mapping[str, str], presets: Mapping[str, Assignment]) -> QuotaFallback | None:
    below, week = _percent(section, given, "quota_below"), _percent(section, given, "week_below")
    switch = given.get("quota_switch_to")
    if below is None and week is None and switch is None:
        return None
    if switch is None:
        raise _fail(section, "quota_switch_to", "is required together with quota_below or week_below")
    if below is None and week is None:
        raise _fail(section, "quota_below", "it or week_below is required together with quota_switch_to")
    chosen = presets.get(switch)
    if chosen is None or chosen.provider != "codex":
        raise _fail(section, "quota_switch_to", "needs a Codex preset of the same role")
    return QuotaFallback(below, chosen.model, chosen.effort, week)


def _role(key: str, number: int, given: Mapping[str, str]) -> Role:
    section = f"{ROLE_SECTION}{key}"
    if not ROLE_KEY.fullmatch(key) or key in RESERVED_ROLE_KEYS:
        raise SettingsError(f"{SETTINGS_FILE}: [{section}] — a role key is a lowercase Latin letter, then letters, "
                            f"digits and _; the board's words ({', '.join(RESERVED_ROLE_KEYS)}) are not allowed")
    fixed = tuple(name for name in ROLE_KEYS if name != "preset.<name>")
    for name in given:
        if name not in fixed and not (name.startswith(PRESET_PREFIX) and len(name) > len(PRESET_PREFIX)):
            raise _fail(section, name, "unknown key")
    presets = {
        name[len(PRESET_PREFIX):]: _preset(section, name, text)
        for name, text in given.items() if name.startswith(PRESET_PREFIX)
    }
    default = given.get("default", "").strip() or None
    if bool(presets) != (default is not None) or (default is not None and default not in presets):
        raise _fail(section, "default", "is required exactly when there are preset.* keys, and names one of them")
    lane = given.get("lane", "").strip() or DEFAULT_LANE
    if "lane" in given and not presets:
        raise _fail(section, "lane", "only for a role the daemon plays (one with preset.*)")
    if not ROLE_KEY.fullmatch(lane):
        raise _fail(section, "lane", "a lowercase Latin letter, then letters, digits and _")
    gate = given.get("gate", "").strip() or None
    if "gate" in given and (gate is None or not presets):
        raise _fail(section, "gate", "the tests' command, only for a role the daemon plays (one with preset.*)")
    epic_gate = given.get("epic_gate", "").strip() or None
    if "epic_gate" in given and (epic_gate is None or gate is None):
        raise _fail(section, "epic_gate", "the tests' command for a task of an unfinished epic, only together with gate")
    gate_lane = given.get("gate_lane", "").strip() or None
    if "gate_lane" in given and (gate_lane is None or gate is None or not ROLE_KEY.fullmatch(gate_lane)):
        raise _fail(section, "gate_lane", "the lane of the gate, only together with gate: a lowercase Latin letter, "
                                          "then letters, digits and _")
    return Role(
        key=key, title=_need(section, given, "title"), number=number, presets=presets, default=default,
        quota=_quota(section, given, presets),
        deps_reached=given.get("deps_reached", "").strip() or None,
        needs_section=given.get("needs_section", "").strip() or None,
        lane=lane, gate=gate, epic_gate=epic_gate, gate_lane=gate_lane,
    )


def _claude_ref(key: str, text: str) -> SecretRef:
    try:
        return SecretRef.parse(text)
    except ValueError as error:
        raise _fail("accounts", key, str(error)) from error


def _claude_spares(given: Mapping[str, str], main: SecretRef | None) -> dict[str, SecretRef]:
    """The spare Claude accounts in the order of the file: name → where the token lies."""
    spares: dict[str, SecretRef] = {}
    for key, text in given.items():
        if not key.startswith(SPARE_PREFIX):
            continue
        name = key[len(SPARE_PREFIX):]
        if not SPARE_NAME.fullmatch(name):
            raise _fail("accounts", key, "a spare account's name is a lowercase Latin letter, then letters, "
                                         "digits, _ and -")
        if main is None:
            raise _fail("accounts", key, "a spare account, only together with claude_token")
        ref = _claude_ref(key, text.strip())
        if ref == main or ref in spares.values():
            raise _fail("accounts", key, "names the same place as another account: each has a token of its own")
        spares[name] = ref
    return spares


def _accounts(given: Mapping[str, str], roles: tuple[Role, ...]) -> Accounts:
    _only("accounts", {key: text for key, text in given.items() if not key.startswith(SPARE_PREFIX)}, ACCOUNT_KEYS)
    runners_used = {assignment.provider for role in roles for assignment in role.presets.values()}
    token, home = given.get("claude_token", "").strip(), given.get("codex_home", "").strip()
    if "claude" in runners_used and not token:
        raise _fail("accounts", "claude_token", "the key is required: a role has a Claude preset")
    if "codex" in runners_used and not home:
        raise _fail("accounts", "codex_home", "the key is required: a role has a Codex preset")
    claude_token = _claude_ref("claude_token", token) if token else None
    codex_home = Path(os.path.expanduser(home)) if home else None
    if codex_home is not None and not codex_home.is_absolute():
        raise _fail("accounts", "codex_home", "needs a path with ~ or an absolute one")
    return Accounts(claude_token, codex_home, _claude_spares(given, claude_token))


def _checked_dependencies(roles: tuple[Role, ...]) -> None:
    known = {role.key for role in roles} | {DONE}
    for role in roles:
        if role.deps_reached is not None and role.deps_reached not in known:
            raise _fail(f"{ROLE_SECTION}{role.key}", "deps_reached", f"needs a role key or {DONE}")


def _checked_gate_lanes(roles: tuple[Role, ...]) -> None:
    taken = {role.lane for role in roles if role.runs}
    for role in roles:
        if role.gate_lane in taken:
            raise _fail(f"{ROLE_SECTION}{role.key}", "gate_lane",
                        f"needs a lane no role is in: {role.gate_lane} has a role's runs")


def _strategy_name(given: Mapping[str, str]) -> str:
    name = given.get("strategy", DEFAULT_STRATEGY).strip()
    if not name or name in ("board", "accounts") or name.startswith(ROLE_SECTION):  # its section is named after it
        raise _fail("board", "strategy", f"needs {DEFAULT_STRATEGY}, the path of a .py file or the path of a program")
    return name


def load_board(project_dir: Path) -> Board:
    """The board ``taskodel.ini`` of *project_dir* describes; ``SettingsError`` names whatever is wrong."""
    project_dir = Path(os.path.abspath(project_dir))
    path = project_dir / SETTINGS_FILE
    if not path.is_file():
        raise SettingsError(f"no {SETTINGS_FILE} in {project_dir}")
    sections = _read(path)

    given = sections.get("board", {})
    _only("board", given, BOARD_KEYS)
    project = _need("board", given, "project")
    if not PROJECT_NAME.fullmatch(project):
        raise _fail("board", "project", "Latin letters, digits, a dot, _ and -")
    # With ``~`` several projects can name one file of rules; an agent is told its whole path.
    rules = tuple(os.path.expanduser(part.strip())
                  for part in _need("board", given, "rules").split(",") if part.strip())
    logs = Path(os.path.expanduser(_need("board", given, "logs")))
    branch, remote = _need("board", given, "branch"), _need("board", given, "remote")
    strategy = _strategy_name(given)

    allowed = {"board", "accounts", strategy}
    for name in sections:
        if name not in allowed and not name.startswith(ROLE_SECTION):
            raise SettingsError(f"{SETTINGS_FILE}: unknown section [{name}]")
    roles = tuple(
        _role(name[len(ROLE_SECTION):], number, role_given)
        for number, (name, role_given) in enumerate(
            ((name, items) for name, items in sections.items() if name.startswith(ROLE_SECTION)), start=1)
    )
    _checked_dependencies(roles)
    _checked_gate_lanes(roles)
    return Board(
        project_dir=project_dir, project=project, strategy=strategy, rules=rules,
        logs=logs if logs.is_absolute() else project_dir / logs,
        branch=branch, remote=remote,
        accounts=_accounts(sections.get("accounts", {}), roles), roles=roles,
        strategy_settings=sections.get(strategy, {}),
    )


def assignments(board: Board, overrides: Mapping[str, str] | None = None) -> dict[str, Assignment]:
    """Who plays each role the daemon plays: the preset named in *overrides*, else the role's default."""
    chosen = overrides or {}
    return {role.key: role.assignment(chosen.get(role.key)) for role in board.queue_roles}
