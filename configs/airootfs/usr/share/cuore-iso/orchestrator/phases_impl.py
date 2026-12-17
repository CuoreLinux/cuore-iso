"""Concrete phase implementations.

Phase ordering (full-disk and protected/pre-mounted):

    prepare_live           → disk cleanup when wiping, load configurator
                             handlers (archinstall patch happens in the
                             wrapper before Python imports it)
    prepare_install_target → verify pre-mounted target/ESP when the JSON uses
                             pre_mounted_config; no-op for full-disk installs
    arch_install_system    → one archinstall flow for partition/mount-or-use,
                             base install, early Cuore packages, Limine setup,
                             useradd, runtime Cuore packages, fstab
    configure_hibernation  → root-owned swap/resume drop-ins
    run_system_finalizer   → arch-chroot root cuore-apply-system, including Snapper
    finalize_limine_boot   → final Limine config/UKI build after hardware drop-ins
    run_chroot_finalizer   → arch-chroot -u user cuore-provision-user
    configure_login        → sddm state; the login screen on every boot
    configure_ssh_access   → authorized_keys for autoinstall; no-op otherwise
    validate_boot          → assert UKI / limine.conf / kernel cmdline are sane
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import textwrap
import time
import uuid
from dataclasses import replace
from pathlib import Path

from . import archinstall_adapter as arch
from .command import capture, capture_identifier, require_text
from .context import InstallContext
from .keyboard import configure_keyboard
from .ui import error, info


# Package targets are written by builder/build-iso.sh. Every channel uses the
# same package names; development builds differ only in their version.
def _iso_ref() -> str:
    if ref := os.environ.get("CUORE_ISO_REF"):
        return ref.strip()

    ref_file = Path("/root/cuore_iso_ref")
    if ref_file.exists():
        try:
            return ref_file.read_text().strip()
        except OSError:
            pass

    return "stable"


def _default_package_targets() -> dict[str, str]:
    return {
        "runtime": "cuore",
        "settings": "cuore-settings",
    }


def _package_targets() -> dict[str, str]:
    targets = _default_package_targets()

    targets_file = Path("/usr/share/cuore-iso/package-targets")
    if targets_file.exists():
        try:
            for raw in targets_file.read_text().splitlines():
                line = raw.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                value = value.strip().strip('"\'')
                match key.strip():
                    case "CUORE_RUNTIME_PACKAGE":
                        targets["runtime"] = value
                    case "CUORE_SETTINGS_PACKAGE":
                        targets["settings"] = value
        except OSError:
            pass

    env_to_key = {
        "CUORE_RUNTIME_PACKAGE": "runtime",
        "CUORE_SETTINGS_PACKAGE": "settings",
    }
    for env_name, key in env_to_key.items():
        if value := os.environ.get(env_name):
            targets[key] = value

    return targets


def _cuore_runtime_package() -> str:
    return _package_targets()["runtime"]


def _cuore_settings_package() -> str:
    return _package_targets()["settings"]


# Packages installed BEFORE useradd. The selected cuore-settings package
# populates /etc/skel so the user's home gets seeded correctly, and
# cuore-settings also ships the limine/snapper configs. Target-side setup
# commands are installed later by the selected Cuore runtime package and
# executed in chroot.
EARLY_BOOTSTRAP_BASE_PACKAGES = [
    "base-devel",
    "git",
    "limine",
    "efibootmgr",
    "cuore-keyring",
]

def _early_bootstrap_packages() -> list[str]:
    return [*EARLY_BOOTSTRAP_BASE_PACKAGES, _cuore_settings_package()]


def _early_packages() -> list[str]:
    return _early_bootstrap_packages()


# ─────────────────────────────────────────────────────────────────────────────
# prepare_live: ready the live ISO for the install — tear down any previous
# holders on the install disk (via the bash helper), then parse the
# configurator output.
#
# The live pacman keyring is deliberately NOT waited on. The offline repo is
# SigLevel = Never (see configs/pacman-offline.conf for why that is required:
# pacstrap verifies against the LIVE GpgDir, so anything short of Never makes
# installs depend on archiso's boot-time pacman-init.service). That service
# (gpg key generation + populating every keyring, Type=oneshot with no start
# timeout) can take minutes on real hardware reading from USB — blocking on
# it here stalled installs at 5% while it ground away in the background, and
# racing it failed pacstrap with "required key missing from keyring".
#
# archinstall is patched in the wrapper (cuore-iso-install) BEFORE Python
# imports it, so no patching happens here.
# ─────────────────────────────────────────────────────────────────────────────

def prepare_live(ctx: InstallContext) -> None:
    if ctx.is_protected:
        info("› protected mode: skipping whole-disk cleanup")
    else:
        disk = _install_disk(ctx)
        if disk:
            info(f"› cleaning up holders on install disk: {disk}")
            subprocess.run(["cuore-iso-cleanup-disk", disk], check=True)

    info("› loading configurator output")
    ctx.state["arch_config_handler"] = arch.load_arch_config(
        ctx.arch_config_path, ctx.creds_path
    )
    ctx.state["mirror_handler"] = arch.make_mirror_handler(offline=True)


def _install_disk(ctx: InstallContext) -> str | None:
    """Return the device path of the disk being wiped, or None for
    pre_mounted / no-wipe configs."""
    config = ctx.user_configuration
    for mod in config.get("disk_config", {}).get("device_modifications", []):
        if mod.get("wipe"):
            return mod.get("device")
    return None


# ─────────────────────────────────────────────────────────────────────────────
# arch_install_system: everything inside a single Installer context manager.
# Reorders guided.py's perform_installation() so early Cuore packages install
# before user creation and before our Cuore-owned Limine setup copies files
# from the target's limine package.
# ─────────────────────────────────────────────────────────────────────────────

def prepare_install_target(ctx: InstallContext) -> None:
    if ctx.is_protected:
        verify_protected_mounts(ctx)


def arch_install_system(ctx: InstallContext) -> None:
    """Install the target system from the archinstall JSON.

    The phase sequence is the same for full-disk and protected installs. The
    JSON decides whether archinstall should create/mount a disk layout or use
    a pre-mounted target, and Cuore derives boot/fstab details from that same
    input.
    """
    handler = ctx.state["arch_config_handler"]
    mirror_handler = ctx.state["mirror_handler"]
    config = handler.config
    pre_mounted = arch.is_pre_mount(config)

    if not pre_mounted:
        info("› partitioning + formatting + encrypting")
        arch.perform_filesystem_operations(config)

    info("› opening installer context")
    with arch.open_installer(config, ctx.target, silent=True) as installer:
        if not pre_mounted:
            installer.mount_ordered_layout()

        arch.sanity_check(installer)

        if not pre_mounted and arch.is_encrypted(config):
            installer.generate_key_files()

        if config.mirror_config:
            installer.set_mirrors(mirror_handler, config.mirror_config, on_target=False)

        _mount_offline_package_cache(ctx)
        _mask_mkinitcpio_pacman_hooks(ctx)
        try:
            info("› installing base system (mkinitcpio deferred to final Limine UKI build)")
            # An empty kb_layout makes archinstall's set_keyboard_language skip
            # booting the target in a container just to run localectl; the
            # keymap is configured offline right after instead.
            kb_layout = config.locale_config.kb_layout if config.locale_config else ""
            installer.minimal_installation(
                optional_repositories=(
                    config.mirror_config.optional_repositories
                    if config.mirror_config else []
                ),
                mkinitcpio=False,
                hostname=config.hostname,
                locale_config=(
                    replace(config.locale_config, kb_layout="")
                    if config.locale_config else None
                ),
                pacman_config=config.pacman_config,
            )

            # Headers are optional kernel dependencies. Install them before any
            # DKMS package so generic installs have them too, and module builds
            # use the target kernel instead of the live ISO's kernel.
            installer.add_additional_packages([f"{kernel}-headers" for kernel in config.kernels])

            if not configure_keyboard(installer.target, kb_layout):
                error(f"Invalid keyboard language specified: {kb_layout}")

            if config.mirror_config:
                installer.set_mirrors(mirror_handler, config.mirror_config, on_target=True)

            if config.swap and config.swap.enabled:
                installer.setup_swap(algo=config.swap.algorithm)
                _drop_archinstall_zram_conf(ctx)

            _install_early_packages(installer)
            _configure_limine_boot(ctx, installer, config)

            info("› creating user (with /etc/skel populated)")
            if config.auth_config and config.auth_config.users:
                installer.create_users(config.auth_config.users)

            if config.app_config:
                info("› installing archinstall application selections")
                arch.install_applications(installer, config)

            info("› installing Cuore runtime + cuore-base.packages")
            installer.add_additional_packages(_runtime_package_list(ctx))

        finally:
            _unmask_mkinitcpio_pacman_hooks(ctx)
            _unmount_offline_package_cache(ctx)

        # Standard arch finishers.
        if config.timezone:
            installer.set_timezone(config.timezone)
        if config.ntp:
            installer.activate_time_synchronization()
        if root := arch.root_user(config):
            installer.set_user_password(root)

        if pre_mounted:
            _write_pre_mounted_fstab(ctx)
        else:
            installer.genfstab()


def _configure_limine_boot(ctx: InstallContext, installer, config) -> None:
    if not arch.bootloader_enabled(config):
        return
    if not arch.is_limine(config):
        raise RuntimeError("Cuore installs only support Limine bootloader setup")

    info("› installing bootloader (Limine)")
    if arch.is_pre_mount(config):
        _install_pre_mounted_limine(ctx)
    else:
        _install_limine_cuore(ctx, installer, config)

    info("› writing Limine config")
    if arch.is_pre_mount(config):
        _write_pre_mounted_limine_defaults(ctx)
    else:
        _write_limine_defaults_from_config(ctx, installer, config)


def _install_limine_cuore(ctx: InstallContext, installer, config) -> None:
    boot_partition = installer._get_boot_partition()
    efi_partition = installer._get_efi_partition()
    root = installer._get_root()

    if boot_partition is None:
        raise RuntimeError(f"Could not detect boot at mountpoint {ctx.target}")
    if root is None:
        raise RuntimeError(f"Could not detect root at mountpoint {ctx.target}")

    bootloader_config = config.bootloader_config
    bootloader_removable = bool(
        getattr(bootloader_config, "removable", False) if bootloader_config else False
    )

    if arch.has_uefi():
        if efi_partition is None:
            raise RuntimeError("Could not detect EFI partition")
        if not efi_partition.mountpoint:
            raise RuntimeError("EFI partition is not mounted")

        _install_limine_efi(
            ctx,
            esp_mount=str(efi_partition.mountpoint),
            disk=arch.parent_device_path(efi_partition.safe_dev_path),
            part=int(efi_partition.partn),
            removable=bootloader_removable,
        )
    else:
        _install_limine_bios(ctx, boot_partition)

    installer._helper_flags["bootloader"] = "limine"


def _install_pre_mounted_limine(ctx: InstallContext) -> None:
    boot = _boot_intent(ctx)
    storage = _storage_intent(ctx)
    esp_device = storage.get("esp_device")
    if not esp_device:
        raise RuntimeError("cuore_install.storage.esp_device missing")

    pre_state = _read_efibootmgr()
    windows_before = _find_label_entries(pre_state["entries"], "Windows")
    disk, part = _split_partition_device(esp_device)
    _install_limine_efi(
        ctx,
        esp_mount=boot["esp_mount"],
        disk=Path(disk),
        part=part,
        esp_path=boot.get("esp_path", "/EFI/limine"),
        efi_binary=boot.get("efi_binary", "limine_x64.efi"),
        pre_state=pre_state,
    )

    post_state = _read_efibootmgr()
    windows_after = _find_label_entries(post_state["entries"], "Windows")
    if windows_before and not windows_after:
        raise RuntimeError("Windows boot entry disappeared during Limine install — aborting")


def _install_limine_efi(
    ctx: InstallContext,
    *,
    esp_mount: str,
    disk: Path,
    part: int,
    removable: bool = False,
    esp_path: str = "/EFI/limine",
    efi_binary: str = "limine_x64.efi",
    pre_state: dict | None = None,
) -> None:
    if removable:
        esp_path = "/EFI/BOOT"
        efi_binary = "BOOTX64.EFI"

    limine_path = ctx.target / "usr" / "share" / "limine"
    source_name = "BOOTX64.EFI"
    target_dir = Path(esp_mount) / esp_path.lstrip("/")
    target_path = target_dir / efi_binary
    _copy_required(limine_path / source_name, ctx.target / target_path.relative_to("/"))

    hook_command = f"/usr/bin/cp /usr/share/limine/{source_name} {target_path}"
    _write_limine_pacman_hook(ctx.target, hook_command)

    loader = "\\" + str(Path(esp_path) / efi_binary).strip("/").replace("/", "\\")
    _register_limine_efi_entry(disk, part, loader, pre_state=pre_state)


def _register_limine_efi_entry(
    disk: Path,
    part: int,
    loader: str,
    *,
    pre_state: dict | None = None,
) -> None:
    pre_state = pre_state or _read_efibootmgr()
    target_uuid, known_uuids = _partition_uuids(disk, part)
    stale_limine = _stale_limine_entries(pre_state["entries"], target_uuid, known_uuids)
    for num in stale_limine:
        subprocess.run(
            ["efibootmgr", "--bootnum", num, "--delete-bootnum"],
            check=False, capture_output=True,
        )

    subprocess.run(
        [
            "efibootmgr",
            "--create",
            "--disk", str(disk),
            "--part", str(part),
            "--label", "Limine",
            "--loader", loader,
            "--unicode",
            "--verbose",
        ],
        check=True,
    )

    post_state = _read_efibootmgr()
    # Another system's Limine entry may have been kept, so the new one is the
    # one that wasn't there before (a deleted number can be handed out again).
    kept = set(pre_state["entries"]) - set(stale_limine)
    new_limine = [
        num for num in _find_label_entries(post_state["entries"], "Limine") if num not in kept
    ]
    if not new_limine:
        raise RuntimeError("efibootmgr --create reported success but no Limine entry found")
    limine_num = new_limine[0]

    keep = [
        num
        for num in pre_state["order"]
        if num not in stale_limine
        and num != limine_num
        and num in pre_state["entries"]
    ]
    subprocess.run(
        ["efibootmgr", "--bootorder", ",".join([limine_num, *keep])],
        check=True, capture_output=True,
    )


def _install_limine_bios(ctx: InstallContext, boot_partition) -> None:
    boot_limine_path = ctx.target / "boot" / "limine"
    boot_limine_path.mkdir(parents=True, exist_ok=True)

    parent_dev_path = arch.parent_device_path(boot_partition.safe_dev_path)
    if unique_path := arch.unique_device_path(parent_dev_path):
        parent_dev_path = unique_path

    limine_path = ctx.target / "usr" / "share" / "limine"
    _copy_required(limine_path / "limine-bios.sys", boot_limine_path / "limine-bios.sys")
    subprocess.run(
        ["arch-chroot", str(ctx.target), "limine", "bios-install", str(parent_dev_path)],
        check=True,
    )
    hook_command = (
        f"/usr/bin/limine bios-install {parent_dev_path} && "
        "/usr/bin/cp /usr/share/limine/limine-bios.sys /boot/limine/"
    )
    _write_limine_pacman_hook(ctx.target, hook_command)


def _copy_required(src: Path, dst: Path) -> None:
    if not src.exists():
        raise RuntimeError(f"Required Limine file missing: {src}")
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)


def _write_limine_pacman_hook(target: Path, hook_command: str) -> None:
    hook_contents = textwrap.dedent(
        f"""\
        [Trigger]
        Operation = Upgrade
        Type = Package
        Target = limine

        [Action]
        Description = Deploying Cuore Limine after upgrade...
        When = PostTransaction
        Exec = /bin/sh -c "{hook_command}"
        """
    )
    hooks_dir = target / "etc" / "pacman.d" / "hooks"
    hooks_dir.mkdir(parents=True, exist_ok=True)
    (hooks_dir / "99-cuore-limine.hook").write_text(hook_contents)


def _write_limine_defaults_from_config(ctx: InstallContext, installer, config) -> None:
    if not arch.is_limine(config):
        return

    root = installer._get_root()
    if root is None:
        raise RuntimeError(f"Could not detect root at mountpoint {ctx.target}")

    cmdline = " ".join(installer._get_kernel_params(root))
    _write_limine_defaults(ctx, cmdline, esp_mount=_installer_esp_mount(installer))


def _write_limine_defaults(
    ctx: InstallContext,
    cmdline: str,
    *,
    esp_mount: str,
    enable_fallback: bool | None = None,
) -> None:
    if not cmdline.strip():
        raise RuntimeError("Could not compute kernel cmdline from install config")
    if "root=" not in cmdline:
        raise RuntimeError(f"Computed cmdline has no root=: {cmdline!r}")

    default_text = _limine_template(ctx, "default.conf").read_text()
    default_text = default_text.replace("@@CMDLINE@@", cmdline)
    default_text = re.sub(r'^ESP_PATH=.*$', f'ESP_PATH="{esp_mount}"', default_text, flags=re.MULTILINE)
    if enable_fallback is not None:
        default_text = default_text.rstrip() + f"\nENABLE_LIMINE_FALLBACK={'yes' if enable_fallback else 'no'}\n"
    if not arch.has_uefi():
        default_text = default_text.rstrip() + "\nENABLE_UKI=no\nENABLE_LIMINE_FALLBACK=no\n"

    default_limine = ctx.target / "etc" / "default" / "limine"
    default_limine.parent.mkdir(parents=True, exist_ok=True)
    default_limine.write_text(default_text)

    kernel_cmdline = ctx.target / "etc" / "kernel" / "cmdline"
    kernel_cmdline.parent.mkdir(parents=True, exist_ok=True)
    kernel_cmdline.write_text(cmdline + "\n")

    limine_conf = ctx.target / esp_mount.lstrip("/") / "limine.conf"
    limine_conf.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(_limine_template(ctx, "limine.conf"), limine_conf)


def _installer_esp_mount(installer) -> str:
    if efi_partition := installer._get_efi_partition():
        if efi_partition.mountpoint:
            return str(efi_partition.mountpoint)
    return "/boot"



def _limine_template(ctx: InstallContext, filename: str) -> Path:
    candidates = [
        ctx.target / "usr" / "share" / "cuore" / "install" / "assets" / "limine" / filename,
        ctx.target / "usr" / "share" / "cuore" / "default" / "limine" / filename,
        ctx.cuore_path / "install" / "assets" / "limine" / filename,
        ctx.cuore_path / "default" / "limine" / filename,
    ]
    for candidate in candidates:
        if candidate.exists():
            return candidate
    searched = "\n  ".join(str(p) for p in candidates)
    raise RuntimeError(f"Limine template {filename} not found. Searched:\n  {searched}")


DEFERRED_BOOT_HOOKS = (
    "60-mkinitcpio-remove.hook",
    "60-limine-mkinitcpio-remove-pre.hook",
    "80-limine-efi-deploy.hook",
    "90-limine-mkinitcpio-remove-post.hook",
    "90-mkinitcpio-install.hook",
)

# Inside the target chroot, only the install hook is worth deferring.
# limine-entry-tool's 90-mkinitcpio-install.hook triggers on usr/lib/firmware/*,
# usr/src/*/dkms.conf and usr/lib/modules/*/pkgbase, and anything but a
# usr/lib/modules path makes it rebuild the initramfs and UKI for EVERY
# installed kernel. cuore-apply-system's hardware scripts routinely install
# such packages (sof-firmware on Intel audio, nvidia-open-dkms, linux-ptl on
# Panther Lake), so the phase can pay for several full UKI
# builds. finalize_limine_boot runs limine-update right after, which pipes
# "rebuild" into the same script and rebuilds every kernel unconditionally —
# those mid-phase builds are always thrown away, and are stale anyway (nvidia.sh
# writes its mkinitcpio drop-in after installing the driver).
#
# The kernel-removal hooks stay live: they only prune Limine entries, which is
# exactly what ptl-kernel.sh's "pacman -Rdd linux" needs.
TARGET_DEFERRED_BOOT_HOOKS = ("90-mkinitcpio-install.hook",)


def _drop_archinstall_zram_conf(ctx: InstallContext) -> None:
    """Remove the zram-generator.conf archinstall's setup_swap writes directly.

    cuore-settings ships the tuning as a vendor drop-in at
    /usr/lib/systemd/zram-generator.conf.d/90-cuore.conf, which outranks the
    main config file. setup_swap's generic /etc copy decides nothing and only
    implies /etc is where zram gets configured, so drop it — we still want the
    zram-generator package and service that setup_swap installs.
    """
    zram_conf = ctx.target / "etc" / "systemd" / "zram-generator.conf"
    zram_conf.unlink(missing_ok=True)


def _install_early_packages(installer) -> None:
    # Upstream also installed its Neovim package here, with LuaRocks first;
    # Cuore has no Neovim package (cuore D107).
    bootstrap_packages = _early_bootstrap_packages()

    info(f"› installing early Cuore packages: {', '.join(bootstrap_packages)}")
    installer.add_additional_packages(bootstrap_packages)


def _mount_offline_package_cache(ctx: InstallContext) -> None:
    """Let pacstrap consume bundled packages without copying them first.

    Pacstrap always points pacman's CacheDir inside the target. Without this
    bind mount, pacman copies every package from the ISO's file:// repository
    into that cache and then extracts it, duplicating several GiB of I/O.
    Mount the already-populated offline repository at the target cache for the
    duration of package installation. It is unmounted before genfstab so the
    live-only bind can never leak into the installed system's fstab.
    """
    source = Path("/var/cache/cuore/mirror/offline")
    target = ctx.target / "var" / "cache" / "pacman" / "pkg"
    if not source.is_dir():
        raise RuntimeError(f"offline package cache missing: {source}")

    target.mkdir(parents=True, exist_ok=True)
    subprocess.run(["mount", "--bind", str(source), str(target)], check=True)
    ctx.state.setdefault("bind_mounts", []).append(str(target))


def _unmount_offline_package_cache(ctx: InstallContext) -> None:
    target = str(ctx.target / "var" / "cache" / "pacman" / "pkg")
    subprocess.run(["umount", target], check=True)
    try:
        ctx.state.get("bind_mounts", []).remove(target)
    except ValueError:
        pass


def _is_devnull_symlink(path: Path) -> bool:
    try:
        return path.is_symlink() and path.readlink() == Path("/dev/null")
    except OSError:
        return False


def _mask_mkinitcpio_pacman_hooks(
    ctx: InstallContext,
    root: Path = Path("/"),
    names: tuple[str, ...] = DEFERRED_BOOT_HOOKS,
) -> None:
    """Temporarily suppress boot-image pacman hooks around a package install.

    With the default root this masks the LIVE hook dir, which is what pacstrap
    reads: pacstrap uses the live system's /etc/pacman.conf, and pacman.conf(5)
    notes that HookDir is absolute and the target root is not prepended, so
    target-side /mnt/etc/pacman.d/hooks masks do not override target
    /usr/share/libalpm hooks during installation. The target's real hooks still
    get installed and become active after reboot.

    Passing ctx.target masks the same way inside the target, for pacman runs
    that happen under arch-chroot (see TARGET_DEFERRED_BOOT_HOOKS).
    """
    hooks_dir = root / "etc/pacman.d/hooks"
    hooks_dir.mkdir(parents=True, exist_ok=True)
    for name in names:
        path = hooks_dir / name
        backup = hooks_dir / f"{name}.cuore-backup"
        if _is_devnull_symlink(path):
            continue
        if path.exists() or path.is_symlink():
            backup.unlink(missing_ok=True)
            path.rename(backup)
        path.symlink_to("/dev/null")


def _unmask_mkinitcpio_pacman_hooks(
    ctx: InstallContext,
    root: Path = Path("/"),
    names: tuple[str, ...] = DEFERRED_BOOT_HOOKS,
) -> None:
    hooks_dir = root / "etc/pacman.d/hooks"
    for name in names:
        path = hooks_dir / name
        backup = hooks_dir / f"{name}.cuore-backup"
        try:
            if _is_devnull_symlink(path):
                path.unlink()
            if backup.exists() or backup.is_symlink():
                backup.rename(path)
        except OSError as exc:
            info(f"warning: failed to restore pacman hook mask for {name}: {exc}")


# The terminals the configurator offers (cuore D118); their packages are in the
# offline mirror (builder/terminals.packages).
TERMINALS = ("alacritty", "foot", "ghostty", "kitty")


def _chosen_terminal(ctx: InstallContext) -> str | None:
    """The terminal the user picked, or None: an autoinstall drive may name
    none, and then none is installed."""
    terminal = str(ctx.cuore_install.get("terminal") or "").strip()
    if not terminal:
        return None
    if terminal not in TERMINALS:
        raise RuntimeError(f"not a terminal Cuore offers: {terminal!r}")
    return terminal


def _runtime_package_list(ctx: InstallContext) -> list[str]:
    """Selected Cuore runtime package + every package in the ISO-bundled
    base package list that isn't already installed early, and the terminal
    the user picked."""
    base_pkgs_file = Path("/usr/share/cuore-iso/cuore-base.packages")
    pkgs = [_cuore_runtime_package()]
    already_installed = set(_early_packages()) | {
        _cuore_runtime_package(),
        _cuore_settings_package(),
        "cuore",
        "cuore-settings",
    }
    for raw in base_pkgs_file.read_text().splitlines():
        s = raw.strip()
        if not s or s.startswith("#"):
            continue
        if s not in already_installed and s not in pkgs:
            pkgs.append(s)
    terminal = _chosen_terminal(ctx)
    if terminal and terminal not in pkgs:
        pkgs.append(terminal)
    return pkgs


# ─────────────────────────────────────────────────────────────────────────────
# Install intent helpers: normalize the Cuore-specific part of the
# configurator JSON so full-disk and pre-mounted installs feed the same boot
# and target setup code.
# ─────────────────────────────────────────────────────────────────────────────

def _boot_intent(ctx: InstallContext) -> dict:
    boot = dict(ctx.cuore_install.get("boot") or {})
    boot.setdefault("esp_mount", "/boot")
    boot.setdefault("esp_path", "/EFI/limine")
    boot.setdefault("efi_binary", "limine_x64.efi")
    boot.setdefault("enable_fallback", not ctx.is_protected)
    return boot


def _storage_intent(ctx: InstallContext) -> dict:
    return dict(ctx.cuore_install.get("storage") or {})


def verify_protected_mounts(ctx: InstallContext) -> None:
    target = ctx.target
    boot = _boot_intent(ctx)
    storage = _storage_intent(ctx)

    # Devices before the mountpoint: when the configurator hands over paths for
    # partitions that do not exist, "root_device /dev/nvme0n1p12 does not
    # exist" is diagnosable from the log alone, where "/mnt is not a
    # mountpoint" sends everyone looking at the mount instead of the paths.
    for key in ("esp_device", "root_device"):
        device = storage.get(key)
        if not device:
            raise RuntimeError(f"protected mode: cuore_install.storage.{key} missing")
        if not Path(device).exists():
            raise RuntimeError(f"protected mode: {key} {device} does not exist")

    if not _is_mountpoint(target):
        raise RuntimeError(f"protected mode: {target} is not a mountpoint")

    esp_mp = target / boot["esp_mount"].lstrip("/")
    if not _is_mountpoint(esp_mp):
        esp_dev = storage["esp_device"]
        info(f"› remounting protected ESP {esp_dev} at {esp_mp}")
        esp_mp.mkdir(parents=True, exist_ok=True)
        subprocess.run(["mount", esp_dev, str(esp_mp)], check=True)

    info(f"› protected target verified: kernel={storage.get('kernel', 'linux')} esp={boot['esp_mount']}")


def _is_mountpoint(path: Path) -> bool:
    res = capture(["findmnt", "-rn", str(path)])
    return res.returncode == 0 and bool(res.stdout.strip())


# ── pre-mounted fstab / crypttab / cmdline ───────────────────────────────────

def _btrfs_root_device(ctx: InstallContext) -> str:
    storage = _storage_intent(ctx)
    if storage.get("luks_uuid"):
        return storage.get("root_mapper") or "/dev/mapper/cuore_root"
    return storage["root_device"]


def _blkid_uuid(device: str) -> str:
    uuid = capture_identifier(
        ["blkid", "-s", "UUID", "-o", "value", device], f"the UUID of {device}"
    )
    if not uuid:
        raise RuntimeError(f"blkid returned no UUID for {device}")
    return uuid


def _esp_device(ctx: InstallContext) -> str:
    storage = _storage_intent(ctx)
    if esp_device := storage.get("esp_device"):
        return esp_device

    boot = _boot_intent(ctx)
    esp_mp = ctx.target / boot["esp_mount"].lstrip("/")
    dev = capture_identifier(
        ["findmnt", "-n", "-o", "SOURCE", str(esp_mp)], f"the ESP device at {esp_mp}"
    )
    if not dev:
        raise RuntimeError(f"could not resolve ESP device at {esp_mp}")
    return dev


def _write_pre_mounted_fstab(ctx: InstallContext) -> None:
    boot = _boot_intent(ctx)
    btrfs_dev = _btrfs_root_device(ctx)
    btrfs_uuid = _blkid_uuid(btrfs_dev)
    esp_uuid = _blkid_uuid(_esp_device(ctx))
    esp_mount = boot["esp_mount"]

    btrfs_opts = "noatime,compress=zstd,subvol="
    lines = [
        "# /etc/fstab — generated by Cuore ISO",
        "# <device>  <mount>  <fs>  <options>  <dump>  <pass>",
        f"UUID={btrfs_uuid}  /                      btrfs  {btrfs_opts}@       0 0",
        f"UUID={btrfs_uuid}  /home                  btrfs  {btrfs_opts}@home   0 0",
        f"UUID={btrfs_uuid}  /var/log               btrfs  {btrfs_opts}@log    0 0",
        f"UUID={btrfs_uuid}  /var/cache/pacman/pkg  btrfs  {btrfs_opts}@pkg    0 0",
        f"UUID={esp_uuid}  {esp_mount}                   vfat   umask=0077              0 2",
        "",
    ]
    (ctx.target / "etc" / "fstab").write_text("\n".join(lines))


def _write_pre_mounted_crypttab(ctx: InstallContext) -> None:
    storage = _storage_intent(ctx)
    luks_uuid = storage.get("luks_uuid")
    if not luks_uuid:
        return
    crypttab = ctx.target / "etc" / "crypttab.initramfs"
    crypttab.write_text(f"cuore_root  UUID={luks_uuid}  none  luks,discard\n")


def _build_pre_mounted_cmdline(ctx: InstallContext, btrfs_uuid: str) -> str:
    storage = _storage_intent(ctx)
    if storage.get("luks_uuid"):
        root_mapper = storage.get("root_mapper") or "/dev/mapper/cuore_root"
        return (
            f"cryptdevice=UUID={storage['luks_uuid']}:cuore_root "
            f"root={root_mapper} zswap.enabled=0 "
            "rootflags=subvol=@ rw rootfstype=btrfs"
        )
    return (
        f"root=UUID={btrfs_uuid} zswap.enabled=0 "
        "rootflags=subvol=@ rw rootfstype=btrfs"
    )


def _write_pre_mounted_limine_defaults(ctx: InstallContext) -> None:
    boot = _boot_intent(ctx)
    btrfs_uuid = _blkid_uuid(_btrfs_root_device(ctx))
    cmdline = _build_pre_mounted_cmdline(ctx, btrfs_uuid)

    _write_pre_mounted_crypttab(ctx)
    _write_limine_defaults(
        ctx,
        cmdline,
        esp_mount=boot["esp_mount"],
        enable_fallback=bool(boot.get("enable_fallback")),
    )


# ── efibootmgr ───────────────────────────────────────────────────────────────

_BOOT_ENTRY_RE = re.compile(r"^Boot([0-9A-Fa-f]{4})\*?\s+(.*)$")
_BOOT_ORDER_RE = re.compile(r"^BootOrder:\s*(.*)$")


def _read_efibootmgr() -> dict:
    res = capture(["efibootmgr"], check=True)
    entries: dict[str, str] = {}
    order: list[str] = []
    for line in res.stdout.splitlines():
        m = _BOOT_ENTRY_RE.match(line)
        if m:
            entries[m.group(1).upper()] = m.group(2).strip()
            continue
        m = _BOOT_ORDER_RE.match(line)
        if m:
            order = [n.strip().upper() for n in m.group(1).split(",") if n.strip()]
    return {"entries": entries, "order": order, "raw": res.stdout}


def _find_label_entries(entries: dict[str, str], needle: str) -> list[str]:
    return [num for num, label in entries.items() if needle.lower() in label.lower()]


def _partition_uuids(disk: Path, part: int) -> tuple[str, set[str]]:
    """The PARTUUID of partition `part` on `disk`, and every PARTUUID attached."""
    target = ""
    for line in capture(["lsblk", "-nro", "PARTN,PARTUUID", str(disk)]).stdout.splitlines():
        fields = line.split()
        if len(fields) == 2 and fields[0] == str(part):
            target = fields[1].lower()
    known = {
        line.strip().lower()
        for line in capture(["lsblk", "-nro", "PARTUUID"]).stdout.splitlines()
        if line.strip()
    }
    return target, known


def _stale_limine_entries(entries: dict[str, str], target_uuid: str, known_uuids: set[str]) -> list[str]:
    """Limine boot entries this install replaces.

    An entry is stale when it points at the partition being installed to, or at
    a partition that no longer exists (the disk was just wiped). An entry on
    another partition that is still there belongs to another system installed
    beside this one, and stays. When the partition can't be identified, every
    Limine entry counts as stale, as before.
    """
    labelled = _find_label_entries(entries, "Limine")
    if not target_uuid:
        return labelled
    stale = []
    for num in labelled:
        text = entries[num].lower()
        elsewhere = any(uuid in text for uuid in known_uuids if uuid != target_uuid)
        if target_uuid in text or not elsewhere:
            stale.append(num)
    return stale


def _split_partition_device(part_dev: str) -> tuple[str, int]:
    parent = capture_identifier(
        ["lsblk", "-ndo", "PKNAME", part_dev], f"the parent disk of {part_dev}"
    )
    if not parent:
        raise RuntimeError(f"could not find parent disk for {part_dev}")
    part_num = capture_identifier(
        ["lsblk", "-ndo", "PARTN", part_dev], f"the partition number of {part_dev}"
    )
    if not part_num:
        raise RuntimeError(f"could not find partition number for {part_dev}")
    return f"/dev/{parent}", int(part_num)


def configure_hibernation(ctx: InstallContext) -> None:
    """Configure swap/resume in the target as root before user setup.

    Hibernation is system boot configuration, not per-user setup. The final
    Limine UKI build still happens later in finalize_limine_boot after this
    writes the resume hook and kernel cmdline drop-in.
    """
    setup = ctx.target / "usr" / "bin" / "cuore-hibernation-setup"
    if not setup.exists():
        _debug_log(ctx, "skipping hibernation: /usr/bin/cuore-hibernation-setup is not installed")
        return

    subprocess.run([
        "arch-chroot", str(ctx.target),
        "env",
        "CUORE_PATH=/usr/share/cuore",
        "CUORE_INSTALL_LOG_FILE=/var/log/cuore-install.log",
        "/usr/bin/cuore-hibernation-setup", "--force", "--no-rebuild",
    ], check=True)


def _install_debug_enabled() -> bool:
    return os.environ.get("CUORE_INSTALL_DEBUG") == "1" or Path("/usr/share/cuore-iso/install-debug").exists()


def _debug_log(ctx: InstallContext, message: str) -> None:
    if not _install_debug_enabled():
        return
    ctx.log_path.parent.mkdir(parents=True, exist_ok=True)
    with ctx.log_path.open("a", encoding="utf-8") as log:
        log.write(f"[install-debug] {message}\n")


def _debug_dump_file(ctx: InstallContext, path: Path, max_lines: int = 120) -> None:
    if not _install_debug_enabled():
        return
    try:
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        _debug_log(ctx, f"dumping {path} sha256={digest}")
        with ctx.log_path.open("a", encoding="utf-8") as log:
            for line_no, line in enumerate(path.read_text(errors="replace").splitlines(), start=1):
                if line_no > max_lines:
                    log.write(f"[install-debug] ... truncated after {max_lines} lines ...\n")
                    break
                log.write(f"[install-debug] {path}:{line_no}: {line}\n")
    except OSError as exc:
        _debug_log(ctx, f"unable to dump {path}: {exc}")


def _debug_run(ctx: InstallContext, cmd: list[str]) -> None:
    if not _install_debug_enabled():
        return
    _debug_log(ctx, "+ " + " ".join(cmd))
    proc = capture(cmd)
    if proc.stdout:
        with ctx.log_path.open("a", encoding="utf-8") as log:
            for line in proc.stdout.splitlines():
                log.write(f"[install-debug] stdout: {line}\n")
    if proc.stderr:
        with ctx.log_path.open("a", encoding="utf-8") as log:
            for line in proc.stderr.splitlines():
                log.write(f"[install-debug] stderr: {line}\n")
    _debug_log(ctx, f"exit {proc.returncode}: " + " ".join(cmd))


# ─────────────────────────────────────────────────────────────────────────────
# Target setup phases:
#  1. point the target at the offline pacman.conf
#  2. bind-mount the offline mirror into /mnt for target pacman
#  3. arch-chroot as root → cuore-apply-system --first-install
#  4. arch-chroot as user → cuore-provision-user --first-install
# ─────────────────────────────────────────────────────────────────────────────

def _prepare_target_setup(ctx: InstallContext) -> None:
    if ctx.state.get("target_setup_prepared"):
        return

    shutil.copy("/etc/pacman.conf", str(ctx.target / "etc" / "pacman.conf"))

    bind_mounts = [
        ("/var/cache/cuore/mirror/offline", "/var/cache/cuore/mirror/offline"),
    ]
    ctx.state.setdefault("bind_mounts", [])
    mounted = set(ctx.state["bind_mounts"])
    for src, dst in bind_mounts:
        target_dst = ctx.target / dst.lstrip("/")
        target_dst.mkdir(parents=True, exist_ok=True)
        if str(target_dst) not in mounted:
            subprocess.run(["mount", "--bind", src, str(target_dst)], check=True)
            ctx.state["bind_mounts"].append(str(target_dst))
            mounted.add(str(target_dst))

    ctx.state["target_setup_prepared"] = True


def _ensure_finalizer_log_started(ctx: InstallContext) -> tuple[str, int]:
    if "cuore_start_time" not in ctx.state:
        ctx.state["cuore_start_epoch"] = int(time.time())
        ctx.state["cuore_start_time"] = time.strftime("%Y-%m-%d %H:%M:%S")

    ctx.log_path.parent.mkdir(parents=True, exist_ok=True)
    ctx.log_path.touch(exist_ok=True)
    ctx.log_path.chmod(0o666)

    if not ctx.state.get("cuore_finalizer_header_written"):
        with ctx.log_path.open("a", encoding="utf-8") as log:
            log.write(f"=== Cuore Target Setup Started: {ctx.state['cuore_start_time']} ===\n")
        ctx.state["cuore_finalizer_header_written"] = True

    return ctx.state["cuore_start_time"], ctx.state["cuore_start_epoch"]


def _target_user_env(ctx: InstallContext, user: str) -> list[str]:
    home = f"/home/{user}"
    shell = "/bin/bash"
    passwd = ctx.target / "etc" / "passwd"

    try:
        for line in passwd.read_text(errors="ignore").splitlines():
            fields = line.split(":")
            if len(fields) >= 7 and fields[0] == user:
                home = fields[5] or home
                shell = fields[6] or shell
                break
    except OSError:
        pass

    return [
        f"HOME={home}",
        f"USER={user}",
        f"LOGNAME={user}",
        f"SHELL={shell}",
    ]


def _run_target_setup_command(ctx: InstallContext, cmd: list[str], *, user: str | None = None) -> None:
    _prepare_target_setup(ctx)
    cuore_start_time, cuore_start_epoch = _ensure_finalizer_log_started(ctx)

    target_log = ctx.target / "var" / "log" / "cuore-install.log"
    target_log.parent.mkdir(parents=True, exist_ok=True)
    target_log.touch(exist_ok=True)
    target_log.chmod(0o666)

    log_bind_mounted = False
    try:
        subprocess.run(["mount", "--bind", str(ctx.log_path), str(target_log)], check=True)
        log_bind_mounted = True
    except subprocess.CalledProcessError as exc:
        with ctx.log_path.open("a", encoding="utf-8") as log:
            log.write(f"[orchestrator] WARNING: failed to bind unified setup log: {exc}\n")

    mirror_channel = _read_cuore_mirror()
    env_extras = [
        "CUORE_PATH=/usr/share/cuore",
        "CUORE_INSTALL=/usr/share/cuore/install",
        f"CUORE_INSTALL_USER={ctx.username}",
        f"CUORE_START_TIME={cuore_start_time}",
        f"CUORE_START_EPOCH={cuore_start_epoch}",
        f"CUORE_USER_NAME={ctx.full_name}",
        f"CUORE_USER_EMAIL={ctx.email}",
        f"CUORE_MIRROR={mirror_channel}",
        f"CUORE_ISO_REF={_iso_ref()}",
        f"CUORE_RUNTIME_PACKAGE={_cuore_runtime_package()}",
        f"CUORE_SETTINGS_PACKAGE={_cuore_settings_package()}",
        "CUORE_INSTALL_LOG_FILE=/var/log/cuore-install.log",
        "CUORE_LOG_TO_STDOUT=1",
    ]
    if _install_debug_enabled():
        env_extras.append("CUORE_INSTALL_DEBUG=1")
        _debug_log(ctx, "running target setup command: " + " ".join(cmd))

    chroot_cmd = ["arch-chroot"]
    if user:
        chroot_cmd += ["-u", user]
        env_extras.extend(_target_user_env(ctx, user))
    chroot_cmd += [str(ctx.target), "env", "--unset=XDG_RUNTIME_DIR", *env_extras, *cmd]

    try:
        subprocess.run(chroot_cmd, check=True)
    finally:
        if log_bind_mounted:
            subprocess.run(["umount", str(target_log)], check=False, capture_output=True)
            try:
                shutil.copy2(ctx.log_path, target_log)
                target_log.chmod(0o644)
            except OSError:
                pass
        else:
            try:
                with ctx.log_path.open("a", encoding="utf-8") as live_log:
                    live_log.write("\n=== Target setup log ===\n")
                    live_log.write(target_log.read_text(errors="ignore"))
            except OSError:
                pass


def run_system_finalizer(ctx: InstallContext) -> None:
    cmd = ["/usr/bin/cuore-apply-system", "--install-user", ctx.username, "--first-install"]

    _mask_mkinitcpio_pacman_hooks(ctx, ctx.target, TARGET_DEFERRED_BOOT_HOOKS)
    try:
        _run_target_setup_command(ctx, cmd)
    finally:
        _unmask_mkinitcpio_pacman_hooks(ctx, ctx.target, TARGET_DEFERRED_BOOT_HOOKS)


# The language stays English; only the format categories (dates, numbers,
# paper) follow the region from the language and region screen (cuore D114).
# A region is a glibc locale name such as sv_SE.UTF-8 or sr_RS@latin.
_REGION_PATTERN = re.compile(r"[A-Za-z]{2,3}_[A-Z]{2}(\.UTF-8)?(@[a-z]+)?")


def configure_formats(ctx: InstallContext) -> None:
    """Point the installed system's formats at the chosen region.

    cuore-region-set does it inside the target, so the installer and the
    desktop's Setup > Language and Region change the same lines. With no region
    (an autoinstall drive that names none) or English (United States), the
    formats stay English (United States), as archinstall's LANG leaves them.
    """
    formats = str(ctx.cuore_install.get("formats") or "").strip()
    if formats in ("", "en_US.UTF-8"):
        info("› formats: English (United States)")
        return
    if not _REGION_PATTERN.fullmatch(formats):
        raise RuntimeError(f"not a region locale: {formats!r}")
    _run_target_setup_command(ctx, ["/usr/bin/cuore-region-set", formats])


def finalize_limine_boot(ctx: InstallContext) -> None:
    """Finalize Limine after target system setup has written all dynamic
    boot drop-ins (hibernation, hardware quirks, protected-mode ESP settings).
    """
    if not (ctx.target / "usr" / "bin" / "limine-update").exists():
        raise RuntimeError("/usr/bin/limine-update missing in target")

    default_limine = ctx.target / "etc" / "default" / "limine"
    if not default_limine.exists():
        raise RuntimeError(f"{default_limine} missing")

    default_text = default_limine.read_text()
    if "@@CMDLINE@@" in default_text:
        raise RuntimeError(f"{default_limine} still contains @@CMDLINE@@")

    config_text = _limine_combined_config_text(ctx, default_text)
    cmdline = _limine_kernel_cmdline(config_text)
    if not cmdline.strip():
        raise RuntimeError(f"{default_limine} has no KERNEL_CMDLINE[default]+= line")
    if "root=" not in cmdline:
        raise RuntimeError(f"cmdline parsed from {default_limine} has no root=: {cmdline}")

    esp_path = _limine_setting(config_text, "ESP_PATH", "/boot") or "/boot"
    esp_root = ctx.target / esp_path.lstrip("/")
    if not esp_root.is_dir():
        raise RuntimeError(f"Limine ESP_PATH does not exist in target: {esp_root}")

    snapper_root = ctx.target / "etc" / "snapper" / "configs" / "root"
    if not snapper_root.exists():
        raise RuntimeError(f"{snapper_root} missing")

    limine_conf = esp_root / "limine.conf"
    if not limine_conf.exists():
        raise RuntimeError(f"{limine_conf} missing")

    subprocess.run(["arch-chroot", str(ctx.target), "limine-update"], check=True)

    subprocess.run(
        ["arch-chroot", str(ctx.target), "btrfs", "quota", "disable", "/"],
        check=False,
        capture_output=True,
    )
    if "Cuore" not in limine_conf.read_text():
        raise RuntimeError(f"{limine_conf} has no Cuore entry")
    if "cryptdevice=" in cmdline and "cryptdevice=" not in limine_conf.read_text():
        raise RuntimeError(f"encrypted install but {limine_conf} has no cryptdevice=")


def _strip_shell_quotes(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
        return value[1:-1]
    return value


def _limine_combined_config_text(ctx: InstallContext, default_text: str) -> str:
    chunks: list[str] = []
    for path in sorted((ctx.target / "usr" / "share" / "limine-entry-tool.d").glob("*.conf")):
        chunks.append(path.read_text())

    legacy_conf = ctx.target / "etc" / "limine-entry-tool.conf"
    if legacy_conf.exists():
        chunks.append(legacy_conf.read_text())

    for path in sorted((ctx.target / "etc" / "limine-entry-tool.d").glob("*.conf")):
        chunks.append(path.read_text())

    # /etc/default/limine has highest priority in limine-entry-tool.
    chunks.append(default_text)
    return "\n".join(chunks)


def _limine_setting(config_text: str, name: str, fallback: str | None = None) -> str | None:
    pattern = re.compile(rf"^\s*{re.escape(name)}\s*=\s*(.*?)\s*$")
    value = fallback
    for line in config_text.splitlines():
        match = pattern.match(line)
        if match:
            value = _strip_shell_quotes(match.group(1))
    return value


def _limine_kernel_cmdline(config_text: str) -> str:
    parts: list[str] = []
    pattern = re.compile(r'^\s*KERNEL_CMDLINE\[default\]\+=\s*(.*?)\s*$')
    for line in config_text.splitlines():
        match = pattern.match(line)
        if match:
            parts.append(_strip_shell_quotes(match.group(1)).strip())
    return " ".join(part for part in parts if part).strip()


# The theme and sizes from the Theme and Text and pointer size screens (cuore
# D147). An answers file without them gets Cuore's defaults; anything else is an
# error, as for the terminal.
TEXT_SIZES = ("12", "14", "16", "20")
POINTER_SIZES = ("24", "32", "48")
_THEME_PATTERN = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")


def _install_look(ctx: InstallContext) -> tuple[str, str, str]:
    theme = str(ctx.cuore_install.get("theme") or "cuore").strip()
    text_size = str(ctx.cuore_install.get("text_size") or "12").strip()
    pointer_size = str(ctx.cuore_install.get("pointer_size") or "24").strip()
    themes = ctx.target / "usr" / "share" / "cuore" / "themes"
    if not _THEME_PATTERN.fullmatch(theme) or not (themes / theme / "colors.toml").is_file():
        raise RuntimeError(f"not a Cuore theme: {theme!r}")
    if text_size not in TEXT_SIZES:
        raise RuntimeError(f"not a text size Cuore offers: {text_size!r}")
    if pointer_size not in POINTER_SIZES:
        raise RuntimeError(f"not a pointer size Cuore offers: {pointer_size!r}")
    return theme, text_size, pointer_size


def run_chroot_finalizer(ctx: InstallContext) -> None:
    # Written as the user before setup reads it: the theme and the pointer size
    # are applied by user setup, the text size at first login (cuore D147).
    theme, text_size, pointer_size = _install_look(ctx)
    info(f"› look: {theme}, text {text_size}, pointer {pointer_size}")
    _run_target_setup_command(
        ctx,
        ["/bin/bash", "-c",
         "mkdir -p ~/.local/state/cuore && "
         f"printf 'theme=%s\\ntext_size=%s\\npointer_size=%s\\n' {theme} {text_size} {pointer_size}"
         " >~/.local/state/cuore/install-look"],
        user=ctx.username,
    )
    _run_target_setup_command(
        ctx,
        ["/usr/bin/cuore-provision-user", "--force", "--first-install"],
        user=ctx.username,
    )


# ─────────────────────────────────────────────────────────────────────────────
# install_extras: the extras picked on the chooser screen (cuore D120), as the
# user, through cuore choose, exactly as install.sh does it. Only this step goes
# online; with nothing picked the install stays offline. The system is fully
# updated first, never a partial upgrade (cuore D125). A failed extra never
# stops the install: the finish screen says so, to add it later.
# ─────────────────────────────────────────────────────────────────────────────

EXTRAS_SUDOERS = Path("etc/sudoers.d/zz-cuore-install-extras")
EXTRAS_COPY = Path("var/tmp/cuore-choices")


def _without_repositories(conf: str, missing: set[str]) -> str:
    """pacman.conf without the sections of the repositories named."""
    kept, skipping = [], False
    for line in conf.splitlines(keepends=True):
        header = re.match(r"^\s*\[([^\]]+)\]\s*$", line)
        if header:
            skipping = header.group(1) in missing
        if not skipping:
            kept.append(line)
    return "".join(kept)


def _unsynced_repositories(ctx: InstallContext, conf: str) -> set[str]:
    """Repositories in pacman.conf whose package list didn't download."""
    sync_dir = ctx.target / "var" / "lib" / "pacman" / "sync"
    names = set(re.findall(r"(?m)^\s*\[([^\]]+)\]\s*$", conf)) - {"options"}
    return {name for name in names if not (sync_dir / f"{name}.db").exists()}


