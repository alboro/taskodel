# SPDX-License-Identifier: MIT
# Copyright (c) 2026 alboro <alboro@users.noreply.github.com>

"""The accounts of a board's agents, their commands and what each needs to be ready."""

from __future__ import annotations

import getpass
import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from . import board_command, host

Provider = Literal["claude", "codex"]
PROVIDERS = ("claude", "codex")
#: How a runner is called in what the daemon says.
NAMES = {"claude": "Claude", "codex": "Codex"}
SECRET_KINDS = ("keychain", "file", "env")
TOKEN_SHAPE = re.compile(r"sk-ant-[A-Za-z0-9_-]{20,}")
CLAUDE_LOGIN_OVERRIDES = (
    "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN",
    "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY",
)
#: Claude Code in ``-p`` waits for the background work an agent left (subagents, long commands) only
#: so long after the agent's last turn, ten minutes by default, then stops it and ends the run with
#: the task half done. An hour is enough for a stage of a task or a test suite and still ends a hang.
CLAUDE_BACKGROUND_WAIT = "CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS"
CLAUDE_BACKGROUND_WAIT_MS = 60 * 60 * 1000
CODEX_LOGIN_OVERRIDES = ("OPENAI_API_KEY", "CODEX_API_KEY", "OPENAI_BASE_URL", "CLAUDE_CODE_OAUTH_TOKEN")
DESKTOP_CODEX = Path("/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex")
PROBE_TIMEOUT = 5
#: Codex reads only 32 KiB of a project's instructions (AGENTS.md) by default and drops the rest:
#: a run reads them whole.
CODEX_PROJECT_DOC_MAX_BYTES = 1 << 20


@dataclass(frozen=True)
class SecretRef:
    """Where a secret lies: ``keychain:<item>`` (macOS), ``file:<path>`` or ``env:<VARIABLE>``. Never the secret."""

    kind: str
    name: str

    @classmethod
    def parse(cls, text: str) -> SecretRef:
        kind, separator, name = text.partition(":")
        if not separator or kind not in SECRET_KINDS or name.split() != [name] or (
            # From the project's root the file would soon be in its repository.
            kind == "file" and not os.path.isabs(os.path.expanduser(name))
        ):
            # The text is not echoed: someone may have pasted the secret itself.
            raise ValueError("a secret is named keychain:<item> (macOS), file:<path with ~ or an absolute one> or "
                             "env:<VARIABLE>, the secret itself is never in the file")
        return cls(kind, name)

    @property
    def path(self) -> Path:
        """The file of a ``file:`` secret."""
        return Path(os.path.expanduser(self.name))

    def __str__(self) -> str:
        return f"{self.kind}:{self.name}"


def account_key(provider: str, alias: str | None = None) -> str:
    """How the daemon's state calls an account: as its runner («claude», «codex»), one with an alias «claude.<alias>»."""
    return f"{provider}.{alias}" if alias else provider


def provider_of(account: str) -> str:
    """The runner of *account* (``account_key``)."""
    return account.partition(".")[0]


def alias_of(account: str) -> str:
    """The alias of *account*; an empty string — it has none."""
    return account.partition(".")[2]


def account_name(account: str) -> str:
    """How *account* is called in what the daemon says: «Claude», one with an alias «Claude (work)»."""
    provider, alias = provider_of(account), alias_of(account)
    name = NAMES.get(provider, provider)
    return f"{name} ({alias})" if alias else name


