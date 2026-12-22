"""One request per Linux socket. No caller-supplied executable, path or shell."""
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import stat
import struct
import subprocess
import sys

BASE = Path('/usr/local/lib/platform-engineering/runtime-integrity')
SOCKET = Path('/run/platform-recovery.sock')
STORAGE = Path('/var/lib/rancher/k3s/storage')
ACTIONS = ('check', 'confirm', 'repair')
ENV = {'HOME': '/root', 'PATH': '/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin'}
END = b'\nplatform-volume-export-complete-v1\n'
REQUEST = re.compile(rb'(?:check|confirm|repair|export [0-9a-f]{64})\n')


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def peer(channel):
    return struct.unpack('3i', channel.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))


def volume_command(roots, requested):
    require(isinstance(roots, list) and 0 < len(roots) <= 64 and
            all(isinstance(root, str) and len(root) < 256 and re.fullmatch(
                r'pvc-[0-9a-f-]{36}_[a-z0-9][a-z0-9-]*_[a-z0-9][a-z0-9.-]*', root)
                for root in roots) and len(set(roots)) == len(roots), 'invalid volume enrollment')
    require(hashlib.sha256(json.dumps(roots).encode()).hexdigest() == requested,
            'volume enrollment changed')
    require(STORAGE.resolve(strict=True) == STORAGE and
            all(stat.S_ISDIR((STORAGE / root).lstat().st_mode)
                and not os.path.ismount(STORAGE / root) for root in roots), 'unsafe volume')
    return ['/usr/bin/tar', '-C', str(STORAGE), '--format=gnu', '--one-file-system', '--anchored',
            '--wildcards-match-slash', '--exclude=*/*.lock', '--no-wildcards-match-slash',
            '--exclude=*/model-management/logins', '--exclude=*/.minio.sys/tmp',
            '--exclude=*/.minio.sys/multipart', '-czf', '-', '--', *roots]


def read_request(channel, operator):
    require(operator > 0 and peer(channel)[1] == operator, 'wrong operator')
    channel.settimeout(5)
    with channel.makefile('rb', buffering=0) as stream:
        data = stream.readline(80)
    require(REQUEST.fullmatch(data), 'unsupported request')
    channel.settimeout(None)
    return data.decode('ascii').strip()


def check_bindings(roots):
    inventory = json.loads(subprocess.check_output(
        ['/usr/local/bin/k3s', 'kubectl', 'get', 'pv', '-o', 'json'], timeout=30,
        stderr=subprocess.DEVNULL, env=ENV))
    paths = set()
    for item in inventory['items']:
        spec = item['spec']
        claim = spec.get('claimRef') or {}
        if item['status']['phase'] == 'Bound' and claim:
            leaf = '_'.join((item['metadata']['name'], claim['namespace'], claim['name']))
            if spec.get('local', {}).get('path') == str(STORAGE / leaf):
                paths.add(leaf)
    require(set(roots) <= paths, 'unbound or changed volume')


def serve(operator):
    require(os.geteuid() == 0 and Path(__file__) == BASE / 'local_recovery.py', 'wrong installation')
    with socket.fromfd(0, socket.AF_UNIX, socket.SOCK_STREAM) as channel:
        request = read_request(channel, operator)
    if request in ACTIONS:
        os.execve('/usr/bin/timeout', ['/usr/bin/timeout', '--kill-after=30s', '600s',
                  '/usr/bin/python3', '-IB', str(BASE / 'runtime_artifact_integrity.py'),
                  '--await-start', request], ENV)
    manifest = BASE / 'volumes.json'
    info = manifest.lstat()
    require(info.st_uid == 0 and stat.S_ISREG(info.st_mode) and not info.st_mode & 0o077,
            'unsafe enrollment')
    roots = json.loads(manifest.read_bytes())
    command = volume_command(roots, request.split()[1])
    check_bindings(roots)
    subprocess.run(command, env=ENV, stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   check=True, timeout=180*len(roots))
    sys.stdout.buffer.write(END)


def receive_export(reader, output):
    # tar may fail after writing a completely valid gzip stream.
    tail = b''
    while chunk := reader.read(256 * 1024):
        block = tail + chunk
        output.write(block[:-len(END)])
        tail = block[-len(END):]
    require(tail == END, 'incomplete export')


def connect(channel):
    info = SOCKET.lstat()
    require(stat.S_ISSOCK(info.st_mode) and info.st_uid == os.getuid()
            and stat.S_IMODE(info.st_mode) == 0o600, 'unsafe recovery socket')
    channel.settimeout(10)
    channel.connect(str(SOCKET))
    # PID 1 owns the listening socket, even in a timer with unmapped root.
    require(peer(channel)[0] == 1, 'unexpected recovery listener')


def client(request):
    data = (request + '\n').encode('ascii')
    require(REQUEST.fullmatch(data), 'unsupported request')
    with socket.socket(socket.AF_UNIX) as channel:
        try:
            connect(channel)
        except (FileNotFoundError, ConnectionRefusedError, TimeoutError, BlockingIOError):
            return 75
        try:
            channel.sendall(data)
        except (TimeoutError, ConnectionResetError, BrokenPipeError):
            return 75
        with channel.makefile('rb') as reader:
            if request.startswith('export '):
                channel.settimeout(1800)
                receive_export(reader, sys.stdout.buffer)
                return 0
            try:
                ready = reader.readline(1025)
            except (TimeoutError, ConnectionResetError):
                return 75
            if not ready:
                return 75
            require(len(ready) <= 1024 and ready.endswith(b'\n'), 'invalid greeting')
            sys.stdout.buffer.write(ready)
            sys.stdout.buffer.flush()
            if sys.stdin.buffer.readline(5) != b'run\n':
                return 1
            channel.settimeout(640)
            channel.sendall(b'run\n')
            result = reader.read(4 * 1024 * 1024 + 1)
            require(len(result) <= 4 * 1024 * 1024, 'oversized response')
            status = json.loads(result).get('status')
            sys.stdout.buffer.write(result)
            return 1 if status == 'operator-required' else 0


if __name__ == '__main__':
    try:
        mode, arg = sys.argv[1:]
        if mode == '--serve':
            serve(int(arg))
        elif mode == '--await-start' and arg in ACTIONS:
            sys.exit(client(arg))
        elif mode == '--export' and re.fullmatch('[0-9a-f]{64}', arg):
            sys.exit(client('export ' + arg))
        else:
            sys.exit(78)
    except (OSError, ValueError, AttributeError, subprocess.SubprocessError):
        print('Local recovery request rejected or interrupted', file=sys.stderr)
        sys.exit(78)
