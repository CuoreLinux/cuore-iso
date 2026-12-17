"""Language and region (cuore's D114): the configurator asks for a region after
the keyboard, saves it in cuore_install, and the install points the new
system's formats at it with cuore-region-set; the language stays English."""

import json
import os
import re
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

CONFIGURATOR = ROOT / "configs/airootfs/root/configurator"
SUPPORTED = Path("/usr/share/i18n/SUPPORTED")


class FormatsTest(unittest.TestCase):
    def context_with(self, cuore_install):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        config = {"disk_config": {"mountpoint": "/mnt"}}
        if cuore_install is not None:
            config["cuore_install"] = cuore_install
        (root / "config.json").write_text(json.dumps(config))
        (root / "creds.json").write_text(json.dumps({"users": [{"username": "alex"}]}))
        with mock.patch.dict(os.environ, {
            "CUORE_INSTALL_CONFIG": str(root / "config.json"),
            "CUORE_INSTALL_CREDS": str(root / "creds.json"),
            "CUORE_INSTALL_STATE_DIR": str(root / "state"),
        }, clear=True):
            return context.InstallContext.from_env()

    def run_phase(self, cuore_install):
        ctx = self.context_with(cuore_install)
        with mock.patch.object(phases_impl, "_run_target_setup_command") as run:
            phases_impl.configure_formats(ctx)
        return run

    def test_the_chosen_region_is_set_in_the_new_system(self):
        run = self.run_phase({"mode": "full_disk", "formats": "sv_SE.UTF-8"})
        run.assert_called_once()
        self.assertEqual(run.call_args.args[1], ["/usr/bin/cuore-region-set", "sv_SE.UTF-8"])
        self.assertNotIn("user", run.call_args.kwargs, "formats are set as root")

    def test_regions_with_a_modifier_or_no_codeset_are_set(self):
        for region in ("sr_RS@latin", "ky_KG", "ca_ES@valencia"):
            with self.subTest(region=region):
                run = self.run_phase({"formats": region})
                self.assertEqual(run.call_args.args[1][-1], region)

    def test_no_region_or_english_us_changes_nothing(self):
        # An autoinstall drive may name no region, or have no cuore_install.
        for cuore_install in (None, {"mode": "full_disk"}, {"formats": ""}, {"formats": "en_US.UTF-8"}):
            with self.subTest(cuore_install=cuore_install):
                self.run_phase(cuore_install).assert_not_called()

    def test_a_malformed_region_is_refused(self):
        for region in ("sv_SE.UTF-8; rm -rf /", "../etc", "-x", "sv SE"):
            with self.subTest(region=region), self.assertRaises(RuntimeError):
                self.run_phase({"formats": region})

    def test_every_region_glibc_supports_passes_the_check(self):
        if not SUPPORTED.is_file():
            self.skipTest("no glibc locale list here")
        for line in SUPPORTED.read_text().splitlines():
            name, _, charset = line.partition(" ")
            # Locales with no territory (C, eo, syr, tok) aren't regions.
            if charset != "UTF-8" or "_" not in name:
                continue
            with self.subTest(region=name):
                self.assertTrue(phases_impl._REGION_PATTERN.fullmatch(name))

    def test_formats_are_set_after_the_system_and_before_the_user(self):
        names = [name for name, _ in main.build_phases(None)]
        self.assertIn("Setting formats", names)
        self.assertEqual(names.index("Setting formats"), names.index("Configuring system") + 1)


class ConfiguratorTest(unittest.TestCase):
    def setUp(self):
        self.source = CONFIGURATOR.read_text()

    # Its place right after the keyboard, and Esc going back to it, are in
    # test_install_flow.py (cuore D128).
    def test_the_region_screen_asks_for_formats(self):
        region_step = re.search(r"^region_step\(\) \{\n(.*?)^\}", self.source, re.S | re.M).group(1)
        self.assertIn("Language and region", region_step)
        self.assertIn("cuore_prompt_formats", region_step)

    def test_both_install_modes_save_the_region_and_the_summary_shows_it(self):
        self.assertEqual(self.source.count('"formats": "$formats",'), 2)
        self.assertIn('"$(_ "Language and region")" "$formats_label"', self.source)
        # The language itself stays English.
        self.assertEqual(self.source.count('"sys_lang": "en_US.UTF-8"'), 2)


if __name__ == "__main__":
    unittest.main()
