# Taskodel

A task board and a daemon for it. A task is a file in a folder; the folder says whose
turn it is. Once a minute the daemon looks at the board and starts a fresh agent (Claude
Code or Codex) on the next task, in the role that task is waiting for: planner,
implementer, reviewer or any other. One agent at a time in a lane: the roles of one lane
wait for each other, while a role in a lane of its own (a planner who writes only into
its task, say) works beside them. A role may have a test gate: once its agent has moved
the task on, the daemon runs the project's tests, once, and the same agent session
finishes the task, fixes what failed, or sends the task back. The roles, their order,
their lanes, their gates, who plays them and where the tasks come from are the project's
settings, not code.

The code was written by agents under the owner's direction: honest vibe code. It tries
to stay plain and readable from the outside: Python's standard library, no
dependencies, short modules.

**Language.** Taskodel speaks English, and English only: the output of its commands,
the daemon's log, the errors of the settings, the short prompt it gives an agent and what
it tells the agent after the test gate. The words of a project stay the project's own, in
whatever language it writes: the titles of its roles and the names of its sections come
from its `taskodel.ini` and go into Taskodel's words as they are, and its rules and its
tasks are its files. Taskodel does not tell an agent which language to answer in: the
rules of the board do. What Taskodel reads from a task is no phrase of any language: the
five keys of the task's header (see «The folders strategy»). The example rules in
`examples/rules.md` are an example: a project writes its own, in its own language.

## Requirements

- macOS or Linux (see «Linux» below for what differs).
- Python 3.9 or newer; on macOS the system `/usr/bin/python3` is enough. No third-party
  libraries; `pytest` is needed only for Taskodel's own tests.
- The Claude Code and/or Codex CLI: whichever plays the project's roles.

## Adding a project

Taskodel lives in its own folder and installs nothing: a project calls it by its path.
One clone serves every project at once; each project has its own daemon, its own logs
and its own account.

1. Clone Taskodel next to your projects, for example into `~/PhpstormProjects/taskodel`.
2. Copy `examples/taskodel.ini` into the project's root and edit it: the project's
   name, roles, presets, folders. Every key is described below and in the example's
   comments.
3. Copy `examples/rules.md` to where `taskodel.ini` expects the rules (the `rules` key)
   and rewrite it for the project. The rules are the project's files, in its own
   repository; what several projects have in common can lie in one file outside them
   (see «Rules shared by several projects» below).
4. `python3 ~/PhpstormProjects/taskodel/bin/taskodel init --project <project folder>`
   checks the settings and asks the strategy to make its structure: the folders
   strategy creates the folders of `[folders]`, each with a `.gitkeep`.
5. Add the logs folder (`logs`) to the project's `.gitignore`. Whether `taskodel.ini`
   itself goes into git is the project's choice; Taskodel works either way.
6. If any role has a Claude preset: from the project's folder, run
   `~/PhpstormProjects/taskodel/bin/taskodel pin` and paste a token from
   `claude setup-token` (the input is hidden). If any role has a Codex preset:
   `~/PhpstormProjects/taskodel/bin/taskodel codex-login` signs in to ChatGPT in the
   board's own profile. With several accounts, each is signed in by its alias:
   `--account=<alias>` (see «Several accounts» below).
7. `~/PhpstormProjects/taskodel/bin/taskodel status` shows what the board sees; `start`
   in place of `status` switches the daemon on. Taskodel is not installed, so its hints
   name a command by its full path too.

A project's commands are its own. A `Makefile`, for example:

```make
TASKODEL ?= $(HOME)/PhpstormProjects/taskodel
BOARD := python3 $(TASKODEL)/bin/taskodel

board:
	@$(BOARD) status

board-start:
	@$(BOARD) start

board-stop:
	@$(BOARD) stop
```

Then `make board-start realizator=codex` switches the daemon on with the `codex` preset
for the `realizator` role: a make variable reaches the environment, and Taskodel reads
it as `--realizator=codex`. The choice survives a restart, since it is written into the
launchd job (or the systemd unit). The next `make board-start` without variables brings the defaults back.

## Commands

`python3 bin/taskodel <command> [--project DIR]`. Without `--project` the project is the
current folder; without a command, it is `run`.

