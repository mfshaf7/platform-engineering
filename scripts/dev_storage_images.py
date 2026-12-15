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
    inventory = STATE / 'inventory.json'
    check(inventory.is_file() and not inventory.is_symlink(), 'missing recovery inventory')
    retained = json.loads(inventory.read_bytes())
    check(isinstance(retained, list) and retained and
          all(isinstance(ref, str) and '@' in ref and DIGEST.fullmatch(ref.split('@')[-1])
              for ref in retained), 'invalid recovery inventory')
    return json.dumps([rows, ps, retained])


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
    check(not ledger.is_symlink(), 'redirected recent-use inventory')
    seen = json.loads(ledger.read_bytes()) if ledger.exists() else {}
    now = time.time()
    seen_before = seen.copy()
    check(all(t <= now for t in seen.values()), 'clock moved backwards')
    for im in images:
        key = im['id']
        if key not in ages:
            continue
        digests = [d.partition('@')[2] for d in im['repoDigests']]
        if any(r and r in refs for r in (key, *im['repoDigests'], *im['repoTags'], *digests)):
            seen[key] = now
    observed = {k: t for k, t in seen.items() if k in ages and now - t < 14 * DAY}
    if update and observed != seen_before:
        # Use the same durable root-owned writer as the removal attempt.
        import runtime_artifact_integrity as integrity
        integrity.write(ledger, observed)
    return candidates(images, refs, pins | set(observed), ages, now)


def inventory():
    images = json.loads(native('crictl', 'images', '-o', 'json'))['images']
    rows = native('ctr', '-n', 'k8s.io', 'images', 'list').decode().splitlines()
    check(images and rows and rows[0].split()[:3] == ['REF', 'TYPE', 'DIGEST'],
          'missing image inventory')
    aliases = {}
    for row in rows[1:]:
        parts = row.split()
        check(len(parts) >= 3 and DIGEST.fullmatch(parts[2]) and parts[0] not in aliases,
              'incomplete or ambiguous containerd inventory')
        aliases[parts[0]] = parts[2]
    check(aliases and all(DIGEST.fullmatch(row['id']) and isinstance(row['repoTags'], list)
                          and isinstance(row['repoDigests'], list) for row in images)
          and len({row['id'] for row in images}) == len(images), 'invalid inventory')
    return images, aliases


def exact_aliases(key, ref):
    images, aliases = inventory()
    matches = [row for row in images if row['id'] == key]
    if len(matches) != 1 or matches[0]['repoDigests'] != [ref]:
        return None
    names = {key, ref, *matches[0]['repoTags']}
    digest = ref.split('@')[1]
    if names != {name for name, target in aliases.items() if target == digest}:
        return None
    return sorted(names)


def absent(record, images, aliases):
    # One inventory may lag the other after a native deadline. Neither an
    # empty inventory nor a digest shared with another alias proves absence.
    names = set(record['names'])
    digest = record['ref'].split('@')[1]
    if not images or not aliases or names.intersection(aliases) or digest in aliases.values():
        return False
    for row in images:
        if names.intersection([row['id'], *row['repoTags'], *row['repoDigests']]):
            return False
        if any(d.partition('@')[2] == digest for d in row['repoDigests']):
            return False
    return True


def reconcile(integrity, path, record):
    check(absent(record, *inventory()), 'image removal unresolved in runtime inventories')
    integrity.write(path, dict(record, phase='confirmed'))
    print(json.dumps({'removed': record['key'], 'verified': 'cri+containerd'}), flush=True)


def retire(integrity, path, key, ref, names):
    record = dict(key=key, ref=ref, names=names, phase='attempted')
    integrity.write(path, record)
    print(json.dumps({'removing': key, 'ref': ref}), flush=True)
    try:
        native('crictl', 'rmi', key)
    except (subprocess.SubprocessError, OSError):
        # Native removal may already have succeeded. Never retry the write.
        print(json.dumps({'uncertain': key}), flush=True)
    reconcile(integrity, path, record)


