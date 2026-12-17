"""The extras (cuore's D120): picked on the live system with cuore choose,
passed to the install as a file, installed as the user after setup, with a
sudo permission that lives only for that step; a failure never stops the
install, and the finish screen says so. The system is fully updated first,
never a partial upgrade (cuore's D125)."""

import json
import os
import re
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "configs/airootfs/usr/share/cuore-iso"))
sys.modules.setdefault(
    "orchestrator.archinstall_adapter",
    types.ModuleType("orchestrator.archinstall_adapter"),
)
from orchestrator import context, main, phases_impl  # noqa: E402

AIROOTFS = ROOT / "configs/airootfs"


class ExtrasPhaseTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.target = self.root / "mnt"
        (self.target / "etc/sudoers.d").mkdir(parents=True)

    def context(self, picks):
        (self.root / "config.json").write_text(json.dumps({"cuore_install": {"target_mount": str(self.target)}}))
        (self.root / "creds.json").write_text(json.dumps({"users": [{"username": "alex"}]}))
        env = {
            "CUORE_INSTALL_CONFIG": str(self.root / "config.json"),
            "CUORE_INSTALL_CREDS": str(self.root / "creds.json"),
            "CUORE_INSTALL_STATE_DIR": str(self.root / "state"),
        }
        if picks is not None:
            (self.root / "user_extras.txt").write_text(picks)
            env["CUORE_INSTALL_EXTRAS_FILE"] = str(self.root / "user_extras.txt")
        with mock.patch.dict(os.environ, env, clear=True):
            return context.InstallContext.from_env()

    def run_phase(self, picks, fail_on=None):
        ctx = self.context(picks)
        calls = []

        def run(ctx_, cmd, *, user=None):
            sudoers = self.target / phases_impl.EXTRAS_SUDOERS
            conf = self.target / "etc/pacman.conf"
            calls.append({
                "conf": conf.read_text() if conf.exists() else None,
                "cmd": cmd, "user": user,
                "sudoers": sudoers.read_text() if sudoers.exists() else None,
                "copy": (self.target / phases_impl.EXTRAS_COPY).read_text()
                if (self.target / phases_impl.EXTRAS_COPY).exists() else None,
            })
            if fail_on and fail_on in cmd:
                raise subprocess.CalledProcessError(1, cmd)

        with mock.patch.object(phases_impl, "_run_target_setup_command", side_effect=run):
            phases_impl.install_extras(ctx)
        return ctx, calls

    def test_nothing_picked_stays_offline(self):
        for picks in (None, "", "# Extras chosen for installation\n"):
            with self.subTest(picks=picks):
                _, calls = self.run_phase(picks)
                self.assertEqual(calls, [])

    def test_picks_are_installed_as_the_user_with_sudo_only_for_that_step(self):
        ctx, calls = self.run_phase("# header\nfirefox\nzed\neditor zed\n")
        self.assertEqual(calls[0]["cmd"], ["pacman", "-Sy", "--noconfirm"])
        self.assertIsNone(calls[0]["user"])
        self.assertIsNone(calls[0]["sudoers"], "no sudo permission while syncing")
        self.assertEqual(calls[1]["cmd"], ["pacman", "-Su", "--noconfirm"], "a full upgrade first")
        self.assertIsNone(calls[1]["user"])
        self.assertIsNone(calls[1]["sudoers"], "no sudo permission while updating")
        install = calls[2]
        self.assertEqual(install["user"], "alex")
        self.assertEqual(install["cmd"], ["env", "CUORE_INSTALLING=1", "cuore-choose", "--from",
                                          "/var/tmp/cuore-choices", "--yes"])
        self.assertEqual(install["sudoers"], "alex ALL=(ALL:ALL) NOPASSWD: ALL\n")
        self.assertEqual(install["copy"], "firefox\nzed\neditor zed\n")
        self.assertFalse((self.target / phases_impl.EXTRAS_SUDOERS).exists(), "the permission is gone after")
        self.assertFalse((self.target / phases_impl.EXTRAS_COPY).exists())
        self.assertFalse((ctx.state_dir / "extras-failed").exists())
        self.assertTrue(str(phases_impl.EXTRAS_SUDOERS).endswith("zz-cuore-install-extras"),
                        "sorts after every other sudoers file (cuore D95)")

    def test_a_failed_extra_finishes_the_install_and_is_reported(self):
        ctx, calls = self.run_phase("firefox\n", fail_on="cuore-choose")
        self.assertEqual(len(calls), 3)
        self.assertFalse((self.target / phases_impl.EXTRAS_SUDOERS).exists(), "the permission is gone after a failure")
        self.assertIn("cuore choose", (ctx.state_dir / "extras-failed").read_text())

    def test_a_repository_that_doesnt_sync_doesnt_stop_the_extras(self):
        _, calls = self.run_phase("firefox\n", fail_on="-Sy")
        self.assertEqual(calls[1]["cmd"][1], "-Su")
        self.assertEqual(calls[2]["cmd"][2], "cuore-choose")

    def test_no_extras_without_the_full_upgrade(self):
        # Installing on top of fresh package lists without upgrading is a
        # partial upgrade, which Arch doesn't support.
        self.with_repositories(["core", "extra"])
        ctx, calls = self.run_phase("helix\n", fail_on="-Su")
        self.assertEqual([call["cmd"][1] for call in calls], ["-Sy", "-Su"], "cuore choose never runs")
        self.assertIn("cuore choose", (ctx.state_dir / "extras-failed").read_text())
        self.assertFalse((self.target / phases_impl.EXTRAS_SUDOERS).exists())
        self.assertFalse((self.target / phases_impl.EXTRAS_COPY).exists())
        self.assertEqual((self.target / "etc/pacman.conf").read_text(), self.PACMAN_CONF, "put back after")

    PACMAN_CONF = "[options]\nHoldPkg = pacman\n\n[core]\nInclude = /etc/pacman.d/mirrorlist\n\n" \
        "[extra]\nInclude = /etc/pacman.d/mirrorlist\n\n[cuore]\nServer = file:///srv/cuore/$arch\n"

    def with_repositories(self, synced):
        (self.target / "etc/pacman.conf").write_text(self.PACMAN_CONF)
        sync = self.target / "var/lib/pacman/sync"
        sync.mkdir(parents=True, exist_ok=True)
        for name in synced:
            (sync / f"{name}.db").write_text("")

    def test_an_unreachable_repository_is_set_aside_for_the_extras_only(self):
        # pacman refuses every transaction while one repository's list is
        # missing; the first VM run with extras failed all of them that way.
        self.with_repositories(["core", "extra"])
        _, calls = self.run_phase("helix\n", fail_on="-Sy")
        for during in (calls[1]["conf"], calls[2]["conf"]):
            self.assertNotIn("[cuore]", during)
            self.assertIn("[extra]", during)
            self.assertIn("[options]", during)
        self.assertEqual((self.target / "etc/pacman.conf").read_text(), self.PACMAN_CONF, "put back after")

    def test_pacman_conf_is_put_back_after_a_failed_extra(self):
        self.with_repositories(["core", "extra"])
        self.run_phase("helix\n", fail_on="cuore-choose")
        self.assertEqual((self.target / "etc/pacman.conf").read_text(), self.PACMAN_CONF)

    def test_with_every_repository_synced_pacman_conf_is_untouched(self):
        self.with_repositories(["core", "extra", "cuore"])
        _, calls = self.run_phase("helix\n")
        self.assertEqual(calls[1]["conf"], self.PACMAN_CONF)
        self.assertEqual(calls[2]["conf"], self.PACMAN_CONF)

    def test_extras_come_after_the_user_and_before_the_network_settings(self):
        names = [name for name, _ in main.build_phases(None)]
        index = names.index("Installing your extras")
        self.assertEqual(names[index - 1], "Finalizing user")
        self.assertLess(index, names.index("Configuring DNS resolver"))


