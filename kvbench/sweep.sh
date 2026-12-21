#!/usr/bin/env bash
# Trace-speed ladder for ONE schedule (rate mode), scored and summarized. Run on the controller.
# For session-mode load (the recommended axis) use sessions.sh.
#
#   ./sweep.sh SCHED PREFIX
#
# Env (targets from SHARED_TARGET / LOCAL_TARGET)
#   PHASE=rw            rw: every step writes and reads fresh keys (realistic read-after-write)
#                       ro: prepopulate once, every step reads only (--no-puts)
#   MULTIPLES="1 2 4 8" speedups to run, low to high
#   STORAGE_NODES=1     storage nodes behind the shared tier (for GPUs per storage node)
#   STORAGE_CACHE_GIB=  storage-side cache size, to label cache-resident vs flash-bound results
#   CEILING_S=30        GET ceiling probe per tier (0 = skip)
#   CEILING_SET_GIB=2048 rw phase: data written just for the ceiling probe (make it > storage cache)
#   STOP_ON_FAIL=1      stop the ladder after the first FAIL
#   CLEANUP=1           delete each rw step's objects after scoring, and the prepopulated set at the end
#   ANALYZE="..."       extra analyze.py args (e.g. --prefill FILE --resume-budget-ms 500)
#   EXTRA="..."         extra replay.py args for every step
set -euo pipefail
cd "$(dirname "$0")"
source ./lib.sh
SCHED=${1:?schedule folder}; PREFIX=${2:?run name prefix}
PHASE=${PHASE:-rw}; MULTIPLES=${MULTIPLES:-"1 2 4 8"}; STORAGE_NODES=${STORAGE_NODES:-1}
CEILING_S=${CEILING_S:-30}; STOP_ON_FAIL=${STOP_ON_FAIL:-1}; CLEANUP=${CLEANUP:-1}
# shellcheck disable=SC2206
EXTRA_ARR=(${EXTRA:-}); ANALYZE_ARR=(${ANALYZE:-})
TIERS=$(tiers_of "$SCHED")
LOG=runs/$PREFIX-sweep.log
mkdir -p runs
say() { echo "[$(date +%H:%M:%S)] $*" | tee -a "$LOG"; }
analyze_args=("${ANALYZE_ARR[@]}")
[[ -n "${STORAGE_CACHE_GIB:-}" ]] && analyze_args+=(--storage-cache-gib "$STORAGE_CACHE_GIB")

# 1. Prepopulate per tier. ro: the whole read set. rw: only the ceiling probe's set.
RO_ID=$PREFIX-ro
LIMIT=()
if [[ "$PHASE" != "ro" ]]; then
  LIMIT=(--limit-gib "$(awk -v t="${CEILING_SET_GIB:-2048}" -v n="${#HOSTS[@]}" 'BEGIN{print t/n}')")
fi
ceil=()
for T in $TIERS; do
  if [[ "$PHASE" == "ro" || "$CEILING_S" != "0" ]]; then
    say "prepopulate $T $RO_ID ${LIMIT[*]}"
    replay_all "$SCHED" "runs/$PREFIX-prepop-$T" --mode prepopulate --tier "$T" --run-id "$RO_ID" "${LIMIT[@]}" | tee -a "$LOG"
  fi
  # 2. GET ceiling per tier (what the clients can pull flat out).
  if [[ "$CEILING_S" != "0" ]]; then
    say "ceiling $T ${CEILING_S}s"
    replay_all "$SCHED" "runs/$PREFIX-ceiling-$T" --mode ceiling --tier "$T" --run-id "$RO_ID" \
      --duration "$CEILING_S" "${LIMIT[@]}" | tee -a "$LOG"
    ceil+=("$T=runs/$PREFIX-ceiling-$T")
  fi
done
[[ ${#ceil[@]} -gt 0 ]] && analyze_args+=(--ceiling "$(IFS=,; echo "${ceil[*]}")")

# 3. Ladder.
dirs=()
for S in $MULTIPLES; do
  NAME=$PREFIX-$PHASE-${S}x
  if [[ "$PHASE" == "ro" ]]; then step=(--no-puts --run-id "$RO_ID"); else step=(--run-id "$NAME"); fi
  say "run $NAME"
  replay_all "$SCHED" "runs/$NAME" --speedup "$S" "${step[@]}" "${EXTRA_ARR[@]}" | tee -a "$LOG"
  $PY analyze.py run --logs "runs/$NAME" "${analyze_args[@]}" | tail -1 | tee -a "$LOG"
  dirs+=("runs/$NAME")
  verdict=$($PY -c "import json;print(json.load(open('runs/$NAME/result.json'))['verdict'])")
  if [[ "$PHASE" == "rw" && "$CLEANUP" == "1" ]]; then
    for T in $TIERS; do
      replay_all "$SCHED" "runs/$NAME-cleanup-$T" --mode cleanup --tier "$T" --run-id "$NAME" > /dev/null
    done
  fi
  if [[ "$verdict" == "INVALID" ]]; then say "STOP: $NAME is client-bound; fix the load generators first"; break; fi
  if [[ "$verdict" == "FAIL" && "$STOP_ON_FAIL" == "1" ]]; then say "STOP: $NAME failed"; break; fi
done

if [[ "$CLEANUP" == "1" ]]; then
  for T in $TIERS; do
    say "cleanup $T $RO_ID"
    replay_all "$SCHED" "runs/$PREFIX-cleanup-$T" --mode cleanup --tier "$T" --run-id "$RO_ID" "${LIMIT[@]}" > /dev/null
  done
fi

# 4. Sweep summary.
$PY analyze.py sweep --runs "${dirs[@]}" "${analyze_args[@]}" --storage-nodes "$STORAGE_NODES" \
  --name "$PREFIX-$PHASE" | tee -a "$LOG"
say "done: runs/$PREFIX-$PHASE-sweep.md"
