# SPDX-License-Identifier: MIT
# Copyright (c) 2026 alboro <alboro@users.noreply.github.com>

"""The accounts of a runner: however many there are, they are used one after another in the order of the settings.

The order of a role: its own preset under each account of its runner in turn, then its preset on the
other runner. A limit and a break are an account's own; a lost connection is the runner's.
"""

from __future__ import annotations

import sys

import pytest

from tests.daemon_test import _launches, _played, _ready, _record
from tests.gate_test import GATED_INI, _reviewer_moves, gated  # noqa: F401  (a fixture)
from tests.support import (
    CODEX_LIMIT_LOG, DEMO_INI, FABLE_INI, ONE_ROLE_INI, EndedProcess, codex_rate_limits, event, rate_limit,
)

FIRST = "claude_token = keychain:demo-board-claude-token\n"
BOTH = FIRST + "claude_token.work = keychain:demo-board-claude-token-work\n"
TWO_INI = DEMO_INI.replace(FIRST, BOTH)
CODEX = "codex_home = ~/.codex-demo-board\n"
#: Three accounts of Claude, none without an alias, and two of Codex.
MANY_INI = DEMO_INI.replace(FIRST, "".join(
    f"claude_token.{alias} = keychain:token-{alias}\n" for alias in ("team", "2", "home"))).replace(
    CODEX, CODEX + "codex_home.work = ~/.codex-work\n")
TOKENS = {"demo-board-claude-token": "sk-ant-oat01-first", "demo-board-claude-token-work": "sk-ant-oat01-work"}
API_DOWN = event(type="result", subtype="success", is_error=True, terminal_reason="api_error", api_error_status=None,
                 result="API Error: Can't reach the API server (ENOTFOUND)")
TOKEN_REVOKED = event(type="result", subtype="success", is_error=True, api_error_status=401,
                      result="Failed to authenticate: OAuth token has been revoked")


@pytest.fixture
def two(project, runners, monkeypatch):
    """The demo project with two Claude accounts, both tokens pinned."""
    project.write_ini(TWO_INI)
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


def _all_ready(runners):
    """``runners.check`` that finds every account ready."""
    return lambda account, accounts, **kwargs: runners.Readiness("ready", runners.Access("/bin/agent", {}, account))


def _hour_on(daemon) -> int:
    return int(daemon.time.time()) + 3600


# ---------------------------------------------------------------- the settings


def test_the_settings_name_the_accounts_in_the_order_they_are_tried(project, runners, home):
    project.write_ini(MANY_INI)

    accounts = project.board().accounts

    assert list(accounts.claude.items()) == [
        (f"claude.{alias}", runners.SecretRef("keychain", f"token-{alias}")) for alias in ("team", "2", "home")]
    assert accounts.of("claude") == ("claude.team", "claude.2", "claude.home")
    assert accounts.of("claude", "claude.home") == ("claude.home", "claude.team", "claude.2")
    assert list(accounts.codex.items()) == [("codex", home / ".codex-demo-board"), ("codex.work", home / ".codex-work")]


# The one without an alias has no place of its own: it stands where its line stands.
def test_an_account_without_an_alias_is_one_of_the_others(project):
    project.write_ini(DEMO_INI.replace(FIRST, "claude_token.work = keychain:work\n" + FIRST))

    assert project.board().accounts.of("claude") == ("claude.work", "claude")


@pytest.mark.parametrize(("lines", "problem"), [
    (FIRST + "claude_token. = keychain:other\n", r"claude_token\. — an account's alias"),
    (FIRST + "claude_token.Work = keychain:other\n", r"claude_token\.Work — an account's alias"),
    (FIRST + "claude_token.work = keychain:demo-board-claude-token\n", r"claude_token\.work — names the same place"),
    (BOTH + "claude_token.more = keychain:demo-board-claude-token-work\n", r"claude_token\.more — names the same place"),
    (FIRST + "codex_home.work = ~/.codex-demo-board\n", r"codex_home — names the same place"),
    (FIRST + "codex_home.work = codex\n", r"codex_home\.work — needs a path"),
    (FIRST + "claude = keychain:other\n", r"claude — unknown key"),
    ("", r"claude_token — the key is required: a role has a Claude preset"),
])
def test_a_slip_in_an_account_is_named(project, settings, lines, problem):
    project.write_ini(DEMO_INI.replace(FIRST, lines))

    with pytest.raises(settings.SettingsError, match=problem):
        project.board()


