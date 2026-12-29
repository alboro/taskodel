# SPDX-License-Identifier: MIT
# Copyright (c) 2026 alboro <alboro@users.noreply.github.com>

"""Linux: systemd keeps a project's daemon running, one user unit per project, and the token lies in a file."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

UNIT = "local.demo.board-daemon.service"


@pytest.fixture
def calls(linux, systemd, monkeypatch):
    """What systemctl is told; ``calls.fail`` names the word it fails on."""
    class Calls(list):
        fail = None

    made = Calls()

    def systemctl(*args):
        made.append(args)
        failed = args[0] == made.fail
        return subprocess.CompletedProcess(args, int(failed), "", "Failed to connect to bus\n" if failed else "")

    monkeypatch.setattr(systemd, "_systemctl", systemctl)
    monkeypatch.setattr(systemd, "_lingers", lambda user: True)
    monkeypatch.setattr(systemd.shutil, "which", lambda name: f"/usr/bin/{name}")
    return made


def _value(unit: str, key: str) -> str:
    [line] = [line for line in unit.splitlines() if line.startswith(f"{key}=")]
    return line.partition("=")[2]


def test_the_unit_keeps_the_daemon_running_and_leaves_a_run_alone(project, systemd):
    unit = systemd.unit(project.board(), "/usr/bin/python3", Path("/opt/taskodel/bin/taskodel"), "/usr/bin:/bin",
                        Path("/home/me"), {"realizator": "codex"})

    assert _value(unit, "ExecStart") == ('"/usr/bin/python3" "/opt/taskodel/bin/taskodel" "run" "--project" '
                                         f'"{project.dir}" "--realizator=codex"')
    assert _value(unit, "WorkingDirectory") == str(project.dir)
    assert _value(unit, "Environment") == '"PATH=/usr/bin:/bin" "HOME=/home/me" "PYTHONIOENCODING=utf-8"'
    assert _value(unit, "Restart") == "on-failure"
    assert _value(unit, "KillMode") == "process"
    assert _value(unit, "OOMPolicy") == "continue"
    assert _value(unit, "StandardOutput") == _value(unit, "StandardError") == f"append:{project.logs}/daemon.log"
    assert _value(unit, "WantedBy") == "default.target"


# systemd reads ``%`` everywhere, ``$`` in a command, a quote and a backslash in a list.
def test_no_letter_of_a_path_means_anything_to_systemd(project, systemd):
    unit = systemd.unit(project.board(), "/usr/bin/python3", Path('/opt/50% $HOME "x"\\y'), "/a%b:/$c", Path("/home/me"))

    assert '"/opt/50%% $$HOME \\"x\\"\\\\y"' in _value(unit, "ExecStart")
    assert '"PATH=/a%%b:/$c"' in _value(unit, "Environment")


def test_start_and_stop_go_to_systemd_on_linux(project, cli, calls, home, capsys):
    unit = home / ".config" / "systemd" / "user" / UNIT

    assert cli.main(["start", "--project", str(project.dir), "--realizator=codex"]) == 0
    assert calls == [("daemon-reload",), ("enable", UNIT), ("restart", UNIT)]
    assert '"--realizator=codex"' in unit.read_text(encoding="utf-8")
    assert cli.main(["status", "--project", str(project.dir)]) == 0
    assert "systemd: on — the daemon comes back after a crash and at login" in capsys.readouterr().out.splitlines()

    calls.clear()
    assert cli.main(["stop", "--project", str(project.dir)]) == 0
    assert calls == [("disable", "--now", UNIT), ("daemon-reload",)]
    assert not unit.exists()


@pytest.mark.parametrize(("lingers", "told"), [(False, True), (True, False), (None, False)])
def test_start_tells_that_the_daemon_ends_with_the_session(project, systemd, calls, monkeypatch, capsys, lingers, told):
    monkeypatch.setattr(systemd, "_lingers", lambda user: lingers)

    assert systemd.start(project.board(), project.dir / UNIT) == 0

    assert ("loginctl enable-linger" in capsys.readouterr().out) is told


@pytest.mark.parametrize("word", ["daemon-reload", "enable", "restart"])
def test_a_unit_systemd_did_not_take_is_not_left_behind(project, systemd, calls, capsys, word):
    calls.fail = word
    agent = project.dir / UNIT

    assert systemd.start(project.board(), agent) == 1

    assert not agent.exists()
    assert "Failed to connect to bus" in capsys.readouterr().out


def test_without_systemd_the_person_runs_the_daemon(project, systemd, calls, monkeypatch, capsys):
    monkeypatch.setattr(systemd.shutil, "which", lambda name: None)
    agent = project.dir / UNIT

    assert systemd.start(project.board(), agent) == 1
    assert capsys.readouterr().out.rstrip().endswith("taskodel run")
    assert systemd.stop(project.board(), agent) == 0
    assert calls == [] and not agent.exists()


def test_the_machine_is_kept_awake_by_its_own_command(host, linux):
    command = host.awake_command(42)

    assert command[:2] == ["systemd-inhibit", "--what=idle"] and command[-1] == "42"


def test_the_waiting_of_the_awake_command_ends_with_its_process(host):
    process = subprocess.Popen(["sleep", "0.1"])
    process.wait()

    assert subprocess.run(["sh", "-c", host.UNTIL_IT_ENDS, "sh", str(process.pid)], timeout=5).returncode == 0


# A server without systemd-inhibit does not doze off, and the daemon's log is not told of it at every run.
@pytest.mark.parametrize(("system", "said"), [("linux", ""), ("darwin", "no caffeinate: ")])
def test_a_machine_with_nothing_to_keep_it_awake(host, monkeypatch, capsys, system, said):
    import taskodel.run as run
    monkeypatch.setattr(host, "SYSTEM", system)
    monkeypatch.setattr(run.subprocess, "Popen", lambda *a, **k: (_ for _ in ()).throw(FileNotFoundError()))

    run.keep_awake(1)

    assert said in capsys.readouterr().out if said else capsys.readouterr().out == ""


# ---------------------------------------------------------------- the token in a file

TOKEN = "sk-ant-oat01-" + "a" * 30


def test_a_token_is_pinned_to_a_file_only_its_owner_reads(runners, linux, home, capsys):
    ref = runners.SecretRef.parse("file:~/.config/taskodel/claude-token")
    assert runners.secret(ref) is None

    assert runners.pin_claude(ref, read_token=lambda prompt: f" {TOKEN[:20]}\n{TOKEN[20:]} ") == 0

    path = home / ".config" / "taskodel" / "claude-token"
    assert ref.path == path and path.stat().st_mode & 0o777 == 0o600
    assert runners.secret(ref) == TOKEN
    assert TOKEN not in capsys.readouterr().out


def test_a_file_that_was_there_is_closed_to_others_and_written_anew(runners, home):
    path = home / "token"
    path.write_text("x" * 500, encoding="utf-8")
    path.chmod(0o644)
    ref = runners.SecretRef("file", str(path))

    assert runners.pin_claude(ref, read_token=lambda prompt: TOKEN) == 0

    assert (path.stat().st_mode & 0o777, runners.secret(ref)) == (0o600, TOKEN)


def test_a_token_others_may_read_is_not_used(runners, home, monkeypatch):
    path = home / "token"
    path.write_text(TOKEN, encoding="utf-8")
    path.chmod(0o640)
    monkeypatch.setattr(runners, "find_cli", lambda provider: "/bin/claude")

    ready = runners.check("claude", runners.Accounts(claude={"claude": runners.SecretRef("file", str(path))}))

    assert ready.access is None
    assert ready.message.endswith(f"others may read it — chmod 600 {path}")


@pytest.mark.parametrize("text", ["file:", "file:token", "file:./token", "file:/a b"])
def test_a_token_file_is_named_by_its_whole_path(runners, text):
    with pytest.raises(ValueError, match="file:<path with ~ or an absolute one>"):
        runners.SecretRef.parse(text)


def test_linux_has_no_keychain_and_says_what_to_write(runners, linux, monkeypatch, capsys):
    ref = runners.SecretRef("keychain", "demo-board-claude-token")
    monkeypatch.setattr(runners, "find_cli", lambda provider: "/bin/claude")
    monkeypatch.setattr(runners.subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(FileNotFoundError("security")))

    assert runners.pin_claude(ref, read_token=lambda prompt: pytest.fail("asked for a token")) == 1
    assert "claude_token = file:" in capsys.readouterr().out
    assert "claude_token = file:" in runners.check("claude", runners.Accounts(claude={"claude": ref})).message
