"""Local development storage maintenance. See docs/runbooks/dev-storage.md."""
import argparse
import contextlib
import fcntl
import json
from itertools import chain
import os
from pathlib import Path
import re
import shutil
import subprocess as sp
import sys
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import platform_checkpoint as backup
from platform_checkpoint import read, require, save, sha

HOME = Path.home()
STATE = HOME/'.local/state/platform-maintenance/storage'
RUNTIME = HOME/'.local/state/platform-engineering/governance-console-complete-runtime'
FRONT = RUNTIME.parent/'governance-console-cross-domain/private/frontend'
PROJECTS = HOME/'projects'
REPO = PROJECTS/'platform-engineering'
INSTALL = Path('/usr/local/lib/platform-engineering/runtime-integrity')
DAY = 86400
HEX = re.compile('[0-9a-f]{64}')
SERVICE = 'governance-console-cross-domain-console.service'


def run(*cmd):
    return sp.check_output(cmd, text=True, timeout=60).strip()


def pins():
    refs = set()
    for rev in ('main', 'main^'):
        raw = run('git', '-C', REPO, 'grep', '-Eh', 'sha256:[0-9a-f]{64}', rev, '--', 'environments')
        refs.update(re.findall(r'sha256:[0-9a-f]{64}', raw))
    for f in (PROJECTS/'.dev-integration').glob('*/*/*session.yaml'):
        refs.update(re.findall(r'sha256:[0-9a-f]{64}', f.read_text()))
    require(not (STATE/'keep.json').is_symlink(), 'redirected image exclusions')
    if (STATE/'keep.json').exists():
        exclusions = read(STATE/'keep.json')
        require(isinstance(exclusions, list) and all(isinstance(x, str) and
                re.fullmatch('sha256:[0-9a-f]{64}', x) for x in exclusions), 'invalid offline exclusions')
        refs.update(exclusions)
    require(refs, 'no release pins')
    return sorted(refs)


def images(apply):
    for name in ('runtime_artifact_integrity.py', 'dev_storage_images.py'):
        require(sha(INSTALL/name) == sha(HERE/name), 'review installed image helper')
    action = 'apply' if apply else 'plan'
    command = ['/mnt/c/Windows/System32/wsl.exe', '-d', 'Platform-Core', '-u', 'root', '--exec',
               '/usr/bin/timeout', '-k', '15', '300', '/usr/bin/python3', '-IB',
               str(INSTALL/'dev_storage_images.py'), action]
    log = STATE / f'images-{time.time_ns()}.log'
    with log.open('x') as out:
        print('Private image inventory:', log.name, file=sys.stderr)
        sp.run(command, input=json.dumps(pins()), text=True, stdout=out, timeout=330, check=True)
    entries = [json.loads(line) for line in log.read_text().splitlines()]
    return {'log': log.name, 'held': [x['held'] for x in entries if 'held' in x],
            'uncertain': [x['uncertain'] for x in entries if 'uncertain' in x],
            'pending': entries[0].get('pending'), 'absence_verified': entries[0].get('absent'),
            'eligible_before': len(entries[0]['eligible']),
            'removed': [x['removed'] for x in entries if 'removed' in x]}


def unit(*args):
    return run('systemctl', '--user', *args)


def active():
    require(unit('is-active', SERVICE) == 'active', 'Console offline')
    path = Path(unit('show', SERVICE, '-p', 'WorkingDirectory', '--value'))
    require(path.parent == FRONT and path.resolve() == path and HEX.fullmatch(path.name),
            'unknown frontend')
    pid = int(unit('show', SERVICE, '-p', 'MainPID', '--value'))
    require(pid > 0 and Path(f'/proc/{pid}/cwd').resolve() == path, 'frontend changed')
    return path


def mounted_or_busy(path):
    prefix = str(path) + '/'
    for row in Path('/proc/self/mountinfo').read_text().splitlines():
        target = row.split()[4].replace(r'\040', ' ')
        if target == str(path) or target.startswith(prefix):
            return True
    # Supplement the exact ownership and lifecycle checks with visible users.
    # Some unrelated containers and protected processes share the user's UID.
    for p in Path('/proc').glob('[0-9]*'):
        try:
            if p.stat().st_uid != os.getuid():
                continue
            for f in chain((p/'cwd', p/'exe'), (p/'fd').iterdir()):
                try:
                    target = os.readlink(f)
                except (FileNotFoundError, ProcessLookupError, PermissionError):
                    continue
                if target == str(path) or target.startswith(prefix):
                    return True
        except (FileNotFoundError, ProcessLookupError, PermissionError):
            continue
    return False


