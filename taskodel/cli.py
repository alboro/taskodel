# SPDX-License-Identifier: MIT
# Copyright (c) 2026 alboro <alboro@users.noreply.github.com>

"""``bin/taskodel <command> [--project DIR]``: the commands of a project's board.

    taskodel status        what the daemon does, what comes next, what waits for the owner
    taskodel check         is the board's settings complete: rules, a section for each role
    taskodel init          check the settings, then let the strategy make its structure (folders)
    taskodel start         check, then switch the daemon on in launchd, on Linux in systemd (it survives a crash)
    taskodel stop          switch it off until ``start``; a started run finishes
    taskodel run           in the foreground, until Ctrl-C (``--once``: one task, wait for its run)
    taskodel pin           store the Claude account's token where the settings say: the keychain or a file
                           (``--account=<name>``: that of a spare account, claude_token.<name>)
    taskodel codex-login   sign in to the board's own Codex profile
    taskodel migrate       show how the task files get the properties header for their old lines (``--write``: do it)

A role the daemon plays has an option of its own, named after the role (``--planner=codex``):
the preset to play it with this time. A project's commands (its Makefile, say) call this one.
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Mapping
from pathlib import Path

from . import check, daemon, keeper, migration, runners, settings, status
from .settings import Board, Role, SettingsError
from .strategy import Strategy, StrategyError, load_strategy

COMMANDS = ("run", "status", "check", "init", "start", "stop", "pin", "codex-login", "migrate")
DEFAULT_COMMAND = "run"
DEFAULT_INTERVAL = 60
HELP = ("-h", "--help")


def _head() -> argparse.ArgumentParser:
    """The command and the project: all that is needed to read the settings and learn the roles' options."""
    parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    parser.add_argument("command", nargs="?", default=DEFAULT_COMMAND)
    parser.add_argument("--project")
    return parser


def _option(role: Role) -> str:
    # A name of its own, so that a role may be called like the parser's own fields (``command``).
    return f"role_{role.key}"


def _parser(roles: tuple[Role, ...], commands: tuple[str, ...]) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="taskodel", description="The board of a project and its daemon.", epilog=__doc__.split("\n\n", 1)[1],
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("command", nargs="?", default=DEFAULT_COMMAND, choices=commands)
    parser.add_argument("--project", help="the project's folder; the current folder without it")
    parser.add_argument("--interval", type=int, default=DEFAULT_INTERVAL, help="run: seconds between looks at the board")
    parser.add_argument("--once", action="store_true", help="run: take one task, wait for its run, stop")
    parser.add_argument("--write", action="store_true", help="migrate: rewrite the task files, not only show how")
    parser.add_argument("--account", metavar="NAME", help="pin: the spare account claude_token.<NAME>, not the main one")
    for role in roles:
        parser.add_argument(
            f"--{role.key}", dest=_option(role), metavar="PRESET", default=os.environ.get(role.key) or None,
            help=f"the preset that plays the role «{role.title}»: {', '.join(role.presets)}",
        )
    return parser


def _refuse(error: Exception) -> int:
    print(f"Board: {error}", file=sys.stderr)
    return 1


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    head, _ = _head().parse_known_args(argv)
    project_dir = Path(head.project) if head.project else Path.cwd()
    try:
        board = settings.load_board(project_dir)
    except SettingsError as error:
        if any(word in HELP for word in argv):
            _parser((), COMMANDS).parse_args(argv)  # prints the help and exits; the roles' options need the settings
        return _refuse(error)
    args = _parser(board.queue_roles, COMMANDS).parse_args(argv)
    agent = keeper.of_this_machine().agent_file(board)
    if args.command == "stop":
        return keeper.of_this_machine().stop(board, agent)
    if args.command == "pin":
        return _pin(board, args.account)
    if args.command == "codex-login":
        return runners.codex_login(board.accounts.codex_home)
    overrides = {role.key: value for role in board.queue_roles if (value := getattr(args, _option(role)))}
    try:
        assignments = settings.assignments(board, overrides)
        return _board_command(args, board, load_strategy(board), assignments, overrides, agent)
    except (SettingsError, StrategyError) as error:
        return _refuse(error)


def _pin(board: Board, name: str | None) -> int:
    """Store the token of the board's Claude account, or of the spare one called *name*."""
    if name is None:
        return runners.pin_claude(board.accounts.claude_token)
    spares = board.accounts.claude_spares
    if name not in spares:
        there = f"there are: {', '.join(spares)}" if spares else "there is no spare account"
        return _refuse(SettingsError(f"{settings.SETTINGS_FILE}: [accounts] has no {settings.SPARE_PREFIX}{name}, {there}"))
    return runners.pin_claude(spares[name], spare=True)


def _board_command(
    args: argparse.Namespace, board: Board, strategy: Strategy, assignments: Mapping[str, runners.Assignment],
    overrides: Mapping[str, str], agent: Path,
) -> int:
    """The commands that look at the board's tasks."""
    if args.command == "status":
        lines = status.status_lines(board, strategy, assignments, agent)
        if sys.stdout.isatty() and not os.environ.get("NO_COLOR"):
            lines = status.painted(lines)
        print("\n".join(lines))
        return 0
    if args.command == "migrate":
        return migration.report(board, strategy, args.write)
    if args.command == "check":
        return check.report(check.problems(board, strategy))
    if args.command == "init":
        made = check.init_board(board, strategy)
        print("\n".join(f"made: {path}" for path in made) if made else "nothing to make")
        return check.report(check.problems(board, strategy))
    if args.command == "start":
        if found := check.problems(board, strategy):
            check.report(found)
            return 1
        return keeper.of_this_machine().start(board, agent, overrides)
    return daemon.serve(board, strategy, assignments, args.interval, args.once)