| Command | What it does |
|---|---|
| `status` | what the daemon is busy with, what comes next, which tasks other tasks block (and how far those must come), what waits for the owner, what is not pushed |
| `check` | whether the settings are complete: the rules files are there, and each role the daemon runs has its section in the rules |
| `init` | `check`, and then asks the strategy to make its structure (for folders: the folders, each with a `.gitkeep`); never overwrites what is there |
| `start` | `check`, then switch the daemon on in launchd (on Linux, in systemd): it comes back after a crash and at login |
| `stop` | switch it off until the next `start`; the runs already started finish |
| `run` | the daemon in this terminal, until Ctrl-C; `--once`: one task, wait for its run (the gate's stages too); `--interval N`: seconds between looks at the board (60) |
| `pin` | store the Claude token where `claude_token` says: in the keychain or in a file; `--account=<alias>`: that of the account with this alias |
| `codex-login` | sign in to ChatGPT in the board's Codex profile; `--account=<alias>` as in `pin` |
| `migrate` | show how the board's task files get the properties header in place of their four old lines; `--write` rewrites them (see «Moving a board to the header» below) |

Each role the daemon runs has an option named after its key: `--planner=codex` is the
preset to play the role with this time. A role a person plays has no option. The option
can also be given as an environment variable named after the role.

## `taskodel.ini`

One file in the project's root. It is read as plain INI, with no interpolation and no
end-of-line comments: a comment goes on a line of its own. An unknown section or key is
an error that names it, so a typo never goes unnoticed. The file holds no secrets, only
the name of the place where a secret lives.

### `[board]`

| Key | Meaning | Required |
|---|---|---|
| `project` | the project's name: the launchd label `local.<project>.board-daemon`, the first line of `status`; Latin letters, digits, `.`, `_`, `-` | yes |
| `strategy` | where the tasks come from: `folders`, or the path of the project's own strategy, a `.py` file or a program in any language; from the project's root, `~` is expanded | no, `folders` by default |
| `rules` | the rules files a run reads, in this order, comma-separated; from the project's root, `~` is expanded | yes |
| `logs` | run logs, the daemon's state and its locks; from the project's root, `~` is expanded | yes |
| `branch` | the branch on which `status` counts unpushed commits, and the one an agent is told to push once its role's gate is green | yes |
| `remote` | the remote for the same | yes |

**Rules shared by several projects.** Each board has its own `taskodel.ini` and its own
daemon, but the boards of one owner often live by the same rules. Keep those in one file
and name it in every `taskodel.ini` before the project's own file:

```ini
rules = ~/PhpstormProjects/taskodel/local/rules.md, docs/tasks/README.md
```

An agent is told to read both, in this order, and a role's section may lie in either.
Which file wins where they differ is for the rules to say. The folder `local/` of the
clone is in Taskodel's `.gitignore`, so nothing in it is published with Taskodel; a git
repository of its own inside it keeps the history of the rules. An agent reads the rules
when its run begins: an edit of the shared file reaches every board at once, with no
restart of a daemon.

### `[accounts]`

| Key | Meaning | Required |
|---|---|---|
| `claude_token` | where the Claude token lives: `keychain:<keychain item>` (macOS), `file:<path>` (any system: a file only you can read, its path absolute or with `~`; `pin` writes it) or `env:<VARIABLE>` (for `run`: a daemon that `start` switched on does not have your shell's variables) | if any role has a Claude preset |
| `codex_home` | the board's own Codex profile: a path, absolute or with `~` | if any role has a Codex preset |
| `claude_token.<alias>`, `codex_home.<alias>` | one more account of the runner, written the same way: any number of them. An alias is lowercase Latin letters, digits, `_` and `-` (`work`, `2`) | no; one of the runner's accounts is enough |

A runner that no role uses has no entry in `[accounts]`: `status` says nothing about it
and no sign-in is needed. A token is never written into the file: a value that does not
look like a reference is an error, and the message does not repeat the value.

**Several accounts.** A runner may have any number of accounts, and they are used one
after another in the order of the file:

```ini
claude_token.home = keychain:example-board-claude-token-home
claude_token.work = keychain:example-board-claude-token-work
claude_token.team = file:~/.config/taskodel/team-token
```

A role goes under the first account that can run now. Once that one is spent or not ready
(no token, a run it broke), the same preset, model and effort go under the next one, and
after the last one the role's preset on the other runner plays. As soon as the window of
an earlier account resets, new runs go under it again. No account is above another: only
the order counts, and to change it, move the lines. An alias tells the accounts apart in
`status` and in the commands (`pin --account=work`, `codex-login --account=work`); one
account of each runner may have none, and `claude_token` alone is just a list of one.

Each account has a limit of its own, and `status` shows them all. What a run spends is
seen by the owner of its account, and the rules of that account's organization apply to
it: a company that has switched `auto` permissions off leaves an agent that may do little.

### `[role.<key>]`

Roles go in the order of the file: a role's place is its number. A role key is a
lowercase Latin letter followed by letters, digits and `_`; the board's words
(`backlog`, `done`, `root`) and the command's options (`project`, `interval`, `once`,
`write`, `account`, `help`) are not allowed.

| Key | Meaning | Required |
|---|---|---|
| `title` | the role's name: what the daemon calls the role to the agent; with the role's number it makes the heading of the role's section in the rules, such as «2. Planner»; in the project's language, Taskodel says it as it is written | yes |
| `deps_reached` | where the tasks a task names in `depends_on` must already be for the role to take it: a role key (that role or a later one) or `done`; no key, no dependency check | no |
| `needs_section` | the section without which the role does not take a task: its heading without `## ` (`Technical plan` stands for the section `## Technical plan`) | no |
| `lane` | the role's lane: the roles of one lane run one at a time, the lanes side by side (see «Lanes» below). A lowercase Latin letter followed by letters, digits and `_`; only for a role the daemon plays | no, the common lane `main` |
| `default` | the default preset; present exactly when there are presets | if there are `preset.*` keys |
| `preset.<name>` | a preset: `<runner> <model> <effort>`, where the runner is `claude` or `codex`. A role without presets is played by a person: the daemon never runs it. A preset on the other runner stands by (see «Limits and the standby preset» below) | no |
| `quota_below` | a percentage: when less than this is left of Claude's five-hour window, the role plays on Codex | no, only together with `quota_switch_to` |
| `week_below` | a percentage: when less than this is left of Claude's weekly window, the role plays on Codex | no, only together with `quota_switch_to` |
| `quota_switch_to` | the Codex preset of the same role to switch to; it is also the role's standby preset | no, only together with `quota_below`, `week_below` or both |
| `gate` | the test gate: a shell command, run in the project's root, that the role's work must pass once its agent has moved the task on (see «The test gate» below). Only for a role the daemon plays | no |
| `epic_gate` | the gate of a task whose epic has other tasks to do: a quick command (the tests the task touched, say) in place of `gate`, which the epic's last task passes for them all (see «An epic is tested as a whole» below) | no, only together with `gate` |
| `gate_lane` | a lane for the gate itself, one no role is in: the role's lane goes on with the next task while the tests run (see «A lane for the gate» below). Only for a gate that tests a commit on a copy of its own | no, the gate holds the role's lane |

**Lanes.** Every role the daemon plays is in a lane: the common lane `main`, unless its
`lane` names another. A lane has one run at a time; different lanes run at the same time.
Put a role in a lane of its own only when its runs cannot get in the way of the others':
a planner who writes into its own task and adds tests that are not run yet can plan the
next task while the implementer or the reviewer works on the code, but two roles that
change the code and run the tests belong to one lane. What the roles of different lanes
may touch is written in the project's rules (`examples/rules.md` shows how).

**The standby preset.** A role that has presets on both runners plays on the other runner
while its own one cannot: its subscription is spent, or it is not ready. The standby is
the `quota_switch_to` preset when there is one; otherwise the role's `default`, if it is on
the other runner (as with `--realizator=codex`); otherwise the first preset of the other
runner in the order of the file. No key is needed for it.

### The strategy's section: `[folders]`

It is named after the value of `strategy`. The folders strategy has these keys:

| Key | Meaning |
|---|---|
| `root` | the board's root, from the project's root |
| `backlog` | the folder of postponed tasks, inside `root` |
| `done` | the folder of finished tasks, inside `root`; its subfolders count as finished too |
| `<role key>` | the role's folder, inside `root`; `.` is `root` itself |

No two places share a folder. A folder not named in the section does not exist for
Taskodel: a task in it is invisible to the queue and to dependencies.

## The folders strategy

A task is a file `<number>-<name>.md` in a role's folder. A raw task is a `<name>.md`
without a number that a person put straight into a role's folder: it is taken first,
and whoever moves it on gives it a number. `README.md` and files other than `.md` are
not tasks.

A task file begins with its properties: a header between two `---` lines, the first of
them the very first line of the file. Under the header come the title and the text of
the task:

```
---
depends_on: [7, 9]
waits_for_owner: "what exactly"
priority: raised
models: {reviewer: fable}
epic: fast-tests
---
# 12. What should come out
```

| Key | Value | Meaning |
|---|---|---|
| `depends_on` | task numbers in square brackets, commas between them; `[]` for none | the tasks this one depends on (see `deps_reached`). Always there |
| `waits_for_owner` | one line in double quotes; inside them a quote is `\"` and a backslash `\\` | what the task waits for from the owner. While the key is there, the queue does not take the task; `status` lists such tasks apart. No key: it does not wait |
| `priority` | `raised` or `low` | `raised`: taken before the others of its role. `low`: taken only when no role of the lane has another task to take. No key: an ordinary task |
| `models` | pairs `<role key>: <preset>` in braces, commas between them | the presets that play this task instead of the roles' defaults. A role is called by its key in `taskodel.ini` (`reviewer`), never by its title; a preset by its name there, never by a model, so a new version of the model is one edit there. See «A task's own model» below. No key: the roles' own presets |
| `epic` | a name: Latin lowercase letters, digits, `-` and `_` | the epic the task is a part of: its tasks are tested as a whole and pushed once, after the last of them (see «An epic is tested as a whole» below). No key: a task of no epic |

The header holds data only. Why the task depends on another, the owner's words about
its priority or its model, the details of what it waits for stand in the text of the
task; where exactly is for the project's rules to say. Taskodel reads the header and
nothing else: no phrase in the text of a task reaches the queue.

The header is read strictly: these five keys, each on a line of its own as
`key: value`, and these forms of their values. They are a small part of YAML, read
without a YAML library. An unknown key (a typo: `depend_on`), another form of a value, a
header without `depends_on` or one that is not closed stops the task: nobody takes it,
and `status` names the file, the line and what is wrong («Error in the header, the task
is not taken»). A slip never passes for «no dependencies».

A raw task may have no header: it is taken as it is and has no properties. With a
header it is read like any other task.

A `## <heading>` section, for `needs_section`: the heading is followed by a space or the
end of the line.

A role takes the first task in order that has no slip in its header, does not wait for
the owner, is not skipped (see below), has the section it needs, and whose dependencies
have reached `deps_reached`. The order: raw, raised, then the rest by number. Between
roles, the one standing later on the board goes first.

### Moving a board to the header

Before the header, a task told the same four things by lines under its title, in
Russian: «Зависит от», «Ждёт владельца», «Приоритет», «Модель», the data and the words
about it in one line. `migrate` rewrites the numbered task files of a board: those of
the backlog, of each role's folder, of the finished tasks and their subfolders.

- Without `--write` it only shows, file by file, the lines it would take out (`-`) and
  put in (`+`), and names the files it does not understand. With `--write` it rewrites
  the files.
- The data goes into the header exactly as the queue read it, so the board is read
  after the move as before it. A task without the old lines gets `depends_on: []`.
- The words beside the data stay in the task, where the line stood: the explanation
  after the numbers of «Зависит от» as «О зависимостях: …», the words of «Приоритет» as
  «О приоритете: …», the remarks of «Модель» as «О модели: …». A line that held nothing
  but data goes. The whole of «Ждёт владельца» becomes the value of `waits_for_owner`.
- A file it cannot move without a guess is left as it is and named with the reason: a
  role in «Модель» that the settings do not know, the same line twice, lines stuck
  together in one paragraph. The command then ends with an error.
- A second run changes nothing. A raw task and a file outside the board's folders are
  not touched. A board with a strategy of its own is not moved: its strategy reads its
  tasks.
- Stop the daemon first and let its runs end. The move changes the task files, and a
  changed file is how the daemon learns that a run moved its task on and that a skipped
  task may be tried again.

While a board is being moved, a numbered task file that has no header yet is still read
by its old lines (a role in «Модель» by its title or its key), and `status` lists such
tasks under «Old header». This bridge is temporary: it goes once the boards are moved. A task
file that has its header and still an old line under its title tells its properties
twice: nobody takes it, and `status` names it with the line among the header errors.
What `migrate` says is English; the old lines it looks for and the three beginnings it
writes into a task file are Russian, the language of the boards that had those lines.

## A project's own strategy

Tasks may live somewhere other than folders: in a tracker, on an online board. Then
`[board]` names the project's own strategy, `strategy = <path>`, and a section named
after that same path holds its settings (any keys; Taskodel does not read them). It is
either a program in any language, or a Python file that Taskodel loads.

How an agent reads its task and moves it on is not the strategy's matter: the rules of
the project tell it (a command, a tracker's own tool).

### A program in any language

Any path that does not end in `.py` is a program: an executable file, in sh, for Node,
compiled, whatever the machine runs. Taskodel runs it in the project's root with one of
three words and reads the JSON it prints:

| Command | What it prints or does |
|---|---|
| `<program> tasks` | the whole board: `{"tasks": [{"key": "T-12", "place": "planner"}]}` |
| `<program> move <number> <place>` | puts the task with this number into the place (a role key, `backlog` or `done`); what it prints is not read. The test gate asks for it |
| `<program> prepare` | makes the place where the tasks are kept: `{"made": ["board.json"]}`, or nothing; `init` asks for it |

A program that does not know a word ends with the code `64`; only `tasks` is required.
Another code but `0` is a failure, and the last line of its stderr is what Taskodel
shows. Each key of the section comes to the program as the environment variable
`STRATEGY_<KEY>`, in capitals, and the role keys, in the order of the board and with
spaces between them, as `TASKODEL_ROLES`.

A task has these fields; `key` and `place` are required, and `null` is the same as no
field:

| Field | What it says |
|---|---|
| `key` | the task's key, its own among all |
| `place` | where it lies: a role key, `backlog` or `done` |
| `number` | its number, a whole one. By it the others name it in `depends_on`, the test gate follows it and `move` moves it; give one to every task you can |
| `label`, `name` | what logs and `status` call it: `label` is short (the number, or the key, without it), `name` is for `status` (without it, the label) |
| `column` | what the tracker calls the place, for `status` and the names of the logs; without it, `place` |
| `locator` | what the agent gets as «your task»: a link, say; without it, the key |
| `sections` | the headings of its text, for `needs_section` |
| `fingerprint` | any value that changes with every edit of the task: the time of its last change will do. A move and a change of any other field are noticed without it |
| `depends_on`, `waits_for_owner`, `priority`, `models`, `epic` | as in the header of a task file: `[7, 9]`, `"what exactly"`, `"raised"` or `"low"`, `{"reviewer": "fable"}`, `"fast-tests"` |
| `fault` | what is wrong with the task: nobody takes it, and `status` names it with these words |

The roles take their tasks in the order of the list, the `raised` ones first. List the
finished tasks too: whether a dependency is reached, how much of an epic is done and
where a run has moved its task are looked up there. If they are too many, those of the
last weeks and those the others depend on are enough.

One answer to `tasks` serves a whole look at the board: the daemon asks for it once in
`--interval` seconds, so a tracker gets a request a minute. When the program fails, has
no answer in a minute or makes a slip in it (an unknown field, a wrong value: the message
names the task and the field), the daemon says so in its log, takes no new task and asks
again at its next look; the runs that are going go on, and one that has ended is judged
once the board is read.

`examples/strategy.sh` keeps the tasks in the issues of a GitHub repository, with `curl`
and `jq`; `examples/strategy.js` keeps them in one JSON file, for Node.

### A Python file

The file defines a function `make_strategy`:

```python
def make_strategy(settings, project_dir, roles): ...
```

`settings` is the keys of the strategy's section (a dictionary of strings),
`project_dir` the project's root, `roles` the role keys in board order. It returns an
object with five answers; it need not subclass anything of Taskodel's, only the names
are checked:

| Answer | Call | What it answers |
|---|---|---|
| `tasks` | `tasks(role)` | the role's list of `taskodel.strategy.Task`, in the order the role takes them; those waiting for the owner too |
| `where` | `where(number)` | where the task with this number is: a role key, `backlog`, `done`, or `None` |
| `has_section` | `has_section(task, title)` | whether the task has a section with this heading |
| `fingerprint` | `fingerprint(key)` | a string that changes with every edit of the task and with its move; `None` means there is no task under this key any more. A different fingerprint at the end of a run is how the daemon learns the task moved on |
| `locator` | `locator(task)` | what the agent gets as «your task» (a path, a link, a key) |

`Task` has the fields `key` (the task's key where it lies now: for folders, the file's
path), `label` (the number, or the name of a raw task), `number` (or `None`), `place`
(where it lies: for `status` and for the name of a run's log), `name` (how `status`
calls the task), `owner_wait`, `raised`, `depends_on`, `epic` (the name of the task's epic,
or `None`), `models` (pairs of a role key and
a preset as the task names them; Taskodel checks them), `fault` (what is wrong with the
way the task tells its properties: nobody takes such a task, and `status` names it with
these words) and `old_header` (the task tells them the old way; the bridge of the
folders strategy).

An optional sixth answer, `prepare` (called as `prepare()`), makes the place where the
strategy keeps its tasks and returns a list of what it made; `init` calls it. Without
the method, `init` makes nothing.

An optional seventh, `move` (called as `move(number, place)`), puts the task with this
number into the place (a role key, `backlog` or `done`); the test gate calls it when an
agent has not sent back a task whose gate stays red, or when a session cannot go on.
Without the method the daemon says in its log where the task should go, and a person
moves it.

An optional eighth, `refresh` (called as `refresh()`), looks at the board anew: the daemon
calls it before each of its looks. A strategy that keeps what it has read between the
questions reads it again there, and raises `taskodel.strategy.StrategyError` when it
cannot: the daemon then waits for its next look, as with a program.

When a strategy lacks an answer, `check` and every other command name the missing one.

## How the daemon works

- **The queue.** Every `--interval` seconds, for each lane with no run going, the daemon
  takes the first task of the lane's role nearest to the end of the board and starts a
  new agent on it.
  The agent gets a short assignment: you are <role>, column <place>, read the rules
  files, the common part and your role's section, your task is <locator>, take no
  other. Everything else it learns from the rules.
- **One run per lane.** A run holds its lane's lock (`flock`) in the logs folder until it
  ends, even if the daemon is stopped or restarted: `board.lock` for the common lane,
  `board-<lane>.lock` for another one. A task that a run is busy with is not taken in
  another lane, even after the run has moved it on (or back) and is still finishing: the
  daemon passes over a task with the key or the label of a run that is going. Different
  projects run side by side and independently: no shared queue, no shared state. Runs at
  once most likely share one Claude subscription, so two of them spend its window twice
  as fast.
- **No running in circles.** If a task's fingerprint (`fingerprint`) is the same after
  its run, the task is skipped until somebody changes it. This survives a restart
  (`state.json`).
- **Limits and the standby preset.** A run that ends on its runner's subscription limit
  does not mark its task: Claude's rejected `rate_limit_event`, or Codex's «You've hit
  your usage limit … try again at 2:55 AM». The runner rests until its window resets, plus
  a minute: the time comes from the run's log (Codex writes a local time, read as the
  next such moment; a limit without a time rests the runner for 30 minutes). When a
  runner has several accounts it is the account that rests, and the role goes on under the
  next one: below, «the runner is spent» means that all its accounts are. Meanwhile
  each role plays on its standby preset, and the task that has just run out is taken again
  at once on the other runner. When both runners are spent, the task waits for whichever
  resets first and goes to it. A role whose presets are all on one runner waits for that
  runner's reset. Codex's own session logs (`<codex_home>/sessions`) are read too: when
  the newest session that saw Codex's windows found one used up, Codex rests until it
  resets, before any run. `state.json` keeps each account's reset; `status` shows both
  («Limits»), how much of Codex's windows its last session saw spent, and where a waiting
  task goes.
- **Lost connection.** A run that could not reach its runner's API does not mark its task
  either: Claude's final `result` with `terminal_reason: api_error` and no HTTP status or
  a 5xx one (no network, DNS, a server error), or Codex's failed turn on a dropped stream,
  a DNS error or a 5xx answer. The runner rests for five minutes, the same way as after a
  limit: the task stays in the queue and the role plays on its standby preset meanwhile;
  `status` shows «no connection until …». It rests with all its accounts: the next one
  would not get through either.
- **A run its runner broke.** Whatever else a runner says when it ends a run with an error
  — Codex's failed turn in words no list knows («workspace routing discovery failed»),
  Claude's `result` with `is_error` (a 4xx answer, a bad token) — the task is not to blame
  and is not marked, as long as the run left it as it was. The runner rests five minutes,
  twice as long after each break in a row and an hour at most, so a runner that fails every
  time is tried about once an hour; the role plays on its standby preset meanwhile.
  `status` shows «the run broke, trying again after …» with the runner's words. A break
  before the agent did anything costs nothing and is never held against the task. A task
  whose runs broke three times in a row after their agent had begun to work is skipped
  until somebody changes it: work costs money. An agent that moved its task before the
  runner's error is taken as one that ended well.
- **Background work.** An agent may leave subagents or long commands running and end its
  turn: Claude Code wakes it when they finish, but in `-p` it waits only ten minutes, then
  stops them and ends the run with the task half done. A run waits an hour instead
  (`CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS`; a value in the daemon's own environment wins,
  `0` waits without end). A run that was cut short all the same is told as «cut short»
  in the daemon's log and in `status`, whatever its exit code.
- **A task's own model.** A person may give one task a stronger or a cheaper model with
  `models` in its header (`models: {reviewer: fable}`); add the preset to the role first
  (`preset.fable = claude <model> high`, the default stays). The daemon reads the header
  itself, no agent takes part, and plays exactly that preset: with its subscription spent
  the task waits for it and does not go to the standby preset or through the quota
  switch, while the role's other tasks go on. The key wins over `--<role> <preset>`. An
  unknown role or preset stops the task instead of running it on the default. `status`
  lists such tasks under «Tasks with a model of their own», with what each preset stands
  for or what is wrong with the key.
- **The quota switch.** For a role with `quota_switch_to` and `quota_below`, `week_below`
  or both, while both runners can play, a short request to Claude comes first: if less
  than `quota_below` is left of the five-hour window, or less than `week_below` of the
  weekly one, the role's Codex preset plays. If Claude does not tell what is left, the
  chosen preset plays. If Codex is spent or not ready, Claude plays and is not asked.
  With several Claude accounts the one the run would go under is asked.
- **A run cut short goes on.** A run whose agent did some work and then ended on a limit or
  a lost connection leaves its changes in the working tree. The task's next run, on
  whichever runner, is told so: read what the task says and `git diff` of its files, and go
  on instead of beginning anew. `status` lists such tasks («Will go on with a run cut
  short»); the note goes once the task has a run that ends as usual.
- **A runner that is not available** (no token, no Codex sign-in, no CLI): a role plays
  on its standby preset, or waits while the other runners' tasks go on; `status` gives
  the reason.
- **Accounts.** Claude runs under the project's token; a runner with several accounts goes
  under the first one that can. The session the test gate goes on with stays under the
  account of its run while that one can; then Claude's goes on under another, and Codex's,
  which lies in the profile of its account, does not. Sign-ins that would override the
  token (`ANTHROPIC_API_KEY` and the like) are removed from the run's environment.
  Codex runs in its own `codex_home` profile, and a sign-in with an API key is not
  accepted.
- **Permissions.** Claude runs with `--permission-mode auto`, Codex with
  `--approve-for-me`.
- **A project's instructions are read whole.** Codex reads only 32 KiB of `AGENTS.md`
  by default; a run passes `-c project_doc_max_bytes=1048576`.
- **Claude's output style** is `default`, not an explanatory one: blocks nobody reads
  spend the limit.
- **The machine does not doze off** while a run is going (`caffeinate` on macOS,
  `systemd-inhibit` on Linux). A person may still put it to sleep.
- **Logs.** `<logs>/<time>-<place>-<label>.jsonl` is the output of each run,
  `<logs>/daemon.log` the daemon's log, `<logs>/state.json` the daemon's memory. A run
  with a gate adds `<run>.gate<N>.log` (the gate's output, its exit code beside it in
  `<run>.gate<N>.code`) and the streams of the session it went on with: `<run>.fix<N>.jsonl`,
  `<run>.green.jsonl`, `<run>.back.jsonl`.
- **A manual session takes no lock.** While the daemon is on, do not take its roles'
  tasks by hand: stop the daemon first.

## The test gate

A role with `gate` has its work checked by the project's tests, and the tests run once
for a task, not once per role: the agents run only the tests of their own step while they
work, and the gate runs the whole command once the work is done. Put the gate on the
role that finishes a task, the reviewer say, and let its rules hold back the commit until
the gate has spoken.

1. The role's agent does its work and moves the task on, as its rules say. A task that
   stayed where it was, went back, or went to the backlog has no gate.
2. The daemon runs `gate` in the project's root with its own environment (no agent's
   account), still holding the lane's lock: no other run of the lane meets the tests
   half way (unless the gate has a lane of its own, see below). The gate's output goes to `<run>.gate<N>.log`.
