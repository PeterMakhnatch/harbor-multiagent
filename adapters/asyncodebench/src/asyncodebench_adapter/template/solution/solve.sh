#!/bin/bash
# AsynCodeBench ships no reference solutions: the oracle needs an operator-provided solution/<seat>.patch.
set -euo pipefail
patch="$(dirname "$0")/$SEAT.patch"
[ -f "$patch" ] || [ "$SEAT" != manager ] || exit 0
cd /workspace/repo
git -c core.hooksPath=/dev/null apply "$patch"