@dataclass(frozen=True)
class Accounts:
    """The accounts a board's runners go under (``account_key``), each runner's in the order they are tried.

    However many there are, none is above another: only the order tells which goes first. A runner the
    board does not use has none.
    """

    #: Claude's: where the token of each lies.
    claude: Mapping[str, SecretRef] = field(default_factory=dict)
    #: Codex's: the profile of each.
    codex: Mapping[str, Path] = field(default_factory=dict)

    def of(self, provider: str, first: str | None = None) -> tuple[str, ...]:
        """The accounts of *provider* in the order they are tried; *first* goes before the others."""
        listed = {"claude": self.claude, "codex": self.codex}[provider]
        return tuple(sorted(listed, key=lambda account: account != first))

    def meant(self, provider: str, alias: str | None) -> str | None:
        """The account of *provider* a person means by *alias*; with none given, the one that has none, or the
        only one there is. ``None`` — the runner has no account; ``LookupError`` says which there are."""
        listed = self.of(provider)
        if account_key(provider, alias) in listed:
            return account_key(provider, alias)
        if alias is None and len(listed) < 2:
            return listed[0] if listed else None
        there = ", ".join(map(account_name, listed)) or "none"
        asked = "say which account with --account=<alias>" if alias is None else f"no account --account={alias}"
        raise LookupError(f"{asked}, in [accounts] there are: {there}")


@dataclass(frozen=True)
class QuotaFallback:
    """The quota switch: the Codex preset a Claude role plays on when little is left of Claude's windows."""

    #: Less than this per cent left of the five-hour window; ``None`` — that window is not watched.
    below_percent: int | None
    model: str
    effort: str
    #: Less than this per cent left of the weekly window; ``None`` — that window is not watched.
    week_below: int | None = None

    @property
    def assignment(self) -> Assignment:
        return Assignment("codex", self.model, self.effort)


@dataclass(frozen=True)
class Assignment:
    provider: Provider
    model: str
    effort: str
    quota_fallback: QuotaFallback | None = None
    #: The role's preset on the other runner: it plays while this one's runner is limited or not ready.
    standby: Assignment | None = None

    @property
    def label(self) -> str:
        return f"{self.provider} {self.model}/{self.effort}"


def recorded_assignment(data: dict) -> Assignment:
    quota, standby = data.get("quota_fallback"), data.get("standby")
    return Assignment(
        data["provider"], data["model"], data["effort"], QuotaFallback(**quota) if quota else None,
        recorded_assignment(standby) if standby else None,
    )


@dataclass(frozen=True)
class Access:
    executable: str
    environment: dict[str, str]
    #: The account it runs under (``account_key``); ``None`` — nobody has said which.
    account: str | None = None


@dataclass(frozen=True)
class Readiness:
    message: str
    access: Access | None = None


def find_cli(provider: Provider) -> str | None:
    executable = shutil.which(provider)
    if executable is None and provider == "codex":
        # A terminal started by ChatGPT may have the bundled CLI on PATH; launchd may not.
        executable = shutil.which(str(DESKTOP_CODEX))
    return executable


def codex_cli(executable: str) -> list[str]:
    return [
        executable, "-c", 'cli_auth_credentials_store="file"', "-c", 'forced_login_method="chatgpt"',
    ]


def _codex_exec(assignment: Assignment, executable: str) -> list[str]:
    return [
        *codex_cli(executable), "exec", "--approve-for-me", "--json",
        "--model", assignment.model, "-c", f"model_reasoning_effort={json.dumps(assignment.effort)}",
        "-c", f"project_doc_max_bytes={CODEX_PROJECT_DOC_MAX_BYTES}",
    ]


def _claude_print(assignment: Assignment, executable: str, prompt: str) -> list[str]:
    return [
        executable, "-p", prompt,
        "--model", assignment.model,
        "--effort", assignment.effort,
        "--permission-mode", "auto",
        "--settings", json.dumps({"outputStyle": "default"}),
        "--output-format", "stream-json", "--verbose",
    ]


def command(assignment: Assignment, executable: str, prompt: str, name: str, session: str | None = None) -> list[str]:
    """A fresh agent's command; *session* — the id a Claude session gets, so that it can be gone on with."""
    if assignment.provider == "codex":
        return [*_codex_exec(assignment, executable), prompt]
    named = ["--name", name] + (["--session-id", session] if session else [])
    return _claude_print(assignment, executable, prompt) + named