def test_a_token_pasted_in_place_of_its_name_is_not_repeated(project, settings):
    project.write_ini(DEMO_INI.replace(FIRST, FIRST + "claude_token.work = sk-ant-oat01-pasted\n"))

    with pytest.raises(settings.SettingsError, match=r"claude_token\.work") as refused:
        project.board()

    assert "pasted" not in str(refused.value)


# ---------------------------------------------------------------- the sign-in


@pytest.fixture
def signed_in(cli, runners, monkeypatch):
    """The commands ``pin`` and ``codex-login`` on a project, and where each would store its sign-in."""
    seen = []
    monkeypatch.setattr(runners, "pin_claude", lambda ref: seen.append(ref and ref.name) or 0)
    monkeypatch.setattr(runners, "codex_login", lambda home: seen.append(home and home.name) or 0)

    def run(project, *command):
        seen.clear()
        return cli.main([*command, "--project", str(project.dir)]), list(seen)

    return run


def test_a_person_signs_in_the_account_with_the_alias_they_name(project, signed_in, capsys):
    project.write_ini(MANY_INI)

    assert signed_in(project, "pin", "--account=2") == (0, ["token-2"])
    assert signed_in(project, "codex-login", "--account=work") == (0, [".codex-work"])
    # With no alias named — the account that has none.
    assert signed_in(project, "codex-login") == (0, [".codex-demo-board"])
    assert signed_in(project, "pin", "--account=mine") == (1, [])
    assert "no account --account=mine, in [accounts] there are: Claude (team), Claude (2), Claude (home)" in \
        capsys.readouterr().err
    # Every account has an alias: the command does not choose for the person.
    assert signed_in(project, "pin") == (1, [])
    assert "say which account with --account=<alias>, in [accounts] there are: Claude (team), " in capsys.readouterr().err


def test_the_only_account_needs_no_alias_to_be_named(project, signed_in):
    project.write_ini(DEMO_INI.replace(FIRST, "claude_token.work = keychain:work\n"))

    assert signed_in(project, "pin") == (0, ["work"])


def test_a_runner_with_no_account_has_nothing_to_sign_in(project, signed_in):
    project.write_ini(ONE_ROLE_INI)

    assert signed_in(project, "codex-login") == (0, [None])


def test_an_account_not_signed_in_names_the_command_that_does_it(project, runners, monkeypatch):
    project.write_ini(MANY_INI)
    accounts = project.board().accounts

    claude, codex = runners.check("claude.2", accounts), runners.check("codex.work", accounts)

    assert (claude.access, codex.access) == (None, None)
    assert claude.message.startswith("Claude (2): the board's token is not available in the keychain — ")
    assert claude.message.endswith("/bin/taskodel pin --account=2")
    assert codex.message.startswith("Codex (work): the board needs a sign-in to ChatGPT — ")
    assert codex.message.endswith("/bin/taskodel codex-login --account=work")


# ---------------------------------------------------------------- who plays


def test_the_first_account_is_the_usual_one_whatever_its_alias(project, status, settings, runners, monkeypatch):
    project.write_ini(MANY_INI)
    project.task("2-plan", "206-a.md")
    monkeypatch.setattr(runners, "check", _all_ready(runners))
    board = project.board()

    lines = status.status_lines(board, project.strategy(board), settings.assignments(board), project.dir / "agent.plist")

    assert "Next in the queue: 2-plan/206-a.md" in lines
    assert ("Limits: Claude (team) — not spent, Claude (2) — not spent, Claude (home) — not spent, "
            "Codex — not spent, Codex (work) — not spent") in lines


def test_the_first_account_plays_while_it_can(two, daemon, state, settings, monkeypatch):
    two.task("2-plan", "206-a.md")
    launch, taken = _launches(daemon, state)
    monkeypatch.setattr(daemon, "launch", launch)

    _serve(two, daemon, settings)

    assert _accounts(taken) == ["claude"]
    assert taken[0].note is None


