#!/usr/bin/env bash
# Push the kit to every client UVM and install it. Run on the controller.
#
#   ./deploy.sh          base install on all hosts (setup.sh)
#   ./deploy.sh --rdma   also the cuObject S3-over-RDMA client (setup-rdma.sh). Uses the wheel in
#                        wheels/ if present; otherwise builds it on the first host first.
set -euo pipefail
cd "$(dirname "$0")"
source ./lib.sh
RDMA=0; [[ "${1:-}" == "--rdma" ]] && RDMA=1
for h in "${HOSTS[@]}"; do
  echo "== $h"
  rsync -a --exclude venv --exclude runs --exclude sched --exclude logs --exclude curves --exclude traces ./ "$SSH_USER@$h:/tmp/kvbench/"
  ssh "$SSH_USER@$h" "sudo /tmp/kvbench/setup.sh $REMOTE_DIR" > "deploy_$h.log" 2>&1 &
done
wait
grep -H "setup complete\|WARN" deploy_*.log || true
[[ "$RDMA" == "1" ]] || exit 0

if ls wheels/multi_storage_client-*.whl >/dev/null 2>&1; then
  echo "== installing cuObject client with bundled wheel on all hosts"
  for h in "${HOSTS[@]}"; do
    ssh "$SSH_USER@$h" "cd $REMOTE_DIR && sudo ./setup-rdma.sh $REMOTE_DIR" > "deploy_rdma_$h.log" 2>&1 &
  done
  wait
  grep -H "connected to RDMA fabric\|ERROR" deploy_rdma_*.log || true
  exit 0
fi
FIRST=${HOSTS[0]}
echo "== building RDMA wheel on $FIRST"
ssh "$SSH_USER@$FIRST" "cd $REMOTE_DIR && sudo ./setup-rdma.sh $REMOTE_DIR build" | tee "deploy_rdma_$FIRST.log"
rsync -a "$SSH_USER@$FIRST:$REMOTE_DIR/wheels/" ./wheels/
for h in "${HOSTS[@]:1}"; do
  rsync -a ./wheels/ "$SSH_USER@$h:/tmp/kvwheels/"
  ssh "$SSH_USER@$h" "sudo mkdir -p $REMOTE_DIR/wheels && sudo cp /tmp/kvwheels/*.whl $REMOTE_DIR/wheels/ && \
    cd $REMOTE_DIR && sudo ./setup-rdma.sh $REMOTE_DIR" > "deploy_rdma_$h.log" 2>&1 &
done
wait
grep -H "connected to RDMA fabric\|ERROR" deploy_rdma_*.log || true
