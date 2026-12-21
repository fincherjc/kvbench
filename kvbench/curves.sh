#!/usr/bin/env bash
# Storage curves for one target on all clients: read throughput and latency vs in-flight, a
# resume probe and lookup latency at each step, optionally under background writes.
#
#   ./curves.sh TARGET NAME
#
# Env
#   MODEL=mixtral-8x22b TP=8 CHUNK=256 LAYER_GROUPS=1   object size = this model's KV chunks
#   GPU=H100            prefill curve for the resume margin (optional)
#   SET_GIB=256         read set per host; total > storage cache for flash-bound numbers
#   INFLIGHT="8,16,32,64,128,256"   GETs in flight per host, one step each
#   STEP_S=30 PROCS=4
#   BG="0"              background write GB/s per host, one full curve per value (e.g. "0 2")
#   STORAGE_CACHE_GIB=  to label cache-resident vs flash-bound
#   SCHED=              schedule folder: predict the sessions this target supports
#   CLEANUP=1
set -euo pipefail
cd "$(dirname "$0")"
source ./lib.sh
TARGET=${1:?target name (targets/*.env)}; NAME=${2:?name}
MODEL=${MODEL:-mixtral-8x22b}; TP=${TP:-8}; CHUNK=${CHUNK:-256}; LAYER_GROUPS=${LAYER_GROUPS:-1}
SET_GIB=${SET_GIB:-256}; INFLIGHT=${INFLIGHT:-8,16,32,64,128,256}; STEP_S=${STEP_S:-30}; PROCS=${PROCS:-4}
BG=${BG:-0}; CLEANUP=${CLEANUP:-1}
common="--target $TARGET --run-id $NAME --model $MODEL --tp $TP --chunk-tokens $CHUNK --layer-groups $LAYER_GROUPS \
--set-gib $SET_GIB --procs $PROCS"
mkdir -p curves
echo "prepare: $SET_GIB GiB per host on $TARGET"
all_hosts "curves/$NAME-prepare" "$PY curve.py $common --host \$i --mode prepare --out logs/curve-$NAME"
cat curves/"$NAME"-prepare/console_node*.log | grep -v '^$' | tail -n "${#HOSTS[@]}"
an=()
[[ -n "${STORAGE_CACHE_GIB:-}" ]] && an+=(--storage-cache-gib "$STORAGE_CACHE_GIB")
[[ -n "${GPU:-}" ]] && an+=(--gpu "$GPU")
[[ -n "${SCHED:-}" ]] && an+=(--sched "$SCHED")
for W in $BG; do
  OUT=curves/$NAME-bg$W
  start=$(( $(date +%s) + ${LEAD_S:-15} ))
  echo "steps: in-flight $INFLIGHT, background writes $W GB/s per host -> $OUT"
  all_hosts "$OUT" "rm -rf logs/curve-$NAME-bg$W; ulimit -n 1048576 2>/dev/null; ulimit -l unlimited 2>/dev/null; \
    $PY curve.py $common --host \$i --inflight $INFLIGHT --step-s $STEP_S --bg-write-gbps $W --start-at $start \
    --out logs/curve-$NAME-bg$W"
  i=0
  for h in "${HOSTS[@]}"; do copy_from "$h" "logs/curve-$NAME-bg$W" "$OUT"; i=$((i + 1)); done
  $PY analyze.py curve --logs "$OUT" "${an[@]}" | head -8
done
if [[ "$CLEANUP" == "1" ]]; then
  all_hosts "curves/$NAME-cleanup" "$PY curve.py $common --host \$i --mode cleanup --out logs/curve-$NAME"
fi
echo "done: curves/$NAME-bg*/curve.md"
