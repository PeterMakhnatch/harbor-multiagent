#!/bin/bash
set -euo pipefail
if [[ $# -ne 3 ]]; then
  echo "usage: claude.sh WORKDIR PROMPT MODEL" >&2
  exit 2
fi
if [[ -z ${PLAYTEST_SANDBOX:-} ]]; then
  echo "claude.sh: run it with playtest.py --sandbox-profile; it skips Claude's permission checks" >&2
  exit 2
fi
workdir=$1
prompt=$2
model=$3
effort=()
if [[ -n ${SEAT_EFFORT:-} ]]; then
  case $SEAT_EFFORT in low|medium|high|xhigh|max) ;;
    *) echo "claude.sh: SEAT_EFFORT must be low, medium, high, xhigh or max" >&2; exit 2 ;;
  esac
  effort=(--effort "$SEAT_EFFORT")
  echo "requested effort $SEAT_EFFORT" >&2
fi
unset SEAT_EFFORT
root=$(dirname "$workdir")
binary=${CLAUDE_BIN:-$(command -v claude)}
mkdir -p "$root/tmp" "$root/zdot"
cd "$workdir"
# PATH comes from playtest.py: the seat's own bin (python3) first. zsh writes here-documents to TMPPREFIX.
export TMPDIR="$root/tmp" TMPPREFIX="$root/tmp/zsh" CLAUDE_CODE_TMPDIR="$root/tmp" SHELL=/bin/zsh ZDOTDIR="$root/zdot"
exec "$binary" -p --model "$model" ${effort[@]+"${effort[@]}"} --safe-mode --setting-sources "" --strict-mcp-config \
  --disable-slash-commands --no-session-persistence --dangerously-skip-permissions \
  --output-format stream-json --verbose < "$prompt"
