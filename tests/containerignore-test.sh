#!/bin/bash
# Every artifact folder git ignores (ISOs, VM disks and saves, pinned tools) is
# also left out of the test image: make test copies the checkout, and VM disks in
# test-runs/ once made every run copy 16 GB (cuore D148).

set -euo pipefail

ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)

missing=()
while IFS= read -r folder; do
  grep -qxF "$folder" "$ROOT/.containerignore" || missing+=("$folder")
done < <(sed -nE 's#^/?([A-Za-z0-9._-]+)(/\*\*|/)$#\1#p' "$ROOT/.gitignore" | grep -v '^__pycache__$')

if ((${#missing[@]} > 0)); then
  echo "not ok - .containerignore leaves out every artifact folder git ignores: ${missing[*]}" >&2
  exit 1
fi
echo "ok - .containerignore leaves out every artifact folder git ignores"
