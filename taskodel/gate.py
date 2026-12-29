# SPDX-License-Identifier: MIT
# Copyright (c) 2026 alboro <alboro@users.noreply.github.com>

"""The test gate: a role's work counts once the project's tests pass, and they run once.

A role with ``gate`` in ``taskodel.ini`` has its run checked. Once its agent has moved the
task on along the board, the daemon runs the gate's command in the same run, holding the
lane's lock, so no other run of the lane meets the tests half way. Then the same agent
session goes on: the gate is green — it hears so and finishes the task by the rules (they
say what finishing is: a commit, say); red — it gets the end of the output and fixes what
failed, and the gate runs again, ``FIX_TRIES`` times at most; still red — it writes down
what fails and sends the task back to the role before its own on the board, and the
daemon moves the task there itself if the agent did not.

A session that cannot go on (its runner is spent or not ready, its id is unknown, it ended
on a limit) leaves the task to a fresh run of its own role: the daemon puts the task back
into that role's place.

An epic is tested as a whole. A task names its epic in its header (``epic``); while other
tasks of the epic are not done, its run passes the role's ``epic_gate`` instead (a quick
command: the tests the task touched, say), or no gate when the role has none, and nothing
is pushed. The run of the epic's last task passes ``gate`` itself: one whole run of the
tests for all the epic's work, and the push after it.
"""

from __future__ import annotations

import json
import os
import subprocess
from dataclasses import replace
from pathlib import Path

from . import gate_lane, runners, say
from .activity import LimitHit
from .limits import Availability, limit_message
from .run import Run, done, keep_awake, replaced, start_agent
from .settings import BACKLOG, Board, Role
from .state import GATE_QUEUE, LANE_QUEUE, RunRecord, State
from .strategy import MOVE, Strategy

GATE, FIX, GREEN, BACK = "gate", "fix", "green", "back"
#: How many times the agent fixes what the gate found before the task goes back.
FIX_TRIES = 2
#: How much of the gate's output the agent is shown: its last lines, at most so many characters.
TAIL_LINES, TAIL_CHARS = 60, 6000
#: How ``status`` and the daemon's log call what a run does after its agent.
STAGE_WORDS = {
    GATE: "test gate", FIX: "fix after the gate", GREEN: "finishing after the gate",
    BACK: "sending back after the gate",
    GATE_QUEUE: "waiting for the test gate", LANE_QUEUE: "the test gate is red, waiting for the lane of its role",
}
#: The environment variable by which the gate's command learns the commit it is to test.
COMMIT = "TASKODEL_COMMIT"
#: The shell that runs the gate and writes its exit code down: a daemon started again reads it there.
GATE_SHELL = 'sh -c "$1" >"$2" 2>&1; echo $? >"$3"'


def stem(record: RunRecord) -> str:
    """The run's log name without its extension: the stages' logs are named after it."""
    return record.log.rsplit(".", 1)[0]


def epic_left(board: Board, strategy: Strategy, record: RunRecord) -> tuple[str, ...]:
    """The other tasks of the run's epic that are not done yet: their labels, from the start of the board.

    A task in the backlog holds its epic open too: the epic ends when every task that names it is done.
    """
    if not record.epic:
        return ()
    left: list[str] = []
    for stage in board.stages[:-1]:
        try:
            tasks = strategy.tasks(stage)
        except Exception:  # a project's own strategy that keeps no list of this place
            continue
        left += [task.label for task in tasks if task.epic == record.epic and task.label != record.label]
    return tuple(dict.fromkeys(left))


def gate_command(record: RunRecord) -> str | None:
    """The command of the gate the run is at: the epic's own while the epic has other tasks to do."""
    return record.epic_gate if record.partial else record.gate


def gate_log(record: RunRecord) -> str:
    """The file of the gate's output for the current try."""
    return f"{stem(record)}.gate{record.fixes + 1}.log"


def step_log(record: RunRecord, stage: str) -> str:
    """The stream of a resumed session in *stage*."""
    return f"{stem(record)}.{stage}{record.fixes if stage == FIX else ''}.jsonl"


def went_on(board: Board, strategy: Strategy, record: RunRecord) -> bool:
    """Whether the run's agent moved its task further along the board than the run's own role.

    A raw task (no number) that has left its file is taken to have gone on: whoever moves one on gives it a number.
    """
    if record.number is None:
        return strategy.fingerprint(record.task) is None
    place, stages = strategy.where(record.number), board.stages
    return place in stages and stages.index(place) > stages.index(record.role)


def previous_place(board: Board, role: Role) -> str:
    """Where a task the gate sends back goes: the place of the role before *role* on the board."""
    index = board.roles.index(role)
    return board.roles[index - 1].key if index else BACKLOG