3. Green: the same agent session (Claude's `--resume`, Codex's `exec resume`) is told
   «The test gate is green: … Finish the task by your role's rules: if they have you push
   after a green gate, push `<branch>` now» and finishes the task. The words name the
   action themselves, the push of the board's `branch`: the rules of a board may quote the
   daemon in another language. A board whose rules do not push is not told to. What else
   finishing is, a commit before the push say, the rules say.
4. Red: the same session gets the end of the output and the path of the whole of it, fixes
   what failed, and the gate runs again. A test of another task it leaves alone and says
   so. Two fixes at most. A session that has sent the task back itself (the fault is not
   the task's, and it waits for the owner, say) ends the run: no gate again.
5. Still red: the same session writes down what fails and what it tried, and sends the
   task back to the role before its own in the order of the board (the reviewer's goes to
   the implementer, the implementer's to the planner). If the task still lies beyond the
   role, the daemon moves it there itself (the strategy's `move`); a task the agent has put
   elsewhere (to an earlier role with a question, say) stays where it is. Sending back is one way among others for a
   task to travel back: a task may go back and forth more than once, and the ping-pong
   often improves the code, so the gate sets no limit; it tells the agent how many times
   the task has come back («This is the 2nd time the gate sends this task back»), and the
   project's rules say when that is enough to ask the owner.

**An epic is tested as a whole.** Tasks that make one piece of work name it in their
headers: `epic: fast-tests`. The whole run of the tests after each of them would test, many
times over, work that is still half done. So while other tasks of the epic are not done,
a task of the epic does not pass `gate`:

- it passes the role's `epic_gate`, when the role has one: a quick command of the project,
  the tests the task touched, say. Green: the same session is told «The gate of the epic
  «fast-tests» is green: … The epic has other tasks to do: 12, 14. Finish the task by your
  role's rules, but do not push `<branch>`: the whole epic is tested and pushed once, after
  its last task». Red: it is fixed, and the task is sent back, as with `gate`;
- without `epic_gate` the task has no gate: its run ends with its agent, and the daemon's
  log names the tasks the epic waits for.

The run of the epic's last task passes `gate` itself: one whole run of the tests over the
work of all the epic's tasks, then «The test gate is green: … It tested the whole epic
«fast-tests», this task is its last: the push takes the work of all its tasks. …». Red: what
fails is this run's to fix, whichever task of the epic it comes from. The epic ends when
every task that names it is done: a task in the backlog, or one that waits for the owner,
holds it open; take the key away from a task to let the epic end without it. The agent of
a gated role hears of the epic when its run begins. `status` lists the epics not finished:
how many of their tasks are done and where the others lie. A task of no epic passes `gate`
as ever, and its push takes the unpushed work under it, an epic's too.

**A lane for the gate.** A long run of the tests holds the role's lane, and nobody works on
the code meanwhile. With `gate_lane = gate` the gate has a lane of its own: once the agent
has moved its task on, the role's lane takes the next task, and the tests run beside it.

- **What the gate must be.** The working tree changes under it, so the command tests a
  commit on a clean copy (`git worktree add --detach`, say), never the tree itself. The
  commit it is to test, the last one when the gate begins, is in its environment:
  `gate = make check commit=$TASKODEL_COMMIT`. The same goes for `epic_gate`.
- **Green.** The session that finishes the task goes in the gate's lane, beside another
  agent. It is told so: to push the commit the gate has tested and not those above it, to
  change no file, to leave the index and the local branch alone. A project whose finishing
  needs more than a push keeps the gate in the role's lane.
- **Red.** A fix changes the code, so it goes in the role's lane: the run waits for the
  agent there to end and goes before any new task. The session is told that others have
  worked in the tree since.
- **One at a time.** From a run's first gate to its end its role takes no other task: the
  commit under test stays the last one, and can be amended or taken back. The lane has the
  tasks of its other roles meanwhile, so a gate's lane is of use to a role that shares its
  own with others (a reviewer beside an implementer). `status` says who waits for whose
  gate. Roles of different lanes may name one `gate_lane`: their runs pass it one by one, in
  the order they came. A daemon that starts again goes on with the runs that wait.
- **Dependencies.** A task at the gate is not `done` for the tasks that depend on it: a red
  gate may send it back. They wait until its run has ended.

A session that cannot go on, because its runner is spent or not ready, its id is unknown,
or it ended on a limit, leaves its task to a fresh run of its own role: the daemon puts
the task back into that role's place. A daemon stopped in the middle of a gate goes on
with it when it starts again: the gate writes its exit code to a file. `status` shows
what a run is at («test gate», «fix after the gate», «finishing after the gate»,
«sending back after the gate», «waiting for the test gate») and the tasks the gate has sent back, with how many times.

## Linux

The board, the settings and the commands are the same. What differs:

- **The token.** The keychain is macOS's own. On Linux write
  `claude_token = file:~/.config/taskodel/<project>-claude-token` and run `pin`. The file
  is made for its owner alone (`600`); a token that others may read is not used. The same
  line works on macOS, so one `taskodel.ini` serves both.
- **The daemon.** `start` writes a user unit of systemd,
  `~/.config/systemd/user/local.<project>.board-daemon.service`, and `stop` takes it away;
  a run that is going lives on, as on macOS. A user's units end when the user logs out,
  the runs with them: on a server, `loginctl enable-linger <user>` once keeps them going
  (`start` says so when it is off).
- **Without systemd** (a container, another init) nothing keeps the daemon running for
  you: `run` is the daemon itself, in the foreground, for whatever keeps programs running
  there. In a container it can be the main process, with the token in a variable
  (`claude_token = env:<VARIABLE>`).

## Porting to another language

The settings are not tied to Python: `taskodel.ini` is plain INI, and the meaning of
every key is written here, not only in the code. A daemon in another language reads the
same file, and the same strategy, if it is a program.

## Tests

```
python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest -q
```

The tests touch neither the keychain, nor the real CLIs, nor the home folder.

## License

MIT, see [LICENSE](LICENSE).
