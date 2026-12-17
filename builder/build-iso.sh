#!/bin/bash

set -e

CUORE_ISO_REF="${CUORE_ISO_REF:-stable}"
CUORE_MIRROR="${CUORE_MIRROR:-stable}"

# Every channel installs the same package names; development builds differ
# only in their version (cuore-pkgs).
: "${CUORE_RUNTIME_PACKAGE:=cuore}"
: "${CUORE_SETTINGS_PACKAGE:=cuore-settings}"
export CUORE_RUNTIME_PACKAGE CUORE_SETTINGS_PACKAGE

# Packages come from Arch's mirrors and Cuore's own repository only (cuore's
# D61). A local copy of Cuore's signed repository, mounted at /cuore-repo
# (cuore-iso-make --repo), stands in for the published one.
pacman_online=/tmp/pacman-online.conf
cp "/configs/pacman-online-${CUORE_MIRROR}.conf" "$pacman_online"
if [[ -d /cuore-repo ]]; then
  sed -i '/^\[cuore\]/,/^\[/ s|^Server = .*|Server = file:///cuore-repo|' "$pacman_online"
fi

# Packages installed into the Arch container used to build the ISO.
pacman-key --init
pacman --noconfirm -Sy archlinux-keyring
# Full upgrade, not just -Sy: docker never re-pulls :latest once it's cached,
# so this container can be months behind the mirror it installs from. A plain
# -Sy install is then a partial upgrade — new packages linked against a glibc
# the container doesn't have yet.
pacman --noconfirm -Syu archiso git jq grub gettext

# The build runs in a rootless container (cuore's D110), where only the host's
# root could create a device filesystem. pacstrap, which mkarchiso uses to fill
# the live system, mounts one on the new system's /dev; bind-mount the
# container's /dev there instead. This changes the throwaway container only.
if ! grep -qF 'chroot_add_mount udev "$1/dev" -t devtmpfs -o mode=0755,nosuid' /usr/bin/pacstrap; then
  echo "ERROR: pacstrap's /dev mount changed; update builder/build-iso.sh" >&2
  exit 1
fi
sed -i 's|chroot_add_mount udev "$1/dev" -t devtmpfs -o mode=0755,nosuid|chroot_add_mount /dev "$1/dev" --bind|' /usr/bin/pacstrap

# Pre-import Cuore's signing key (so pacman trusts our [cuore] repo during
# the build without keyserver lookups). The fingerprint is the one in cuore's
# default/pacman/signing-key; tests/sources-test.sh checks the two match.
pacman-key --add /builder/cuore.gpg
pacman-key --lsign-key "$(tr -d '[:space:]' </builder/signing-key)"
# A local repository's development key, in this throwaway container only
# (cuore D134); cuore-iso-make mounts it with --repo.
local_repo_key=""
if [[ -f /cuore-repo-key.asc ]]; then
  pacman-key --add /cuore-repo-key.asc
  local_repo_key=$(gpg --homedir "$(mktemp -d)" --show-keys --with-colons /cuore-repo-key.asc | awk -F: '/^fpr/ { print $10; exit }')
  pacman-key --lsign-key "$local_repo_key"
fi

# cuore-keyring is needed inside the offline mirror too.
pacman --config "$pacman_online" --noconfirm -Sy cuore-keyring
pacman-key --populate cuore

# Append the [cuore] repo to the container's /etc/pacman.conf so mkarchiso can
# install cuore-settings into the live system.
if ! grep -q '^\[cuore\]' /etc/pacman.conf; then
  awk '/^\[cuore\]/,/^$/' "$pacman_online" >> /etc/pacman.conf
fi

# Build locations
build_cache_dir=/var/cache
offline_mirror_dir="$build_cache_dir/airootfs/var/cache/cuore/mirror/offline"
mkdir -p "$build_cache_dir" "$offline_mirror_dir"

