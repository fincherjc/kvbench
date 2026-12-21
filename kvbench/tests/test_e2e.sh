#!/usr/bin/env bash
# Harness self-test on one machine: mock S3 (moto) + two local folders, tiny model, two fake hosts.
# Covers every topology (shared, local, both), session-mode and speed sweeps, storage curves,
# read-only and read/write phases, and the obstore, boto3 and filesystem backends.
# Needs: obstore boto3 awscrt "moto[server]" (lab: ./venv/bin/pip install "moto[server]")
#   ./tests/test_e2e.sh
set -euo pipefail
cd "$(dirname "$0")/.."
if [[ -x ./venv/bin/python ]]; then PYBIN=./venv/bin/python; MOTO_BIN=./venv/bin/moto_server
else PYBIN=python3; MOTO_BIN=moto_server; fi
T=$(mktemp -d)
trap 'kill $MOTO 2>/dev/null || true; rm -rf "$T"' EXIT
export no_proxy=127.0.0.1,localhost NO_PROXY=127.0.0.1,localhost
$MOTO_BIN -p 5077 > "$T/moto.log" 2>&1 & MOTO=$!
sleep 2
cat > "$T/cluster.env" <<ENV
HOSTS=(local0 local1)
SSH_USER=none
REMOTE_DIR=.
export S3_HTTP_ENDPOINT=http://127.0.0.1:5077 S3_BUCKET=kvtest AWS_ACCESS_KEY_ID=t AWS_SECRET_ACCESS_KEY=t
ENV
printf 'BACKEND=s3\nS3_ENDPOINT=${S3_HTTP_ENDPOINT}\n' > "$T/s3.env"
printf 'BACKEND=s3boto\nS3_ENDPOINT=${S3_HTTP_ENDPOINT}\n' > "$T/boto.env"
printf 'BACKEND=fs\nTIER_KIND=local\nFS_ROOT=%s/local\nFS_DIRECT=0\n' "$T" > "$T/local.env"
printf 'BACKEND=fs\nTIER_KIND=shared\nFS_ROOT=%s/nfs\nFS_DIRECT=0\n' "$T" > "$T/nfs.env"
$PYBIN -c "import boto3; boto3.client('s3', endpoint_url='http://127.0.0.1:5077', aws_access_key_id='t',
  aws_secret_access_key='t', region_name='us-east-1').create_bucket(Bucket='kvtest')"
export LOCAL=1 CLUSTER_ENV=$T/cluster.env PY=$PYBIN LEAD_S=2
export SHARED_TARGET=$T/s3.env LOCAL_TARGET=$T/local.env
export ANALYZE="--prefill tests/tiny-test_prefill.json --min-turns 5"
TR=tests/mini_trace.jsonl.gz
FLEET="--trace $TR --model tiny-test --gpu H100 --tp 2 --nodes 2 --hosts 2 --hbm-kv-gib 0.02 --dram-kv-gib 0
  --prefill-tps 200000 --decode-tps 2000 --duration-s 20"
verdict() { $PYBIN -c "import json;r=json.load(open('$1/result.json'));print('$1', r['verdict'], r['binding'])"; }

echo "== storage curves: s3 (obstore) and fs, 2 levels"
SET_GIB=0.25 INFLIGHT=4,16 STEP_S=6 PROCS=2 BG="0 0.02" MODEL=tiny-test TP=2 GPU=H100 \
  ./curves.sh "$T/s3.env" t-curve-s3 > "$T/curve.log" 2>&1 || { tail -30 "$T/curve.log"; exit 1; }
SET_GIB=0.25 INFLIGHT=4,16 STEP_S=6 PROCS=2 MODEL=tiny-test TP=2 \
  ./curves.sh "$T/nfs.env" t-curve-fs >> "$T/curve.log" 2>&1 || { tail -30 "$T/curve.log"; exit 1; }
grep -h "Knee" curves/t-curve-*/curve.md

echo "== sessions ladder, local + shared (s3), 2 arrival rates"
BUILD="$FLEET --tiers both --local-cap-gib 0.05 --routing random" RATES="1 2" STOP_ON_FAIL=0 \
  EXTRA="--duration 15 --drain-timeout 20" ./sessions.sh t-both > "$T/sess.log" 2>&1 || { tail -40 "$T/sess.log"; exit 1; }
grep -h "VERDICT" "$T/sess.log"

echo "== local only, same fleet and rate (for the comparison)"
$PYBIN schedule.py build $FLEET --tiers local --local-cap-gib 0.05 --routing random --arrival-rate 1 \
  --out sched/t-local > /dev/null
./run.sh sched/t-local t-local 1 --duration 15 --drain-timeout 20 > /dev/null
$PYBIN analyze.py compare --runs runs/t-local runs/t-both-r1 $ANALYZE --name t-topology > /dev/null
grep -A2 "Value of the shared tier" runs/t-topology-compare.md | tail -1 | cut -c1-200

echo "== speed sweep, shared only on fs (NFS stand-in), read-only"
$PYBIN schedule.py build ${FLEET/--duration-s 20/--sessions 24} --tiers shared --stagger-s 20 --node-input-tps 150000 --shared-cap-gib 0.2 \
  --out sched/t-shared > /dev/null
SHARED_TARGET=$T/nfs.env PHASE=ro MULTIPLES="1 2" CEILING_S=4 STOP_ON_FAIL=0 EXTRA="--duration 15 --drain-timeout 30" \
  ./sweep.sh sched/t-shared t-fs > "$T/sweep.log" 2>&1 || { tail -40 "$T/sweep.log"; exit 1; }
grep -h "VERDICT" "$T/sweep.log"

echo "== s3boto single read/write run"
SHARED_TARGET=$T/boto.env ./run.sh sched/t-shared t-boto 1 --duration 10 > /dev/null
$PYBIN analyze.py run --logs runs/t-boto $ANALYZE | tail -1

for f in curves/t-curve-s3-bg0/curve.md curves/t-curve-s3-bg0.02/curve.md curves/t-curve-fs-bg0/curve.md \
         runs/t-both-sweep.md runs/t-both-sweep.svg runs/t-topology-compare.md runs/t-fs-ro-sweep.md \
         runs/t-boto/report.md runs/t-local/report.md; do
  test -s "$f" || { echo "missing $f"; exit 1; }
done
for d in runs/t-both-r1 runs/t-both-r2 runs/t-local runs/t-fs-ro-1x runs/t-boto; do verdict "$d"; done
echo "ALL OK (reports under runs/t-*, curves/t-*)"
