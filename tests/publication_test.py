# SPDX-License-Identifier: MIT
# Copyright (c) 2026 alboro <alboro@users.noreply.github.com>

"""A public repository: MIT, plain Python 3.9, every setting explained, nothing of other projects.

The code is public and plain; the settings and the rules do not depend on Python, so the
board can be ported to another language.
"""

from __future__ import annotations

import ast
import os
import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
#: ``local`` is its owner's own, never published: ``.gitignore`` names it (tested below).
SKIPPED = {".git", ".venv", "__pycache__", ".pytest_cache", "local"}
HEADER = [
    "# SPDX-License-Identifier: MIT",
    "# Copyright (c) 2026 alboro <alboro@users.noreply.github.com>",
]
#: Written in two halves: this file must not hold the words it looks for.
OTHER_PROJECT = ("kni" + "godel", "кни" + "годел")
#: Its owner's dated words, its books and its server stay with it.
ITS_MATTERS = re.compile("Own" + r"er, \d|\bpr" + r"od\b|кни" + "г")


def _files():
    for root, folders, names in os.walk(REPO):
        folders[:] = [folder for folder in folders if folder not in SKIPPED]
        for name in names:
            yield Path(root) / name


def _sources():
    return [path for path in _files() if path.suffix == ".py"] + [REPO / "bin" / "taskodel"]


# Pinned from the first stage on: nothing of it ever comes in.
def test_nothing_of_the_project_it_grew_from():
    for path in _files():
        text = path.read_text(encoding="utf-8", errors="replace").lower()
        assert not any(word in text for word in OTHER_PROJECT), path.relative_to(REPO)


def test_no_words_of_its_owner_no_books_no_server():
    for path in _files():
        text = path.read_text(encoding="utf-8", errors="replace")
        assert not ITS_MATTERS.search(text), path.relative_to(REPO)


def test_the_folder_of_rules_shared_by_projects_is_never_published():
    assert "/local/" in (REPO / ".gitignore").read_text(encoding="utf-8").splitlines()


def test_every_source_file_carries_the_mit_header():
    for path in _sources():
        lines = path.read_text(encoding="utf-8").splitlines()
        if lines[0].startswith("#!"):
            lines = lines[1:]
        assert lines[:2] == HEADER, path.relative_to(REPO)


def test_the_license_is_mit():
    text = (REPO / "LICENSE").read_text(encoding="utf-8")

    assert text.startswith("MIT License")
    assert "Copyright (c) 2026 alboro" in text


def test_the_code_is_python_3_9():
    for path in _sources():
        ast.parse(path.read_text(encoding="utf-8"), str(path), feature_version=(3, 9))


def test_the_command_runs_from_its_folder():
    script = REPO / "bin" / "taskodel"

    assert os.access(script, os.X_OK)
    assert script.read_text(encoding="utf-8").startswith("#!/usr/bin/env python3\n")


def test_the_readme_explains_every_setting_and_the_strategy_contract(settings, folders, strategy, program):
    readme = (REPO / "README.md").read_text(encoding="utf-8")
    names = (*settings.BOARD_KEYS, *settings.ACCOUNT_KEYS, *settings.ROLE_KEYS, *folders.KEYS,
             *strategy.ANSWERS, "prepare", "move", "refresh", "make_strategy", *program.FORMS)

    assert [name for name in names if f"`{name}`" not in readme] == []
