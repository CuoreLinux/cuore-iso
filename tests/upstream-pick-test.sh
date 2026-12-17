#!/bin/bash
# Literal $ text is compared and written on purpose throughout this file.
# shellcheck disable=SC2016
# Tests for tools/upstream-pick, in throwaway git repositories; changes nothing else.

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

export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_SYSTEM=/dev/null
export GIT_COMMITTER_NAME=Fork GIT_COMMITTER_EMAIL=fork@example.com
git_as() { git -c user.name="$1" -c user.email="$2" "${@:3}"; }

# A fake upstream with one command.
up="$TMP/upstream"
mkdir -p "$up/bin"
printf '#!/bin/bash\necho "Omarchy says hi"\n' >"$up/bin/omarchy-hello"
git -C "$up" init -q
git -C "$up" add -A
git_as "Upstream Author" up@example.com -C "$up" commit -qm "Add hello"

# Our fork: the same tree, renamed, plus the tools.
ours="$TMP/ours"
git clone -q "$up" "$ours"
git -C "$ours" remote rename origin upstream
mkdir -p "$ours/tools"
cp "$ROOT/tools/rebrand" "$ROOT/tools/upstream-pick" "$ours/tools/"
(cd "$ours" && tools/rebrand)
git -C "$ours" add -A
git_as Fork fork@example.com -C "$ours" commit -qm "Rename"

# Upstream fixes the command.
printf '#!/bin/bash\necho "Omarchy says hello, $OMARCHY_USER"\n' >"$up/bin/omarchy-hello"
git_as "Upstream Author" up@example.com -C "$up" commit -qam "Greet the user by name in Omarchy"
fix=$(git -C "$up" rev-parse HEAD)

(cd "$ours" && GIT_COMMITTER_NAME=Fork GIT_COMMITTER_EMAIL=fork@example.com tools/upstream-pick "$fix" >/dev/null)

check "the fix lands in the renamed file" 'echo "Cuore says hello, $CUORE_USER"' "$(sed -n 2p "$ours/bin/cuore-hello")"
check "no upstream path comes back" "no" "$([[ -e $ours/bin/omarchy-hello ]] && echo yes || echo no)"
check "upstream's author is kept" "Upstream Author" "$(git -C "$ours" log -1 --format=%an)"
check "the subject is renamed" "Greet the user by name in Cuore" "$(git -C "$ours" log -1 --format=%s)"
check "the commit names the upstream commit" "$fix" "$(git -C "$ours" log -1 --format='%(trailers:key=Upstream-Commit,valueonly)' | head -1)"
check "the tree is clean afterwards" "" "$(git -C "$ours" status --porcelain)"

# Refusals.
set +e
(cd "$ours" && tools/upstream-pick 0000000000000000000000000000000000000000 >/dev/null 2>&1)
status=$?
set -e
check "an unknown commit is refused" "1" "$status"

printf 'local change\n' >>"$ours/bin/cuore-hello"
set +e
(cd "$ours" && tools/upstream-pick "$fix" >/dev/null 2>&1)
status=$?
set -e
check "a dirty tree is refused" "1" "$status"
git -C "$ours" checkout -q -- bin/cuore-hello

set +e
(cd "$ours" && tools/upstream-pick >/dev/null 2>&1)
status=$?
set -e
check "no argument is a usage error" "2" "$status"

if ((failures > 0)); then
  printf '%d upstream-pick test(s) failed\n' "$failures" >&2
  exit 1
fi
echo "all upstream-pick tests passed"
