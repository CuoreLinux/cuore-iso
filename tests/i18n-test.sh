#!/bin/bash
# Translatable text (cuore D153): the installer passes every message it shows
# through _/_f, and po/cuore-installer.pot lists them all. A line that shows
# English on purpose says so with "# untranslated: <why>"; dry-run notes
# ("[dry] ...") are for developers.

set -euo pipefail

ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
failures=0

pass() { printf 'ok - %s\n' "$1"; }
fail() {
  printf 'not ok - %s\n%s\n' "$1" "${2:-}" >&2
  failures=$((failures + 1))
}

untranslated=$(
  python3 - "$ROOT/configs/airootfs/root/configurator" <<'PY'
import re, sys
shows = re.compile(r'\b(say|screen|step|notice|center_line|abort|disk_step|disk_abort_hook)\s|--(header|placeholder|prompt|affirmative|negative|title)[= ]|\bgum (confirm|style)\b')
literal = re.compile(r'"((?:[^"\\]|\\.)*)"')
expansion = re.compile(r'\$\{[^}]*\}|\$[A-Za-z_][A-Za-z0-9_]*|\$\(\(.*?\)\)')
for path in sys.argv[1:]:
    for number, line in enumerate(open(path), 1):
        if line.lstrip().startswith('#') or '# untranslated:' in line or '[dry]' in line or not shows.search(line):
            continue
        for match in literal.finditer(line):
            text = match.group(1)
            if re.search(r'\$\((_|_f|cuore_t|cuore_tf) $', line[:match.start()]):
                continue
            words = expansion.sub('', text)
            if '$(' in text or not re.search(r'[A-Za-z]{2,}', words):
                continue
            if ' ' in words.strip() or words.strip()[-1:] in '.?!:' or words[:1].isupper():
                print(f'{path}:{number}: {line.strip()}')
PY
)
[[ -z $untranslated ]] || fail "every message the installer shows can be translated" "$untranslated"
[[ -n $untranslated ]] || pass "every message the installer shows can be translated"

if command -v xgettext >/dev/null; then
  if "$ROOT/tools/po-update" --check >/dev/null 2>"${TMPDIR:-/tmp}/po-check.$$"; then
    pass "po/cuore-installer.pot lists every message"
  else
    fail "po/cuore-installer.pot lists every message (run tools/po-update)" "$(cat "${TMPDIR:-/tmp}/po-check.$$")"
  fi
  rm -f "${TMPDIR:-/tmp}/po-check.$$"
else
  printf 'skip - xgettext is missing; po/cuore-installer.pot not checked\n'
fi

((failures == 0)) || exit 1
