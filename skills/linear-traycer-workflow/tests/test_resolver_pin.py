import copy
import datetime
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import test_receipt as base


@unittest.skipUnless(shutil.which('git'), 'git unavailable')
class ResolverPinTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.scripts = self.root / 'scripts'
        self.scripts.mkdir()
        self.path = self.scripts / 'resolve.py'
        source = Path(base.resolve.__file__).read_text()
        old = source.replace('        "resolver": CODE_ID,\n', '')
        old = old.replace('switches=0, burn=None):\n    exhausted', 'switches=0):\n    burn = None\n    exhausted')
        old = old.replace(', "burn": burn}', '}')
        old = old.replace('out["roles"]["reviewer"] = role(policy, pick[0], pick[1])', 'out["roles"]["reviewer"] = role(policy, pick[0], pick[1]); out["roles"]["reviewer"]["model"] = "old-model"')
        self.git('init', '-q')
        self.git('config', 'user.email', 'test@example.com')
        self.git('config', 'user.name', 'Test')
        self.path.write_text(old)
        self.git('add', '.')
        self.commit('v1', '2026-01-01T00:00:00+00:00')
        self.blob = self.git('hash-object', 'scripts/resolve.py').strip()
        spec = importlib.util.spec_from_file_location('old_resolver_test', self.path)
        self.old = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.old)
        self.path.write_text(source)
        self.git('add', '.')
        self.commit('v2', '2026-02-01T00:00:00+00:00')
        self.patch = patch.object(base.receipt, '__file__', str(self.scripts / 'receipt.py'))
        self.patch.start()
        self.addCleanup(self.patch.stop)
        base.receipt._RESOLVERS.clear()
        self.now = datetime.datetime.fromisoformat('2026-01-15T00:00:00+00:00')
        self.roster = self.old.resolve(base.POLICY, 'seoulseeing', 'M', 'off', self.now, (), 0)
        self.roster_no_burn = copy.deepcopy(self.roster)

    def git(self, *args, env=None):
        return subprocess.check_output(['git', '-C', str(self.root), *args], env=env, text=True, stderr=subprocess.PIPE)

    def commit(self, message, date):
        env = dict(os.environ, GIT_AUTHOR_DATE=date, GIT_COMMITTER_DATE=date)
        self.git('commit', '-qm', message, env=env)

    def test_blob_hash(self):
        self.assertEqual(base.resolve.git_blob_id(self.path.read_bytes()), self.git('hash-object', 'scripts/resolve.py').strip())

    def test_stamped_and_unstamped_replay(self):
        stamped = copy.deepcopy(self.roster_no_burn)
        stamped['resolver'] = self.blob
        # Load the actual receipt module as factory-eval does.
        spec = importlib.util.spec_from_file_location('receipt_direct_test', Path(base.ROOT) / 'scripts' / 'receipt.py')
        direct = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(direct)
        with patch.object(direct, '__file__', str(self.scripts / 'receipt.py')):
            expected, _, _ = direct.replay(stamped, [], base.POLICY)
        self.assertEqual(expected['roles']['reviewer']['model'], 'old-model')
        self.assertNotEqual(base.resolve.resolve(base.POLICY, 'seoulseeing', 'M', 'off', self.now)['roles']['reviewer']['model'], 'old-model')
        self.assertTrue(base.receipt.validate({'roster': stamped, 'policy': base.POLICY}, base.done(stamped), base.POLICY)[0])
        unstamped = copy.deepcopy(self.roster_no_burn)
        self.assertEqual(base.receipt.replay(unstamped, [], base.POLICY)[0], unstamped)
        unstamped["roles"]["reviewer"]["model"] = "changed"
        with self.assertRaises(base.receipt.Mismatch) as error:
            base.receipt.replay(unstamped, [], base.POLICY)
        self.assertEqual(base.receipt.skip_kind(str(error.exception)), 'unverifiable')
        later = copy.deepcopy(base.roster(now=datetime.datetime.fromisoformat('2026-03-01T00:00:00+00:00')))
        later.pop('resolver')
        self.assertIs(base.receipt.resolver_for(later), base.resolve)

    def test_fail_closed_and_blocked(self):
        bad = copy.deepcopy(self.roster_no_burn)
        bad['resolver'] = 'f' * 40
        with self.assertRaises(base.receipt.Mismatch) as error:
            base.receipt.replay(bad, [], base.POLICY)
        self.assertEqual(base.receipt.skip_kind(str(error.exception)), 'unverifiable')
        self.assertIsNone(base.receipt.blocked_escalation_skip({'roster': bad}, {'blocked_kind': 'review_limit', 'review': {'rounds': 2}, 'fallback': [{}]}, base.POLICY))
        self.assertIn('기록', base.receipt.blocked_escalation_skip({'roster': bad}, {'blocked_kind': 'review_limit'}, base.POLICY))
