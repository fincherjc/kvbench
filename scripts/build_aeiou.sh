#!/usr/bin/env bash
# Reproducible local build of FileSystemGuy/aeiou with kvbench's S3 timeline,
# --object-direct-put, and optional --features s3-rdma (S3/RDMA) patches.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
PATCH_DIR="${REPO_ROOT}/third_party/aeiou-pr"
BIN_DIR="${REPO_ROOT}/bin"

AEIOU_DIR="${AEIOU_DIR:-${REPO_ROOT}/.aeiou-src}"
AEIOU_REPO="https://github.com/FileSystemGuy/aeiou.git"
AEIOU_BASE_COMMIT="fb85f5a6"
WITH_RDMA=0
INSTALL_MODE="symlink"

usage() {
  cat <<'EOF'
Usage: scripts/build_aeiou.sh [options]

Options:
  --aeiou-dir <path>   Path to aeiou checkout (default: <repository>/.aeiou-src; cloned at fb85f5a6 if absent)
  --s3-rdma            Build all S3/RDMA transports: --s3 rdma, hipobj, and verbs
                       (libraries are loaded at run time; --cuobj is an alias)
  --copy               Copy the built binary into bin/aeiou instead of symlinking
  -h, --help           Show this help
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --aeiou-dir)
      AEIOU_DIR="$2"
      shift 2
      ;;
    --s3-rdma|--cuobj)
      WITH_RDMA=1
      shift
      ;;
    --copy)
      INSTALL_MODE="copy"
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

export PATH="${HOME}/.cargo/bin:${PATH}"

if [[ ! -d "${AEIOU_DIR}/.git" ]]; then
  echo "[build_aeiou] Cloning ${AEIOU_REPO} into ${AEIOU_DIR} at ${AEIOU_BASE_COMMIT}..."
  git clone "${AEIOU_REPO}" "${AEIOU_DIR}"
  git -C "${AEIOU_DIR}" checkout -b feat/s3-timeline-rdma "${AEIOU_BASE_COMMIT}"
fi

# Apply patch series if not already present
for patch in "${PATCH_DIR}"/000*.patch; do
  [[ -e "${patch}" ]] || continue
  # format-patch folds long Subject lines; join the continuation before comparing.
  subj="$(awk 'BEGIN{p=0} /^Subject:/{sub(/^Subject: /,""); sub(/^\[PATCH[^]]*\] /,""); printf "%s",$0; p=1; next} p && /^[ \t]/{sub(/^[ \t]+/," "); printf "%s",$0; next} p{exit}' "${patch}")"
  # Compare against a captured log. `grep -q` closes the pipe early, and pipefail would
  # then treat the already-applied patch as missing.
  recent_subjects="$(git -C "${AEIOU_DIR}" log --format=%s -n 20)"
  if grep -Fqx "${subj}" <<<"${recent_subjects}"; then
    echo "[build_aeiou] Patch already applied: ${subj}"
  elif git -C "${AEIOU_DIR}" apply --check "${patch}" 2>/dev/null; then
    echo "[build_aeiou] Applying $(basename "${patch}")..."
    git -C "${AEIOU_DIR}" am --3way "${patch}"
  else
    echo "[build_aeiou] Patch $(basename "${patch}") does not apply cleanly and subject not found in recent history." >&2
    echo "[build_aeiou] Check git status in ${AEIOU_DIR}." >&2
    exit 1
  fi
done

CARGO_ARGS=(build --release --locked --bin aeiou)
if [[ "${WITH_RDMA}" -eq 1 ]]; then
  CARGO_ARGS+=(--features s3-rdma)
fi

echo "[build_aeiou] Building aeiou in ${AEIOU_DIR}/runner (cargo ${CARGO_ARGS[*]})..."
(cd "${AEIOU_DIR}/runner" && cargo "${CARGO_ARGS[@]}")

BUILT_BIN="${AEIOU_DIR}/runner/target/release/aeiou"
if [[ ! -x "${BUILT_BIN}" ]]; then
  echo "[build_aeiou] Expected binary not found at ${BUILT_BIN}" >&2
  exit 1
fi

mkdir -p "${BIN_DIR}"
if [[ "${INSTALL_MODE}" == "copy" ]]; then
  cp -f "${BUILT_BIN}" "${BIN_DIR}/aeiou"
else
  ln -sf "${BUILT_BIN}" "${BIN_DIR}/aeiou"
fi

echo "[build_aeiou] Installed ${BIN_DIR}/aeiou -> $("${BIN_DIR}/aeiou" --version)"
