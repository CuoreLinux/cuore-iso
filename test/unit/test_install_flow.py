"""The guided install (cuore's D128): the screens in their final order, Esc
going back a step, a summary that installs only when confirmed and can send
you to any one screen and back, a visible encryption choice, and Cuore's
colours on every screen. The configurator's own functions run here in bash,
with the screens stubbed and gum scripted."""

import re
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CONFIGURATOR = ROOT / "configs/airootfs/root/configurator"
AUTOMATED = ROOT / "configs/airootfs/root/.automated_script.sh"
DASHBOARD = ROOT / "configs/airootfs/usr/local/bin/cuore-install-dashboard"

ORDER = ["keyboard_step", "region_step", "account_step", "hostname_step",
         "timezone_step", "install_disk_step", "terminal_step", "theme_step",
         "sizes_step", "extras_step"]


def function(source, name):
    match = re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", source, re.M | re.S)
    assert match, f"no {name} in the configurator"
    return match.group(0)


def array(source, name):
    match = re.search(rf"^{name}=\(.*?\)\n", source, re.M | re.S)
    assert match, f"no {name} in the configurator"
    return match.group(0)


class FlowTest(unittest.TestCase):
    source = CONFIGURATOR.read_text()

    def run_bash(self, script, functions, gum=""):
        """Runs SCRIPT after the named configurator functions, with every
        step stubbed to log its name and return the next status from
        $tmp/status.<step> (one per call, 0 when they run out)."""
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (tmp / "gum").write_text(gum)
        stubs = "\n".join(
            f'{name}() {{ echo {name} >>"$T/log"; next_status {name}; }}' for name in ORDER
        )
        program = textwrap.dedent("""\
            T=%s
            CUORE_FORM_BACK=1
            CORAL=1 CREAM=7 DIM=8
            # The message helpers (cuore D153), untranslated.
            _() { printf '%%s' "$1"; }
            _f() { local f=$1; shift; printf "$f" "$@"; }
            PADDING_LEFT=0 PADDING_LEFT_SPACES=""
            next_status() {
              local file="$T/status.$1" first
              [[ -s $file ]] || return 0
              first=$(head -n 1 "$file"); sed -i 1d "$file"
              return "$first"
            }
            abort() { echo abort >>"$T/log"; exit 3; }
            screen() { echo "screen $1" >>"$T/log"; }
            # gum: confirm returns the next scripted status; choose prints the next line.
            gum() {
              local line
              line=$(head -n 1 "$T/gum"); sed -i 1d "$T/gum"
              echo "gum $*" >>"$T/log"
              case $1 in
              confirm) return "${line:-0}" ;;
              *) [[ $line == ESC ]] && return 1; printf '%%s\\n' "$line" ;;
              esac
            }
            """) % tmp
        program += array(self.source, "INSTALL_STEPS") + array(self.source, "STEP_NAMES")
        program += stubs + "\n" + "".join(function(self.source, f) for f in functions)
        program += script
        return tmp, subprocess.run(["bash", "-c", program], capture_output=True, text=True)

    def log(self, tmp):
        return (tmp / "log").read_text().split("\n")[:-1] if (tmp / "log").exists() else []

    def test_the_screens_come_in_their_final_order(self):
        steps = re.search(r"^INSTALL_STEPS=\((.*?)\)", self.source, re.M).group(1).split()
        self.assertEqual(steps, ORDER)
        names = re.findall(r'\$\(_ "([^"]+)"\)', re.search(r"^STEP_NAMES=\((.*?)\)$", self.source, re.M | re.S).group(1))
        self.assertEqual(names, ["Keyboard", "Language and region", "Account", "Computer name",
                                 "Time zone", "Disk and encryption", "Terminal", "Theme",
                                 "Text and pointer size", "Extras"])
        flow = self.source[self.source.index("greeter\n\n# Keyboard, language"):]
        self.assertLess(flow.index("run_steps"), flow.index("summary_step"))
        self.assertLess(flow.index("summary_step"), flow.index("write_user_files"),
                        "nothing is written before the summary is confirmed")

    def test_each_step_runs_once_in_order(self):
        tmp, result = self.run_bash("run_steps\n", ["run_steps"])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.log(tmp), ORDER)

    def test_esc_goes_back_one_step_and_the_first_stays(self):
        tmp = None

        def go(statuses):
            nonlocal tmp
            script = "".join(f'printf "%s\\n" {" ".join(v)} >"$T/status.{k}"\n' for k, v in statuses.items())
            tmp, result = self.run_bash(script + "run_steps\n", ["run_steps"])
            self.assertEqual(result.returncode, 0, result.stderr)
            return self.log(tmp)

        log = go({"timezone_step": ["1"], "keyboard_step": ["1"]})
        self.assertEqual(log[:7], ["keyboard_step", "keyboard_step", "region_step", "account_step",
                                   "hostname_step", "timezone_step", "hostname_step"])
        self.assertEqual(log[-1], "extras_step")

    def test_each_screen_says_what_esc_does(self):
        # cuore D152: gum's help line doesn't, so a dim line under the title does.
        hints = "".join(f'{n}() {{ echo "{n}:$BACK_HINT" >>"$T/hints"; }}\n' for n in ORDER)
        tmp, result = self.run_bash(hints + 'run_steps\necho "after:$BACK_HINT" >>"$T/hints"\n'
                                    'change_step\necho "after change:$BACK_HINT" >>"$T/hints"\n',
                                    ["run_steps", "change_step"], gum="Theme\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        lines = (tmp / "hints").read_text().split("\n")[:-1]
        self.assertEqual(lines[0], "keyboard_step:")
        self.assertTrue(all(line.endswith(":Esc goes back a screen") for line in lines[1:len(ORDER)]), lines)
        self.assertEqual(lines[len(ORDER)], "after:")
        self.assertEqual(lines[len(ORDER) + 1], "theme_step:Esc returns to the summary")
        self.assertEqual(lines[len(ORDER) + 2], "after change:")
        self.assertIn('center_line "$BACK_HINT" "$DIM"', self.source)

    def test_ctrl_c_ends_the_installer(self):
        tmp, result = self.run_bash('echo 130 >"$T/status.account_step"\nrun_steps\n', ["run_steps"])
        self.assertEqual(result.returncode, 3)
        self.assertEqual(self.log(tmp)[-1], "abort")
        self.assertNotIn("hostname_step", self.log(tmp))

    def summary(self, gum, extra=""):
        script = textwrap.dedent("""\
            summary_rows() { echo "Disk|$disk"; }
            disk=/dev/vda install_target=%s
            summary_step && echo installed >>"$T/log"
            """)
        return self.run_bash(script % (extra or "full_disk"), ["summary_step", "change_step"], gum)

    def test_the_summary_installs_only_when_confirmed(self):
        tmp, result = self.summary("0\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        log = self.log(tmp)
        self.assertIn("screen Ready to install", log)
        confirm = next(line for line in log if line.startswith("gum confirm"))
        self.assertIn("--default=false", confirm, "Return alone doesn't install")
        self.assertIn("Install Cuore", confirm)
        self.assertIn("Change something", confirm)
        self.assertEqual(log[-1], "installed")
        self.assertIn("Everything on /dev/vda will be erased.", result.stdout)

    def test_the_summary_says_free_space_installs_keep_the_rest(self):
        _, result = self.summary("0\n", "free_space")
        self.assertIn("Everything else on it is kept.", result.stdout)
        self.assertNotIn("erased", result.stdout)

    def test_change_something_shows_one_screen_and_comes_back(self):
        tmp, result = self.summary("1\nTerminal\n0\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        log = self.log(tmp)
        steps = [line for line in log if line.endswith("_step")]
        self.assertEqual(steps, ["terminal_step"])
        self.assertEqual(log.count("screen Ready to install"), 2)
        self.assertEqual(log[-1], "installed")

    def test_esc_on_the_changed_screen_or_the_list_comes_back(self):
        tmp, result = self.run_bash(textwrap.dedent("""\
            summary_rows() { echo "Disk|$disk"; }
            disk=/dev/vda install_target=full_disk
            echo 1 >"$T/status.hostname_step"
            summary_step && echo installed >>"$T/log"
            """), ["summary_step", "change_step"], "1\nESC\n1\nComputer name\n0\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        log = self.log(tmp)
        self.assertEqual([line for line in log if line.endswith("_step")], ["hostname_step"])
        self.assertEqual(log.count("screen Ready to install"), 3)
        self.assertEqual(log[-1], "installed")

    def test_ctrl_c_on_the_summary_ends_the_installer(self):
        tmp, result = self.summary("130\n")
        self.assertEqual(result.returncode, 3)
        self.assertNotIn("installed", self.log(tmp))

    def test_encryption_is_a_visible_choice_encrypted_first(self):
        for answer, expected in (("Encrypt the disk (recommended)", "true"),
                                 ("Don't encrypt the disk", "false")):
            with self.subTest(answer=answer):
                tmp, result = self.run_bash(
                    'say() { :; }\nencryption_form\necho "encrypt=$encrypt_installation"\n',
                    ["encryption_form"], answer + "\n")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(f"encrypt={expected}", result.stdout)
                choose = next(line for line in self.log(tmp) if line.startswith("gum choose"))
                self.assertLess(choose.index("Encrypt the disk"), choose.index("Don't encrypt"))
        self.assertNotIn("Ctrl+C for unencrypted", self.source)

    def test_esc_on_encryption_goes_back_to_the_disk_list(self):
        # run_bash stubs install_disk_step, so the real one runs here under another name.
        body = function(self.source, "install_disk_step").replace("install_disk_step()", "disk_step_real()", 1)
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        script = textwrap.dedent("""\
            T=%s
            CUORE_FORM_BACK=1
            disk_form() { echo disk_form >>"$T/log"; }
            select_installation() { install_target=full_disk; }
            n=0
            encryption_form() { n=$((n + 1)); echo encryption_form >>"$T/log"; ((n > 1)) || return 1; encrypt_installation=true; }
            free_space_layout() { echo layout >>"$T/log"; }
            """) % tmp + body + "disk_step_real\n"
        result = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.log(tmp), ["disk_form", "encryption_form", "disk_form", "encryption_form"])

    def test_the_extras_are_named_on_the_summary(self):
        tmp, result = self.run_bash(textwrap.dedent("""\
            mkdir -p "$T/cuore/default/cuore"
            printf '# comment\\nhelix\\teditors\\tHelix\\tx\\nzed\\teditors\\tZed\\tx\\n' >"$T/cuore/default/cuore/catalog.tsv"
            CHOOSER_DIR=$T EXTRAS_FILE=$T/picks terminal=ghostty
            # The chooser keeps the terminal in its picks as already installed;
            # it has its own line on the summary.
            printf '# picks\\nhelix\\nghostty\\nzed\\neditor zed\\n' >"$EXTRAS_FILE"
            extras_summary
            printf '# picks\\n' >"$EXTRAS_FILE"
            extras_summary
            """), ["extras_picked", "extras_summary"])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.split("\n")[:2], ["Helix, Zed", "None"])


class NamesTest(unittest.TestCase):
    def test_no_function_is_defined_twice(self):
        # A screen named disk_step once replaced disk-partitioning.sh's
        # disk_step, so the free-space install showed the disk screen again
        # instead of partitioning.
        helpers = ROOT / "configs/airootfs/usr/share/cuore-iso"
        sources = [CONFIGURATOR, helpers / "disk-partitioning.sh", helpers / "connect.sh",
                   ROOT.parent / "cuore/install/provisioning/setup-form.sh"]
        seen = {}
        for path in sources:
            if not path.exists():
                continue
            for name in re.findall(r"^([A-Za-z_][A-Za-z0-9_]*)\(\) \{", path.read_text(), re.M):
                self.assertNotIn(name, seen, f"{name} is in both {seen.get(name)} and {path.name}")
                seen[name] = path.name


class FreeSpaceTest(unittest.TestCase):
    def test_the_new_esp_is_mounted_as_fat(self):
        # Without -t, mount guessed the type of the just-formatted partition
        # and failed ("Can't find a SQUASHFS superblock"), found in the VM.
        source = CONFIGURATOR.read_text()
        self.assertIn('disk_step "$(_ "mounting the ESP")" mount -t vfat "$efi_dev" /mnt"$esp_mount_in_target"', source)


class LookTest(unittest.TestCase):
    def test_the_live_console_has_cuores_colours(self):
        script = AUTOMATED.read_text()
        for colour in ("P01a1817", "P1e5677a", "P7e6ddcf"):
            self.assertIn(colour, script)
        self.assertIn("export CUORE_CONSOLE_PALETTE=cuore", script, "the chooser keeps it (cuore D128)")
        self.assertNotIn("tokyo", script.lower())

    def test_every_screen_draws_the_logo_in_coral_and_cream(self):
        source = CONFIGURATOR.read_text()
        logo = function(source, "draw_logo")
        self.assertIn('"$CORAL" "${line:0:28}" "$CREAM" "${line:28}"', logo)
        screen = function(source, "screen")
        self.assertIn("draw_logo", screen)
        self.assertIn("center_line", screen)
        self.assertNotIn("--foreground 2", source, "upstream's green is gone")
        for step in ORDER[:-1]:
            body = function(source, step)
            self.assertTrue("screen " in body or "disk_form" in body, step)

    def test_the_chooser_draws_on_the_screen_not_the_log(self):
        # The configurator's output goes through tee, so the chooser saw no
        # terminal and left out its logo and centring.
        self.assertIn('--installed="$terminal" >/dev/tty', function(CONFIGURATOR.read_text(), "run_chooser"))

    def test_the_progress_and_finish_screens_match(self):
        dashboard = DASHBOARD.read_text()
        self.assertNotIn("GREEN", dashboard)
        self.assertIn('"$CORAL" "${line:0:28}" "$WHITE" "${line:28}"', dashboard)
        self.assertIn('GUM_CONFIRM_SELECTED_BACKGROUND:-1}', dashboard)


if __name__ == "__main__":
    unittest.main()
