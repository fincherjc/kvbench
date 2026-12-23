"""Storage target profiles: targets/<name>.env.

A target file is plain KEY=VALUE lines (an optional leading `export`, # comments, $VAR expansion
from the environment). It must set BACKEND (fs | s3 | s3rdma) and the settings that
backend needs. Values in the file override the environment; anything not in the file (e.g. AWS
keys from cluster.env) comes from the environment.

  python3 targets.py            list targets
  python3 targets.py NAME       show one resolved target (secrets masked)
"""
from __future__ import annotations

import os
import shlex
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
DIR = os.path.join(HERE, "targets")
os.environ.setdefault("KVBENCH_DIR", HERE)
BACKENDS = ("fs", "s3", "s3rdma")
SECRET = ("SECRET", "PASSWORD", "TOKEN")


def path(name: str) -> str:
    p = name if name.endswith(".env") and os.path.exists(name) else os.path.join(DIR, f"{name}.env")
    if not os.path.exists(p):
        have = sorted(f[:-4] for f in os.listdir(DIR) if f.endswith(".env")) if os.path.isdir(DIR) else []
        raise SystemExit(f"unknown target {name!r}; available: {', '.join(have) or 'none'}")
    return p


def parse(p: str) -> dict:
    out = {}
    with open(p) as fh:
      for raw in fh:
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        if "=" not in line:
            continue
        k, v = line.split("=", 1)
        v = " ".join(shlex.split(v, comments=True)) if v.strip() else ""
        expanded = os.path.expandvars(v)
        # An unset variable must not become a literal endpoint such as "${S3_RDMA_ENDPOINT}".
        if "${" in expanded:
            expanded = ""
        out[k.strip()] = expanded
    return out


def load(name: str) -> dict:
    """Resolved config: environment overlaid with the target file."""
    p = path(name)
    t = parse(p)
    if t.get("BACKEND") not in BACKENDS:
        raise SystemExit(f"target {name}: BACKEND must be one of {BACKENDS}")
    cfg = dict(os.environ)
    cfg.update(t)
    cfg["TARGET"] = os.path.basename(p)[:-4]
    return cfg


def describe(cfg: dict) -> dict:
    """What to record in run metadata (no secrets)."""
    keys = ("TARGET", "BACKEND", "S3_ENDPOINT", "S3_RDMA_ENDPOINT", "S3_BUCKET", "FS_ROOT", "FS_DIRECT",
            "FS_SYNC", "MOUNT_SRC", "MOUNT_OPTS", "MOUNT_FSTYPE", "CUOBJ_ENV_PATH_JSON", "TIER_KIND")
    return {k: cfg.get(k) for k in keys if cfg.get(k)}


if __name__ == "__main__":
    if len(sys.argv) == 1:
        for f in sorted(os.listdir(DIR)):
            if f.endswith(".env"):
                t = parse(os.path.join(DIR, f))
                print(f"{f[:-4]:14} {t.get('BACKEND', '?'):7} {t.get('DESCRIPTION', '')}")
    else:
        c = load(sys.argv[1])
        for k, v in sorted(parse(path(sys.argv[1])).items()):
            print(f"{k}={'***' if any(s in k for s in SECRET) else c.get(k)}")
