#!/bin/bash
#
# The update path (cuore D162): the system this ISO installed is updated with
# `cuore update -y` to a newer Cuore repository, as a user on the previous
# release would be. The update takes a snapshot named after the version it
# leaves, upgrades cuore, runs every pending migration, and after a restart
# the desktop comes up with no shell errors.
#
#   CUORE_INTEGRATION_UPDATE_REPO   folder with the newer signed repository
#                                   (cuore.db); without it this scenario is skipped
#   CUORE_INTEGRATION_UPDATE_VERSION  the cuore version it must end on (optional)
#
# The repository is served from this computer and the guest's [cuore] server
# points at it, so it needs no published repository. It must be
# signed by the key the installed system trusts. For the test only, a sudoers
# file lets the update's sudo calls run without a password; verifypw=any is
# needed too, or the update's `sudo -v` still asks, because the installer's
# own rule for the user wants a password (sudo's default verifypw=all).

UPDATE_REPO=${CUORE_INTEGRATION_UPDATE_REPO:-}
if [[ -z $UPDATE_REPO ]]; then
  printf 'skip - update: no CUORE_INTEGRATION_UPDATE_REPO to update to\n'
  exit 0
fi
[[ -f $UPDATE_REPO/cuore.db ]] || {
  echo "No repository (cuore.db) in $UPDATE_REPO" >&2
  exit 1
}

source "$(dirname "$0")/base-test.sh"

in_guest() { ssh_guest "$1"; }
as_root() { ssh_sudo "$1"; }

log "Booting the installed system"
start_vm_from_base
wait_for_boot "$BOOT_TIMEOUT"

before=$(in_guest cuore-version)
log "Installed: cuore $before"

(cd "$UPDATE_REPO" && exec python3 -m http.server "$HTTP_PORT" --bind 127.0.0.1 >/dev/null 2>&1) &
HTTP_PID=$!
as_root "sed -i '/^\\[cuore\\]/,/^\\[/ s|^Server = .*|Server = http://10.0.2.2:$HTTP_PORT|' /etc/pacman.conf
printf '%s\\n' '$GUEST_USER ALL=(ALL) NOPASSWD: ALL' 'Defaults:$GUEST_USER verifypw=any' >/etc/sudoers.d/zz-update-test
chmod 440 /etc/sudoers.d/zz-update-test"

log "Updating with cuore update -y"
status=0
# A login shell, as in a terminal: systems from before cuore D163 need its
# CUORE_PATH when the update is started over SSH.
in_guest "bash -lc 'timeout 3600 cuore update -y'" >"$RUN_DIR/update.log" 2>&1 || status=$?
kill "$HTTP_PID" 2>/dev/null || true
HTTP_PID=""
check "cuore update finishes without an error" test "$status" -eq 0
tail -n 15 "$RUN_DIR/update.log" | sed 's/^/    /'

after=$(in_guest cuore-version)
log "Updated: cuore $after"
check "cuore is upgraded" test "$after" != "$before"
if [[ -n ${CUORE_INTEGRATION_UPDATE_VERSION:-} ]]; then
  check "cuore is the version updated to" test "${after%-*}" == "$CUORE_INTEGRATION_UPDATE_VERSION"
fi
check "a snapshot named after the version it left was taken first" as_root "snapper -c root list --columns description | grep -qF '$before'"
check "no migration is left pending" in_guest "! cuore-migrate --pending"

log "Restarting"
as_root "systemctl reboot" || true
sleep 15
wait_for_boot "$BOOT_TIMEOUT"
check "the updated version starts" test "$(in_guest cuore-version)" == "$after"
check_desktop updated

finish