def deployment_pair(state, marker):
    key = state.get('last_verified_deployment')
    require(isinstance(key, str) and HEX.fullmatch(key), 'no verified deployment checkpoint')
    row = state['history'].get(key, {})
    require(row.get('kind') == 'after-deploy' and row.get('deployment') == marker and
            row['id'] == key and HEX.fullmatch(row.get('mirror', '')) and
            row['at'] == state['times']['after-deploy'], 'deployment checkpoint mismatch')
    return key


def artifact_identity(build, path):
    manifest = path / build.MANIFEST
    require(path.parent == FRONT and path.resolve() == path and HEX.fullmatch(path.name)
            and path.is_dir() and not manifest.is_symlink() and manifest.is_file()
            and manifest.stat().st_size <= 4 * 1024 * 1024, 'unknown build location')
    meta = read(manifest)
    require(isinstance(meta, dict), 'invalid manifest')
    rev, version = meta['source_revision'], meta['node_version']
    require(isinstance(rev, str) and isinstance(version, str) and
            path == build.artifact_path(rev, version, FRONT), 'unknown build identity')
    details = path.stat()
    before = sha(manifest)
    build.validate_artifact(path, rev, version)
    after = path.stat()
    require(sha(manifest) == before and after.st_ino == details.st_ino and
            after.st_dev == details.st_dev and after.st_ctime_ns == details.st_ctime_ns, 'build changed')
    return dict(name=path.name, manifest=before, device=details.st_dev, inode=details.st_ino,
                created=details.st_ctime_ns)


def frontend(apply, checkpoint):
    if HERE == REPO/'scripts':
        sys.path.insert(0, str(REPO/'products/governance-operations-console/scripts'))
    import console_frontend_artifact as build
    now = time.time()
    current = active()
    require(FRONT.resolve() == FRONT and FRONT.stat().st_uid == os.getuid(),
            'redirected frontend')
    identity = artifact_identity(build, current)
    receipt = Path(read(RUNTIME/'core-online.json')['core_receipt'])
    require(receipt.resolve().parent == RUNTIME/'receipts', 'unknown core receipt')
    revision = read(receipt)['security']['reviewed_revisions']['governance-operations-console']
    owner = PROJECTS/'governance-operations-console'
    version = read(current/build.MANIFEST)['node_version']
    require(revision == run('git', '-C', owner, 'rev-parse', 'main') and
            current == build.artifact_path(revision, version, FRONT), 'unexpected serving revision')
    parent = build.artifact_path(run('git', '-C', owner, 'rev-parse', 'main^'), version, FRONT)
    kept = {current.name}
    if os.path.lexists(parent):
        kept.add(parent.name)
    history_path = STATE/'serving.json'
    require(not history_path.is_symlink(), 'linked history')
    history = read(history_path) if history_path.exists() else {}
    # Legacy path-only observations are not authority to delete a build.
    if 'current' in history and not isinstance(history['current'], dict):
        require(set(history) == {'current', 'previous'} and HEX.fullmatch(history['current']),
                'unexpected legacy build history')
        history = {}
    last = history.get('current')
    previous = history.get('previous')
    retired = history.get('retired', {})
    pending = history.get('removing')
    if pending:
        require(HEX.fullmatch(pending) and not os.path.lexists(FRONT/pending),
                'interrupted build removal requires inspection')
        retired.pop(pending, None)
    if last and last['name'] == identity['name']:
        require(last == identity, 'serving build was replaced, inspect before retirement')
    if last and last['name'] != identity['name']:
        require(last == artifact_identity(build, FRONT/last['name']), 'rollback changed')
        if previous and previous['name'] != identity['name']:
            retired[previous['name']] = dict(identity=previous, superseded=now)
        previous = last
    if previous:
        require(previous == artifact_identity(build, FRONT/previous['name']), 'rollback unavailable')
        kept.add(previous['name'])
    retired.pop(current.name, None)
    if previous:
        retired.pop(previous['name'], None)
    result = dict(checkpoint=checkpoint, current=identity, previous=previous, retired=retired)
    require(active() == current, 'serving build changed')
    eligible, held = [], []
    for d in FRONT.iterdir():
        if d.name.startswith('.building-'):
            held.append(d.name)
            continue
        if not HEX.fullmatch(d.name) or d.name in kept:
            continue
        record = retired.get(d.name)
        if not previous or not record or now - record['superseded'] < 3 * DAY:
            held.append(d.name)
            continue
        try:
            require(not mounted_or_busy(d) and not os.path.lexists(FRONT/('.corrupt-'+d.name))
                    and not os.path.lexists(FRONT/('.recovery-'+d.name+'.json')),
                    'busy or recovery evidence')
            # The owner's validator checks Next's finite route-cache types.
            # The separate arbitrary build cache is excluded from its inventory.
            require(not os.path.lexists(d/'.next/cache'), 'unverified build cache')
            require(artifact_identity(build, d) == record['identity'], 'build identity changed')
        except (OSError, RuntimeError, ValueError, KeyError, TypeError):
            held.append(d.name)
            continue
        if apply:
            require(active() == current and not mounted_or_busy(d), 'activity changed')
            save(history_path, dict(result, removing=d.name))
            require(not os.path.lexists(d/'.next/cache') and
                    not os.path.lexists(FRONT/('.corrupt-'+d.name)) and
                    not os.path.lexists(FRONT/('.recovery-'+d.name+'.json')) and
                    artifact_identity(build, d) == record['identity'] and
                    artifact_identity(build, FRONT/previous['name']) == previous and
                    active() == current and not mounted_or_busy(d), 'build changed')
            shutil.rmtree(d)
            retired.pop(d.name)
        eligible.append(d.name)
    if apply:
        require(active() == current, 'serving build changed')
        save(history_path, result)
    return {'retained': sorted(kept), 'review': sorted(held),
            'removed' if apply else 'eligible': eligible}


