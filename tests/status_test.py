# SPDX-License-Identifier: MIT
# Copyright (c) 2026 alboro <alboro@users.noreply.github.com>

"""``status``: what the daemon is doing, what comes next, what waits for the owner.

Anyone, a person or an agent asked to, can learn what the daemon is busy with; the
daemon itself is meant to be on all the time.
"""

from __future__ import annotations

import json
from datetime import datetime

from tests.support import FABLE_INI, ONE_ROLE_INI, codex_rate_limits, event


def _lines(project, settings, status, assignments=None):
    board = project.board()
    chosen = assignments if assignments is not None else settings.assignments(board)
    return status.status_lines(board, project.strategy(board), chosen, project.dir / "agent.plist")


def _record(state, **fields):
    given = dict(role="reviewer", place="4-review", task="docs/tasks/4-review/287-b.md", label="287",
                 fingerprint="-", provider="claude", model="opus", effort="xhigh", pid=1, log="run.jsonl",
                 started=state.now())
    given.update(fields)
    return state.RunRecord(**given)


def test_status_names_the_run_its_last_step_and_what_comes_next(project, daemon, state, settings, status):
    project.task("4-review", "287-b.md", "**Зависит от:** —")
    project.task("2-plan", "204-a.md", "**Зависит от:** —")
    project.logs.mkdir()
    (project.logs / "run.jsonl").write_text(event(type="assistant", message={"content": [
        {"type": "tool_use", "name": "Bash", "input": {"description": "Read the task's diff"}},
    ]}), encoding="utf-8")
    state.save_state(project.logs, state.State(runs=[_record(state)]))
    board_lock = daemon.try_lock(project.logs)  # the run holds the board
    try:
        lines = _lines(project, settings, status)
    finally:
        daemon.os.close(board_lock)

    assert lines[0] == "Доска: demo"
    assert lines[1] == "Демон: не запущен"
    assert lines[2] == "launchd: выключен"
    assert lines[3].startswith("Claude: токен доски недоступен")
    assert lines[4].startswith("Codex: нужен вход в ChatGPT для доски")
    assert ("Роли: ревьюер — claude opus/high (запасной — codex gpt-6.2-astra/high), реализатор — claude sonnet/high "
            "(запасной — codex gpt-6.2-sol/high, он же при остатке за 5 ч < 20 %), "
            "планировщик — claude opus/xhigh (запасной — codex gpt-6.2-astra/xhigh)") in lines
    assert "Лимиты: Claude — не исчерпан, Codex — не исчерпан" in lines
    assert any(line.startswith("Прогон: 4-review, задача 287 (claude opus/xhigh), идёт 0 мин") for line in lines)
    assert "  вызовов инструментов: 1; последний — Bash: Read the task's diff" in lines
    assert "Дальше по очереди: 2-plan/204-a.md (раннер недоступен)" in lines
    assert "Ждут владельца: нет" in lines


def test_a_lane_held_by_a_run_the_daemon_did_not_record_is_named(project, daemon, locks, settings, status):
    held = daemon.try_lock(project.logs, locks.lane_lock("plan"))
    try:
        lines = _lines(project, settings, status)
    finally:
        daemon.os.close(held)

    assert [line for line in lines if line.startswith("Прогон: ")] == [
        "Прогон: полоса plan занята, но демон не записал чем",
    ]


