#!/usr/bin/env bash
# One coordinated replay on all client UVMs. Run on the controller.
#
#   ./run.sh SCHED NAME SPEEDUP [runner.py host args...]
#
#   SCHED    schedule folder from schedule.py (node0.jsonl ... one per host)
#   NAME     results go to runs/NAME (also the default object key prefix / --run-id)
#   SPEEDUP  trace time compression (session-mode schedules: 1)
#   Targets come from SHARED_TARGET / LOCAL_TARGET (cluster.env), e.g.
#     SHARED_TARGET=shared-fs ./run.sh sched/s040 fs-040 1
#
# Examples
#   ./run.sh sched/s040 s3r-040 1                                   # read/write, fresh keys
#   ./run.sh sched/s040 pre 1 --mode prepopulate --tier shared --run-id ro040
#   ./run.sh sched/s040 ceil 1 --mode ceiling --tier shared --run-id ro040 --duration 30
#   ./run.sh sched/s040 ro-040 1 --read-only --run-id ro040
#   ./run.sh sched/s040 clean 1 --mode cleanup --tier shared --run-id ro040
set -euo pipefail
cd "$(dirname "$0")"
source ./lib.sh
SCHED=$1; NAME=$2; SPEED=$3; shift 3
ARGS=("$@")
[[ " ${ARGS[*]} " == *" --run-id "* ]] || ARGS+=(--run-id "$NAME")
run_all "$SCHED" "runs/$NAME" --speedup "$SPEED" "${ARGS[@]}"
echo "logs in runs/$NAME   (score: $PY analyze.py run --logs runs/$NAME)"
