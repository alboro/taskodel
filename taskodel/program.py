# SPDX-License-Identifier: MIT
# Copyright (c) 2026 alboro <alboro@users.noreply.github.com>

"""A project's strategy that is a program, in any language: it is run with a word and answers in JSON.

    <program> tasks                    the whole board: {"tasks": [{"key": "T-12", "place": "planner", …}, …]}
    <program> move <number> <place>    put the task into the place (a program may not know this word)
    <program> prepare                  make what the board is kept in: {"made": ["…"]} (nor this one)

One answer to ``tasks`` serves a whole look at the board: the daemon asks for it once each time it looks
(``refresh``), and every question of ``strategy.Strategy`` is answered from it. So a board in a tracker costs
one request a minute, and the program has no question to answer but «what is on the board».

The answer is read strictly, like the header of a task file: a slip in it is a slip in the program, and is
named with the task and the field instead of being guessed at. While the board cannot be read, nobody takes
a task (``StrategyError``).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import signal
import subprocess
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from .properties import EPIC_NAME, LOW, RAISED
from .settings import BACKLOG, DONE, SETTINGS_FILE, SettingsError
from .strategy import Strategy, StrategyError, Task

TASKS, MOVE, PREPARE = "tasks", "move", "prepare"
#: The exit code by which a program says it does not know the word (``EX_USAGE`` of ``sysexits.h``).
UNKNOWN_WORD = 64
#: How long the daemon waits for an answer, in seconds: it looks at no lane meanwhile.
TIMEOUT = 60
#: How much of what a failed program wrote to stderr is shown: its last line, at most so many characters.
SAID_SHOWN = 300
#: A key of the strategy's section goes to the program as an environment variable, so it is a part of a name.
SETTING = re.compile(r"[A-Za-z0-9_]+")

_TEXT = "a text that is not empty"
#: Field of a task → what it must be. ``null`` is the same as no field.
FORMS = {
    "key": _TEXT, "place": "a role key, backlog or done", "number": "a whole number", "label": _TEXT, "name": _TEXT,
    "column": _TEXT, "locator": _TEXT, "sections": "a list of texts", "fingerprint": "any value",
    "depends_on": "a list of task numbers", "waits_for_owner": _TEXT, "priority": f"{RAISED} or {LOW}",
    "models": "an object «role key: preset»", "epic": "Latin lowercase letters, digits, - and _", "fault": _TEXT,
}
REQUIRED = ("key", "place")


def _is_text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _is_number(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _fits(field: str, value: object, stages: tuple[str, ...]) -> bool:
    """Whether *value* has the form of *field* (``FORMS``)."""
    if field == "place":
        return value in stages
    if field == "number":
        return _is_number(value)
    if field == "sections":
        return isinstance(value, list) and all(isinstance(item, str) for item in value)
    if field == "depends_on":
        return isinstance(value, list) and all(_is_number(item) for item in value)
    if field == "priority":
        return value in (RAISED, LOW)
    if field == "models":
        return isinstance(value, dict) and all(_is_text(preset) for preset in value.values())
    if field == "epic":
        return isinstance(value, str) and EPIC_NAME.fullmatch(value) is not None
    return field == "fingerprint" or _is_text(value)


def _line(text: str) -> str:
    return " ".join(text.split())


@dataclass(frozen=True)
class Entry:
    """A task as the program told it, and the answers about it."""

    task: Task
    #: The place on the board: a role key, ``backlog`` or ``done``.
    stage: str
    sections: tuple[str, ...]
    fingerprint: str
    locator: str


def _entry(given: object, where: str, stages: tuple[str, ...]) -> Entry:
    """The task *given* in the program's answer; ``ValueError`` names the field that is wrong."""
    if not isinstance(given, dict):
        raise ValueError(f"{where} — needs an object")
    told = {field: value for field, value in given.items() if value is not None}
    for field in told:
        if field not in FORMS:
            raise ValueError(f"{where}.{field} — unknown field, there are: {', '.join(FORMS)}")
    for field in REQUIRED:
        if field not in told:
            raise ValueError(f"{where}.{field} — the field is required")
    for field, value in told.items():
        if not _fits(field, value, stages):
            raise ValueError(f"{where}.{field} — needs {FORMS[field]}, not {json.dumps(value, ensure_ascii=False)}")
    key, stage, number = told["key"], told["place"], told.get("number")
    label = _line(told.get("label") or (str(number) if number is not None else key))
    waits = told.get("waits_for_owner")
    task = Task(
        key=key, label=label, number=number,
        place=_line(told.get("column", stage)), name=_line(told.get("name", label)),
        owner_wait=_line(waits) if waits else None,
        raised=told.get("priority") == RAISED, low=told.get("priority") == LOW,
        depends_on=tuple(told.get("depends_on", ())), models=tuple(told.get("models", {}).items()),
        epic=told.get("epic"), fault=told.get("fault"),
    )
    # The whole entry, not only the program's own ``fingerprint``: a move or another priority is a change too.
    whole = json.dumps(told, ensure_ascii=False, sort_keys=True)
    return Entry(task, stage, tuple(told.get("sections", ())), hashlib.sha256(whole.encode()).hexdigest(),
                 told.get("locator", key))