def _picked_extras(ctx: InstallContext) -> list[str]:
    """The picks file's lines: extra ids, and "editor ID" / "browser ID"."""
    if ctx.extras_path is None:
        return []
    lines = []
    for raw in ctx.extras_path.read_text(errors="ignore").splitlines():
        line = raw.strip()
        if line and not line.startswith("#"):
            lines.append(line)
    return lines


def install_extras(ctx: InstallContext) -> None:
    picks = _picked_extras(ctx)
    failed_marker = ctx.state_dir / "extras-failed"
    failed_marker.unlink(missing_ok=True)
    if not picks:
        info("› no extras picked: nothing to download")
        return

    copy = ctx.target / EXTRAS_COPY
    copy.parent.mkdir(parents=True, exist_ok=True)
    copy.write_text("\n".join(picks) + "\n")
    copy.chmod(0o644)

    # Cuore's pacman.conf is online by now (its post-install step). pacman
    # refuses every transaction while any repository's list is missing, so a
    # repository that can't be reached (Cuore's own while unpublished, or one
    # that is down) is set aside for this step only: the others' extras still
    # install, and its own are reported as failed. pacman.conf is put back after.
    try:
        _run_target_setup_command(ctx, ["pacman", "-Sy", "--noconfirm"])
    except subprocess.CalledProcessError as exc:
        error(f"Some package lists didn't sync (exit {exc.returncode}); trying the extras anyway")
    pacman_conf = ctx.target / "etc" / "pacman.conf"
    original_conf = pacman_conf.read_text() if pacman_conf.exists() else None
    if original_conf is not None:
        missing = _unsynced_repositories(ctx, original_conf)
        if missing:
            error(f"Set aside for the extras, unreachable: {', '.join(sorted(missing))}")
            pacman_conf.write_text(_without_repositories(original_conf, missing))

    # sudo reads sudoers.d in name order and the last matching rule wins, so
    # this name sorts after any other (cuore D95). It lives only for this step.
    sudoers = ctx.target / EXTRAS_SUDOERS
    try:
        # The offline mirror is as old as the ISO. Installing from fresh lists
        # without upgrading what is installed is a partial upgrade, which Arch
        # doesn't support, so no extra is installed unless this succeeds.
        try:
            _run_target_setup_command(ctx, ["pacman", "-Su", "--noconfirm"])
        except subprocess.CalledProcessError as exc:
            error(f"The system couldn't be updated (exit {exc.returncode}); no extras were installed")
            failed_marker.write_text("No extras were installed. Add them after you log in with cuore choose.\n")
            return
        sudoers.write_text(f"{ctx.username} ALL=(ALL:ALL) NOPASSWD: ALL\n")
        sudoers.chmod(0o440)
        _run_target_setup_command(
            ctx,
            ["env", "CUORE_INSTALLING=1", "cuore-choose", "--from", f"/{EXTRAS_COPY}", "--yes"],
            user=ctx.username,
        )
    except subprocess.CalledProcessError as exc:
        error(f"Some extras didn't install (exit {exc.returncode}); add them later with cuore choose")
        failed_marker.write_text("Some extras didn't install. Add them after you log in with cuore choose.\n")
    finally:
        sudoers.unlink(missing_ok=True)
        copy.unlink(missing_ok=True)
        if original_conf is not None:
            pacman_conf.write_text(original_conf)


