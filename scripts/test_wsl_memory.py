"""Exercise the opt-in Docker Desktop memory policy without touching kernel settings."""
import configparser
import shlex
import socket
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml


ROLE = Path(__file__).resolve().parents[1] / "ansible/roles/wsl_host_stack"
FILES = ROLE / "files"
SERVICE = FILES / "platform-wsl-memory.service"
WATCH = FILES / "platform-wsl-memory.path"


class WslMemoryTests(unittest.TestCase):
    def test_opt_in_scoped_to_wsl_desktop_socket(self):
        self.assertIs(yaml.safe_load((ROLE / "defaults/main.yml").read_text())["platform_wsl_memory_protection"], False)
        for unit in (SERVICE, WATCH):
            self.assertIn("ConditionVirtualization=wsl", unit.read_text())
            self.assertIn("WantedBy=multi-user.target", unit.read_text())
        self.assertIn("ConditionPathIsDirectory=/mnt/wsl/docker-desktop/shared-sockets", SERVICE.read_text())
        path = configparser.ConfigParser()
        path.read(WATCH)
        self.assertEqual(dict(path["Path"]), {"pathchanged": "/run/docker.sock"})
        check, flag, name = shlex.split(next(line.split("=", 1)[1] for line in SERVICE.read_text().splitlines()
                                             if line.startswith("ExecCondition=")))
        self.assertEqual((flag, name), ("-S", "/run/docker.sock"))
        with tempfile.TemporaryDirectory() as temp, socket.socket(socket.AF_UNIX) as sock:
            target = str(Path(temp) / "docker.sock")
            self.assertNotEqual(subprocess.run([check, flag, target]).returncode, 0)
            sock.bind(target)
            subprocess.run([check, flag, target], check=True)

    def test_read_complete_kernel_values_without_writes(self):
        # A procfs sysctl can return EOF after the first single-byte read.
        # Regular files cannot reproduce that behavior. Run only the reader.
        commands = [shlex.split(line.split("=", 1)[1]) for line in SERVICE.read_text().splitlines()
                    if line.startswith("ExecStart=")]
        self.assertEqual(len(commands), 2)
        for command, key in zip(commands, ("compaction_proactiveness", "watermark_boost_factor")):
            path = Path("/proc/sys/vm") / key
            if not path.exists():
                self.skipTest(f"kernel does not expose {path}")
            shell, flags, script = command
            reader = script.split(";", 1)[0].replace("$$", "$")
            self.assertNotIn("sysctl", reader)
            actual = subprocess.check_output([shell, flags, reader + '; echo "$value"'], text=True)
            self.assertEqual(actual.strip(), path.read_text().strip())

    def test_only_zero_values_change_and_repeat_is_idle(self):
        commands = [shlex.split(line.split("=", 1)[1]) for line in SERVICE.read_text().splitlines()
                    if line.startswith("ExecStart=")]
        self.assertEqual(len(commands), 2)
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            # Stand in for sysctl inside this test directory. Never run the real binary.
            writer = root / "writer"
            writer.write_text('set -eu\ntest "$1" = -w\necho "$2" >> changes\n'
                              'name=${2%%=*}\necho "${2#*=}" > "${name#vm.}"\n')
            names = ("compaction_proactiveness", "watermark_boost_factor")
            for initial, expected in [((0, 0), (20, 15000)), ((8, 0), (8, 15000)),
                                      ((0, 11), (20, 11)), ((9, 23), (9, 23))]:
                (root / "changes").write_text("")
                for key, value in zip(names, initial):
                    (root / key).write_text(f"{value}\n")
                for _ in range(2):
                    for shell, flags, script in commands:
                        self.assertEqual((shell, flags), ("/bin/sh", "-ec"))
                        script = script.replace("/proc/sys/vm/", "./").replace("/usr/sbin/sysctl", "/bin/sh writer")
                        subprocess.run([shell, flags, script.replace("$$", "$")], cwd=root, check=True)
                    self.assertEqual(tuple(int((root / k).read_text()) for k in names), expected)
                    self.assertEqual(len((root / "changes").read_text().splitlines()), initial.count(0))


if __name__ == "__main__":
    unittest.main()
