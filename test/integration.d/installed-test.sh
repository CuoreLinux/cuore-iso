#!/bin/bash
#
# The installed system from the cidata answers (cuore D130): what the screens
# would have set is set, only what was chosen is installed, the disk is
# encrypted with LUKS under btrfs and Snapper, Limine boots it, and the login
# screen is never skipped.

source "$(dirname "$0")/base-test.sh"

log "Booting the installed system"
start_vm_from_base
wait_for_boot "$BOOT_TIMEOUT"
capture_console "success-installed-login-screen"

in_guest() { ssh_guest "$1"; }
as_root() { ssh_sudo "$1"; }

check "the computer name is the one given" in_guest "[[ \$(cat /etc/hostname) == $GUEST_HOSTNAME ]]"
check "Cuore stays in English" in_guest "grep -qx 'LANG=en_US.UTF-8' /etc/locale.conf"
check "the formats are the region given" in_guest "grep -qx 'LC_TIME=$GUEST_FORMATS' /etc/locale.conf"
check "the chosen terminal is installed" in_guest "pacman -Q $GUEST_TERMINAL"
for terminal in alacritty foot ghostty kitty; do
  [[ $terminal == "$GUEST_TERMINAL" ]] && continue
  check "no other terminal ($terminal) is installed" in_guest "! pacman -Q $terminal"
done
for app in chromium firefox helix neovim zed; do
  [[ ",$GUEST_EXTRAS," == *",$app,"* ]] && continue
  check "no unchosen extra ($app) is installed" in_guest "! pacman -Q $app"
done
if [[ -n $GUEST_EXTRAS ]]; then
  IFS=',' read -ra extras <<<"$GUEST_EXTRAS"
  for extra in "${extras[@]}"; do
    check "the chosen extra $extra is installed" in_guest "grep -qx $extra ~/.config/cuore/choices"
  done
fi
check "the screenshot editor is Satty" in_guest "pacman -Q satty && ! pacman -Q tensaku"
# The Theme and Text and pointer size screens (cuore D147). The text size is
# applied at the first graphical login, which this test doesn't make.
check "the desktop starts with the theme picked" in_guest "[[ \$(cat ~/.local/state/cuore/current/theme.name) == $GUEST_THEME ]]"
check "the sizes picked are kept for first login" in_guest \
  "grep -qx text_size=$GUEST_TEXT_SIZE ~/.local/state/cuore/install-look && grep -qx pointer_size=$GUEST_POINTER_SIZE ~/.local/state/cuore/install-look"
if [[ $GUEST_POINTER_SIZE == 24 ]]; then
  check "the default pointer size writes nothing" in_guest "[[ ! -e ~/.config/cuore/cursor-size ]]"
else
  check "the pointer size picked is set" in_guest "[[ \$(cat ~/.config/cuore/cursor-size) == $GUEST_POINTER_SIZE ]]"
fi
# A fresh install marks every shipped migration done; run them all again with
# their own markers anyway, as an update would on an older system: none may fail
# or install or remove anything (cuore D137).
check "a fresh install has no pending migrations" in_guest "! cuore-migrate --pending"
check "every migration runs on a fresh install and changes no package" in_guest \
  "pacman -Qq >/tmp/before && CUORE_MIGRATION_STATE=\$(mktemp -d) cuore-migrate </dev/null && pacman -Qq | cmp -s /tmp/before -"

if [[ $ENCRYPT == true ]]; then
  check "the root filesystem is on LUKS" in_guest "lsblk -no FSTYPE /dev/vda2 | grep -qx crypto_LUKS"
fi
check "the root filesystem is btrfs" in_guest "[[ \$(findmnt -no FSTYPE /) == btrfs ]]"
check "home is its own subvolume" in_guest "findmnt -no OPTIONS /home | grep -q 'subvol=/@home'"
check "Snapper has a root configuration" as_root "snapper list-configs | grep -q '^root '"
check "Limine boots it" as_root "ls /boot/EFI/limine/limine_x64.efi"
check "the login screen is never skipped" as_root "! grep -rqs '^\\[Autologin\\]' /etc/sddm.conf.d /etc/sddm.conf"
check "the login screen starts at boot" in_guest "systemctl is-enabled sddm.service"
key=$(ssh_guest "tr -d '[:space:]' </usr/share/cuore/default/pacman/signing-key")
check "pacman trusts the key Cuore names (cuore D134)" as_root "pacman-key --list-keys $key | grep -q 'ultimate\\|full'"
# The install itself comes from the ISO's offline mirror, checked when the ISO
# was built; from then on, Cuore's repository is only used with signatures.
check "updates from Cuore's repository need its signature" as_root "pacman-conf -r cuore Server | grep -q . && ! pacman-conf -r cuore SigLevel | grep -q Never && ! pacman-conf SigLevel | grep -q Never"
log "Cuore's key on this system: $key"
check "nothing in /etc names the project Cuore was forked from" as_root "! grep -rIqi 'omar""chy' /etc"

finish
