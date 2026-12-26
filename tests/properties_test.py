# SPDX-License-Identifier: MIT
# Copyright (c) 2026 alboro <alboro@users.noreply.github.com>

"""The properties header of a task file: four keys between two ``---`` lines, read strictly.

A task's data stands apart from the words about it, and a slip in the data is told, never guessed.
"""

from __future__ import annotations

from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]

TASK = """\
---
depends_on: [366, 381, 442]
waits_for_owner: "слово о выкате на сервер"
priority: raised
models: {reviewer: fable}
---
# 390. Отчёт собирается за минуту

Текст задачи.
"""


def _fault(properties, header: str):
    with pytest.raises(properties.HeaderError) as caught:
        properties.parse(f"---\n{header}\n---\n# 12. T\n")
    return caught.value


def test_the_header_names_the_four_properties_of_a_task(properties):
    read = properties.parse(TASK)

    assert read == properties.Properties(
        depends_on=(366, 381, 442), waits_for_owner="слово о выкате на сервер", raised=True,
        models=(("reviewer", "fable"),),
    )


def test_a_task_with_no_dependencies_says_so_and_the_other_keys_may_be_absent(properties):
    read = properties.parse("---\ndepends_on: []\n---\n# 12. T\n")

    assert read == properties.Properties(depends_on=(), waits_for_owner=None, raised=False, models=())


def test_the_keys_come_in_any_order_and_spaces_do_not_matter(properties):
    read = properties.parse("---\nmodels: { reviewer: fable ,planner: codex-xhigh }  \npriority:   raised\n"
                            "depends_on: [ 7,9 ]\n---  \n# 12. T\n")

    assert read == properties.Properties(
        depends_on=(7, 9), raised=True, models=(("reviewer", "fable"), ("planner", "codex-xhigh")),
    )


def test_a_quote_and_a_backslash_in_the_owner_s_wait_are_escaped(properties):
    read = properties.parse('---\ndepends_on: []\nwaits_for_owner: "ответ «да» или \\"нет\\" на C:\\\\x: 1"\n---\n')

    assert read.waits_for_owner == 'ответ «да» или "нет" на C:\\x: 1'


# Only the very first line opens a header: a rule further down is the task's own text.
@pytest.mark.parametrize(("text", "has"), [
    ("---\ndepends_on: []\n---\n# 12. T\n", True),
    ("---  \ndepends_on: []\n---\n", True),
    ("---", True),
    ("# 12. T\n\n---\ndepends_on: []\n---\n", False),
    ("\n---\ndepends_on: []\n---\n", False),
    ("----\ndepends_on: []\n----\n", False),
    ("", False),
])
def test_a_header_is_there_when_the_first_line_of_the_file_opens_it(properties, text, has):
    assert properties.has_header(text) is has


# A typo in a key must not turn into «no dependencies»: the line is named.
@pytest.mark.parametrize(("header", "line", "words"), [
    ("depend_on: [5]", 2, "unknown key «depend_on»"),
    ("depends_on: []\nepic: stress", 3, "unknown key «epic»"),
    ("depends_on: []\nDepends_on: [5]", 3, "unknown key «Depends_on»"),
    ("depends_on: []\nзависит от: 5", 3, "need «key: value»"),
    ("depends_on:", 2, "need «key: value»"),
    ("depends_on: []\n\npriority: raised", 3, "need «key: value»"),
    ("depends_on: []\n# почему так", 3, "need «key: value»"),
    ("depends_on: []\n  priority: raised", 3, "need «key: value»"),
    ("depends_on:[5]", 2, "need «key: value»"),
    ("depends_on: []\ndepends_on: [5]", 3, "the key «depends_on» is already on line 2"),
    ("priority: raised", 3, "no key depends_on"),
])
def test_a_slip_in_the_keys_is_named_with_its_line(properties, header, line, words):
    fault = _fault(properties, header)

    assert fault.line == line and words in fault.problem
    assert str(fault) == f"line {line}: {fault.problem}"


def test_an_empty_header_lacks_its_dependencies(properties):
    with pytest.raises(properties.HeaderError) as caught:
        properties.parse("---\n---\n# 12. T\n")

    assert (caught.value.line, caught.value.problem) == (2, "no key depends_on (no dependencies — depends_on: [])")


