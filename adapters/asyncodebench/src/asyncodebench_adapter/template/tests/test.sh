#!/bin/bash
# Merge only each seat's writable paths into the pristine checkout, then run the evaluator.
set -uo pipefail
mkdir -p /logs/verifier
cd /workspace/repo
conflicts=0
base=$(mktemp)
integrate() {{
  local seat=$1 path
  shift
  for path in "$@"; do
    [ -f "/seats/$seat/$path" ] && [ ! -L "/seats/$seat/$path" ] || continue
    git -c core.hooksPath=/dev/null show "HEAD:$path" > "$base" 2>/dev/null || true
    mkdir -p "$(dirname "$path")"
    [ -e "$path" ] || : > "$path"
    git -c core.hooksPath=/dev/null merge-file -q "$path" "$base" "/seats/$seat/$path" || conflicts=$((conflicts + 1))
  done
}}
{merges}
{build}
{evaluator} --junitxml=/logs/verifier/junit.xml > /logs/verifier/evaluator.log 2>&1
status=$?
reward=$((status == 0 && conflicts == 0))
printf '{{"reward": %d, "evaluator_exit_code": %d, "merge_conflicts": %d}}\n' "$reward" "$status" "$conflicts" > /logs/verifier/reward.json
cp "$(dirname "$0")/details.json" /logs/verifier/details.json
