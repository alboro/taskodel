# SPDX-License-Identifier: MIT
# Copyright (c) 2026 alboro <alboro@users.noreply.github.com>

"""A demo project with a board, and the pieces of run logs the tests write."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType

#: The demo project's board: four roles, the folders strategy, Claude and Codex.
DEMO_INI = """\
; The demo board of the tests.

[board]
project = demo
rules = docs/tasks/README.md
logs = .board-logs
branch = main
remote = origin

[accounts]
claude_token = keychain:demo-board-claude-token
codex_home = ~/.codex-demo-board

[role.specifier]
title = спецификатор

[role.planner]
title = планировщик
deps_reached = realizator
default = opus
preset.opus = claude opus xhigh
preset.codex = codex gpt-6.2-astra xhigh

[role.realizator]
title = реализатор
deps_reached = done
needs_section = Технический план
default = sonnet
preset.sonnet = claude sonnet high
preset.codex = codex gpt-6.2-sol high
quota_below = 20
quota_switch_to = codex

[role.reviewer]
title = ревьюер
default = opus
preset.opus = claude opus high
preset.codex = codex gpt-6.2-astra high

[folders]
root = docs/tasks
backlog = 0-backlog
specifier = 1-spec
planner = 2-plan
realizator = 3-code
reviewer = 4-review
done = 5-done
"""

#: A board of one role whose tasks lie in the board's root, and no Codex.
ONE_ROLE_INI = """\
[board]
project = site
rules = docs/tasks/README.md
logs = .board-logs
branch = main
remote = origin

[accounts]
claude_token = keychain:site-board-claude-token

[role.doer]
title = исполнитель
default = opus
preset.opus = claude opus high

[folders]
root = docs/tasks
backlog = backlog
doer = .
done = done
"""

#: The demo project's rules: a section for every role of ``DEMO_INI``.
RULES = """\
# Доска задач

## Общие правила

Строки задачи, переезд, коммиты.

## 1. Спецификатор

Пишет спеку.

## 2. Планировщик

Пишет план и тесты.

## 3. Реализатор

Пишет код по плану.

## 4. Ревьюер

Читает код и закрывает задачу.
"""


@dataclass
class Project:
    """A project folder with ``taskodel.ini``, its rules and its board."""

    dir: Path
    settings: ModuleType
    strategy_module: ModuleType

    @property
    def tasks(self) -> Path:
        """The board's root folder (``[folders] root`` of ``DEMO_INI``)."""
        return self.dir / "docs" / "tasks"

    @property
    def logs(self) -> Path:
        return self.dir / ".board-logs"

    def write_ini(self, text: str) -> None:
        (self.dir / "taskodel.ini").write_text(text, encoding="utf-8")

    def write_rules(self, text: str) -> None:
        self.tasks.mkdir(parents=True, exist_ok=True)
        (self.tasks / "README.md").write_text(text, encoding="utf-8")

    def board(self):
        return self.settings.load_board(self.dir)

    def strategy(self, board=None):
        return self.strategy_module.load_strategy(board or self.board())

    def task(self, folder: str, name: str, header: str = "", *, plan: bool = False) -> Path:
        """A task file in a board folder; ``plan`` adds a «Технический план» section."""
        path = self.tasks / folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        body = "\n## Технический план\n\nсигнатуры\n" if plan else ""
        path.write_text(f"# {name}\n\n{header}\n\n## Слова владельца\n\nтекст\n{body}", encoding="utf-8")
        return path


def event(**fields) -> str:
    """One line of a run's stream-json log."""
    return json.dumps(fields, ensure_ascii=False)


def rate_limit(status: str, resets_at: int, window: str = "five_hour") -> str:
    return event(type="rate_limit_event", rate_limit_info={
        "status": status, "resetsAt": resets_at, "rateLimitType": window,
    })


class EndedProcess:
    """A run that has already ended."""

    pid = 1
    returncode = 1

    def poll(self):
        return self.returncode

    def wait(self):
        return self.returncode
