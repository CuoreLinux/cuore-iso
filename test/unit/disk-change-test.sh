#!/bin/bash
# Leaving the disk screens without finishing puts back the answers they started
# with, so "Change something" can't hand the summary a new disk with the old
# mode and offsets; and the summary and credentials don't leak or lose the
# password (cuore D190).

set -euo pipefail

ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)
fail() { echo "not ok - $1" >&2; [[ -n ${2:-} ]] && echo "$2" >&2; exit 1; }
pass() { echo "ok - $1"; }
configurator="$ROOT/configs/airootfs/root/configurator"

# The step itself, with the screens faked: the first disk list picks disk B,
# Esc on encryption goes back to the list, and Esc there leaves the step.
step=$(sed -n '/^DISK_ANSWERS=(/,/^}/p' "$configurator")
[[ $step == *"install_disk_step()"* ]] || fail "the disk step was found in the configurator"
result=$(
  CUORE_FORM_BACK=10
  disk=/dev/sda install_target=free_space encrypt_installation=true EFI_START_B=1048576
  calls=0
  disk_form() { ((++calls == 1)) || return 1; disk=/dev/sdb; }
  select_installation() { install_target=full_disk; unset EFI_START_B; needs_mklabel=true; }
  encryption_form() { encrypt_installation=false; return "$CUORE_FORM_BACK"; }
  free_space_layout() { :; }
  eval "$step"
  install_disk_step && status=0 || status=$?
  echo "$status $disk $install_target $encrypt_installation ${EFI_START_B:-unset} ${needs_mklabel:-unset}"
)
[[ $result == "1 /dev/sda free_space true 1048576 unset" ]] ||
  fail "Esc out of the disk screens restores every earlier answer" "$result"

result=$(
  CUORE_FORM_BACK=10
  disk=/dev/sda install_target=free_space encrypt_installation=true
  disk_form() { disk=/dev/sdb; }
  select_installation() { install_target=full_disk; }
  encryption_form() { encrypt_installation=false; }
  free_space_layout() { :; }
  eval "$step"
  install_disk_step
  echo "$disk $install_target $encrypt_installation"
)
[[ $result == "/dev/sdb full_disk false" ]] || fail "a finished disk change is kept" "$result"
pass "a cancelled disk change leaves the earlier disk, mode and encryption"

# The summary is copied into the installed system's log: no password length.
# shellcheck disable=SC2016 # the text searched for is literal
! grep -q '#password' "$configurator" || fail "the summary doesn't show the password's length"
grep -q '"$(_ "Password")" "\*\*\*\*\*\*\*\*"' "$configurator" || fail "the summary masks the password at a fixed width"

# echo -n would swallow a password such as -n or -e.
! grep -q 'echo -n "\$password' "$configurator" || fail "the password is never passed through echo"
[[ $(printf '%s' "-n" | jq -Rsa) == '"-n"' ]] || fail "printf keeps a password that looks like a flag"
pass "the password is masked at a fixed width and written whole"