def test_a_task_that_ran_out_of_an_account_is_taken_again_at_once_under_the_next_one(
    two, daemon, state, status, settings, activity, monkeypatch,
):
    two.task("2-plan", "206-a.md")
    two.logs.mkdir()
    resets_at = _hour_on(daemon)
    launch, taken = _launches(daemon, state, stop_after=1, log=lambda job: rate_limit("rejected", resets_at))
    monkeypatch.setattr(daemon, "launch", launch)

    board, strategy, assignments = _serve(two, daemon, settings, once=False)

    # Before Codex, which the role has too.
    assert _played(taken) == [("206-a.md", "claude opus/xhigh")] * 2
    assert _accounts(taken) == ["claude", "claude.work"]
    reset = daemon.reset_time(activity.LimitHit(resets_at, None))
    assert taken[1].note == f"the Claude limit is spent until {reset} — goes under Claude (work)"
    saved = state.load_state(two.logs)
    assert saved.limits == {"claude": activity.LimitHit(resets_at, "five_hour")}
    assert saved.stuck == {}
    lines = status.status_lines(board, strategy, assignments, two.dir / "agent.plist")
    assert "Claude: a test account" in lines and "Claude (work): a test account" in lines
    assert f"Limits: Claude — spent until {reset}, Claude (work) — not spent, Codex — not spent" in lines
    assert "Next in the queue: 2-plan/206-a.md (goes to Claude (work))" in lines


@pytest.mark.parametrize(("log", "breaks"), [
    (lambda until: rate_limit("rejected", until), {}),
    (lambda until: TOKEN_REVOKED, {"claude": 1, "claude.work": 1}),
])
def test_what_stops_a_run_is_held_against_the_account_it_went_under(
    two, daemon, state, settings, runners, monkeypatch, log, breaks,
):
    two.task("2-plan", "206-a.md")
    two.logs.mkdir()
    monkeypatch.setattr(runners, "check", _all_ready(runners))
    until = _hour_on(daemon)
    launch, taken = _launches(daemon, state, stop_after=2, log=lambda job: log(until))
    monkeypatch.setattr(daemon, "launch", launch)

    _serve(two, daemon, settings, once=False)

    assert _accounts(taken) == ["claude", "claude.work", "codex"]
    saved = state.load_state(two.logs)
    assert (list(saved.limits), saved.runner_breaks) == (["claude", "claude.work"], breaks)


def test_with_every_account_spent_the_role_goes_to_its_codex_preset(two, daemon, state, settings, activity, runners,
                                                                    monkeypatch):
    two.task("2-plan", "206-a.md")
    first, second = (activity.LimitHit(_hour_on(daemon) + more, "five_hour") for more in (0, 600))
    state.save_state(two.logs, state.State(limits={"claude": first, "claude.work": second}))
    monkeypatch.setattr(runners, "check", _ready(runners))
    launch, taken = _launches(daemon, state)
    monkeypatch.setattr(daemon, "launch", launch)

    _serve(two, daemon, settings)

    assert _played(taken) == [("206-a.md", "codex gpt-6.2-astra/xhigh")]
    assert taken[0].note == (
        f"the Claude limit is spent until {daemon.reset_time(first)}; the Claude (work) limit is spent until "
        f"{daemon.reset_time(second)} — plays on codex gpt-6.2-astra/xhigh")
    assert state.load_state(two.logs).limits == {"claude": first, "claude.work": second}


def test_with_every_account_spent_and_no_codex_a_task_waits_for_the_first_reset(two, daemon, state, status, settings,
                                                                                activity, monkeypatch):
    two.task("2-plan", "206-a.md")
    first, second = (activity.LimitHit(_hour_on(daemon) + more, "five_hour") for more in (6000, 0))
    state.save_state(two.logs, state.State(limits={"claude": first, "claude.work": second}))
    monkeypatch.setattr(daemon, "launch", lambda *args: pytest.fail("took a task before a reset"))

    board, strategy, assignments = _serve(two, daemon, settings)

    lines = status.status_lines(board, strategy, assignments, two.dir / "agent.plist")
    assert f"Next in the queue: 2-plan/206-a.md (waits for the limit reset until {daemon.reset_time(second)})" in lines


