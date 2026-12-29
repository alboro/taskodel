# SPDX-License-Identifier: MIT
# Copyright (c) 2026 alboro <alboro@users.noreply.github.com>

"""Spare Claude accounts (``claude_token.<name>``): Claude goes on under the next one while the main cannot.

The order of a role: its own preset under the main account, then under each spare one, then its preset
on the other runner. A limit and a break are an account's own; a lost connection is the runner's.
"""

from __future__ import annotations

import sys

import pytest

from tests.daemon_test import _launches, _played, _ready, _record
from tests.gate_test import GATED_INI, _reviewer_moves, gated  # noqa: F401  (a fixture)
from tests.support import DEMO_INI, FABLE_INI, ONE_ROLE_INI, EndedProcess, event, rate_limit

MAIN = "claude_token = keychain:demo-board-claude-token\n"
SPARE = MAIN + "claude_token.work = keychain:demo-board-claude-token-work\n"
SPARE_INI = DEMO_INI.replace(MAIN, SPARE)
TOKENS = {"demo-board-claude-token": "sk-ant-oat01-main", "demo-board-claude-token-work": "sk-ant-oat01-work"}
API_DOWN = event(type="result", subtype="success", is_error=True, terminal_reason="api_error", api_error_status=None,
                 result="API Error: Can't reach the API server (ENOTFOUND)")
TOKEN_REVOKED = event(type="result", subtype="success", is_error=True, api_error_status=401,
                      result="Failed to authenticate: OAuth token has been revoked")


@pytest.fixture
def spare(project, runners, monkeypatch):
    """The demo project with a spare account, both tokens pinned."""
    project.write_ini(SPARE_INI)
    monkeypatch.setattr(runners, "secret", lambda ref: TOKENS.get(ref.name))
    monkeypatch.setattr(runners, "claude_account", lambda access: f"{runners.account_name(access.account)}: a test account")
    return project


def _serve(project, daemon, settings, *, once=True):
    board = project.board()
    strategy = project.strategy(board)
    assignments = settings.assignments(board)
    assert daemon.serve(board, strategy, assignments, interval=0, once=once) == 0
    return board, strategy, assignments


def _accounts(jobs):
    return [job.access.account for job in jobs]


def _hour_on(daemon) -> int:
    return int(daemon.time.time()) + 3600


# ---------------------------------------------------------------- the settings


def test_the_settings_name_the_spare_accounts_in_their_order(project, runners):
    project.write_ini(DEMO_INI.replace(MAIN, SPARE + "claude_token.team-2 = file:~/.config/taskodel/team\n"))

    accounts = project.board().accounts

    assert accounts.claude_token == runners.SecretRef("keychain", "demo-board-claude-token")
    assert list(accounts.claude_spares.items()) == [
        ("work", runners.SecretRef("keychain", "demo-board-claude-token-work")),
        ("team-2", runners.SecretRef("file", "~/.config/taskodel/team")),
    ]
    assert accounts.of("claude") == ("claude", "claude.work", "claude.team-2")
    assert accounts.of("claude", "claude.team-2") == ("claude.team-2", "claude", "claude.work")
    assert accounts.of("codex") == ("codex",)


@pytest.mark.parametrize(("lines", "problem"), [
    (MAIN + "claude_token. = keychain:other\n", r"claude_token\. — a spare account's name"),
    (MAIN + "claude_token.Work = keychain:other\n", r"claude_token\.Work — a spare account's name"),
    (MAIN + "claude_token.work = keychain:demo-board-claude-token\n", r"claude_token\.work — names the same place"),
    (SPARE + "claude_token.more = keychain:demo-board-claude-token-work\n", r"claude_token\.more — names the same place"),
])
def test_a_slip_in_a_spare_account_is_named(project, settings, lines, problem):
    project.write_ini(DEMO_INI.replace(MAIN, lines))

    with pytest.raises(settings.SettingsError, match=problem):
        project.board()


def test_a_token_pasted_as_a_spare_account_is_not_repeated(project, settings):
    project.write_ini(DEMO_INI.replace(MAIN, MAIN + "claude_token.work = sk-ant-oat01-pasted\n"))

    with pytest.raises(settings.SettingsError, match=r"claude_token\.work") as refused:
        project.board()

    assert "pasted" not in str(refused.value)


