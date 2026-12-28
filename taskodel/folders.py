# SPDX-License-Identifier: MIT
# Copyright (c) 2026 alboro <alboro@users.noreply.github.com>

"""The folders strategy: a folder for each stage of the board, a file for each task.

A task is ``<number>-<name>.md``, or a raw ``<name>.md`` a person put straight into a role's folder.
Its properties stand in the header its file begins with (``properties.py``); a raw task may have none.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from . import old_lines, properties
from .properties import Properties
from .settings import SETTINGS_FILE, SettingsError
from .strategy import BACKLOG, DONE, Task, has_heading

KEYS = ("root", "backlog", "done")
TASK_FILE = re.compile(r"^(\d+)-.+\.md$")
#: A raw task without a number: whoever moves it on gives it one.
RAW_TASK_FILE = re.compile(r"^[^.\d].*\.md$")


def is_task_file(name: str) -> bool:
    return bool(TASK_FILE.match(name) or (RAW_TASK_FILE.match(name) and name != "README.md"))


@dataclass(frozen=True)
class Told:
    """What a task file tells of its task, and how."""

    properties: Properties
    #: The slip in its header, with the line; then the file has no properties.
    fault: str | None = None
    #: It has no header and tells its properties by the old lines.
    old_header: bool = False


def told(text: str, numbered: bool) -> Told:
    """The properties of the task file *text*: those of its header, and of nothing but its header.

    The bridge, while the boards are moved: a numbered file without a header is read by its old
    lines. A raw file without a header has no properties. A file with a header that still has an old
    line under its title tells its properties twice, and nobody can say which is true: that is its
    fault, like a slip in the header.
    """
    if properties.has_header(text):
        try:
            read = properties.parse(text)
        except properties.HeaderError as error:
            return Told(Properties(), fault=str(error))
        if stale := old_lines.left(text):
            lines, they, them = (("lines", "they say", "them") if len(stale) > 1 else ("line", "it says", "it"))
            named = ", ".join(f"«{name}»" for name in stale)
            return Told(Properties(), fault=f"the task has its header and still the old {lines} {named} under its "
                                            f"title: put what {they} into the header and take {them} away")
        return Told(read)
    if numbered:
        return Told(old_lines.read(text), old_header=True)
    return Told(Properties())


def _sort_key(task: Task) -> tuple[bool, bool, bool, int, str]:
    # A raw task first (a person put it straight in), then the raised ones, then by number, the low ones last.
    return (task.number is not None, not task.raised, task.low, task.number or 0, task.name)


def make_strategy(settings: Mapping[str, str], project_dir: Path, roles: tuple[str, ...]) -> Folders:
    """The strategy over the ``[folders]`` section: a root, a backlog, a done folder and one per role."""
    for key in (*KEYS, *roles):
        if not settings.get(key, "").strip():
            raise SettingsError(f"{SETTINGS_FILE}: [folders] {key} — a folder is required")
    for key in settings:
        if key not in (*KEYS, *roles):
            raise SettingsError(f"{SETTINGS_FILE}: [folders] {key} — unknown key")
    stages = {BACKLOG: settings["backlog"].strip(), DONE: settings["done"].strip()}
    stages.update({role: settings[role].strip() for role in roles})
    seen: set[str] = set()
    for folder in stages.values():
        if folder in seen:
            raise SettingsError(f"{SETTINGS_FILE}: [folders] two places share the folder {folder}")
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
        numbered = TASK_FILE.match(path.name)
        read = told(path.read_text(encoding="utf-8"), bool(numbered))
        return Task(
            key=self._key(path),
            label=numbered.group(1) if numbered else path.stem,
            number=int(numbered.group(1)) if numbered else None,
            place=self._folder(stage).name,
            name=path.name,
            owner_wait=read.properties.waits_for_owner,
            raised=read.properties.raised,
            low=read.properties.low,
            depends_on=read.properties.depends_on,
            models=read.properties.models,
            epic=read.properties.epic,
            fault=read.fault,
            old_header=read.old_header,
        )

    def tasks(self, role: str) -> list[Task]:
        folder = self._folder(role)
        if not folder.is_dir():
            return []
        found = [self._task(role, path) for path in folder.iterdir() if path.is_file() and is_task_file(path.name)]
        return sorted(found, key=_sort_key)

    def numbered_files(self) -> list[Path]:
        """The numbered task files of the board, stage by stage; those in the subfolders of ``done`` too."""
        found: list[Path] = []
        for stage in self.stages:
            pattern = "**/*.md" if stage == DONE else "*.md"
            found += sorted(path for path in self._folder(stage).glob(pattern)
                            if path.is_file() and TASK_FILE.match(path.name))
        return list(dict.fromkeys(found))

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
            raise FileNotFoundError(f"no task {number}")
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
