# SPDX-License-Identifier: MIT
# Copyright (c) 2026 alboro <alboro@users.noreply.github.com>

"""``check``: is the board's settings complete — rules, role sections, strategy."""

from __future__ import annotations

from tests.support import DEMO_INI, RULES


def _problems(project, check):
    board = project.board()
    return check.problems(board, project.strategy(board))


def test_the_demo_board_is_complete(project, check, cli, capsys):
    assert _problems(project, check) == []

    assert cli.main(["check", "--project", str(project.dir)]) == 0
    assert capsys.readouterr().out == "Board settings: everything is in place\n"


def test_a_missing_role_section_is_named(project, check, cli, capsys):
    project.write_rules(RULES.replace("## 2. Планировщик\n", "## 2. Планировщики\n"))

    assert _problems(project, check) == [
        "the rules (docs/tasks/README.md) have no section «2. Планировщик» (role planner)",
    ]
    assert cli.main(["check", "--project", str(project.dir)]) == 1
    assert "have no section «2. Планировщик» (role planner)" in capsys.readouterr().out


def test_a_role_a_person_plays_needs_no_section(project, check):
    project.write_rules(RULES.replace("## 1. Спецификатор\n", ""))

    assert _problems(project, check) == []


def test_a_section_may_lie_in_any_of_the_rules_files(project, check):
    project.write_ini(DEMO_INI.replace("rules = docs/tasks/README.md", "rules = docs/tasks/README.md, docs/roles.md"))
    project.write_rules(RULES.replace("## 2. Планировщик\n", ""))
    assert _problems(project, check) == ["no rules file docs/roles.md",
                                         "the rules (docs/tasks/README.md, docs/roles.md) have no section "
                                         "«2. Планировщик» (role planner)"]

    (project.dir / "docs" / "roles.md").write_text("# Роли\n\n## 2. Планировщик\n\nтекст\n", encoding="utf-8")
    assert _problems(project, check) == []


def test_a_section_may_lie_in_rules_outside_the_project(project, check, monkeypatch, tmp_path):
    shared = tmp_path / "home" / "shared" / "rules.md"
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    project.write_ini(DEMO_INI.replace("rules = docs/tasks/README.md", "rules = ~/shared/rules.md, docs/tasks/README.md"))
    project.write_rules("# Своё\n")
    assert _problems(project, check)[0] == f"no rules file {shared}"

    shared.parent.mkdir(parents=True)
    shared.write_text(RULES, encoding="utf-8")
    assert _problems(project, check) == []


def test_a_strategy_that_does_not_answer_fails_the_check(project, cli, capsys):
    (project.dir / "board").mkdir()
    (project.dir / "board" / "empty.py").write_text("def make_strategy(settings, project_dir, roles):\n"
                                                    "    return object()\n", encoding="utf-8")
    project.write_ini(DEMO_INI.replace("rules = docs/tasks/README.md",
                                       "strategy = board/empty.py\nrules = docs/tasks/README.md")
                      .split("[folders]")[0])

    assert cli.main(["check", "--project", str(project.dir)]) == 1
    assert "tasks, where, has_section, fingerprint, locator" in capsys.readouterr().err


def test_start_refuses_a_board_the_check_finds_incomplete(project, cli, launchd, monkeypatch, capsys):
    monkeypatch.setattr(launchd, "_launchctl", lambda *args: (_ for _ in ()).throw(AssertionError("launchctl")))
    project.write_rules(RULES.replace("## 4. Ревьюер\n", ""))

    assert cli.main(["start", "--project", str(project.dir)]) == 1
    assert "have no section «4. Ревьюер» (role reviewer)" in capsys.readouterr().out