def place_title(board: Board, place: str) -> str:
    """The place a task goes back to, as the daemon names it: «the backlog», «the role «…»»."""
    return "the backlog" if place == BACKLOG else f"the role «{board.role(place).title}»"


def last_commit(project_dir: Path) -> str | None:
    """The project's last commit: what a gate that begins now tests; ``None`` — no git here."""
    try:
        done = subprocess.run(["git", "rev-parse", "--verify", "HEAD"], cwd=project_dir, capture_output=True, text=True)
    except OSError:
        return None
    return done.stdout.strip() or None if done.returncode == 0 else None


def start(board: Board, record: RunRecord, lock: int) -> subprocess.Popen:
    """Run the run's gate in the project's folder; the run's lane lock goes with it."""
    output = board.logs / gate_log(record)
    code = output.with_suffix(".code")
    code.unlink(missing_ok=True)
    # The daemon's own environment: the agent's account stays out of the project's tests.
    return subprocess.Popen(
        ["/bin/sh", "-c", GATE_SHELL, "taskodel-gate", gate_command(record), str(output), str(code)],
        cwd=board.project_dir, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        env={**os.environ, **({COMMIT: record.commit} if record.commit else {})},
        start_new_session=True, pass_fds=(lock,),
    )


def result(logs: Path, record: RunRecord) -> tuple[int | None, str]:
    """The gate's exit code (``None`` — it wrote none: it was killed) and the end of its output."""
    output = logs / gate_log(record)
    try:
        code: int | None = int(output.with_suffix(".code").read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        code = None
    try:
        lines = output.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        lines = []
    return code, "\n".join(lines[-TAIL_LINES:])[-TAIL_CHARS:]


def codex_session(log: Path) -> str | None:
    """The id of the Codex session whose ``exec --json`` stream *log* is: ``codex exec resume`` takes it."""
    try:
        with log.open(encoding="utf-8", errors="replace") as stream:
            for line in stream:
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(event, dict) and event.get("type") == "thread.started":
                    return event.get("thread_id")
    except OSError:
        pass
    return None


def _told(code: int | None) -> str:
    return f"ended with code {code}" if code is not None else "was cut off and left no exit code"


def _ordinal(number: int) -> str:
    """*number* as «1st», «2nd», «3rd», «11th»."""
    ending = "th" if 10 <= number % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(number % 10, "th")
    return f"{number}{ending}"


def beside_others(record: RunRecord) -> str:
    """What a session after a red gate must know when the gate has a lane of its own: the tree is not as it left it."""
    if not record.gate_lane:
        return ""
    tested = f" (the gate tested `{record.commit}`)" if record.commit else ""
    return (f" While the gate ran, the board went on with other tasks in the same working tree: their changes and "
            f"their commits may lie above yours{tested}. Look at `git log` and `git status` first.")


def fix_prompt(record: RunRecord, code: int | None, tail: str) -> str:
    """What the agent hears when the gate is red. The gate of an epic's last task tested all the epic's work:
    what fails may come from any of its tasks, and is this run's to fix."""
    gate, others = "The test gate", "Do not fix a test of another task: write that it fails."
    if record.partial:
        gate = f"The gate of the epic «{record.epic}»"
    elif record.epic:
        gate = f"The test gate of the whole epic «{record.epic}»"
        others = ("It tested the work of every task of the epic: fix what fails in any of them. Do not fix a test "
                  "of a task outside the epic: write that it fails.")
    return (
        f"{gate} after your work is red: `{gate_command(record)}` {_told(code)}. The end of its output:\n\n"
        f"```\n{tail}\n```\n\n"
        f"The whole output is `{gate_log(record)}` in the board's logs. Fix it by your role's rules; leave the task "
        f"where it lies: the gate will be run again. {others}{beside_others(record)} "
        f"Try {record.fixes + 1} of {FIX_TRIES}."
    )


def green_prompt(board: Board, record: RunRecord, left: tuple[str, ...] = ()) -> str:
    """What the agent hears when the gate is green: the state, and the action it opens — the push of the
    board's branch, where the role's rules have one. The rules of a board may quote the daemon in another
    language, so the words name the action themselves; a board whose rules do not push is not told to.

    A task of an epic that has other tasks to do (*left*) is finished without the push: the epic's last
    task passes the whole gate, and its push takes the work of them all.

    With a lane of its own for the gate this session goes beside another agent, so it leaves the working tree
    alone and pushes the very commit the gate has tested: there may be others above it by now."""
    passed, push, alone = "passed", f"push `{board.branch}` now", ""
    if record.gate_lane:
        alone = (" Another agent is at work in the same working tree: change no file, leave the index and the "
                 "local branch as they are, no pull and no rebase.")
        if record.commit:
            passed = f"passed on the commit `{record.commit}`"
            push = (f"push that commit to `{board.branch}` now, and not those above it; a push that is rejected is "
                    f"left as it is: say so and end")
    if record.partial:
        return (f"The gate of the epic «{record.epic}» is green: `{record.epic_gate}` {passed}. The epic has other "
                f"tasks to do: {', '.join(left)}. Finish the task by your role's rules, but do not push "
                f"`{board.branch}`: the whole epic is tested and pushed once, after its last task.{alone}")
    whole = (f" It tested the whole epic «{record.epic}», this task is its last: the push takes the work of all "
             f"its tasks." if record.epic else "")
    return (f"The test gate is green: `{record.gate}` {passed}.{whole} Finish the task by your role's rules: "
            f"if they have you push after a green gate, {push}.{alone}")


def back_prompt(board: Board, role: Role, record: RunRecord, code: int | None, returns: int) -> str:
    again = f" This is the {_ordinal(returns + 1)} time the gate sends this task back." if returns else ""
    return (
        f"The test gate is still red after {FIX_TRIES} fixes: `{gate_command(record)}` {_told(code)}, the whole output is "
        f"`{gate_log(record)}` in the board's logs. Write into the task what fails and what you tried, and send it "
        f"back to {place_title(board, previous_place(board, role))} by the board's rules.{again}{beside_others(record)}"
    )


def after_gate(code: int | None, record: RunRecord) -> str:
    """What follows the gate: the agent finishes (green), fixes, or sends the task back."""
    if code == 0:
        return GREEN
    return FIX if record.fixes < FIX_TRIES else BACK


def put(board: Board, strategy: Strategy, record: RunRecord, place: str, why: str) -> bool:
    """Bring the run's task back into *place* while it still lies beyond the run's role: wherever the agent
    has put it itself (back to an earlier role, say), it stays. Says what it did; whether the task was moved."""
    where = f"{record.place}: task {record.label}"
    if record.number is None:
        say(f"{where} — {why}; the task has no number, move it to {place_title(board, place)} yourself")
        return False
    if not went_on(board, strategy, record):
        return False
    move = getattr(strategy, MOVE, None)
    if not callable(move):
        say(f"{where} — {why}; the strategy cannot move tasks, move it to {place_title(board, place)} yourself")
        return False
    try:
        move(record.number, place)
    except Exception as error:  # the project's own strategy: whatever it raises, the daemon goes on
        say(f"{where} — {why}; could not move it ({type(error).__name__}: {error}), "
            f"move it to {place_title(board, place)} yourself")
        return False
    say(f"{where} — {why}; the daemon moved it back to {place_title(board, place)}")
    return True


# ---------------------------------------------------------------- the run's stages after its agent


def start_gate(state: State, run: Run, board: Board, strategy: Strategy) -> Run | None:
    """The agent has moved its task on: run the gate, in the same run.

    A task of an epic that has other tasks to do passes the role's ``epic_gate``; ``None`` — the role has
    none, and the task has no gate now: the epic's last task will pass the whole one. A gate with a lane of its
    own begins there, or waits for its turn (``gate_lane.py``).
    """
    left = epic_left(board, strategy, run.record)
    record = replace(run.record, partial=bool(left))
    where = f"{record.place}: task {record.label}"
    if record.partial and not record.epic_gate:
        say(f"{where} — a part of the epic «{record.epic}»: no gate until its last task, left: {', '.join(left)}")
        return None
    if record.gate_lane and not (gate_lane.first_in_line(state, run.record)
                                 and gate_lane.change_lane(state, run, board, record.gate_lane)):
        if record.stage != GATE_QUEUE:
            say(f"{where} — waits for the test gate: it is busy with another task")
        return gate_lane.wait(state, run, GATE_QUEUE)
    record = replace(record, lane=run.record.lane, commit=last_commit(board.project_dir))
    process = start(board, record, run.lock)
    keep_awake(process.pid)
    record = replaced(state, run.record, replace(record, stage=GATE, step_log=gate_log(record), pid=process.pid))
    if record.partial:
        what = f"the gate of the epic «{record.epic}» (left: {', '.join(left)})"
    else:
        what = f"test gate of the whole epic «{record.epic}»" if record.epic else "test gate"
    say(f"{where} — {what} `{gate_command(record)}`, output {record.step_log}")
    return Run(run.role, run.task, process, run.lock, record)


def resume(state: State, run: Run, board: Board, available: Availability, stage: str, prompt: str) -> Run | str:
    """Go on with the agent's session in *stage*, told *prompt*; a string — why it cannot."""
    record = run.record
    # Under the account of the run while that one can. Claude's sessions lie on this machine, and any of its accounts
    # can go on with one; Codex's lie in the profile of each account.
    access = available.access(record.provider, record.account_key)
    if access is None:
        return available.why_not(record.provider)
    if record.provider == "codex" and access.account not in (None, record.account_key):
        return f"its session lies in the profile of {runners.account_name(record.account_key)}, which cannot run now"
    session = record.session or codex_session(board.logs / record.log)
    if session is None:
        return "do not know which session to go on with"
    record = replace(record, stage=stage, fixes=record.fixes + (stage == FIX), session=session, account=access.account)
    record = replace(record, step_log=step_log(record, stage))
    assignment = runners.Assignment(record.provider, record.model, record.effort)
    command = runners.resume_command(assignment, access.executable, session, prompt)
    process = start_agent(command, board.logs / record.step_log, board, access, run.lock)
    record = replaced(state, run.record, replace(record, pid=process.pid))
    say(f"{record.place}: task {record.label} — {STAGE_WORDS[stage]}, log {record.step_log}")
    return Run(run.role, run.task, process, run.lock, record)


def sent_back(state: State, board: Board, strategy: Strategy, record: RunRecord, why: str) -> None:
    """The gate stays red: the task goes to the role before the run's own (if the agent has not sent it)."""
    put(board, strategy, record, previous_place(board, board.role(record.role)), why)
    state.returns[record.label] = state.returns.get(record.label, 0) + 1


def gate_ended(state: State, run: Run, stuck: dict[str, str], board: Board, strategy: Strategy,
               available: Availability, watched: bool) -> Run | None:
    """The gate has run: the same session finishes the task, fixes it or sends it back."""
    record, role = run.record, run.role
    code, tail = result(board.logs, record)
    stage = after_gate(code, record)
    where = f"{record.place}: task {record.label}"
    if stage != GREEN and record.gate_lane and not gate_lane.change_lane(state, run, board, role.lane):
        if record.stage != LANE_QUEUE:
            say(f"{where} — the gate is red (code {code}), waits for the lane {role.lane} to go on")
        return gate_lane.wait(state, run, LANE_QUEUE)
    if run.record.waits:
        run.record = replaced(state, run.record, replace(run.record, stage=GATE))
    record = run.record
    if stage == GREEN:
        left = epic_left(board, strategy, record) if record.partial else ()
        if record.partial and not left:
            # The epic's other tasks were done while its gate ran: this task is the last, the whole gate is its
            # own (its output takes the place of the epic's gate in the same file).
            say(f"{where} — the gate of the epic «{record.epic}» is green, and the epic has no other task left")
            return start_gate(state, run, board, strategy)
        say(f"{where} — the gate is green")
        prompt = green_prompt(board, record, left)
    elif stage == FIX:
        say(f"{where} — the gate is red (code {code}), fix {record.fixes + 1} of {FIX_TRIES}")
        prompt = fix_prompt(record, code, tail)
    else:
        say(f"{where} — the gate is red after {FIX_TRIES} fixes")
        prompt = back_prompt(board, role, record, code, state.returns.get(record.label, 0))
    going = resume(state, run, board, available, stage, prompt)
    if isinstance(going, Run):
        return going
    if stage == BACK:
        sent_back(state, board, strategy, record, f"the session cannot go on ({going})")
    else:
        put(board, strategy, record, role.key, f"the session cannot go on ({going})")
    done(state, run, stuck, strategy, watched)
    return None


def turn_come(state: State, record: RunRecord, stuck: dict[str, str], board: Board, strategy: Strategy,
              available: Availability) -> Run | None:
    """Have a run that waits go on, if its turn has come: it is returned with its process, or still waiting;
    ``None`` — it has ended (its task was moved away meanwhile, say)."""
    run = Run(board.role(record.role), None, None, None, record)
    if record.stage == LANE_QUEUE:
        return gate_ended(state, run, stuck, board, strategy, available, watched=False)
    if went_on(board, strategy, record):
        going = start_gate(state, run, board, strategy)
        if going is not None:
            return going
    done(state, run, stuck, strategy, watched=False)
    return None


def session_ended(state: State, run: Run, stuck: dict[str, str], board: Board, strategy: Strategy,
                  limited: LimitHit | None, watched: bool) -> Run | None:
    """A session the gate went on with has ended: after a fix the gate runs again, while the task still lies
    beyond the run's role (the agent may have sent it back itself, to wait for the owner, say); else the run ends."""
    record = run.record
    if limited is not None:  # it ended on a limit: its stage is left to a fresh run
        why = f"the session was cut short: {limit_message(record.account_key, limited)}"
        if record.stage == BACK:
            sent_back(state, board, strategy, record, why)
        else:
            put(board, strategy, record, run.role.key, why)
    elif record.stage == FIX and went_on(board, strategy, record):
        going = start_gate(state, run, board, strategy)
        if going is not None:
            return going
    elif record.stage == GREEN:
        state.returns.pop(record.label, None)
    elif record.stage == BACK:
        sent_back(state, board, strategy, record, "the gate is red, the agent did not send the task back")
    done(state, run, stuck, strategy, watched)
    return None
