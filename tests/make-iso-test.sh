#!/bin/bash
# Tests for bin/cuore-iso-make with a fake container tool: what it runs, what it
# mounts, and that nothing needs root on the host. Builds nothing; writes only to
# a throwaway folder.

set -euo pipefail

ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
failures=0

check() {
  local description=$1 expected=$2 actual=$3
  if [[ $actual == "$expected" ]]; then
    printf 'ok - %s\n' "$description"
  else
    printf 'not ok - %s\n  expected: %s\n  actual:   %s\n' "$description" "$expected" "$actual" >&2
    failures=$((failures + 1))
  fi
}

# The fake container tool records its arguments and "builds" an ISO into the
# folder mounted at /out/, as mkarchiso would. A fake sudo fails loudly.
mkdir -p "$TMP/bin" "$TMP/home" "$TMP/out" "$TMP/repo" "$TMP/dev"
cat >"$TMP/bin/podman" <<'SH'
#!/bin/bash
printf '%s\n' "$@" >"$FAKE_LOG"
local_key=""
for arg in "$@"; do
  [[ $arg == *:/cuore-repo-key.asc:ro ]] && local_key=0123456789ABCDEF0123456789ABCDEF01234567
done
for arg in "$@"; do
  [[ $arg == *:/out/ ]] || continue
  touch "${arg%:/out/}/cuore-2026.10.05-x86_64.iso"
  [[ -n ${FAKE_NO_SUMMARY:-} ]] && continue
  printf 'package=%s\nsource=%s\nrelease_key=%s\nlocal_key=%s\n' "${FAKE_PACKAGE:-cuore-0.1.0rc5-1-x86_64}" \
    'https://example.org/rc-x86_64' 5C76BE373746DACB4B4A40EDDD708E3A1E288C7D "$local_key" >"${arg%:/out/}/.build-summary"
done
exit 0
SH
cat >"$TMP/bin/sudo" <<'SH'
#!/bin/bash
echo "sudo was called: $*" >&2
exit 99
SH
chmod +x "$TMP/bin/podman" "$TMP/bin/sudo"
touch "$TMP/repo/cuore.db" "$TMP/dev/signing-key.asc" "$TMP/other.asc"

