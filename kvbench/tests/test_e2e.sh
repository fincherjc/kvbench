#!/usr/bin/env bash
# Harness self-test on one machine, driven entirely by aeiou (bin/aeiou).
# Runs the Python suite: trace adapters, the 2x GPU KV pool DRAM default, POSIX E2E +
# ceiling + fs_separation, shape invariance through aeiou, per-turn M1/M4/M5 from aeiou
# telemetry, and verdict classification.
# Needs: python3 (standard library only) and bin/aeiou.
#   ./tests/test_e2e.sh
set -euo pipefail
cd "$(dirname "$0")/.."
exec python3 -m unittest discover -s tests -p 'test_*.py' -v
