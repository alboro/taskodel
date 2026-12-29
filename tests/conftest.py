# SPDX-License-Identifier: MIT
# Copyright (c) 2026 alboro <alboro@users.noreply.github.com>

"""The modules under test as fixtures, and a demo project kept away from the real home and accounts."""

from __future__ import annotations

import importlib
from pathlib import Path

import pytest

from tests.support import DEMO_INI, RULES, Project


def _module(name: str):
    return importlib.import_module(f"taskodel.{name}")


@pytest.fixture
def settings():
    return _module("settings")


@pytest.fixture
def runners():
    return _module("runners")


@pytest.fixture
def activity():
    return _module("activity")


@pytest.fixture
def strategy():
    return _module("strategy")


@pytest.fixture
def folders():
    return _module("folders")


@pytest.fixture
def properties():
    return _module("properties")


@pytest.fixture
def old_lines():
    return _module("old_lines")


@pytest.fixture
def migration():
    return _module("migration")


@pytest.fixture
def queue():
    return _module("queue")


@pytest.fixture
def state():
    return _module("state")


@pytest.fixture
def daemon():
    return _module("daemon")


@pytest.fixture
def locks():
    return _module("locks")


@pytest.fixture
def gate():
    return _module("gate")


@pytest.fixture
def status():
    return _module("status")


@pytest.fixture
def launchd():
    return _module("launchd")


@pytest.fixture
def program():
    return _module("program")


@pytest.fixture
def systemd():
    return _module("systemd")


@pytest.fixture
def host():
    return _module("host")


@pytest.fixture(autouse=True)
def mac(host, monkeypatch):
    """The machine is a Mac, wherever the tests run; a test of Linux says so (``linux``)."""
    monkeypatch.setattr(host, "SYSTEM", "darwin")


@pytest.fixture
def linux(mac, host, monkeypatch):
    monkeypatch.setattr(host, "SYSTEM", "linux")


@pytest.fixture
def check():
    return _module("check")


@pytest.fixture
def cli():
    return _module("cli")


@pytest.fixture
def home(tmp_path, monkeypatch) -> Path:
    """A home of the test's own: ``~`` in the settings, LaunchAgents."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    return home


@pytest.fixture
def no_accounts(runners, monkeypatch):
    """No keychain, no real CLI: the owner's accounts stay out of the tests."""
    monkeypatch.setattr(runners, "secret", lambda ref: None)
    monkeypatch.setattr(runners, "claude_account", lambda access: "Claude: a test account")
    monkeypatch.setattr(runners, "find_cli", lambda provider: provider)
    return runners


@pytest.fixture
def project(tmp_path, home, no_accounts, settings, strategy) -> Project:
    """The demo project (``tests/support.py``): settings, rules, empty board."""
    made = Project(tmp_path / "demo", settings, strategy)
    made.dir.mkdir()
    made.write_ini(DEMO_INI)
    made.write_rules(RULES)
    return made