def test_a_spare_account_needs_a_main_one(project, settings):
    project.write_ini(ONE_ROLE_INI.replace("preset.opus = claude opus high", "preset.opus = codex gpt-6.2-sol high").replace(
        "claude_token = keychain:site-board-claude-token", "codex_home = ~/.codex\nclaude_token.work = keychain:other"))

    with pytest.raises(settings.SettingsError, match=r"claude_token\.work — a spare account, only together with claude_token"):
        project.board()


# ---------------------------------------------------------------- the token


def test_pin_stores_the_token_of_the_spare_account_it_is_told(spare, cli, runners, monkeypatch, capsys):
    seen = []
    monkeypatch.setattr(runners, "pin_claude", lambda ref, spare=False: seen.append((ref.name, spare)) or 0)
    where = ["--project", str(spare.dir)]

    assert cli.main(["pin", *where]) == 0
    assert cli.main(["pin", "--account=work", *where]) == 0
    assert cli.main(["pin", "--account=home", *where]) == 1

    assert seen == [("demo-board-claude-token", False), ("demo-board-claude-token-work", True)]
    assert "[accounts] has no claude_token.home, there are: work" in capsys.readouterr().err


def test_a_spare_account_without_its_token_names_the_command_that_pins_it(spare, runners, monkeypatch):
    monkeypatch.setattr(runners, "secret", lambda ref: None)

    ready = runners.check("claude.work", spare.board().accounts)

    assert ready.access is None
    assert ready.message.startswith("Claude (work): the board's token is not available in the keychain — ")
    assert ready.message.endswith("/bin/taskodel pin --account=work")


# ---------------------------------------------------------------- who plays


def test_the_main_account_plays_while_it_can(spare, daemon, state, settings, monkeypatch):
    spare.task("2-plan", "206-a.md")
    launch, taken = _launches(daemon, state)
    monkeypatch.setattr(daemon, "launch", launch)

    _serve(spare, daemon, settings)

    assert _accounts(taken) == ["claude"]
    assert taken[0].note is None


def test_a_task_that_ran_out_of_the_main_account_is_taken_again_at_once_under_the_spare_one(
    spare, daemon, state, status, settings, activity, monkeypatch,
):
    spare.task("2-plan", "206-a.md")
    spare.logs.mkdir()
    resets_at = _hour_on(daemon)
    launch, taken = _launches(daemon, state, stop_after=1, log=lambda job: rate_limit("rejected", resets_at))
    monkeypatch.setattr(daemon, "launch", launch)

    board, strategy, assignments = _serve(spare, daemon, settings, once=False)

    # Before Codex, which the role has too.
    assert _played(taken) == [("206-a.md", "claude opus/xhigh")] * 2
    assert _accounts(taken) == ["claude", "claude.work"]
    reset = daemon.reset_time(activity.LimitHit(resets_at, None))
    assert taken[1].note == f"the Claude limit is spent until {reset} — goes under Claude (work)"
    saved = state.load_state(spare.logs)
    assert saved.limits == {"claude": activity.LimitHit(resets_at, "five_hour")}
    assert saved.stuck == {}
    lines = status.status_lines(board, strategy, assignments, spare.dir / "agent.plist")
    assert "Claude: a test account" in lines and "Claude (work): a test account" in lines
    assert f"Limits: Claude — spent until {reset}, Claude (work) — not spent, Codex — not spent" in lines
    assert "Next in the queue: 2-plan/206-a.md (goes to Claude (work))" in lines


