# SPDX-License-Identifier: MIT
# Copyright (c) 2026 alboro <alboro@users.noreply.github.com>

"""``migrate``: the task files of a board get the properties header in place of their four old lines.

The data of the lines goes into the header exactly as the queue read it (``old_lines.py``), so the
board is read after the move as before it. The words a person wrote beside the data stay in the task,
where the line stood: the explanation after the numbers of «Зависит от», the words of «Приоритет», the
remarks of «Модель». A line that held nothing but data goes; the whole of «Ждёт владельца» is data.
What cannot be moved without a guess is left as it is and named.

The command speaks English like the rest of Taskodel. The Russian here is the old lines themselves and
the three beginnings the move writes into a task file («О зависимостях:», «О приоритете:», «О модели:»):
words of a board that wrote its tasks in Russian.
"""

from __future__ import annotations

import difflib
import os
import re
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from . import old_lines, properties
from .folders import Folders
from .properties import Properties
from .settings import DEFAULT_STRATEGY, Board, Role

DEPENDS_ON, OWNER_WAIT, PRIORITY, MODEL = "Зависит от", "Ждёт владельца", "Приоритет", old_lines.MODEL_LINE
#: A line of the old kind, by its first words; «Модели» is «Модель» too.
OLD_LINE = re.compile(r"\*\*(Зависит от|Ждёт владельца|Приоритет|Модел[ьи]):\*\*")
#: What the words of an old line begin with once its data has gone into the header.
ABOUT = {DEPENDS_ON: "О зависимостях:", PRIORITY: "О приоритете:", MODEL: "О модели:"}
#: The numbers of «Зависит от» and what stands for «none» or between them: data, not words.
ONLY_NUMBERS = re.compile(r"(?:\d+|\bнет\b|\bи\b|[\s,;—–-])*", re.I)
BLANK = " \t"


class NotConverted(ValueError):
    """Why a task file is left as it is."""


@dataclass(frozen=True)
class Change:
    """A task file and its text before and after the move."""

    path: Path
    #: The file from the project's root.
    key: str
    old: str
    new: str


@dataclass(frozen=True)
class Plan:
    """What the move does to a board."""

    changes: tuple[Change, ...]
    #: The files left as they are: each from the project's root, and why.
    left: tuple[tuple[str, str], ...]
    #: How many files have their header already.
    ready: int


def _name(line: str) -> str | None:
    """Which old line *line* begins with, if any."""
    found = OLD_LINE.match(line)
    if not found:
        return None
    return MODEL if found.group(1).startswith("Модел") else found.group(1)


def _starts(lines: list[str]) -> dict[str, int]:
    """Old line → the index of the line that begins with it."""
    found: dict[str, int] = {}
    for index, line in enumerate(lines):
        name = _name(line)
        if name in found:
            raise NotConverted(f"the line «{name}» is there twice")
        if name:
            found[name] = index
    return found


def _end(lines: list[str], start: int, at_bold: bool) -> int:
    """The index after the paragraph that begins at *start*: it ends at a blank line (*at_bold*: or at
    a line that begins in bold, another line of the task's)."""
    end = start + 1
    while end < len(lines) and lines[end].strip(BLANK) and not (at_bold and lines[end].startswith("**")):
        end += 1
    return end


def _whole(lines: list[str], start: int, name: str) -> int:
    """The end of the paragraph the queue read as the old line *name*: up to the blank line."""
    end = _end(lines, start, at_bold=False)
    if any(_name(line) for line in lines[start + 1:end]):
        raise NotConverted(f"lines are stuck together in one paragraph: a blank line is needed after the line «{name}»")
    return end


def _closes_at(words: str) -> int | None:
    """Where the bracket that opens *words* is closed; ``None`` — nowhere."""
    depth = 0
    for index, letter in enumerate(words):
        depth += (letter == "(") - (letter == ")")
        if depth == 0:
            return index
    return None


