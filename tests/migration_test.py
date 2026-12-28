# SPDX-License-Identifier: MIT
# Copyright (c) 2026 alboro <alboro@users.noreply.github.com>

"""``migrate``: the task files of a board get the properties header in place of their four old lines.

The data goes into the header, the words a person wrote beside it stay in the task, and the queue
reads the board after the move exactly as before it.
"""

from __future__ import annotations

import hashlib
import re

import pytest

from tests.support import FABLE_INI

LONG = """\
# 390. Отчёт собирается за минуту

**Зависит от:** 366, 381 (формат отчёта задаёт 382;
в двух файлах лежит работа 366).

**Ждёт владельца:** слово о выкате
на сервер.

**Приоритет:** вне порядка — так сказано 22 декабря 2026 года.

**Модель:** ревьюер — fable (очень важная задача).

Вступление.

## Слова владельца

**Зависит от:** это уже текст раздела, а не строка задачи.
"""

LONG_MOVED = """\
---
depends_on: [366, 381]
waits_for_owner: "слово о выкате на сервер."
priority: raised
models: {reviewer: fable}
---
# 390. Отчёт собирается за минуту

О зависимостях: формат отчёта задаёт 382;
в двух файлах лежит работа 366.

О приоритете: вне порядка — так сказано 22 декабря 2026 года.

О модели: очень важная задача.

Вступление.

## Слова владельца

**Зависит от:** это уже текст раздела, а не строка задачи.
"""


def _convert(project, migration, text: str) -> str:
    return migration.convert(text, project.board().roles)


def _moved(project, migration, lines: str) -> tuple[str, str]:
    """The header and what is left under the title of a task whose old lines are *lines*."""
    new = _convert(project, migration, f"# 12. T\n\n{lines}\n\n## Слова владельца\n\nтекст\n")
    header, title, rest = new.partition("# 12. T\n")
    assert title and header.startswith("---\n") and header.endswith("\n---\n")
    left, section, _ = rest.partition("\n## Слова владельца\n\nтекст\n")
    assert section
    return header[4:-5], left.strip("\n")


def test_the_four_lines_become_the_header_and_their_words_stay_under_the_title(project, migration):
    assert _convert(project, migration, LONG) == LONG_MOVED


@pytest.mark.parametrize(("line", "header", "left"), [
    ("**Зависит от:** —.", "depends_on: []", ""),
    ("**Зависит от:** —", "depends_on: []", ""),
    ("**Зависит от:** — .", "depends_on: []", ""),
    ("**Зависит от:** 246", "depends_on: [246]", ""),
    ("**Зависит от:** 246, 247, 248, 249.", "depends_on: [246, 247, 248, 249]", ""),
    ("**Зависит от:** 5 и 6.", "depends_on: [5, 6]", ""),
    ("**Зависит от:** 249, 257 (их контракты переписываются 26 ноября 2026 года).", "depends_on: [249, 257]",
     "О зависимостях: их контракты переписываются 26 ноября 2026 года."),
    ("**Зависит от:** — (условия словами в разделе «Что нужно до начала»).", "depends_on: []",
     "О зависимостях: условия словами в разделе «Что нужно до начала»."),
    ("**Зависит от:** — . Меняет разбор новых PDF. Так решено 3 мая.", "depends_on: []",
     "О зависимостях: Меняет разбор новых PDF. Так решено 3 мая."),
    ("**Зависит от:** нет. Рядом: [284](../0-backlog/284-x.md)", "depends_on: []",
     "О зависимостях: Рядом: [284](../0-backlog/284-x.md)"),
    ("**Зависит от:** 364\n(от 363 больше не зависит).", "depends_on: [364]",
     "О зависимостях: от 363 больше не зависит."),
    ("**Зависит от:** 4.\n**Дата:** 2026-10-30.", "depends_on: [4]", "**Дата:** 2026-10-30."),
])
def test_the_dependencies_go_into_the_header_and_their_explanation_stays(project, migration, line, header, left):
    assert _moved(project, migration, line) == (header, left)


