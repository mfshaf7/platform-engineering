"""Local development storage maintenance. See docs/runbooks/dev-storage.md."""
import argparse
import contextlib
import fcntl
import json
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
    if (STATE/'keep.json').exists():
        refs.update(read(STATE/'keep.json'))
    require(refs, 'no release pins')
    return sorted(refs)


def images(apply):
    for name in ('runtime_artifact_integrity.py', 'dev_storage_images.py'):
        require(sha(INSTALL/name) == sha(HERE/name), 'review installed image helper')
    action = 'apply' if apply else 'plan'
    command = [backup.WSL, '-d', 'Platform-Core', '-u', 'root', '--exec',
               '/usr/bin/timeout', '-k', '15', '300', '/usr/bin/python3', '-IB',
               str(INSTALL/'dev_storage_images.py'), action]
    with (STATE/'images.log').open('w') as out:
        sp.run(command, input=json.dumps(pins()), text=True, stdout=out, timeout=330, check=True)
    entries = [json.loads(line) for line in (STATE/'images.log').read_text().splitlines()]
    return {'held': [x['held'] for x in entries if 'held' in x],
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


def eligible(root, accepted, now):
    candidates = []
    for d in root.iterdir():
        if not HEX.fullmatch(d.name) or d.is_symlink() or not d.is_dir():
            continue
        if d in accepted or (root/('.corrupt-'+d.name)).exists():
            continue
        manifest = d/'platform-artifact.json'
        if manifest.is_file() and not manifest.is_symlink() and now - manifest.stat().st_mtime > 72*3600:
            candidates.append(d)
    return candidates


def mounted_or_busy(path):
    prefix = str(path) + '/'
    for row in Path('/proc/self/mountinfo').read_text().splitlines():
        target = row.split()[4].replace(r'\040', ' ')
        if target == str(path) or target.startswith(prefix):
            return True
    for p in Path('/proc').glob('[0-9]*'):
        try:
            if p.stat().st_uid != os.getuid():
                continue
            for f in [p/'cwd', p/'exe', *(p/'fd').iterdir()]:
                try:
                    s = os.readlink(f)
                except OSError:
                    continue
                if s == str(path) or s.startswith(prefix):
                    return True
        except (PermissionError, FileNotFoundError):
            continue
    return False


def frontend(apply):
    if HERE == REPO/'scripts':
        sys.path.insert(0, str(REPO/'products/governance-operations-console/scripts'))
    import console_frontend_artifact as build
    current = active()
    require(FRONT.resolve() == FRONT, 'redirected frontend')
    kept = {current}
    for revision in ('main', 'main^'):
        rev = run('git', '-C', PROJECTS/'governance-operations-console', 'rev-parse', revision)
        version = read(current/build.MANIFEST)['node_version']
        target = build.artifact_path(rev, version, FRONT)
        if target.is_dir():
            kept.add(target)
        if revision == 'main':
            require(current == build.artifact_path(rev, version, FRONT), 'unexpected serving revision')
            build.validate_artifact(current, rev, version)
    history = read(STATE/'serving.json') if (STATE/'serving.json').exists() else {}
    previous = history.get('previous') if history.get('current') == current.name else history.get('current')
    if previous:
        require(HEX.fullmatch(previous), 'invalid previous identifier')
        kept.add(FRONT/previous)
    require(len(kept) > 1, 'no known rollback')
    # An unrecognised previous revision must never be inferred from directory time.
    require(all(p.is_dir() and p.resolve() == p for p in kept), 'rollback unavailable')
    for path in kept - {current}:
        meta = read(path/build.MANIFEST)
        build.validate_artifact(path, meta['source_revision'], meta['node_version'])
    if apply:
        save(STATE/'serving.json', dict(current=current.name, previous=previous))
    removed, held = [], []
    for d in eligible(FRONT, kept, time.time()):
        try:
            value = read(d/build.MANIFEST)
            rev, version = value['source_revision'], value['node_version']
            require(d == build.artifact_path(rev, version, FRONT), 'unknown manifest')
            require(not mounted_or_busy(d), 'in use')
            build.validate_artifact(d, rev, version)
            require(not (d/'.next/cache').exists(),
                    'unverified cache content')
        except (OSError, RuntimeError, ValueError, KeyError, TypeError):
            held.append(d.name)
            continue
        if apply:
            require(active() == current and not mounted_or_busy(d), 'activity changed')
            shutil.rmtree(d)
        removed.append(d.name)
    for failed in FRONT.glob('.building-*'):
        marker = failed/'diagnosed'
        if (not re.fullmatch(r'\.building-[a-z0-9_]{8}', failed.name)
                or failed.resolve() != failed or marker.is_symlink() or not marker.is_file()
                or marker.read_text().strip() != failed.name
                or time.time()-marker.stat().st_mtime < 72*3600 or mounted_or_busy(failed)):
            held.append(failed.name)
            continue
        for leaf in ('node_modules', '.next'):
            output = failed/'source'/leaf
            if output.resolve() == output and output.is_dir() and output.stat().st_mtime <= marker.stat().st_mtime:
                if apply:
                    shutil.rmtree(output)
                removed.append(failed.name + '/source/' + leaf)
    return {'retained': sorted(p.name for p in kept), 'review': held,
            'removed' if apply else 'eligible': removed}


def scratch(apply):
    removed = []
    parent = PROJECTS/'.worktrees'
    require(parent.resolve() == parent, 'redirected worktree root')
    for p in parent.iterdir():
        if p.is_symlink() or not p.is_dir() or time.time()-p.stat().st_mtime < DAY:
            continue
        if not any(p.iterdir()) and not mounted_or_busy(p):
            if apply:
                p.rmdir()
            removed.append(p.name)
    # Only a job's own explicit release marker can enroll disposable exports.
    for folder in (STATE/'scratch').glob('job-*'):
        marker = folder/'released'
        if (folder.resolve() != folder or not marker.is_file() or marker.is_symlink()
                or time.time() - marker.stat().st_mtime < 3*DAY or
                marker.read_text() != folder.name or mounted_or_busy(folder)):
            continue
        if any(p.name in ('.git', '.env') or p.is_symlink() or
               p.stat().st_mtime > marker.stat().st_mtime
               for p in folder.rglob('*')):
            continue
        if apply:
            shutil.rmtree(folder)
        removed.append(folder.name)
    return removed


def guard():
    c = read(backup.STATE/'config.json')
    state = read(backup.STATE/'status.json')
    backup.healthy(c, True)
    require(not (STATE/'pause').exists(), 'paused by operator')
    require(run('git', '-C', REPO, 'branch', '--show-current') == 'main'
            and run('git', '-C', REPO, 'rev-parse', 'HEAD') ==
            read(RUNTIME/'active.json')['platform_revision'], 'unaccepted Platform source')
    require(sha(HERE/'dev_storage.py') == sha(REPO/'scripts/dev_storage.py'),
            'update the installed maintenance scripts')
    require(c['distro'] == 'Platform-Core' and Path(c['runtime']) == RUNTIME, 'wrong installation')
    require(state.get('deployment') == backup.deployment(c) and
            read(RUNTIME/'artifact-recovery.json')['state'] == 'healthy', 'runtime not ready')
    require(not state.get('pending') and not state.get('ready_deployment') and
            not backup.queued() and time.time()-state['times']['data'] < 7200, 'checkpoint pending')
    require(len(c['repos']) == 2 and all(sha(Path(repo)/'config') == c['identities'][n]
            for n, repo in enumerate(c['repos'])), 'unverified backup destinations')
    require(not json.loads(run(str(HOME/'.local/bin/helm'), '--kubeconfig', '/etc/rancher/k3s/k3s.yaml',
                               'list', '-A', '--pending', '-o', 'json')), 'Helm operation pending')
    for file in (RUNTIME/'provider/operations').glob('*.json'):
        require(read(file).get('state') not in ('requested', 'queued', 'running'), 'owner busy')
    require(unit('is-active', SERVICE) == 'active', 'frontend not active')
    return state['deployment']


def maintain(action):
    now = time.time()
    old = read(STATE/'last.json') if (STATE/'last.json').exists() else {}
    if action == 'tick':
        if float(Path('/proc/uptime').read_text().split()[0]) < 1800 or os.getloadavg()[0] > 2:
            return {'deferred': 'startup or load'}
        if (now-old.get('at', 0) < DAY and old.get('deployment') == sha(RUNTIME/'active.json')
                and not old.get('more')):
            return {'idle': True}
    apply = action != 'plan'
    result = {'at': int(now), 'action': action, 'deployment': guard()}
    free = shutil.disk_usage(HOME).free
    if apply:
        require((INSTALL/'dev_storage_images.py').is_file(), 'install reviewed image helper')
    result['scratch'] = scratch(apply)
    result['frontend'] = frontend(apply)
    result['images'] = images(apply)
    result['more'] = result['images']['eligible_before'] > 6 and bool(result['images']['removed'])
    if apply and now-old.get('docker', 0) >= 7*DAY:
        docker = ['/usr/bin/docker', '--host', 'unix:///var/run/docker.sock']
        require(run(*docker,'info','-f','{{.OperatingSystem}}') == 'Docker Desktop', 'unexpected engine')
        run(*docker, 'buildx', 'prune', '--builder', 'default', '--filter', 'until=168h',
            '--max-used-space', '2GB', '--force')
        result['docker'] = int(now)
    else:
        result['docker'] = old.get('docker', 0)
    result['free_change'] = shutil.disk_usage(HOME).free - free
    if apply:
        save(STATE/'last.json', result)
        logs = STATE/'history'
        logs.mkdir(exist_ok=True)
        save(logs/(str(int(now))+'.json'), result)
        for f in logs.glob('*.json'):
            if f.stem.isdigit() and now-int(f.stem) > 30*DAY:
                f.unlink()
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('plan','apply','tick','status','pins'))
    action = parser.parse_args().action
    os.umask(0o077)
    require(os.getuid() != 0, 'run as local operator')
    if action == 'pins':
        print(json.dumps(pins()))
        return
    if action == 'status':
        print(json.dumps(read(STATE/'last.json'), indent=2))
        return
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    require(STATE.resolve() == STATE and STATE.stat().st_uid == os.getuid(), 'unsafe state directory')
    with contextlib.ExitStack() as stack:
        for path in (STATE/'lock', backup.STATE/'lock', RUNTIME/'verify-operating.lock',
                     RUNTIME/'provider/artifact-recovery.lock'):
            file = stack.enter_context(path.open('a'))
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        print(json.dumps(maintain(action)))


if __name__ == '__main__':
    main()
