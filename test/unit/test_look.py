"""The Theme and Text and pointer size screens (cuore's D147): the configurator asks
after the terminal, shows the picks in the summary, saves them in cuore_install,
and the install writes them for the user before user setup reads them."""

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


class LookTest(unittest.TestCase):
    def context_with(self, look):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        target = root / "target"
        for theme in ("cuore", "laguna"):
            colors = target / "usr/share/cuore/themes" / theme / "colors.toml"
            colors.parent.mkdir(parents=True)
            colors.write_text('mode = "dark"\n')
        (root / "config.json").write_text(json.dumps({"cuore_install": {"target_mount": str(target), **look}}))
        (root / "creds.json").write_text(json.dumps({"users": [{"username": "alex"}]}))
        with mock.patch.dict(os.environ, {
            "CUORE_INSTALL_CONFIG": str(root / "config.json"),
            "CUORE_INSTALL_CREDS": str(root / "creds.json"),
            "CUORE_INSTALL_STATE_DIR": str(root / "state"),
        }, clear=True):
            return context.InstallContext.from_env()

    def test_an_answers_file_without_a_look_gets_the_defaults(self):
        self.assertEqual(phases_impl._install_look(self.context_with({})), ("cuore", "12", "24"))

    def test_the_picks_are_taken(self):
        ctx = self.context_with({"theme": "laguna", "text_size": "16", "pointer_size": "32"})
        self.assertEqual(phases_impl._install_look(ctx), ("laguna", "16", "32"))

    def test_anything_cuore_does_not_offer_is_refused(self):
        for look in ({"theme": "nope"}, {"theme": "../../etc"}, {"theme": "laguna; rm -rf /"},
                     {"text_size": "13"}, {"text_size": "16; x"}, {"pointer_size": "30"}):
            with self.subTest(look=look), self.assertRaises(RuntimeError):
                phases_impl._install_look(self.context_with(look))

    def test_the_look_is_written_as_the_user_before_user_setup(self):
        ctx = self.context_with({"theme": "laguna", "text_size": "20", "pointer_size": "48"})
        with mock.patch.object(phases_impl, "_run_target_setup_command") as run:
            phases_impl.run_chroot_finalizer(ctx)
        first, second = run.call_args_list
        self.assertEqual(first.kwargs["user"], "alex")
        script = first.args[1][-1]
        self.assertIn("printf 'theme=%s\\ntext_size=%s\\npointer_size=%s\\n' laguna 20 48", script)
        self.assertIn(">~/.local/state/cuore/install-look", script)
        self.assertEqual(second.args[1][0], "/usr/bin/cuore-provision-user")

    def test_the_configurator_asks_after_the_terminal_and_saves_the_picks(self):
        source = CONFIGURATOR.read_text()
        steps = re.search(r"^INSTALL_STEPS=\((.*)\)$", source, re.M).group(1).split()
        self.assertEqual(steps[steps.index("terminal_step") + 1:steps.index("terminal_step") + 3],
                         ["theme_step", "sizes_step"])
        self.assertIn('cuore_prompt_theme "$CHOOSER_DIR/cuore/themes"', source)
        self.assertIn('"$(_ "Theme")" "$theme_label"', source)
        self.assertIn('"$(_f "Text %s, pointer %s" "$text_size_label" "$pointer_size_label")"', source)
        for field in ('"theme": "$theme",', '"text_size": "$text_size",', '"pointer_size": "$pointer_size",'):
            self.assertEqual(source.count(field), 2, field)


if __name__ == "__main__":
    unittest.main()
