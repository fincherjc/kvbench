#!/usr/bin/env bash
# Concurrent-sessions ladder: one schedule per arrival rate, each replayed at real time (speedup 1),
# scored, then summarized against live sessions. Run on the controller.
#
#   ./sessions.sh PREFIX
#
# Env (targets from SHARED_TARGET / LOCAL_TARGET)
#   BUILD="..."         schedule.py build args except --arrival-rate/--out (trace, model, gpu, hosts,
#                       nodes, tiers, capacities, preset...). --nodes must equal the host count.
#   RATES="0.1 0.2 0.3" session arrival rates (sessions/s), low to high
#   STORAGE_NODES=1     storage nodes behind the shared tier
#   STORAGE_CACHE_GIB=  storage-side cache size
#   STOP_ON_FAIL=1  CLEANUP=1
#   ANALYZE="..."       extra analyze.py args;  EXTRA="..." extra replay.py args
set -euo pipefail
cd "$(dirname "$0")"
source ./lib.sh
PREFIX=${1:?run name prefix}
: "${BUILD:?set BUILD to the schedule.py build args}"
RATES=${RATES:-"0.1 0.2 0.3"}; STORAGE_NODES=${STORAGE_NODES:-1}; STOP_ON_FAIL=${STOP_ON_FAIL:-1}; CLEANUP=${CLEANUP:-1}
# shellcheck disable=SC2206
BUILD_ARR=($BUILD); EXTRA_ARR=(${EXTRA:-}); ANALYZE_ARR=(${ANALYZE:-})
LOG=runs/$PREFIX-sessions.log
mkdir -p runs sched
say() { echo "[$(date +%H:%M:%S)] $*" | tee -a "$LOG"; }
analyze_args=("${ANALYZE_ARR[@]}")
[[ -n "${STORAGE_CACHE_GIB:-}" ]] && analyze_args+=(--storage-cache-gib "$STORAGE_CACHE_GIB")

dirs=()
for R in $RATES; do
  NAME=$PREFIX-r$R
  say "schedule $NAME (arrival rate $R/s)"
  $PY schedule.py build "${BUILD_ARR[@]}" --arrival-rate "$R" --out "sched/$NAME" > "sched/$NAME.log"
  $PY -c "import json;s=json.load(open('sched/$NAME/summary.json'));c=s['concurrency'];g=s['gpu_feasibility'];\
print(f\"  {c['mean_live_sessions']} live sessions (peak {c['peak_live_sessions']}), {c['resumes_per_s']} resumes/s, \
GPU prefill peak {g['peak_minute_util']:.0%}\")" | tee -a "$LOG"
  grep -h WARNING "sched/$NAME.log" | tee -a "$LOG" || true
  say "run $NAME"
  replay_all "sched/$NAME" "runs/$NAME" --speedup 1 --run-id "$NAME" "${EXTRA_ARR[@]}" | tee -a "$LOG"
  $PY analyze.py run --logs "runs/$NAME" "${analyze_args[@]}" | tail -1 | tee -a "$LOG"
  dirs+=("runs/$NAME")
  verdict=$($PY -c "import json;print(json.load(open('runs/$NAME/result.json'))['verdict'])")
  if [[ "$CLEANUP" == "1" ]]; then
    for T in $(tiers_of "sched/$NAME"); do
      replay_all "sched/$NAME" "runs/$NAME-cleanup-$T" --mode cleanup --tier "$T" --run-id "$NAME" > /dev/null
    done
  fi
  if [[ "$verdict" == "INVALID" ]]; then say "STOP: $NAME is client-bound; fix the load generators first"; break; fi
  if [[ "$verdict" == "FAIL" && "$STOP_ON_FAIL" == "1" ]]; then say "STOP: $NAME failed"; break; fi
done

$PY analyze.py sweep --runs "${dirs[@]}" "${analyze_args[@]}" --storage-nodes "$STORAGE_NODES" \
  --name "$PREFIX" | tee -a "$LOG"
say "done: runs/$PREFIX-sweep.md"
