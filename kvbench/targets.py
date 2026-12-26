"""Storage target profiles: targets/<name>.env.

A target file is plain KEY=VALUE lines (an optional leading `export`, # comments, and
$VAR / ${VAR} / ${VAR:-default} expansion from the environment). It must set BACKEND
(fs | s3 | s3rdma) and the settings that backend needs.

Precedence, highest first:
  CLI arguments applied by the caller (runner.py --endpoint, --s3, ...)
  explicit user environment variables
  target .env defaults

  python3 targets.py            list targets
  python3 targets.py NAME       show one resolved target (secrets masked)
"""
from __future__ import annotations

import os
import re
import shlex
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
DIR = os.path.join(HERE, "targets")
os.environ.setdefault("KVBENCH_DIR", HERE)
BACKENDS = ("fs", "s3", "s3rdma")
SECRET = ("SECRET", "PASSWORD", "TOKEN")
_VAR = re.compile(
    r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}|\$([A-Za-z_][A-Za-z0-9_]*)"
)


def path(name: str) -> str:
    p = name if name.endswith(".env") and os.path.exists(name) else os.path.join(DIR, f"{name}.env")
    if not os.path.exists(p):
        have = sorted(f[:-4] for f in os.listdir(DIR) if f.endswith(".env")) if os.path.isdir(DIR) else []
        raise SystemExit(f"unknown target {name!r}; available: {', '.join(have) or 'none'}")
    return p


def expand(value: str) -> str:
    """Expand $VAR, ${VAR} and ${VAR:-default} from the process environment."""

    def repl(m: re.Match[str]) -> str:
        name = m.group(1) or m.group(3)
        default = m.group(2)
        raw = os.environ.get(name)
        if default is not None:
            return raw if raw else default
        return raw if raw is not None else ""

    return _VAR.sub(repl, value)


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
        expanded = expand(v)
        # An unset variable must not become a literal endpoint such as "${S3_RDMA_ENDPOINT}".
        if "${" in expanded:
            expanded = ""
        out[k.strip()] = expanded
    return out


def load(name: str) -> dict:
    """Resolved config: target .env defaults, then explicit user environment variables."""
    p = path(name)
    t = parse(p)
    if t.get("BACKEND") not in BACKENDS:
        raise SystemExit(f"target {name}: BACKEND must be one of {BACKENDS}")
    cfg = dict(os.environ)
    for k, v in t.items():
        if os.environ.get(k):
            cfg[k] = os.environ[k]
        else:
            cfg[k] = v
    cfg["TARGET"] = os.path.basename(p)[:-4]
    return cfg


def describe(cfg: dict) -> dict:
    """What to record in run metadata (no secrets)."""
    keys = ("TARGET", "BACKEND", "S3_ENDPOINT", "S3_RDMA_ENDPOINT", "S3_BUCKET", "FS_ROOT", "FS_DIRECT",
            "FS_SYNC", "CUOBJ_ENV_PATH_JSON", "TIER_KIND", "S3_MODE")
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
