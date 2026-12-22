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
"""

from __future__ import annotations

import json
import os
import subprocess
from dataclasses import replace
from pathlib import Path

from . import runners, say
from .activity import LimitHit
from .limits import Availability, limit_message
from .run import Run, done, keep_awake, replaced, start_agent
from .settings import BACKLOG, Board, Role
from .state import RunRecord, State
from .strategy import MOVE, Strategy

GATE, FIX, GREEN, BACK = "gate", "fix", "green", "back"
#: How many times the agent fixes what the gate found before the task goes back.
FIX_TRIES = 2
#: How much of the gate's output the agent is shown: its last lines, at most so many characters.
TAIL_LINES, TAIL_CHARS = 60, 6000
#: How ``status`` and the daemon's log call what a run does after its agent.
STAGE_WORDS = {
    GATE: "шлюз тестов", FIX: "починка после шлюза", GREEN: "завершение после шлюза", BACK: "возврат после шлюза",
}
#: The shell that runs the gate and writes its exit code down: a daemon started again reads it there.
GATE_SHELL = 'sh -c "$1" >"$2" 2>&1; echo $? >"$3"'


def stem(record: RunRecord) -> str:
    """The run's log name without its extension: the stages' logs are named after it."""
    return record.log.rsplit(".", 1)[0]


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
    return "бэклог" if place == BACKLOG else f"роли «{board.role(place).title}»"


def start(board: Board, record: RunRecord, lock: int) -> subprocess.Popen:
    """Run the run's gate in the project's folder; the run's lane lock goes with it."""
    output = board.logs / gate_log(record)
    code = output.with_suffix(".code")
    code.unlink(missing_ok=True)
    # The daemon's own environment: the agent's account stays out of the project's tests.
    return subprocess.Popen(
        ["/bin/sh", "-c", GATE_SHELL, "taskodel-gate", record.gate, str(output), str(code)],
        cwd=board.project_dir, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        env=dict(os.environ), start_new_session=True, pass_fds=(lock,),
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
    return f"завершился с кодом {code}" if code is not None else "оборвался, не сказав кода"


def fix_prompt(record: RunRecord, code: int | None, tail: str) -> str:
    return (
        f"Шлюз тестов после твоей работы красный: `{record.gate}` {_told(code)}. Конец вывода:\n\n```\n{tail}\n```\n\n"
        f"Весь вывод — `{gate_log(record)}` в журналах доски. Почини по правилам своей роли; задача пусть лежит, "
        f"где лежит: шлюз прогонят снова. Тест чужой задачи не чини, так и напиши. "
        f"Попытка {record.fixes + 1} из {FIX_TRIES}."
    )


def green_prompt(record: RunRecord) -> str:
    return f"Шлюз тестов зелёный: `{record.gate}` прошёл. Заверши задачу по правилам своей роли."


def back_prompt(board: Board, role: Role, record: RunRecord, code: int | None, returns: int) -> str:
    again = f" Шлюз возвращает эту задачу уже {returns + 1}-й раз." if returns else ""
    return (
        f"Шлюз тестов всё ещё красный после {FIX_TRIES} починок: `{record.gate}` {_told(code)}, весь вывод — "
        f"`{gate_log(record)}` в журналах доски. Запиши в задачу, что падает и что ты пробовал, и верни её "
        f"{place_title(board, previous_place(board, role))} по правилам доски.{again}"
    )


def after_gate(code: int | None, record: RunRecord) -> str:
    """What follows the gate: the agent finishes (green), fixes, or sends the task back."""
    if code == 0:
        return GREEN
    return FIX if record.fixes < FIX_TRIES else BACK


def put(board: Board, strategy: Strategy, record: RunRecord, place: str, why: str) -> bool:
    """Bring the run's task back into *place* while it still lies beyond the run's role: wherever the agent
    has put it itself (back to an earlier role, say), it stays. Says what it did; whether the task was moved."""
    where = f"{record.place}: задача {record.label}"
    if record.number is None:
        say(f"{where} — {why}; задача без номера, переложите её {place_title(board, place)} сами")
        return False
    if not went_on(board, strategy, record):
        return False
    move = getattr(strategy, MOVE, None)
    if not callable(move):
        say(f"{where} — {why}; стратегия не умеет переносить задачи, переложите её {place_title(board, place)} сами")
        return False
    try:
        move(record.number, place)
    except Exception as error:  # the project's own strategy: whatever it raises, the daemon goes on
        say(f"{where} — {why}; перенести не удалось ({type(error).__name__}: {error})")
        return False
    say(f"{where} — {why}; демон вернул её {place_title(board, place)}")
    return True


# ---------------------------------------------------------------- the run's stages after its agent


def start_gate(state: State, run: Run, board: Board) -> Run:
    """The agent has moved its task on: run the gate, in the same run."""
    process = start(board, run.record, run.lock)
    keep_awake(process.pid)
    record = replaced(state, run.record, replace(run.record, stage=GATE, step_log=gate_log(run.record),
                                                 pid=process.pid))
    say(f"{record.place}: задача {record.label} — шлюз тестов `{record.gate}`, вывод {record.step_log}")
    return Run(run.role, run.task, process, run.lock, record)


def resume(state: State, run: Run, board: Board, available: Availability, stage: str, prompt: str) -> Run | str:
    """Go on with the agent's session in *stage*, told *prompt*; a string — why it cannot."""
    record = run.record
    access = available.access(record.provider)
    if access is None:
        return available.why_not(record.provider)
    session = record.session or codex_session(board.logs / record.log)
    if session is None:
        return "не знаю, какую сессию продолжать"
    record = replace(record, stage=stage, fixes=record.fixes + (stage == FIX), session=session)
    record = replace(record, step_log=step_log(record, stage))
    assignment = runners.Assignment(record.provider, record.model, record.effort)
    command = runners.resume_command(assignment, access.executable, session, prompt)
    process = start_agent(command, board.logs / record.step_log, board, access, run.lock)
    record = replaced(state, run.record, replace(record, pid=process.pid))
    say(f"{record.place}: задача {record.label} — {STAGE_WORDS[stage]}, журнал {record.step_log}")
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
    where = f"{record.place}: задача {record.label}"
    if stage == GREEN:
        say(f"{where} — шлюз зелёный")
        prompt = green_prompt(record)
    elif stage == FIX:
        say(f"{where} — шлюз красный (код {code}), починка {record.fixes + 1} из {FIX_TRIES}")
        prompt = fix_prompt(record, code, tail)
    else:
        say(f"{where} — шлюз красный после {FIX_TRIES} починок")
        prompt = back_prompt(board, role, record, code, state.returns.get(record.label, 0))
    going = resume(state, run, board, available, stage, prompt)
    if isinstance(going, Run):
        return going
    if stage == BACK:
        sent_back(state, board, strategy, record, f"продолжить сессию нельзя ({going})")
    else:
        put(board, strategy, record, role.key, f"продолжить сессию нельзя ({going})")
    done(state, run, stuck, strategy, watched)
    return None


def session_ended(state: State, run: Run, stuck: dict[str, str], board: Board, strategy: Strategy,
                  limited: LimitHit | None, watched: bool) -> Run | None:
    """A session the gate went on with has ended: after a fix the gate runs again, while the task still lies
    beyond the run's role (the agent may have sent it back itself, to wait for the owner, say); else the run ends."""
    record = run.record
    if limited is not None:  # it ended on a limit: its stage is left to a fresh run
        why = f"сессия прервалась: {limit_message(record.provider, limited)}"
        if record.stage == BACK:
            sent_back(state, board, strategy, record, why)
        else:
            put(board, strategy, record, run.role.key, why)
    elif record.stage == FIX and went_on(board, strategy, record):
        return start_gate(state, run, board)
    elif record.stage == GREEN:
        state.returns.pop(record.label, None)
    elif record.stage == BACK:
        sent_back(state, board, strategy, record, "шлюз красный, агент задачу не вернул")
    done(state, run, stuck, strategy, watched)
    return None
