#!/bin/sh
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 alboro <alboro@users.noreply.github.com>
#
# An example of a strategy written in sh: the tasks are the issues of a GitHub repository. Needs curl and jq.
#
# An issue with the label «board» is a task. The place it lies in is a label called like the role's key
# (planner, realizator, …); no such label — the backlog, a closed issue — done. In taskodel.ini:
#
#   [board]
#   strategy = board/github.sh
#
#   [board/github.sh]
#   repo = owner/name
#   ; A file with one line, «Authorization: Bearer <token>», that only you can read (chmod 600).
#   ; A public repository is read without it; the word move needs it.
#   header = /home/me/.config/taskodel/github-header
#
# Every key of the section comes here as STRATEGY_<KEY>, the role keys as TASKODEL_ROLES.
set -eu

api() { # api <path under the repository> [curl's options]
  path=$1
  shift
  if [ -n "${STRATEGY_HEADER:-}" ]; then
    set -- -H "@$STRATEGY_HEADER" "$@"
  fi
  curl -sS --fail --max-time 20 -H "Accept: application/vnd.github+json" "$@" \
    "https://api.github.com/repos/$STRATEGY_REPO/$path"
}

case "$1" in
  tasks)
    issues='[]'
    page=1
    while :; do
      found=$(api "issues?labels=board&state=all&per_page=100&page=$page")
      issues=$(printf '%s\n%s' "$issues" "$found" | jq -s 'add')
      [ "$(printf '%s' "$found" | jq length)" -eq 100 ] || break
      page=$((page + 1))
    done
    printf '%s' "$issues" | jq --arg roles "$TASKODEL_ROLES" '
      ($roles | split(" ")) as $roles
      | {tasks: [
          sort_by(.number)[] | select(.pull_request == null)
          | [.labels[].name] as $labels
          | (.body // "" | split("\n")) as $lines
          | {
              key: "#\(.number)", number, name: "#\(.number) \(.title)", locator: .html_url,
              place: (if .state == "closed" then "done"
                      else (first($roles[] | select(IN($labels[]))) // "backlog") end),
              sections: [$lines[] | select(startswith("## ")) | .[3:]],
              depends_on: [$lines[] | select(startswith("Depends on:")) | scan("#([0-9]+)")[0] | tonumber],
              waits_for_owner: (if IN("waits for owner"; $labels[]) then "an answer in the issue" else null end),
              priority: (if IN("raised"; $labels[]) then "raised" elif IN("low"; $labels[]) then "low" else null end),
              fingerprint: .updated_at
            }
        ]}'
    ;;
  move) # move <number> <place>
    change=$(api "issues/$2" | jq --arg roles "$TASKODEL_ROLES" --arg place "$3" '{
      state: (if $place == "done" then "closed" else "open" end),
      labels: ([.labels[].name] - ($roles | split(" "))
               + (if IN($place; "backlog", "done") then [] else [$place] end))
    }')
    api "issues/$2" -X PATCH -d "$change" >/dev/null
    ;;
  *) # a word this program does not know: Taskodel does without it
    exit 64
    ;;
esac
