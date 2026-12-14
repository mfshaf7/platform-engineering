import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import dev_storage as host
import dev_storage_images as image


class Retention(unittest.TestCase):
    def setUp(self):
        self.rows = [dict(id='sha256:'+str(n)*64, pinned=False,
                          repoTags=['ghcr.io/mfshaf7/governed-ai-runtime:sha-'+str(n)*7],
                          repoDigests=['ghcr.io/mfshaf7/governed-ai-runtime@sha256:'+str(n+4)*64])
                     for n in range(1, 5)]
        self.ages = {r['id']: i for i, r in enumerate(self.rows)}

    def plan(self, refs='', pins=()):
        return image.candidates(self.rows, refs, pins, self.ages, 20*image.DAY)

    def test_live_stopped_rollback_tag_and_release_exclusions(self):
        one, two, three, four = self.rows
        self.assertEqual(set(self.plan()), {one['id'], two['id']})
        for ref in (one['id'], one['repoTags'][0], one['repoDigests'][0]):
            self.assertFalse(self.plan(ref, {two['repoDigests'][0].split('@')[1]}))
        self.ages[one['id']] = 19*image.DAY
        self.assertNotIn(one['id'], self.plan())
        two['pinned'] = True
        self.assertNotIn(two['id'], self.plan())

    def test_ambiguous_local_custom_and_unknown_images(self):
        a,b,c,d = self.rows
        a['repoDigests'] *= 2
        b['repoTags'].append('local/keep:stable')
        c['repoDigests'] = []
        d['repoDigests'][0] = d['repoDigests'][0].replace('mfshaf7','foreign')
        self.assertFalse(self.plan())

    def test_preserve_unknown_artifacts_links_recent_and_active(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            directories = [root/(str(n)*64) for n in range(5)]
            for d in directories:
                d.mkdir()
                (d/'platform-artifact.json').touch()
            (root/('b'*64)).symlink_to(directories[0])
            (root/('.corrupt-'+directories[2].name)).mkdir()
            (directories[3]/'platform-artifact.json').unlink()
            os.utime(directories[4]/'platform-artifact.json', (1,1))
            self.assertEqual(host.eligible(root, set(directories[:2]), host.time.time()),
                             [directories[4]])

    def test_scratch_requires_release_marker_and_refuses_source(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(host, 'mounted_or_busy', return_value=False):
            root = Path(tmp)
            (root/'.worktrees').mkdir()
            source = root/'scratch/job-source'
            source.mkdir(parents=True)
            (source/'.git').mkdir()
            other = root/'scratch/job-unknown'
            other.mkdir()
            old = root/'scratch/job-test'
            old.mkdir()
            for d in (source, old):
                (d/'released').write_text(d.name)
            with patch.object(host,'PROJECTS',root), patch.object(host,'STATE',root), \
                 patch.object(host.time,'time',return_value=host.time.time()+5*host.DAY):
                self.assertEqual(host.scratch(False), ['job-test'])
                self.assertTrue(old.exists())
                self.assertEqual(host.scratch(True), ['job-test'])
                self.assertEqual(host.scratch(True), [])
                self.assertTrue(source.exists() and other.exists())

    def test_pending_work_defers_before_effects(self):
        with patch.object(host,'guard',side_effect=RuntimeError('busy')), patch.object(host,'scratch') as effect:
            with self.assertRaisesRegex(RuntimeError, 'busy'):
                host.maintain('apply')
            effect.assert_not_called()


if __name__ == '__main__':
    unittest.main()
