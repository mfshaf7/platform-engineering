"""Exercise Linux transport boundaries without touching the installed listener."""
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

import install_local_recovery as installer
import local_recovery as local


class LocalRecovery(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(local, 'SOCKET', self.folder/'test.sock'))
        self.uid = os.getuid() or 1000

    def test_unprivileged_peer_cannot_impersonate_manager(self):
        with socket.socket(socket.AF_UNIX) as listener, socket.socket(socket.AF_UNIX) as channel:
            listener.bind(str(local.SOCKET))
            listener.listen()
            local.SOCKET.chmod(0o660)
            with self.assertRaisesRegex(ValueError, 'unsafe recovery socket'):
                local.connect(channel)
            local.SOCKET.chmod(0o600)
            with self.assertRaisesRegex(ValueError, 'unexpected recovery listener'):
                local.connect(channel)
            with listener.accept()[0] as peer:
                with self.assertRaisesRegex(ValueError, 'wrong operator'):
                    local.read_request(peer, self.uid + 1)

    def test_request_cannot_select_a_path_or_command(self):
        for data in (b'check ../secret\n', b'repair;id\n', b'export /etc\n', b'check',
                     b'export ' + b'a'*65 + b'\n', b'install\n', b'apply\n'):
            a, b = socket.socketpair()
            with a, b, self.subTest(data=data), patch.object(local, 'peer', return_value=(1, self.uid, 1)):
                a.sendall(data)
                a.shutdown(socket.SHUT_WR)
                with self.assertRaisesRegex(ValueError, 'unsupported request'):
                    local.read_request(b, self.uid)

    def test_local_protocol_requires_exact_release(self):
        for release in (b'', b'yes\n', b'run\n'):
            with self.subTest(release=release), socket.socket(socket.AF_UNIX) as listener:
                local.SOCKET.unlink(missing_ok=True)
                listener.bind(str(local.SOCKET))
                local.SOCKET.chmod(0o600)
                listener.listen()
                seen = []
                def server():
                    with listener.accept()[0] as accepted:
                        seen.append(local.read_request(accepted, self.uid))
                        accepted.sendall(b'{"status":"ready"}\n')
                        seen.append(accepted.recv(16))
                        if seen[-1]:
                            accepted.sendall(b'{"status":"healthy"}\n')
                worker = threading.Thread(target=server, daemon=True)
                stdin, stdout = io.TextIOWrapper(io.BytesIO(release)), io.TextIOWrapper(io.BytesIO())
                # Simulate PID 1 and the enrolled UID only. The socket and protocol are real.
                with patch.object(local, 'peer', return_value=(1, self.uid, 1)), \
                     patch.object(sys, 'stdin', stdin), patch.object(sys, 'stdout', stdout):
                    worker.start()
                    result = local.client('check')
                    worker.join(3)
                    self.assertFalse(worker.is_alive())
                    self.assertEqual(seen, ['check', b'run\n' if release == b'run\n' else b''])
                    self.assertEqual(result, 0 if release == b'run\n' else 1)
                    self.assertEqual(b'healthy' in stdout.buffer.getvalue(), release == b'run\n')

    def test_different_enrollment_or_redirected_volume_cannot_run_tar(self):
        roots = ['pvc-'+'a'*36+'_demo_files']
        key = hashlib.sha256(json.dumps(roots).encode()).hexdigest()
        with patch.object(local, 'STORAGE', self.folder):
            path = self.folder/roots[0]
            path.mkdir()
            self.assertEqual(local.volume_command(roots, key)[-1], path.name)
            for bad in [[], ['../outside'], ['--help'], roots*2, ['pvc-'+'a'*36+'_demo_other']]:
                with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, 'enrollment'):
                    local.volume_command(bad, key)
            path.rmdir()
            path.symlink_to(self.folder)
            with self.assertRaisesRegex(ValueError, 'unsafe volume'):
                local.volume_command(roots, key)

    def test_root_rechecks_volume_identity_and_binding_before_export(self):
        leaf = 'pvc-'+'a'*36+'_demo_files'
        item = dict(metadata=dict(name=leaf.split('_')[0]), status=dict(phase='Bound'),
                    spec=dict(local=dict(path=str(local.STORAGE/leaf)),
                              claimRef=dict(namespace='demo', name='files')))
        with patch.object(subprocess, 'check_output') as get:
            get.return_value = json.dumps(dict(items=[item])).encode()
            local.check_bindings([leaf])
            for field, key, value in ((item['status'], 'phase', 'Released'),
                                      (item['spec']['claimRef'], 'namespace', 'other'),
                                      (item['spec']['local'], 'path', '/other')):
                with self.subTest(key=key), patch.dict(field, {key:value}):
                    get.return_value = json.dumps(dict(items=[item])).encode()
                    with self.assertRaisesRegex(ValueError, 'unbound or changed'):
                        local.check_bindings([leaf])

    def test_partial_export_is_rejected_even_if_archive_bytes_arrived(self):
        data = os.urandom(524288)
        restored = io.BytesIO()
        local.receive_export(io.BytesIO(data+local.END), restored)
        self.assertEqual(restored.getvalue(), data)
        for suffix in (b'', local.END[:-1], local.END+b'garbage'):
            with self.subTest(suffix=suffix), self.assertRaisesRegex(ValueError, 'incomplete export'):
                local.receive_export(io.BytesIO(data+suffix), io.BytesIO())

    def test_system_units_and_commissioning_inputs(self):
        for uid in (0, -1, 'root', '1000\nExecStart=other'):
            with self.subTest(uid=uid), self.assertRaisesRegex(ValueError, 'non-root'):
                installer.unit_files(uid)
        with patch.object(os, 'geteuid', return_value=1000), self.assertRaisesRegex(ValueError, 'invalid installation identity'):
            installer.install(self.uid, [], None)
        units = installer.unit_files(self.uid)
        for name, body in units.items():
            (self.folder/name).write_text(body)
        if shutil.which('systemd-analyze'):
            subprocess.run(['systemd-analyze', 'verify', *units], cwd=self.folder, check=True, timeout=15)
        self.assertIn('SocketMode=0600', units['platform-recovery.socket'])
        self.assertIn('SocketUser=' + str(self.uid), units['platform-recovery.socket'])


if __name__ == '__main__':
    unittest.main()