# The queue read the numbers before the first bracket or full stop only. The move does not make a
# dependency of what the queue never read: such words stay in the task as they were.
@pytest.mark.parametrize(("line", "header", "left"), [
    ("**Зависит от:** [266](266-journal.md) — выполнена.", "depends_on: []",
     "О зависимостях: [266](266-journal.md) — выполнена."),
    ("**Зависит от:** 386, 395 (договоры отдельно), 401 (уже берёт группы).", "depends_on: [386, 395]",
     "О зависимостях: (договоры отдельно), 401 (уже берёт группы)."),
    ("**Зависит от:** задачи 249 и 257 (контракты).", "depends_on: [249, 257]",
     "О зависимостях: задачи 249 и 257 (контракты)."),
])
def test_words_the_queue_did_not_read_as_numbers_stay_words(project, migration, line, header, left):
    assert _moved(project, migration, line) == (header, left)


@pytest.mark.parametrize(("line", "header", "left"), [
    ("**Приоритет:**", "depends_on: []\npriority: raised", ""),
    ("**Приоритет:** вне порядка — так сказано 20 декабря 2026 года.", "depends_on: []\npriority: raised",
     "О приоритете: вне порядка — так сказано 20 декабря 2026 года."),
    ("**Приоритет:** P1 — молча искажает\nчисло.\n**Дата:** 2026-10-30.", "depends_on: []\npriority: raised",
     "О приоритете: P1 — молча искажает\nчисло.\n**Дата:** 2026-10-30."),
    ("**Ждёт владельца:** этап 4 —\nразрешение на запись.",
     'depends_on: []\nwaits_for_owner: "этап 4 — разрешение на запись."', ""),
    ('**Ждёт владельца:** ответ "да" или «нет» про C:\\x.',
     'depends_on: []\nwaits_for_owner: "ответ \\"да\\" или «нет» про C:\\\\x."', ""),
    ("**Модель:** ревьюер — fable.", "depends_on: []\nmodels: {reviewer: fable}", ""),
    ("**Модель:** Планировщик: codex, reviewer - opus.",
     "depends_on: []\nmodels: {planner: codex, reviewer: opus}", ""),
    ("**Модель:** ревьюер — fable (так решено 22 декабря: очень важная задача).",
     "depends_on: []\nmodels: {reviewer: fable}", "О модели: так решено 22 декабря: очень важная задача."),
    ("**Модель:** планировщик — codex (дешевле), ревьюер — opus (важно).",
     "depends_on: []\nmodels: {planner: codex, reviewer: opus}", "О модели: (дешевле) (важно)."),
])
def test_the_other_lines_go_into_the_header_and_their_words_stay(project, migration, line, header, left):
    assert _moved(project, migration, line) == (header, left)


def test_a_task_without_the_old_lines_gets_a_header_with_no_dependencies(project, migration):
    old = "# 12. T\n\nТекст задачи.\n\n## Слова владельца\n\nтекст"

    assert _convert(project, migration, old) == "---\ndepends_on: []\n---\n" + old


def test_the_lines_of_a_task_without_sections_are_moved_too(project, migration):
    old = "# 12. T\n\n**Зависит от:** 7.\n\n**Ждёт владельца:** ответ.\n"

    assert _convert(project, migration, old) == '---\ndepends_on: [7]\nwaits_for_owner: "ответ."\n---\n# 12. T\n'


# What cannot be moved without a guess is left as it is, with the reason.
@pytest.mark.parametrize(("lines", "reason"), [
    ("**Модель:** ревьер — fable.", "no role «ревьер»"),
    ("**Модель:** fable", "need «<role> — <preset>»"),
    ("**Модель:** ревьюер — fable, reviewer — opus", "the role «reviewer» is named twice"),
    ("**Модель:** ревьюер — fa{ble", "the preset «fa{ble»"),
    ("**Зависит от:** 5.\n\n**Зависит от:** 6.", "the line «Зависит от» is there twice"),
    ("**Модель:** ревьюер — fable.\n\n**Модели:** планировщик — codex.", "the line «Модель» is there twice"),
    ("**Ждёт владельца:**", "the line «Ждёт владельца» does not say what"),
    ("**Ждёт владельца:** ответ.\n**Приоритет:** вне порядка.", "lines are stuck together in one paragraph"),
    ("**Модель:** ревьюер — fable.\n**Зависит от:** 5.", "lines are stuck together in one paragraph"),
    ("Строка **Приоритет:** стоит в середине абзаца.", "«**Приоритет:**» does not begin its line"),
    ("**Зависит от:** 5.\r\n\r\nТекст.", "the lines end with"),
])
def test_what_cannot_be_moved_safely_is_refused_with_the_reason(project, migration, lines, reason):
    with pytest.raises(migration.NotConverted, match=re.escape(reason)):
        _convert(project, migration, f"# 12. T\n\n{lines}\n\n## Слова владельца\n\nтекст\n")