def configure_dns_resolver(ctx: InstallContext) -> None:
    """Put the installed system in systemd-resolved stub mode.

    Arch's systemd-resolved docs explicitly say not to create this symlink from
    inside arch-chroot because /etc/resolv.conf may be a bind mount from the
    live environment. Do it from the ISO against /mnt instead.
    """
    resolv_conf = ctx.target / "etc" / "resolv.conf"
    target = "../run/systemd/resolve/stub-resolv.conf"

    if resolv_conf.is_symlink() and os.readlink(resolv_conf) == target:
        return

    info("› configuring /etc/resolv.conf for systemd-resolved")
    resolv_conf.parent.mkdir(parents=True, exist_ok=True)
    resolv_conf.unlink(missing_ok=True)
    resolv_conf.symlink_to(target)


# ─────────────────────────────────────────────────────────────────────────────
# keep_wifi: the Wi-Fi network picked on the Connect to the internet screen is
# known to the installed system too, so it is online at the first start without
# the password being typed again (cuore D182). The live system connects with
# iwd, which keeps each network in /var/lib/iwd/<name>.psk or .open; Cuore uses
# NetworkManager, which reads /etc/NetworkManager/system-connections. Only
# networks the person connected to during this install are there to copy.
# ─────────────────────────────────────────────────────────────────────────────

