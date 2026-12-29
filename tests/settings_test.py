# SPDX-License-Identifier: MIT
# Copyright (c) 2026 alboro <alboro@users.noreply.github.com>

"""``taskodel.ini``: the project's roles, their runners, its accounts and its strategy."""

from __future__ import annotations

import pytest

from tests.support import DEMO_INI, ONE_ROLE_INI


def _broken(project, settings, old: str, new: str, pattern: str) -> None:
    assert old in DEMO_INI, old
    project.write_ini(DEMO_INI.replace(old, new, 1))
    with pytest.raises(settings.SettingsError, match=pattern):
        project.board()


def test_roles_come_from_the_settings_in_their_order(project):
    board = project.board()

    assert [(r.key, r.title, r.number, r.section, r.runs) for r in board.roles] == [
        ("specifier", "спецификатор", 1, "1. Спецификатор", False),
        ("planner", "планировщик", 2, "2. Планировщик", True),
        ("realizator", "реализатор", 3, "3. Реализатор", True),
        ("reviewer", "ревьюер", 4, "4. Ревьюер", True),
    ]
    assert board.role("realizator").needs_section == "Технический план"
    assert (board.role("planner").deps_reached, board.role("realizator").deps_reached) == ("realizator", "done")
    assert board.role("reviewer").deps_reached is None


# The planner writes into its own task, so it runs beside the roles that change the code.
def test_roles_wait_for_each_other_in_a_lane_and_a_role_without_one_is_in_the_common_lane(project):
    board = project.board()

    assert [(role.key, role.lane) for role in board.queue_roles] == [
        ("reviewer", "main"), ("realizator", "main"), ("planner", "plan"),
    ]
    assert board.lanes == ("main", "plan")


@pytest.mark.parametrize(("old", "new", "section"), [
    ("lane = plan", "lane = Plan", "planner"),
    ("lane = plan", "lane = 2 plan", "planner"),
    ("title = спецификатор\n", "title = спецификатор\nlane = spec\n", "specifier"),
])
def test_a_lane_is_a_plain_name_of_a_role_the_daemon_plays(project, settings, old, new, section):
    _broken(project, settings, old, new, rf"\[role\.{section}\] lane")


def test_a_later_role_is_taken_first_and_a_role_without_presets_is_a_persons(project):
    board = project.board()

    assert [role.key for role in board.queue_roles] == ["reviewer", "realizator", "planner"]
    assert board.stages == ("backlog", "specifier", "planner", "realizator", "reviewer", "done")


def test_the_board_knows_its_project_and_where_its_logs_go(project):
    board = project.board()

    assert board.project == "demo"
    assert board.label == "local.demo.board-daemon"
    assert board.project_dir == project.dir
    assert board.logs == project.dir / ".board-logs"
    assert board.rules == ("docs/tasks/README.md",)
    assert (board.branch, board.remote) == ("main", "origin")


def test_without_a_strategy_line_the_tasks_lie_in_folders(project):
    board = project.board()

    assert board.strategy == "folders"
    assert board.strategy_settings["planner"] == "2-plan"
    assert board.strategy_settings["root"] == "docs/tasks"


def test_rules_may_be_several_files_read_in_order(project):
    project.write_ini(DEMO_INI.replace("rules = docs/tasks/README.md", "rules = docs/tasks/README.md, docs/roles.md"))

    assert project.board().rules == ("docs/tasks/README.md", "docs/roles.md")


