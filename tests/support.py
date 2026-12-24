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
lane = plan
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

#: The demo board whose reviewer also has a second Claude preset, for a task that names it.
FABLE_INI = DEMO_INI.replace(
    "preset.opus = claude opus high\n", "preset.opus = claude opus high\npreset.fable = claude claude-fable-5-2 high\n",
)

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
        """A task file of the old kind (its lines under the title, no properties header) in a board folder;
        ``plan`` adds a «Технический план» section."""
        path = self.tasks / folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        body = "\n## Технический план\n\nсигнатуры\n" if plan else ""
        path.write_text(f"# {name}\n\n{header}\n\n## Слова владельца\n\nтекст\n{body}", encoding="utf-8")
        return path

    def headed(self, folder: str, name: str, properties: str = "depends_on: []", *, text: str = "",
               plan: bool = False) -> Path:
        """A task file that begins with a properties header; *text* stands under its title."""
        path = self.tasks / folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        body = "\n## Технический план\n\nсигнатуры\n" if plan else ""
        path.write_text(f"---\n{properties}\n---\n# {name}\n\n{text}\n\n## Слова владельца\n\nтекст\n{body}",
                        encoding="utf-8")
        return path


def event(**fields) -> str:
    """One line of a run's stream-json log."""
    return json.dumps(fields, ensure_ascii=False)


def rate_limit(status: str, resets_at: int, window: str = "five_hour") -> str:
    return event(type="rate_limit_event", rate_limit_info={
        "status": status, "resetsAt": resets_at, "rateLimitType": window,
    })


#: The ChatGPT subscription's message when Codex has run out of it (21 Dec 2026, a real run).
CODEX_LIMIT_MESSAGE = (
    "You’ve hit your usage limit. Upgrade to Pro (https://chatgpt.com/explore/pro), visit "
    "https://chatgpt.com/settings/usage to purchase more credits or try again at 2:55 AM."
)

#: The whole log of that run: ``codex exec --json`` ended on the limit before it did anything.
CODEX_LIMIT_LOG = "\n".join([
    "Reading additional input from stdin. Close stdin to start the turn.",
    event(type="thread.started", thread_id="01a29595-03c8-7010-8471-9d8b343bfcc1"),
    event(type="item.completed", item={
        "id": "item_0", "type": "error", "severity": "warning",
        "message": "Loaded only 32768 of 33359 bytes from `AGENTS.md` in environment `local` under the "
                   "32768-byte project instruction budget.",
    }),
    event(type="turn.started"),
    event(type="error", message=CODEX_LIMIT_MESSAGE),
    event(type="turn.failed", error={"message": CODEX_LIMIT_MESSAGE}),
]) + "\n"


#: What Codex said when it ended a run before its agent did anything (23 Dec 2026, a real run): words that
#: are neither a spent subscription nor one of the listed ways to lose a connection.
CODEX_BREAK_MESSAGE = "workspace routing discovery failed"

#: The whole log of that run.
CODEX_BREAK_LOG = "\n".join([
    "Reading additional input from stdin. Close stdin to start the turn.",
    event(type="thread.started", thread_id="01a2a073-4b67-7ee3-a6d7-2d8b3d71755e"),
    event(type="turn.started"),
    event(type="error", message=f"Reconnecting... 5/5 ({CODEX_BREAK_MESSAGE})"),
    event(type="item.completed", item={
        "id": "item_0", "type": "error", "severity": "warning",
        "message": f"Falling back from WebSockets to HTTPS transport. {CODEX_BREAK_MESSAGE}",
    }),
    event(type="error", message=f"Reconnecting... 5/5 ({CODEX_BREAK_MESSAGE})"),
    event(type="error", message=CODEX_BREAK_MESSAGE),
    event(type="turn.failed", error={"message": CODEX_BREAK_MESSAGE}),
]) + "\n"

#: A run that broke after its agent had begun: one command, then the runner's error.
CODEX_BREAK_AFTER_WORK_LOG = "\n".join([
    event(type="thread.started", thread_id="01a2a073-4b67-7ee3-a6d7-2d8b3d71755e"),
    event(type="turn.started"),
    event(type="item.completed", item={"id": "item_1", "type": "command_execution", "command": "pytest -q",
                                       "status": "completed"}),
    event(type="turn.failed", error={"message": CODEX_BREAK_MESSAGE}),
]) + "\n"


def codex_rate_limits(timestamp: str, primary: dict | None, secondary: dict | None) -> str:
    """One ``token_count`` line of a Codex session log (``<codex_home>/sessions/…/rollout-*.jsonl``)."""
    return event(timestamp=timestamp, type="event_msg", payload={
        "type": "token_count", "info": None,
        "rate_limits": {"limit_id": "codex", "primary": primary, "secondary": secondary, "plan_type": "plus"},
    })


#: What Claude Code writes to stderr when it stops the background work of a run (22 Dec 2026, a real run).
BACKGROUND_STOPPED = (
    'Background tasks still running 10m after the last turn (subagent "Этап 7a: сервер"); stopping them. '
    "Set CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS=0 to wait indefinitely."
)


class GoingProcess:
    """A run that goes on."""

    pid = 2
    returncode = None

    def poll(self):
        return None


class EndedProcess:
    """A run that has already ended."""

    pid = 1
    returncode = 1

    def poll(self):
        return self.returncode

    def wait(self):
        return self.returncode
