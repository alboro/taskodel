# The task board

An example of a board's rules for Taskodel: copy it into the project (its path is the
`rules` key of `taskodel.ini`) and rewrite it for your project, in your project's
language. The daemon only tells an agent «you play such a role, read the rules, your
task is this one»; everything else the agent takes from here. So the rules are a part
of the project, not of Taskodel.

The heading of a role's section is «<number>. <Title>»: the number is the role's place
in `taskodel.ini`, the title is its `title` with a capital letter. The command
`bin/taskodel check` checks that the section of every role the daemon runs is there.

## Common rules

**The board.** A column is a folder, a task is a file `<number>-<name>.md`. The folder
says whose turn it is. A role has finished its work — the task moves to the next folder
(`mv`, then fix the links to the file).

| Folder | Role |
|---|---|
| `0-backlog/` | postponed: not needed now |
| `1-spec/` | specifier (a person) |
| `2-plan/` | planner |
| `3-code/` | implementer |
| `4-review/` | reviewer |
| `5-done/` | done |

**The properties header.** A task file begins with a header: a block between two `---`
lines; the first line of the file is `---`. Under the header come the title and the
text of the task:

```
---
depends_on: [<task numbers, commas between them>]
waits_for_owner: "<what exactly: an answer, a permission, a rollout>"
priority: raised
models: {<role key>: <preset from taskodel.ini>}
epic: <the name of the epic>
---
# <number>. <What should come out>
```

- `depends_on` holds the numbers of the tasks this one depends on. The key is always
  there; no dependencies — `depends_on: []`.
- `waits_for_owner` stands while the task waits for the owner's word: one line in double
  quotes. The queue does not take such a task; the task stays in its column. Whoever
  writes the answer down takes the key away.
- `priority: raised` stands only if the owner has raised the task: raised tasks are
  taken first.
- `models` stands only if the owner has named a model for this task. A role is its key
  from `taskodel.ini` (`reviewer`), not its title. An agent does not add the key, change
  it or take it away, and does not propose another model itself.
- `epic` stands only if the owner has made the task a part of an epic: tasks of one epic
  are tested as a whole and pushed once, after the last of them. An agent does not add
  the key or take it away.

The header holds data only: the daemon reads it and nothing else. Why the task depends
on another, the owner's words about its priority and its model, the details of what it
waits for are written in the text of the task under the title. There are five keys and
no other in a header. A typo in a key or a value of another form stops the task: nobody
takes it, and `bin/taskodel status` names the file and the line. A raw task (a file
without a number) needs no header.

**How the queue chooses a task.** The daemon chooses, not the agent: the agent gets the
path of one task and takes no other. A role that stands later on the board is taken
first. Within a role a raw task goes first (a file without a number that the owner put
straight into the column it belongs to), then the raised ones, then the rest by number.
A task whose dependencies have not all reached the column they must is passed over; it
does not stop the queue.

**Who works at the same time.** The planner has a lane of its own (`lane` in
`taskodel.ini`): it plans the next task while the implementer or the reviewer works on
another. The implementer and the reviewer are in the common lane and take turns. So the
planner does not touch the project's code: it writes only the file of its task and the
tests of the plan.

**Tests written in advance.** A test of a plan that must fail for now is marked as
waiting; how exactly, the project writes here, in its own rules. A test of a plan does
not break somebody else's run: while the planner writes, the implementer or the
reviewer runs the whole suite. The code that is not there yet is imported inside the
test, not at the top of the file: a failed import brings down the collection of the
whole suite, and the «waiting» mark does not help. The tests of a plan go into new
files where they can: so they are not mixed up with the changes of another task.

**Commits.** Only the reviewer commits and pushes, when it closes a task; the other
roles leave their work in the working tree. The reviewer commits only the files of its
task and names them by their paths: `git add <paths>`, then `git commit`. Never
`git add -A`, `git add .` or `git commit -a`, and never clean the whole tree
(`git checkout .`, `git stash` without paths, `git clean`): the shared working tree
holds the work of other tasks, and the planner is writing the next one meanwhile.

