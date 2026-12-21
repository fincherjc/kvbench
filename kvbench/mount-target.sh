#!/usr/bin/env bash
# On one client: mount an NFS target or check a local one (called by mount.sh).
#   sudo ./mount-target.sh TARGET [mount|umount]
set -euo pipefail
cd "$(dirname "$0")"
eval "$(python3 - "$1" <<'PY'
import shlex, sys, targets
c = targets.load(sys.argv[1])
for k in ("BACKEND", "FS_ROOT", "MOUNT_FSTYPE", "MOUNT_SRC", "MOUNT_POINT", "MOUNT_OPTS"):
    print(f"{k}={shlex.quote(c.get(k, ''))}")
PY
)"
ACTION=${2:-mount}
[[ "$BACKEND" == "fs" ]] || { echo "$1 is not a filesystem target"; exit 0; }
MP=${MOUNT_POINT:-$(dirname "$FS_ROOT")}
if [[ "$ACTION" == "umount" ]]; then
  [[ -n "$MOUNT_FSTYPE" ]] && umount "$MP" && echo "unmounted $MP"
  exit 0
fi
if [[ -n "$MOUNT_FSTYPE" ]]; then
  [[ -n "$MOUNT_SRC" ]] || { echo "ERROR: MOUNT_SRC not set for $1 (set NFS_EXPORT in cluster.env)"; exit 1; }
  if [[ "$MOUNT_OPTS" == *proto=rdma* ]]; then modprobe rpcrdma 2>/dev/null || modprobe xprtrdma || true; fi
  mkdir -p "$MP"
  if ! mountpoint -q "$MP"; then
    mount -t "$MOUNT_FSTYPE" -o "$MOUNT_OPTS" "$MOUNT_SRC" "$MP"
  fi
else
  mountpoint -q "$MP" || echo "WARN: $MP is not a mount point (expected a local NVMe filesystem there)"
fi
mkdir -p "$FS_ROOT"
chown "${SUDO_USER:-root}" "$FS_ROOT"
echo "host $(hostname): $1 -> $FS_ROOT"
findmnt -no SOURCE,FSTYPE,OPTIONS --target "$FS_ROOT"
if [[ "$MOUNT_FSTYPE" == nfs* ]]; then
  grep -A1 " $MP " /proc/self/mountstats 2>/dev/null | head -2 || true
  nfsstat -m 2>/dev/null | grep -A2 "$MP" || true
else
  dev=$(findmnt -no SOURCE --target "$FS_ROOT")
  lsblk -no NAME,MODEL,SIZE,ROTA "$dev" 2>/dev/null || true
fi
df -h "$FS_ROOT" | tail -1
