"""The "Reboot Now" screen is drawn when the installer's process ends. The
installed system is still mounted then, so the installer flushes the disk as
its very last step: power cut at that screen must not leave the files written
last (the login screen's user) empty."""

import sys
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
from orchestrator import main as orchestrator_main  # noqa: E402
from orchestrator import phases_impl  # noqa: E402
from orchestrator.phases import PhaseError  # noqa: E402


class FlushBeforeRebootTest(unittest.TestCase):
    def run_main(self, run_side_effect=None):
        """Run main() with every step replaced by a recorder of its name."""
        calls = []

        def record(name, result=None):
            def recorder(*args, **kwargs):
                calls.append(name)
                return result

            return recorder

        def run_phases(ctx, phases):
            calls.append("phases")
            if run_side_effect:
                raise run_side_effect

        patches = [
            mock.patch.object(orchestrator_main.InstallContext, "from_env", return_value=mock.Mock()),
            mock.patch.object(orchestrator_main, "build_phases", return_value=[]),
            mock.patch.object(orchestrator_main, "run", side_effect=run_phases),
            mock.patch.object(orchestrator_main.signal, "signal"),
            mock.patch.object(orchestrator_main.os, "sync", side_effect=record("sync")),
            mock.patch.object(phases_impl, "boost_cpu_governor", side_effect=record("boost", {})),
            mock.patch.object(phases_impl, "restore_cpu_governors", side_effect=record("governors")),
            mock.patch.object(phases_impl, "cleanup_bind_mounts", side_effect=record("bind mounts")),
            mock.patch.object(phases_impl, "cleanup_target_hook_masks", side_effect=record("hook masks")),
            mock.patch.object(phases_impl, "cleanup_protected_state", side_effect=record("protected state")),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

        status = orchestrator_main.main()
        return status, calls

    def test_a_finished_install_flushes_the_disk_as_its_last_step(self):
        status, calls = self.run_main()

        self.assertEqual(status, 0)
        self.assertEqual(calls.count("sync"), 1)
        # After the phases and after every clean-up that still writes to the
        # installed system: nothing may be written once the disk is flushed.
        self.assertEqual(calls[-1], "sync", calls)
        self.assertIn("hook masks", calls)

    def test_a_failed_install_is_not_reported_as_saved(self):
        status, calls = self.run_main(run_side_effect=PhaseError("boom"))

        self.assertEqual(status, 1)
        self.assertNotIn("sync", calls)
        self.assertIn("protected state", calls)

    def test_an_interrupted_install_is_not_flushed(self):
        status, calls = self.run_main(run_side_effect=KeyboardInterrupt())

        self.assertEqual(status, 130)
        self.assertNotIn("sync", calls)


if __name__ == "__main__":
    unittest.main()
