"""There is no "prepare for another owner" install (cuore's D112): every
install creates its user, and nothing is staged for a first-boot owner setup
or a factory reset."""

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
from orchestrator import context, main, phases_impl  # noqa: E402


class NoOwnerHandoverTest(unittest.TestCase):
    def context_from(self, config, creds=None):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / "config.json").write_text(json.dumps(config))
        if creds is not None:
            (root / "creds.json").write_text(json.dumps(creds))
        with mock.patch.dict(os.environ, {
            "CUORE_INSTALL_CONFIG": str(root / "config.json"),
            "CUORE_INSTALL_CREDS": str(root / "creds.json"),
            "CUORE_INSTALL_STATE_DIR": str(root / "state"),
            "CUORE_INSTALL_DEFER_PROVISIONING_FILE": str(root / "config.json"),
        }, clear=True):
            return context.InstallContext.from_env()

    def test_an_install_needs_its_user(self):
        with self.assertRaisesRegex(RuntimeError, "credentials file missing"):
            self.context_from({"cuore_install": {"defer_provisioning": True}})

    def test_an_old_defer_flag_or_marker_changes_nothing(self):
        ctx = self.context_from(
            {"cuore_install": {"defer_provisioning": True}},
            {"users": [{"username": "alex"}]},
        )
        self.assertEqual(ctx.username, "alex")
        self.assertFalse(hasattr(ctx, "defer_provisioning"))

    def test_no_phase_stages_a_handover_or_a_factory_snapshot(self):
        names = [name.lower() for name, _ in main.build_phases(None)]
        self.assertIn("configuring system", names)
        for name in names:
            self.assertNotIn("provision", name)
            self.assertNotIn("factory", name)
        for gone in ("stage_provisioning_state", "create_factory_snapshot"):
            self.assertFalse(hasattr(phases_impl, gone))

    def test_the_configurator_offers_no_handover(self):
        configurator = (ROOT / "configs/airootfs/root/configurator").read_text()
        self.assertNotIn("another owner", configurator)
        self.assertNotIn("defer_provisioning", configurator)

    def test_system_setup_always_names_the_user(self):
        calls = []
        ctx = types.SimpleNamespace(target=Path("/unused"), username="alex")
        with mock.patch.object(phases_impl, "_run_target_setup_command", side_effect=lambda c, cmd, **kw: calls.append(cmd)), \
             mock.patch.object(phases_impl, "_mask_mkinitcpio_pacman_hooks"), \
             mock.patch.object(phases_impl, "_unmask_mkinitcpio_pacman_hooks"):
            phases_impl.run_system_finalizer(ctx)
        self.assertEqual(calls, [["/usr/bin/cuore-apply-system", "--install-user", "alex", "--first-install"]])


if __name__ == "__main__":
    unittest.main()
