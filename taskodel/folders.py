# SPDX-License-Identifier: MIT
# Copyright (c) 2026 alboro <alboro@users.noreply.github.com>

"""The folders strategy: a folder for each stage of the board, a file for each task.

A task is ``<number>-<name>.md``, or a raw ``<name>.md`` a person put straight into a
role's folder. Its lines — «Зависит от», «Ждёт владельца», «Приоритет», «Модель» — stand
between its title and its first ``## `` section.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from pathlib import Path

from .settings import SETTINGS_FILE, SettingsError
from .strategy import BACKLOG, DONE, Task, has_heading

KEYS = ("root", "backlog", "done")
TASK_FILE = re.compile(r"^(\d+)-.+\.md$")
#: A raw task without a number: whoever moves it on gives it one.
RAW_TASK_FILE = re.compile(r"^[^.\d].*\.md$")
DEPENDS_ON = re.compile(r"^\*\*Зависит от:\*\*(.*)$", re.M)
#: The «Ждёт владельца» line: its paragraph, up to the blank line after it.
OWNER_WAIT = re.compile(r"^\*\*Ждёт владельца:\*\*(.*?)(?:\n[ \t]*\n|\Z)", re.M | re.S)
RAISED = "**Приоритет:**"
#: The «Модель» line: its paragraph, up to the blank line after it.
MODELS = re.compile(r"^\*\*Модел[ьи]:\*\*(.*?)(?:\n[ \t]*\n|\Z)", re.M | re.S)
REMARK = re.compile(r"\([^)]*(?:\)|\Z)")
#: «ревьюер — fable»; a hyphen parts the two only between spaces: a preset's name may have one.
ROLE_AND_PRESET = re.compile(r"(.+?)(?:\s*[—–:]\s*|\s+-\s+)(\S+)")


def is_task_file(name: str) -> bool:
    return bool(TASK_FILE.match(name) or (RAW_TASK_FILE.match(name) and name != "README.md"))


def _header(text: str) -> str:
    """The lines between the title and the first section."""
    return text.split("\n## ", 1)[0]


def depends_on(text: str) -> tuple[int, ...]:
    """The task numbers of «Зависит от»: the numbers before any explanation."""
    found = DEPENDS_ON.search(_header(text))
    if not found:
        return ()
    numbers = re.split(r"[(.\[]", found.group(1), maxsplit=1)[0]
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


def _sort_key(task: Task) -> tuple[bool, bool, int, str]:
    # A raw task first (a person put it straight in), then the raised ones, then by number.
    return (task.number is not None, not task.raised, task.number or 0, task.name)


def make_strategy(settings: Mapping[str, str], project_dir: Path, roles: tuple[str, ...]) -> Folders:
    """The strategy over the ``[folders]`` section: a root, a backlog, a done folder and one per role."""
    for key in (*KEYS, *roles):
        if not settings.get(key, "").strip():
            raise SettingsError(f"{SETTINGS_FILE}: [folders] {key} — нужна папка")
    for key in settings:
        if key not in (*KEYS, *roles):
            raise SettingsError(f"{SETTINGS_FILE}: [folders] {key} — лишний ключ")
    stages = {BACKLOG: settings["backlog"].strip(), DONE: settings["done"].strip()}
    stages.update({role: settings[role].strip() for role in roles})
    seen: set[str] = set()
    for folder in stages.values():
        if folder in seen:
            raise SettingsError(f"{SETTINGS_FILE}: [folders] у двух мест одна папка {folder}")
        seen.add(folder)
    return Folders(project_dir, settings["root"].strip(), stages, roles)


class Folders:
    """Tasks as files: the board's root holds a folder for each stage (``.`` — the root itself)."""

    def __init__(self, project_dir: Path, root: str, stages: Mapping[str, str], roles: tuple[str, ...]) -> None:
        self.project_dir = project_dir
        self.root = project_dir / root
        #: Stage → its folder, from the start of the board to its end.
        self.stages = {BACKLOG: stages[BACKLOG], **{role: stages[role] for role in roles}, DONE: stages[DONE]}

    def _folder(self, stage: str) -> Path:
        return self.root / self.stages[stage]

    def _key(self, path: Path) -> str:
        return path.relative_to(self.project_dir).as_posix()

    def _task(self, stage: str, path: Path) -> Task:
        text = path.read_text(encoding="utf-8")
        header = _header(text)
        numbered = TASK_FILE.match(path.name)
        return Task(
            key=self._key(path),
            label=numbered.group(1) if numbered else path.stem,
            number=int(numbered.group(1)) if numbered else None,
            place=self._folder(stage).name,
            name=path.name,
            owner_wait=owner_wait(header),
            raised=RAISED in header,
            depends_on=depends_on(header),
            models=models(header),
        )

    def tasks(self, role: str) -> list[Task]:
        folder = self._folder(role)
        if not folder.is_dir():
            return []
        found = [self._task(role, path) for path in folder.iterdir() if path.is_file() and is_task_file(path.name)]
        return sorted(found, key=_sort_key)

    def where(self, number: int) -> str | None:
        """The stage a task lies in; ``done`` also counts the subfolders of its folder (the epics)."""
        pattern = f"{number}-*.md"
        for stage in self.stages:
            if any(path.is_file() for path in self._folder(stage).glob(pattern)):
                return stage
        if any(path.is_file() for path in self._folder(DONE).glob(f"**/{pattern}")):
            return DONE
        return None

    def move(self, number: int, place: str) -> None:
        """Put task *number* into the folder of *place*, under its own file name."""
        found = [path for stage in self.stages for path in self._folder(stage).glob(f"{number}-*.md")]
        found += self._folder(DONE).glob(f"**/{number}-*.md")
        path = next((path for path in found if path.is_file()), None)
        if path is None:
            raise FileNotFoundError(f"нет задачи {number}")
        target = self._folder(place) / path.name
        if target != path:
            target.parent.mkdir(parents=True, exist_ok=True)
            path.rename(target)

    def has_section(self, task: Task, title: str) -> bool:
        return has_heading((self.project_dir / task.key).read_text(encoding="utf-8"), title)

    def fingerprint(self, key: str) -> str | None:
        try:
            return hashlib.sha256((self.project_dir / key).read_bytes()).hexdigest()
        except FileNotFoundError:
            return None

    def locator(self, task: Task) -> str:
        return task.key

    def prepare(self) -> list[str]:
        """Make the board's folders, each with a ``.gitkeep`` (git keeps no empty folder).

        Returns the files it made, from the project's root; what is already there stays as it is.
        """
        made = []
        for stage in self.stages:
            keep = self._folder(stage) / ".gitkeep"
            if not keep.exists():
                keep.parent.mkdir(parents=True, exist_ok=True)
                keep.write_text("", encoding="utf-8")
                made.append(self._key(keep))
        return made