def _plain(words: str) -> str:
    """*words* as a paragraph of their own: without the full stop that closed the numbers before them
    and without the brackets around the whole of them; nothing when no word is left."""
    words = words.strip().lstrip("." + BLANK + "\n").rstrip()
    closed = words.endswith(".")
    inside = words[:-1].rstrip() if closed else words
    if inside.startswith("(") and _closes_at(inside) == len(inside) - 1:  # one pair of brackets around all of it
        inside = inside[1:-1].strip()
        words = inside if inside.endswith(".") or not closed else inside + "."
    return words if re.search(r"\w", words) else ""


def _about(name: str, words: str) -> list[str]:
    """The lines that keep *words* of the old line *name*; none when it held nothing but data."""
    return f"{ABOUT[name]} {words}".split("\n") if words else []


def _dependency_words(paragraph: list[str]) -> str:
    """The explanation of «Зависит от»: what follows the numbers the queue read."""
    said = paragraph[0][len(f"**{DEPENDS_ON}:**"):]
    explained = old_lines.EXPLANATION.search(said)
    numbers = said[:explained.start()] if explained else said
    if ONLY_NUMBERS.fullmatch(numbers):
        said = said[len(numbers):]
    return _plain("\n".join([said, *paragraph[1:]]))


def _priority_words(paragraph: list[str]) -> str:
    said = "\n".join([paragraph[0][len(old_lines.RAISED):].strip(), *paragraph[1:]]).strip()
    return said if re.search(r"\w", said) else ""


def _model_words(paragraph: list[str]) -> str:
    """The remarks of «Модель»: what its brackets hold."""
    said = " ".join("\n".join(paragraph).split())
    remarks = old_lines.REMARK.findall(said)
    return _plain(" ".join(remarks) + ("." if said.endswith(".") else "")) if remarks else ""


def _role_keys(named: tuple[tuple[str, str], ...], roles: Sequence[Role]) -> tuple[tuple[str, str], ...]:
    """The pairs of «Модель» with each role by its key; ``NotConverted`` for a pair the header cannot hold."""
    keyed: list[tuple[str, str]] = []
    for name, preset in named:
        if not preset:
            raise NotConverted(f"the line «{MODEL}»: need «<role> — <preset>», not «{name}»")
        role = next((role for role in roles if name.lower() in (role.key, role.title.lower())), None)
        if role is None:
            known = ", ".join(role.title for role in roles)
            raise NotConverted(f"the line «{MODEL}»: no role «{name}», there are: {known}")
        if any(role.key == other for other, _ in keyed):
            raise NotConverted(f"the line «{MODEL}»: the role «{role.key}» is named twice")
        if not properties.PRESET.fullmatch(preset):
            raise NotConverted(f"the line «{MODEL}»: the preset «{preset}» cannot be written into the header — "
                               "its name may have letters, digits, a dot, a hyphen and _")
        keyed.append((role.key, preset))
    return tuple(keyed)


def _told(head: str, roles: Sequence[Role]) -> Properties:
    """What the queue read in the old lines of *head*, each role of «Модель» by its key."""
    read = old_lines.read(head)
    if read.waits_for_owner == "":
        raise NotConverted(f"the line «{OWNER_WAIT}» does not say what the task waits for")
    return Properties(
        read.depends_on, read.waits_for_owner, raised=read.raised, models=_role_keys(read.models, roles),
    )


def _without_old_lines(head: str) -> str:
    """*head* with each old line gone into its words, where the line stood."""
    lines = head.split("\n")
    starts = _starts(lines)
    if old_lines.RAISED in head and PRIORITY not in starts:
        raise NotConverted(f"«{old_lines.RAISED}» does not begin its line: the queue reads it as a priority")
    edits: list[tuple[int, int, list[str]]] = []
    for name, start in starts.items():
        if name == OWNER_WAIT:
            edits.append((start, _whole(lines, start, name), []))
        elif name == MODEL:
            end = _whole(lines, start, name)
            edits.append((start, end, _about(name, _model_words(lines[start:end]))))
        else:
            end = _end(lines, start, at_bold=True)
            words = _dependency_words if name == DEPENDS_ON else _priority_words
            edits.append((start, end, _about(name, words(lines[start:end]))))
    for start, end, new in sorted(edits, reverse=True):
        before_is_blank = start == 0 or not lines[start - 1].strip(BLANK)
        if not new and before_is_blank and end < len(lines) and not lines[end].strip(BLANK):
            end += 1  # the blank line after a paragraph that is gone goes with it
        lines[start:end] = new
    return "\n".join(lines)


