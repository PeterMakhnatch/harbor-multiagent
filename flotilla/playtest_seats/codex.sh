#!/bin/bash
set -euo pipefail
if [[ $# -ne 3 ]]; then
  echo "usage: codex.sh WORKDIR PROMPT MODEL" >&2
  exit 2
fi
if [[ -z ${PLAYTEST_SANDBOX:-} ]]; then
  echo "codex.sh: run it with playtest.py --sandbox-profile; it bypasses Codex's own sandbox" >&2
  exit 2
fi
workdir=$1
prompt=$2
model=$3
effort=()
if [[ -n ${SEAT_EFFORT:-} ]]; then
  case $SEAT_EFFORT in low|medium|high|xhigh|max) ;;
    *) echo "codex.sh: SEAT_EFFORT must be low, medium, high, xhigh or max" >&2; exit 2 ;;
  esac
  effort=(-c "model_reasoning_effort=\"$SEAT_EFFORT\"")
  echo "requested effort $SEAT_EFFORT" >&2
fi
unset SEAT_EFFORT
root=$(dirname "$workdir")
binary=${CODEX_BIN:-$(command -v codex)}
mkdir -p "$root/codex-home" "$root/tmp" "$root/zdot" "$root/home"
install -m 600 "$HOME/.codex/auth.json" "$root/codex-home/auth.json"
cd "$workdir"
# PATH comes from playtest.py: the seat's own bin (python3) first. zsh writes here-documents to TMPPREFIX.
export HOME="$root/home" CODEX_HOME="$root/codex-home" TMPDIR="$root/tmp" TMPPREFIX="$root/tmp/zsh" \
  ZDOTDIR="$root/zdot" SHELL=/bin/bash
command=("$binary" exec --model "$model" --ignore-user-config --ignore-rules --ephemeral \
  --skip-git-repo-check --dangerously-bypass-approvals-and-sandbox --json --color never \
  -c allow_login_shell=false ${effort[@]+"${effort[@]}"} --disable shell_snapshot \
  --disable daemon_auto_start --disable apps --disable plugins --disable remote_plugin \
  --disable browser_use --disable browser_use_external --disable in_app_browser \
  --disable computer_use --disable image_generation --disable multi_agent -)
if [[ ${#effort[@]} -eq 0 ]]; then
  exec "${command[@]}" < "$prompt"
fi
# With an explicit effort, the server's echo of the effort it served goes to the seat log as "served ..." lines.
# Only that field of the websocket trace is kept; the rest of stderr is dropped.
export RUST_LOG=tungstenite::protocol=trace
exec "${command[@]}" < "$prompt" \
  2> >(/usr/bin/grep --line-buffered -o '"reasoning":{"effort":"[a-z]*"' | /usr/bin/sed -l 's/^/served /' >&2)
