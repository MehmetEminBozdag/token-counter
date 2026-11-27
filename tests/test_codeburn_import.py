"""codeburn_import.py: only the shortfall against the ledger is imported, per mode (synthetic data)."""
import importlib.util
import os
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location('codeburn_import', os.path.join(HERE, '..', 'scripts', 'codeburn_import.py'))
C = importlib.util.module_from_spec(spec)
spec.loader.exec_module(C)


def day(date, provs):
    return {'date': date, 'providers': {p: {'models': {m: {'calls': c, 'cost': usd, 'inputTokens': 10 * c, 'outputTokens': c,
                                                             'cacheReadTokens': 0, 'cacheWriteTokens': 0}
                                                         for m, (c, usd) in models.items()}} for p, models in provs.items()}}


class ImportTest(unittest.TestCase):
    def test_display_names_normalise(self):
        self.assertEqual(C.norm_model('Opus 5.5'), 'claude-opus-5-5')
        self.assertEqual(C.norm_model('Opus 5'), 'claude-opus-5')
        self.assertEqual(C.norm_model('GPT-6.1 Sol'), 'gpt-6.1-sol')
        self.assertEqual(C.norm_model('claude-haiku-4-5-20251001'), 'claude-haiku-4-5')
        self.assertEqual(C.norm_model('Gemini 3.8 Flash'), 'gemini-3.8-flash')

    def test_shortfall_per_mode(self):
        cache = {'lastComputedDate': '2026-07-02', 'days': [
            day('2026-07-01', {'claude': {'Opus 5': (10, 5.0)}, 'codex': {'GPT-6.1 Sol': (4, 2.0)},
                               'antigravity': {'Gemini 3.8 Flash': (1, 0.1)}}),
            day('2026-07-02', {'claude': {'claude-opus-5': (3, 1.0)}}),
            day('2026-07-03', {'claude': {'Opus 5': (9, 9.0)}}),          # after lastComputedDate: ignored
        ]}
        ledger = [
            ['2026-07-01', 'claude', 'claude-opus-5', 'p', 's', 6, 60, 6, 0, 0, 3.0, 0, 0],
            ['2026-07-01', 'codex', 'gpt-6.1-sol', 'p', 'z', 4, 40, 4, 0, 0, 2.0, 0, 1],   # only in a .zst log
            ['2026-07-02', 'claude', 'claude-opus-5', 'p', 's', 5, 50, 5, 0, 0, 2.0, 0, 0],  # more than CodeBurn
        ]
        rows = C.shortfall_rows(cache, ledger)
        got = {(r[0], r[1], r[2], r[12]): (r[5], round(r[10], 6)) for r in rows}
        self.assertEqual(got[('2026-07-01', 'claude', 'claude-opus-5', 2)], (4, 2.0))
        self.assertEqual(got[('2026-07-01', 'claude', 'claude-opus-5', 3)], (4, 2.0))
        self.assertNotIn(('2026-07-01', 'codex', 'gpt-6.1-sol', 2), got)          # the .zst already covers it
        self.assertEqual(got[('2026-07-01', 'codex', 'gpt-6.1-sol', 3)], (4, 2.0))  # CodeBurn mode ignores .zst
        self.assertEqual(got[('2026-07-01', 'antigravity', 'gemini-3.8-flash', 2)], (1, 0.1))
        self.assertFalse(any(k[0] in ('2026-07-02', '2026-07-03') for k in got))  # never negative, never future

    def test_adjust_turns_old_antigravity_rows_into_shortfall(self):
        old = [['2026-07-01', 'other', 'antigravity:gemini-3.8-flash', 'CodeBurn', 'cb', 10, 100, 10, 0, 0, 1.0, 0, 2],
               ['2026-07-01', 'other', 'openclaw:x', 'CodeBurn', 'cb2', 2, 0, 0, 0, 0, 0.5, 0, 2]]
        live = [['2026-07-01', 'antigravity', 'gemini-3.8-flash-high', 'p', 's', 4, 40, 4, 0, 0, 0.4, 0, 0],
                ['2026-07-01', 'antigravity', 'gemini-3.8-flash-n', 'p', 's2', 6, 60, 6, 0, 0, 0.6, 0, 0]]
        self.assertEqual([r[1:3] for r in C.adjust(old, live)], [['other', 'openclaw:x']])   # fully covered now
        part = C.adjust(old, live[:1])
        self.assertEqual(part[0][1:3] + [part[0][5], part[0][10]], ['antigravity', 'gemini-3.8-flash', 6, 0.6])

    def test_run_writes_private_file(self):
        with tempfile.TemporaryDirectory() as d:
            cache = os.path.join(d, 'daily-cache.v9.json')
            with open(cache, 'w') as f:
                f.write('{"lastComputedDate":"2026-07-01","days":[]}')
            doc = C.run(os.path.join(d, 'data'), [], cache)
            p = os.path.join(d, 'data', C.IMPORT_FILE)
            self.assertEqual(oct(os.stat(p).st_mode & 0o777), '0o600')
            self.assertEqual(C.load(os.path.join(d, 'data'))['rows'], doc['rows'])


if __name__ == '__main__':
    unittest.main()
