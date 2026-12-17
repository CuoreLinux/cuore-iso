#!/bin/bash
# The Wi-Fi helpers behind the "Connect to the internet" screen (cuore D120),
# with fake iw, iwctl and curl on an isolated PATH.

set -euo pipefail

ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
fail() { echo "not ok - $1" >&2; [[ -n ${2:-} ]] && echo "$2" >&2; exit 1; }
pass() { echo "ok - $1"; }

mkdir -p "$tmp/bin"
for tool in bash sed awk cat sleep; do ln -s "$(command -v "$tool")" "$tmp/bin/$tool"; done
cat >"$tmp/bin/iw" <<'FAKE'
#!/bin/bash
[[ -n ${NO_WIFI:-} ]] && exit 0
printf 'phy#0\n\tInterface wlan0\n\t\tifindex 3\n'
FAKE
# What iwd 3 prints, colours and all.
cat >"$tmp/bin/iwctl" <<'FAKE'
#!/bin/bash
printf '%s\n' "$*" >>"$LOG"
if [[ $* == *get-networks* ]]; then
  printf '                               Available networks\n'
  printf -- '--------------------------------------------------------------------------------\n'
  printf '      Network name                      Security            Signal\n'
  printf -- '--------------------------------------------------------------------------------\n'
  printf '  \e[1;90m> \e[0m  Home Net                          psk                 ****\n'
  printf '      Cafe Free                         open                **\e[1;90m**\e[0m\n'
  printf '      Work                              8021x               *\n'
fi
FAKE
cat >"$tmp/bin/curl" <<'FAKE'
#!/bin/bash
[[ -n ${ONLINE:-} ]]
FAKE
chmod +x "$tmp/bin/iw" "$tmp/bin/iwctl" "$tmp/bin/curl"
export LOG=$tmp/log CUORE_WIFI_SCAN_WAIT=0
: >"$LOG"

run() { PATH="$tmp/bin" bash -c "source '$ROOT/configs/airootfs/usr/share/cuore-iso/connect.sh'; $1"; }

[[ $(run 'cuore_wifi_device') == wlan0 ]] || fail "the Wi-Fi interface is found"
[[ -z $(NO_WIFI=1 run 'cuore_wifi_device') ]] || fail "no adapter gives no interface"
pass "the Wi-Fi interface is found, or none"

networks=$(run 'cuore_wifi_networks wlan0')
[[ $networks == $'Home Net|psk|4\nCafe Free|open|4\nWork|8021x|1' ]] ||
  fail "networks are listed with spaces in names, security and signal, colours stripped" "$networks"
grep -qx 'station wlan0 scan' "$LOG" || fail "a scan runs before listing"
pass "iwd's network list is read, colours and the connected marker removed"

: >"$LOG"
run 'cuore_wifi_connect wlan0 "Home Net" psk "secret pass"'
grep -qx -- '--passphrase secret pass station wlan0 connect Home Net' "$LOG" || fail "a protected network gets its password" "$(cat "$LOG")"
: >"$LOG"
run 'cuore_wifi_connect wlan0 "Cafe Free" open'
grep -qx 'station wlan0 connect Cafe Free' "$LOG" || fail "an open network needs no password" "$(cat "$LOG")"
pass "connecting passes the password only when the network needs one"

run 'cuore_online' && fail "offline is offline"
ONLINE=1 run 'cuore_online' || fail "reaching the mirror is online"
ONLINE=1 run 'cuore_wait_online 3' || fail "waiting ends once online"
pass "being online means reaching the mirror the extras come from"
