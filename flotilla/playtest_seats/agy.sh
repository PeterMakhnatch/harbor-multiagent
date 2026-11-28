#!/bin/bash
set -euo pipefail
if [[ $# -ne 3 ]]; then
  echo "usage: agy.sh WORKDIR PROMPT MODEL" >&2
  exit 2
fi
if [[ -z ${PLAYTEST_SANDBOX:-} ]]; then
  echo "agy.sh: run it with playtest.py --sandbox-profile; it skips Antigravity's permission checks" >&2
  exit 2
fi
workdir=$1
prompt=$2
model=$3
root=$(dirname "$workdir")
binary=${AGY_BIN:-$(command -v agy || echo "$HOME/.local/bin/agy")}
scripts=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
mkdir -p "$root/home/Library" "$root/tmp" "$root/zdot"
# macOS finds the login keychain under $HOME; the link lets agy read its sign-in in place, never copied.
ln -s "$HOME/Library/Keychains" "$root/home/Library/Keychains"
cd "$workdir"
# Consumer sign-in only, read in place from the login keychain: no key, ADC file or cloud project reaches the CLI.
unset GEMINI_API_KEY GOOGLE_API_KEY GOOGLE_APPLICATION_CREDENTIALS GOOGLE_CLOUD_PROJECT AGY_ADC_AUTH AGY_ACCOUNT
# PATH comes from playtest.py: the seat's own bin (python3) first. zsh writes here-documents to TMPPREFIX.
# HOME inside the seat root gives the CLI an empty app folder: no host settings, rules, memory, plugins or MCP.
export HOME="$root/home" TMPDIR="$root/tmp" TMPPREFIX="$root/tmp/zsh" ZDOTDIR="$root/zdot" SHELL=/bin/bash
exec "$binary" --model "$model" --dangerously-skip-permissions --disable-slash-commands \
  --settings "$scripts/agy-settings.json" --log-file "$root/agy.log" --output-format stream-json \
  --print "$(< "$prompt")"
