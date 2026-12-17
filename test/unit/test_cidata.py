"""The repeatable VM install (cuore's D130): `make vm-test` installs from a
cidata drive whose answers are the configurator's own files, so they must
keep the configurator's shape as the screens change."""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CONFIGURATOR = (ROOT / "configs/airootfs/root/configurator").read_text()
HARNESS = (ROOT / "test/integration.d/base-test.sh").read_text()


def heredoc(source, target):
    """The last `cat <<-_EOF_ >target` / `cat >"$dir/target" <<EOF` body."""
    bodies = re.findall(rf"cat (?:<<-?_EOF_ >{target}|>\"\$dir/{target}\" <<EOF)\n(.*?)\n_?EOF_?\n", source, re.S)
    assert bodies, f"no {target} in the source"
    return bodies[-1]


def keys(text):
    return set(re.findall(r'"([A-Za-z_-]+)":', text))


class CidataTest(unittest.TestCase):
    def test_the_answers_have_the_configurators_shape(self):
        ours = keys(heredoc(HARNESS, "user_configuration.json"))
        configurator = keys(heredoc(CONFIGURATOR, "user_configuration.json"))
        self.assertEqual(ours, configurator)

    def test_encryption_is_answered_as_the_configurator_does(self):
        for source in (CONFIGURATOR, HARNESS):
            for key in ('"disk_encryption"', '"encryption_type": "luks"',
                        '"partitions": [ "8c2c2b92-1070-455d-b76a-56263bab24aa" ]'):
                self.assertIn(key, source)
        self.assertIn('ENCRYPT="${CUORE_INTEGRATION_ENCRYPT:-true}"', HARNESS, "encrypted by default")
        self.assertIn('echo "$ENCRYPT" >"$dir/user_encrypt_installation.txt"', HARNESS)

    def test_the_drive_is_made_with_what_the_host_has(self):
        # mtools may not be installed, and installing it is the owner's call.
        self.assertIn("bsdtar --format iso9660 --options 'iso9660:volume-id=CIDATA", HARNESS)
        self.assertNotIn("mcopy", HARNESS + (ROOT / "test/integration").read_text())

    def test_the_removed_owner_handover_is_not_asked_for(self):
        self.assertNotIn("defer_provisioning", HARNESS)

    def test_extras_travel_as_the_chooser_writes_them(self):
        self.assertIn('"$dir/user_extras.txt"', HARNESS)
        loader = (ROOT / "configs/airootfs/usr/local/bin/cuore-cidata-load").read_text()
        self.assertIn("user_extras.txt", loader)

    def test_the_disk_password_is_typed_at_every_boot(self):
        unlock = re.search(r"^unlock_disk_if_asked\(\) \{\n.*?^\}", HARNESS, re.M | re.S).group(0)
        self.assertIn('grep -Eqi "Disk password|password is required"', unlock)
        self.assertIn('type_text "$GUEST_PASSWORD"', unlock)
        install = re.search(r"^install_phase\(\) \{\n.*?^\}", HARNESS, re.M | re.S).group(0)
        self.assertIn("unlock_disk_if_asked", install)

    def test_make_vm_test_runs_it(self):
        makefile = (ROOT / "Makefile").read_text()
        self.assertRegex(makefile, r"(?m)^vm-test:")
        self.assertIn("test/integration $(or $(ISO)", makefile)
        scenario = (ROOT / "test/integration.d/installed-test.sh").read_text()
        self.assertIn("wait_for_boot", scenario)


if __name__ == "__main__":
    unittest.main()