def released_job(name, apply):
    # Explicit fallback for the exact job released by the operator. No parent sweep.
    require(isinstance(name, str) and re.fullmatch(r'job-[A-Za-z0-9]{8}', name),
            'expected one job identifier')
    folder = STATE/'scratch'/name
    require(folder.resolve() == folder, 'redirected scratch')
    if not folder.exists():
        return {'absent': name}
    marker = folder/'released'
    require(folder.is_dir() and folder.stat().st_uid == os.getuid() and
            not folder.stat().st_mode & 0o077 and not mounted_or_busy(folder),
            'scratch custody or activity changed')
    require(marker.is_file() and not marker.is_symlink() and marker.stat().st_nlink == 1
            and marker.stat().st_size == len(name)
            and marker.read_text() == name, 'release missing')
    release = marker.stat()
    require(time.time() - max(release.st_mtime, release.st_ctime) >= 3 * DAY, 'release too recent')
    def contents(parent):
        for path in parent.iterdir():
            yield path
            if path.is_dir() and not path.is_symlink():
                yield from contents(path)
    before = folder.stat()
    require(before.st_ctime_ns <= release.st_ctime_ns, 'scratch changed after release')
    for path in contents(folder):
        value = path.lstat()
        require(not path.name.startswith('.') and not path.is_symlink() and
                (path.is_dir() or (path.is_file() and value.st_nlink == 1)) and
                value.st_uid == os.getuid() and value.st_dev == release.st_dev and
                max(value.st_ctime_ns, value.st_mtime_ns) <= release.st_ctime_ns,
                'scratch contains changed, linked or unclassified content')
    if apply:
        require(folder.stat().st_ino == before.st_ino and
                folder.stat().st_ctime_ns == before.st_ctime_ns and
                marker.stat().st_ctime_ns == release.st_ctime_ns and not mounted_or_busy(folder),
                'release changed')
        shutil.rmtree(folder)
    return {'removed' if apply else 'eligible': name}


def guard():
    c = read(backup.STATE/'config.json')
    state = read(backup.STATE/'status.json')
    backup.healthy(c, True)
    require(not os.path.lexists(STATE/'pause'), 'paused by operator')
    require(run('git', '-C', REPO, 'branch', '--show-current') == 'main'
            and run('git', '-C', REPO, 'rev-parse', 'HEAD') ==
            read(RUNTIME/'active.json')['platform_revision'], 'unaccepted Platform source')
    require(not run('git', '-C', REPO, 'status', '--porcelain', '--untracked-files=no'),
            'local Platform edits require review')
    for name in ('dev_storage.py', 'dev_storage_images.py', 'platform_checkpoint.py'):
        require(sha(HERE/name) == sha(REPO/'scripts'/name), 'update installed maintenance scripts')
    if HERE != REPO/'scripts':
        require(sha(HERE/'console_frontend_artifact.py') ==
                sha(REPO/'products/governance-operations-console/scripts/console_frontend_artifact.py'),
                'update installed Console validator')
    require(c['distro'] == 'Platform-Core' and Path(c['runtime']) == RUNTIME, 'wrong installation')
    require(state.get('deployment') == backup.deployment(c) and
            read(RUNTIME/'artifact-recovery.json')['state'] == 'healthy', 'runtime not ready')
    require(not state.get('pending') and not state.get('ready_deployment') and
            not backup.queued() and 0 <= time.time()-state['times']['data'] < 7200, 'checkpoint pending')
    require(len(c['repos']) == 2 and all(sha(Path(repo)/'config') == c['identities'][n]
            for n, repo in enumerate(c['repos'])), 'unverified backup destinations')
    require(not json.loads(run(str(HOME/'.local/bin/helm'), '--kubeconfig', '/etc/rancher/k3s/k3s.yaml',
                               'list', '-A', '--pending', '-o', 'json')), 'Helm operation pending')
    for file in (RUNTIME/'provider/operations').glob('*.json'):
        require(read(file).get('state') not in ('requested', 'queued', 'running'), 'owner busy')
    require(unit('is-active', SERVICE) == 'active', 'frontend not active')
    return state


