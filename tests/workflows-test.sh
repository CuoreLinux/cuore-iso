#!/bin/bash
# CI conventions (CLAUDE.md): every workflow denies everything at the top with
# `permissions: {}`, every action is pinned to a full commit SHA, and every
# workflow that runs gh names its repository in GH_REPO.

set -euo pipefail

ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
failures=0

shopt -s nullglob
workflows=("$ROOT"/.github/workflows/*.yml)
((${#workflows[@]} > 0)) || {
  echo "not ok - there are workflows to check"
  exit 1
}
for workflow in "${workflows[@]}"; do
  name=${workflow#"$ROOT"/}
  grep -qx 'permissions: {}' "$workflow" || {
    echo "not ok - $name starts with permissions: {}"
    failures=$((failures + 1))
  }
  # gh defaults to a repository it guesses from the checkout's remotes; an
  # upstream remote would make that the fork's origin (cuore D176).
  # shellcheck disable=SC2016 # the workflow's own text, ${{ }} and all
  if grep -qE '(^|[[:space:]])gh ' "$workflow" && ! grep -qxF '  GH_REPO: ${{ github.repository }}' "$workflow"; then
    echo "not ok - $name pins gh to its own repository with GH_REPO"
    failures=$((failures + 1))
  fi
  unpinned=$(grep -nE '^\s*-?\s*uses:' "$workflow" | grep -vE 'uses:\s*[^@[:space:]]+@[0-9a-f]{40}(\s|$)' || true)
  [[ -z $unpinned ]] || {
    echo "not ok - $name pins every action to a commit"
    echo "$unpinned"
    failures=$((failures + 1))
  }
done
((failures == 0)) && echo "ok - every workflow denies by default and pins its actions"

# The check against current Arch must be able to start its VM:
# the VM's display device comes from packages qemu-base doesn't carry, and for
# nine weeks the check failed on that and could not have reported a real break.
arch_check="$ROOT/.github/workflows/arch-check.yml"
if grep -qE '^[[:space:]]+-device virtio-vga\b' "$ROOT/test/integration.d/base-test.sh"; then
  missing=""
  for package in qemu-hw-display-virtio-vga qemu-hw-display-virtio-gpu qemu-hw-display-virtio-gpu-pci; do
    grep -qE "(^|[[:space:]])$package([[:space:]]|\\\\|$)" "$arch_check" || missing+="$package "
  done
  if [[ -n $missing ]]; then
    echo "not ok - the Arch check installs the display device its VM uses"
    echo "  missing: $missing"
    failures=$((failures + 1))
  else
    echo "ok - the Arch check installs the display device its VM uses"
  fi
fi
if grep -q 'chmod -R a+rX test-runs' "$arch_check"; then
  echo "ok - the Arch check's logs can be uploaded after a failure"
else
  echo "not ok - the Arch check's logs can be uploaded after a failure"
  failures=$((failures + 1))
fi
((failures == 0))
