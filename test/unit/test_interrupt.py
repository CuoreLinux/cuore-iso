"""A cancelled install is ended with SIGTERM. The orchestrator turns that into
the exception Ctrl+C raises, so a phase's `finally` still runs and takes back
what it handed out for its own duration: the extras' passwordless sudo rule and
the trimmed pacman.conf (cuore D190)."""

import subprocess
import sys
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PACKAGE = ROOT / "configs/airootfs/usr/share/cuore-iso"


class InterruptTest(unittest.TestCase):
    def run_script(self, install_handler: bool) -> subprocess.CompletedProcess:
        script = textwrap.dedent(
            f"""
            import os, signal, sys, time
            sys.path.insert(0, {str(PACKAGE)!r})
            from orchestrator import main
            if {install_handler!r}:
                signal.signal(signal.SIGTERM, main._stop_like_an_interrupt)
            try:
                os.kill(os.getpid(), signal.SIGTERM)
                time.sleep(5)
            finally:
                print("cleaned up", flush=True)
            """
        )
        return subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=30)

    def test_sigterm_runs_the_cleanup(self):
        self.assertIn("cleaned up", self.run_script(True).stdout)

    def test_without_the_handler_sigterm_skips_the_cleanup(self):
        # What the handler is for: Python's default dies with nothing run.
        self.assertNotIn("cleaned up", self.run_script(False).stdout)

    def test_main_installs_the_handler_before_anything_else(self):
        source = (PACKAGE / "orchestrator/main.py").read_text()
        body = source.split("def main() -> int:", 1)[1]
        self.assertLess(body.index("signal.signal(signal.SIGTERM"), body.index("InstallContext.from_env()"))
        self.assertIn("signal.signal(signal.SIGHUP", body)


if __name__ == "__main__":
    unittest.main()
