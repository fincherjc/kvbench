#!/usr/bin/env bash
# Push the kit to every client UVM and install it. Run on the controller.
#
#   ./deploy.sh          base install on all hosts (setup.sh)
#   ./deploy.sh --rdma   also the optional cuObject S3-over-RDMA runtime (setup-rdma.sh)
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

# Optional RDMA runtime (CUDA/cuObject libraries and cuobj.json) on every client.
for h in "${HOSTS[@]}"; do
  ssh "$SSH_USER@$h" "cd $REMOTE_DIR && sudo ./setup-rdma.sh $REMOTE_DIR" > "deploy_rdma_$h.log" 2>&1 &
done
wait
grep -H "setup-rdma complete\|ERROR" deploy_rdma_*.log || true