def maintain(action, job=None):
    now = time.time()
    state = guard()
    result = {'at': int(now), 'action': action, 'deployment': state['deployment']}
    free = shutil.disk_usage(HOME).free
    apply = action in ('completed', 'apply-images', 'remove-job')
    if action in ('completed', 'plan'):
        if not state.get('last_verified_deployment'):
            return {'deferred': 'waiting for a verified after-deploy checkpoint'}
        key = deployment_pair(state, state['deployment'])
        result['checkpoint'] = key
        require(not (STATE/'serving.json').is_symlink(), 'linked history')
        if apply and (STATE/'serving.json').is_file():
            history = read(STATE/'serving.json')
            if history.get('checkpoint') == key and not history.get('removing'):
                return {'already_processed': key}
        result['frontend'] = frontend(apply, key)
    elif action in ('plan-images', 'apply-images'):
        result['images'] = images(apply)
    else:
        require(action in ('plan-job', 'remove-job'), 'unknown operation')
        result['scratch'] = released_job(job, apply)
    result['free_change'] = shutil.disk_usage(HOME).free - free
    if apply:
        logs = STATE/'history'
        logs.mkdir(exist_ok=True)
        require(logs.resolve() == logs, 'linked maintenance history')
        save(logs/(str(time.time_ns())+'-'+action+'.json'), result)
        for old in logs.glob('*.json'):
            if re.fullmatch(r'[0-9]{19}-(completed|apply-images|remove-job)', old.stem) and not old.is_symlink():
                if now-int(old.stem.split('-')[0])/1e9 > 30*DAY:
                    old.unlink()
        save(STATE/'last.json', result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('plan','completed','plan-images','apply-images',
                                           'plan-job','remove-job','status','pins'))
    parser.add_argument('--job')
    args = parser.parse_args()
    action = args.action
    if (action in ('plan-job','remove-job')) != (args.job is not None):
        parser.error('--job is required only for an explicit scratch operation')
    os.umask(0o077)
    require(os.getuid() != 0, 'run as local operator')
    if action == 'pins':
        print(json.dumps(pins()))
        return
    if action == 'status':
        print(json.dumps(read(STATE/'last.json') if (STATE/'last.json').exists()
                         else {'status': 'no maintenance completed'}, indent=2))
        return
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    require(STATE.resolve() == STATE and STATE.stat().st_uid == os.getuid()
            and not STATE.stat().st_mode & 0o077, 'unsafe state directory')
    if action == 'completed' and os.path.lexists(STATE/'pause'):
        print(json.dumps({'deferred': 'paused by operator'}))
        return
    for attempt in range(3 if action == 'completed' else 1):
        with contextlib.ExitStack() as stack:
            for path in (STATE/'lock', backup.STATE/'lock', RUNTIME/'verify-operating.lock',
                         RUNTIME/'provider/artifact-recovery.lock'):
                descriptor = os.open(path, os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
                file = stack.enter_context(os.fdopen(descriptor, 'a'))
                try:
                    fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    print(json.dumps({'deferred': 'busy', 'lock': str(path.relative_to(HOME))}),
                          flush=True)
                    if action != 'completed':
                        raise SystemExit(75)
                    break
            else:
                print(json.dumps(maintain(action, args.job)))
                return
        # Release every other lock before yielding to recovery or renewal.
        if attempt < 2:
            time.sleep(30)
    print(json.dumps({'deferred': 'busy after three attempts, retry completed'}))


if __name__ == '__main__':
    main()
