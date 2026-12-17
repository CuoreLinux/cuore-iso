#!/bin/bash
# Literal $ text is compared and written on purpose throughout this file.
# shellcheck disable=SC2016
# Tests for tools/rebrand. Runs in throwaway git repositories; changes nothing else.

set -euo pipefail

ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
REBRAND="$ROOT/tools/rebrand"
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

word() { "$REBRAND" --word "$1"; }

# Case is kept.
check "lowercase command" "cuore-update" "$(word omarchy-update)"
check "uppercase variable" "CUORE_PATH" "$(word OMARCHY_PATH)"
check "capitalised name" "Welcome to Cuore" "$(word 'Welcome to Omarchy')"
check "QML identifier" "cuore.network" "$(word omarchy.network)"
check "several on one line" "cuore-a CUORE_B Cuore" "$(word 'omarchy-a OMARCHY_B Omarchy')"

# Hostnames and upstream repository URLs are never renamed.
check "package server kept" "Server = https://pkgs.omarchy.org/stable/\$arch" \
  "$(word 'Server = https://pkgs.omarchy.org/stable/$arch')"
check "bare domain kept" "see omarchy.org/discord" "$(word 'see omarchy.org/discord')"
check "upstream repository kept" "https://github.com/basecamp/omarchy.git" \
  "$(word https://github.com/basecamp/omarchy.git)"
check "upstream ssh url kept" "git@github.com:omacom-io/omarchy-iso" "$(word git@github.com:omacom-io/omarchy-iso)"
check "bare upstream repository name kept" "gh issue create --repo basecamp/omarchy" "$(word 'gh issue create --repo basecamp/omarchy')"
check "host kept, word after it renamed" "https://mirror.omarchy.org/ cuore-pkg-add" \
  "$(word 'https://mirror.omarchy.org/ omarchy-pkg-add')"
check "other people's repositories renamed" "https://github.com/acme/cuore-weather.git" \
  "$(word https://github.com/acme/omarchy-weather.git)"

# Patches: contents and paths in the diff headers.
patch_in=$'diff --git a/bin/omarchy-update b/bin/omarchy-update\n--- a/bin/omarchy-update\n+++ b/bin/omarchy-update\n@@ -1 +1 @@\n-echo "$OMARCHY_PATH"\n+echo "$OMARCHY_PATH/bin"'
patch_out=$'diff --git a/bin/cuore-update b/bin/cuore-update\n--- a/bin/cuore-update\n+++ b/bin/cuore-update\n@@ -1 +1 @@\n-echo "$CUORE_PATH"\n+echo "$CUORE_PATH/bin"'
check "patch paths and contents" "$patch_out" "$(printf '%s\n' "$patch_in" | "$REBRAND" --patch)"

# A whole tree, in a throwaway repository with its own copy of the tool.
repo="$TMP/repo"
mkdir -p "$repo/tools" "$repo/bin" "$repo/default/omarchy" "$repo/themes/nord"
cp "$REBRAND" "$repo/tools/rebrand"
printf '#!/bin/bash\necho "Omarchy $OMARCHY_PATH"\n' >"$repo/bin/omarchy-hello"
chmod +x "$repo/bin/omarchy-hello"
printf 'menu = "omarchy-menu"\n' >"$repo/default/omarchy/menu.jsonc"
printf 'accent = "#88c0d0"\n' >"$repo/themes/nord/colors.toml"
printf 'Copyright upstream; Omarchy (MIT)\n' >"$repo/NOTICE"
mkdir -p "$repo/.github/workflows"
printf 'name: check against Omarchy\n' >"$repo/.github/workflows/ci.yml"
printf 'Server = https://pkgs.omarchy.org/stable/$arch\n' >"$repo/pacman.conf"
printf '\x00omarchy binary\x00' >"$repo/default/omarchy/icons.ttf"
git -C "$repo" init -q
git -C "$repo" add -A
git -C "$repo" -c user.name=t -c user.email=t@t commit -qm init

(cd "$repo" && tools/rebrand)

check "file renamed" "yes" "$([[ -f $repo/bin/cuore-hello && ! -e $repo/bin/omarchy-hello ]] && echo yes || echo no)"
check "file contents renamed" 'echo "Cuore $CUORE_PATH"' "$(sed -n 2p "$repo/bin/cuore-hello")"
check "executable bit kept" "yes" "$([[ -x $repo/bin/cuore-hello ]] && echo yes || echo no)"
check "directory renamed" 'menu = "cuore-menu"' "$(cat "$repo/default/cuore/menu.jsonc")"
check "old directory gone" "no" "$([[ -e $repo/default/omarchy ]] && echo yes || echo no)"
check "untouched file kept" 'accent = "#88c0d0"' "$(cat "$repo/themes/nord/colors.toml")"
check "kept file not rewritten" "Copyright upstream; Omarchy (MIT)" "$(cat "$repo/NOTICE")"
check "kept pattern not rewritten" "name: check against Omarchy" "$(cat "$repo/.github/workflows/ci.yml")"
check "binary moved, not rewritten" "yes" \
  "$(grep -qa 'omarchy binary' "$repo/default/cuore/icons.ttf" && echo yes || echo no)"
check "git sees renames" "R" "$(git -C "$repo" status --porcelain | awk '$NF == "bin/cuore-hello" {print substr($1,1,1)}')"

# --check reports the hostname left behind, and passes once it's fixed by hand.
set +e
report=$(cd "$repo" && tools/rebrand --check)
status=$?
set -e
check "check fails on a leftover host" "1" "$status"
check "check names the file and line" "pacman.conf:1:Server = https://pkgs.omarchy.org/stable/\$arch" "$report"

printf 'Server = https://geo.mirror.pkgbuild.com/$repo/os/$arch\n' >"$repo/pacman.conf"
set +e
(cd "$repo" && tools/rebrand --check >/dev/null)
status=$?
set -e
check "check passes when clean" "0" "$status"

printf '[Herdr](https://github.com/omacom-io/herdr)\n' >"$repo/plugin.lua"
git -C "$repo" add plugin.lua
set +e
(cd "$repo" && tools/rebrand --check >/dev/null)
status=$?
set -e
check "check accepts allowed third-party addresses" "0" "$status"

printf 'by dhh\n' >"$repo/credits.txt"
git -C "$repo" add credits.txt
set +e
(cd "$repo" && tools/rebrand --check >/dev/null)
status=$?
set -e
check "check catches other brand words" "1" "$status"

set +e
"$REBRAND" --bogus >/dev/null 2>&1
status=$?
set -e
check "unknown option is a usage error" "2" "$status"

if ((failures > 0)); then
  printf '%d rebrand test(s) failed\n' "$failures" >&2
  exit 1
fi
echo "all rebrand tests passed"