def convert(text: str, roles: Sequence[Role]) -> str:
    """The task file *text*, which has no header, with one: its old lines turned into properties.

    *roles* are the roles of the board: «Модель» may call one by its title, the header calls it by its
    key. ``NotConverted`` tells why the file is left as it is.
    """
    if "\r" in text:
        raise NotConverted("the lines end with \\r\\n: the move would not keep that")
    head, section, rest = text.partition("\n## ")
    moved = _without_old_lines(head)
    return properties.render(_told(head, roles)) + moved + section + rest


def plan(board: Board, strategy: Folders) -> Plan:
    """What the move does to every numbered task file of the board; it writes nothing."""
    changes: list[Change] = []
    left: list[tuple[str, str]] = []
    ready = 0
    for path in strategy.numbered_files():
        key = path.relative_to(board.project_dir).as_posix()
        try:
            old = path.read_bytes().decode("utf-8")  # the ends of its lines as they are
            if properties.has_header(old):
                properties.parse(old)
                ready += 1
            else:
                changes.append(Change(path, key, old, convert(old, board.roles)))
        except UnicodeDecodeError:
            left.append((key, "the file is not UTF-8"))
        except properties.HeaderError as error:
            left.append((key, f"it has a header already, but with an error — {error}"))
        except NotConverted as reason:
            left.append((key, str(reason)))
    return Plan(tuple(changes), tuple(left), ready)


def write(planned: Plan) -> None:
    """Rewrite the files of *planned*, each at once: a move cut short leaves every file whole.

    A task of a board's first places may lie uncommitted, so a file half written would be lost work.
    """
    for change in planned.changes:
        temporary = change.path.with_name(change.path.name + ".moving")
        try:
            temporary.write_bytes(change.new.encode("utf-8"))
            os.replace(temporary, change.path)
        finally:
            temporary.unlink(missing_ok=True)


def _shown(change: Change) -> list[str]:
    """The lines the move takes from the file (``-``) and puts into it (``+``)."""
    lines = list(difflib.unified_diff(change.old.split("\n"), change.new.split("\n"), n=0, lineterm=""))[2:]
    return [f"  {line[0]} {line[1:]}".rstrip() for line in lines if not line.startswith("@@")]


def report(board: Board, strategy: object, rewrite: bool) -> int:
    """Show what the move does to the board, or do it (*rewrite*); the exit code of ``migrate``."""
    if board.strategy != DEFAULT_STRATEGY or not isinstance(strategy, Folders):
        print(f"Board: the move to headers is only for the {DEFAULT_STRATEGY} strategy; the tasks of this board "
              f"are read by its own strategy ({board.strategy})", file=sys.stderr)
        return 1
    planned = plan(board, strategy)
    if rewrite:
        write(planned)
    for change in planned.changes:
        print("\n".join([f"moved: {change.key}"] if rewrite else [change.key, *_shown(change)]))
    if planned.left:
        print("Not understood, left as they are:")
        for key, reason in planned.left:
            print(f"  {key} — {reason}")
    done = "files changed" if rewrite else "files to change"
    print(f"The move to headers: {done} — {len(planned.changes)}, with a header already — {planned.ready}, "
          f"not understood — {len(planned.left)}")
    if not rewrite:
        print("Nothing is written: this only shows the move. To write it — the same command with --write")
    return 1 if planned.left else 0