IWD_NETWORKS = Path("/var/lib/iwd")
_IWD_PLAIN_NAME = re.compile(r"[A-Za-z0-9 _-]+")
_IWD_ESCAPES = {"s": " ", "n": "\n", "r": "\r", "t": "\t", "\\": "\\"}


def _iwd_ssid(stem: str) -> bytes | None:
    """iwd names the file after the network, or =<hex> when the name has other
    characters."""
    if stem.startswith("="):
        try:
            return bytes.fromhex(stem[1:]) or None
        except ValueError:
            return None
    return stem.encode() if _IWD_PLAIN_NAME.fullmatch(stem) else None


def _iwd_value(text: str, group: str, key: str) -> str | None:
    """A value from an iwd network file, with its escapes undone."""
    current = ""
    for line in text.splitlines():
        header = line.strip()
        if header.startswith("[") and header.endswith("]"):
            current = header[1:-1]
            continue
        if current != group or "=" not in line:
            continue
        # Spaces at the end of a password are part of it.
        name, value = line.split("=", 1)
        if name.strip() == key:
            return re.sub(r"\\(.)", lambda m: _IWD_ESCAPES.get(m.group(1), m.group(1)), value.lstrip())
    return None


def _keyfile_string(value: str) -> str:
    """A string as NetworkManager's key files escape it."""
    value = value.replace("\\", "\\\\").replace("\n", "\\n").replace("\r", "\\r").replace("\t", "\\t")
    return "\\s" + value[1:] if value.startswith(" ") else value


