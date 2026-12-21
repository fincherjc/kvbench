# Shared controller helpers (sourced by run.sh, sweep.sh, sessions.sh, deploy.sh).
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

# run_all SCHED OUTDIR [runner.py host args...]
# Copies node i's schedule to host i; each host compiles its slice into an aeiou plan (plan.py)
# and runs it with aeiou (runner.py host). Results are collected into OUTDIR/node<i>/.
run_all() {
  local sched=$1 out=$2; shift 2
  check_sched "$sched"
  local i=0 h
  mkdir -p "$out"
  realpath "$sched" > "$out/sched_dir"
  for h in "${HOSTS[@]}"; do
    copy_to "$h" "$sched/node$i.jsonl" "sched_node$i.jsonl"
    copy_to "$h" "$sched/summary.json" "sched_summary.json"
    i=$((i + 1))
  done
  i=0
  for h in "${HOSTS[@]}"; do
    on_host "$h" "rm -rf logs/node$i && mkdir -p logs/sched$i && cp sched_node$i.jsonl logs/sched$i/node$i.jsonl && \
      cp sched_summary.json logs/sched$i/summary.json && \
      $(target_env) $PY runner.py host --schedule logs/sched$i --node $i --out logs/node$i $(printf '%q ' "$@")" \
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