# A task waiting for the owner stays in its own place; status gathers them in one list.
def test_status_lists_the_tasks_waiting_for_the_owner_in_every_role(project, settings, status):
    project.task("1-spec", "290-a.md", "**Зависит от:** 255.\n\n**Ждёт владельца:** какие правила\nпервыми.")
    project.task("3-code", "297-b.md", "**Зависит от:** —.\n\n**Ждёт владельца:** этап 4 — "
                 + "перенос данных на рабочий сервер: нужно разрешение на запись; этап ведёт сессия с владельцем.")
    project.task("4-review", "287-c.md", "**Зависит от:** —")
    project.task("0-backlog", "150-d.md", "**Ждёт владельца:** когда-нибудь.")
    project.task("5-done", "100-e.md", "**Ждёт владельца:** выкат.")

    lines = _lines(project, settings, status)

    at = lines.index("Ждут владельца: 2")
    assert lines[at + 1] == "  1-spec/290-a.md — какие правила первыми."
    assert lines[at + 2].startswith("  3-code/297-b.md — этап 4 — перенос данных на рабочий сервер")
    assert lines[at + 2].endswith("…")
    assert not any("150-d.md" in line or "100-e.md" in line or "287-c.md" in line for line in lines[at:])


def test_status_tells_what_each_blocked_task_waits_for(project, settings, status):
    project.task("0-backlog", "150-a.md")
    project.task("1-spec", "290-b.md", "**Зависит от:** 150.")
    project.task("2-plan", "301-c.md", "**Зависит от:** 290, 100, 257.")
    project.task("3-code", "300-d.md", "**Зависит от:** 257, 150, 999, 100 (контракты).", plan=True)
    project.task("3-code", "302-e.md", "**Зависит от:** 257.\n\n**Ждёт владельца:** прослушивание.", plan=True)
    project.task("4-review", "257-f.md", "**Зависит от:** —")
    project.task("5-done", "100-g.md")

    lines = _lines(project, settings, status)

    at = lines.index("Заблокированы другими задачами: 2")
    assert lines[at + 1] == "  3-code/300-d.md — реализатор ждёт закрытия: 257 (ревьюер), 150 (бэклог), 999 (нет на доске)"
    assert lines[at + 2] == "  2-plan/301-c.md — планировщик ждёт, пока до роли «реализатор» дойдёт: 290 (спецификатор)"
    assert lines[at + 3].startswith("Ждут владельца: 1")


def test_a_board_with_nothing_blocked_says_so(project, settings, status):
    project.task("3-code", "300-a.md", "**Зависит от:** 100.", plan=True)
    project.task("5-done", "100-b.md")

    assert "Заблокированы другими задачами: нет" in _lines(project, settings, status)


def test_status_tells_a_run_that_ended_while_the_daemon_was_off(project, state, settings, status):
    project.task("3-code", "204-a.md", "**Зависит от:** —", plan=True)
    project.logs.mkdir()
    (project.logs / "run.jsonl").write_text(event(type="result", result="План готов.", total_cost_usd=4.0),
                                            encoding="utf-8")
    run = _record(state, role="planner", place="2-plan", task="docs/tasks/2-plan/204-a.md", label="204",
                  fingerprint="before the run")
    state.save_state(project.logs, state.State(runs=[run]))

    lines = _lines(project, settings, status)

    assert "Прогон: нет" in lines
    assert ("Прошлый прогон: 2-plan, задача 204 (claude opus/xhigh), "
            "закончен пока демон был выключен, задача сдвинулась, по ценам API ≈ $4.00") in lines


def test_a_task_unchanged_since_a_run_the_daemon_did_not_see_end_did_not_move(project, state, settings, status):
    project.task("2-plan", "204-a.md", "**Зависит от:** —")
    strategy = project.strategy()
    key = "docs/tasks/2-plan/204-a.md"
    run = _record(state, role="planner", place="2-plan", task=key, label="204", fingerprint=strategy.fingerprint(key))
    state.save_state(project.logs, state.State(runs=[run]))

    lines = _lines(project, settings, status)

    assert any(line.startswith("Прошлый прогон: 2-plan, задача 204") and line.endswith("задача не сдвинулась")
               for line in lines)