def _networkmanager_wifi(ssid: bytes, secret: str | None, hidden: bool) -> str:
    name = ssid.decode("utf-8", errors="replace")
    lines = [
        "[connection]",
        f"id={_keyfile_string(name)}",
        f"uuid={uuid.uuid5(uuid.NAMESPACE_DNS, 'wifi.cuore.' + ssid.hex())}",
        "type=wifi",
        "",
        "[wifi]",
        "mode=infrastructure",
        # As bytes, which is right for any name.
        "ssid=" + "".join(f"{byte};" for byte in ssid),
    ]
    if hidden:
        lines.append("hidden=true")
    if secret is not None:
        lines += ["", "[wifi-security]", "key-mgmt=wpa-psk", f"psk={_keyfile_string(secret)}"]
    lines += ["", "[ipv4]", "method=auto", "", "[ipv6]", "method=auto", ""]
    return "\n".join(lines)


def keep_wifi(ctx: InstallContext) -> None:
    if not IWD_NETWORKS.is_dir():
        return
    connections = ctx.target / "etc" / "NetworkManager" / "system-connections"
    for network in sorted(IWD_NETWORKS.iterdir()):
        if network.suffix not in (".psk", ".open") or not network.is_file():
            continue
        ssid = _iwd_ssid(network.stem)
        if ssid is None:
            continue
        text = network.read_text(errors="ignore")
        secret = None
        if network.suffix == ".psk":
            secret = _iwd_value(text, "Security", "Passphrase") or _iwd_value(text, "Security", "PreSharedKey")
            if not secret:
                error(f"No password was kept for the Wi-Fi network {ssid.decode('utf-8', errors='replace')}; pick it again after you log in")
                continue
        hidden = (_iwd_value(text, "Settings", "Hidden") or "").lower() == "true"
        connections.mkdir(parents=True, exist_ok=True)
        connections.chmod(0o700)
        # NetworkManager ignores a connection others can read: it holds the password.
        connection = connections / (re.sub(r"[^A-Za-z0-9 _-]", "_", ssid.decode("utf-8", errors="replace")) + ".nmconnection")
        connection.touch(mode=0o600)
        connection.chmod(0o600)
        connection.write_text(_networkmanager_wifi(ssid, secret, hidden))
        info(f"› keeping the Wi-Fi network {ssid.decode('utf-8', errors='replace')}")