def test_the_board_comes_back_to_the_first_account_once_its_window_resets(two, daemon, state, settings, activity,
                                                                         monkeypatch, capsys):
    two.task("2-plan", "206-a.md")
    past = activity.LimitHit(int(daemon.time.time()) - daemon.RESUME_MARGIN_SECONDS - 1, "five_hour")
    state.save_state(two.logs, state.State(limits={"claude": past, "claude.work": past}))
    launch, taken = _launches(daemon, state)
    monkeypatch.setattr(daemon, "launch", launch)

    _serve(two, daemon, settings)

    assert _accounts(taken) == ["claude"]
    said = capsys.readouterr().out
    assert "the Claude limit has reset" in said and "the Claude (work) limit has reset" in said


def test_an_account_with_no_token_leaves_the_work_to_the_next_one(two, daemon, state, settings, runners,
                                                                       monkeypatch):
    two.task("2-plan", "206-a.md")
    monkeypatch.setattr(runners, "secret", lambda ref: TOKENS[ref.name] if ref.name.endswith("-work") else None)
    launch, taken = _launches(daemon, state)
    monkeypatch.setattr(daemon, "launch", launch)

    _serve(two, daemon, settings)

    assert _accounts(taken) == ["claude.work"]
    assert taken[0].note.startswith("Claude: the board's token is not available")


def test_a_break_rests_only_the_account_it_came_from(two, daemon, state, settings, activity, monkeypatch):
    two.task("2-plan", "206-a.md")
    two.logs.mkdir()
    launch, taken = _launches(daemon, state, stop_after=1, log=lambda job: TOKEN_REVOKED)
    monkeypatch.setattr(daemon, "launch", launch)

    _serve(two, daemon, settings, once=False)

    assert _accounts(taken) == ["claude", "claude.work"]
    saved = state.load_state(two.logs)
    assert list(saved.limits) == ["claude"] and saved.limits["claude"].is_break
    assert saved.runner_breaks == {"claude": 1}


# No network is no fault of the account's: the next one would not get through either.
def test_a_lost_connection_holds_every_account(two, daemon, state, status, settings, monkeypatch):
    two.task("2-plan", "206-a.md")
    two.logs.mkdir()
    launch, taken = _launches(daemon, state, log=lambda job: API_DOWN)
    monkeypatch.setattr(daemon, "launch", launch)
    _serve(two, daemon, settings)
    monkeypatch.setattr(daemon, "launch", lambda *args: pytest.fail("took a task with no connection"))

    board, strategy, assignments = _serve(two, daemon, settings)

    assert _accounts(taken) == ["claude"]
    until = daemon.reset_time(state.load_state(two.logs).limits["claude"])
    lines = status.status_lines(board, strategy, assignments, two.dir / "agent.plist")
    assert (f"Limits: Claude — no connection until {until}, Claude (work) — no connection until {until}, "
            f"Codex — not spent") in lines


# The task asks for a model, and the next account has the same one.
def test_a_task_that_names_its_model_goes_under_the_next_account_too(two, daemon, state, settings, activity,
                                                                      monkeypatch):
    two.write_ini(FABLE_INI.replace(FIRST, BOTH))
    two.headed("4-review", "375-a.md", "depends_on: []\nmodels: {reviewer: fable}")
    spent = activity.LimitHit(_hour_on(daemon), "five_hour")
    state.save_state(two.logs, state.State(limits={"claude": spent}))
    launch, taken = _launches(daemon, state)
    monkeypatch.setattr(daemon, "launch", launch)

    _serve(two, daemon, settings)

    assert (_played(taken), _accounts(taken)) == ([("375-a.md", "claude claude-fable-5-2/high")], ["claude.work"])
    assert taken[0].note == (f"the task names its model; the Claude limit is spent until {daemon.reset_time(spent)} — "
                             f"goes under Claude (work)")


def test_the_quota_switch_asks_the_account_the_run_would_go_under(two, daemon, state, settings, activity, runners,
                                                                  monkeypatch):
    two.task("3-code", "300-a.md", plan=True)
    state.save_state(two.logs, state.State(limits={"claude": activity.LimitHit(_hour_on(daemon), "five_hour")}))
    monkeypatch.setattr(runners, "check", _all_ready(runners))
    asked = []
    monkeypatch.setattr(activity, "probe_claude_quota",
                        lambda model, access: asked.append(access.account) or activity.ClaudeQuota(0.1))
    launch, taken = _launches(daemon, state)
    monkeypatch.setattr(daemon, "launch", launch)

    _serve(two, daemon, settings)

    assert (asked, _accounts(taken)) == (["claude.work"], ["claude.work"])


