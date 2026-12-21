#!/usr/bin/env bash
# Mount (NFS targets) or check (local targets) a filesystem target on every client, and record
# how it is mounted. Run on the controller.
#
#   ./mount.sh TARGET [umount]
set -euo pipefail
cd "$(dirname "$0")"
source ./lib.sh
TARGET=${1:?target name}; ACTION=${2:-mount}
mkdir -p runs/mounts
all_hosts "runs/mounts/$TARGET" "sudo -E bash ./mount-target.sh $TARGET $ACTION"
for f in runs/mounts/"$TARGET"/console_node*.log; do echo "== $f"; cat "$f"; done