def test_status_tells_the_subscription_use_and_the_price_only_as_an_estimate(project, state, settings, status):
    project.logs.mkdir()
    (project.logs / "run.jsonl").write_text("\n".join([
        event(type="rate_limit_event", rate_limit_info={"unifiedWindows": {
            "five_hour": {"utilization": 0.1, "resetsAt": 1796603400},
            "seven_day": {"utilization": 0.09, "resetsAt": 1796972400},
        }}),
        event(type="result", result="Готово.", total_cost_usd=3.64),
    ]), encoding="utf-8")
    last = _record(state, label="204", finished="t", exit_code=0, moved=True)
    state.save_state(project.logs, state.State(last=last))

    lines = _lines(project, settings, status)

    assert any(line.endswith(", задача сдвинулась, по ценам API ≈ $3.64") for line in lines)
    assert any(line.startswith("Подписка Claude: за 5 часов израсходовано 10 % (сброс ")
               and "за неделю израсходовано 9 %" in line
               for line in lines)


# Both runners' limits, and where a task goes while its role's own runner is spent.
def test_status_tells_each_runner_s_limit_and_where_the_next_tasks_go(project, daemon, state, settings, status,
                                                                      activity, runners, monkeypatch):
    project.task("4-review", "287-b.md")
    project.task("3-code", "300-c.md", plan=True)
    monkeypatch.setattr(runners, "check", lambda provider, accounts, identify=False:
                        runners.Readiness(f"{provider}: готов", runners.Access(provider, {})))
    claude = activity.LimitHit(int(daemon.time.time()) + 3600, "five_hour")
    state.save_state(project.logs, state.State(limits={"claude": claude}))

    lines = _lines(project, settings, status, settings.assignments(project.board(), {"realizator": "codex"}))

    assert f"Лимиты: Claude — исчерпан до {daemon.reset_time(claude)}, Codex — не исчерпан" in lines
    assert "Дальше по очереди: 4-review/287-b.md (пойдёт на Codex), 3-code/300-c.md" in lines


# A limit the daemon has learned and that has reset since is not shown.
def test_a_limit_that_has_reset_is_not_shown(project, daemon, state, settings, status, activity):
    gone = activity.LimitHit(int(daemon.time.time()) - daemon.RESUME_MARGIN_SECONDS - 1, None)
    state.save_state(project.logs, state.State(limits={"codex": gone}))

    assert "Лимиты: Claude — не исчерпан, Codex — не исчерпан" in _lines(project, settings, status)


# The state file of a daemon of an earlier version had Claude's limit alone.
def test_an_earlier_state_file_s_claude_pause_is_claude_s_limit(project, daemon, state, settings, status, activity):
    resets_at = int(daemon.time.time()) + 600
    project.logs.mkdir()
    (project.logs / "state.json").write_text(json.dumps({
        "stuck": {}, "paused_until": resets_at, "paused_window": "five_hour", "assignments": {
            "realizator": {"provider": "claude", "model": "sonnet", "effort": "high",
                           "quota_fallback": {"below_percent": 20, "model": "gpt-6.2-sol", "effort": "high"}},
        },
    }), encoding="utf-8")

    assert state.load_state(project.logs).limits == {"claude": activity.LimitHit(resets_at, "five_hour")}
    assert any(line.startswith("Лимиты: Claude — исчерпан до ") for line in _lines(project, settings, status))


def test_status_tells_codex_use_from_its_own_session_log(project, daemon, settings, status, home):
    soon = int(daemon.time.time()) + 3600
    session = home / ".codex-demo-board" / "sessions" / "2026" / "12" / "15" / "rollout-2026-12-15T02-31-46-x.jsonl"
    session.parent.mkdir(parents=True)
    session.write_text(codex_rate_limits(
        "2026-12-15T00:46:37.428Z", {"used_percent": 14.0, "window_minutes": 300, "resets_at": soon},
        {"used_percent": 2.0, "window_minutes": 10080, "resets_at": 1},  # reset long ago: not shown
    ) + "\n", encoding="utf-8")

    lines = _lines(project, settings, status)

    seen = datetime.fromisoformat("2026-12-15T00:46:37.428+00:00").astimezone()
    assert (f"Подписка Codex (по сессии {seen:%d.%m %H:%M}): за 5 часов израсходовано 14 % "
            f"(сброс {datetime.fromtimestamp(soon):%d.%m %H:%M})") in lines