@pytest.mark.parametrize("value", [
    "5", "5, 6", "[5, 6", "[5,]", "[a]", "[5 6]", "[-5]", "[5.0]", "[007]", "—", "нет", '"[5]"', "[[5]]",
])
def test_dependencies_are_a_list_of_numbers_in_square_brackets(properties, value):
    fault = _fault(properties, f"depends_on: {value}")

    assert fault.line == 2 and fault.problem.startswith("depends_on — ")


@pytest.mark.parametrize("value", [
    "ответ на вопрос 3", '""', '"   "', '"ответ', 'ответ"', "'ответ'", '"ответ" и выкат', '"путь C:\\x"',
    '"сказал "да""', '"ответ\\n"',
])
def test_the_owner_s_wait_is_one_quoted_line_that_says_what_is_awaited(properties, value):
    fault = _fault(properties, f"depends_on: []\nwaits_for_owner: {value}")

    assert fault.line == 3 and fault.problem.startswith("waits_for_owner — ")


def test_a_low_priority_is_read_and_written_back(properties):
    low = properties.parse("---\ndepends_on: [68]\npriority: low\n---\n# 72. Old suites\n")

    assert (low.raised, low.low) == (False, True)
    assert properties.render(low) == "---\ndepends_on: [68]\npriority: low\n---\n"


@pytest.mark.parametrize("value", ["high", "Raised", "raised!", "вне порядка", '"raised"', "true", "1"])
def test_a_priority_is_raised_or_low(properties, value):
    fault = _fault(properties, f"depends_on: []\npriority: {value}")

    assert fault.line == 3 and fault.problem.startswith("priority — ")


@pytest.mark.parametrize("value", [
    "reviewer: fable", "{}", "{reviewer}", "{reviewer: }", "{reviewer:fable}", "{reviewer: fable", "{ревьюер: fable}",
    "{Reviewer: fable}", "{reviewer: fable opus}", "{reviewer: fable,}", "{reviewer: {fable}}", "fable",
    "{reviewer: fable, reviewer: opus}",
])
def test_models_are_pairs_of_a_role_key_and_a_preset_in_braces(properties, value):
    fault = _fault(properties, f"depends_on: []\nmodels: {value}")

    assert fault.line == 3 and fault.problem.startswith("models — ")


@pytest.mark.parametrize("text", ["---\ndepends_on: []\n# 12. T\n\nТекст.\n", "---\n", "---"])
def test_a_header_that_is_not_closed_is_named_by_its_first_line(properties, text):
    with pytest.raises(properties.HeaderError) as caught:
        properties.parse(text)

    assert caught.value.line == 1 and "the header is not closed" in caught.value.problem


def test_the_header_is_written_as_it_is_read(properties):
    given = properties.Properties(
        depends_on=(366, 381), waits_for_owner='ответ «да» или "нет" на C:\\x', raised=True,
        models=(("reviewer", "fable"), ("planner", "codex")),
    )

    written = properties.render(given)

    assert written == ('---\ndepends_on: [366, 381]\nwaits_for_owner: "ответ «да» или \\"нет\\" на C:\\\\x"\n'
                       "priority: raised\nmodels: {reviewer: fable, planner: codex}\n---\n")
    assert properties.parse(written + "# 12. T\n") == given


def test_a_task_with_nothing_to_tell_still_names_its_dependencies(properties):
    assert properties.render(properties.Properties()) == "---\ndepends_on: []\n---\n"


# Whoever writes a task by the README or by the example rules writes the header, not the old lines.
def test_the_readme_and_the_example_rules_tell_of_the_header(properties):
    readme = (REPO / "README.md").read_text(encoding="utf-8")
    rules = (REPO / "examples" / "rules.md").read_text(encoding="utf-8")
    old_lines = ("**Зависит от:**", "**Ждёт владельца:**", "**Приоритет:**", "**Модель:**")

    assert [key for key in properties.KEYS if f"`{key}`" not in readme] == []
    assert [key for key in properties.KEYS if f"\n{key}: " not in rules] == []
    assert [line for line in old_lines if line in rules] == []
    assert "`migrate`" in readme
