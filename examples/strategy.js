#!/usr/bin/env node
// SPDX-License-Identifier: MIT
// Copyright (c) 2026 alboro <alboro@users.noreply.github.com>
//
// An example of a strategy written for Node: the whole board is one JSON file of the project. In taskodel.ini:
//
//   [board]
//   strategy = board/strategy.js
//
//   [board/strategy.js]
//   file = board/board.json
//
// The file holds what this program answers: {"tasks": [{"key": "T-12", "number": 12, "place": "planner", …}]}.
// Every key of the section comes here as STRATEGY_<KEY>, the role keys as TASKODEL_ROLES; the working
// folder is the project's root.
"use strict";

const fs = require("fs");

const file = process.env.STRATEGY_FILE;
const read = () => JSON.parse(fs.readFileSync(file, "utf8"));
const write = (board) => fs.writeFileSync(file, JSON.stringify(board, null, 2) + "\n");

const words = {
  tasks() {
    return read();
  },
  move(number, place) {
    const board = read();
    const task = board.tasks.find((task) => task.number === Number(number));
    if (!task) throw new Error(`no task ${number}`);
    task.place = place;
    write(board);
  },
  prepare() {
    if (fs.existsSync(file)) return { made: [] };
    write({ tasks: [] });
    return { made: [file] };
  },
};

const [word, ...given] = process.argv.slice(2);
if (!Object.hasOwn(words, word)) process.exit(64); // a word this program does not know: Taskodel does without it
try {
  const answer = words[word](...given);
  if (answer) console.log(JSON.stringify(answer));
} catch (error) {
  console.error(error.message); // the last line of stderr is what Taskodel shows
  process.exit(1);
}