@pytest.mark.parametrize(("log", "breaks"), [
    (lambda until: rate_limit("rejected", until), {}),
    (lambda until: TOKEN_REVOKED, {"claude": 1, "claude.work": 1}),
])
def test_what_stops_a_run_under_the_spare_account_is_held_against_that_account(
    spare, daemon, state, settings, runners, monkeypatch, log, breaks,
):
    spare.task("2-plan", "206-a.md")
    spare.logs.mkdir()
    monkeypatch.setattr(runners, "check", lambda account, accounts, **kwargs: runners.Readiness(
        "ready", runners.Access("/bin/agent", {}, account)))
    until = _hour_on(daemon)
    launch, taken = _launches(daemon, state, stop_after=2, log=lambda job: log(until))
    monkeypatch.setattr(daemon, "launch", launch)

    _serve(spare, daemon, settings, once=False)

    assert _accounts(taken) == ["claude", "claude.work", "codex"]
    saved = state.load_state(spare.logs)
    assert (list(saved.limits), saved.runner_breaks) == (["claude", "claude.work"], breaks)


def test_with_every_account_spent_the_role_goes_to_its_codex_preset(spare, daemon, state, settings, activity, runners,
                                                                    monkeypatch):
    spare.task("2-plan", "206-a.md")
    main, work = (activity.LimitHit(_hour_on(daemon) + more, "five_hour") for more in (0, 600))
    state.save_state(spare.logs, state.State(limits={"claude": main, "claude.work": work}))
    monkeypatch.setattr(runners, "check", _ready(runners))
    launch, taken = _launches(daemon, state)
    monkeypatch.setattr(daemon, "launch", launch)

    _serve(spare, daemon, settings)

    assert _played(taken) == [("206-a.md", "codex gpt-6.2-astra/xhigh")]
    assert taken[0].note == (
        f"the Claude limit is spent until {daemon.reset_time(main)}; the Claude (work) limit is spent until "
        f"{daemon.reset_time(work)} — plays on codex gpt-6.2-astra/xhigh")
    assert state.load_state(spare.logs).limits == {"claude": main, "claude.work": work}


def test_with_every_account_spent_and_no_codex_a_task_waits_for_the_first_reset(spare, daemon, state, status, settings,
                                                                                activity, monkeypatch):
    spare.task("2-plan", "206-a.md")
    main, work = (activity.LimitHit(_hour_on(daemon) + more, "five_hour") for more in (6000, 0))
    state.save_state(spare.logs, state.State(limits={"claude": main, "claude.work": work}))
    monkeypatch.setattr(daemon, "launch", lambda *args: pytest.fail("took a task before a reset"))

    board, strategy, assignments = _serve(spare, daemon, settings)

    lines = status.status_lines(board, strategy, assignments, spare.dir / "agent.plist")
    assert f"Next in the queue: 2-plan/206-a.md (waits for the limit reset until {daemon.reset_time(work)})" in lines


def test_the_board_comes_back_to_the_main_account_once_its_window_resets(spare, daemon, state, settings, activity,
                                                                         monkeypatch, capsys):
    spare.task("2-plan", "206-a.md")
    past = activity.LimitHit(int(daemon.time.time()) - daemon.RESUME_MARGIN_SECONDS - 1, "five_hour")
    state.save_state(spare.logs, state.State(limits={"claude": past, "claude.work": past}))
    launch, taken = _launches(daemon, state)
    monkeypatch.setattr(daemon, "launch", launch)

    _serve(spare, daemon, settings)

    assert _accounts(taken) == ["claude"]
    said = capsys.readouterr().out
    assert "the Claude limit has reset" in said and "the Claude (work) limit has reset" in said


def test_a_main_account_with_no_token_leaves_the_work_to_the_spare_one(spare, daemon, state, settings, runners,
                                                                       monkeypatch):
    spare.task("2-plan", "206-a.md")
    monkeypatch.setattr(runners, "secret", lambda ref: TOKENS[ref.name] if ref.name.endswith("-work") else None)
    launch, taken = _launches(daemon, state)
    monkeypatch.setattr(daemon, "launch", launch)

    _serve(spare, daemon, settings)

    assert _accounts(taken) == ["claude.work"]
    assert taken[0].note.startswith("Claude: the board's token is not available")


def test_a_break_rests_only_the_account_it_came_from(spare, daemon, state, settings, activity, monkeypatch):
    spare.task("2-plan", "206-a.md")
    spare.logs.mkdir()
    launch, taken = _launches(daemon, state, stop_after=1, log=lambda job: TOKEN_REVOKED)
    monkeypatch.setattr(daemon, "launch", launch)

    _serve(spare, daemon, settings, once=False)

    assert _accounts(taken) == ["claude", "claude.work"]
    saved = state.load_state(spare.logs)
    assert list(saved.limits) == ["claude"] and saved.limits["claude"].is_break
    assert saved.runner_breaks == {"claude": 1}