def _read_cuore_mirror() -> str:
    p = Path("/root/cuore_mirror")
    return p.read_text().strip() if p.exists() else "stable"


# ─────────────────────────────────────────────────────────────────────────────
# configure_login: seed SDDM's last user/session for the password-only Cuore
# greeter. The login screen shows on every boot, after the disk password too:
# never auto-login (cuore D84, D128).
# ─────────────────────────────────────────────────────────────────────────────

def configure_login(ctx: InstallContext) -> None:
    sddm_dir = ctx.target / "etc" / "sddm.conf.d"
    sddm_dir.mkdir(parents=True, exist_ok=True)
    (sddm_dir / "99-cuore-login.conf").write_text(
        "[Theme]\nCurrent=cuore\n\n"
        "[Users]\nRememberLastUser=true\nRememberLastSession=true\n"
    )

    (sddm_dir / "autologin.conf").unlink(missing_ok=True)

    state_dir = ctx.target / "var" / "lib" / "sddm"
    state_dir.mkdir(parents=True, exist_ok=True)
    (state_dir / "state.conf").write_text(
        f"[Last]\nSession=cuore.desktop\nUser={ctx.username}\n"
    )
    subprocess.run(
        ["arch-chroot", str(ctx.target), "chown", "sddm:sddm",
         "/var/lib/sddm", "/var/lib/sddm/state.conf"],
        check=False, capture_output=True,
    )

    autologin = ctx.target / "etc" / "systemd" / "system" / "getty@tty1.service.d" / "autologin.conf"
    autologin.unlink(missing_ok=True)

    subprocess.run(
        ["arch-chroot", str(ctx.target), "systemctl", "enable", "sddm.service"],
        check=False, capture_output=True,
    )