def entries(answer: bytes, stages: tuple[str, ...]) -> list[Entry]:
    """The board a program's answer to ``tasks`` tells; ``ValueError`` — what is wrong with the answer."""
    try:
        data = json.loads(answer)
    except ValueError as error:
        raise ValueError(f"the answer is not JSON ({error})") from error
    if not isinstance(data, dict) or list(data) != ["tasks"] or not isinstance(data["tasks"], list):
        raise ValueError('the answer needs one key, "tasks", with a list')
    found = [_entry(given, f"tasks[{index}]", stages) for index, given in enumerate(data["tasks"])]
    for what, told in (("key", [entry.task.key for entry in found]),
                       ("number", [entry.task.number for entry in found if entry.task.number is not None])):
        for value in told:
            if told.count(value) > 1:
                raise ValueError(f"two tasks have the {what} {value}")
    return found


def make_strategy(name: str, settings: Mapping[str, str], project_dir: Path, roles: tuple[str, ...]) -> Strategy:
    """The strategy whose program is the file *name* (``[board] strategy``), from the project's root or with ``~``."""
    path = project_dir / os.path.expanduser(name)
    if not path.is_file():
        raise SettingsError(f"{SETTINGS_FILE}: [board] strategy — no file {name}: needs folders, the path of a .py file "
                            f"or the path of a program")
    if not os.access(path, os.X_OK):
        raise SettingsError(f"{name}: the strategy's program is not executable: chmod +x {name}")
    for key in settings:
        if not SETTING.fullmatch(key):
            raise SettingsError(f"{SETTINGS_FILE}: [{name}] {key} — Latin letters, digits and _: "
                                f"the program gets it as an environment variable")
    return Program(name, path, settings, project_dir, roles)


class Program:
    """The answers of a strategy, taken from what its program last told of the board."""

    def __init__(self, name: str, path: Path, settings: Mapping[str, str], project_dir: Path,
                 roles: tuple[str, ...]) -> None:
        self.name, self.path, self.project_dir = name, path, project_dir
        self.stages = (BACKLOG, *roles, DONE)
        #: What the program finds in its environment besides the daemon's own.
        self.told = {"TASKODEL_ROLES": " ".join(roles),
                     **{f"STRATEGY_{key.upper()}": value for key, value in settings.items()}}
        self._entries: list[Entry] | None = None

    # ------------------------------------------------------------ the program

    def _ask(self, *words: str) -> bytes | None:
        """What the program prints when it is run with *words*; ``None`` — it does not know the first of them."""
        what = f"{self.name} {words[0]}"
        try:
            # A session of its own: a program that hangs is ended with everything it has started.
            process = subprocess.Popen(
                [str(self.path), *words], cwd=self.project_dir, env={**os.environ, **self.told},
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True,
            )
        except OSError as error:
            raise StrategyError(f"{what}: {error}") from error
        with process:
            try:
                printed, said = process.communicate(timeout=TIMEOUT)
            except BaseException as error:  # Ctrl-C and a stopped daemon too: nothing of it is left running
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except OSError:
                    pass
                if isinstance(error, subprocess.TimeoutExpired):
                    raise StrategyError(f"{what}: no answer in {TIMEOUT} seconds") from None
                raise
        if process.returncode == UNKNOWN_WORD:
            return None
        if process.returncode != 0:
            last = said.decode("utf-8", errors="replace").strip().rpartition("\n")[2][:SAID_SHOWN]
            raise StrategyError(f"{what}: exit code {process.returncode}" + (f": {last}" if last else ""))
        return printed

    def refresh(self) -> None:
        """Look at the board anew: until the next look every answer is about the board as it is now."""
        answer = self._ask(TASKS)
        if answer is None:
            raise StrategyError(f"{self.name} {TASKS}: exit code {UNKNOWN_WORD}: every strategy answers this word")
        try:
            self._entries = entries(answer, self.stages)
        except ValueError as error:
            raise StrategyError(f"{self.name} {TASKS}: {error}") from error

    def _board(self) -> list[Entry]:
        if self._entries is None:
            self.refresh()
        return self._entries

    # ------------------------------------------------------------ the answers

    def tasks(self, role: str) -> list[Task]:
        """In the program's own order, the raised ones first."""
        return sorted((entry.task for entry in self._board() if entry.stage == role), key=lambda task: not task.raised)

    def where(self, number: int) -> str | None:
        return next((entry.stage for entry in self._board() if entry.task.number == number), None)

    def _of(self, key: str) -> Entry | None:
        return next((entry for entry in self._board() if entry.task.key == key), None)

    def has_section(self, task: Task, title: str) -> bool:
        """Words may follow the title, as in a task file (``strategy.has_heading``)."""
        entry = self._of(task.key)
        return entry is not None and any(re.match(rf"{re.escape(title)}(?!\S)", heading.strip())
                                         for heading in entry.sections)

    def fingerprint(self, key: str) -> str | None:
        entry = self._of(key)
        return entry.fingerprint if entry is not None else None

    def locator(self, task: Task) -> str:
        entry = self._of(task.key)
        return entry.locator if entry is not None else task.key

    def move(self, number: int, place: str) -> None:
        if self._ask(MOVE, str(number), place) is None:
            raise StrategyError(f"{self.name} does not know the word {MOVE}")
        try:
            self.refresh()
        except StrategyError:  # moved, but where it lies now is not seen: nobody takes it until the next look
            self._entries = [entry for entry in self._board() if entry.task.number != number]

    def prepare(self) -> list[str]:
        printed = self._ask(PREPARE)
        if printed is None or not printed.strip():
            return []
        try:
            made = json.loads(printed)["made"]
        except (ValueError, TypeError, KeyError) as error:
            raise StrategyError(f'{self.name} {PREPARE}: the answer needs the key "made" with a list') from error
        if not isinstance(made, list) or not all(isinstance(name, str) for name in made):
            raise StrategyError(f'{self.name} {PREPARE}: "made" needs a list of texts')
        return made
