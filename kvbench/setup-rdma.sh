#!/usr/bin/env bash
# S3-over-RDMA (NVIDIA cuObject) client stack for one UVM. Run after setup.sh.
#   sudo ./setup-rdma.sh /opt/kvbench build     # on uvm1: also builds the RDMA-enabled MSC wheel
#   sudo ./setup-rdma.sh /opt/kvbench           # on the others: installs the wheel from $DIR/wheels
#
# Needs: an RDMA NIC in the UVM (ConnectX VF via SR-IOV or passthrough), RoCEv2 path to the
# S3 service's RDMA interfaces, and internet access to NVIDIA's CUDA repo and GitHub.
# Target OS: Ubuntu 24.04 LTS (an NVIDIA-tested platform for the cuObject client).
set -euo pipefail
DIR=${1:-/opt/kvbench}
MODE=${2:-install}
CUDA_REPO=${CUDA_REPO:-ubuntu2404}
CUDA_PKG=${CUDA_PKG:-cuda-toolkit-13-1}      # cuObject client needs CUDA Toolkit >= 13.1.1
MSC_REF=${MSC_REF:-main}
CUDA_HOME=${CUDA_HOME:-/usr/local/cuda}

echo "== 1. RDMA device"
if ! ibv_devinfo -l 2>/dev/null | grep -qv "^[0-9]* HCAs\? found"; then
  echo "ERROR: no RDMA device visible (ibv_devinfo). Attach a ConnectX VF/passthrough NIC to this UVM."; exit 1
fi
ibv_devinfo | grep -E "hca_id|state|link_layer|active_mtu"
rdma link show

echo "== 2. build/runtime packages"
apt-get install -y build-essential git libnuma-dev libibverbs-dev librdmacm-dev

echo "== 3. cuObject client runtime (CUDA Toolkit: libcuobjclient + libcufile)"
LIBDIR=$CUDA_HOME/targets/x86_64-linux/lib
INCDIR=$CUDA_HOME/targets/x86_64-linux/include
if [ ! -e "$INCDIR/cuobjclient.h" ]; then
  cd /tmp
  curl -fsSLO "https://developer.download.nvidia.com/compute/cuda/repos/$CUDA_REPO/x86_64/cuda-keyring_1.1-1_all.deb"
  dpkg -i cuda-keyring_1.1-1_all.deb && apt-get update
  apt-get install -y "$CUDA_PKG"
fi
if [ ! -e "$INCDIR/cuobjclient.h" ] || ! ls "$LIBDIR"/libcuobjclient.so* >/dev/null 2>&1; then
  echo "ERROR: cuobjclient.h / libcuobjclient not found under $CUDA_HOME. Install the cuObject client"
  echo "       from NVIDIA (apt-cache search cuobj) or set CUDA_HOME, then re-run."; exit 1
fi
echo "$LIBDIR" > /etc/ld.so.conf.d/kvbench-cuda.conf && ldconfig
ldconfig -p | grep -E "cuobjclient|libcufile\.so" | head -4

echo "== 4. cuObject client config: this host's RDMA interface IPs into cuobj.json / cuobj_ext.json"
IPS=$(for nd in $(rdma link show | awk '/netdev/{for(i=1;i<=NF;i++) if($i=="netdev") print $(i+1)}'); do
        ip -4 -o addr show dev "$nd" | awk '{print $4}' | cut -d/ -f1; done | paste -sd,)
if [ -n "$IPS" ]; then
  for f in cuobj.json cuobj_ext.json cufile.json; do
    [ -f "$DIR/$f" ] || continue
    python3 - "$DIR/$f" "$IPS" <<'PY'
import json, sys
path, ips = sys.argv[1], sys.argv[2].split(",")
d = json.load(open(path))
d.setdefault("properties", {})["rdma_dev_addr_list"] = ips
json.dump(d, open(path, "w"), indent=2)
print(f"{path}: rdma_dev_addr_list = {ips}")
PY
  done
else
  echo "WARN: no IPv4 address found on an RDMA netdev; set rdma_dev_addr_list in $DIR/cuobj.json by hand"
fi

echo "== 5. multi-storage-client wheel with the cuObject shim"
if [ "$MODE" = "build" ]; then
  if ! command -v cargo >/dev/null; then
    curl -fsSL https://sh.rustup.rs | sh -s -- -y --profile minimal
  fi
  # shellcheck disable=SC1091
  source "$HOME/.cargo/env"
  rm -rf /tmp/msc && git clone --depth 1 --branch "$MSC_REF" https://github.com/NVIDIA/multi-storage-client /tmp/msc
  "$DIR/venv/bin/pip" install "maturin>=1.16,<2"
  (cd /tmp/msc/multi-storage-client && CUDA_HOME=$CUDA_HOME "$DIR/venv/bin/maturin" build --release \
      --features rdma -i "$DIR/venv/bin/python" -o "$DIR/wheels")
fi
WHL=$(ls -t "$DIR"/wheels/multi_storage_client-*.whl 2>/dev/null | head -1 || true)
[ -z "$WHL" ] && { echo "ERROR: no wheel in $DIR/wheels; run with 'build' on uvm1 first (deploy.sh --rdma does this)"; exit 1; }
"$DIR/venv/bin/pip" install --force-reinstall --no-deps "$WHL"

echo "== 6. check"
CUFILE_ENV_PATH_JSON=$DIR/cuobj.json "$DIR/venv/bin/python" - <<'EOF'
from multistorageclient.providers import _cuobj as c
print("cuObject shim compiled in:", c._HAS_CUOBJ)
print("cuObject client connected to RDMA fabric:", c.is_available())
EOF
# Registering buffers pins memory: no memlock limit for benchmark users.
cat >/etc/security/limits.d/91-kvbench-rdma.conf <<'EOF'
* soft memlock unlimited
* hard memlock unlimited
EOF
chown -R "${SUDO_USER:-root}" "$DIR"
echo "setup-rdma complete"
