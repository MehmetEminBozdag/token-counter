"""Permanent files (call ledger, conversation archive): never overwritten after a failed read; smart backups."""
import datetime
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

KOK = Path(__file__).resolve().parents[1]


def modul(ad, dosya):
    spec = importlib.util.spec_from_file_location(ad, KOK / 'scripts' / dosya)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


B = modul('backup_store', 'backup_store.py')
DAY = datetime.timedelta(days=1)
T0 = datetime.datetime(2026, 1, 1, 12)


class StoreTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d = Path(tmp.name)
        self.file = self.d / 'x.json'

    def store(self):
        return B.Store(str(self.file), str(self.d / 'backups'), lambda d: dict(d))

    def turning(self, s):
        return {n: s.missing(n) for n in s.names() if s.missing(n) is not None}

    def test_broken_file_is_set_aside_and_the_backup_takes_over(self):
        s = self.store()
        s.load()
        self.assertTrue(s.save({'a': 1, 'b': 2}))
        self.assertTrue(s.backup({'a': 1, 'b': 2}, T0))
        raw = self.file.read_bytes()
        self.file.write_bytes(raw[:-3])
        s = self.store()
        self.assertEqual(s.load(), {'a': 1, 'b': 2})
        self.assertTrue(s.restored)
        self.assertTrue(s.save({'a': 1, 'b': 2}))
        self.assertEqual(self.file.read_bytes(), raw)
        self.assertEqual([p.read_bytes() for p in self.d.glob('x.json.broken-*')], [raw[:-3]])
        self.file.unlink()                      # a deleted file comes back too
        self.assertEqual(self.store().load(), {'a': 1, 'b': 2})

    def test_broken_file_without_a_backup_is_still_kept(self):
        self.file.write_text('{"a": 1')
        s = self.store()
        self.assertEqual(s.load(), {})
        s.save({'c': 1})
        self.assertEqual([p.read_text() for p in self.d.glob('x.json.broken-*')], ['{"a": 1'])

    @unittest.skipIf(os.name == 'nt' or os.geteuid() == 0, 'needs file permissions')
    def test_unreadable_file_is_never_written(self):
        self.file.write_text('{"a":1}')
        self.file.chmod(0)
        s = self.store()
        s.load()
        self.assertFalse(s.save({'b': 1}))
        self.assertFalse(s.backup({'b': 1}, T0))
        self.file.chmod(0o600)
        self.assertEqual(self.file.read_text(), '{"a":1}')

    def test_unchanged_content_is_not_written_again(self):
        s = self.store()
        s.save({'a': 1})
        s = self.store()
        self.assertFalse(s.save(s.load()))
        self.assertEqual(self.file.stat().st_mode & 0o777, 0o600)

    def test_one_backup_a_day_and_none_without_change(self):
        s = self.store()
        self.assertTrue(s.backup({'a': 1}, T0))
        self.assertFalse(s.backup({'a': 2}, T0 + DAY / 2))
        self.assertFalse(s.backup({'a': 1}, T0 + DAY))
        self.assertTrue(s.backup({'a': 2}, T0 + DAY))
        self.assertTrue(s.backup({'a': 3}, T0 - DAY))     # clock set back
        self.assertFalse(s.backup({}, T0 + 9 * DAY))       # an empty state never becomes a backup

    def test_lost_records_make_a_turning_point_until_they_are_back(self):
        s = self.store()
        s.backup({'a': 100, 'b': 5}, T0)
        s.backup({'a': 101, 'c': 1}, T0 + DAY)             # b is gone
        first = B._stamp(T0) + '.json.gz'
        self.assertEqual(self.turning(s), {first: {'b': 5}})
        s.backup({'a': 3, 'c': 1}, T0 + 2 * DAY)           # a was emptied
        self.assertEqual(self.turning(s), {first: {'b': 5}, B._stamp(T0 + DAY) + '.json.gz': {'a': 101}})
        with patch.object(B, 'BUDGET', 0):                 # rotation never takes an unresolved one
            for i in range(3, 30):
                s.backup({'a': 3, 'c': 1, 'n': i}, T0 + i * DAY)
        self.assertEqual(len(self.turning(s)), 2)
        self.assertEqual(s.info()['turningPoints'][0]['missing'], 1)
        s.backup({'a': 102, 'b': 5, 'c': 1, 'n': 29}, T0 + 40 * DAY)
        self.assertEqual(self.turning(s), {})              # recovered: ordinary again, so it can go
        with patch.object(B, 'BUDGET', 0):
            s.backup({'a': 103, 'b': 5, 'c': 1, 'n': 29}, T0 + 41 * DAY)
        self.assertNotIn(first, s.names())

    def test_small_backups_stay_and_big_ones_are_thinned(self):
        s = self.store()
        for i in range(60):
            s.backup({'a': i + 1}, T0 + i * DAY)
        self.assertEqual(len(s.names()), 60)
        one = s._size(s.names()[0])
        with patch.object(B, 'BUDGET', one * 14):
            s.backup({'a': 99}, T0 + 60 * DAY)
        names = s.names()
        self.assertLessEqual(len(names), 14)
        self.assertEqual(names[-3:], [B._stamp(T0 + i * DAY) + '.json.gz' for i in (58, 59, 60)])
        self.assertLess(B._time(names[0]), T0 + 30 * DAY)  # something old remains


class LedgerTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d = Path(tmp.name)
        self.ev = patch.dict(os.environ, {'TOKEN_COUNTER_LEDGER': str(self.d / 'ledger.json'), 'CODEX_HOME': str(self.d / 'codex'),
                                          'TOKEN_COUNTER_CONFIG': str(self.d / 'none.json')})
        self.ev.start()
        self.addCleanup(self.ev.stop)
        self.t = modul('tc_backup_test', 'tokencounter.py')
        for ad in ('claude_sources', 'antigravity_sources', 'codex_sources'):
            p = patch.object(self.t.defter, ad, side_effect=list)
            p.start()
            self.addCleanup(p.stop)
        p = patch.object(self.t.cb_aktar, 'load', return_value=None)
        p.start()
        self.addCleanup(p.stop)

    def entry(self, sid, fmt=None):
        call = ['k-' + sid, '2026-01-02T10:00:00.000Z', 'gpt-5', 10, 5, 0, 0, 'standard', False]
        return {'sig': [1, 1], 'kind': 'codex', 'fmt': self.t.defter.LEDGER_FORMAT if fmt is None else fmt,
                'data': {'sid': sid, 'parent': '', 'cwd': '', 'fork': '', 'title': sid, 'calls': [call]}}

    def write(self, *sids, **extra):
        files = {'/gone/%s.jsonl' % s: self.entry(s) for s in sids}
        files.update(extra.get('files', {}))
        (self.d / 'ledger.json').write_text(json.dumps({'v': 'old', 'files': files}))

    def calls(self, **k):
        return sum(r[5] for r in self.t.kullanim(**k)['rows'])

    def test_truncated_ledger_keeps_its_history(self):
        self.write('a', 'b')
        self.assertEqual(self.calls(), 2)
        p = self.d / 'ledger.json'
        p.write_bytes(p.read_bytes()[:-5])
        self.assertEqual(self.calls(), 2)
        self.assertEqual(len(json.loads(p.read_text())['files']), 2)

    def test_full_recount_keeps_calls_of_deleted_logs(self):
        self.write('a', 'b')
        self.assertEqual(self.calls(kalici=False), 2)

    def test_another_data_format_is_set_aside_not_dropped(self):
        self.write('a', files={'/gone/old.jsonl': self.entry('old', fmt=99)})
        self.assertEqual(self.calls(), 1)
        self.assertEqual(self.calls(), 1)
        self.assertIn('/gone/old.jsonl', json.loads((self.d / 'ledger.json').read_text())['unread'])

    def test_restore_adds_only_what_is_missing(self):
        self.write('a', 'b')
        self.calls()
        name = self.t.defter_deposu().names()[-1]
        self.write('a')
        self.assertEqual(self.calls(), 1)
        self.assertEqual(self.t.yedekten_ekle('ledger', name), 1)
        self.assertEqual(self.calls(), 2)
        self.assertEqual(self.t.yedekten_ekle('ledger', name), 0)
        with self.assertRaises(ValueError):
            self.t.yedekten_ekle('ledger', '../../x')

    def test_a_log_deleted_while_sorting_is_not_an_error(self):
        os.makedirs(self.d / 'codex' / 'sessions')
        os.symlink('/nonexistent', self.d / 'codex' / 'sessions' / 'rollout-x.jsonl')
        self.assertIsNone(self.t.codex_limitleri())


if __name__ == '__main__':
    unittest.main()