def _board_of_both_kinds(project) -> None:
    project.write_ini(FABLE_INI)
    project.task("0-backlog", "150-a.md", "**Зависит от:** — (когда-нибудь).")
    project.task("1-spec", "290-b.md", "**Зависит от:** 150.\n\n**Ждёт владельца:** какие правила\nпервыми.")
    project.task("2-plan", "301-c.md", "**Зависит от:** 290, 100, 257.")
    project.task("3-code", "300-d.md", "**Зависит от:** 257, 150, 999, 100 (контракты).", plan=True)
    project.task("3-code", "302-e.md", "**Зависит от:** 257.\n\n**Приоритет:** вне порядка — так сказано.", plan=True)
    project.task("3-code", "303-f.md", plan=True)
    project.task("4-review", "257-g.md", "**Модель:** ревьюер — fable (важная задача).")
    project.task("4-review", "258-h.md", "**Модель:** ревьюер — fabel.")
    project.task("5-done", "100-i.md", "**Приоритет:** P1 — портит текст молча.\n**Дата:** 2026-10-30.")
    project.task("5-done", "epic-stress/99-j.md", "**Зависит от:** [98](98-x.md) — сделана.")
    project.headed("4-review", "259-k.md", 'depends_on: [100]\nwaits_for_owner: "выкат"')
    (project.tasks / "4-review" / "label.md").write_text("Поменять подпись.\n\n**Приоритет:** да.\n", encoding="utf-8")
    project.task("epic-ideas", "155-l.md", "**Зависит от:** 5.")


def _picture(project, queue) -> list:
    """What the queue makes of the board: every role's tasks in order, with all that decides who is taken."""
    board = project.board()
    strategy = project.strategy(board)
    seen = []
    for role in board.roles:
        takeable = [task.key for task in queue.takeable(board, strategy, role, {})]
        for task in strategy.tasks(role.key):
            named = queue.models_of(board, task)
            seen.append((role.key, task.label, task.name, task.owner_wait, task.raised, task.depends_on,
                         sorted(named.presets.items()), named.problem, task.fault, task.key in takeable))
    seen.append([(role.key, task.label, missing) for role, task, missing in queue.blocked(board, strategy)])
    seen.append([(role.key, task.label) for role, task in queue.waiting_for_owner(board, strategy)])
    return seen


def _sums(project) -> dict:
    return {path.relative_to(project.dir).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted(project.tasks.rglob("*")) if path.is_file()}


def test_the_queue_reads_the_board_after_the_move_as_before_it(project, migration, queue):
    _board_of_both_kinds(project)
    before = _picture(project, queue)
    board = project.board()

    plan = migration.plan(board, project.strategy(board))
    migration.write(plan)

    assert _picture(project, queue) == before
    assert queue.old_headers(board, project.strategy(board)) == []
    assert [change.key for change in plan.changes] == [
        "docs/tasks/0-backlog/150-a.md", "docs/tasks/1-spec/290-b.md", "docs/tasks/2-plan/301-c.md",
        "docs/tasks/3-code/300-d.md", "docs/tasks/3-code/302-e.md", "docs/tasks/3-code/303-f.md",
        "docs/tasks/4-review/257-g.md", "docs/tasks/4-review/258-h.md", "docs/tasks/5-done/100-i.md",
        "docs/tasks/5-done/epic-stress/99-j.md",
    ]
    assert (plan.left, plan.ready) == ((), 1)


def test_the_plan_alone_writes_nothing_and_a_second_move_changes_nothing(project, migration):
    _board_of_both_kinds(project)
    untouched = _sums(project)
    board = project.board()

    plan = migration.plan(board, project.strategy(board))
    assert _sums(project) == untouched

    migration.write(plan)
    moved = _sums(project)
    assert [key for key in moved if moved[key] != untouched[key]] == [change.key for change in plan.changes]

    again = migration.plan(board, project.strategy(board))
    migration.write(again)
    assert (again.changes, again.left, again.ready) == ((), (), 11)
    assert _sums(project) == moved


