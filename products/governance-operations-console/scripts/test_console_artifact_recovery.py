#!/usr/bin/env python3
from contextlib import contextmanager
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import ANY, patch

import console_artifact_recovery as recovery


class RecoveryTests(unittest.TestCase):
    def healthy_report(self):
        return {'status': 'healthy', 'corrupt': [], 'pending_repairs': [],
                'checked_images': 1, 'checked_references': ['repo@sha256:' + 'a'*64],
                'boot_id': Path('/proc/sys/kernel/random/boot_id').read_text().strip(),
                'checked_monotonic': recovery.time.monotonic()}

    def latch(self, root):
        with patch.object(recovery, 'helper', side_effect=recovery.RecoveryError('read unavailable')):
            with self.assertRaisesRegex(recovery.RecoveryError, 'read unavailable'):
                recovery.startup(root, None)
        return recovery.journal(root)

    def test_check_failure_can_resume_but_not_become_healthy_before_owner_confirmation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            recovery.save(root, {'state': 'healthy', 'controllers': [{'uid': 'original'}]})
            previous = self.latch(root)
            self.assertEqual(previous['automatic_recheck']['failure_stage'], 'integrity-check')
            with patch.object(recovery, 'helper', return_value=self.healthy_report()) as helper, \
                 patch.object(recovery, 'assert_idle'), patch.object(recovery, 'recover_images') as repair:
                result = recovery.startup(root, None)
            self.assertEqual(result['status'], 'healthy')
            helper.assert_called_once_with('check', before_start=ANY); repair.assert_not_called()
            current = recovery.journal(root)
            self.assertEqual(current['controllers'], previous['controllers'])
            self.assertEqual(current['state'], 'restored-awaiting-readiness')
            with patch.object(recovery, 'helper', side_effect=recovery.RecoveryError('owner not ready')):
                with self.assertRaisesRegex(recovery.RecoveryError, 'owner not ready'):
                    recovery.confirmed(root)
            self.assertEqual(recovery.journal(root), current)
            with patch.object(recovery, 'helper', return_value=self.healthy_report()): recovery.confirmed(root)
            self.assertEqual(recovery.journal(root)['state'], 'healthy')

    def test_bad_or_incomplete_recheck_stays_latched_and_does_not_restart(self):
        mutations = [{'status': 'corrupt'}, {'corrupt': [{'reference': 'bad'}]},
                     {'pending_repairs': None}, {'boot_id': 'old-boot'},
                     {'checked_references': []}, {'checked_images': 2},
                     {'checked_references': ['duplicate', 'duplicate'], 'checked_images': 2},
                     {'checked_monotonic': -1000}, {'checked_monotonic': recovery.time.monotonic() + 1000}]
        mutations += [{'pending_repairs': [{'phase': phase}]} for phase in
                      ('attempted', 'importing-archive', 'restored-awaiting-readiness')]
        for delta in mutations:
            with self.subTest(delta=delta), tempfile.TemporaryDirectory() as directory:
                root = Path(directory); self.latch(root); calls = []
                def run(args, **kwargs): calls.append(args)
                with patch.object(recovery, 'assert_idle'), \
                     patch.object(recovery, 'helper', return_value={**self.healthy_report(), **delta}), \
                     patch.object(recovery, 'recover_images') as repair:
                    self.assertFalse(recovery.maintenance(root, run, 'retained.service'))
                self.assertEqual(recovery.journal(root)['state'], 'operator-required')
                self.assertEqual(recovery.journal(root)['automatic_recheck']['result'], 'blocked')
                self.assertEqual(calls, []); repair.assert_not_called()

    def test_failed_recheck_is_not_repeated_in_the_same_boot_and_survives_reload(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); self.latch(root)
            with patch.object(recovery, 'assert_idle'), \
                 patch.object(recovery, 'helper', side_effect=recovery.RecoveryError('read unavailable')) as helper:
                self.assertIsNone(recovery.recheck_latched(root, None))
                saved = recovery.journal(root)
                recovery.save(root, json.loads(json.dumps(saved)))
                self.assertIsNone(recovery.recheck_latched(root, None))
            helper.assert_called_once_with('check', before_start=ANY)
            # The persisted guard from an earlier boot permits one new check.
            saved['automatic_recheck']['attempted_boot_id'] = 'previous-boot'
            recovery.save(root, saved)
            with patch.object(recovery, 'assert_idle'), patch.object(recovery, 'helper', return_value=self.healthy_report()):
                self.assertIsNotNone(recovery.recheck_latched(root, None))

    def test_busy_owner_preserves_failure_and_unspent_recheck(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); previous = self.latch(root)
            with patch.object(recovery, 'assert_idle', side_effect=recovery.RecoveryDeferred('busy')), \
                 patch.object(recovery, 'helper') as helper:
                with self.assertRaisesRegex(recovery.RecoveryDeferred, 'busy'):
                    recovery.startup(root, None)
            self.assertEqual(recovery.journal(root), previous); helper.assert_not_called()

    def test_failed_repair_does_not_gain_automatic_release(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch.object(recovery, 'helper', return_value={'status': 'corrupt'}), \
                 patch.object(recovery, 'recover_images', side_effect=recovery.RecoveryError('uncertain import')):
                with self.assertRaisesRegex(recovery.RecoveryError, 'uncertain import'):
                    recovery.startup(root, None)
            failed = recovery.journal(root)
            self.assertEqual(failed['state'], 'operator-required')
            self.assertEqual(failed['reason'], 'uncertain import')
            self.assertNotIn('automatic_recheck', failed)
            with patch.object(recovery, 'helper') as helper:
                self.assertIsNone(recovery.recheck_latched(root, None))
            helper.assert_not_called()

    def test_check_failure_during_pending_recovery_cannot_be_reclassified(self):
        for state in ('repairing', 'quiescing', 'restored-awaiting-readiness', 'resume-requested'):
            with self.subTest(state=state), tempfile.TemporaryDirectory() as directory:
                root = Path(directory); recovery.save(root, {'state': state, 'controllers': [{'uid': 'original'}]})
                self.latch(root)
                self.assertNotIn('automatic_recheck', recovery.journal(root))
                self.assertEqual(recovery.journal(root)['controllers'], [{'uid': 'original'}])

    def test_frontend_failure_after_verified_recheck_cannot_reuse_old_eligibility(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); self.latch(root)
            with patch.object(recovery, 'assert_idle'), patch.object(recovery, 'helper', return_value=self.healthy_report()), \
                 patch.object(recovery, 'frontend_restartable', side_effect=recovery.RecoveryError('bad frontend')):
                with self.assertRaisesRegex(recovery.RecoveryError, 'bad frontend'):
                    recovery.startup(root, None, revision='accepted')
            self.assertEqual(recovery.journal(root)['state'], 'operator-required')
            self.assertNotIn('automatic_recheck', recovery.journal(root))
            with patch.object(recovery, 'helper') as helper:
                self.assertIsNone(recovery.recheck_latched(root, None))
            helper.assert_not_called()

    def test_initial_frontend_failure_is_not_classified_as_an_image_check_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            recovery.save(root, {'state': 'healthy'})
            with patch.object(recovery, 'frontend_restartable', side_effect=recovery.RecoveryError('bad frontend')):
                with self.assertRaisesRegex(recovery.RecoveryError, 'bad frontend'):
                    recovery.startup(root, None, revision='accepted')
            self.assertEqual(recovery.journal(root)['state'], 'operator-required')
            self.assertNotIn('automatic_recheck', recovery.journal(root))

    def test_recheck_uses_only_existing_retained_supervisor_and_keeps_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); self.latch(root); calls = []
            with patch.object(recovery, 'assert_idle'), patch.object(recovery, 'helper', return_value=self.healthy_report()):
                self.assertTrue(recovery.maintenance(root, lambda args: calls.append(args), 'retained.service'))
            self.assertEqual(calls, [['systemctl', '--user', '--no-block', 'restart', 'retained.service']])
            self.assertEqual(recovery.journal(root)['state'], 'resume-requested')
            self.assertEqual(recovery.journal(root)['automatic_recheck']['result'], 'verified-awaiting-readiness')

    def test_policy_can_disable_recheck_without_altering_the_latch(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); previous = self.latch(root)
            policy = root / 'disabled.json'; policy.write_text('{"automatic_verification_resume": false}')
            with patch.object(recovery, 'POLICY', policy), patch.object(recovery, 'helper') as helper:
                self.assertIsNone(recovery.recheck_latched(root, None))
            self.assertEqual(recovery.journal(root), previous); helper.assert_not_called()

    def test_maintenance_check_failure_records_the_same_explicit_eligibility(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            def run(args, **kwargs): return subprocess.CompletedProcess(args, 0, '')
            with patch.object(recovery, 'runtime_fault', return_value=True), patch.object(recovery, 'assert_idle'), \
                 patch.object(recovery, 'helper', side_effect=recovery.RecoveryError('read unavailable')):
                with self.assertRaisesRegex(recovery.RecoveryError, 'read unavailable'):
                    recovery.maintenance(root, run, 'retained.service')
            value = recovery.journal(root)
            self.assertEqual(value['state'], 'operator-required')
            self.assertEqual(value['automatic_recheck']['result'], 'eligible')

    def test_successful_old_recheck_is_evidence_not_permission_to_clear_a_new_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); self.latch(root)
            with patch.object(recovery, 'assert_idle'), patch.object(recovery, 'helper', return_value=self.healthy_report()):
                recovery.recheck_latched(root, None)
            value = recovery.journal(root)
            value.update(state='operator-required', reason='new unrelated failure')
            value['automatic_recheck']['attempted_boot_id'] = 'previous-boot'
            recovery.save(root, value)
            with patch.object(recovery, 'helper') as helper:
                self.assertIsNone(recovery.recheck_latched(root, None))
            helper.assert_not_called()

    def test_new_check_failure_after_success_does_not_reset_the_same_boot_budget(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); self.latch(root)
            with patch.object(recovery, 'assert_idle'), patch.object(recovery, 'helper', return_value=self.healthy_report()):
                recovery.recheck_latched(root, None)
                recovery.confirmed(root)
            self.latch(root)
            with patch.object(recovery, 'helper') as helper:
                self.assertIsNone(recovery.recheck_latched(root, None))
            helper.assert_not_called()

    def test_proven_cache_readback_resumes_existing_supervisor_without_image_replacement(self):
        for recovered in (False, True):
            with self.subTest(recovered=recovered), tempfile.TemporaryDirectory() as directory:
                root = Path(directory); calls = []
                def run(args, **kwargs):
                    calls.append(args); return subprocess.CompletedProcess(args, 0, '')
                with patch.object(recovery, 'runtime_fault', return_value=True), \
                     patch.object(recovery, 'assert_idle') as idle, \
                     patch.object(recovery, 'helper', return_value={'status': 'healthy', 'cache_readbacks': [{'recovered': recovered}]}), \
                     patch.object(recovery, 'recover_images') as replace:
                    self.assertEqual(recovery.maintenance(root, run, 'retained.service'), recovered)
                idle.assert_called_once(); replace.assert_not_called()
                self.assertEqual(['systemctl', '--user', '--no-block', 'restart', 'retained.service'] in calls, recovered)
                self.assertEqual(recovery.journal(root)['state'], 'resume-requested' if recovered else 'unresolved-runtime-fault')

    def test_maintenance_never_replaces_a_pending_recovery_journal(self):
        for state in ('quiescing', 'repairing', 'restored-awaiting-readiness', 'resume-requested', 'operator-required'):
            with self.subTest(state=state), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                original = {'state': state, 'controllers': [{'uid': 'original', 'replicas': 1}],
                            'corrupt': [{'reference': 'original'}], 'completed_pods': [['ns', 'pod', 'uid']]}
                recovery.save(root, original)
                with patch.object(recovery, 'runtime_fault') as fault, patch.object(recovery, 'helper') as helper:
                    self.assertFalse(recovery.maintenance(root, None, 'retained.service'))
                fault.assert_not_called(); helper.assert_not_called()
                self.assertEqual(recovery.journal(root), original)

    def test_unknown_fault_preserves_existing_recovery_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); retained = {'state': 'healthy', 'controllers': [{'uid': 'original'}],
                                               'inspected_resume': {'receipt': 'retained'}}
            recovery.save(root, retained)
            def run(args, **kwargs): return subprocess.CompletedProcess(args, 0, '')
            with patch.object(recovery, 'runtime_fault', return_value=True), patch.object(recovery, 'assert_idle'), \
                 patch.object(recovery, 'helper', return_value={'status': 'healthy'}):
                self.assertFalse(recovery.maintenance(root, run, 'retained.service'))
            current = recovery.journal(root)
            self.assertEqual(current['controllers'], retained['controllers'])
            self.assertEqual(current['inspected_resume'], retained['inspected_resume'])
            with patch.object(recovery, 'runtime_fault', return_value=False):
                self.assertFalse(recovery.maintenance(root, run, 'retained.service'))
            self.assertEqual(recovery.journal(root)['state'], 'healthy')
            self.assertEqual(recovery.journal(root)['previous_incident']['controllers'], retained['controllers'])
            self.assertNotIn('reason', recovery.journal(root))
            self.assertEqual(recovery.journal(root)['inspected_resume'], retained['inspected_resume'])

    def test_unavailable_socket_and_closed_connect_are_not_a_started_verification(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.latch(root)
            with patch.object(recovery, 'assert_idle'), patch.object(recovery.time, 'sleep'), \
                 patch.object(recovery, 'local_command', side_effect=self.connection(root, ['offline', 'ready'])):
                proof = recovery.recheck_latched(root, None)
            self.assertEqual(proof['checked_images'], 1)
            self.assertEqual((root/'effects').read_text(), 'check')
            self.assertEqual((root/'starts').read_text(), 'checkcheck')
            self.assertEqual(recovery.journal(root)['state'], 'restored-awaiting-readiness')
            self.assertIsNone(recovery.recheck_latched(root, None))

    def test_owner_idle_rechecked_before_releasing_verification(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.latch(root)
            with patch.object(recovery, 'assert_idle', side_effect=[None, recovery.RecoveryDeferred('busy')]), \
                 patch.object(recovery.time, 'sleep'), \
                 patch.object(recovery, 'local_command', side_effect=self.connection(root, ['offline', 'ready'])):
                with self.assertRaises(recovery.RecoveryDeferred):
                    recovery.recheck_latched(root, None)
            self.assertFalse((root/'effects').exists())
            self.assertIsNone(recovery.journal(root)['automatic_recheck']['attempted_boot_id'])

    @staticmethod
    def host_rows(files):
        return [f'0 {info.st_dev} {info.st_ino} {info.st_mode:x}'
                for info in (path.stat() for path in files)]

    @staticmethod
    def host_output(rows):
        return ('\n'.join(rows) + '\n').encode()

    @contextmanager
    def isolated_install(self):
        from types import SimpleNamespace
        import shutil
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            files = [root, root / recovery.SOURCE.name, root / 'policy.json', root / recovery.TRANSPORT.name]
            shutil.copyfile(recovery.TRANSPORT, files[3])
            shutil.copyfile(recovery.SOURCE, files[1])
            shutil.copyfile(recovery.POLICY, files[2])
            for path in files[1:]:
                path.chmod(0o644)
            native = Path.lstat

            def hidden(path):
                info = native(path)
                if path not in files:
                    return info
                return SimpleNamespace(st_uid=65534, st_mode=info.st_mode, st_dev=info.st_dev, st_ino=info.st_ino)

            report = {**self.healthy_report(), **recovery.identity(), 'repaired': []}
            with patch.object(recovery, 'INSTALL', str(root)), patch.object(Path, 'lstat', hidden), \
                 patch.object(recovery.os, 'geteuid', return_value=1000), \
                 patch.object(recovery, 'UID_MAP') as mapping, \
                 patch.object(recovery.subprocess, 'run') as query, \
                 patch.object(recovery, 'exchange', return_value=report) as dispatch:
                mapping.read_text.return_value = '  1000   1000   1\n'
                query.return_value.stdout = self.host_output(self.host_rows(files))
                yield files, mapping, query, dispatch

    def test_scheduled_fault_verifies_the_host_objects_before_starting_the_checker(self):
        namespace = json.loads(recovery.POLICY.read_text())['namespaces'][0]

        def observe(args, **kwargs):
            if args[:4] == ['k3s', 'kubectl', 'get', 'pods']:
                status = dict(phase='Running', conditions=[dict(type='Ready', status=ready)])
                pod = dict(metadata=dict(namespace=namespace), status=status)
                return subprocess.CompletedProcess(args, 0, json.dumps({'items': [pod]}))
            if args[0] == 'helm':
                return subprocess.CompletedProcess(args, 0, '[]')
            if args[0] == 'systemctl' and 'is-active' in args:
                return subprocess.CompletedProcess(args, 0)
            self.fail('Unexpected state change')

        with self.isolated_install() as (files, _, query, dispatch):
            for ready, state in [('False', 'unresolved-runtime-fault'),
                                 ('False', 'unresolved-runtime-fault'), ('True', 'healthy')]:
                self.assertFalse(recovery.maintenance(files[0], observe, 'retained.service'))
                self.assertEqual(recovery.journal(files[0])['state'], state)
            query.assert_called_once()
            dispatch.assert_called_once()
            self.assertEqual(dispatch.call_args.args[2], 'check')
            self.assertEqual(query.call_args.args[0][-5:], ['--', *map(str, files)])
            self.assertIn('--user', query.call_args.args[0])
            self.assertIn('--property=NoNewPrivileges=yes', query.call_args.args[0])
            self.assertTrue(query.call_args.kwargs['check'])
            self.assertLessEqual(query.call_args.kwargs['timeout'], 10)

    def test_hidden_owner_requires_exact_host_identity_for_every_object(self):
        with self.isolated_install() as (files, _, query, dispatch):
            good = self.host_rows(files)
            for i in range(len(good)):
                for column, wrong in enumerate(('65534', '-1', '0', '81ff')):
                    fields = good[i].split()
                    fields[column] = wrong
                    query.return_value.stdout = self.host_output(good[:i] + [' '.join(fields)] + good[i+1:])
                    with self.subTest(path=i, column=column), self.assertRaises(recovery.VerificationBlocked):
                        recovery.helper('repair')
            for bad in (good[:-1], good + good, good[::-1], []):
                query.return_value.stdout = self.host_output(bad)
                with self.assertRaises(recovery.VerificationBlocked):
                    recovery.helper('confirm')
            dispatch.assert_not_called()

    def test_unavailable_host_check_blocks_helper_launch(self):
        with self.isolated_install() as (_, _, query, dispatch):
            for failure in (OSError(), subprocess.TimeoutExpired('stat', 10), subprocess.CalledProcessError(1, 'stat')):
                query.side_effect = failure
                with self.assertRaisesRegex(recovery.VerificationBlocked, 'ownership check unavailable'):
                    recovery.helper('check')
            dispatch.assert_not_called()

    def test_hidden_ownership_does_not_bypass_namespace_mode_or_digest_checks(self):
        with self.isolated_install() as (files, mapping, query, dispatch):
            mapping.read_text.return_value = '0 0 4294967295'
            with self.assertRaisesRegex(recovery.VerificationBlocked, 'unsafe integrity'):
                recovery.helper('check')
            query.assert_not_called()
            mapping.read_text.return_value = '1000 1000 1'
            files[2].write_text('changed')
            query.return_value.stdout = self.host_output(self.host_rows(files))
            with self.assertRaisesRegex(recovery.VerificationBlocked, 'install-integrity'):
                recovery.helper('check')
            files[2].chmod(0o666)
            with self.assertRaisesRegex(recovery.VerificationBlocked, 'unsafe integrity'):
                recovery.helper('check')
            files[2].unlink()
            files[2].symlink_to(recovery.POLICY)
            with self.assertRaisesRegex(recovery.VerificationBlocked, 'unsafe integrity'):
                recovery.helper('check')
            query.assert_called_once()
            dispatch.assert_not_called()

    def test_missing_or_stale_install_is_distinct_from_a_connection_failure(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(recovery, 'local_command') as launch:
            from types import SimpleNamespace
            native = Path.lstat
            def owned(path):
                return SimpleNamespace(st_mode=native(path).st_mode, st_uid=0)
            with patch.object(recovery, 'INSTALL', directory), patch.object(Path, 'lstat', owned):
                with self.assertRaisesRegex(recovery.VerificationBlocked, 'install-integrity'):
                    recovery.helper('check')
                for name in ('runtime_artifact_integrity.py','policy.json','local_recovery.py'):
                    (Path(directory)/name).write_text('stale')
                with self.assertRaisesRegex(recovery.VerificationBlocked, 'install-integrity'):
                    recovery.helper('confirm')
                Path(directory).chmod(0o777)
                with self.assertRaisesRegex(recovery.VerificationBlocked, 'unsafe integrity'):
                    recovery.helper('check')
            launch.assert_not_called()

    def test_connection_failure_before_repair_never_retries(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch.object(recovery, 'local_command', side_effect=self.connection(root, ['offline'])), \
                 patch.object(recovery.time, 'sleep') as wait:
                with self.assertRaises(recovery.VerificationBlocked):
                    recovery.helper('repair')
            wait.assert_not_called()
            self.assertEqual((root/'starts').read_text(), 'repair')
            self.assertFalse((root/'effects').exists())

    def test_retry_after_two_disconnects_keeps_permission_and_confirmation_separate(self):
        for action in ('check', 'confirm'):
            with self.subTest(action=action), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                recovery.save(root, {'state': 'healthy', 'corrupt': [{'reference': 'old'}],
                                    'reason': 'old connection', 'controllers': [{'uid': 'prior'}]})
                commands = self.connection(root, ['offline', 'offline', 'ready'])
                with patch.object(recovery, 'local_command', side_effect=commands), \
                     patch.object(recovery.time, 'sleep') as wait:
                    if action == 'check':
                        recovery.startup(root, None)
                        self.assertNotIn('confirmed_at', recovery.journal(root))
                    else:
                        recovery.confirmed(root)
                        current = recovery.journal(root)
                        self.assertNotIn('reason', current)
                        self.assertNotIn('corrupt', current)
                        self.assertEqual(current['previous_incident']['reason'], 'old connection')
                        self.assertEqual(current['previous_incident']['corrupt'], [{'reference':'old'}])
                        self.assertEqual(current['checked_references'], ['verified'])
                self.assertEqual([c.args[0] for c in wait.call_args_list], [2, 10])
                self.assertEqual((root/'effects').read_text(), action)
                self.assertEqual((root/'starts').read_text(), action*3)

    def test_reconnect_before_dispatch_runs_the_check_or_confirmation_once(self):
        for action in ('check', 'confirm'):
            with self.subTest(action=action), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                commands = self.connection(root, ['offline', 'ready'])
                with patch.object(recovery, 'local_command', side_effect=commands), \
                     patch.object(recovery.time, 'sleep') as wait:
                    if action == 'check':
                        result = recovery.startup(root, None)
                    else:
                        recovery.confirmed(root)
                        result = recovery.journal(root)
                self.assertEqual(result['checked_images'], 1)
                self.assertEqual((root/'effects').read_text(), action)
                self.assertEqual((root/'starts').read_text(), action * 2)
                wait.assert_called_once_with(2)
                self.assertNotIn('automatic_recheck', recovery.journal(root))

    def connection(self, root, modes):
        installed = patch.object(recovery, 'check_installation')
        installed.start()
        self.addCleanup(installed.stop)
        # An actual pipe, process and start boundary. No Windows, root or image access.
        import sys
        program = """
import json, os, sys, time
from pathlib import Path
root, mode, action, source, policy = sys.argv[1:]
with open(root + '/starts', 'a') as f: f.write(action)
if mode == 'offline': sys.exit(75)
if mode == 'noise16':
    sys.stdout.buffer.write('Error code: Wsl/Service/0x8007274c'.encode('utf-16-le'))
    sys.exit(1)
if mode == 'stalled': time.sleep(8)
if mode == 'denied':
    print(json.dumps({'status':'operator-required','reason':'policy rejected'}))
    sys.exit(1)
if mode == 'noise':
    print('unknown')
    sys.exit(1)
boot = Path('/proc/sys/kernel/random/boot_id').read_text().strip()
identity = dict(boot_id=boot, helper_sha256=source, policy_sha256=policy)
if mode == 'wrong': identity['helper_sha256'] = 'stale'
print(json.dumps(dict(identity, status='ready', action=action)), flush=True)
if sys.stdin.buffer.readline(6) != b'run\\n': sys.exit(2)
with open(root + '/effects','a') as f: f.write(action)
if mode == 'lost': sys.exit(1)
if mode == 'foreign': identity['boot_id']='different'
response = dict(identity, checked_monotonic=time.monotonic(), checked_references=['verified'],
                checked_images=1, corrupt=[], pending_repairs=[], status='healthy', repaired=[])
if mode == 'pending': response['pending_repairs']=[{'phase':'attempted', 'reference':'verified'}]
if mode == 'mismatch': response.update(status='corrupt', corrupt=[dict(reference='another')])
if mode == 'unexpected-repair': response.update(repaired=['verified'])
if mode == 'failed':
    print(json.dumps(dict(status='operator-required',reason='consumer unavailable')))
    sys.exit(1)
if mode == 'bad-count': response['checked_images']=0
if mode == 'changed': response['policy_sha256']='stale'
if mode == 'corrupt': response.update(status='corrupt', corrupt=[dict(reference='verified')])
if mode == 'unknown': response['status']='unexpected-state'
if mode == 'empty': response={}
print(json.dumps(response))
"""
        chain = iter(modes)
        def start(action):
            self.assertIn(action, ('check', 'confirm', 'repair'))
            return [sys.executable, '-I', '-c', program, str(root), next(chain), action,
                    recovery.digest(recovery.SOURCE), recovery.digest(recovery.POLICY)]
        return start

    def test_no_command_or_automatic_recheck_on_untrusted_or_exhausted_connection(self):
        for modes in (['offline'] * 5, ['denied'], ['wrong'], ['noise'], ['noise16']):
            with self.subTest(modes=modes), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                with patch.object(recovery, 'local_command', side_effect=self.connection(root, modes)), \
                     patch.object(recovery.time, 'sleep') as wait:
                    with self.assertRaises(recovery.RecoveryError):
                        recovery.startup(root, None)
                self.assertEqual((root/'starts').read_text(), 'check' * len(modes))
                self.assertFalse((root/'effects').exists())
                self.assertEqual(wait.call_count, len(modes) - 1)
                self.assertEqual(recovery.journal(root)['state'], 'operator-required')
                self.assertNotIn('automatic_recheck', recovery.journal(root))

    def test_lost_reply_cannot_repeat_an_operation_or_release_an_incident(self):
        for action in ('check', 'repair', 'confirm'):
            with self.subTest(action=action), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                with patch.object(recovery, 'local_command', side_effect=self.connection(root, ['lost'])), \
                     patch.object(recovery.time, 'sleep') as wait:
                    with self.assertRaisesRegex(recovery.RecoveryError, 'outcome unknown'):
                        if action == 'check':
                            recovery.startup(root, None)
                        elif action == 'confirm':
                            recovery.save(root, {'state':'restored-awaiting-readiness','controllers':[{'uid':'saved'}]})
                            recovery.confirmed(root)
                        else:
                            recovery.helper(action)
                wait.assert_not_called()
                self.assertEqual((root/'effects').read_text(), action)
                if action != 'repair':
                    self.assertNotIn('automatic_recheck', recovery.journal(root))
                    self.assertEqual(recovery.journal(root)['state'], 'operator-required')
                    if action == 'confirm':
                        self.assertEqual(recovery.journal(root)['controllers'], [{'uid':'saved'}])

    def test_connection_does_not_relax_image_proof_or_consumer_confirmation(self):
        for mode in ('foreign', 'changed', 'bad-count', 'pending', 'corrupt', 'empty', 'unexpected-repair', 'failed'):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                with patch.object(recovery, 'local_command', side_effect=self.connection(root, [mode])):
                    with self.assertRaises(recovery.RecoveryError):
                        recovery.confirmed(root)
                self.assertEqual((root/'effects').read_text(), 'confirm')
                self.assertEqual(recovery.journal(root)['state'], 'operator-required')

    def test_findings_outside_inventory_cannot_initiate_a_repair(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch.object(recovery, 'local_command', side_effect=self.connection(root, ['mismatch'])), \
                 patch.object(recovery, 'recover_images') as repair:
                with self.assertRaisesRegex(recovery.VerificationBlocked, 'outside verified inventory'):
                    recovery.startup(root, None)
            repair.assert_not_called()
            self.assertNotIn('automatic_recheck', recovery.journal(root))

    def test_changed_installation_at_reconnect_cannot_run_or_repair(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch.object(recovery, 'local_command', side_effect=self.connection(root, ['offline'])) as launch, \
                 patch.object(recovery, 'check_installation', side_effect=[None, recovery.VerificationBlocked('changed')]), \
                 patch.object(recovery.time, 'sleep'):
                with self.assertRaisesRegex(recovery.VerificationBlocked, 'changed'):
                    recovery.helper('check')
            self.assertEqual(launch.call_count, 1)
            self.assertFalse((root/'effects').exists())

    def test_a_reconnected_check_still_reports_corruption(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch.object(recovery, 'local_command', side_effect=self.connection(root, ['offline','corrupt'])), \
                 patch.object(recovery.time, 'sleep'), patch.object(recovery, 'recover_images', return_value='repaired') as repair:
                self.assertEqual(recovery.startup(root, None), 'repaired')
                repair.assert_called_once()
                self.assertEqual(repair.call_args.args[2]['corrupt'], [{'reference':'verified'}])

    def test_timeout_before_permission_never_runs_the_stalled_check(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch.object(recovery, 'local_command', side_effect=self.connection(root, ['stalled', 'ready'])), \
                 patch.object(recovery, 'CONNECT_SECONDS', 1), patch.object(recovery.time, 'sleep'):
                recovery.startup(root, None)
            self.assertEqual((root/'starts').read_text(), 'checkcheck')
            self.assertEqual((root/'effects').read_text(), 'check')

    def test_corrupt_or_unknown_helper_result_cannot_be_confirmed_healthy(self):
        for state, reason in [('corrupt', 'still detects corruption'),
                              ('unknown', 'operation outcome unknown')]:
            with self.subTest(state=state), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                with patch.object(recovery, 'local_command', side_effect=self.connection(root, [state])), \
                     self.assertRaisesRegex(recovery.VerificationBlocked, reason):
                    recovery.helper('confirm')
                self.assertEqual((root/'effects').read_text(), 'confirm')

    def test_root_invocation_matches_canonical_platform_host_not_an_assumed_distro(self):
        expected = recovery.yaml.safe_load((recovery.PRODUCT.parents[1] / 'ansible/group_vars/all/main.yml').read_text())['platform_windows_wsl_distro']
        self.assertEqual(recovery.installation_command(['/usr/bin/id', '-u'])[1:3], ['-d', expected])
        with tempfile.TemporaryDirectory() as directory:
            policy = Path(directory) / 'policy.json'; policy.write_text('{"distribution":"unadmitted-other-distro"}')
            with patch.object(recovery, 'POLICY', policy), self.assertRaisesRegex(recovery.RecoveryError, 'distribution differs'):
                recovery.installation_command(['/usr/bin/id', '-u'])

    def test_real_owner_lock_excludes_repair_and_new_workers(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with recovery.owner_guard(root, exclusive=False):
                with self.assertRaisesRegex(recovery.RecoveryDeferred, 'mutually exclusive'):
                    with recovery.owner_guard(root, exclusive=True): self.fail('must not quiesce busy owner')
            with recovery.owner_guard(root, exclusive=True):
                with self.assertRaisesRegex(recovery.RecoveryDeferred, 'mutually exclusive'):
                    with recovery.owner_guard(root, exclusive=False): self.fail('must not start a new worker during repair')

    def test_healthy_tick_does_not_hash_or_restart(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(recovery, 'runtime_fault', return_value=False), patch.object(recovery, 'helper') as helper:
            calls = []
            def run(args, **kwargs):
                calls.append(args); return subprocess.CompletedProcess(args, 0, '')
            self.assertFalse(recovery.maintenance(Path(directory), run, 'supervisor.service'))
            helper.assert_not_called()
            self.assertEqual(len(calls), 1)

    def test_active_helm_or_owner_work_defers_without_quiescence(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            def pending(args, **kwargs): return subprocess.CompletedProcess(args, 0, '[{"status":"pending-rollback"}]')
            with self.assertRaisesRegex(recovery.RecoveryDeferred, 'Helm operation/rollback'):
                recovery.assert_idle(root, pending)
            (root / 'provider/operations').mkdir(parents=True)
            (root / 'provider/operations/current.json').write_text('{"state":"running"}')
            def idle(args, **kwargs): return subprocess.CompletedProcess(args, 0, '[]')
            with self.assertRaisesRegex(recovery.RecoveryDeferred, 'owner operation is still active'):
                recovery.assert_idle(root, idle)

    def test_foreign_shared_image_user_blocks_before_any_scale(self):
        pod = {'metadata': {'namespace': 'outside-admission', 'name': 'busy'}, 'status': {'containerStatuses': [{'imageID': 'repo@sha256:exact'}]}}
        report = {'corrupt': [{'reference': 'repo@sha256:exact'}]}
        def run(args, **kwargs):
            self.assertEqual(args[1:4], ['kubectl', 'get', 'pods'])
            return subprocess.CompletedProcess(args, 0, json.dumps({'items': [pod]}))
        with self.assertRaisesRegex(recovery.RecoveryError, 'unmanaged'):
            recovery.affected_controllers(report, run)

    def test_failed_or_uncertain_recovery_does_not_replay(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); recovery.save(root, {'state': 'repairing'})
            with patch.object(recovery, 'assert_idle'), patch.object(recovery, 'affected_controllers') as consumers:
                with self.assertRaisesRegex(recovery.RecoveryError, 'not replayed'):
                    recovery.recover_images(root, None, {})
            consumers.assert_not_called()

    def test_distinct_image_preserves_original_consumer_and_prior_evidence(self):
        old = 'repo@sha256:' + 'a'*64; new = 'repo@sha256:' + 'b'*64
        controller = {'namespace':'devint-proof','resource':'deployment/store','uid':'same-owner','replicas':1}
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            recovery.save(root, {'state':'restored-awaiting-readiness','corrupt':[{'reference':old}],
                'controllers':[controller], 'completed_pods':[['devint-proof','already-retired','original-uid']],
                'repaired':[old], 'started_at':100})
            calls=[]
            def run(args, **kwargs):
                calls.append(args)
                return subprocess.CompletedProcess(args,0,json.dumps({'metadata':{'uid':'same-owner'},'spec':{'replicas':0},'status':{'replicas':0}}))
            with patch.object(recovery,'assert_idle'), \
                 patch.object(recovery,'affected_controllers',return_value=([{**controller,'replicas':0}],[])), \
                 patch.object(recovery,'helper',return_value={'repaired':[new]}):
                recovery.recover_images(root,run,{'corrupt':[{'reference':new}]})
            value=recovery.journal(root)
            self.assertEqual(value['controllers'],[controller])
            self.assertEqual(value['started_at'],100)
            self.assertEqual({item['reference'] for item in value['corrupt']},{old,new})
            self.assertEqual(value['repaired'],[old,new])
            self.assertFalse(any('delete' in call for call in calls))
            with patch.object(recovery, 'assert_idle'), patch.object(recovery, 'helper') as helper:
                with self.assertRaisesRegex(recovery.RecoveryError, 'not replayed'):
                    recovery.recover_images(root, run, {'corrupt': [{'reference': new}]})
            helper.assert_not_called()

    def test_interrupted_archive_resume_requires_root_proof_for_same_attempt(self):
        reference='repo@sha256:'+'a'*64
        for resume in (False,True):
            with self.subTest(resume=resume),tempfile.TemporaryDirectory() as directory:
                root=Path(directory);recovery.save(root,{'state':'repairing','corrupt':[{'reference':reference}],
                    'controllers':[],'completed_pods':[]})
                report={'corrupt':[{'reference':reference,'resume_from_archive':resume}]}
                with patch.object(recovery,'assert_idle'),patch.object(recovery,'affected_controllers',return_value=([],[])), \
                     patch.object(recovery,'helper',return_value={'repaired':[reference]}) as helper:
                    if resume:
                        recovery.recover_images(root,None,report)
                        self.assertEqual(recovery.journal(root)['state'],'restored-awaiting-readiness')
                    else:
                        with self.assertRaisesRegex(recovery.RecoveryError, 'not replayed'):
                            recovery.recover_images(root,None,report)
                        helper.assert_not_called()

    def test_recovery_requests_retained_supervisor_and_never_launches_owner_helpers(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(recovery, 'runtime_fault', return_value=True), patch.object(recovery, 'assert_idle'), patch.object(recovery, 'helper', return_value={'status': 'corrupt'}), patch.object(recovery, 'recover_images'):
            calls = []
            def run(args, **kwargs):
                calls.append(args); return subprocess.CompletedProcess(args, 0, '')
            root = Path(directory)
            self.assertTrue(recovery.maintenance(root, run, 'retained.service'))
            self.assertIn(['systemctl', '--user', '--no-block', 'restart', 'retained.service'], calls)
            self.assertEqual(recovery.journal(root)['state'], 'resume-requested')
            self.assertFalse(recovery.maintenance(root, run, 'retained.service'))

    def test_unknown_runtime_failure_does_not_become_restart_loop(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(recovery, 'runtime_fault', return_value=True), patch.object(recovery, 'assert_idle'), patch.object(recovery, 'helper', return_value={'status': 'healthy'}) as helper:
            def run(args, **kwargs): return subprocess.CompletedProcess(args, 0, '')
            root = Path(directory)
            self.assertFalse(recovery.maintenance(root, run, 'retained.service'))
            self.assertFalse(recovery.maintenance(root, run, 'retained.service'))
            self.assertEqual(helper.call_count, 1)
            self.assertEqual(recovery.journal(root)['state'], 'unresolved-runtime-fault')

    def test_symlink_journal_denied_and_root_command_is_finite(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); (root / 'artifact-recovery.json').symlink_to(root / 'outside')
            with self.assertRaisesRegex(recovery.RecoveryError, 'unsafe recovery journal'):
                recovery.save(root, {'state': 'healthy'})
            self.assertTrue((root / 'artifact-recovery.json').is_symlink())
            self.assertFalse((root / 'outside').exists())
        # An invalid action must be stopped before any privileged command is built.
        with patch.object(recovery, 'local_command') as command, patch.object(recovery.subprocess, 'run') as run:
            with self.assertRaisesRegex(recovery.RecoveryError, 'unsupported integrity helper action'):
                recovery.helper('repair; rm -rf /')
            command.assert_not_called()
            run.assert_not_called()


if __name__ == '__main__':
    unittest.main()
