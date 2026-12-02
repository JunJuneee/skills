import copy
import datetime
import importlib.util
import json
import io
import contextlib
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
        self.assertNotIn('"resolver": CODE_ID', old)
        self.assertNotIn('switches=0, burn=None):', old)
        self.assertNotIn(', "burn": burn}', old)
        self.assertIn('"old-model"', old)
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
        stamped_source = old.replace('        "project": project,', '        "resolver": CODE_ID,\n        "project": project,')
        self.path.write_text(stamped_source)
        self.stamped_blob = self.git('hash-object', '-w', 'scripts/resolve.py').strip()
        self.path.write_text(source)
        self.git('add', '.')
        self.commit('v2', '2026-02-01T00:00:00+00:00')
        self.patch = patch.object(base.receipt, '__file__', str(self.scripts / 'receipt.py'))
        self.patch.start()
        self.addCleanup(self.patch.stop)
        base.receipt._RESOLVERS.clear()
        self.addCleanup(base.receipt._RESOLVERS.clear)
        table = [('2026-01-01T00:00:00+00:00', self.blob),
                 ('2026-02-01T00:00:00+00:00', base.resolve.CODE_ID)]
        self.table_patch = patch.object(base.receipt, 'LEGACY_RESOLVERS', table)
        self.table_patch.start()
        self.addCleanup(self.table_patch.stop)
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
        stamped['resolver'] = self.stamped_blob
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

    def test_historical_fallback_and_digest(self):
        r = copy.deepcopy(self.roster)
        self.assertIs(base.receipt.dispatch_policy({'policy': base.POLICY}, r, base.POLICY), base.POLICY)
        module = base.receipt.resolver_for(r)
        with patch.object(module, 'policy_digest', return_value='historical'):
            custom = copy.deepcopy(r)
            custom['policy_digest'] = 'historical'
            self.assertIs(base.receipt.dispatch_policy({'policy': base.POLICY}, custom, base.POLICY), base.POLICY)
        up = r['escalation']
        entry = {'role': 'implement', 'from': r['roles']['implement']['family'],
                 'to': up['family'], 'reason': 'escalation'}
        self.assertTrue(base.receipt.replay(r, [entry], base.POLICY)[2])
        target = module.resolve(base.POLICY, r['project'], r['lane'], r['night_roster'], self.now, ['codex'], 1)
        usage = {'role': 'implement', 'from': 'codex', 'to': target['roles']['implement']['family'], 'reason': 'usage'}
        self.assertEqual(base.receipt.replay(r, [usage], base.POLICY)[0], target)

    def test_failure_modes(self):
        r = copy.deepcopy(self.roster)
        for timestamp in ('2025-12-31T23:59:59+00:00', '2026-01-15T00:00:00'):
            r['inputs']['now'] = timestamp
            with self.assertRaisesRegex(base.receipt.Mismatch, r'대조 불가\(원장 버전 unknown\)'):
                base.receipt.resolver_for(r)
        r = copy.deepcopy(self.roster)
        with patch.object(base.receipt.subprocess, 'check_output', side_effect=FileNotFoundError):
            with self.assertRaisesRegex(base.receipt.Mismatch, '대조 불가'):
                base.receipt.resolver_for(r)
        mod = base.receipt.resolver_for(r)
        with patch.object(mod, 'resolve', side_effect=SystemExit):
            with self.assertRaisesRegex(base.receipt.Mismatch, 'SystemExit'):
                base.receipt.replay(r, [], base.POLICY)
        with patch.object(mod, 'policy_digest', side_effect=ValueError):
            with self.assertRaisesRegex(base.receipt.Mismatch, 'ValueError'):
                base.receipt.dispatch_policy({}, r, base.POLICY)
        stamped = copy.deepcopy(r)
        stamped['resolver'] = self.stamped_blob
        stamped['roles']['reviewer']['model'] = 'tampered'
        with self.assertRaisesRegex(base.receipt.Mismatch, '재현 실패'):
            base.receipt.replay(stamped, [], base.POLICY)

    def test_exec_failure_and_missing_resolve(self):
        for source in (b'raise SystemExit(3)', b'resolve = None'):
            path = self.scripts / 'bad.py'
            path.write_bytes(source)
            blob = self.git('hash-object', '-w', 'scripts/bad.py').strip()
            with self.assertRaisesRegex(base.receipt.Mismatch, '대조 불가'):
                base.receipt.resolver_for({'resolver': blob})

    def test_validate_cli_unverifiable(self):
        r = copy.deepcopy(self.roster)
        r['resolver'] = 'f' * 40
        manifest = self.root / 'manifest.json'
        receipt = self.root / 'receipt.json'
        manifest.write_text(json.dumps({'roster': r, 'policy': base.POLICY}))
        receipt.write_text(json.dumps(base.done(r)))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = base.receipt.main(['validate', '--manifest', str(manifest), '--receipt', str(receipt)])
        self.assertEqual(code, 2)
        self.assertNotIn('error', json.loads(out.getvalue()))  # git ran, blob absent
        out = io.StringIO()
        with patch.object(base.receipt.subprocess, 'check_output', side_effect=FileNotFoundError), contextlib.redirect_stdout(out):
            code = base.receipt.main(['validate', '--manifest', str(manifest), '--receipt', str(receipt)])
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(out.getvalue())['error'], 'unverifiable')
        out = io.StringIO()
        with patch.object(base.receipt.subprocess, 'check_output', side_effect=subprocess.CalledProcessError(128, 'git')), contextlib.redirect_stdout(out):
            code = base.receipt.main(['validate', '--manifest', str(manifest), '--receipt', str(receipt)])
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(out.getvalue())['error'], 'unverifiable')


@unittest.skipUnless(shutil.which('git'), 'git unavailable')
class LegacyObjectHistoryTest(unittest.TestCase):
    def test_legacy_blobs_are_resolver_history(self):
        root = Path(base.ROOT) / 'scripts'
        for _, blob in base.receipt.LEGACY_RESOLVERS:
            with self.subTest(blob=blob):
                exists = subprocess.run(['git', '-C', str(root), 'cat-file', '-e', blob], capture_output=True)
                if exists.returncode:
                    self.skipTest('legacy blob not available locally: ' + blob)
                result = subprocess.check_output(['git', '-C', str(root), 'log', '--all', '--format=%H',
                                                  '--find-object=' + blob, '--', '*resolve.py'], text=True)
                self.assertTrue(result.strip(), 'blob not found in resolve.py history: ' + blob)