def resume_command(assignment: Assignment, executable: str, session: str, prompt: str) -> list[str]:
    """The command that goes on with the agent's *session*: *prompt* is its next message."""
    if assignment.provider == "codex":
        return [*_codex_exec(assignment, executable), "resume", session, prompt]
    return _claude_print(assignment, executable, prompt) + ["--resume", session]


def open_to_others(path: Path) -> bool:
    """Whether anybody but its owner may read (or change) the file of a secret."""
    try:
        return bool(path.stat().st_mode & 0o077)
    except OSError:
        return False


def secret(ref: SecretRef) -> str | None:
    """The secret *ref* names, or ``None`` when it is not there, or lies in a file others may read."""
    if ref.kind == "env":
        return os.environ.get(ref.name) or None
    if ref.kind == "file":
        try:
            return None if open_to_others(ref.path) else ref.path.read_text(encoding="utf-8").strip() or None
        except (OSError, ValueError):
            return None
    try:
        done = subprocess.run(
            ["security", "find-generic-password", "-a", getpass.getuser(), "-s", ref.name, "-w"],
            capture_output=True, text=True, timeout=PROBE_TIMEOUT,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return (done.stdout.strip() or None) if done.returncode == 0 else None


def keychain_input(user: str, service: str, token: str) -> str:
    """Pass the token to security on stdin, keeping it out of the process list."""
    return f"add-generic-password -U -a {user} -s {service} -w {token}\n"


def _to_keychain(ref: SecretRef, token: str) -> str:
    """Store *token* in the keychain; what went wrong, or an empty string."""
    done = subprocess.run(["security", "-i"], input=keychain_input(getpass.getuser(), ref.name, token),
                          capture_output=True, text=True)
    return "" if done.returncode == 0 and secret(ref) == token else done.stderr.strip() or "it holds another one"


def _to_file(ref: SecretRef, token: str) -> str:
    """Store *token* in the file only its owner may read; what went wrong, or an empty string."""
    try:
        ref.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with open(os.open(ref.path, os.O_WRONLY | os.O_CREAT, 0o600), "w", encoding="utf-8") as out:
            os.fchmod(out.fileno(), 0o600)  # before the token is in it: the file may have been there, open to others
            out.truncate()
            out.write(f"{token}\n")
    except OSError as error:
        return str(error)
    return ""


#: What to write on a system without a keychain.
NAME_A_FILE = "the keychain is macOS's own, name a file in taskodel.ini: claude_token = file:~/.config/taskodel/claude-token"


def pin_claude(ref: SecretRef | None, read_token=getpass.getpass) -> int:
    """Store the Claude token the board runs under where the settings say: in the keychain or in a file."""
    if ref is None:
        print("[accounts] has no claude_token — the board does not need Claude")
        return 1
    if ref.kind == "keychain" and not host.is_mac():
        print(NAME_A_FILE)
        return 1
    if ref.kind == "env":
        print(f"the token comes from the environment ({ref.name}) — no pin is needed")
        return 1
    token = "".join(read_token("The token from claude setup-token (the input is hidden): ").split())
    if not TOKEN_SHAPE.fullmatch(token):
        print("this is not a token of claude setup-token (one begins with sk-ant-) — nothing is stored")
        return 1
    where, store = ("keychain", _to_keychain) if ref.kind == "keychain" else ("file", _to_file)
    if wrong := store(ref, token):
        print(f"the {where} did not take the token: {wrong}", file=sys.stderr)
        return 1
    print(f"the token is stored in the {where} ({ref.name}); Claude's runs will go under it")
    return 0


def _sign_in_command(word: str, account: str) -> str:
    """The command that signs *account* in, as a hint shows it."""
    return board_command(f"{word} --account={alias_of(account)}" if alias_of(account) else word)


def _no_token(ref: SecretRef, account: str) -> str:
    """Why the token *ref* of *account* names is not there, and what to do."""
    if ref.kind == "env":
        return f"in the environment ({ref.name})"
    if ref.kind == "file" and open_to_others(ref.path):
        return f"in the file: others may read it — chmod 600 {ref.name}"
    if ref.kind == "keychain" and not host.is_mac():
        return f"in the keychain: {NAME_A_FILE}"
    return f"in the {ref.kind} — {_sign_in_command('pin', account)}"


def claude_environment(base: Mapping[str, str], token: str) -> dict[str, str]:
    environment = {name: value for name, value in base.items() if name not in CLAUDE_LOGIN_OVERRIDES}
    environment["CLAUDE_CODE_OAUTH_TOKEN"] = token
    environment.setdefault(CLAUDE_BACKGROUND_WAIT, str(CLAUDE_BACKGROUND_WAIT_MS))
    return environment


def codex_environment(codex_home: Path) -> dict[str, str]:
    environment = {name: value for name, value in os.environ.items() if name not in CODEX_LOGIN_OVERRIDES}
    environment["CODEX_HOME"] = str(codex_home)
    return environment


def codex_login(codex_home: Path | None) -> int:
    """Sign in to ChatGPT in the board's own Codex profile."""
    if codex_home is None:
        print("[accounts] has no codex_home — the board does not need Codex")
        return 1
    executable = find_cli("codex")
    if executable is None:
        print("Codex CLI not found", file=sys.stderr)
        return 1
    try:
        codex_home.mkdir(mode=0o700, parents=True, exist_ok=True)
        return subprocess.run([*codex_cli(executable), "login"], env=codex_environment(codex_home)).returncode
    except OSError as error:
        print(f"Codex: {error}", file=sys.stderr)
        return 1


def _check_codex(executable: str, codex_home: Path, account: str) -> Readiness:
    name = account_name(account)
    missing = Readiness(f"{name}: the board needs a sign-in to ChatGPT — {_sign_in_command('codex-login', account)}")
    if not codex_home.is_dir():
        return missing
    environment = codex_environment(codex_home)
    try:
        done = subprocess.run(
            [*codex_cli(executable), "login", "status"], env=environment,
            capture_output=True, text=True, timeout=PROBE_TIMEOUT,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return Readiness(f"{name}: could not check the sign-in ({error})")
    if done.returncode != 0 or "Logged in using ChatGPT" not in done.stdout + done.stderr:
        return missing
    return Readiness(f"{name}: the sign-in with ChatGPT is confirmed for the board's profile",
                     Access(executable, environment, account))


def claude_account(access: Access) -> str:
    name = account_name(access.account or "claude")
    try:
        done = subprocess.run(
            [access.executable, "auth", "status", "--json"], env=access.environment,
            capture_output=True, text=True, timeout=PROBE_TIMEOUT,
        )
        seen = json.loads(done.stdout)
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return f"{name}: the token is pinned, could not check the account"
    who = seen.get("email") or seen.get("authMethod") or "?"
    org = f" ({seen['orgName']})" if seen.get("orgName") else ""
    return f"{name}: {who}{org}"


def check(account: str, accounts: Accounts, *, identify: bool = False) -> Readiness:
    """Whether a runner can run under *account*, one of the board's *accounts*, and how."""
    provider, name = provider_of(account), account_name(account)
    executable = find_cli(provider)
    if executable is None:
        return Readiness(f"{provider}: CLI not found")
    if provider == "codex":
        home = accounts.codex.get(account)
        return _check_codex(executable, home, account) if home else Readiness(f"{name}: not in [accounts]")
    ref = accounts.claude.get(account)
    if ref is None:
        return Readiness(f"{name}: not in [accounts]")
    token = secret(ref)
    if token is None:
        return Readiness(f"{name}: the board's token is not available {_no_token(ref, account)}")
    access = Access(executable, claude_environment(os.environ, token), account)
    return Readiness(claude_account(access) if identify else f"{name}: the board's token is pinned", access)
