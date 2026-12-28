# SPDX-License-Identifier: MIT
# Copyright (c) 2026 alboro <alboro@users.noreply.github.com>

"""The properties header of a task file: its data, apart from the words about it.

A task file begins with the header, between two ``---`` lines, the first of them the very first
line of the file::

    ---
    depends_on: [366, 381]
    waits_for_owner: "what exactly"
    priority: raised
    models: {reviewer: fable}
    epic: fast-tests
    ---
    # 390. What should come out

Five keys and one form of value for each, read strictly: an unknown key, another form of a value or
a header that is not closed is an error that names its line, so a slip never passes for «no
dependencies». The forms are a small part of YAML, read here without a YAML library.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

#: The line that opens the header and the line that closes it.
FENCE = "---"
DEPENDS_ON, WAITS_FOR_OWNER, PRIORITY, MODELS, EPIC = KEYS = (
    "depends_on", "waits_for_owner", "priority", "models", "epic",
)
#: The values of ``priority``: before the others, and only when there is nothing else.
RAISED, LOW = "raised", "low"
KEY_AND_VALUE = re.compile(r"([^\s:]+):[ \t]+(\S.*)")
NUMBER = r"(?:0|[1-9]\d*)"
NUMBERS = re.compile(rf"\[\s*(?:{NUMBER}(?:\s*,\s*{NUMBER})*\s*)?\]")
#: A string in double quotes; inside them a quote is ``\"`` and a backslash ``\\``.
QUOTED = re.compile(r'"((?:[^"\\]|\\["\\])*)"')
ESCAPED = re.compile(r'\\(["\\])')
ROLE_KEY = re.compile(r"[a-z][a-z0-9_]*")
PRESET = re.compile(r"\w[\w.-]*")
PAIRS = re.compile(r"\{(.+)\}")
#: The name of an epic: what its tasks have in common in their headers.
EPIC_NAME = re.compile(r"[a-z0-9][a-z0-9_-]*")

FORMS = {
    DEPENDS_ON: "a list of task numbers in square brackets: [366, 381]; no dependencies — []",
    WAITS_FOR_OWNER: 'what the task waits for, one line in double quotes: "the answer to question 3" '
                     '(a quote inside is \\", a backslash \\\\); it does not wait — no key',
    PRIORITY: f"{RAISED} or {LOW}; an ordinary task — no key",
    MODELS: "pairs «role key: preset» in braces: {reviewer: fable}; no model of its own — no key",
    EPIC: "the name of the epic the task is a part of, Latin lowercase letters, digits, - and _: fast-tests; "
          "a task of no epic — no key",
}


class HeaderError(ValueError):
    """What is wrong with a header, and the line of the file it is on."""

    def __init__(self, line: int, problem: str) -> None:
        super().__init__(f"line {line}: {problem}")
        self.line = line
        self.problem = problem


@dataclass(frozen=True)
class Properties:
    """What a task tells the queue of itself."""

    depends_on: tuple[int, ...] = ()
    #: What the task waits for from the owner; ``None`` — nothing.
    waits_for_owner: str | None = None
    raised: bool = False
    low: bool = False
    #: Role key → preset, in the order of the header, unchecked against the board's settings.
    models: tuple[tuple[str, str], ...] = ()
    #: The epic the task is a part of (``gate.py``: its tasks are tested as a whole and pushed once); ``None`` — none.
    epic: str | None = None


def has_header(text: str) -> bool:
    """Whether *text* begins with a header: its very first line opens one."""
    return text.split("\n", 1)[0].rstrip() == FENCE


def _depends_on(value: str) -> tuple[int, ...] | None:
    return tuple(int(number) for number in re.findall(r"\d+", value)) if NUMBERS.fullmatch(value) else None


def _waits_for_owner(value: str) -> str | None:
    quoted = QUOTED.fullmatch(value)
    said = ESCAPED.sub(r"\1", quoted.group(1)) if quoted else ""
    return said if said.strip() else None


def _priority(value: str) -> str | None:
    return value if value in (RAISED, LOW) else None


def _models(value: str) -> tuple[tuple[str, str], ...] | None:
    pairs = PAIRS.fullmatch(value)
    named: list[tuple[str, str]] = []
    for pair in pairs.group(1).split(",") if pairs else [""]:
        role, colon, preset = pair.strip().partition(": ")
        preset = preset.strip()
        taken = any(role == other for other, _ in named)
        if not colon or not ROLE_KEY.fullmatch(role) or not PRESET.fullmatch(preset) or taken:
            return None
        named.append((role, preset))
    return tuple(named)


def _epic(value: str) -> str | None:
    return value if EPIC_NAME.fullmatch(value) else None


#: Key → the reader of its value; ``None`` from a reader — the value has another form.
READERS = {
    DEPENDS_ON: _depends_on, WAITS_FOR_OWNER: _waits_for_owner, PRIORITY: _priority, MODELS: _models, EPIC: _epic,
}
#: Key → the field of ``Properties`` it fills.
FIELDS = {
    DEPENDS_ON: "depends_on", WAITS_FOR_OWNER: "waits_for_owner", PRIORITY: "priority", MODELS: "models", EPIC: "epic",
}


def _header_lines(text: str) -> list[str]:
    """The lines between the two ``---`` of the header *text* begins with."""
    lines = text.split("\n")
    for number, line in enumerate(lines[1:], start=1):
        if line.rstrip() == FENCE:
            return lines[1:number]
    raise HeaderError(1, f"the header is not closed: a second {FENCE} line is needed after the properties")


def parse(text: str) -> Properties:
    """The properties in the header *text* begins with; ``HeaderError`` names the line of a slip."""
    read: dict[str, object] = {}
    seen: dict[str, int] = {}
    lines = _header_lines(text)
    for number, line in enumerate(lines, start=2):
        found = KEY_AND_VALUE.fullmatch(line.rstrip())
        if not found:
            raise HeaderError(number, f"need «key: value», not «{line.strip()}»")
        key, value = found.groups()
        if key not in KEYS:
            raise HeaderError(number, f"unknown key «{key}», there are: {', '.join(KEYS)}")
        if key in seen:
            raise HeaderError(number, f"the key «{key}» is already on line {seen[key]}")
        seen[key] = number
        read[FIELDS[key]] = READERS[key](value)
        if read[FIELDS[key]] is None:
            raise HeaderError(number, f"{key} — {FORMS[key]}")
    if DEPENDS_ON not in seen:
        raise HeaderError(len(lines) + 2, f"no key {DEPENDS_ON} (no dependencies — {DEPENDS_ON}: [])")
    priority = read.pop(FIELDS[PRIORITY], None)
    return Properties(**read, raised=priority == RAISED, low=priority == LOW)


def render(properties: Properties) -> str:
    """The header that tells *properties*, its two ``---`` lines too."""
    lines = [f"{DEPENDS_ON}: [{', '.join(str(number) for number in properties.depends_on)}]"]
    if properties.waits_for_owner is not None:
        escaped = properties.waits_for_owner.replace("\\", "\\\\").replace('"', '\\"')
        lines.append(f'{WAITS_FOR_OWNER}: "{escaped}"')
    if properties.raised:
        lines.append(f"{PRIORITY}: {RAISED}")
    elif properties.low:
        lines.append(f"{PRIORITY}: {LOW}")
    if properties.models:
        lines.append(f"{MODELS}: {{{', '.join(f'{role}: {preset}' for role, preset in properties.models)}}}")
    if properties.epic is not None:
        lines.append(f"{EPIC}: {properties.epic}")
    return "\n".join([FENCE, *lines, FENCE, ""])
