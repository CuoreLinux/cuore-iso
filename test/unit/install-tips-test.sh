#!/bin/bash
#
# The tips the install screen cycles through (cuore D198). Cuore preinstalls no
# apps (cuore D75), so a tip that names an app from the chooser has to say it is
# an extra, or it reads as a promise the installed system doesn't keep.

set -euo pipefail

ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)
DASHBOARD="$ROOT/configs/airootfs/usr/local/bin/cuore-install-dashboard"
CATALOG="$ROOT/../cuore/default/cuore/catalog.tsv"

failures=0
pass() { printf 'ok - %s\n' "$1"; }
fail() {
  printf 'not ok - %s\n' "$1" >&2
  failures=$((failures + 1))
}

mapfile -t tips < <(sed -n '/^tips=(/,/^)/p' "$DASHBOARD" | sed -n 's/^  "\(.*\)"$/\1/p')
((${#tips[@]} >= 10)) && pass "the tips are read (${#tips[@]})" || fail "the tips are read"

# The apps the tips have named; the catalog, when its checkout is here, adds
# every other extra.
apps=("Xournal++" "LocalSend" "Pinta" "Kdenlive" "LibreOffice")
if [[ -f $CATALOG ]]; then
  while IFS=$'\t' read -r _ _ label _; do
    [[ ${#label} -ge 4 ]] && apps+=("$label")
  done < <(grep -v '^#' "$CATALOG")
fi

named=0
for tip in "${tips[@]}"; do
  for app in "${apps[@]}"; do
    [[ $tip =~ (^|[^[:alnum:]])"$app"([^[:alnum:]+]|$) ]] || continue
    named=$((named + 1))
    if [[ $tip == *[Ee]xtra* ]]; then
      pass "the tip naming $app calls it an extra"
    else
      fail "the tip naming $app calls it an extra: $tip"
    fi
  done
done
((named >= 5)) && pass "the check found the apps it knows in the tips" || fail "the check found the apps it knows in the tips"

if printf '%s\n' "${tips[@]}" | grep -q 'Install > Choose Extras'; then
  pass "one tip says where extras are chosen"
else
  fail "one tip says where extras are chosen"
fi

((failures == 0)) || exit 1