# No network is no fault of the account's: the next one would not get through either.
def test_a_lost_connection_holds_every_account(spare, daemon, state, status, settings, monkeypatch):
    spare.task("2-plan", "206-a.md")
    spare.logs.mkdir()
    launch, taken = _launches(daemon, state, log=lambda job: API_DOWN)
    monkeypatch.setattr(daemon, "launch", launch)
    _serve(spare, daemon, settings)
    monkeypatch.setattr(daemon, "launch", lambda *args: pytest.fail("took a task with no connection"))

    board, strategy, assignments = _serve(spare, daemon, settings)

    assert _accounts(taken) == ["claude"]
    until = daemon.reset_time(state.load_state(spare.logs).limits["claude"])
    lines = status.status_lines(board, strategy, assignments, spare.dir / "agent.plist")
    assert (f"Limits: Claude — no connection until {until}, Claude (work) — no connection until {until}, "
            f"Codex — not spent") in lines


# The task asks for a model, and the spare account has the same one.
def test_a_task_that_names_its_model_goes_under_the_spare_account_too(spare, daemon, state, settings, activity,
                                                                      monkeypatch):
    spare.write_ini(FABLE_INI.replace(MAIN, SPARE))
    spare.headed("4-review", "375-a.md", "depends_on: []\nmodels: {reviewer: fable}")
    spent = activity.LimitHit(_hour_on(daemon), "five_hour")
    state.save_state(spare.logs, state.State(limits={"claude": spent}))
    launch, taken = _launches(daemon, state)
    monkeypatch.setattr(daemon, "launch", launch)

    _serve(spare, daemon, settings)

    assert (_played(taken), _accounts(taken)) == ([("375-a.md", "claude claude-fable-5-2/high")], ["claude.work"])
    assert taken[0].note == (f"the task names its model; the Claude limit is spent until {daemon.reset_time(spent)} — "
                             f"goes under Claude (work)")


def test_the_quota_switch_asks_the_account_the_run_would_go_under(spare, daemon, state, settings, activity, runners,
                                                                  monkeypatch):
    spare.task("3-code", "300-a.md", plan=True)
    state.save_state(spare.logs, state.State(limits={"claude": activity.LimitHit(_hour_on(daemon), "five_hour")}))
    monkeypatch.setattr(runners, "check", lambda account, accounts, **kwargs: runners.Readiness(
        "ready", runners.Access("/bin/agent", {}, account)))
    asked = []
    monkeypatch.setattr(activity, "probe_claude_quota",
                        lambda model, access: asked.append(access.account) or activity.ClaudeQuota(0.1))
    launch, taken = _launches(daemon, state)
    monkeypatch.setattr(daemon, "launch", launch)

    _serve(spare, daemon, settings)

    assert (asked, _accounts(taken)) == (["claude.work"], ["claude.work"])


# ---------------------------------------------------------------- the run


def test_a_run_goes_with_the_token_of_its_account_and_is_recorded_under_it(spare, daemon, state, status, settings,
                                                                          activity, monkeypatch, capsys):
    run = sys.modules["taskodel.run"]
    spare.task("2-plan", "206-a.md")
    state.save_state(spare.logs, state.State(limits={"claude": activity.LimitHit(_hour_on(daemon), "seven_day")}))
    environments = []

    def start_agent(command, log, board, access, lock):
        environments.append(access.environment)
        log.write_text(event(type="rate_limit_event", rate_limit_info={"status": "allowed", "unifiedWindows": {
            "five_hour": {"utilization": 0.25}}}), encoding="utf-8")
        return EndedProcess()

    monkeypatch.setattr(run, "start_agent", start_agent)

    board, strategy, assignments = _serve(spare, daemon, settings)

    assert [environment["CLAUDE_CODE_OAUTH_TOKEN"] for environment in environments] == ["sk-ant-oat01-work"]
    assert state.load_state(spare.logs).last.account == "claude.work"
    assert "task 206 → claude opus/xhigh under Claude (work), log " in capsys.readouterr().out
    lines = status.status_lines(board, strategy, assignments, spare.dir / "agent.plist")
    assert any(line.startswith("Last run: 2-plan, task 206 (claude opus/xhigh, under Claude (work)), ended ")
               for line in lines)
    assert "Claude (work) subscription: 5 hours — 25 % spent" in lines