# The task files of a board's first places may lie uncommitted: a move cut short must not leave one half written.
def test_a_move_cut_short_leaves_every_file_whole(project, migration, monkeypatch):
    _board_of_both_kinds(project)
    board = project.board()
    untouched = _sums(project)
    plan = migration.plan(board, project.strategy(board))
    put = migration.os.replace
    done = []

    def replace(source, target):
        if len(done) == 2:
            raise OSError("no space left")
        done.append(target)
        put(source, target)

    monkeypatch.setattr(migration.os, "replace", replace)

    with pytest.raises(OSError):
        migration.write(plan)

    after = _sums(project)
    assert [key for key in after if after[key] != untouched[key]] == [change.key for change in plan.changes[:2]]
    assert sorted(after) == sorted(untouched)  # and no file of the move is left beside the tasks


def test_only_the_numbered_tasks_of_the_stages_are_moved(project, migration):
    _board_of_both_kinds(project)
    board = project.board()
    untouched = _sums(project)

    migration.write(migration.plan(board, project.strategy(board)))

    moved = _sums(project)
    same = [key for key in moved if moved[key] == untouched[key]]
    assert same == ["docs/tasks/4-review/259-k.md", "docs/tasks/4-review/label.md", "docs/tasks/README.md",
                    "docs/tasks/epic-ideas/155-l.md"]


# The data-free words of every old line are still in the task after the move.
def test_no_word_a_person_wrote_beside_the_data_is_lost(project, migration, old_lines):
    _board_of_both_kinds(project)
    board = project.board()
    plan = migration.plan(board, project.strategy(board))

    for change in plan.changes:
        head = old_lines.head(change.old)
        moved_head = change.new.split("\n---\n", 1)[1].split("\n## ", 1)[0]
        wait = old_lines.owner_wait(head)
        for line in head.splitlines():
            if not line.startswith("**") or line.startswith("**Ждёт владельца:**"):
                continue
            words = [word for word in re.findall(r"[^\W\d]+", line.split(":**", 1)[1])
                     if word not in ("ревьюер", "fable", "fabel")]
            assert [word for word in words if word not in moved_head] == [], change.key
        if wait is not None:
            assert f'waits_for_owner: "{wait}"' in change.new
        assert not re.search(r"^\*\*(Зависит от|Ждёт владельца|Приоритет|Модел[ьи]):\*\*", moved_head, re.M)
        assert change.new.endswith(change.old.split("\n## ", 1)[1])


def test_a_file_the_move_does_not_understand_is_left_and_named(project, migration):
    kept = project.task("1-spec", "290-a.md", "**Модель:** ревьер — fable.")
    broken = project.headed("1-spec", "291-b.md", "depend_on: []")
    project.task("1-spec", "292-c.md", "**Зависит от:** 290.")
    board = project.board()
    untouched = (kept.read_bytes(), broken.read_bytes())

    plan = migration.plan(board, project.strategy(board))
    migration.write(plan)

    assert plan.left == (
        ("docs/tasks/1-spec/290-a.md", "the line «Модель»: no role «ревьер», there are: спецификатор, планировщик, "
                                       "реализатор, ревьюер"),
        ("docs/tasks/1-spec/291-b.md", "it has a header already, but with an error — line 2: unknown key "
                                       "«depend_on», there are: depends_on, waits_for_owner, priority, models, "
                                       "epic"),
    )
    assert [change.key for change in plan.changes] == ["docs/tasks/1-spec/292-c.md"]
    assert (kept.read_bytes(), broken.read_bytes()) == untouched


def test_a_file_that_is_not_text_is_left_and_named(project, migration):
    path = project.task("1-spec", "290-a.md", "**Зависит от:** 150.")
    path.write_bytes(b"# 290\n\n**\xc7\xe0\xe2\xe8\xf1\xe8\xf2 \xee\xf2:** 150.\n")
    board = project.board()

    plan = migration.plan(board, project.strategy(board))

    assert (plan.changes, plan.left) == ((), (("docs/tasks/1-spec/290-a.md", "the file is not UTF-8"),))