# Three accounts of Claude and two of Codex: each is used once those before it are spent.
def test_the_accounts_of_a_runner_go_one_after_another_however_many_there_are(project, daemon, state, settings, runners,
                                                                              monkeypatch, capsys):
    project.write_ini(MANY_INI)
    project.task("2-plan", "206-a.md")
    project.logs.mkdir()
    monkeypatch.setattr(runners, "check", _all_ready(runners))
    until = _hour_on(daemon)
    launch, taken = _launches(daemon, state, stop_after=4, log=lambda job: (
        rate_limit("rejected", until) if job.assignment.provider == "claude" else CODEX_LIMIT_LOG))
    monkeypatch.setattr(daemon, "launch", launch)

    _serve(project, daemon, settings, once=False)

    assert _accounts(taken) == ["claude.team", "claude.2", "claude.home", "codex", "codex.work"]
    assert taken[0].note is None
    assert taken[2].note.startswith("the Claude (team) limit is spent until ")
    assert "; the Claude (2) limit is spent until " in taken[2].note
    assert taken[2].note.endswith(" — goes under Claude (home)")
    assert list(state.load_state(project.logs).limits) == ["claude.team", "claude.2", "claude.home", "codex"]


@pytest.mark.parametrize(("used", "plays", "spent"), [
    ((100.0, 40.0), ["codex.work"], ["codex"]),
    ((100.0, 100.0), ["claude.team"], ["codex", "codex.work"]),
])
def test_each_codex_account_is_spent_by_the_session_log_of_its_own_profile(
    project, home, daemon, state, status, settings, runners, monkeypatch, used, plays, spent,
):
    project.write_ini(MANY_INI)
    project.task("2-plan", "206-a.md")
    monkeypatch.setattr(runners, "check", _all_ready(runners))
    week = _hour_on(daemon) + 86400
    for profile, percent in zip((".codex-demo-board", ".codex-work"), used):
        session = home / profile / "sessions" / "rollout-2026-12-30T08-00-00-a.jsonl"
        session.parent.mkdir(parents=True)
        session.write_text(codex_rate_limits("2026-12-30T08:00:00.000Z", None, {
            "used_percent": percent, "window_minutes": 10080, "resets_at": week}), encoding="utf-8")
    board = project.board()
    strategy = project.strategy(board)
    assignments = settings.assignments(board, {"planner": "codex"})
    launch, taken = _launches(daemon, state)
    monkeypatch.setattr(daemon, "launch", launch)

    assert daemon.serve(board, strategy, assignments, interval=0, once=True) == 0

    assert _accounts(taken) == plays
    assert list(state.load_state(project.logs).limits) == spent
    lines = status.status_lines(board, strategy, assignments, project.dir / "agent.plist")
    assert any(line.startswith("Codex (work) subscription (as of its session ") and f"week — {used[1]:g} % spent" in line
               for line in lines)


# ---------------------------------------------------------------- the run


def test_a_run_goes_with_the_token_of_its_account_and_is_recorded_under_it(two, daemon, state, status, settings,
                                                                          activity, monkeypatch, capsys):
    run = sys.modules["taskodel.run"]
    two.task("2-plan", "206-a.md")
    state.save_state(two.logs, state.State(limits={"claude": activity.LimitHit(_hour_on(daemon), "seven_day")}))
    environments = []

    def start_agent(command, log, board, access, lock):
        environments.append(access.environment)
        log.write_text(event(type="rate_limit_event", rate_limit_info={"status": "allowed", "unifiedWindows": {
            "five_hour": {"utilization": 0.25}}}), encoding="utf-8")
        return EndedProcess()

    monkeypatch.setattr(run, "start_agent", start_agent)

    board, strategy, assignments = _serve(two, daemon, settings)

    assert [environment["CLAUDE_CODE_OAUTH_TOKEN"] for environment in environments] == ["sk-ant-oat01-work"]
    assert state.load_state(two.logs).last.account == "claude.work"
    assert "task 206 → claude opus/xhigh under Claude (work), log " in capsys.readouterr().out
    lines = status.status_lines(board, strategy, assignments, two.dir / "agent.plist")
    assert any(line.startswith("Last run: 2-plan, task 206 (claude opus/xhigh, under Claude (work)), ended ")
               for line in lines)
    assert "Claude (work) subscription: 5 hours — 25 % spent" in lines


