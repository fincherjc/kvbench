# Shared controller helpers (sourced by run.sh, sweep.sh, sessions.sh).
# shellcheck shell=bash
#
# Set LOCAL=1 to run every "host" on this machine (harness self-test); REMOTE_DIR is then this folder.

KV_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck source=/dev/null
CLUSTER_ENV=${CLUSTER_ENV:-$KV_DIR/cluster.env}
source "$CLUSTER_ENV"
if [[ "${LOCAL:-0}" == "1" ]]; then REMOTE_DIR=$KV_DIR; fi
PY=${PY:-python3}

on_host() {  # on_host HOST CMD...  (runs CMD in REMOTE_DIR with cluster.env loaded)
  local h=$1; shift
  if [[ "${LOCAL:-0}" == "1" ]]; then
    (cd "$REMOTE_DIR" && source "$CLUSTER_ENV" && bash -c "$*")
  else
    # shellcheck disable=SC2029
    ssh "$SSH_USER@$h" "cd $REMOTE_DIR && source ./cluster.env && $*"
  fi
}

copy_to() {  # copy_to HOST LOCAL_FILE REMOTE_NAME
  if [[ "${LOCAL:-0}" == "1" ]]; then
    [[ "$(realpath "$2")" == "$(realpath -m "$REMOTE_DIR/$3")" ]] || cp "$2" "$REMOTE_DIR/$3"
  else
    scp -q "$2" "$SSH_USER@$1:$REMOTE_DIR/$3"
  fi
}

copy_from() {  # copy_from HOST REMOTE_DIR_REL LOCAL_DIR
  mkdir -p "$3"
  if [[ "${LOCAL:-0}" == "1" ]]; then
    cp -r "$REMOTE_DIR/$2"/. "$3"/ 2>/dev/null || true
  else
    scp -q -r "$SSH_USER@$1:$REMOTE_DIR/$2/." "$3"/ 2>/dev/null || echo "WARN: no files from $1:$2" >&2
  fi
}

check_sched() {  # schedule node count must equal host count
  local n
  n=$(find "$1" -maxdepth 1 -name 'node*.jsonl' | wc -l)
  if [[ "$n" -ne "${#HOSTS[@]}" ]]; then
    echo "ERROR: schedule $1 has $n nodes but HOSTS has ${#HOSTS[@]}" >&2
    exit 1
  fi
}

# Targets: SHARED_TARGET / LOCAL_TARGET (cluster.env or the environment) name files in targets/.
target_env() {
  local e=""
  [[ -n "${SHARED_TARGET:-}" ]] && e+="SHARED_TARGET=$(printf '%q' "$SHARED_TARGET") "
  [[ -n "${LOCAL_TARGET:-}" ]] && e+="LOCAL_TARGET=$(printf '%q' "$LOCAL_TARGET") "
  local v
  for v in S3_MODE AEIOU_CUOBJ_LIB AEIOU_HIPOBJ_LIB AEIOU_HIPOBJ_NIC AEIOU_HIPOBJ_GPU \
           AEIOU_IBVERBS_LIB AEIOU_RDMA_VERBS_DEVICE AEIOU_RDMA_VERBS_TOKEN_FORMAT \
           AEIOU_RDMA_VERBS_TOKEN_TEMPLATE AEIOU_RDMA_VERBS_REPLY_PREFIX; do
    [[ -n "${!v:-}" ]] && e+="$v=$(printf '%q' "${!v}") "
  done
  printf '%s' "$e"
}

all_hosts() {
  local out=$1 cmd=$2 i=0 h
  mkdir -p "$out"
  for h in "${HOSTS[@]}"; do
    on_host "$h" "i=$i; $cmd" > "$out/console_node$i.log" 2>&1 &
    i=$((i + 1))
  done
  wait
}

# run_all SCHED OUTDIR [runner.py host args...] [fleet args: --ranks R --fleet-ast FILE --coordinator H:P --no-clean]
# Copies node i's schedule to host i; each host compiles its slice into an aeiou plan (plan.py)
# and runs it with aeiou (runner.py host). Results are collected into OUTDIR/node<i>/.
#
# Several clients (HOSTS > 1): the clients run as ranks of one aeiou run of a fleet abstract
# (plan.py fleet) through aeiou's coordinator, which releases every rank at one start gate, and
# only rank 0 prepares the namespace roots. Before the clients start, the shared tier is emptied
# once from host 0 (never for --read-only, which reads what prepopulate wrote) and each client's
# own local tier is emptied on that client. The results directory (KVBENCH_RESULTS, default
# /dev/shm/kvbench-results) must be on a filesystem every client shares, apart from the data.
host_args_have() { local x=$1; shift; for a in "$@"; do [[ "$a" == "$x" ]] && return 0; done; return 1; }

