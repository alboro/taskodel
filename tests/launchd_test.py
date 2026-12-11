# SPDX-License-Identifier: MIT
# Copyright (c) 2026 alboro <alboro@users.noreply.github.com>

"""launchd keeps a project's daemon running: one job per project, named after it."""

from __future__ import annotations

import os
import plistlib
import sys
from pathlib import Path


def _launchctl(launchd, calls, old_job_left=(113,)):
    left = iter(old_job_left)

    def launchctl(*args):
        calls.append(args)
        code = next(left, 113) if args[0] == "print" else 0
        return launchd.subprocess.CompletedProcess(args, code, "", "")

    return launchctl


def test_launchd_keeps_the_daemon_running_and_leaves_a_run_alone(project, launchd):
    job = launchd.launch_agent(project.board(), "/usr/bin/python3", Path("/opt/taskodel/bin/taskodel"),
                               "/opt/homebrew/bin:/usr/bin:/bin", Path("/Users/me"))

    assert job["Label"] == "local.demo.board-daemon"
    assert job["ProgramArguments"] == [
        "/usr/bin/python3", "/opt/taskodel/bin/taskodel", "run", "--project", str(project.dir),
    ]
    assert job["WorkingDirectory"] == str(project.dir)
    assert job["RunAtLoad"] is True
    assert job["KeepAlive"] == {"SuccessfulExit": False}
    assert job["AbandonProcessGroup"] is True
    assert job["EnvironmentVariables"] == {
        "PATH": "/opt/homebrew/bin:/usr/bin:/bin", "HOME": "/Users/me", "PYTHONIOENCODING": "utf-8",
    }
    assert job["StandardOutPath"] == str(project.dir / ".board-logs" / "daemon.log")
    assert job["StandardErrorPath"] == str(project.dir / ".board-logs" / "daemon.log")


def test_the_chosen_presets_live_on_in_the_job(project, launchd):
    job = launchd.launch_agent(project.board(), "/usr/bin/python3", Path("/opt/taskodel/bin/taskodel"),
                               "/usr/bin", Path("/Users/me"), {"realizator": "codex", "planner": "opus"})

    assert job["ProgramArguments"][2:] == [
        "run", "--project", str(project.dir), "--realizator=codex", "--planner=opus",
    ]


def test_the_job_file_is_named_after_the_project(project, launchd, home):
    assert launchd.agent_file(project.board()) == home / "Library" / "LaunchAgents" / "local.demo.board-daemon.plist"


def test_start_waits_until_launchd_forgets_the_old_job(project, launchd, monkeypatch):
    calls = []
    monkeypatch.setattr(launchd, "_launchctl", _launchctl(launchd, calls, (0, 0, 113)))
    monkeypatch.setattr(launchd.time, "sleep", lambda seconds: None)
    agent = project.dir / "agent.plist"

    assert launchd.start(project.board(), agent, python="/usr/bin/python3") == 0

    job = f"gui/{os.getuid()}/local.demo.board-daemon"
    assert [call[0] for call in calls] == ["bootout", "print", "print", "print", "bootstrap"]
    assert calls[0] == ("bootout", job)
    assert calls[-1] == ("bootstrap", f"gui/{os.getuid()}", str(agent))
    assert plistlib.loads(agent.read_bytes())["ProgramArguments"][0] == "/usr/bin/python3"


def test_start_runs_the_daemon_with_the_python_that_started_it(project, launchd, monkeypatch):
    monkeypatch.setattr(launchd, "_launchctl", _launchctl(launchd, []))
    agent = project.dir / "agent.plist"

    assert launchd.start(project.board(), agent) == 0

    arguments = plistlib.loads(agent.read_bytes())["ProgramArguments"]
    assert arguments[:2] == [sys.executable, str(launchd.SCRIPT)]
    assert launchd.SCRIPT.name == "taskodel" and launchd.SCRIPT.parent.name == "bin"


def test_stop_switches_off_only_this_projects_job(project, launchd, monkeypatch):
    calls = []
    monkeypatch.setattr(launchd, "_launchctl", _launchctl(launchd, calls))
    agent = project.dir / "agent.plist"
    agent.write_bytes(b"")

    assert launchd.stop(project.board(), agent) == 0

    assert calls == [("bootout", f"gui/{os.getuid()}/local.demo.board-daemon")]
    assert not agent.exists()
