"""Bounded Platform-Core image retirement. Install a reviewed copy as root."""
import datetime as dt
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

BASE = Path('/usr/local/lib/platform-engineering/runtime-integrity')
STATE = Path('/var/lib/platform-engineering/runtime-integrity')
BLOBS = Path('/var/lib/rancher/k3s/agent/containerd/io.containerd.content.v1.content/blobs/sha256')
DIGEST = re.compile('sha256:[0-9a-f]{64}')
REPOS = {'ghcr.io/mfshaf7/' + name for name in (
    'operator-orchestration-service', 'workspace-governance-control-fabric',
    'workspace-governance-control-fabric-worker', 'governed-ai-runtime',
    'openclaw-gateway', 'openclaw-telegram-overlay')}
RESOURCES = ('deployment,daemonset,statefulset,replicaset,job,cronjob,pod,'
             'replicationcontroller,controllerrevision,application')
DAY = 86400


def check(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def native(*args):
    return subprocess.check_output(['/usr/local/bin/k3s', *args], timeout=45,
                                   env={'PATH': '/usr/local/bin:/usr/bin:/bin', 'HOME': '/root'})


def references():
    rows = json.loads(native('kubectl', 'get', RESOURCES, '-A', '-o', 'json'))['items']
    check(any(r['kind'] == 'Pod' for r in rows), 'empty workloads')
    ps = json.loads(native('crictl', 'ps', '-a', '-o', 'json'))['containers']
    check(any(c['state'] == 'CONTAINER_RUNNING' for c in ps), 'no running containers')
    for item in STATE.glob('*.incident.json'):
        check(json.loads(item.read_bytes())['phase'] == 'closed', 'open integrity incident')
    # Preserve references in history, stopped controllers, init containers and annotations too.
    return json.dumps([rows, ps])


def candidates(images, refs, pins, ages, now):
    groups = {}
    for im in images:
        key = im['id']
        if (not DIGEST.fullmatch(key) or len(im['repoDigests']) != 1 or
                im.get('pinned', True) or key not in ages):
            continue
        ref, sep, digest = im['repoDigests'][0].partition('@')
        if ref not in REPOS or not sep or not DIGEST.fullmatch(digest):
            continue
        if any(not re.fullmatch(re.escape(ref) + ':sha-[0-9a-f]{7,40}', t)
               for t in im['repoTags']):
            continue
        groups.setdefault(ref, []).append((ages[key], key, digest, im['repoTags']))
    result = {}
    for repo, items in groups.items():
        # Also keep the newest two builds even if the controllers have been removed.
        for installed, key, digest, tags in sorted(items, reverse=True)[2:]:
            if now - installed < 14 * DAY:
                continue
            if any(s in refs or s in pins for s in (key, digest, *tags)):
                continue
            result[key] = repo + '@' + digest
    return result


def scan(pins, update=False):
    refs = references()
    images = json.loads(native('crictl', 'images', '-o', 'json'))['images']
    ages = {}
    for image in images:
        key = image['id']
        if not DIGEST.fullmatch(key) or not any(
                t.partition('@')[0] in REPOS for t in image['repoDigests']):
            continue
        f = BLOBS / key[7:]
        check(f.is_file() and not f.is_symlink() and f.stat().st_size < 4194304, 'invalid config')
        raw = f.read_bytes()
        check('sha256:' + hashlib.sha256(raw).hexdigest() == key, 'image config mismatch')
        created = json.loads(raw).get('created')
        if created:
            ages[key] = max(f.stat().st_mtime, dt.datetime.fromisoformat(created).timestamp())
    # A recently retired version may be older than the latest two builds.
    # Remember observed use across boots, including stopped replicas.
    ledger = STATE / 'dev-storage-seen.json'
    seen = json.loads(ledger.read_bytes()) if ledger.exists() else {}
    now = time.time()
    seen_before = seen.copy()
    check(all(t <= now for t in seen.values()), 'clock moved backwards')
    for im in images:
        key = im['id']
        if key in ages and any(r in refs for r in (key, *im['repoDigests'], *im['repoTags'])):
            seen[key] = now
    observed = {k: t for k, t in seen.items() if k in ages and now - t < 14 * DAY}
    if update and observed != seen_before:
        tmp = ledger.with_suffix('.next')
        tmp.write_text(json.dumps(observed))
        tmp.replace(ledger)
    return candidates(images, refs, pins | set(observed), ages, now)


def main(action, extra):
    check(os.geteuid() == 0 and Path(__file__).resolve() == BASE / 'dev_storage_images.py',
          'use installed helper')
    check(action in ('plan', 'apply'), 'invalid action')
    # Caller may exclude additional digests but cannot supply deletion targets.
    check(isinstance(extra, list) and len(extra) <= 8192 and
          all(DIGEST.fullmatch(s) for s in extra), 'invalid exclusions')
    pins = set(extra) | set(json.loads((BASE / 'dev-storage-pins.json').read_bytes()))
    check(pins and all(DIGEST.fullmatch(s) for s in pins), 'missing approved exclusions')
    check(json.loads((BASE/'policy.json').read_bytes())['distribution'] == 'Platform-Core',
          'unexpected host')
    sys.path.insert(0, str(BASE))
    import runtime_artifact_integrity as integrity
    with (STATE / 'operation.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        plan = scan(pins, action == 'apply')
        print(json.dumps({'eligible': plan}), flush=True)
        if action == 'plan':
            return
        # Rotate batches so an unavailable manifest does not starve other repositories.
        queue = list(sorted(plan.items()))
        offset = int(time.time() // 1800) % max(1, len(queue))
        for key, ref in (queue[offset:] + queue[:offset])[:6]:
            # Resolve only immutable public manifests. No local-only build may be evicted.
            with tempfile.TemporaryDirectory(dir=STATE) as tmp:
                try:
                    integrity.registry_blob(ref, ref.split('@')[1], Path(tmp)/'manifest', manifest=True)
                except integrity.IntegrityError:
                    print(json.dumps({'held': key}), flush=True)
                    continue
            if scan(pins).get(key) != ref:
                continue
            check(not re.search(rb'i/o error|segfault|general protection|ext4-fs error|hardware error|'
                                rb'out of memory|invalid opcode|machine check|oom.kill|oops:|bug:',
                                subprocess.check_output(['/usr/bin/dmesg']), re.I), 'kernel fault')
            print(json.dumps({'removing': key, 'ref': ref}), flush=True)
            native('crictl', 'rmi', key)
            after = json.loads(native('crictl', 'images', '-o', 'json'))['images']
            check(key not in {i['id'] for i in after}, 'removal unconfirmed')
            print(json.dumps({'removed': key}), flush=True)


if __name__ == '__main__':
    main(sys.argv[1], json.loads(sys.stdin.buffer.read(1024 * 1024)))
