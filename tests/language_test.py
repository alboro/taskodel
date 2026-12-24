# SPDX-License-Identifier: MIT
# Copyright (c) 2026 alboro <alboro@users.noreply.github.com>

"""Taskodel says its own words in English, and in English only: no Cyrillic letter in its code.

The words of a project stay the project's own, in whatever language it writes: the titles of its
roles and the names of its sections come from its ``taskodel.ini``, its rules and its tasks are its
files. So the tests still hold Russian where a project speaks, and the code holds none.
"""

from __future__ import annotations

import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
CYRILLIC = re.compile("[\u0400-\u04ff]+")
#: The bridge, until the boards are moved to the properties header: the two modules that read the old
#: Russian lines of a task file and move them into its header. They go with the bridge: ``BRIDGE = ()``.
BRIDGE = ("old_lines.py", "migration.py")
#: All the Russian the bridge may hold: the first words of the four old lines («Модел[ьи]» is a pattern
#: for two of them), what stood for «none» and «and» among the numbers of the first, and the three
#: beginnings the move writes into a task file. What the bridge says itself is English like the rest.
BRIDGE_WORDS = frozenset(
    "Зависит от Ждёт владельца Приоритет Модель Модели Модел ьи нет и О зависимостях приоритете модели".split()
)


def _code() -> list[Path]:
    return [*sorted((REPO / "taskodel").glob("*.py")), REPO / "bin" / "taskodel"]


def _cyrillic_lines(path: Path) -> list[str]:
    lines = path.read_text(encoding="utf-8").splitlines()
    return [f"{path.relative_to(REPO)}:{number}: {line.strip()}" for number, line in enumerate(lines, start=1)
            if CYRILLIC.search(line)]


def test_no_cyrillic_letter_in_the_code():
    found = [line for path in _code() if path.name not in BRIDGE for line in _cyrillic_lines(path)]

    assert found == []


def test_the_bridge_holds_only_the_words_of_the_old_lines():
    for name in BRIDGE:
        words = set(CYRILLIC.findall((REPO / "taskodel" / name).read_text(encoding="utf-8")))

        assert sorted(words - BRIDGE_WORDS) == [], name


# An exception that is no longer needed is taken off the list, not left for a new Russian word to hide behind.
def test_every_module_of_the_bridge_is_still_there_and_still_needs_its_exception():
    for name in BRIDGE:
        assert _cyrillic_lines(REPO / "taskodel" / name) != [], name


def test_the_examples_are_english():
    for path in sorted((REPO / "examples").iterdir()):
        assert _cyrillic_lines(path) == []


# The README quotes Russian only where it tells of the old lines of a task file, as the bridge does.
def test_the_readme_quotes_no_russian_but_the_old_lines():
    words = set(CYRILLIC.findall((REPO / "README.md").read_text(encoding="utf-8")))

    assert sorted(words - BRIDGE_WORDS) == []
