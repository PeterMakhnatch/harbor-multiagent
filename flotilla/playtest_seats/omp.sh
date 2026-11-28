#!/bin/bash
set -euo pipefail
if [[ $# -ne 3 ]]; then
  echo "usage: omp.sh WORKDIR PROMPT PROVIDER/MODEL" >&2
  exit 2
fi
if [[ -z ${PLAYTEST_SANDBOX:-} ]]; then
  echo "omp.sh: run it with playtest.py --sandbox-profile seat-omp.sb; omp runs its tools without approval" >&2
  exit 2
fi
if [[ -z ${OMP_SEAT_GATEWAY:-} || -z ${OMP_SEAT_GATEWAY_TOKEN:-} ]]; then
  echo "omp.sh: pass OMP_SEAT_GATEWAY and OMP_SEAT_GATEWAY_TOKEN from a running omp_bridge.py" >&2
  exit 2
fi
workdir=$1
prompt=$2
model=$3
provider=${model%%/*}
if [[ $provider == "$model" || -z $provider ]]; then
  echo "omp.sh: model must be PROVIDER/MODEL" >&2
  exit 2
fi
root=$(dirname "$workdir")
host_home=$HOME
binary=${OMP_BIN:-$(command -v omp)}
agent="$root/home/.omp/agent"
mkdir -p "$agent" "$root/tmp" "$root/zdot" "$root/home/.cache" "$root/home/.config" "$root/home/.local/share" \
  "$root/home/.local/state"
umask 077
printf 'providers:\n  %s:\n    transport: pi-native\n    baseUrl: %s\n    apiKey: %s\n' \
  "$provider" "$OMP_SEAT_GATEWAY" "$OMP_SEAT_GATEWAY_TOKEN" > "$agent/models.yml"
cd "$workdir"
# PATH comes from playtest.py: the seat's own bin (python3) first. zsh writes here-documents to TMPPREFIX.
# HOME is the seat's own: omp finds no login, settings, rules, skills, memory or sessions of the host user.
thinking=${OMP_SEAT_THINKING:-high}
unset OMP_SEAT_GATEWAY OMP_SEAT_GATEWAY_TOKEN OMP_BIN OMP_SEAT_THINKING PLAYTEST_SANDBOX
export HOME="$root/home" TMPDIR="$root/tmp" TMPPREFIX="$root/tmp/zsh" ZDOTDIR="$root/zdot" SHELL=/bin/zsh \
  XDG_CONFIG_HOME="$root/home/.config" XDG_CACHE_HOME="$root/home/.cache" XDG_DATA_HOME="$root/home/.local/share" \
  XDG_STATE_HOME="$root/home/.local/state" PI_NATIVES_DIR="$host_home/.omp/natives" \
  PI_STREAM_FIRST_EVENT_TIMEOUT_MS=900000 PI_STREAM_IDLE_TIMEOUT_MS=900000
exec "$binary" -p --mode json --model "$model" --thinking "$thinking" \
  --system-prompt "You are a capable assistant who completes the task in the working folder using the shell." \
  --no-session --no-skills --no-rules --no-context-files --no-extensions --no-lsp --no-title \
  --no-judge --no-spotlight --offline --no-prewalk --approval-mode yolo \
  --no-tools --tools bash,read,write,edit --cwd "$workdir" "$(cat "$prompt")" < /dev/null
