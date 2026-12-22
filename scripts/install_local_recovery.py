"""Explicit administrative installation from reviewed Platform source only."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import stat
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
BASE = Path('/usr/local/lib/platform-engineering/runtime-integrity')
UNITS = Path('/etc/systemd/system')
NAME = 'platform-recovery'
SOCKET = f'''[Unit]
Description=Local Platform recovery requests
[Socket]
ListenStream=/run/{NAME}.sock
SocketUser=OPERATOR
SocketMode=0600
Accept=yes
MaxConnections=3
RemoveOnStop=yes
[Install]
WantedBy=sockets.target
'''
SERVICE = f'''[Unit]
Description=One authorized Platform recovery operation
[Service]
Type=exec
ExecStart=/usr/bin/python3 -IB {BASE}/local_recovery.py --serve OPERATOR
StandardInput=socket
StandardOutput=socket
StandardError=journal
UMask=0077
NoNewPrivileges=yes
LimitCORE=0
RuntimeMaxSec=1800
TimeoutStopSec=30
KillMode=control-group
'''


def require(ok, message):
    if not ok:
        raise ValueError(message)


def unit_files(uid):
    require(type(uid) is int and uid > 0, 'non-root operator required')
    return {NAME+'.socket': SOCKET.replace('OPERATOR', str(uid)),
            NAME+'@.service': SERVICE.replace('OPERATOR', str(uid))}


def trusted_dir(folder):
    for parent in (folder, *folder.parents):
        info = parent.lstat()
        require(stat.S_ISDIR(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o022,
                'untrusted installation directory')


def replace(path, raw, mode=0o644):
    if os.path.lexists(path):
        info = path.lstat()
        require(stat.S_ISREG(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o022,
                'unsafe prior installation')
        if path.read_bytes() == raw and stat.S_IMODE(info.st_mode) == mode:
            return
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        tmp.write(raw)
        tmp.flush()
        os.fchmod(tmp.fileno(), mode)
        os.fsync(tmp.fileno())
    os.replace(tmp.name, path)


def install(uid, digests, enrollment):
    require(os.geteuid() == 0 and pwd.getpwuid(uid).pw_uid == uid, 'invalid installation identity')
    units = unit_files(uid)
    sources = [ROOT/'scripts'/name for name in ('local_recovery.py', 'runtime_artifact_integrity.py')]
    sources.append(ROOT/'products/governance-operations-console/runtime-integrity-policy.json')
    files = [path.read_bytes() for path in sources]
    require([hashlib.sha256(raw).hexdigest() for raw in files] == digests, 'reviewed source changed')
    trusted_dir(UNITS)
    for directory in [BASE.parent, BASE]:
        trusted_dir(directory.parent)
        directory.mkdir(mode=0o755, exist_ok=True)
        trusted_dir(directory)
    for name, text in units.items():
        path = UNITS/name
        require(not os.path.lexists(path) or (not path.is_symlink() and path.read_text() == text),
                'review the existing unit or operator before changing it')
        require(not os.path.lexists(UNITS/(name+'.d')), 'unexpected local unit overrides')
    if enrollment is not None:
        # Confirm current local, bound identities rather than trusting client paths.
        require(isinstance(enrollment, list) and 1 <= len(enrollment) <= 64 and
                all(isinstance(k, str) and re.fullmatch(
                    r'pvc-[0-9a-f-]{36}_[a-z0-9][a-z0-9-]*_[a-z0-9][a-z0-9.-]*', k) for k in enrollment)
                and len(set(enrollment)) == len(enrollment), 'invalid volume plan')
        # Load only the reviewed transport bytes from the root installation.
        module = BASE/'local_recovery.py'
        info = module.lstat()
        require(stat.S_ISREG(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o022
                and module.read_bytes() == files[0], 'install integrity first')
        sys.path.insert(0, str(BASE))
        from local_recovery import check_bindings
        check_bindings(enrollment)
        record = BASE/'volumes.json'
        require(not os.path.lexists(record) or (not record.is_symlink()
                and json.loads(record.read_bytes()) == enrollment), 'existing enrollment differs, review it first')
        replace(record, json.dumps(enrollment).encode(), 0o600)
    for name, raw in zip(('local_recovery.py', 'runtime_artifact_integrity.py', 'policy.json'), files):
        replace(BASE/name, raw)
    for name, text in units.items():
        replace(UNITS/name, text.encode())
    for args in [('daemon-reload',), ('enable', '--now', NAME+'.socket'), ('is-active', '--quiet', NAME+'.socket')]:
        subprocess.run(['/usr/bin/systemctl', *args], check=True, timeout=45)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operator', type=int)
    parser.add_argument('digests', nargs=3)
    parser.add_argument('--enroll', action='store_true')
    args = parser.parse_args()
    install(args.operator, args.digests, json.loads(sys.stdin.buffer.read(32768)) if args.enroll else None)