def test_status_shows_the_active_assignment_instead_of_the_default(project, daemon, state, settings, status):
    board = project.board()
    state.save_state(project.logs, state.State(assignments=settings.assignments(board, {"realizator": "codex"})))
    lock = daemon.try_lock(project.logs, daemon.DAEMON_LOCK)
    try:
        lines = _lines(project, settings, status)
    finally:
        daemon.os.close(lock)

    assert any("реализатор — codex gpt-6.2-sol/high" in line for line in lines)


def test_skipped_tasks_are_named_by_their_place_in_the_project(project, state, settings, status):
    state.save_state(project.logs, state.State(stuck={"docs/tasks/4-review/287-b.md": "x"}))

    assert "Пропущена, пока файл не изменится: docs/tasks/4-review/287-b.md" in _lines(project, settings, status)


# A project whose roles never play on Codex hears nothing of it.
def test_a_board_without_codex_says_nothing_of_codex(project, settings, status):
    project.write_ini(ONE_ROLE_INI)
    project.task(".", "12-x.md")

    lines = _lines(project, settings, status)

    assert lines[0] == "Доска: site"
    assert not any("codex" in line.lower() for line in lines)
    assert "Роли: исполнитель — claude opus/high" in lines
    assert "Дальше по очереди: tasks/12-x.md (раннер недоступен)" in lines


def test_unpushed_commits_of_the_board_branch(project, settings, status, monkeypatch):
    project.write_ini((project.dir / "taskodel.ini").read_text(encoding="utf-8")
                      .replace("branch = main", "branch = trunk").replace("remote = origin", "remote = upstream"))
    calls = []

    def git(command, **kwargs):
        calls.append((command, kwargs["cwd"]))
        return status.subprocess.CompletedProcess(command, 0, "2\n", "")

    monkeypatch.setattr(status.subprocess, "run", git)

    assert status.unpushed(project.dir, "upstream", "trunk") == 2
    assert calls == [(["git", "rev-list", "--count", "upstream/trunk..trunk"], project.dir)]
    assert "Не запушено коммитов в trunk: 2" in _lines(project, settings, status)


def test_on_a_terminal_the_run_and_the_owner_labels_are_coloured_and_the_others_bold(status):
    lines = ["Доска: site", "Прогон: 4-review, задача 287", "  последние слова: «готово»",
             "Лимит подписки Claude кончился — её очередь ждёт до 11.12 19:20", "Ждут владельца: 2"]

    assert status.painted(lines) == [
        f"{status.LABEL}Доска:{status.PLAIN} site",
        f"{status.RUN_LABEL}Прогон:{status.PLAIN} 4-review, задача 287",
        "  последние слова: «готово»",
        "Лимит подписки Claude кончился — её очередь ждёт до 11.12 19:20",
        f"{status.OWNER_LABEL}Ждут владельца:{status.PLAIN} 2",
    ]
    assert status.painted(["Ждут владельца: нет"]) == [f"{status.LABEL}Ждут владельца:{status.PLAIN} нет"]


def test_status_names_a_task_whose_model_cannot_be_played(project, settings, status):
    project.write_ini(FABLE_INI)
    project.task("1-spec", "290-a.md", "**Модель:** ревьюер — fabel.")

    lines = _lines(project, settings, status)

    at = lines.index("Своя модель у задач: 1")
    assert lines[at + 1] == ("  1-spec/290-a.md — ОШИБКА в строке «Модель», задачу не берут: "
                             "у роли «ревьюер» нет пресета «fabel», есть: opus, fable, codex")


def test_a_board_whose_tasks_name_no_model_says_nothing_of_it(project, settings, status):
    project.task("4-review", "287-a.md", "**Зависит от:** —")

    assert not any(line.startswith("Своя модель") for line in _lines(project, settings, status))


