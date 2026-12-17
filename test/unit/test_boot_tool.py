"""bin/cuore-iso-boot, the windowed VM for trying an ISO by hand: its disk
stays out of /tmp, which is RAM on many systems, and the VM
leaves memory for the host (cuore's D131)."""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BOOT = (ROOT / "bin/cuore-iso-boot").read_text()


class BootToolTest(unittest.TestCase):
    def test_the_disk_and_firmware_vars_stay_out_of_tmp(self):
        for name in ("DISK", "OVMF_VARS"):
            default = re.search(rf'^{name}="\$\{{CUORE_VM_{name}:-([^}}]*)\}}"', BOOT, re.M).group(1)
            self.assertFalse(default.startswith("/tmp"), default)
            self.assertIn("test-runs/", default)

    def test_the_vm_leaves_memory_for_the_laptop(self):
        self.assertIn("-m 6144", BOOT)
        self.assertNotIn("-m 8192", BOOT)
        self.assertIn('-smp 4', BOOT)


if __name__ == "__main__":
    unittest.main()
