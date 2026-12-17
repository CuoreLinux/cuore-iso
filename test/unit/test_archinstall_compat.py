"""The orchestrator works with Arch's archinstall 4.5 as well as 4.4, which
upstream tested against: 4.5's sanity_check() no longer takes offline=."""

import importlib.util
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
ADAPTER = ROOT / "configs/airootfs/usr/share/cuore-iso/orchestrator/archinstall_adapter.py"
MODULES = [
    "archinstall", "archinstall.lib", "archinstall.lib.args",
    "archinstall.lib.authentication", "archinstall.lib.authentication.authentication_handler",
    "archinstall.lib.disk", "archinstall.lib.disk.filesystem", "archinstall.lib.disk.utils",
    "archinstall.lib.hardware", "archinstall.lib.installer", "archinstall.lib.mirror",
    "archinstall.lib.mirror.mirror_handler", "archinstall.lib.models",
    "archinstall.lib.models.device", "archinstall.lib.models.users",
]


def load_adapter():
    """The adapter with stand-ins for archinstall, which isn't installed here."""
    stubs = {name: mock.MagicMock() for name in MODULES}
    stubs["orchestrator"] = mock.MagicMock()
    stubs["orchestrator.ui"] = mock.MagicMock()
    with mock.patch.dict(sys.modules, stubs):
        spec = importlib.util.spec_from_file_location("orchestrator.archinstall_adapter", ADAPTER)
        module = importlib.util.module_from_spec(spec)
        module.__package__ = "orchestrator"
        spec.loader.exec_module(module)
    return module


class Installer44:
    def __init__(self):
        self.calls = []

    def sanity_check(self, offline=False, skip_ntp=False, skip_wkd=False):
        self.calls.append({"offline": offline, "skip_ntp": skip_ntp, "skip_wkd": skip_wkd})


class Installer45:
    def __init__(self):
        self.calls = []

    def sanity_check(self, skip_ntp=False, skip_wkd=False):
        self.calls.append({"skip_ntp": skip_ntp, "skip_wkd": skip_wkd})


class ArchinstallCompatTest(unittest.TestCase):
    def setUp(self):
        self.adapter = load_adapter()

    def test_archinstall_45_gets_no_offline_argument(self):
        installer = Installer45()
        self.adapter.sanity_check(installer)
        self.assertEqual(installer.calls, [{"skip_ntp": True, "skip_wkd": True}])

    def test_archinstall_44_still_skips_the_reflector_wait(self):
        installer = Installer44()
        self.adapter.sanity_check(installer)
        self.assertEqual(installer.calls, [{"offline": True, "skip_ntp": True, "skip_wkd": True}])

    def test_the_install_phase_goes_through_the_adapter(self):
        phases = (ADAPTER.parent / "phases_impl.py").read_text()
        self.assertIn("arch.sanity_check(installer)", phases)
        self.assertNotIn("installer.sanity_check(", phases)


if __name__ == "__main__":
    unittest.main()
