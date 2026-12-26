#!/usr/bin/env bash
# Storage curves for one target, driven by aeiou ceiling probes at several in-flight widths.
#   ./curves.sh TARGET NAME
# Env: OBJECT_BYTES=7340032  WIDTHS=8,16,32,64,128  COUNT=256
set -euo pipefail
cd "$(dirname "$0")"
source ./lib.sh
TARGET=${1:?target name}; NAME=${2:?name}
OBJECT_BYTES=${OBJECT_BYTES:-7340032}; WIDTHS=${WIDTHS:-8,16,32,64,128}; COUNT=${COUNT:-256}
mkdir -p "curves/$NAME"
IFS=, read -ra WS <<< "$WIDTHS"
for W in "${WS[@]}"; do
  OUT=curves/$NAME/w$W
  all_hosts "$OUT" "rm -rf logs/curve-$NAME-w$W; $(target_env) $PY runner.py ceiling --out logs/curve-$NAME-w$W \\
    --results-prefix \${KVBENCH_RESULTS:-/dev/shm/kvbench-results}/ceil$W --target '$TARGET' \\
    --object-bytes $OBJECT_BYTES --count $COUNT --width $W"
  i=0
  for h in "${HOSTS[@]}"; do mkdir -p "$OUT/node$i"; copy_from "$h" "logs/curve-$NAME-w$W" "$OUT/node$i"; i=$((i + 1)); done
done
$PY analyze.py curve --logs "curves/$NAME" | head -12
echo "done: curves/$NAME/curve.md"
