"""The login screen on every boot, never auto-login (cuore's D84, D128): the
disk password screen is not the login (D104), so encrypted installs ask for the
account password too."""

import json
import os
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
from orchestrator import context, phases_impl  # noqa: E402


class LoginTest(unittest.TestCase):
    def install(self, encrypt):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        target = root / "mnt"
        stale = target / "etc/sddm.conf.d/autologin.conf"
        stale.parent.mkdir(parents=True)
        stale.write_text("[Autologin]\nUser=someone\n")
        (root / "config.json").write_text(json.dumps({"cuore_install": {"target_mount": str(target)}}))
        (root / "creds.json").write_text(json.dumps({"users": [{"username": "alex"}]}))
        env = {
            "CUORE_INSTALL_CONFIG": str(root / "config.json"),
            "CUORE_INSTALL_CREDS": str(root / "creds.json"),
            "CUORE_INSTALL_STATE_DIR": str(root / "state"),
        }
        with mock.patch.dict(os.environ, env, clear=True):
            ctx = context.InstallContext.from_env()
        ctx.encrypt = encrypt
        with mock.patch.object(phases_impl.subprocess, "run"):
            phases_impl.configure_login(ctx)
        return target

    def test_no_install_logs_in_by_itself(self):
        for encrypt in (True, False):
            with self.subTest(encrypt=encrypt):
                target = self.install(encrypt)
                conf = target / "etc/sddm.conf.d"
                self.assertFalse((conf / "autologin.conf").exists())
                for path in conf.iterdir():
                    self.assertNotIn("[Autologin]", path.read_text(), path.name)
                self.assertFalse((target / "etc/systemd/system/getty@tty1.service.d/autologin.conf").exists())

    def test_the_login_screen_knows_the_user(self):
        # Cuore's login screen only asks for a password (D84).
        state = (self.install(True) / "var/lib/sddm/state.conf").read_text()
        self.assertIn("User=alex", state)

    def test_no_code_writes_an_autologin(self):
        source = (ROOT / "configs/airootfs/usr/share/cuore-iso/orchestrator/phases_impl.py").read_text()
        self.assertNotIn("[Autologin]", source)


if __name__ == "__main__":
    unittest.main()
