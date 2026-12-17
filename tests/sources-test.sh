#!/bin/bash
# Checks where the ISO gets its packages and what it talks to (cuore's D61, D107):
# Arch's mirrors and Cuore's signed repository only, Cuore's key, no upstream
# hosts, no third-party repositories, and nothing that runs as root on the host.
# Reads the checkout only; changes nothing.
# Literal $repo and $arch are matched on purpose.
# shellcheck disable=SC2016

set -euo pipefail

ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
cd "$ROOT"
failures=0

git rev-parse --git-dir >/dev/null 2>&1 || {
  echo "tests/sources-test.sh needs a git checkout" >&2
  exit 1
}

ok() { printf 'ok - %s\n' "$1"; }
not_ok() {
  printf 'not ok - %s\n' "$1" >&2
  [[ -n ${2:-} ]] && printf '%s\n' "$2" | sed 's/^/  /' >&2
  failures=$((failures + 1))
}
check() { # description, offending lines (empty means pass)
  if [[ -z $2 ]]; then ok "$1"; else not_ok "$1" "$2"; fi
}

# Tracked files that are ours to judge: not the archiso submodule, and not the
# files that name upstream on purpose.
mapfile -t files < <(git ls-files | grep -vxE 'archiso|NOTICE|UPSTREAM|\.gitleaks\.toml|tests/sources-test.sh')

# 1. The package configurations name only Arch's mirror, Cuore's repository and
#    the ISO's own offline copy.
servers=$(grep -H '^Server *=' configs/pacman-*.conf |
  grep -vE 'Server = (https://geo\.mirror\.pkgbuild\.com/\$repo/os/\$arch|https://github\.com/CuoreLinux/cuore-pkgs/releases/download/(stable|rc|edge)-\$arch|file:///var/cache/cuore/mirror/offline/)$' || true)
check "package servers are Arch's mirror and Cuore's repository" "$servers"

sections=$(grep -H '^\[' configs/pacman-*.conf | grep -vE ':\[(options|core|extra|multilib|cuore|offline)\]$' || true)
check "no third-party package repositories" "$sections"

for channel in stable rc edge; do
  if grep -qx "Server = https://github.com/CuoreLinux/cuore-pkgs/releases/download/$channel-\$arch" "configs/pacman-online-$channel.conf"; then
    ok "the $channel build uses the $channel repository"
  else
    not_ok "the $channel build uses the $channel repository"
  fi
done

# 2. Every web address in what ships or builds the ISO is on a short list of
#    known hosts. (Our own tools and tests name upstream's hosts on purpose.)
mapfile -t shipped < <(printf '%s\n' "${files[@]}" | grep -E '^(configs|builder|bin|test)/|^README\.md$')
allowed='https?://(geo\.mirror\.pkgbuild\.com|mirror\.rackspace\.com/archlinux|github\.com/CuoreLinux\b|gitlab\.archlinux\.org/archlinux/archiso|wiki\.syslinux\.org|www\.memtest\.org|www\.supergrubdisk\.org|10\.0\.2\.2|\$\{pxeserver\})'
urls=$(grep -HnoE 'https?://[^ "'\''<>)`]+' -- "${shipped[@]}" 2>/dev/null | grep -vE "^[^:]+:[0-9]+:$allowed" || true)
check "web addresses are only Arch's, Cuore's and boot-loader documentation" "$urls"

names=$(grep -HniE 'omarchy|omacom|basecamp|\bdhh\b|mact2|nodejs\.org|tailscale' -- "${files[@]}" 2>/dev/null |
  grep -vE '^tests/[a-z-]+-test\.sh:|^tools/(rebrand|upstream-pick):' |
  grep -vE 'tailscale_authkey|Tailscale key on the drive is ignored' || true)
check "no upstream names or removed services" "$names"

# 3. Cuore's key, not upstream's.
fingerprint=$(tr -d '[:space:]' <builder/signing-key)
gnupg=$(mktemp -d)
trap 'rm -rf "$gnupg"' EXIT
key=$(GNUPGHOME=$gnupg gpg --batch --show-keys --with-colons builder/cuore.gpg 2>/dev/null | awk -F: '$1 == "fpr" { print $10; exit }')
check "builder/cuore.gpg is the key named in builder/signing-key" \
  "$([[ -n $key && $key == "$fingerprint" ]] || echo "key $key, signing-key $fingerprint")"
check "upstream's packaging key is gone" \
  "$(grep -HnI '40DFB630FF42BCFFB047046CF0134EE680CAC571' -- "${files[@]}" builder/cuore.gpg || true)"
if [[ -f ../cuore/default/pacman/signing-key ]]; then
  check "the key matches the cuore checkout's" \
    "$(cmp -s builder/signing-key ../cuore/default/pacman/signing-key || echo "builder/signing-key differs from ../cuore/default/pacman/signing-key")"
fi

# 4. Removed: upstream's release tooling, kernels and packages Cuore doesn't ship.
for script in cuore-iso-sign cuore-iso-upload cuore-iso-release cuore-iso-rclone-config; do
  check "no $script" "$([[ -e bin/$script ]] && echo "bin/$script exists")"
done
live=$(grep -E '^arch_packages=' builder/build-iso.sh)
dropped=$(printf '%s\n' "$live" "$(cat builder/archinstall.packages)" | grep -woE 'linux-t2|ttfx|tzupdate|tailscale|cuore-nvim' || true)
check "no T2 kernel, ttfx, tzupdate, Tailscale or Neovim package" "$dropped"
# curl in the live system's package list is a package, not a download (D120).
check "nothing downloaded outside pacman" "$(grep -HnE '\b(curl|wget)\b' builder/*.sh | grep -v ':arch_packages=' || true)"
check "the live system boots Arch's kernel" \
  "$(grep -rHn 'linux-t2' configs/efiboot configs/grub configs/syslinux || true)"

# 5. Nothing runs as root on the host, and nothing installs on it.
check "pacstrap's /dev mount is only changed inside the build container" \
  "$( (grep -q 'sed -i .*/usr/bin/pacstrap$' builder/build-iso.sh && grep -q "pacstrap's /dev mount changed" builder/build-iso.sh) || echo "builder/build-iso.sh")"
check "the build uses no sudo" "$(grep -HnwE 'sudo' bin/cuore-iso-make builder/*.sh || true)"
check "no tool installs packages on the host" "$(grep -HnE '\bcuore-pkg-add\b|pacman +-S' bin/* test/integration || true)"

# 6. Nothing of the build computer ships: the profile is copied from the working
# tree, where the tests leave Python bytecode naming its folders (cuore D195).
check "Python bytecode is removed from the profile before the ISO is made" \
  "$(awk '/cp -r \/configs\/\*/ { copied = 1 } copied && /-name __pycache__ -o -name .\*\.pyc. .* -exec rm -rf/ { found = 1 } END { exit !found }' builder/build-iso.sh || echo "builder/build-iso.sh")"

if ((failures > 0)); then
  printf '%d source check(s) failed\n' "$failures" >&2
  exit 1
fi
echo "all source checks passed"
