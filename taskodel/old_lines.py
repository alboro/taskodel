# SPDX-License-Identifier: MIT
# Copyright (c) 2026 alboro <alboro@users.noreply.github.com>

"""The four lines a task told its properties by before it had a header: the bridge.

«Зависит от», «Ждёт владельца», «Приоритет» and «Модель» stood between the title of a task and its
first ``## `` section, the data and the words about it in one line. They are read only for a numbered
task file that has no header yet, and by ``migrate``, which makes a header of them (``migration.py``).
Once every board is moved, this module goes.
"""

from __future__ import annotations

import re

from .properties import Properties

DEPENDS_ON = re.compile(r"^\*\*Зависит от:\*\*(.*)$", re.M)
#: The «Ждёт владельца» line: its paragraph, up to the blank line after it.
OWNER_WAIT = re.compile(r"^\*\*Ждёт владельца:\*\*(.*?)(?:\n[ \t]*\n|\Z)", re.M | re.S)
RAISED = "**Приоритет:**"
#: How the «Модель» line is called where its slip is told.
MODEL_LINE = "Модель"
#: The «Модель» line: its paragraph, up to the blank line after it.
MODELS = re.compile(r"^\*\*Модел[ьи]:\*\*(.*?)(?:\n[ \t]*\n|\Z)", re.M | re.S)
REMARK = re.compile(r"\([^)]*(?:\)|\Z)")
#: «<role> — <preset>»; a hyphen parts the two only between spaces: a preset's name may have one.
ROLE_AND_PRESET = re.compile(r"(.+?)(?:\s*[—–:]\s*|\s+-\s+)(\S+)")
#: Where the numbers of «Зависит от» end and the explanation begins.
EXPLANATION = re.compile(r"[(.\[]")
#: An old line where the queue used to read it: at the start of a line, by its first words.
OLD_LINE = re.compile(r"^\*\*(Зависит от|Ждёт владельца|Приоритет|Модел[ьи]):\*\*", re.M)


def head(text: str) -> str:
    """The lines between the title and the first section."""
    return text.split("\n## ", 1)[0]


def left(text: str) -> tuple[str, ...]:
    """The old lines that stand between the title and the first section of *text*, by their first words."""
    return tuple(dict.fromkeys(found.group(1) for found in OLD_LINE.finditer(head(text))))


def depends_on(text: str) -> tuple[int, ...]:
    """The task numbers of «Зависит от»: the numbers before any explanation."""
    found = DEPENDS_ON.search(head(text))
    if not found:
        return ()
    numbers = EXPLANATION.split(found.group(1), maxsplit=1)[0]
    return tuple(int(n) for n in re.findall(r"\d+", numbers))


def owner_wait(header: str) -> str | None:
    """The text of the «Ждёт владельца» line, on one line; ``None`` without the line."""
    found = OWNER_WAIT.search(header)
    return " ".join(found.group(1).split()) if found else None


def models(header: str) -> tuple[tuple[str, str], ...]:
    """The pairs «role — preset» of «Модель», remarks in brackets apart; a piece that is no pair keeps its text."""
    named = []
    for text in MODELS.findall(header):
        for piece in re.split("[,;]", " ".join(REMARK.sub(" ", text).split())):
            piece = piece.strip().rstrip(".").rstrip()
            pair = ROLE_AND_PRESET.fullmatch(piece)
            named.append((pair.group(1), pair.group(2)) if pair else (piece, ""))
    return tuple(named)


def read(text: str) -> Properties:
    """What the old lines of the task *text* tell; a role of «Модель» is named as the line names it."""
    header = head(text)
    return Properties(
        depends_on=depends_on(header), waits_for_owner=owner_wait(header), raised=RAISED in header,
        models=models(header),
    )