def test_a_run_an_earlier_daemon_left_spends_the_limit_of_its_own_account(spare, daemon, state, settings, activity,
                                                                          monkeypatch):
    spare.logs.mkdir()
    resets_at = _hour_on(daemon)
    (spare.logs / "run.jsonl").write_text(rate_limit("rejected", resets_at), encoding="utf-8")
    state.save_state(spare.logs, state.State(runs=[_record(state, account="claude.work")]))

    _serve(spare, daemon, settings)

    assert state.load_state(spare.logs).limits == {"claude.work": activity.LimitHit(resets_at, "five_hour")}


def test_a_run_recorded_before_there_were_spare_accounts_is_the_main_one_s(state):
    assert _record(state).account_key == "claude"
    assert _record(state, provider="codex").account_key == "codex"


# ---------------------------------------------------------------- the gate


def _gate_under(monkeypatch, runners, gate):
    """Every account ready; the accounts the gate's sessions go under."""
    monkeypatch.setattr(runners, "check", lambda account, accounts, **kwargs: runners.Readiness(
        "ready", runners.Access("/bin/agent", {}, account)))
    started, record = [], gate.start_agent

    def start_agent(command, log, board, access, lock):
        started.append(access.account)
        return record(command, log, board, access, lock)

    monkeypatch.setattr(gate, "start_agent", start_agent)
    return started


def test_the_session_after_the_gate_stays_under_the_account_of_its_run(gated, gate, daemon, state, settings, runners,  # noqa: F811
                                                                       activity, monkeypatch):
    project, resumed, _ = gated
    project.write_ini(GATED_INI.format(gate="echo 12 passed").replace(MAIN, SPARE))
    project.task("4-review", "300-a.md")
    started = _gate_under(monkeypatch, runners, gate)
    # The main account is spent when the run begins and has reset by the time its gate is green.
    state.save_state(project.logs, state.State(limits={"claude": activity.LimitHit(_hour_on(daemon), "five_hour")}))
    moves = _reviewer_moves(project, daemon, state, "300-a.md", "5-done")
    monkeypatch.setattr(daemon, "launch", moves)
    monkeypatch.setattr(gate, "keep_awake", lambda pid: None)
    ended = gate.gate_ended

    def gate_ended(saved, *args):
        saved.limits.clear()
        return ended(saved, *args)

    monkeypatch.setattr(gate, "gate_ended", gate_ended)

    _serve(project, daemon, settings)

    assert started == ["claude.work"]
    assert state.load_state(project.logs).last.account == "claude.work"


def test_the_session_after_the_gate_goes_under_the_spare_account_once_its_own_is_spent(
    gated, gate, daemon, state, settings, runners, activity, monkeypatch,  # noqa: F811
):
    project, resumed, _ = gated
    project.write_ini(GATED_INI.format(gate="echo 12 passed").replace(MAIN, SPARE))
    project.task("4-review", "300-a.md")
    started = _gate_under(monkeypatch, runners, gate)
    monkeypatch.setattr(daemon, "launch", _reviewer_moves(project, daemon, state, "300-a.md", "5-done"))
    ended = gate.gate_ended

    def gate_ended(saved, *args):  # another lane has spent the main account while the gate ran
        saved.limits["claude"] = activity.LimitHit(_hour_on(daemon), "five_hour")
        return ended(saved, *args)

    monkeypatch.setattr(gate, "gate_ended", gate_ended)

    _serve(project, daemon, settings)

    assert started == ["claude.work"]
    command, log = resumed[0]
    assert (command[command.index("--resume") + 1], log) == ("session-1", "run.green.jsonl")
    assert state.load_state(project.logs).last.account == "claude.work"
    assert (project.tasks / "5-done" / "300-a.md").exists()
