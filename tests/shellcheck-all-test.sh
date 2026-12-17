#!/bin/bash
# Tests for tools/shellcheck-all, in a throwaway git repository; changes nothing else.
# Needs the pinned ShellCheck (make lint installs it); skipped without it.
# Literal $ text is written on purpose throughout this file.
# shellcheck disable=SC2016

set -euo pipefail

ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
SHELLCHECK=${SHELLCHECK:-$ROOT/.tools/bin/shellcheck}
if [[ ! -x $SHELLCHECK ]]; then
  echo "skip - no pinned ShellCheck at $SHELLCHECK (make lint installs it)"
  exit 0
fi
export SHELLCHECK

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

status_of() {
  local status=0
  (cd "$repo" && tools/shellcheck-all "$@" >/dev/null 2>&1) || status=$?
  echo "$status"
}

repo="$TMP/repo"
mkdir -p "$repo/tools" "$repo/tests" "$repo/bin" "$repo/install"
cp "$ROOT/tools/shellcheck-all" "$repo/tools/"
printf '#!/bin/bash\necho "hello"\n' >"$repo/bin/clean"
printf '#!/bin/bash\nunused=1\n' >"$repo/bin/unused"
printf 'echo "a snippet other scripts source, with no shebang"\n' >"$repo/install/step.sh"
git -C "$repo" init -q
git -C "$repo" add -A

check "an empty baseline fails on an existing finding" "1" "$(touch "$repo/tests/shellcheck-baseline.txt" && status_of)"
check "--update accepts the current findings" "0" "$(status_of --update)"
check "the baseline lists the finding by file and code" "1 bin/unused SC2034" \
  "$(grep -v '^#' "$repo/tests/shellcheck-baseline.txt")"
check "a file without a shebang is not a finding" "" "$(grep 'install/step.sh' "$repo/tests/shellcheck-baseline.txt" || true)"
check "the accepted tree passes" "0" "$(status_of)"

printf 'rm -rf "$dir/"*\n' >>"$repo/bin/clean"
check "a new finding in a clean file fails" "1" "$(status_of)"
git -C "$repo" checkout -q -- bin/clean 2>/dev/null || printf '#!/bin/bash\necho "hello"\n' >"$repo/bin/clean"

printf 'other=2\n' >>"$repo/bin/unused"
check "a second finding of an accepted kind in the same file fails" "1" "$(status_of)"

printf '#!/bin/bash\necho "fixed"\n' >"$repo/bin/unused"
check "a file that got cleaner passes" "0" "$(status_of)"
check "and says the baseline can shrink" "yes" \
  "$( (cd "$repo" && tools/shellcheck-all) | grep -q 'clean now' && echo yes || echo no)"

check "an unknown option is a usage error" "2" "$(status_of --bogus)"

if ((failures > 0)); then
  printf '%d shellcheck-all test(s) failed\n' "$failures" >&2
  exit 1
fi
echo "all shellcheck-all tests passed"