run_all() {
  local sched=$1 out=$2; shift 2
  check_sched "$sched"
  local i=0 h n=${#HOSTS[@]}
  mkdir -p "$out"
  realpath "$sched" > "$out/sched_dir"
  for h in "${HOSTS[@]}"; do
    copy_to "$h" "$sched/node$i.jsonl" "sched_node$i.jsonl"
    copy_to "$h" "$sched/summary.json" "sched_summary.json"
    i=$((i + 1))
  done
  local fleet="" clean_shared=1
  host_args_have --read-only "$@" && clean_shared=0
  if (( n > 1 )); then
    i=0
    for h in "${HOSTS[@]}"; do
      on_host "$h" "rm -rf logs/fleet && mkdir -p logs/fleet"
      for ((j = 0; j < n; j++)); do
        on_host "$h" "mkdir -p logs/fleetsched$j && cp sched_node$j.jsonl logs/fleetsched$j/node$j.jsonl && cp sched_summary.json logs/fleetsched$j/summary.json"
      done
    done
    # every host builds the same per-client plans and the same fleet abstract
    local plan_args="" a prev=""
    for a in "$@"; do
      case "$prev" in --run-id|--speedup|--read-lanes|--shards-per-block|--max-events|--duration|--prefill|--write-style|--tier|--store-lanes|--dir-sharding) plan_args+=" $prev $(printf '%q' "$a")";; esac
      [[ "$a" == --read-only || "$a" == --no-puts ]] && plan_args+=" --read-only"
      prev=$a
    done
    local mode=compile
    case " $* " in *" --mode cleanup "*) mode=cleanup;; *" --mode prepopulate "*) mode=prepopulate;; esac
    for h in "${HOSTS[@]}"; do
      on_host "$h" "proto=posix; [[ \$($(target_env) $PY -c 'import os,targets; n=os.environ.get(\"SHARED_TARGET\"); print(targets.load(n)[\"BACKEND\"] if n else \"fs\")') == fs ]] || proto=s3;
        for ((j = 0; j < $n; j++)); do $PY plan.py $mode --schedule logs/fleetsched\$j --node \$j --out logs/fleet/p\$j --protocol \$proto $plan_args > /dev/null; done;
        $PY plan.py fleet --out logs/fleet/fleet \$(for ((j = 0; j < $n; j++)); do printf 'logs/fleet/p%s ' \$j; done) > /dev/null"
    done
    local port=${KVBENCH_COORD_PORT:-$((20000 + RANDOM % 20000))}
    local coord=${KVBENCH_COORDINATOR:-${HOSTS[0]}:$port}
    [[ "${LOCAL:-0}" == "1" ]] && coord=127.0.0.1:$port
    fleet="--ranks $n --fleet-ast logs/fleet/fleet.ast.json --coordinator $coord"
    # read-only: keep what prepopulate wrote (rank 0 would otherwise empty the shared tier)
    (( clean_shared )) || fleet+=" --no-clean"
    # each client's own local tier: only rank 0's roots are prepared by aeiou
    if [[ "$mode" != cleanup ]]; then
      for h in "${HOSTS[@]}"; do
        on_host "$h" "$(target_env) $PY runner.py clean --tier local" > /dev/null 2>&1 || true
      done
    fi
  fi
  i=0
  for h in "${HOSTS[@]}"; do
    local rankargs=""
    [[ -n "$fleet" ]] && rankargs="$fleet --rank $i"
    on_host "$h" "rm -rf logs/node$i && mkdir -p logs/sched$i && cp sched_node$i.jsonl logs/sched$i/node$i.jsonl && \
      cp sched_summary.json logs/sched$i/summary.json && \
      $(target_env) $PY runner.py host --schedule logs/sched$i --node $i --out logs/node$i $(printf '%q ' "$@") $rankargs" \
      > "$out/console_node$i.log" 2>&1 &
    i=$((i + 1))
  done
  wait
  i=0
  for h in "${HOSTS[@]}"; do
    mkdir -p "$out/node$i"
    copy_from "$h" "logs/node$i" "$out/node$i"
    i=$((i + 1))
  done
  cp "$sched/summary.json" "$out/schedule_summary.json" 2>/dev/null || true
  grep -h "done:\|ceiling\|rror" "$out"/console_node*.log || true
}

# tiers_of SCHED  -> "shared", "local" or "local shared"
tiers_of() {
  local t
  t=$($PY -c "import json;print(json.loads(open('$1/node0.jsonl').readline())['meta'].get('tiers','shared'))")
  [[ "$t" == "both" ]] && echo "local shared" || echo "$t"
}
