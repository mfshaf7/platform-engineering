"""Internal artifact recovery adapter for the existing complete-runtime lifecycle."""
from __future__ import annotations

import hashlib
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import selectors
import stat
import subprocess
import time
import yaml

PRODUCT = Path(__file__).resolve().parents[1]
SOURCE = PRODUCT.parents[1] / 'scripts/runtime_artifact_integrity.py'
POLICY = PRODUCT / 'runtime-integrity-policy.json'
INSTALL = '/usr/local/lib/platform-engineering/runtime-integrity'
WSL = '/mnt/c/Windows/System32/wsl.exe'


class RecoveryError(RuntimeError):
    pass


class RecoveryDeferred(RecoveryError):
    pass


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def root_command(arguments):
    policy = json.loads(POLICY.read_text())
    host = yaml.safe_load((PRODUCT.parents[1] / 'ansible/group_vars/all/main.yml').read_text())
    if not isinstance(policy.get('distribution'), str) or policy['distribution'] != host.get('platform_windows_wsl_distro'):
        raise RecoveryError('integrity helper distribution differs from the admitted Platform host')
    return [WSL, '-d', policy['distribution'], '-u', 'root', '--exec', *arguments]


# Keep the existing operation budget independent of the short connection deadline.
CONNECT_SECONDS = 40
BOOT_ID = Path('/proc/sys/kernel/random/boot_id')
UID_MAP = Path('/proc/self/uid_map')
BUDDY = Path('/proc/buddyinfo')
CGROUPS = Path('/sys/fs/cgroup')
GROUP = Path('/proc/self/cgroup')


class VerificationBlocked(RecoveryError):
    """Lost or untrusted proof. Never schedule an automatic image recheck."""


class NoConnection(Exception):
    """The helper did not receive permission to begin."""


def fragmented():
    """Advisory only. A snapshot of free blocks cannot establish connectivity."""
    try:
        rows = BUDDY.read_text().splitlines()
        return bool(rows) and all(len(row.split()) >= 12 and not any(
            int(n) for n in row.split()[11:]) for row in rows)
    except (OSError, ValueError):
        return False