# Seed from the official Arch releng profile.
cp -r /archiso/configs/releng/* "$build_cache_dir/"
rm "$build_cache_dir/airootfs/etc/motd"

# We rely on the global CDN; drop reflector.
rm -rf "$build_cache_dir/airootfs/etc/systemd/system/multi-user.target.wants/reflector.service"
rm -rf "$build_cache_dir/airootfs/etc/systemd/system/reflector.service.d"
rm -rf "$build_cache_dir/airootfs/etc/xdg/reflector"

# Bring in our archiso profile additions.
cp -r /configs/* "$build_cache_dir/"
# The profile comes from the working tree, where running the tests leaves
# Python bytecode that names the build computer's folders. None of it ships.
find "$build_cache_dir" -depth \( -name __pycache__ -o -name '*.pyc' \) -exec rm -rf {} +
mkdir -p "$build_cache_dir/airootfs/usr/share/cuore-iso"
echo "$CUORE_MIRROR" > "$build_cache_dir/airootfs/root/cuore_mirror"
echo "$CUORE_ISO_REF" > "$build_cache_dir/airootfs/root/cuore_iso_ref"
cat > "$build_cache_dir/airootfs/usr/share/cuore-iso/package-targets" <<EOF
CUORE_RUNTIME_PACKAGE=$CUORE_RUNTIME_PACKAGE
CUORE_SETTINGS_PACKAGE=$CUORE_SETTINGS_PACKAGE
EOF

if [[ ${CUORE_INSTALL_DEBUG:-} == "1" ]]; then
  touch "$build_cache_dir/airootfs/usr/share/cuore-iso/install-debug"
  {
    echo "debug=1"
    echo "built_at=$(date -Is)"
    echo "ref=$CUORE_ISO_REF"
    echo "mirror=$CUORE_MIRROR"
    echo "runtime_package=$CUORE_RUNTIME_PACKAGE"
    echo "settings_package=$CUORE_SETTINGS_PACKAGE"
    if [[ -d /cuore-repo ]]; then
      echo "repo=local"
    fi
  } > "$build_cache_dir/airootfs/usr/share/cuore-iso/build-info"
fi

# Packages installed into the live ISO environment itself (NOT the target system).
# The selected cuore-settings package is needed here so its post_install hook
# drops Cuore's plymouthd.conf into /etc/plymouth before mkarchiso builds the
# live initramfs.
# gettext shows the installer in another language once there are translations
# (cuore D153).
arch_packages=(git gum jq openssl plymouth cuore-keyring "$CUORE_SETTINGS_PACKAGE" lvm2 cryptsetup parted curl gettext)
printf '%s\n' "${arch_packages[@]}" >> "$build_cache_dir/packages.x86_64"

# The live ISO boots Arch's own kernel. Arch dropped the prebuilt broadcom-wl
# on 2026-09-02, but releng still lists it, and as a pacman target the old name
# now fails with "target not found".
sed -i -E '/^broadcom-wl$/d' "$build_cache_dir/packages.x86_64"

# Build the offline mirror: everything pacstrap might want during the target
# install. The package lists and the configurator's setup form come out of the
# Cuore runtime package this ISO bundles, so they always match it.
bootstrap_cache_dir=/tmp/cuore-pkg-bootstrap
rm -rf "$bootstrap_cache_dir" /tmp/offlinedb-bootstrap /tmp/cuore-pkglists
mkdir -p "$bootstrap_cache_dir" /tmp/offlinedb-bootstrap
pacman --config "$pacman_online" --noconfirm -Syw "$CUORE_RUNTIME_PACKAGE" --cachedir "$bootstrap_cache_dir" --dbpath /tmp/offlinedb-bootstrap >/dev/null
cuore_pkg=$(find "$bootstrap_cache_dir" -maxdepth 1 -type f -name "$CUORE_RUNTIME_PACKAGE-*.pkg.tar.zst" | sort | head -1)
if [[ -z $cuore_pkg ]]; then
  echo "ERROR: downloaded package for $CUORE_RUNTIME_PACKAGE not found in $bootstrap_cache_dir" >&2
  exit 1
fi
mkdir -p /tmp/cuore-pkglists
bsdtar -xf "$cuore_pkg" -C /tmp/cuore-pkglists usr/share/cuore/install/cuore-base.packages usr/share/cuore/install/cuore-other.packages
base_pkg_lists=(/tmp/cuore-pkglists/usr/share/cuore/install/cuore-base.packages /tmp/cuore-pkglists/usr/share/cuore/install/cuore-other.packages)
# Extracted on its own, tolerating a miss: bsdtar exits non-zero for a member
# it can't find, so asking for this alongside the package lists would abort the
# build here (set -e) with a bare "Not found in archive" instead of the
# actionable error below.
bsdtar -xf "$cuore_pkg" -C /tmp/cuore-pkglists usr/share/cuore/install/provisioning/setup-form.sh 2>/dev/null || true
setup_form=/tmp/cuore-pkglists/usr/share/cuore/install/provisioning/setup-form.sh

mkdir -p "$build_cache_dir/airootfs/usr/share/cuore-iso"
cp "${base_pkg_lists[0]}" "$build_cache_dir/airootfs/usr/share/cuore-iso/cuore-base.packages"
cp "${base_pkg_lists[1]}" "$build_cache_dir/airootfs/usr/share/cuore-iso/cuore-other.packages"

# The configurator's setup form comes from the runtime this ISO bundles, so the
# installer asks exactly what the installed system expects. Without it the
# configurator would have no prompts at all.
if [[ ! -f $setup_form ]]; then
  echo "ERROR: $CUORE_RUNTIME_PACKAGE does not ship install/provisioning/setup-form.sh" >&2
  echo "       The configurator sources its prompts from that file, so this ISO" >&2
  echo "       would boot into an installer with no questions to ask." >&2
  exit 1
fi
cp "$setup_form" "$build_cache_dir/airootfs/usr/share/cuore-iso/setup-form.sh"

# The chooser screen runs cuore choose on the live system (cuore D120), so the
# live system carries Cuore's own files from the same runtime package: its
# commands and /usr/share/cuore, unpacked under /usr/share/cuore-iso/chooser.
# Not its dependencies (the desktop), its /etc/skel, or its pacman hooks.
chooser_dir="$build_cache_dir/airootfs/usr/share/cuore-iso/chooser"
rm -rf "$chooser_dir" /tmp/cuore-chooser
mkdir -p "$chooser_dir" /tmp/cuore-chooser
bsdtar -xf "$cuore_pkg" -C /tmp/cuore-chooser usr/bin usr/share/cuore
# The catalog and the logo the chooser's screens draw (cuore D128) come with
# the settings package, which cuore depends on, so the download above brought
# it too.
settings_pkg=$(find "$bootstrap_cache_dir" -maxdepth 1 -type f -name "$CUORE_SETTINGS_PACKAGE-[0-9]*.pkg.tar.zst" | sort | head -1)
[[ -n $settings_pkg ]] &&
  bsdtar -xf "$settings_pkg" -C /tmp/cuore-chooser usr/share/cuore/default/cuore/catalog.tsv \
    usr/share/cuore/logo.txt usr/share/cuore/icon.txt 2>/dev/null || true
if [[ ! -x /tmp/cuore-chooser/usr/bin/cuore-choose || ! -f /tmp/cuore-chooser/usr/share/cuore/default/cuore/catalog.tsv ||
  ! -f /tmp/cuore-chooser/usr/share/cuore/logo.txt ]]; then
  echo "ERROR: no cuore-choose in $CUORE_RUNTIME_PACKAGE, or no catalog or logo in $CUORE_SETTINGS_PACKAGE, for the chooser screen" >&2
  exit 1
fi
mv /tmp/cuore-chooser/usr/bin "$chooser_dir/bin"
mv /tmp/cuore-chooser/usr/share/cuore "$chooser_dir/cuore"

# Translations (cuore D153): Cuore's own (the chooser and the shared questions)
# come compiled in its package; the installer's screens are compiled from po/.
locale_dir="$build_cache_dir/airootfs/usr/share/locale"
rm -rf /tmp/cuore-locale
mkdir -p /tmp/cuore-locale "$locale_dir"
bsdtar -xf "$cuore_pkg" -C /tmp/cuore-locale usr/share/locale 2>/dev/null || true
[[ -d /tmp/cuore-locale/usr/share/locale ]] && cp -a /tmp/cuore-locale/usr/share/locale/. "$locale_dir/"
for po in /po/*.po; do
  [[ -f $po ]] || continue
  lang=$(basename "$po" .po)
  mkdir -p "$locale_dir/$lang/LC_MESSAGES"
  msgfmt --check -o "$locale_dir/$lang/LC_MESSAGES/cuore-installer.mo" "$po"
done

# Collect every package we want available in the offline mirror.
declare -a all_packages
mapfile -t all_packages < <(
  {
    cat "$build_cache_dir/packages.x86_64"
    grep -hv '^#\|^$' "${base_pkg_lists[@]}"
    grep -hv '^#\|^$' /builder/archinstall.packages
    # All four terminals the installer offers (cuore D118); one is installed.
    grep -hv '^#\|^$' /builder/terminals.packages
    # Always include the selected Cuore packages so the target install can
    # find the runtime and companion packages in the offline mirror.
    printf '%s\n' "$CUORE_RUNTIME_PACKAGE" "$CUORE_SETTINGS_PACKAGE"
  } | sort -u
)

mkdir -p /tmp/offlinedb
download_offline_packages() {
  pacman --config "$pacman_online" --noconfirm -Syw \
    "${all_packages[@]}" --cachedir "$offline_mirror_dir/" --dbpath /tmp/offlinedb --needed
}

# A repository may occasionally republish a package without changing its
# filename. Pacman detects that the persistent cached copy no longer matches
# the refreshed repository checksum and deletes it, but still fails the
# transaction. Retry once so the now-missing package is downloaded.
if ! download_offline_packages; then
  echo "Offline package download failed; retrying after pacman cleaned invalid cached files..." >&2
  download_offline_packages
fi

# Resolve the exact filenames chosen by the same synced package databases used
# for the download. Pruning by this transaction (rather than merely keeping the
# newest version of every cached package name) removes packages that have left
# the lists or dependency closure, such as an old Electron major version.
if ! resolved_package_files="$(
  pacman --config "$pacman_online" --noconfirm \
    --dbpath /tmp/offlinedb -S --print --print-format '%f' "${all_packages[@]}"
)"; then
  echo "ERROR: could not resolve the package files required by the offline mirror" >&2
  exit 1
fi
mapfile -t required_package_files <<< "$resolved_package_files"

printf '%s\n' "${required_package_files[@]}" |
  bash /builder/prune-offline-mirror.sh "$offline_mirror_dir"

# Rebuild the offline repo db from scratch so size/checksum/depends entries
# always reflect only the package files selected for this build.
rm -f "$offline_mirror_dir"/offline.db* "$offline_mirror_dir"/offline.files*
repo-add "$offline_mirror_dir/offline.db.tar.gz" "$offline_mirror_dir/"*.pkg.tar.zst

# mkarchiso expects the mirror at /var/cache/cuore/mirror/offline inside the
# container (the airootfs path); symlink rather than duplicate.
mkdir -p /var/cache/cuore/mirror
ln -sf "$offline_mirror_dir" /var/cache/cuore/mirror/offline

# Denominator for the install dashboard's progress bar. Resolving the mirror's
# own package lists against the mirror we just indexed, with an empty local db,
# is the question pacstrap asks at install time — same resolver, same repo, same
# lists — so no hand-kept constant can drift.
#
# It over-counts by ~1 in 925: archinstall.packages lists both amd-ucode and
# intel-ucode because the mirror must contain either. phases.py records expected
# and actual in the timing JSON, so growing drift shows up in acceptance runs.
# The early-bootstrap set is already inside this closure, so restating it would
# only add a second list to drift.
resolve_expected_packages() {
  local resolve_root=/tmp/cuore-expected-packages
  local resolved
  local -a targets

  rm -rf "$resolve_root"
  mkdir -p "$resolve_root/var/lib/pacman"

  mapfile -t targets < <(
    {
      grep -hv '^#\|^$' /builder/archinstall.packages
      # Read the shipped copy, which is what _runtime_package_list reads at
      # install time, not the build-time source it came from.
      grep -hv '^#\|^$' \
        "$build_cache_dir/airootfs/usr/share/cuore-iso/cuore-base.packages"
      printf '%s\n' "$CUORE_RUNTIME_PACKAGE" "$CUORE_SETTINGS_PACKAGE"
    } | sort -u
  )

  pacman --config "$build_cache_dir/pacman-offline.conf" \
    --root "$resolve_root" --dbpath "$resolve_root/var/lib/pacman" \
    --noconfirm -Sy >/dev/null || return 1

  # Capture before counting: no pipefail here, so a pacman failure inside a
  # pipeline would become a plausible partial count, which never trips the
  # dashboard's fallback.
  resolved="$(pacman --config "$build_cache_dir/pacman-offline.conf" \
    --root "$resolve_root" --dbpath "$resolve_root/var/lib/pacman" \
    --noconfirm -S --print --print-format '%n' "${targets[@]}")" || return 1

  printf '%s\n' "$resolved" | sort -u | grep -c .
}

# Worth failing the build over: -S --print only aborts when a target is missing
# from the offline repo, which would fail pacstrap the same way. A count that
# merely looks wrong is not — the dashboard falls back without the file.
if ! expected_packages="$(resolve_expected_packages)"; then
  echo "ERROR: could not resolve the target package count from the offline mirror." >&2
  echo "       pacman -S --print aborts the whole transaction if any single target" >&2
  echo "       is missing, so this almost certainly means pacstrap would fail the" >&2
  echo "       same way at install time." >&2
  exit 1
fi
if (( expected_packages < 600 || expected_packages > 2000 )); then
  echo "WARNING: resolved target package count $expected_packages is outside the" >&2
  echo "         expected 600-2000 range; shipping no denominator so the install" >&2
  echo "         dashboard falls back to its time-based curve." >&2
else
  printf '%s\n' "$expected_packages" \
    >"$build_cache_dir/airootfs/usr/share/cuore-iso/expected-packages"
  echo "Target install resolves to $expected_packages packages."
fi

# Live ISO uses the same offline pacman.conf.
cp "$build_cache_dir/pacman-offline.conf" "$build_cache_dir/airootfs/etc/pacman.conf"

# Build the ISO.
mkarchiso -v -w "$build_cache_dir/work/" -o /out/ "$build_cache_dir/"

# What went into it, for cuore-iso-make to say at the end: the Cuore package,
# where it came from and the keys the build trusted. A build from a stale local
# folder otherwise looks like any other.
{
  echo "package=$(basename "$cuore_pkg" .pkg.tar.zst)"
  echo "source=$(sed -n '/^\[cuore\]/,/^\[/ s|^Server = ||p' "$pacman_online" | head -1)"
  echo "release_key=$(tr -d '[:space:]' </builder/signing-key)"
  echo "local_key=$local_repo_key"
} >/out/.build-summary

# Match host UID/GID on output.
if [[ -n $HOST_UID && -n $HOST_GID ]]; then
  chown -R "$HOST_UID:$HOST_GID" /out/
fi
