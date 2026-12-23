#!/usr/bin/env bash
# Push the kit and its sibling paths to every client UVM and install it. Run on the controller.
#
#   ./deploy.sh          base install on all hosts (setup.sh)
#   ./deploy.sh --rdma   also the optional cuObject S3-over-RDMA runtime (setup-rdma.sh)
#
# Each host receives:
#   $REMOTE_DIR            the kvbench/ kit (default /opt/kvbench)
#   $(dirname $REMOTE_DIR)/bin/aeiou
#   $(dirname $REMOTE_DIR)/scripts/build_aeiou.sh
#   $(dirname $REMOTE_DIR)/third_party/aeiou-pr/
set -euo pipefail
cd "$(dirname "$0")"
source ./lib.sh
RDMA=0; [[ "${1:-}" == "--rdma" ]] && RDMA=1
REPO_ROOT=$(cd .. && pwd)
STAGE=/tmp/kvbench-deploy
for h in "${HOSTS[@]}"; do
  echo "== $h"
  ssh "$SSH_USER@$h" "rm -rf $STAGE && mkdir -p $STAGE/kvbench $STAGE/bin $STAGE/scripts $STAGE/third_party"
  rsync -a --exclude venv --exclude runs --exclude sched --exclude logs --exclude curves --exclude traces \
    ./ "$SSH_USER@$h:$STAGE/kvbench/"
  rsync -a "$REPO_ROOT/scripts/" "$SSH_USER@$h:$STAGE/scripts/"
  rsync -a "$REPO_ROOT/third_party/" "$SSH_USER@$h:$STAGE/third_party/"
  if [[ -e "$REPO_ROOT/bin/aeiou" ]]; then
    # Dereference a local symlink so the remote host gets a real binary.
    rsync -aL "$REPO_ROOT/bin/aeiou" "$SSH_USER@$h:$STAGE/bin/aeiou"
  fi
  ssh "$SSH_USER@$h" "sudo $STAGE/kvbench/setup.sh $REMOTE_DIR" > "deploy_$h.log" 2>&1 &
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
