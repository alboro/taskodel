# SPDX-License-Identifier: MIT
# Copyright (c) 2026 alboro <alboro@users.noreply.github.com>

"""The board's accounts and the commands of its agents.

The board runs under an account pinned for it, while the CLI stays the person's own.
"""

from __future__ import annotations

from dataclasses import asdict
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "bin" / "taskodel"


def _runs(message: str, word: str) -> bool:
    """The hint at the end of *message* is a command to paste: ``bin/taskodel`` by its path, and *word*."""
    script, _, said = message.rpartition(" — ")[2].rpartition(" ")
    return said == word and Path(script).expanduser() == SCRIPT


@pytest.mark.parametrize(("text", "kind", "name"), [
    ("keychain:demo-board-claude-token", "keychain", "demo-board-claude-token"),
    ("env:DEMO_BOARD_TOKEN", "env", "DEMO_BOARD_TOKEN"),
])
def test_a_secret_is_named_by_where_it_lies(runners, text, kind, name):
    ref = runners.SecretRef.parse(text)

    assert (ref.kind, ref.name, str(ref)) == (kind, name, text)


@pytest.mark.parametrize("text", ["sk-ant-oat01-abc", "keychain:", "vault:x", "", "keychain:two words",
                                  "keychain:item\ndelete-generic-password -s other"])
def test_anything_else_is_not_a_secret_reference(runners, text):
    with pytest.raises(ValueError):
        runners.SecretRef.parse(text)


def test_a_secret_from_the_keychain_is_its_item(runners, monkeypatch):
    calls = []

    def security(command, **kwargs):
        calls.append(command)
        return runners.subprocess.CompletedProcess(command, 0, "sk-ant-oat01-token\n", "")

    monkeypatch.setattr(runners.subprocess, "run", security)
    monkeypatch.setattr(runners.getpass, "getuser", lambda: "me")

    assert runners.secret(runners.SecretRef("keychain", "demo-board-claude-token")) == "sk-ant-oat01-token"
    assert calls == [["security", "find-generic-password", "-a", "me", "-s", "demo-board-claude-token", "-w"]]


def test_a_secret_from_the_environment(runners, monkeypatch):
    ref = runners.SecretRef("env", "DEMO_BOARD_TOKEN")
    monkeypatch.delenv("DEMO_BOARD_TOKEN", raising=False)
    assert runners.secret(ref) is None

    monkeypatch.setenv("DEMO_BOARD_TOKEN", "sk-ant-oat01-token")
    assert runners.secret(ref) == "sk-ant-oat01-token"


def test_a_run_goes_under_the_pinned_account_and_no_login_above_it(runners):
    base = {"PATH": "/usr/bin", "ANTHROPIC_API_KEY": "work-key", "ANTHROPIC_AUTH_TOKEN": "x",
            "CLAUDE_CODE_USE_BEDROCK": "1", "CLAUDE_CODE_OAUTH_TOKEN": "work-token"}

    environment = runners.claude_environment(base, "personal-token")

    assert environment == {"PATH": "/usr/bin", "CLAUDE_CODE_OAUTH_TOKEN": "personal-token",
                           "CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS": "3600000"}


def test_a_wrong_paste_is_not_stored_as_the_account(runners, monkeypatch):
    monkeypatch.setattr(runners.subprocess, "run", lambda *a, **k: pytest.fail("wrote to the keychain"))
    ref = runners.SecretRef("keychain", "demo-board-claude-token")

    pasted = "security add-generic-password -U -a me -s demo-board-claude-token -w"
    assert runners.pin_claude(ref, read_token=lambda prompt: pasted) == 1


def test_the_token_goes_to_the_keychain_item_of_the_project_on_stdin(runners):
    line = runners.keychain_input("me", "demo-board-claude-token", "sk-ant-oat01-abc")

    assert line == "add-generic-password -U -a me -s demo-board-claude-token -w sk-ant-oat01-abc\n"


@pytest.mark.parametrize("ref", [None, ("env", "DEMO_BOARD_TOKEN")])
def test_pin_writes_only_to_a_keychain_item_the_settings_name(runners, monkeypatch, ref):
    monkeypatch.setattr(runners.subprocess, "run", lambda *a, **k: pytest.fail("wrote to the keychain"))
    given = runners.SecretRef(*ref) if ref else None

    assert runners.pin_claude(given, read_token=lambda prompt: pytest.fail("asked for a token")) == 1


def test_claude_without_its_token_names_the_command_that_pins_it(runners, monkeypatch):
    monkeypatch.setattr(runners, "secret", lambda ref: None)
    monkeypatch.setattr(runners, "find_cli", lambda provider: "/bin/claude")
    accounts = runners.Accounts(claude={"claude": runners.SecretRef("keychain", "demo-board-claude-token")})

    ready = runners.check("claude", accounts)

    assert ready.access is None
    assert ready.message.startswith("Claude: the board's token is not available")
    assert _runs(ready.message, "pin")


def test_claude_runs_under_the_token_the_settings_name(runners, monkeypatch):
    monkeypatch.setattr(runners, "find_cli", lambda provider: "/bin/claude")
    monkeypatch.setenv("DEMO_BOARD_TOKEN", "sk-ant-oat01-token")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "work-key")
    accounts = runners.Accounts(claude={"claude": runners.SecretRef("env", "DEMO_BOARD_TOKEN")})

    access = runners.check("claude", accounts).access

    assert access.executable == "/bin/claude"
    assert access.environment["CLAUDE_CODE_OAUTH_TOKEN"] == "sk-ant-oat01-token"
    assert "ANTHROPIC_API_KEY" not in access.environment


