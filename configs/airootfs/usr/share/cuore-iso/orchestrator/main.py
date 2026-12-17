"""Cuore install orchestrator.

Single tool that owns the full install phase ordering, with archinstall used as
a library subsystem (not as the top-level installer).

The live-ISO wrapper consumes CLI args and passes configuration paths via
CUORE_INSTALL_* environment variables before Python starts. This keeps
archinstall's import-time CLI parsing from seeing Cuore-specific flags.
"""

from __future__ import annotations

import os
import signal
import sys
from .context import InstallContext
from .phases import PhaseError, run
from .ui import error, info


def build_phases(ctx: InstallContext):
    """Phase order. Each entry is (display name, callable taking InstallContext).

    The ordering is the whole point of this orchestrator: package-install
    hooks (limine-mkinitcpio-hook, in particular) and useradd happen at
    points where their prerequisites are guaranteed to be in place.

    Full-disk and protected installs use the same phase sequence. The
    configurator only changes the JSON input: full-disk asks archinstall to
    create/mount the layout, while protected provides an already-mounted target
    and the partition details Cuore needs for boot/fstab generation.
    """
    from .phases_impl import (
        prepare_live,
        prepare_install_target,
        arch_install_system,
        configure_hibernation,
        run_system_finalizer,
        configure_formats,
        finalize_limine_boot,
        run_chroot_finalizer,
        install_extras,
        keep_wifi,
        configure_dns_resolver,
        configure_login,
        configure_ssh_access,
        validate_boot,
    )

    return [
        ("Preparing live environment", prepare_live),
        ("Preparing install target",   prepare_install_target),
        ("Installing Arch + Cuore",  arch_install_system),
        ("Configuring hibernation",    configure_hibernation),
        ("Configuring system",         run_system_finalizer),
        ("Setting formats",            configure_formats),
        ("Finalizing Limine boot",     finalize_limine_boot),
        ("Finalizing user",            run_chroot_finalizer),
        ("Installing your extras",     install_extras),
        ("Keeping your Wi-Fi",         keep_wifi),
        ("Configuring login",          configure_login),
        ("Configuring SSH access",     configure_ssh_access),
        ("Configuring DNS resolver",   configure_dns_resolver),
        ("Validating boot setup",      validate_boot),
    ]


def _stop_like_an_interrupt(signum, frame):
    """The dashboard ends a cancelled install with SIGTERM, which by default
    kills Python without running any `finally`. A phase that has handed out
    something for its own duration (the passwordless sudo rule for the extras,
    a trimmed pacman.conf) must still take it back, so the signal is raised as
    the same exception Ctrl+C is (cuore D190)."""
    raise KeyboardInterrupt


def flush_to_disk() -> None:
    """Write everything still held in memory to the disk.

    The installed system stays mounted until the reboot, and the last phases
    write small files (the login screen's user, among them) seconds before the
    "Reboot Now" screen. Someone who holds the power button at that screen
    instead of pressing Return would boot a system with those files empty: a
    login screen with no user that refuses every password.
    The screen is drawn when this process ends, so flush as the last thing."""
    os.sync()


def main() -> int:
    signal.signal(signal.SIGTERM, _stop_like_an_interrupt)
    signal.signal(signal.SIGHUP, _stop_like_an_interrupt)
    try:
        ctx = InstallContext.from_env()
    except RuntimeError as e:
        error(f"Configuration error: {e}")
        return 2

    info(f"Installing Cuore for {ctx.username} → {ctx.target}")

    from .phases_impl import (
        boost_cpu_governor,
        cleanup_bind_mounts,
        cleanup_protected_state,
        cleanup_target_hook_masks,
        restore_cpu_governors,
    )

    governors = boost_cpu_governor()

    success = False
    try:
        try:
            run(ctx, build_phases(ctx))
            success = True
        except PhaseError:
            error("Installation halted.")
            return 1
        except KeyboardInterrupt:
            error("Installation interrupted.")
            return 130

        info("Installation complete.")
        return 0
    finally:
        restore_cpu_governors(governors)
        cleanup_bind_mounts(ctx)
        cleanup_target_hook_masks(ctx)
        if not success:
            cleanup_protected_state(ctx)
        else:
            flush_to_disk()


if __name__ == "__main__":
    sys.exit(main())