class WiringTest(unittest.TestCase):
    def test_the_picks_file_reaches_the_orchestrator(self):
        script = (AIROOTFS / "root/.automated_script.sh").read_text()
        self.assertIn("--extras-file /root/user_extras.txt", script)
        install = (AIROOTFS / "usr/local/bin/cuore-iso-install").read_text()
        self.assertIn('--extras-file)          export CUORE_INSTALL_EXTRAS_FILE="$2"', install)
        self.assertIn("user_extras.txt", (AIROOTFS / "usr/local/bin/cuore-cidata-load").read_text())

    def test_the_chooser_runs_fresh_on_the_live_system_after_the_terminal(self):
        conf = (AIROOTFS / "root/configurator").read_text()
        # Its place, last before the summary, is in test_install_flow.py (cuore D128).
        self.assertIn('cuore-choose --pick-only "$EXTRAS_FILE" --fresh --installed="$terminal"', conf)
        connect = re.search(r"^connect_form\(\) \{\n(.*?)^\}", conf, re.S | re.M).group(1)
        self.assertTrue(connect.lstrip().startswith("local"))
        self.assertIn("cuore_online && return 0", connect, "online already: no screen")
        for option in ("Try again", "Back to the extras", "Install without the extras"):
            self.assertIn(option, connect)

    def test_the_iso_carries_the_chooser_but_not_the_desktop(self):
        build = (ROOT / "builder/build-iso.sh").read_text()
        self.assertIn('bsdtar -xf "$cuore_pkg" -C /tmp/cuore-chooser usr/bin usr/share/cuore', build)
        self.assertIn('usr/share/cuore/default/cuore/catalog.tsv', build)
        self.assertIn('usr/share/cuore/logo.txt usr/share/cuore/icon.txt', build, "the chooser's screens draw the logo")
        self.assertNotIn("CUORE_RUNTIME_PACKAGE\" lvm2", build)

    def test_the_chooser_commands_stay_executable_on_the_iso(self):
        # The first ISO with the chooser shipped them as 644, so it couldn't start.
        profile = (ROOT / "configs/profiledef.sh").read_text()
        for folder in ("/usr/share/cuore-iso/chooser/bin/", "/usr/share/cuore-iso/chooser/cuore/bin/"):
            self.assertIn(f'["{folder}"]="0:0:755"', profile)

    def test_the_finish_screen_reports_failed_extras(self):
        dashboard = (AIROOTFS / "usr/local/bin/cuore-install-dashboard").read_text()
        self.assertIn('marker="$(dirname "$STATE_FILE")/extras-failed"', dashboard)
        self.assertIn('[[ -n $note ]] && center "$note" "$CONTENT_WIDTH"', dashboard)


if __name__ == "__main__":
    unittest.main()