run_make() {
  rm -f "$TMP/out"/*.iso
  env HOME="$TMP/home" PATH="$TMP/bin:$PATH" FAKE_LOG="$TMP/args" CUORE_ISO_OUT="$TMP/out" \
    "$ROOT/bin/cuore-iso-make" --no-boot-offer "$@" >"$TMP/stdout" 2>&1
}

status=0
run_make --repo "$TMP/repo" || status=$?
check "a build with a local repository succeeds" "0" "$status"
((status == 0)) || cat "$TMP/stdout" >&2
args=$(cat "$TMP/args")
check "it runs in the container" "yes" "$(grep -qx 'run' <<<"$args" && echo yes || echo no)"
check "the local repository is mounted read-only" "yes" \
  "$(grep -qx "$TMP/repo:/cuore-repo:ro" <<<"$args" && echo yes || echo no)"
check "the local repository's development key is mounted for the build (cuore D134)" "yes" \
  "$(grep -qx "$TMP/dev/signing-key.asc:/cuore-repo-key.asc:ro" <<<"$args" && echo yes || echo no)"
check "the stable channel is the default" "yes" "$(grep -qx 'CUORE_MIRROR=stable' <<<"$args" && echo yes || echo no)"
check "the ISO is named after its channel and repository" "cuore-2026.10.05-x86_64-stable-local.iso" \
  "$(cd "$TMP/out" && ls -- *.iso)"
check "the container image is pinned by digest" "yes" \
  "$(grep -qE '^docker\.io/library/archlinux:base@sha256:[0-9a-f]{64}$' <<<"$args" && echo yes || echo no)"
check "sudo is never called" "" "$(grep 'sudo was called' "$TMP/stdout" || true)"
check "the build cache stays in the user's home" "yes" \
  "$(grep -q "^$TMP/home/.cache/cuore/iso_stable/" <<<"$args" && echo yes || echo no)"

# What a local build says at the end.
check "a local build names the Cuore package it used" "yes" \
  "$(grep -qx '  Cuore package: cuore-0.1.0rc5-1-x86_64' "$TMP/stdout" && echo yes || echo no)"
check "a local build says it came from the local folder" "yes" \
  "$(grep -qF "the local folder $TMP/repo (not the published stable channel)" "$TMP/stdout" && echo yes || echo no)"
check "a local build names the folder's own key and warns" "yes" \
  "$(grep -qF '0123456789ABCDEF0123456789ABCDEF01234567 (the local folder' "$TMP/stdout" &&
    grep -qF 'WARNING: built from a local folder. This is not a release ISO.' "$TMP/stdout" && echo yes || echo no)"

run_make --rc || cat "$TMP/stdout" >&2
check "--rc picks the rc channel" "yes" "$(grep -qx 'CUORE_MIRROR=rc' "$TMP/args" && echo yes || echo no)"
check "without --repo nothing local is mounted" "" "$(grep '/cuore-repo' "$TMP/args" || true)"
check "a published build names the Cuore package it used" "yes" \
  "$(grep -qx '  Cuore package: cuore-0.1.0rc5-1-x86_64' "$TMP/stdout" && echo yes || echo no)"
check "a published build says where the package came from" "yes" \
  "$(grep -qF '  From:          https://example.org/rc-x86_64' "$TMP/stdout" && echo yes || echo no)"
check "a published build names the release key and no other" "yes" \
  "$(grep -qF '5C76BE373746DACB4B4A40EDDD708E3A1E288C7D (release)' "$TMP/stdout" &&
    ! grep -q 'WARNING\|own key' "$TMP/stdout" && echo yes || echo no)"
check "the summary file is cleared away" "no" "$([[ -e $TMP/out/.build-summary ]] && echo yes || echo no)"

status=0
FAKE_NO_SUMMARY=1 run_make --rc || status=$?
check "a build that cannot say what it used fails" "1" "$status"

# make iso uses the published packages unless REPO= is given.
# Read from the Makefile, so it holds where make isn't installed; run through
# make as well where it is.
check "the Makefile names no local folder by default" "REPO ?=" "$(grep -E '^REPO[[:space:]]*\?=' "$ROOT/Makefile")"
# shellcheck disable=SC2016 # the Makefile's own text
check "make iso passes --repo only when REPO is set" "yes" \
  "$(grep -qF '$(if $(REPO),--repo $(REPO))' "$ROOT/Makefile" && echo yes || echo no)"
if command -v make >/dev/null 2>&1; then
  dry=$(make --no-print-directory -C "$ROOT" -n iso CHANNEL=rc 2>&1)
  check "make iso builds from the channel's published packages by default" "bin/cuore-iso-make --no-boot-offer --rc " "$dry"
  dry=$(make --no-print-directory -C "$ROOT" -n iso CHANNEL=rc REPO=../cuore-pkgs/out 2>&1)
  check "make iso REPO= builds from that folder" "bin/cuore-iso-make --no-boot-offer --rc --repo ../cuore-pkgs/out" "$dry"
fi
check "the builder writes the summary cuore-iso-make reads" "yes" \
  "$(grep -q '>/out/.build-summary' "$ROOT/builder/build-iso.sh" && echo yes || echo no)"

status=0
run_make --repo "$TMP/home" || status=$?
check "--repo refuses a folder with no repository" "2" "$status"

status=0
run_make --bogus || status=$?
check "an unknown option is a usage error" "2" "$status"

# --repo-key names another key; without one next to the repository, or
# without --repo, the build refuses.
status=0
run_make --repo "$TMP/repo" --repo-key "$TMP/other.asc" || status=$?
check "--repo-key chooses the key" "yes" \
  "$(grep -qx "$TMP/other.asc:/cuore-repo-key.asc:ro" "$TMP/args" && echo yes || echo no)"
mkdir -p "$TMP/elsewhere/repo" && touch "$TMP/elsewhere/repo/cuore.db"
status=0
run_make --repo "$TMP/elsewhere/repo" || status=$?
check "a local repository without a key is refused" "2" "$status"
status=0
run_make --repo-key "$TMP/other.asc" || status=$?
check "--repo-key without --repo is refused" "2" "$status"

if ((failures > 0)); then
  printf '%d make-iso test(s) failed\n' "$failures" >&2
  exit 1
fi
echo "all make-iso tests passed"
