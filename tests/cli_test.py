# SPDX-License-Identifier: MIT
# Copyright (c) 2026 alboro <alboro@users.noreply.github.com>

"""``bin/taskodel <command> [--project DIR]``: a project's commands call Taskodel from its folder."""

from __future__ import annotations

import plistlib

import pytest

from tests.support import DEMO_INI


@pytest.fixture
def no_launchctl(launchd, monkeypatch):
    calls = []

    def launchctl(*args):
        calls.append(args)
        return launchd.subprocess.CompletedProcess(args, 113 if args[0] == "print" else 0, "", "")

    monkeypatch.setattr(launchd, "_launchctl", launchctl)
    return calls


def test_status_tells_the_board_of_the_project(project, cli, capsys):
    assert cli.main(["status", "--project", str(project.dir)]) == 0

    assert capsys.readouterr().out.splitlines()[0] == "Board: demo"


def test_the_project_is_the_working_folder_by_default(project, cli, capsys, monkeypatch):
    monkeypatch.chdir(project.dir)

    assert cli.main(["status"]) == 0
    assert capsys.readouterr().out.startswith("Board: demo\n")


def test_a_broken_settings_file_stops_every_command(project, cli, capsys):
    project.write_ini("[board]\nproject = demo\n")

    assert cli.main(["status", "--project", str(project.dir)]) == 1
    assert capsys.readouterr().err.startswith("Board: ")


def test_an_unknown_preset_names_the_choices(project, cli, capsys):
    assert cli.main(["status", "--project", str(project.dir), "--realizator=x"]) == 1
    assert "realizator — available: sonnet, codex, got 'x'" in capsys.readouterr().err


def test_a_role_a_person_plays_has_no_preset_flag(project, cli):
    with pytest.raises(SystemExit):
        cli.main(["status", "--project", str(project.dir), "--specifier=opus"])


def test_a_role_may_be_called_command(project, cli, capsys):
    project.write_ini(DEMO_INI.replace("[role.reviewer]", "[role.command]").replace("reviewer = ", "command = "))

    assert cli.main(["check", "--project", str(project.dir), "--command=codex"]) == 0
    assert capsys.readouterr().out == "Board settings: everything is in place\n"


def test_help_needs_no_settings(cli, tmp_path, capsys):
    with pytest.raises(SystemExit) as stop:
        cli.main(["--help", "--project", str(tmp_path)])

    assert stop.value.code == 0
    assert "codex-login" in capsys.readouterr().out


def test_make_override_is_persisted_by_launchd_for_restarts(project, cli, launchd, home, no_launchctl, monkeypatch):
    agent = home / "Library" / "LaunchAgents" / "local.demo.board-daemon.plist"
    monkeypatch.setenv("realizator", "codex")
    monkeypatch.setenv("planner", "opus")

    assert cli.main(["start", "--project", str(project.dir)]) == 0

    job = plistlib.loads(agent.read_bytes())
    assert job["ProgramArguments"][-5:] == ["run", "--project", str(project.dir), "--realizator=codex", "--planner=opus"]
    monkeypatch.delenv("realizator")
    monkeypatch.delenv("planner")
    assert cli.main(["start", "--project", str(project.dir)]) == 0
    job = plistlib.loads(agent.read_bytes())
    assert job["ProgramArguments"][-3:] == ["run", "--project", str(project.dir)]


def test_stop_switches_off_the_project(project, cli, no_launchctl):
    assert cli.main(["stop", "--project", str(project.dir)]) == 0

    assert [call[0] for call in no_launchctl] == ["bootout"]
    assert no_launchctl[0][1].endswith("/local.demo.board-daemon")


def test_run_once_serves_the_project_with_the_chosen_presets(project, cli, daemon, runners, monkeypatch):
    served = []

    def serve(board, strategy, assignments, interval, once):
        served.append((board.project, assignments["realizator"].provider, interval, once))
        return 0

    monkeypatch.setattr(daemon, "serve", serve)

    assert cli.main(["run", "--once", "--project", str(project.dir), "--realizator=codex"]) == 0
    assert served == [("demo", "codex", 60, True)]


def test_pin_and_codex_login_use_the_accounts_of_the_project(project, cli, runners, home, monkeypatch):
    seen = []
    monkeypatch.setattr(runners, "pin_claude", lambda ref: seen.append(ref) or 0)
    monkeypatch.setattr(runners, "codex_login", lambda profile: seen.append(profile) or 0)

    assert cli.main(["pin", "--project", str(project.dir)]) == 0
    assert cli.main(["codex-login", "--project", str(project.dir)]) == 0

    assert seen == [runners.SecretRef("keychain", "demo-board-claude-token"), home / ".codex-demo-board"]
