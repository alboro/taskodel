# SPDX-License-Identifier: MIT
# Copyright (c) 2026 alboro <alboro@users.noreply.github.com>

"""The machine Taskodel runs on: macOS or Linux, and what keeps it awake while an agent is at work."""

from __future__ import annotations

import sys

#: ``sys.platform`` of this machine; the tests name another.
SYSTEM = sys.platform
#: Waits for a process that is not its child. ``tail --pid`` would do, but not every Linux has it.
UNTIL_IT_ENDS = 'while kill -0 "$1" 2>/dev/null; do sleep 10; done'


def is_mac() -> bool:
    return SYSTEM == "darwin"


def awake_command(pid: int) -> list[str]:
    """The command that keeps the machine from dozing off until the process *pid* ends.

    Idleness only: a person may still put the machine to sleep.
    """
    if is_mac():
        return ["caffeinate", "-i", "-w", str(pid)]
    return ["systemd-inhibit", "--what=idle", "--who=Taskodel", "--why=An agent is at work",
            "sh", "-c", UNTIL_IT_ENDS, "sh", str(pid)]
