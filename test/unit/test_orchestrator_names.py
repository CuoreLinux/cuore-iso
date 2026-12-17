"""Every name the orchestrator uses is defined: the first full install from the
ISO stopped on two that a removal (cuore D107) left behind, which no other test
reached. A small pyflakes, since pyflakes isn't in the test container."""

import ast
import builtins
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
ORCHESTRATOR = ROOT / "configs/airootfs/usr/share/cuore-iso/orchestrator"
sys.path.insert(0, str(ORCHESTRATOR.parent))
sys.modules.setdefault(
    "orchestrator.archinstall_adapter",
    types.ModuleType("orchestrator.archinstall_adapter"),
)
from orchestrator import phases_impl  # noqa: E402


def undefined_names(source: str) -> set[str]:
    tree = ast.parse(source)
    defined = set(dir(builtins))
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            defined.add(node.name)
        elif isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            defined.add(node.id)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            defined.update((alias.asname or alias.name).split(".")[0] for alias in node.names)
        elif isinstance(node, ast.arg):
            defined.add(node.arg)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            defined.add(node.name)
    used = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)}
    return used - defined


class OrchestratorNamesTest(unittest.TestCase):
    def test_every_name_is_defined(self):
        for path in sorted(ORCHESTRATOR.glob("*.py")):
            with self.subTest(file=path.name):
                self.assertEqual(undefined_names(path.read_text()), set())

    def test_the_check_finds_an_undefined_name(self):
        self.assertEqual(undefined_names("def f():\n    return _gone()\n"), {"_gone"})

    def test_early_packages_are_only_the_bootstrap_ones(self):
        installer = mock.MagicMock()
        with mock.patch.object(phases_impl, "_early_bootstrap_packages", return_value=["cuore-settings"]):
            phases_impl._install_early_packages(installer)
        installer.add_additional_packages.assert_called_once_with(["cuore-settings"])


if __name__ == "__main__":
    unittest.main()