**The test gate** — if the reviewer has `gate` in `taskodel.ini`. Then the daemon runs
the whole suite, once for a task: the implementer runs only the tests of its stage, the
reviewer only those its own changes touch. The reviewer moves the task to `5-done/` and
does not commit: the commit and the push come after the daemon's words «The test gate
is green». The gate is red — the reviewer fixes it in the same session; a test of
another task fails — it does not fix it and writes which one. Red after two fixes — the
reviewer writes into the task what fails and what it tried, and sends it back to
`3-code/`. The gate has sent the task back for the third time, and nothing moves — the
key `waits_for_owner` in the header.

**A task of an epic** (`epic` in its header) is not pushed while the epic has other tasks
to do: the daemon runs the reviewer's `epic_gate` (the tests the task touched) or no gate
at all, and says «do not push». The reviewer commits the task and leaves the commit
unpushed. The epic's last task passes the whole gate, and the reviewer's push after it
takes the commits of all the epic's tasks; what that gate finds in any task of the epic
is the reviewer's to fix.

**The owner's words and the agent's decisions.** The owner's words are written down
word for word, with the date. Everything the agent has added goes into a section of its
own, «The agent's decision»: the owner may cancel each of them.

**Questions to the owner.** All the questions of a task go in one message, as a
numbered list with options and a recommendation (the form is in «1. Specifier»).

## 1. Specifier

The daemon does not run this role: a person writes the spec (or an agent at a person's
word). The spec answers the question «what should come out and how to check it», not
«how to arrange it in the code».

**How the specifier asks the owner.** First it finds out everything it can find out
itself, then it sends all the decisions of the task in one message, as a numbered list.
An item is a few lines:

```
3. <What to decide, in one phrase.>
   Options: a) …; b) …; c) ….
   I recommend: b — <why, in one phrase>.
```

- The owner answers with a number and what they disagree with: «3 — c», «5 — not so: …».
  An item they did not object to is agreement with the recommendation.
- The list holds every business decision and every question of architecture: the data
  model (a table, a column, a file, a setting key, what becomes of the old data) and the
  dependencies (a library, a model, a program, an outside service). Only the layout of
  the code stays out — modules, functions, stages: that is the planner's.
- An item about data or a dependency begins with the word «Data:» or «Dependency:», so
  that a silent agreement with it is seen.
- The owner's answer has raised new questions — a new list, with them only. The numbers
  go on from the earlier ones (8 comes after 7), so that a number is one in the task.
- While there is no answer, the list lies in the task as the section «Questions to the
  owner», and the header holds `waits_for_owner: "the answers to questions <numbers>"`.
  An item with its answer moves to the section «The owner's answers»: the answer word
  for word, or «the recommendation is accepted without objections» — with the owner's
  words from their message and the date.

## 2. Planner

Takes a task with a finished spec and adds the section «Technical plan»: signatures,
tests in advance, stages, the check. There is no implementation in a plan. It does not
touch the project's code and does not commit: it works at the same time as the
implementer or the reviewer. When it has finished, it moves the task to `3-code/`.

## 3. Implementer

Works only by the section «Technical plan». Takes the tests of a stage, implements the
contract until they are green, takes off the «waiting» mark and runs the whole suite.
Does not design and does not change a test to make it pass: a test looks wrong — it
writes a question to the plan and sends the task back to the planner. All the stages
are done and the suite is green — it moves the task to `4-review/`. It does not commit:
the reviewer does.

## 4. Reviewer

Reads the whole task and its changes the way the owner will read them; fixes what it
finds itself, runs the tests its changes touch and the whole suite, writes the section
«Review» into the task, moves it to `5-done/`. Then it commits the files of the task —
the code, the tests, the task file in its old place and in its new one — and pushes
(see «Commits»).