def test_the_command_shows_the_move_and_writes_it_only_when_told(project, cli, capsys):
    project.task("3-code", "300-a.md", "**Зависит от:** 257, 150 (контракты).\n\n**Приоритет:** вне порядка.")
    project.task("5-done", "100-b.md")
    project.headed("4-review", "259-c.md")
    untouched = _sums(project)

    assert cli.main(["migrate", "--project", str(project.dir)]) == 0

    shown = capsys.readouterr().out.splitlines()
    assert shown == [
        "docs/tasks/3-code/300-a.md",
        "  + ---",
        "  + depends_on: [257, 150]",
        "  + priority: raised",
        "  + ---",
        "  - **Зависит от:** 257, 150 (контракты).",
        "  + О зависимостях: контракты.",
        "  - **Приоритет:** вне порядка.",
        "  + О приоритете: вне порядка.",
        "docs/tasks/5-done/100-b.md",
        "  + ---",
        "  + depends_on: []",
        "  + ---",
        "The move to headers: files to change — 2, with a header already — 1, not understood — 0",
        "Nothing is written: this only shows the move. To write it — the same command with --write",
    ]
    assert _sums(project) == untouched

    assert cli.main(["migrate", "--write", "--project", str(project.dir)]) == 0

    assert capsys.readouterr().out.splitlines() == [
        "moved: docs/tasks/3-code/300-a.md",
        "moved: docs/tasks/5-done/100-b.md",
        "The move to headers: files changed — 2, with a header already — 1, not understood — 0",
    ]
    assert (project.tasks / "3-code" / "300-a.md").read_text(encoding="utf-8").startswith(
        "---\ndepends_on: [257, 150]\npriority: raised\n---\n# 300-a.md\n\nО зависимостях: контракты.\n\n"
        "О приоритете: вне порядка.\n\n## Слова владельца\n")

    assert cli.main(["migrate", "--write", "--project", str(project.dir)]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "The move to headers: files changed — 0, with a header already — 3, not understood — 0",
    ]


def test_the_command_names_what_it_left_and_ends_with_an_error(project, cli, capsys):
    project.task("1-spec", "290-a.md", "**Модель:** ревьер — fable.")
    project.task("1-spec", "292-b.md", "**Зависит от:** 290.")
    untouched = _sums(project)

    assert cli.main(["migrate", "--project", str(project.dir)]) == 1
    shown = capsys.readouterr().out.splitlines()
    assert shown[-4:] == [
        "Not understood, left as they are:",
        "  docs/tasks/1-spec/290-a.md — the line «Модель»: no role «ревьер», there are: спецификатор, планировщик, "
        "реализатор, ревьюер",
        "The move to headers: files to change — 1, with a header already — 0, not understood — 1",
        "Nothing is written: this only shows the move. To write it — the same command with --write",
    ]
    assert _sums(project) == untouched

    assert cli.main(["migrate", "--write", "--project", str(project.dir)]) == 1

    assert capsys.readouterr().out.splitlines() == [
        "moved: docs/tasks/1-spec/292-b.md",
        "Not understood, left as they are:",
        "  docs/tasks/1-spec/290-a.md — the line «Модель»: no role «ревьер», there are: спецификатор, планировщик, "
        "реализатор, ревьюер",
        "The move to headers: files changed — 1, with a header already — 0, not understood — 1",
    ]


# A project's own strategy reads its tasks itself, in its own way: the command does not touch them.
def test_a_board_with_its_own_strategy_is_not_moved(project, cli, capsys):
    (project.dir / "tasks.py").write_text(
        "from taskodel.folders import Folders\n\n"
        "def make_strategy(settings, project_dir, roles):\n"
        "    stages = dict(settings)\n"
        "    return Folders(project_dir, stages.pop('root'), stages, roles)\n", encoding="utf-8")
    project.write_ini((project.dir / "taskodel.ini").read_text(encoding="utf-8")
                      .replace("[board]\n", "[board]\nstrategy = tasks.py\n").replace("[folders]", "[tasks.py]"))
    task = project.task("1-spec", "290-a.md", "**Зависит от:** 150.")
    untouched = task.read_bytes()

    assert cli.main(["migrate", "--write", "--project", str(project.dir)]) == 1

    told = capsys.readouterr()
    assert told.out == "" and "its own strategy (tasks.py)" in told.err
    assert task.read_bytes() == untouched