# A typo in a key must not pass in silence: nobody takes the task, and status tells the file, the line
# and what is wrong.
def test_status_names_the_file_and_the_line_of_a_slip_in_a_header(project, settings, status):
    project.headed("4-review", "287-a.md", "depend_on: [100]")
    project.headed("1-spec", "290-b.md", 'depends_on: []\nwaits_for_owner: ответ', plan=True)
    project.headed("4-review", "288-c.md")

    lines = _lines(project, settings, status)

    at = lines.index("Ошибка в шапке, задачу не берут: 2")
    assert lines[at + 1].startswith("  1-spec/290-b.md — строка 3: waits_for_owner — ")
    assert lines[at + 2] == ("  4-review/287-a.md — строка 2: неизвестный ключ «depend_on», есть: depends_on, "
                             "waits_for_owner, priority, models")
    assert "Дальше по очереди: 4-review/288-c.md (раннер недоступен)" in lines
    assert "Ждут владельца: нет" in lines


def test_a_board_whose_headers_are_right_says_nothing_of_slips_or_old_headers(project, settings, status):
    project.headed("4-review", "287-a.md", 'depends_on: []\nwaits_for_owner: "выкат"')
    project.headed("3-code", "300-b.md", "depends_on: [287]\npriority: raised", plan=True)
    (project.tasks / "4-review" / "label.md").write_text("Поменять подпись.\n", encoding="utf-8")

    lines = _lines(project, settings, status)

    assert not any(line.startswith(("Ошибка в шапке", "Старая шапка")) for line in lines)
    assert "Дальше по очереди: 4-review/label.md (раннер недоступен)" in lines
    at = lines.index("Заблокированы другими задачами: 1")
    assert lines[at + 1] == "  3-code/300-b.md — реализатор ждёт закрытия: 287 (ревьюер)"
    assert lines[at + 2:at + 4] == ["Ждут владельца: 1", "  4-review/287-a.md — выкат"]


# The bridge: a numbered file without a header is still read by its old lines, and status says which
# files are left to move.
def test_status_names_the_tasks_that_still_have_the_old_header(project, settings, status):
    project.task("1-spec", "290-a.md", "**Зависит от:** 255.\n\n**Ждёт владельца:** ответ.")
    project.task("3-code", "300-b.md", plan=True)
    project.task("3-code", "297-c.md", "**Зависит от:** 290.", plan=True)
    project.headed("3-code", "301-d.md", plan=True)
    project.task("0-backlog", "150-e.md", "**Зависит от:** —")

    lines = _lines(project, settings, status)

    at = lines.index(f"Старая шапка: 3 (перенос — {status.board_command('migrate')})")
    assert lines[at + 1:at + 3] == ["  1-spec: 290", "  3-code: 297, 300"]
    assert not lines[at + 3].startswith("  ")
    # Read as before: the old lines still hold the tasks back.
    assert "Дальше по очереди: 3-code/300-b.md (раннер недоступен), 3-code/301-d.md (раннер недоступен)" in lines
    assert "  3-code/297-c.md — реализатор ждёт закрытия: 290 (спецификатор)" in lines
    assert "  1-spec/290-a.md — ответ." in lines


def test_status_names_a_header_whose_model_cannot_be_played(project, settings, status):
    project.write_ini(FABLE_INI)
    project.headed("1-spec", "290-a.md", "depends_on: []\nmodels: {reviewer: fabel}")
    project.headed("4-review", "375-b.md", "depends_on: []\nmodels: {reviewer: fable}")

    lines = _lines(project, settings, status)

    at = lines.index("Своя модель у задач: 2")
    assert lines[at + 1] == ("  1-spec/290-a.md — ОШИБКА в models, задачу не берут: "
                             "у роли «ревьюер» нет пресета «fabel», есть: opus, fable, codex")
    assert lines[at + 2] == "  4-review/375-b.md — ревьюер: fable (claude claude-fable-5-2/high)"