def test_codex_uses_an_isolated_chatgpt_login_for_both_probe_and_launch(runners, tmp_path, monkeypatch):
    monkeypatch.setattr(runners, "find_cli", lambda runner: "/bin/codex")
    monkeypatch.setenv("OPENAI_API_KEY", "inherited-test-api-key")
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "desktop"))
    accounts = runners.Accounts(codex={"codex": tmp_path})
    calls = []

    def cli(command, **kwargs):
        calls.append((command, kwargs["env"]))
        return runners.subprocess.CompletedProcess(command, 0, "", "Logged in using ChatGPT\n")

    monkeypatch.setattr(runners.subprocess, "run", cli)
    ready = runners.check("codex", accounts).access
    assert ready is not None
    assert calls == [(runners.codex_cli("/bin/codex") + ["login", "status"], ready.environment)]
    assert ready.environment["CODEX_HOME"] == str(tmp_path)
    assert "OPENAI_API_KEY" not in ready.environment

    command = runners.command(
        runners.Assignment("codex", "gpt-6.2-sol", "high"), ready.executable,
        "You play the role «реализатор». docs/tasks/3-code/300-a.md", "board 3-code 300",
    )
    assert command[:len(runners.codex_cli("/bin/codex"))] == runners.codex_cli("/bin/codex")
    assert "exec" in command
    assert "--json" in command
    assert "--approve-for-me" in command
    assert command[command.index("--model") + 1] == "gpt-6.2-sol"
    assert 'model_reasoning_effort="high"' in command
    # The project's instructions are read whole, not cut at Codex's 32 KiB.
    assert f"project_doc_max_bytes={runners.CODEX_PROJECT_DOC_MAX_BYTES}" in command
    assert command[command.index(f"project_doc_max_bytes={runners.CODEX_PROJECT_DOC_MAX_BYTES}") - 1] == "-c"
    assert runners.CODEX_PROJECT_DOC_MAX_BYTES >= 1 << 20
    assert command[-1].startswith("You play the role «реализатор».")


def test_a_recorded_assignment_keeps_its_standby(runners):
    assignment = runners.Assignment(
        "claude", "sonnet", "high", runners.QuotaFallback(20, "gpt-6.2-sol", "high"),
        runners.Assignment("codex", "gpt-6.2-sol", "high"),
    )

    assert runners.recorded_assignment(asdict(assignment)) == assignment
    # A daemon of an earlier version recorded no standby.
    assert runners.recorded_assignment({"provider": "claude", "model": "opus", "effort": "high"}).standby is None


def test_codex_does_not_accept_an_api_key_login(runners, tmp_path, monkeypatch):
    monkeypatch.setattr(runners, "find_cli", lambda runner: "/bin/codex")
    monkeypatch.setattr(runners.subprocess, "run", lambda command, **kw:
                        runners.subprocess.CompletedProcess(command, 0, "", "Logged in using an API key\n"))

    result = runners.check("codex", runners.Accounts(codex={"codex": tmp_path}))

    assert result.access is None
    assert _runs(result.message, "codex-login")


def test_codex_login_goes_to_the_profile_of_the_project(runners, tmp_path, monkeypatch):
    profile = tmp_path / ".codex-demo-board"
    monkeypatch.setattr(runners, "find_cli", lambda runner: "/bin/codex")
    calls = []

    def cli(command, **kwargs):
        calls.append((command, kwargs["env"]["CODEX_HOME"]))
        return runners.subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(runners.subprocess, "run", cli)

    assert runners.codex_login(profile) == 0
    assert calls == [(runners.codex_cli("/bin/codex") + ["login"], str(profile))]
    assert profile.is_dir()


def test_a_board_without_codex_has_no_codex_login(runners, monkeypatch):
    monkeypatch.setattr(runners.subprocess, "run", lambda *a, **k: pytest.fail("ran codex"))

    assert runners.codex_login(None) == 1


def test_a_claude_run_waits_an_hour_for_its_background_work(runners):
    environment = runners.claude_environment({"PATH": "/bin"}, "sk-ant-oat01-test")
    assert environment["CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS"] == "3600000"

    own = runners.claude_environment({"CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS": "0"}, "sk-ant-oat01-test")
    assert own["CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS"] == "0"


def test_a_claude_session_gets_its_id_and_is_gone_on_with(runners):
    assignment = runners.Assignment("claude", "opus", "high")

    started = runners.command(assignment, "/bin/claude", "You play the role «ревьюер».", "board 4-review 300", "id-1")
    resumed = runners.resume_command(assignment, "/bin/claude", "id-1", "The test gate is green.")

    assert started[started.index("--session-id") + 1] == "id-1"
    assert "--session-id" not in runners.command(assignment, "/bin/claude", "You play the role «ревьюер».",
                                                 "board 4-review 300")
    assert resumed[resumed.index("-p") + 1] == "The test gate is green."
    assert resumed[resumed.index("--resume") + 1] == "id-1"
    for flag, value in (("--model", "opus"), ("--effort", "high"), ("--permission-mode", "auto")):
        assert resumed[resumed.index(flag) + 1] == value


def test_a_codex_session_is_gone_on_with_by_its_id(runners):
    resumed = runners.resume_command(runners.Assignment("codex", "gpt-6.2-sol", "high"), "/bin/codex", "thread-7",
                                     "The test gate is green.")

    assert resumed[:len(runners.codex_cli("/bin/codex"))] == runners.codex_cli("/bin/codex")
    # The options of ``exec`` stand before its ``resume``.
    assert resumed.index("--approve-for-me") < resumed.index("--json") < resumed.index("resume")
    assert resumed[resumed.index("resume"):] == ["resume", "thread-7", "The test gate is green."]
    assert resumed[resumed.index("--model") + 1] == "gpt-6.2-sol"