# Several projects keep one file of common rules outside them all, each beside its own.
def test_rules_may_lie_outside_the_project(project, monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    project.write_ini(DEMO_INI.replace("rules = docs/tasks/README.md", "rules = ~/shared/rules.md, docs/tasks/README.md"))

    assert project.board().rules == (str(tmp_path / "home" / "shared" / "rules.md"), "docs/tasks/README.md")


# A role's preset on the other runner stands by: it plays while the role's own runner is
# limited or not ready.
def test_each_role_defaults_to_its_preset_with_its_preset_of_the_other_runner_standing_by(project, settings, runners):
    chosen = settings.assignments(project.board())

    assert list(chosen) == ["reviewer", "realizator", "planner"]
    assert chosen["realizator"] == runners.Assignment(
        "claude", "sonnet", "high", runners.QuotaFallback(20, "gpt-6.2-sol", "high"),
        runners.Assignment("codex", "gpt-6.2-sol", "high"),
    )
    assert chosen["planner"] == runners.Assignment(
        "claude", "opus", "xhigh", standby=runners.Assignment("codex", "gpt-6.2-astra", "xhigh"))
    assert chosen["reviewer"] == runners.Assignment(
        "claude", "opus", "high", standby=runners.Assignment("codex", "gpt-6.2-astra", "high"))


def test_an_override_changes_only_its_role_and_the_default_stands_by(project, settings, runners):
    chosen = settings.assignments(project.board(), {"planner": "opus", "realizator": "codex"})

    assert chosen["realizator"] == runners.Assignment(
        "codex", "gpt-6.2-sol", "high", standby=runners.Assignment("claude", "sonnet", "high"))
    assert chosen["planner"].label == "claude opus/xhigh"
    assert chosen["reviewer"].label == "claude opus/high"


def test_the_standby_is_the_first_preset_of_the_other_runner_and_none_without_one(project, settings, runners):
    project.write_ini(DEMO_INI.replace(
        "preset.codex = codex gpt-6.2-astra xhigh\n",
        "preset.codex = codex gpt-6.2-astra xhigh\npreset.fast = claude sonnet medium\n"
        "preset.mini = codex gpt-6.2-mini low\n", 1,
    ))
    board = project.board()

    chosen = settings.assignments(board, {"planner": "fast"})

    assert chosen["planner"].standby == runners.Assignment("codex", "gpt-6.2-astra", "xhigh")
    assert settings.assignments(board, {"planner": "mini"})["planner"].standby == runners.Assignment(
        "claude", "opus", "xhigh")
    project.write_ini(ONE_ROLE_INI)
    assert settings.assignments(project.board())["doer"].standby is None


def test_an_unknown_preset_names_the_choices(project, settings):
    with pytest.raises(settings.SettingsError, match="realizator — available: sonnet, codex, got 'x'"):
        settings.assignments(project.board(), {"realizator": "x"})


def test_a_role_can_select_a_new_named_preset(project, settings, runners):
    project.write_ini(DEMO_INI.replace(
        "preset.codex = codex gpt-6.2-astra xhigh\n",
        "preset.codex = codex gpt-6.2-astra xhigh\npreset.fast = claude sonnet medium\n", 1,
    ))

    chosen = settings.assignments(project.board(), {"planner": "fast"})

    assert chosen["planner"] == runners.Assignment(
        "claude", "sonnet", "medium", standby=runners.Assignment("codex", "gpt-6.2-astra", "xhigh"))


def test_one_role_at_the_board_root_and_no_codex(project, settings):
    project.write_ini(ONE_ROLE_INI)

    board = project.board()

    assert [role.key for role in board.roles] == ["doer"]
    assert [role.key for role in board.queue_roles] == ["doer"]
    assert list(settings.assignments(board)) == ["doer"]
    assert board.accounts.codex == {}
    assert board.label == "local.site.board-daemon"


def test_secrets_are_named_never_written(project, runners, home):
    accounts = project.board().accounts

    assert accounts.claude == {"claude": runners.SecretRef("keychain", "demo-board-claude-token")}
    assert accounts.codex == {"codex": home / ".codex-demo-board"}

    project.write_ini(DEMO_INI.replace("keychain:demo-board-claude-token", "env:DEMO_BOARD_TOKEN"))
    assert project.board().accounts.claude == {"claude": runners.SecretRef("env", "DEMO_BOARD_TOKEN")}


def test_a_token_itself_is_not_a_place_to_take_it_from(project, settings):
    _broken(project, settings, "keychain:demo-board-claude-token", "sk-ant-oat01-abcdefghijklmnopqrstuvwxyz",
            r"\[accounts\] claude_token")


def test_a_claude_role_needs_the_claude_token(project, settings):
    _broken(project, settings, "claude_token = keychain:demo-board-claude-token\n", "", r"\[accounts\] claude_token")


def test_a_codex_preset_needs_the_codex_profile(project, settings):
    _broken(project, settings, "codex_home = ~/.codex-demo-board\n", "", r"\[accounts\] codex_home")


def test_an_invalid_default_names_its_role(project, settings):
    _broken(project, settings, "default = opus", "default = unknown", r"\[role\.planner\] default")


def test_presets_need_a_default_and_a_default_needs_presets(project, settings):
    _broken(project, settings, "default = opus\npreset.opus = claude opus high",
            "preset.opus = claude opus high", r"\[role\.reviewer\] default")
    _broken(project, settings, "title = спецификатор\n", "title = спецификатор\ndefault = opus\n",
            r"\[role\.specifier\] default")


@pytest.mark.parametrize("preset", ["claude sonnet", "gemini pro high", "claude opus high extra"])
def test_a_preset_is_runner_model_and_effort(project, settings, preset):
    _broken(project, settings, "preset.codex = codex gpt-6.2-astra xhigh\n",
            f"preset.codex = codex gpt-6.2-astra xhigh\npreset.fast = {preset}\n", r"\[role\.planner\] preset\.fast")


@pytest.mark.parametrize(("old", "new"), [
    ("quota_switch_to = codex", "quota_switch_to = sonnet"),
    ("quota_below = 20", "quota_below = 0"),
    ("quota_below = 20", "quota_below = много"),
    ("quota_below = 20\n", ""),
])
def test_the_quota_switches_to_a_codex_preset_below_a_percent(project, settings, old, new):
    _broken(project, settings, old, new, r"\[role\.realizator\] quota_")


def test_deps_reached_names_a_role_or_done(project, settings):
    _broken(project, settings, "deps_reached = realizator", "deps_reached = tester", r"\[role\.planner\] deps_reached")


def test_an_unknown_key_is_named(project, settings):
    _broken(project, settings, "deps_reached = realizator", "deps_reach = realizator", r"\[role\.planner\].*deps_reach")


def test_an_unknown_section_is_named(project, settings):
    _broken(project, settings, "[folders]", "[folder]\nroot = x\n\n[folders]", r"\[folder\]")


@pytest.mark.parametrize("key", ["done", "backlog", "root", "project", "interval", "once", "write", "help", "Planner",
                                 "2nd"])
def test_a_role_key_is_a_plain_name_and_not_a_word_the_board_uses(project, settings, key):
    _broken(project, settings, "[role.reviewer]", f"[role.{key}]", rf"\[role\.{key}\]")


@pytest.mark.parametrize("key", ["project", "rules", "logs", "branch", "remote"])
def test_a_missing_board_key_is_named(project, settings, key):
    line = next(line for line in DEMO_INI.splitlines(keepends=True) if line.startswith(f"{key} = "))
    _broken(project, settings, line, "", rf"\[board\] {key}")


def test_a_project_without_settings_is_not_a_board(tmp_path, settings):
    with pytest.raises(settings.SettingsError, match="taskodel.ini"):
        settings.load_board(tmp_path)


@pytest.mark.parametrize(("old", "new"), [
    ("quota_below = 20\n", "week_below = 0\n"),
    ("quota_below = 20\n", "week_below = мало\n"),
    ("quota_switch_to = codex\n", "week_below = 10\n"),
    ("quota_below = 20\nquota_switch_to = codex\n", "week_below = 10\n"),
])
def test_the_weekly_threshold_goes_with_the_quota_switch(project, settings, old, new):
    _broken(project, settings, old, new, r"\[role\.realizator\] (quota_|week_below)")


def test_the_quota_switch_may_watch_the_weekly_window_alone(project, settings):
    project.write_ini(DEMO_INI.replace("quota_below = 20\n", "week_below = 10\n"))

    quota = project.board().role("realizator").quota

    assert (quota.below_percent, quota.week_below, quota.model) == (None, 10, "gpt-6.2-sol")


@pytest.mark.parametrize(("old", "new"), [
    ("title = спецификатор\n", "title = спецификатор\ngate = make test\n"),
    ("title = ревьюер\n", "title = ревьюер\ngate =\n"),
])
def test_a_gate_is_a_command_of_a_role_the_daemon_plays(project, settings, old, new):
    _broken(project, settings, old, new, r"\[role\.\w+\] gate")


def test_a_gate_is_read_whole(project, settings):
    project.write_ini(DEMO_INI.replace("title = ревьюер\n", "title = ревьюер\ngate = make test ARGS=-q; echo\n"))

    assert project.board().role("reviewer").gate == "make test ARGS=-q; echo"
    assert project.board().role("realizator").gate is None
