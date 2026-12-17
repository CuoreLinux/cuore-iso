"""The Wi-Fi network picked on the Connect to the internet screen is known to
the installed system (cuore D182): the live system's iwd network files become
NetworkManager connections only root can read."""

import configparser
import json
import os
import stat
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


class WifiTest(unittest.TestCase):
    def keep(self, networks):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        target = root / "mnt"
        target.mkdir()
        iwd = root / "iwd"
        if networks is not None:
            iwd.mkdir()
            for name, text in networks.items():
                (iwd / name).write_text(text)
        (root / "config.json").write_text(json.dumps({"cuore_install": {"target_mount": str(target)}}))
        (root / "creds.json").write_text(json.dumps({"users": [{"username": "alex"}]}))
        env = {
            "CUORE_INSTALL_CONFIG": str(root / "config.json"),
            "CUORE_INSTALL_CREDS": str(root / "creds.json"),
            "CUORE_INSTALL_STATE_DIR": str(root / "state"),
        }
        with mock.patch.dict(os.environ, env, clear=True):
            ctx = context.InstallContext.from_env()
        with mock.patch.object(phases_impl, "IWD_NETWORKS", iwd):
            phases_impl.keep_wifi(ctx)
        return target / "etc/NetworkManager/system-connections"

    def read(self, path):
        # NetworkManager's key files are read without interpolation; the
        # escapes are undone the way GKeyFile does.
        parser = configparser.RawConfigParser()
        parser.optionxform = str
        parser.read_string(path.read_text())
        return parser

    def unescape(self, value):
        out, i = "", 0
        while i < len(value):
            if value[i] == "\\" and i + 1 < len(value):
                out += {"s": " ", "n": "\n", "r": "\r", "t": "\t", "\\": "\\"}[value[i + 1]]
                i += 2
            else:
                out += value[i]
                i += 1
        return out

    def ssid(self, parser):
        return bytes(int(byte) for byte in parser["wifi"]["ssid"].split(";") if byte)

    def test_a_network_with_a_password_is_kept(self):
        connections = self.keep({"Home Net.psk": "[Security]\nPreSharedKey=ab12\nPassphrase=correct horse\n"})
        parser = self.read(connections / "Home Net.nmconnection")
        self.assertEqual(parser["connection"]["type"], "wifi")
        self.assertEqual(parser["connection"]["id"], "Home Net")
        self.assertEqual(self.ssid(parser), b"Home Net")
        self.assertEqual(parser["wifi-security"]["key-mgmt"], "wpa-psk")
        self.assertEqual(parser["wifi-security"]["psk"], "correct horse")
        self.assertEqual(parser["ipv4"]["method"], "auto")

    def test_only_root_can_read_it(self):
        connections = self.keep({"Home.psk": "[Security]\nPassphrase=secret\n"})
        self.assertEqual(stat.S_IMODE((connections / "Home.nmconnection").stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(connections.stat().st_mode), 0o700)

    def test_an_open_network_has_no_security(self):
        connections = self.keep({"Cafe.open": ""})
        parser = self.read(connections / "Cafe.nmconnection")
        self.assertEqual(self.ssid(parser), b"Cafe")
        self.assertNotIn("wifi-security", parser)

    def test_a_name_iwd_wrote_as_hex(self):
        name = "Café/5G".encode()
        connections = self.keep({f"={name.hex()}.psk": "[Security]\nPassphrase=secret\n"})
        files = list(connections.iterdir())
        self.assertEqual(len(files), 1)
        self.assertNotIn("/", files[0].name[:-len(".nmconnection")])
        self.assertEqual(self.ssid(self.read(files[0])), name)

    def test_a_password_with_escapes_survives(self):
        password = " lead\\back slash; semi "
        iwd = "\\s" + password[1:].replace("\\", "\\\\")
        connections = self.keep({"Home.psk": f"[Security]\nPassphrase={iwd}\n"})
        raw = [line for line in (connections / "Home.nmconnection").read_text().splitlines() if line.startswith("psk=")][0]
        self.assertEqual(self.unescape(raw[len("psk="):]), password)

    def test_a_key_without_its_passphrase_is_kept(self):
        key = "0f" * 32
        connections = self.keep({"Home.psk": f"[Security]\nPreSharedKey={key}\n"})
        self.assertEqual(self.read(connections / "Home.nmconnection")["wifi-security"]["psk"], key)

    def test_a_hidden_network_stays_hidden(self):
        connections = self.keep({"Home.psk": "[Security]\nPassphrase=secret\n\n[Settings]\nHidden=true\n"})
        self.assertEqual(self.read(connections / "Home.nmconnection")["wifi"]["hidden"], "true")

    def test_the_password_is_not_logged(self):
        with mock.patch.object(phases_impl, "info") as info, mock.patch.object(phases_impl, "error") as error:
            self.keep({"Home.psk": "[Security]\nPassphrase=topsecret\n"})
        for call in info.call_args_list + error.call_args_list:
            self.assertNotIn("topsecret", str(call))

    def test_other_networks_are_left_out(self):
        connections = self.keep({"Work.8021x": "[Security]\nEAP-Method=PEAP\n", "Empty.psk": "[Security]\n"})
        self.assertFalse(connections.exists())

    def test_a_cable_install_writes_nothing(self):
        self.assertFalse(self.keep(None).exists())
        self.assertFalse(self.keep({}).exists())

    def test_it_runs_after_the_extras(self):
        source = (ROOT / "configs/airootfs/usr/share/cuore-iso/orchestrator/main.py").read_text()
        self.assertLess(source.index("install_extras),"), source.index('("Keeping your Wi-Fi",'))
        self.assertLess(source.index("keep_wifi),"), source.index("validate_boot),"))


if __name__ == "__main__":
    unittest.main()
