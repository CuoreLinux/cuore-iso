#!/usr/bin/env bash
#
# Live ISO entry point on tty1: set up the live VT, run the configurator
# wizard, then hand off to the Python install orchestrator. Mirrors the
# stream/env contract from the previously-working installer:
#   - stdout teed to /var/log/cuore-install.log (CSI-stripped) AND to tty
#   - stderr direct to /dev/tty so gum (which draws its TUI on stderr)
#     renders correctly
#   - CLICOLOR_FORCE/FORCE_COLOR so gum emits ANSI even with stdout piped
#   - COLUMNS/LINES so gum picks up real terminal size
set -euo pipefail

[[ $(tty) == /dev/tty1 ]] || exit 0

export CUORE_MIRROR="$(cat /root/cuore_mirror)"
if [[ -f /root/cuore_iso_ref ]]; then
  export CUORE_ISO_REF="$(cat /root/cuore_iso_ref)"
fi
if [[ -f /usr/share/cuore-iso/package-targets ]]; then
  # shellcheck disable=SC1091
  source /usr/share/cuore-iso/package-targets
  export CUORE_RUNTIME_PACKAGE CUORE_SETTINGS_PACKAGE
fi
export CUORE_PATH=/usr/share/cuore
export CUORE_INSTALL=$CUORE_PATH/install
export CUORE_INSTALL_LOG_FILE=/var/log/cuore-install.log
if [[ -f /usr/share/cuore-iso/install-debug ]]; then
  export CUORE_INSTALL_DEBUG=1
fi

# Cuore's colours on the live console (cuore D128): dark background (0), coral
# (1, the heart in the logo), cream (7, its wordmark and the text) and a dim
# grey (8). The other colours stay as they were for the tools that use them.
# The configurator, the chooser and the progress screens use these four.
set_cuore_colors() {
  echo -en "\e]P01a1817"; echo -en "\e]P1e5677a"; echo -en "\e]P29ece6a"
  echo -en "\e]P3e0af68"; echo -en "\e]P47aa2f7"; echo -en "\e]P5bb9af7"
  echo -en "\e]P67dcfff"; echo -en "\e]P7e6ddcf"; echo -en "\e]P86f6862"
  echo -en "\e]P9e5677a"; echo -en "\e]PA9ece6a"; echo -en "\e]PBe0af68"
  echo -en "\e]PC7aa2f7"; echo -en "\e]PDbb9af7"; echo -en "\e]PE7dcfff"
  echo -en "\e]PFf4efe6"
  echo -en "\033[0m"
  clear
}
set_cuore_colors
export CUORE_CONSOLE_PALETTE=cuore

mkdir -p /var/log
touch "$CUORE_INSTALL_LOG_FILE"

export COLUMNS=$(tput cols)
export LINES=$(tput lines)
exec > >(tee >(sed -u 's/\x1b\[[0-9;?]*[A-Za-z]//g' >>"$CUORE_INSTALL_LOG_FILE") 2>/dev/null) 2>/dev/tty
export CLICOLOR_FORCE=1
export FORCE_COLOR=1

if [[ ${CUORE_INSTALL_DEBUG:-} == "1" ]]; then
  echo "=== Cuore ISO debug build ==="
  [[ -f /usr/share/cuore-iso/build-info ]] && cat /usr/share/cuore-iso/build-info
  pacman -Q cuore-settings cuore-keyring 2>/dev/null || true
  echo "================================"
fi

# Warm the page cache for the bundled packages while the user works through the
# wizard. The install reads ~3GB out of the offline mirror, and pacman consumes
# it at only ~33MB/s, so on media slower than that the install is read-bound and
# every byte cached here is a byte it never waits for. On faster media this costs
# nothing but otherwise-idle bandwidth: the medium is untouched while the user
# types, and the target disk it writes to later is a different device.
#
# Clean page cache only, so the kernel reclaims it under pressure instead of
# OOMing, and a budget so small machines never evict what was just warmed.
# Set CUORE_NO_PREFETCH=1 to A/B the same ISO with this disabled.
warm_offline_mirror() {
  local mirror=/var/cache/cuore/mirror/offline
  local budget_kb spent_kb=0 size_kb path

  [[ ${CUORE_NO_PREFETCH:-} == 1 ]] && return 0
  [[ -d $mirror ]] || return 0

  budget_kb=$(($(awk '/^MemAvailable:/ { print $2 }' /proc/meminfo) / 2))
  ((budget_kb > 262144)) || return 0

  # Largest first: the install reads most of the mirror, so when the budget
  # cannot cover all of it this still front-loads the bytes that dominate.
  while read -r size_kb path; do
    ((spent_kb + size_kb > budget_kb)) && continue
    cat -- "$path" >/dev/null 2>&1 || true
    spent_kb=$((spent_kb + size_kb))
  done < <(du -k "$mirror"/*.pkg.tar.zst 2>/dev/null | sort -rn)
}

warm_offline_mirror &
warm_pid=$!
trap 'kill "$warm_pid" 2>/dev/null' EXIT

cd /root
# Autoinstall: a cidata drive carrying the configurator's own output files
# stands in for the wizard. cuore-cidata-load copies them into /root and
# everything downstream runs the ordinary path against ordinary inputs.
if /usr/local/bin/cuore-cidata-load; then
  echo "Autoinstall configuration found on cidata drive; skipping the configurator."
  export CUORE_UI_INTERACTIVE=no
else
  ./configurator
fi

# The foreground dashboard is now the sole visible install UI owner. It starts
# the actual installer as a non-interactive child, logs child output, waits for
# completion, then renders the final installed-time/reboot prompt itself.
export CUORE_DASHBOARD_TTY="$(tty)"
rm -f /run/cuore-install/state.json
/usr/local/bin/cuore-install-dashboard \
  "$CUORE_INSTALL_LOG_FILE" \
  /run/cuore-install/state.json \
  -- \
  /usr/local/bin/cuore-iso-install \
    --config /root/user_configuration.json \
    --creds /root/user_credentials.json \
    --full-name-file /root/user_full_name.txt \
    --email-file /root/user_email_address.txt \
    --encrypt-file /root/user_encrypt_installation.txt \
    --authorized-keys-file /root/authorized_keys \
    --extras-file /root/user_extras.txt
