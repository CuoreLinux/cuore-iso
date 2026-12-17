#!/bin/bash
#
# The desktop after a real login (cuore D161): the login screen takes the
# password, Hyprland and the shell start, and the shell logs no QML errors.
# An Arch update that breaks the shell (Qt 6.12 did, cuore D149) fails here
# even though the system itself still boots.

source "$(dirname "$0")/base-test.sh"

log "Booting the installed system"
start_vm_from_base
wait_for_boot "$BOOT_TIMEOUT"
check_desktop success

finish