# ─────────────────────────────────────────────────────────────────────────────
# configure_ssh_access: make the installed machine reachable over SSH with the
# keys an autoinstall drive supplied. A stock Cuore install ships openssh but
# leaves sshd disabled, and its firewall.sh opens only LocalSend and docker DNS,
# so all three pieces -- keys, service, firewall -- have to be done here.
# ─────────────────────────────────────────────────────────────────────────────

def configure_ssh_access(ctx: InstallContext) -> None:
    if ctx.authorized_keys_path is None:
        return

    keys = _authorized_keys(ctx.authorized_keys_path)

    info(f"› installing {len(keys)} SSH key(s) for {ctx.username}")

    ssh_dir = ctx.target / "home" / ctx.username / ".ssh"
    ssh_dir.mkdir(parents=True, exist_ok=True)
    ssh_dir.chmod(0o700)

    authorized_keys = ssh_dir / "authorized_keys"
    authorized_keys.write_text("".join(f"{key}\n" for key in keys))
    authorized_keys.chmod(0o600)

    # Ask the target for the uid rather than assuming the first user is 1000.
    # Uncaptured so a failure shows up in the install log, and checked because
    # a root-owned authorized_keys is one sshd refuses to read.
    subprocess.run(
        ["arch-chroot", str(ctx.target), "chown", "-R",
         f"{ctx.username}:{ctx.username}", f"/home/{ctx.username}/.ssh"],
        check=True,
    )

    info("› enabling sshd")
    subprocess.run(
        ["arch-chroot", str(ctx.target), "systemctl", "enable", "sshd.service"],
        check=True,
    )

    # Open port 22 in the target's ufw, which runs default-deny incoming, so an
    # enabled sshd is still unreachable -- connections time out rather than
    # being refused.
    #
    # ufw cannot reach netfilter from inside the chroot and exits non-zero
    # saying so, but it writes the rule to user.rules first, and that file is
    # what ufw.service loads on first boot. So the exit status is the wrong
    # thing to check here; the rule landing in the file is the thing that
    # matters.
    info("› allowing SSH through ufw")
    subprocess.run(["arch-chroot", str(ctx.target), "ufw", "allow", "ssh"], check=False)

    rules = ctx.target / "etc" / "ufw" / "user.rules"
    text = rules.read_text() if rules.exists() else ""
    if "--dport 22 -j ACCEPT" not in text:
        raise RuntimeError(f"ufw did not record an allow rule for port 22 in {rules}")