def published_config(integrity, ref, folder):
    digest = ref.split('@')[1]
    target = folder/'manifest'
    integrity.registry_blob(ref, digest, target, manifest=True)
    manifest = json.loads(target.read_bytes())
    if 'manifests' in manifest:
        variants = [item for item in manifest['manifests']
                    if item.get('platform', {}).get('os') == 'linux' and
                    item.get('platform', {}).get('architecture') == 'amd64']
        if len(variants) != 1 or not DIGEST.fullmatch(variants[0]['digest']):
            return None
        integrity.registry_blob(ref, variants[0]['digest'], target, manifest=True)
        manifest = json.loads(target.read_bytes())
    return manifest['config']['digest']


def batch(integrity, pins, apply):
    path = STATE / 'dev-storage-removal.json'
    check(not path.is_symlink(), 'redirected removal record')
    prior = json.loads(path.read_bytes()) if path.exists() else {}
    if path.exists():
        check(isinstance(prior, dict) and prior.get('phase') in ('attempted', 'confirmed'),
              'unknown removal state')
        repo, sep, digest = prior['ref'].partition('@')
        check(sep and repo in REPOS and DIGEST.fullmatch(digest) and DIGEST.fullmatch(prior['key'])
              and isinstance(prior['names'], list) and {prior['ref'], prior['key']} <= set(prior['names']),
              'invalid removal identity')
    # Resolve an interrupted call before planning another batch. A read-only
    # inspection never clears an attempt or calls the native removal path.
    if prior.get('phase') == 'attempted':
        if not apply:
            print(json.dumps({'eligible': {}, 'pending': prior['key'],
                              'absent': absent(prior, *inventory())}), flush=True)
        else:
            print(json.dumps({'eligible': {}}), flush=True)
            reconcile(integrity, path, prior)
        return
    plan = scan(pins, apply)
    print(json.dumps({'eligible': plan}), flush=True)
    if not apply:
        return
    queue = sorted(plan.items())
    offset = int(time.time() // 1800) % max(1, len(queue))
    for key, ref in (queue[offset:] + queue[:offset])[:6]:
        with tempfile.TemporaryDirectory(dir=STATE) as tmp:
            try:
                published = published_config(integrity, ref, Path(tmp))
            except (integrity.IntegrityError, ValueError, KeyError, TypeError):
                published = None
        if published != key:
            print(json.dumps({'held': key, 'reason': 'registry identity unavailable'}), flush=True)
            continue
        names = exact_aliases(key, ref)
        if not names or scan(pins, True).get(key) != ref or exact_aliases(key, ref) != names:
            print(json.dumps({'held': key, 'reason': 'image or aliases changed'}), flush=True)
            continue
        check(not re.search(rb'i/o error|segfault|general protection|ext4-fs error|hardware error|'
                            rb'out of memory|invalid opcode|machine check|oom.kill|oops:|bug:',
                            subprocess.check_output(['/usr/bin/dmesg']), re.I), 'kernel fault')
        retire(integrity, path, key, ref, names)


def main(action, extra):
    check(os.geteuid() == 0 and Path(__file__).resolve() == BASE / 'dev_storage_images.py',
          'use installed helper')
    check(action in ('plan', 'apply'), 'invalid action')
    # Caller may exclude additional digests but cannot supply deletion targets.
    check(isinstance(extra, list) and len(extra) <= 8192 and
          all(DIGEST.fullmatch(s) for s in extra), 'invalid exclusions')
    approved = json.loads((BASE / 'dev-storage-pins.json').read_bytes())
    check(isinstance(approved, list) and approved, 'missing approved exclusions')
    pins = set(extra) | set(approved)
    check(pins and all(DIGEST.fullmatch(s) for s in pins), 'missing approved exclusions')
    check(json.loads((BASE/'policy.json').read_bytes())['distribution'] == 'Platform-Core',
          'unexpected host')
    sys.path.insert(0, str(BASE))
    import runtime_artifact_integrity as integrity
    with (STATE / 'operation.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        batch(integrity, pins, action == 'apply')


if __name__ == '__main__':
    main(sys.argv[1], json.loads(sys.stdin.buffer.read(1024 * 1024)))
