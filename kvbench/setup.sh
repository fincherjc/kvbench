#!/usr/bin/env bash
# Per-UVM bootstrap for Ubuntu 24.04 LTS. Run as a sudo-capable user from the kvbench directory:
#   sudo ./setup.sh /opt/kvbench
set -euo pipefail
. /etc/os-release
[ "$VERSION_ID" = "24.04" ] || echo "WARN: expected Ubuntu 24.04, found $PRETTY_NAME"
DIR=${1:-/opt/kvbench}
HERE=$(cd "$(dirname "$0")" && pwd)

apt-get update
DEBIAN_FRONTEND=noninteractive apt-get install -y \
  python3 rsync chrony iperf3 jq curl sysstat numactl ethtool \
  rdma-core ibverbs-utils perftest infiniband-diags nfs-common nvme-cli xfsprogs
systemctl enable --now chrony

mkdir -p "$DIR"
if [ "$HERE" != "$DIR" ]; then
  # Keep per-host cuObject configs (setup-rdma.sh writes this host's RDMA IPs into them).
  rsync -a --exclude 'cuobj*.json' --exclude cufile.json "$HERE"/ "$DIR"/
  for f in "$HERE"/cuobj*.json "$HERE"/cufile.json; do [ -f "$DIR/$(basename "$f")" ] || cp "$f" "$DIR"/; done
fi
# Sibling paths the kit expects: <parent>/bin/aeiou, <parent>/scripts, <parent>/third_party.
# runner.py resolves the default aeiou binary as the parent of the kvbench directory plus bin/aeiou.
PARENT=$(dirname "$DIR")
SRC_ROOT=$(cd "$HERE/.." && pwd)
if [ "$SRC_ROOT" != "$PARENT" ]; then
  for d in bin scripts third_party; do
    if [ -d "$SRC_ROOT/$d" ]; then
      mkdir -p "$PARENT/$d"
      rsync -a "$SRC_ROOT/$d"/ "$PARENT/$d"/
    fi
  done
fi
# kvbench itself is pure Python 3 standard library; the only runtime dependency is the aeiou binary.
if [ ! -x "$PARENT/bin/aeiou" ] && [ ! -x "$SRC_ROOT/bin/aeiou" ]; then
  echo "building aeiou (Rust toolchain required)"
  bash "$SRC_ROOT/scripts/build_aeiou.sh" --copy || echo "WARN: build aeiou with scripts/build_aeiou.sh"
  if [ -x "$SRC_ROOT/bin/aeiou" ] && [ "$SRC_ROOT" != "$PARENT" ]; then
    mkdir -p "$PARENT/bin"
    cp -f "$SRC_ROOT/bin/aeiou" "$PARENT/bin/aeiou"
  fi
fi
if [ -x "$PARENT/bin/aeiou" ]; then
  chown "${SUDO_USER:-root}" "$PARENT/bin/aeiou" || true
fi

# Network and client tuning for high-concurrency large-object I/O.
cat >/etc/sysctl.d/90-kvbench.conf <<'EOF'
net.core.rmem_max=268435456
net.core.wmem_max=268435456
net.ipv4.tcp_rmem=4096 87380 134217728
net.ipv4.tcp_wmem=4096 65536 134217728
net.core.netdev_max_backlog=250000
net.ipv4.ip_local_port_range=1024 65535
net.ipv4.tcp_tw_reuse=1
fs.file-max=2097152
EOF
sysctl --system >/dev/null
cat >/etc/security/limits.d/90-kvbench.conf <<'EOF'
* soft nofile 1048576
* hard nofile 1048576
EOF

chown -R "${SUDO_USER:-root}" "$DIR"
echo "setup complete: $DIR  (python: $(python3 -V); aeiou: $PARENT/bin/aeiou)"
chronyc tracking | grep -E 'System time|Leap'