def test_a_run_an_earlier_daemon_left_spends_the_limit_of_its_own_account(two, daemon, state, settings, activity,
                                                                          monkeypatch):
    two.logs.mkdir()
    resets_at = _hour_on(daemon)
    (two.logs / "run.jsonl").write_text(rate_limit("rejected", resets_at), encoding="utf-8")
    state.save_state(two.logs, state.State(runs=[_record(state, account="claude.work")]))

    _serve(two, daemon, settings)

    assert state.load_state(two.logs).limits == {"claude.work": activity.LimitHit(resets_at, "five_hour")}


def test_a_run_recorded_before_there_were_several_accounts_is_the_one_s_without_an_alias(state):
    assert _record(state).account_key == "claude"
    assert _record(state, provider="codex").account_key == "codex"


# ---------------------------------------------------------------- the gate


def _gate_under(monkeypatch, runners, gate):
    """Every account ready; the accounts the gate's sessions go under."""
    monkeypatch.setattr(runners, "check", _all_ready(runners))
    started, record = [], gate.start_agent

    def start_agent(command, log, board, access, lock):
        started.append(access.account)
        return record(command, log, board, access, lock)

    monkeypatch.setattr(gate, "start_agent", start_agent)
    return started


def test_the_session_after_the_gate_stays_under_the_account_of_its_run(gated, gate, daemon, state, settings, runners,  # noqa: F811
                                                                       activity, monkeypatch):
    project, resumed, _ = gated
    project.write_ini(GATED_INI.format(gate="echo 12 passed").replace(FIRST, BOTH))
    project.task("4-review", "300-a.md")
    started = _gate_under(monkeypatch, runners, gate)
    # The first account is spent when the run begins and has reset by the time its gate is green.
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


def test_the_session_after_the_gate_goes_under_another_account_once_its_own_is_spent(
    gated, gate, daemon, state, settings, runners, activity, monkeypatch,  # noqa: F811
):
    project, resumed, _ = gated
    project.write_ini(GATED_INI.format(gate="echo 12 passed").replace(FIRST, BOTH))
    project.task("4-review", "300-a.md")
    started = _gate_under(monkeypatch, runners, gate)
    monkeypatch.setattr(daemon, "launch", _reviewer_moves(project, daemon, state, "300-a.md", "5-done"))
    ended = gate.gate_ended

    def gate_ended(saved, *args):  # another lane has spent the account while the gate ran
        saved.limits["claude"] = activity.LimitHit(_hour_on(daemon), "five_hour")
        return ended(saved, *args)

    monkeypatch.setattr(gate, "gate_ended", gate_ended)

    _serve(project, daemon, settings)

    assert started == ["claude.work"]
    command, log = resumed[0]
    assert (command[command.index("--resume") + 1], log) == ("session-1", "run.green.jsonl")
    assert state.load_state(project.logs).last.account == "claude.work"
    assert (project.tasks / "5-done" / "300-a.md").exists()


# Codex keeps a session in the profile of its account: another one does not have it.
def test_a_codex_session_is_not_gone_on_with_under_another_account(project, gate, state, runners, activity, daemon,
                                                                   monkeypatch):
    project.write_ini(MANY_INI)
    started = []
    monkeypatch.setattr(runners, "check", _all_ready(runners))
    monkeypatch.setattr(gate, "start_agent", lambda command, log, board, access, lock: started.append(access.account)
                        or EndedProcess())
    board = project.board()
    record = _record(state, role="reviewer", provider="codex", session="thread-7", account="codex")
    run = daemon.Run(board.role("reviewer"), None, None, None, record)

    spent = daemon.Availability(board, {"codex": activity.LimitHit(_hour_on(daemon), None)})
    told = gate.resume(state.State(runs=[record]), run, board, spent, gate.GREEN, "The gate is green.")
    going = gate.resume(state.State(runs=[record]), run, board, daemon.Availability(board, {}), gate.GREEN, "Green.")

    assert told == "its session lies in the profile of Codex, which cannot run now"
    assert (started, going.record.account) == (["codex"], "codex")
