"""The terminal screen (cuore's D118): the configurator asks for one of four
terminals before the disk, saves it in cuore_install, the install adds it, and
the offline mirror carries all four."""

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
from orchestrator import context, phases_impl  # noqa: E402

CONFIGURATOR = ROOT / "configs/airootfs/root/configurator"
SETUP_FORMS = (
    Path("/cuore-source/install/provisioning/setup-form.sh"),
    ROOT.parent / "cuore/install/provisioning/setup-form.sh",
)


def setup_form_terminals():
    for candidate in SETUP_FORMS:
        if candidate.is_file():
            block = re.search(r"CUORE_TERMINALS=\$'(.*?)'\n", candidate.read_text(), re.S)
            assert block, f"no terminal list in {candidate}"
            return [line.split("|", 1)[0] for line in block.group(1).splitlines()]
    return None


class TerminalTest(unittest.TestCase):
    def context_with(self, cuore_install):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / "config.json").write_text(json.dumps({"cuore_install": cuore_install}))
        (root / "creds.json").write_text(json.dumps({"users": [{"username": "alex"}]}))
        with mock.patch.dict(os.environ, {
            "CUORE_INSTALL_CONFIG": str(root / "config.json"),
            "CUORE_INSTALL_CREDS": str(root / "creds.json"),
            "CUORE_INSTALL_STATE_DIR": str(root / "state"),
        }, clear=True):
            return context.InstallContext.from_env()

    def packages(self, cuore_install):
        ctx = self.context_with(cuore_install)
        base = mock.MagicMock()
        base.read_text.return_value = "hyprland\n# comment\nfoot-terminfo\n"
        with mock.patch.object(phases_impl, "Path", return_value=base), \
                mock.patch.object(phases_impl, "_early_packages", return_value=[]), \
                mock.patch.object(phases_impl, "_cuore_runtime_package", return_value="cuore"), \
                mock.patch.object(phases_impl, "_cuore_settings_package", return_value="cuore-settings"):
            return phases_impl._runtime_package_list(ctx)

    def test_the_chosen_terminal_is_installed(self):
        for terminal in ("alacritty", "foot", "ghostty", "kitty"):
            with self.subTest(terminal=terminal):
                packages = self.packages({"terminal": terminal})
                self.assertEqual(packages[-1], terminal)
                self.assertEqual(packages.count(terminal), 1)
                self.assertIn("hyprland", packages)

    def test_no_terminal_named_installs_none(self):
        for cuore_install in ({}, {"terminal": ""}):
            with self.subTest(cuore_install=cuore_install):
                packages = self.packages(cuore_install)
                self.assertFalse(set(packages) & set(phases_impl.TERMINALS))

    def test_an_unknown_terminal_is_refused(self):
        for terminal in ("xterm", "foot; rm -rf /", "--overwrite=*"):
            with self.subTest(terminal=terminal), self.assertRaises(RuntimeError):
                self.packages({"terminal": terminal})

    def test_the_offline_mirror_has_every_offered_terminal(self):
        listed = [line.strip() for line in (ROOT / "builder/terminals.packages").read_text().splitlines()
                  if line.strip() and not line.startswith("#")]
        self.assertEqual(sorted(listed), sorted(phases_impl.TERMINALS))
        build = (ROOT / "builder/build-iso.sh").read_text()
        self.assertIn("grep -hv '^#\\|^$' /builder/terminals.packages", build)

    def test_the_setup_form_offers_the_same_terminals(self):
        offered = setup_form_terminals()
        if offered is None:
            self.skipTest("no Cuore checkout to read the setup form from")
        self.assertEqual(sorted(offered), sorted(phases_impl.TERMINALS))


class ConfiguratorTest(unittest.TestCase):
    def setUp(self):
        self.source = CONFIGURATOR.read_text()

    # Its place after the disk and Esc going back are in test_install_flow.py
    # (cuore D128).
    def test_nothing_is_preselected(self):
        form = re.search(r"^terminal_step\(\) \{\n(.*?)^\}", self.source, re.S | re.M).group(1)
        self.assertIn("cuore_prompt_terminal", form)
        self.assertNotIn("--selected", form)

    def test_both_install_modes_save_the_terminal(self):
        self.assertEqual(self.source.count('"terminal": "$terminal",'), 2)


if __name__ == "__main__":
    unittest.main()