def _authorized_keys(path: Path) -> list[str]:
    """Read the autoinstall authorized_keys: sshd's own format, one public key
    per line, with blank lines and # comments dropped.

    Raise rather than skip on anything unusable. An install that "succeeds"
    into a machine nobody can log into is worse than one that stops with the
    reason on screen.
    """
    try:
        lines = path.read_text().splitlines()
    except OSError as exc:
        raise RuntimeError(f"{path} is not readable: {exc}") from exc

    keys = [line.strip() for line in lines]
    keys = [key for key in keys if key and not key.startswith("#")]
    if not keys:
        raise RuntimeError(f"{path} contains no SSH keys")

    return keys


# ─────────────────────────────────────────────────────────────────────────────
# validate_boot: hard checks before reboot. If the install ran but produced a
# boot config or UKI that can't actually boot, halt here rather than surprise
# the user.
# ─────────────────────────────────────────────────────────────────────────────

def validate_boot(ctx: InstallContext) -> None:
    _assert_boot_hooks_restored(ctx)
    _validate_kernel_headers(ctx)

    boot = _boot_intent(ctx)
    storage = _storage_intent(ctx)
    esp_mount = ctx.target / boot["esp_mount"].lstrip("/")

    limine_conf = esp_mount / "limine.conf"
    if not limine_conf.exists():
        raise RuntimeError(f"{limine_conf} missing")
    limine_conf_text = limine_conf.read_text()
    if "Cuore" not in limine_conf_text:
        raise RuntimeError(f"{limine_conf} has no Cuore entry")

    if ctx.encrypt and "cryptdevice=" not in limine_conf_text:
        raise RuntimeError(f"Encrypted install but {limine_conf} has no cryptdevice=")

    kernel_cmdline = ctx.target / "etc" / "kernel" / "cmdline"
    if not kernel_cmdline.exists():
        raise RuntimeError(f"{kernel_cmdline} missing — UKI would have no cmdline")

    default_limine = ctx.target / "etc" / "default" / "limine"
    config_text = _limine_combined_config_text(ctx, default_limine.read_text())
    uki_prefix = _limine_setting(config_text, "CUSTOM_UKI_NAME", "cuore") or "cuore"
    kernel = storage.get("kernel") or (ctx.user_configuration.get("kernels") or ["linux"])[0]

    if arch.has_uefi():
        limine_binary = esp_mount / boot.get("esp_path", "/EFI/limine").lstrip("/") / boot.get("efi_binary", "limine_x64.efi")
        if not limine_binary.exists() or limine_binary.stat().st_size == 0:
            raise RuntimeError(f"{limine_binary} missing or empty")

        # Hardware packages (cuore-hw-intel-ptl, …) can swap the kernel out
        # from under us mid-install, so trust what's on disk over what we asked
        # for and only fall back to the configured name when nothing's there.
        uki_dir = esp_mount / "EFI" / "Linux"
        candidates = _installed_kernels(ctx) or [kernel]
        ukis = [uki_dir / f"{uki_prefix}_{name}.efi" for name in candidates]
        if not any(uki.exists() and uki.stat().st_size for uki in ukis):
            raise RuntimeError(f"{' / '.join(str(uki) for uki in ukis)} missing or empty")

        post = _read_efibootmgr()
        if not _find_label_entries(post["entries"], "Limine"):
            raise RuntimeError("no 'Limine' entry registered in efibootmgr")

    if ctx.is_protected:
        _validate_pre_mounted_filesystems(ctx)


def _assert_boot_hooks_restored(ctx: InstallContext) -> None:
    """Never hand over a system whose UKI rebuild hook is still masked.

    run_system_finalizer defers 90-mkinitcpio-install.hook inside the target and
    restores it in a finally, but a mask that survived would be invisible until
    the first kernel update shipped a UKI-less boot. Repair, then insist.
    """
    cleanup_target_hook_masks(ctx)

    hooks_dir = ctx.target / "etc/pacman.d/hooks"
    for name in TARGET_DEFERRED_BOOT_HOOKS:
        path = hooks_dir / name
        if _is_devnull_symlink(path):
            raise RuntimeError(f"{path} is still masked to /dev/null")
        backup = hooks_dir / f"{name}.cuore-backup"
        if backup.exists() or backup.is_symlink():
            raise RuntimeError(f"{backup} left behind by the install-time hook mask")
        # limine-mkinitcpio-hook is a hard dependency of the Cuore runtime
        # package, so the real hook is on disk before the mask ever goes up and
        # must be on disk again now.
        if not path.is_file():
            raise RuntimeError(f"{path} is missing — future kernel updates would ship no UKI")


def _validate_kernel_headers(ctx: InstallContext) -> None:
    kernels = sorted((ctx.target / "usr/lib/modules").glob("*/pkgbase"))
    if not kernels:
        raise RuntimeError("no installed kernel found in target")
    for pkgbase in kernels:
        release = pkgbase.parent.name
        header_release = pkgbase.parent / "build/include/config/kernel.release"
        if not header_release.is_file():
            raise RuntimeError(f"{pkgbase.read_text().strip()} ({release}) has no kernel headers")
        if header_release.read_text().strip() != release:
            raise RuntimeError(f"{pkgbase.read_text().strip()} headers do not match kernel {release}")


# Every kernel package leaves its pkgbase next to its modules, which is also
# the name limine-mkinitcpio-hook builds the UKI under.
def _installed_kernels(ctx: InstallContext) -> list[str]:
    names = []
    for pkgbase in sorted((ctx.target / "usr" / "lib" / "modules").glob("*/pkgbase")):
        name = pkgbase.read_text().strip()
        if name and name not in names:
            names.append(name)
    return names


def _validate_pre_mounted_filesystems(ctx: InstallContext) -> None:
    storage = _storage_intent(ctx)
    fstab = ctx.target / "etc" / "fstab"
    if not fstab.exists():
        raise RuntimeError(f"{fstab} missing")
    fstab_text = fstab.read_text()
    btrfs_uuid = _blkid_uuid(_btrfs_root_device(ctx))
    esp_uuid = _blkid_uuid(_esp_device(ctx))
    if btrfs_uuid not in fstab_text:
        raise RuntimeError(f"{fstab} missing btrfs UUID {btrfs_uuid}")
    if esp_uuid not in fstab_text:
        raise RuntimeError(f"{fstab} missing ESP UUID {esp_uuid}")

    if storage.get("luks_uuid"):
        crypttab = ctx.target / "etc" / "crypttab.initramfs"
        if not crypttab.exists():
            raise RuntimeError(f"{crypttab} missing")
        if storage["luks_uuid"] not in crypttab.read_text():
            raise RuntimeError(f"{crypttab} missing LUKS UUID {storage['luks_uuid']}")


def _findmnt_value(path: Path, column: str) -> str | None:
    res = capture(["findmnt", "-no", column, str(path)])
    value = res.stdout.strip()
    return value if res.returncode == 0 and value else None


CPU_SYSFS = Path("/sys/devices/system/cpu")


def boost_cpu_governor() -> dict[Path, str]:
    """Run the live CPUs flat out for the install.

    Package extraction and the UKI build are both CPU-bound, and archiso boots
    on whatever governor the kernel defaults to. Writing an unsupported
    governor just fails, so nothing needs probing first, and hosts without
    cpufreq (most VMs) have no paths at all. Returns the prior governors.
    """
    saved: dict[Path, str] = {}
    for path in sorted(CPU_SYSFS.glob("cpu*/cpufreq/scaling_governor")):
        try:
            saved[path] = path.read_text().strip()
            path.write_text("performance\n")
        except OSError:
            saved.pop(path, None)

    if saved:
        info(f"› CPU governor set to performance ({len(saved)} CPUs)")
    return saved


def restore_cpu_governors(saved: dict[Path, str]) -> None:
    """Only matters when an install fails and the user keeps using the live
    environment — a successful one reboots out of it."""
    for path, governor in saved.items():
        try:
            path.write_text(f"{governor}\n")
        except OSError:
            continue


# ─────────────────────────────────────────────────────────────────────────────
# cleanup_bind_mounts: invoked from main()'s finally so bind mounts get
# unwound on success, failure, or interrupt. Idempotent.
# ─────────────────────────────────────────────────────────────────────────────

def cleanup_bind_mounts(ctx: InstallContext) -> None:
    for mount_point in ctx.state.get("bind_mounts", []):
        subprocess.run(["umount", mount_point], check=False, capture_output=True)
    ctx.state["bind_mounts"] = []


def cleanup_target_hook_masks(ctx: InstallContext) -> None:
    """Restore the target's deferred boot hooks. Idempotent, and a no-op when
    nothing was masked, so main()'s finally can call it on any exit path: an
    interrupt must never leave the installed system with its UKI rebuild hook
    pointing at /dev/null."""
    _unmask_mkinitcpio_pacman_hooks(ctx, ctx.target, TARGET_DEFERRED_BOOT_HOOKS)


def cleanup_protected_state(ctx: InstallContext) -> None:
    """Tear down protected-mode mounts and LUKS mapper after a failed install.

    Idempotent and safe to call multiple times. Successful protected installs
    intentionally keep the target mounted until reboot.
    """
    if not ctx.is_protected:
        return

    subprocess.run(["umount", "-R", str(ctx.target)], check=False, capture_output=True)
    if Path("/dev/mapper/cuore_root").exists():
        subprocess.run(
            ["cryptsetup", "close", "cuore_root"],
            check=False,
            capture_output=True,
        )