def wait_for_bridge():
    # Only the current login supervisor's own cache. Never traverse to a
    # parent, the desktop, the build group, or the system memory controls.
    if fragmented():
        try:
            line = GROUP.read_text().strip()
            group = line.removeprefix('0::/')
            directory = CGROUPS / group
            if (line.startswith('0::/') and not Path(group).is_absolute() and '..' not in Path(group).parts
                    and directory.name.startswith('workspace-devint-')
                    and directory.name.endswith('.service') and directory.resolve() == directory):
                stats = dict(line.split() for line in (directory / 'memory.stat').read_text().splitlines())
                clean = int(stats['file']) - sum(int(stats[k]) for k in ('shmem', 'file_dirty', 'file_writeback'))
                amount = min(128 << 20, clean // 2)
                if amount >= 1 << 20:
                    (directory / 'memory.reclaim').write_text(f'{amount} swappiness=0')
        except (OSError, ValueError, KeyError):
            pass  # unsupported kernel, partial reclaim or no delegation
    for _ in range(15):
        time.sleep(2)
        if not fragmented():
            break


def identity():
    try:
        return dict(boot_id=BOOT_ID.read_text().strip(), helper_sha256=digest(SOURCE), policy_sha256=digest(POLICY))
    except OSError:
        raise VerificationBlocked('cannot establish the approved source and boot for integrity verification') from None


def verify_hidden_owners(entries):
    # On systemd user units PrivateTmp can imply a single-user namespace.
    # Unmapped IDs cannot identify root. Ask the existing user manager for
    # the host view of exactly these three objects, before invoking WSL.
    uid = os.geteuid()
    owners = {info.st_uid for info in entries.values()}
    if (uid == 0 or len(owners) != 1 or uid in owners
            or UID_MAP.read_text().split() != [str(uid), str(uid), '1']):
        raise VerificationBlocked('unsafe integrity installation; inspect ownership and permissions')
    expected = [f'0 {info.st_dev} {info.st_ino} {info.st_mode:x}'.encode('ascii') for info in entries.values()]
    try:
        result = subprocess.run(
            ['/usr/bin/systemd-run', '--user', '--quiet', '--wait', '--collect', '--pipe',
             '--property=NoNewPrivileges=yes', '--property=RuntimeMaxSec=5s',
             '/usr/bin/stat', '--format=%u %d %i %f', '--', *map(str, entries)],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=10, check=True)
    except (OSError, subprocess.SubprocessError):
        raise VerificationBlocked('host ownership check unavailable; inspect the user service manager') from None
    if result.stdout.splitlines() != expected:
        raise VerificationBlocked('unsafe integrity installation; host ownership or file identity differs')


def check_installation(expected):
    directory = Path(INSTALL)
    try:
        entries = {}
        for path in (directory, directory / SOURCE.name, directory / 'policy.json'):
            info = path.lstat()
            kind = stat.S_ISDIR if path == directory else stat.S_ISREG
            if info.st_mode & 0o022 or not kind(info.st_mode):
                raise VerificationBlocked('unsafe integrity installation; inspect ownership and permissions')
            entries[path] = info
        if any(info.st_uid != 0 for info in entries.values()):
            verify_hidden_owners(entries)
        if (digest(directory / SOURCE.name) == expected['helper_sha256']
                and digest(directory / 'policy.json') == expected['policy_sha256']):
            return
    except FileNotFoundError:
        pass
    except OSError:
        raise VerificationBlocked('integrity installation unreadable; inspect the installation') from None
    raise VerificationBlocked('missing or outdated integrity helper or policy; use the reviewed install-integrity procedure')


def receive_ready(child):
    # Do not block on an incomplete line. The root process has its own
    # timeout and EOF without the exact release line cannot start an action.
    deadline = time.monotonic() + CONNECT_SECONDS
    data = b''
    with selectors.DefaultSelector() as selector:
        selector.register(child.stdout, selectors.EVENT_READ)
        while b'\n' not in data and len(data) < 1024:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not selector.select(remaining):
                raise NoConnection()
            chunk = os.read(child.stdout.fileno(), 1024 - len(data))
            if not chunk:
                break
            data += chunk
    # Windows diagnostics may be localized UTF-16. Only an empty channel or
    # a native WSL failure before permission is eligible for reconnection.
    if not data or (not data.startswith(b'{') and 'Wsl/'.encode('utf-16-le') in data):
        raise NoConnection()
    try:
        result = json.loads(data)
    except (ValueError, UnicodeError):
        raise VerificationBlocked('invalid integrity handshake; inspect the installed helper and WSL connection') from None
    if not isinstance(result, dict) or result.get('status') != 'ready':
        raise VerificationBlocked('integrity helper rejected startup; inspect installed custody and policy')
    return result


def exchange(command, expected, action, before_start):
    try:
        child = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    except OSError:
        raise VerificationBlocked('cannot launch WSL; check the Windows executable and WSL integration') from None
    with child:
        try:
            ready = receive_ready(child)
            if ready != dict(expected, status='ready', action=action) or identity() != expected:
                raise VerificationBlocked('integrity helper, policy, boot or action differs from reviewed startup')
            if before_start is not None:
                before_start()
            # Past this point, even a broken pipe may follow an executed action.
            output, _ = child.communicate(b'run\n', timeout=640)
        except (OSError, subprocess.TimeoutExpired):
            raise VerificationBlocked('integrity response lost; outcome unknown, inspect the retained evidence') from None
        finally:
            if child.poll() is None:
                child.kill()
                child.wait()
    try:
        value = json.loads(output)
    except (ValueError, UnicodeError):
        raise VerificationBlocked('invalid integrity response; outcome unknown, inspect the retained evidence') from None
    if not isinstance(value, dict) or value.get('status') not in ('healthy', 'corrupt') or child.returncode:
        if child.returncode == 1 and isinstance(value, dict) and value.get('status') == 'operator-required' and isinstance(value.get('reason'), str):
            raise RecoveryError(value['reason'][:400])
        raise VerificationBlocked('integrity operation outcome unknown; inspect the retained evidence')
    return value


def helper(action, *, before_start=None):
    if action not in {'check', 'repair', 'confirm'}:
        raise RecoveryError('unsupported integrity helper action')
    expected = identity()
    for attempt in range(2):
        check_installation(expected)
        command = root_command(['/usr/bin/timeout', '--kill-after=30s', '600s', '/usr/bin/python3', '-I',
                                INSTALL + '/runtime_artifact_integrity.py', '--await-start', action])
        try:
            value = exchange(command, expected, action, before_start)
            break
        except NoConnection:
            if attempt or action == 'repair':
                raise VerificationBlocked('WSL connection unavailable before integrity work; check host memory and WSL') from None
            print('Console startup: WSL connection unavailable before integrity work, reconnecting once', flush=True)
            wait_for_bridge()
    if any(value.get(key) != v for key, v in expected.items()) or identity() != expected:
        raise VerificationBlocked('integrity result does not match this boot, reviewed helper and policy')
    references = value.get('checked_references')
    checked = value.get('checked_monotonic')
    if (not isinstance(references, list) or not references or any(not isinstance(ref, str) or not ref for ref in references)
            or len(set(references)) != len(references) or type(value.get('checked_images')) is not int
            or value['checked_images'] != len(references) or type(checked) not in (int, float)
            or not 0 <= time.monotonic() - checked <= 640 or not isinstance(value.get('pending_repairs'), list)
            or not isinstance(value.get('corrupt'), list) or not isinstance(value.get('repaired'), list)
            or (action != 'repair' and bool(value['corrupt']) != (value['status'] == 'corrupt'))):
        raise VerificationBlocked('incomplete or inconsistent image integrity proof')
    for group in ('pending_repairs', 'corrupt'):
        if any(not isinstance(item, dict) or item.get('reference') not in references for item in value[group]):
            raise VerificationBlocked('image finding outside verified inventory')
    if ((action != 'repair' and value['repaired']) or any(ref not in references for ref in value['repaired'])
            or (action == 'repair' and any(item['reference'] not in value['repaired'] for item in value['corrupt']))):
        raise VerificationBlocked('unexpected or incomplete repair result')
    if action in {'repair', 'confirm'} and value['status'] != 'healthy':
        raise VerificationBlocked('replacement/readiness verification still detects corruption; incident remains open')
    if action == 'confirm' and value['pending_repairs']:
        raise VerificationBlocked('consumer readiness remains unconfirmed for an open repair')
    return value


def install(run):
    """Operator/admin commissioning only, called AFTER exact Security acceptance."""
    run(root_command(['/usr/bin/install', '-d', '-m', '0755', INSTALL]))
    for source, name in ((SOURCE, 'runtime_artifact_integrity.py'), (POLICY, 'policy.json')):
        run(root_command(['/usr/bin/install', '-o', 'root', '-g', 'root', '-m', '0644', str(source), INSTALL + '/' + name]))
    return helper('check')


def save(root, value):
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    target = root / 'artifact-recovery.json'
    if target.is_symlink():
        raise RecoveryError('unsafe recovery journal')
    temporary = root / '.artifact-recovery.pending'
    if temporary.is_symlink():
        raise RecoveryError('unsafe recovery journal temporary path')
    temporary.write_text(json.dumps(value, sort_keys=True) + '\n'); temporary.chmod(0o600)
    with temporary.open('rb') as stream:
        os.fsync(stream.fileno())
    temporary.replace(target)
    descriptor = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def journal(root):
    path = root / 'artifact-recovery.json'
    if path.is_symlink():
        raise RecoveryError('unsafe recovery journal')
    if not path.exists():
        return {'state': 'healthy'}
    try:
        value = json.loads(path.read_text())
        if not isinstance(value, dict) or not isinstance(value.get('state'), str):
            raise ValueError()
        return value
    except (ValueError, OSError):
        raise RecoveryError('invalid recovery journal; preserve evidence and inspect current owner state') from None


def blocked(root):
    try:
        value = journal(root)
    except RecoveryError as exc:
        return str(exc)
    if value['state'] in {'quiescing', 'repairing', 'operator-required', 'restored-awaiting-readiness', 'resume-requested'}:
        return 'Artifact recovery: ' + value.get('reason', value['state'])
    return None


@contextmanager
def owner_guard(root, *, exclusive):
    directory = root / 'provider'
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    descriptor = os.open(directory / 'artifact-recovery.lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(descriptor, (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RecoveryDeferred('owner work and artifact repair are mutually exclusive; retry after current operation finishes') from None
        yield
    finally:
        os.close(descriptor)


def assert_idle(root, run):
    # The caller already holds the complete-runtime lifecycle lock. Respect
    # independent owner/provider work and Helm compensation before quiescence.
    pending = json.loads(run(['helm', '--kubeconfig', '/etc/rancher/k3s/k3s.yaml', 'list', '-A', '--pending', '-o', 'json']).stdout)
    if pending:
        raise RecoveryDeferred('owner Helm operation/rollback is still pending; repair deferred')
    for path in (root / 'provider/operations').glob('*.json'):
        value = json.loads(path.read_text())
        if value.get('state') in {'requested', 'queued', 'running'}:
            raise RecoveryDeferred('Platform owner operation is still active; repair deferred')


def affected_controllers(report, run):
    """Plan all shared consumers before the first scale; never select data PVCs."""
    allowed = json.loads(POLICY.read_text())['namespaces']
    references = {value['reference'] for value in report['corrupt']}
    pods = json.loads(run(['k3s', 'kubectl', 'get', 'pods', '-A', '-o', 'json']).stdout)['items']
    selected, completed = {}, []
    for pod in pods:
        statuses = pod.get('status', {}).get('containerStatuses', []) + pod.get('status', {}).get('initContainerStatuses', [])
        if not any(c.get('imageID', '').removeprefix('docker-pullable://') in references for c in statuses):
            continue
        ns, name = pod['metadata']['namespace'], pod['metadata']['name']
        if ns not in allowed:
            raise RecoveryError('affected image has an unmanaged consumer; no consumers stopped')
        if pod.get('status', {}).get('phase') == 'Succeeded':
            completed.append((ns, name, pod['metadata']['uid']))
            continue
        owners = [x for x in pod['metadata'].get('ownerReferences', []) if x.get('controller')]
        if len(owners) != 1:
            raise RecoveryError('affected pod has no unique managed controller')
        owner = owners[0]
        if owner['kind'] == 'ReplicaSet':
            replica = json.loads(run(['k3s', 'kubectl', '-n', ns, 'get', 'replicaset', owner['name'], '-o', 'json']).stdout)
            owners = [x for x in replica['metadata'].get('ownerReferences', []) if x.get('controller')]
            if len(owners) != 1:
                raise RecoveryError('affected ReplicaSet has no unique deployment')
            owner = owners[0]
        if owner['kind'] not in {'Deployment', 'StatefulSet'}:
            raise RecoveryError('affected image is busy in an unsupported controller; no cache repair')
        resource = owner['kind'].lower() + '/' + owner['name']
        value = json.loads(run(['k3s', 'kubectl', '-n', ns, 'get', resource, '-o', 'json']).stdout)
        if value['metadata']['uid'] != owner['uid']:
            raise RecoveryError('consumer identity changed during repair planning')
        selected[(ns, resource)] = {'namespace': ns, 'resource': resource,
                                    'uid': owner['uid'], 'replicas': value['spec'].get('replicas', 1)}
    return list(selected.values()), completed


def recover_images(root, run, report):
    if json.loads(POLICY.read_text()).get('automatic_repair') is not True:
        raise RecoveryError('automatic image repair is disabled; consumers unchanged')
    with owner_guard(root, exclusive=True):
        return _recover_images(root, run, report)


def _recover_images(root, run, report):
    assert_idle(root, run)
    current = journal(root)
    prior = {item['reference'] for item in current.get('corrupt', [])}
    incoming = {item['reference'] for item in report.get('corrupt', [])}
    additional = (current['state'] == 'restored-awaiting-readiness' and prior and incoming and prior.isdisjoint(incoming))
    interrupted = (current['state'] in {'repairing', 'resume-requested'} and incoming and incoming <= prior
                   and all(item.get('resume_from_archive') is True for item in report['corrupt']))
    if current['state'] in {'repairing', 'operator-required', 'restored-awaiting-readiness', 'resume-requested'} and not (additional or interrupted):
        raise RecoveryError('earlier uncertain/failed recovery requires operator inspection; not replayed')
    controllers, completed = affected_controllers(report, run)
    to_retire = list(completed)
    if additional or interrupted:
        # Keep original desired replicas and consumer identities across distinct
        # artifacts. Root incidents still enforce one replacement per image.
        selected = {(item['namespace'], item['resource']): item for item in controllers}
        for item in current.get('controllers', []):
            key = (item['namespace'], item['resource'])
            if key in selected and selected[key]['uid'] != item['uid']:
                raise RecoveryError('consumer identity changed during recovery')
            selected[key] = item
        controllers = list(selected.values())
        completed = current.get('completed_pods', []) + [item for item in completed if item not in current.get('completed_pods', [])]
    if current['state'] == 'quiescing':
        # Safe idempotent continuation before the destructive-attempt boundary.
        controllers = current['controllers']
    value = {**current, 'state': 'quiescing', 'controllers': controllers,
             'corrupt': current.get('corrupt', []) + [item for item in report['corrupt'] if item['reference'] not in prior]
                        if additional or interrupted else report['corrupt'],
             'completed_pods': current.get('completed_pods', completed) if current['state'] == 'quiescing' else completed,
             'started_at': current.get('started_at', time.time()) if additional or interrupted else time.time()}
    save(root, value)
    for item in controllers:
        observed = json.loads(run(['k3s', 'kubectl', '-n', item['namespace'], 'get', item['resource'], '-o', 'json']).stdout)
        if observed['metadata']['uid'] != item['uid']:
            raise RecoveryError('consumer identity changed before quiescence')
        if observed['spec'].get('replicas', 1) == 0:
            continue
        run(['k3s', 'kubectl', '-n', item['namespace'], 'scale', item['resource'],
             '--replicas=0', '--current-replicas=' + str(item['replicas'])])
    for ns, name, uid in to_retire:
        # Completed pods have no mutable running work; delete only the exact UID.
        run(['k3s', 'kubectl', 'delete', '--raw', '/api/v1/namespaces/' + ns + '/pods/' + name, '-f', '-'],
            input_value=json.dumps({'apiVersion': 'v1', 'kind': 'DeleteOptions', 'preconditions': {'uid': uid}}))
    deadline = time.monotonic() + 120
    while controllers:
        remaining = []
        for item in controllers:
            observed = json.loads(run(['k3s', 'kubectl', '-n', item['namespace'], 'get', item['resource'], '-o', 'json']).stdout)
            if observed['metadata']['uid'] != item['uid']:
                raise RecoveryError('consumer was replaced during quiescence; no cache repair')
            if observed.get('status', {}).get('replicas', 0):
                remaining.append(item)
        if not remaining:
            break
        if time.monotonic() >= deadline:
            raise RecoveryError('consumers did not quiesce within120seconds; cache unchanged')
        time.sleep(2)
    value['state'] = 'repairing'; save(root, value)
    try:
        repaired = helper('repair')
    except RecoveryError as exc:
        value.update(state='operator-required', reason=str(exc)); save(root, value)
        raise
    value.update(state='restored-awaiting-readiness',
                 repaired=sorted(set(current.get('repaired', []) + repaired['repaired']))); save(root, value)
    return repaired


def frontend_restartable(revision):
    import console_frontend_artifact as frontend
    try:
        _, _, version = frontend.toolchain()
        target = frontend.artifact_path(revision, version)
        incident = target.parent / ('.recovery-' + target.name + '.json')
        if incident.is_symlink():
            raise RecoveryError('unsafe frontend recovery journal')
        if incident.exists() and json.loads(incident.read_text()).get('phase') != 'closed':
            frontend.validate_artifact(target, revision, version)
    except (frontend.FrontendArtifactError, ValueError, OSError):
        raise RecoveryError('frontend repair did not produce a verified artifact; inspect retained recovery evidence') from None


def remember_check_failure(root, exc):
    if isinstance(exc, VerificationBlocked):
        return False
    current = journal(root)
    if current['state'] != 'healthy':
        return False
    previous = current.get('automatic_recheck')
    save(root, {**current, 'state': 'operator-required', 'reason': str(exc),
                'automatic_recheck': {'failure_stage': 'integrity-check', 'result': 'eligible',
                                      'failed_at': time.time(),
                                      'attempted_boot_id': previous.get('attempted_boot_id') if isinstance(previous, dict) else None}})
    return True


def recheck_latched(root, run):
    """One verification attempt per boot, never a retry of image replacement."""
    if json.loads(POLICY.read_text()).get('automatic_verification_resume') is not True:
        return None
    with owner_guard(root, exclusive=True):
        current = journal(root)
        retry = current.get('automatic_recheck')
        boot = Path('/proc/sys/kernel/random/boot_id').read_text().strip()
        if (current['state'] != 'operator-required' or not isinstance(retry, dict)
            or retry.get('failure_stage') != 'integrity-check'
            or retry.get('result') not in {'eligible', 'checking', 'blocked'}
            or retry.get('attempted_boot_id') == boot):
            return None
        assert_idle(root, run)
        retry = {**retry, 'attempted_boot_id': boot, 'result': 'checking'}
        save(root, {**current, 'automatic_recheck': retry})
        try:
            report = helper('check', before_start=lambda: assert_idle(root, run))
            references = report.get('checked_references')
            if (report.get('status') != 'healthy' or report.get('corrupt') != []
                or report.get('pending_repairs') != [] or report.get('boot_id') != boot
                or not isinstance(references, list) or not references
                or any(not isinstance(ref, str) for ref in references)
                or len(set(references)) != len(references)
                or type(report.get('checked_images')) is not int
                or report['checked_images'] != len(references)
                or not isinstance(report.get('checked_monotonic'), (int, float))
                or not 0 <= time.monotonic() - report['checked_monotonic'] <= 640):
                raise RecoveryError('fresh verification does not prove complete healthy coverage without pending repairs')
        except RecoveryDeferred:
            # Work arrived while connecting. The helper never received a release.
            save(root, current)
            raise
        except RecoveryError as exc:
            result = 'inspection-required' if isinstance(exc, VerificationBlocked) else 'blocked'
            save(root, {**current, 'automatic_recheck': {**retry, 'result': result, 'reason': str(exc)}})
            return None
        save(root, {**current, 'state': 'restored-awaiting-readiness',
                    'automatic_recheck': {**retry, 'result': 'verified-awaiting-readiness', 'proof': report}})
        return report


def startup(root, run, *, revision=None, on_recovery=lambda: None):
    check_failed = False
    retained_latch = False
    try:
        current = journal(root)
        if current['state'] == 'operator-required':
            on_recovery()
            report = recheck_latched(root, run)
            if report is None:
                retained_latch = True
                raise RecoveryError(current.get('reason', 'earlier failed recovery requires inspection'))
            if revision is not None:
                frontend_restartable(revision)
            return report
        if current['state'] == 'deferred':
            assert_idle(root, run)
        if revision is not None:
            frontend_restartable(revision)
        try:
            report = helper('check')
        except RecoveryError as exc:
            check_failed = remember_check_failure(root, exc)
            raise
        if report['status'] == 'corrupt':
            on_recovery()
            report = recover_images(root, run, report)
        elif journal(root)['state'] == 'repairing':
            # Fresh trusted bytes can prove a replacement completed before a
            # crash. Resume readiness without repeating destructive effects.
            save(root, {**journal(root), 'state': 'restored-awaiting-readiness'})
        elif journal(root)['state'] == 'operator-required':
            raise RecoveryError('uncertain previous recovery is latched; operator inspection required')
        return report
    except RecoveryDeferred as exc:
        # A busy owner must not erase a retained repair or its retry guard.
        current = journal(root)
        if current['state'] not in {'operator-required', 'quiescing', 'repairing', 'restored-awaiting-readiness', 'resume-requested'}:
            save(root, {**current, 'state': 'deferred', 'reason': str(exc)})
        raise
    except RecoveryError as exc:
        current = journal(root)
        if not check_failed and not retained_latch:
            current.pop('automatic_recheck', None)
        current.update(state='operator-required', reason=str(exc)); save(root, current)
        raise


def runtime_fault(run):
    allowed = json.loads(POLICY.read_text())['namespaces']
    pods = json.loads(run(['k3s', 'kubectl', 'get', 'pods', '-A', '-o', 'json']).stdout)['items']
    for pod in pods:
        if pod['metadata']['namespace'] not in allowed:
            continue
        for item in pod.get('status', {}).get('containerStatuses', []):
            state = item.get('state', {})
            if state.get('waiting', {}).get('reason') in {'CrashLoopBackOff', 'RunContainerError'}:
                return True
            if state.get('terminated', {}).get('exitCode', 0):
                return True
        if pod.get('status', {}).get('phase') == 'Running' and any(c.get('type') == 'Ready' and c.get('status') == 'False' for c in pod.get('status', {}).get('conditions', [])):
            return True
    return False


def confirmed(root):
    try:
        value = helper('confirm')
    except RecoveryError as exc:
        current = journal(root)
        # Preserve an explicit pending recovery when the helper reports that
        # consumers are still starting. Never leave a stale healthy result.
        if isinstance(exc, VerificationBlocked) or current['state'] == 'healthy':
            current.pop('automatic_recheck', None)
            save(root, {**current, 'state': 'operator-required', 'reason': str(exc)})
        raise
    save(root, {**journal(root), 'state': 'healthy', 'checked_images': value['checked_images'], 'confirmed_at': time.time()})
    return value


def maintenance(root, run, supervisor, *, revision=None):
    """Existing timer: bounded verification and retained-supervisor recovery."""
    import console_frontend_artifact as frontend
    current = journal(root)
    if current['state'] == 'operator-required':
        if recheck_latched(root, run) is None:
            return False
        save(root, {**journal(root), 'state': 'resume-requested'})
        run(['systemctl', '--user', '--no-block', 'restart', supervisor])
        return True
    if current['state'] in {'quiescing', 'repairing', 'restored-awaiting-readiness', 'resume-requested'}:
        return False
    fault = runtime_fault(run)
    active = run(['systemctl', '--user', 'is-active', '--quiet', 'governance-console-cross-domain-console.service'], check=False).returncode == 0
    if not fault and active:
        if current['state'] == 'unresolved-runtime-fault':
            save(root, {**current, 'state': 'healthy'})
        return False
    if current['state'] == 'unresolved-runtime-fault':
        return False  # no repeated full scans for the same ongoing failure
    assert_idle(root, run)
    try:
        report = helper('check')
    except RecoveryError as exc:
        remember_check_failure(root, exc)
        raise
    needs_resume = report['status'] == 'corrupt'
    if needs_resume:
        recover_images(root, run, report)
    elif any(item.get('recovered') is True for item in report.get('cache_readbacks', [])):
        # The idle-checked verifier restored trusted reads without replacing
        # an image. Resume through the same retained supervisor.
        needs_resume = True
    elif not active:
        # Only a proven corrupt derived artifact authorizes automatic rebuild.
        try:
            _, _, version = frontend.toolchain()
            if revision is None:
                raise RecoveryError('failed frontend has no accepted source identity')
            selected = frontend.artifact_path(revision, version)
            frontend.validate_artifact(selected, revision, version)
        except frontend.FrontendArtifactError:
            needs_resume = True
    if not needs_resume:
        save(root, {**current, 'state': 'unresolved-runtime-fault', 'reason': 'No declared artifact corruption proven; owner diagnosis required'})
        return False
    save(root, {**journal(root), 'state': 'resume-requested'})
    # Child owner helpers must be retained by their established supervisor,
    # never created inside a short-lived timer service cgroup.
    run(['systemctl', '--user', '--no-block', 'restart', supervisor])
    return True
