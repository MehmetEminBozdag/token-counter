import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


SPEC = importlib.util.spec_from_file_location('codex_ozet_test', Path(__file__).parents[1] / 'scripts/sohbet-ozet.py')
ozet = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ozet)


class CodexFiyatTest(unittest.TestCase):
    def test_astra_63_prices_match_ledger_at_both_context_tiers(self):
        spec = importlib.util.spec_from_file_location('ledger', Path(__file__).parents[1] / 'scripts/usage_ledger.py')
        ledger = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(ledger)
        for cached, rates in [(270_000, (8, 40, 10, .4)), (270_001, (16, 60, 20, .8))]:
            counts = [1000, 100, 1000, cached]
            for speed, multiplier in [('standard', 1), ('fast', 2)]:
                expected = sum(n * rate for n, rate in zip(counts, rates)) * multiplier / 1e6
                self.assertAlmostEqual(ozet.istek_fiyat('gpt-6.3-astra', counts, hiz=speed)[0], expected)
                self.assertAlmostEqual(ledger.call_cost('gpt-6.3-astra', 'codex', *counts, speed=speed), expected)

    def test_claude_56_and_haiku_55_prices_match_ledger(self):
        spec = importlib.util.spec_from_file_location('ledger', Path(__file__).parents[1] / 'scripts/usage_ledger.py')
        ledger = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(ledger)
        # girdi, çıktı, 5 dk yazma, 1 sa yazma, okuma ($/MTok): resmî fiyat sayfası, 2026-12-24
        for model, cached, speed, rates in [
                ('claude-opus-5-6', 900_000, 'standard', (4, 20, 5, 8, .2)),       # 1M pencerede tek fiyat
                ('claude-opus-5-6', 1000, 'fast', (8, 40, 10, 16, .4)),
                ('claude-sonnet-5-6', 1000, 'standard', (2, 10, 2.5, 4, .1)),
                ('claude-opus-5', 1000, 'standard', (5, 25, 6.25, 10, .5)),
                ('claude-fable-5-1', 1000, 'standard', (10, 50, 12.5, 20, .25)),
                ('claude-haiku-5-5', 97_000, 'standard', (.1, .5, .125, .2, .01)),   # tam 100K: alt basamak
                ('claude-haiku-5-5', 97_001, 'standard', (.5, 2.5, .625, 1, .05))]:
            counts = [1000, 100, 2000, cached]                                       # yazmanın 500'ü 1 saatlik
            expected = sum(n * r for n, r in zip((1000, 100, 1500, 500, cached), rates)) / 1e6
            with self.subTest(model=model, cached=cached, speed=speed):
                self.assertAlmostEqual(ozet.istek_fiyat(model, counts, 500, speed)[0], expected, 12)
                self.assertAlmostEqual(ledger.call_cost(model, 'claude', *counts, speed=speed, cw1h=500), expected, 12)

    def test_cache_and_reasoning_are_not_counted_twice(self):
        # OpenAI input includes cached input; output already includes reasoning.
        with tempfile.TemporaryDirectory() as tmp:
            rows = [
                ('session_meta', {'id': 's', 'source': 'cli', 'cwd': '/tmp/test'}),
                ('event_msg', {'type': 'task_started', 'turn_id': 't'}),
                ('turn_context', {'model': 'gpt-6.1-sol', 'effort': 'high'}),
                ('response_item', {'type': 'message', 'role': 'user', 'content': [{'text': 'Merhaba'}]}),
                ('token_usage_record', {'turn_id': 't', 'response_id': 'r', 'usage': {
                    'input_tokens': 100000, 'cached_input_tokens': 80000,
                    'output_tokens': 1000, 'reasoning_output_tokens': 500}}),
                ('event_msg', {'type': 'task_complete', 'turn_id': 't'}),
            ]
            path = Path(tmp) / 's.jsonl'
            path.write_text(''.join(json.dumps({'type': typ, 'timestamp': '2026-11-02T10:00:%02dZ' % i,
                'payload': p}) + '\n' for i, (typ, p) in enumerate(rows)))
            s = ozet.codex_ozetle(str(path), set(), {})[1]
            self.assertAlmostEqual(s['apiTahminiUSD'], .058)
            self.assertAlmostEqual(s['gorevler'][0]['u'], .058)
            self.assertEqual(s['token']['toplam'], 101000)

    def test_long_context_threshold_is_per_request(self):
        self.assertAlmostEqual(ozet.codex_api_fiyat('gpt-6.1-sol', [272000, 1000, 0, 0]), .554)
        self.assertAlmostEqual(ozet.codex_api_fiyat('gpt-6.1-sol', [272001, 1000, 0, 0]), 1.103004)
        self.assertIsNone(ozet.codex_api_fiyat('unknown', [100, 10, 0, 0]))

    def test_archived_summary_is_a_range_not_a_single_long_request(self):
        s = {'arac': 'codex', 'modeller': ['gpt-6.1-sol'], 'token': {
            'girdi': 1000000, 'cikti': 100000, 'onbellekYazma': 0, 'onbellekOkuma': 2000000}}
        ozet.codex_arsiv_fiyat(s)
        self.assertAlmostEqual(s['apiTahminiUSD'], 3.2)
        self.assertAlmostEqual(s['apiTahminiUstUSD'], 5.9)
        self.assertTrue(s['apiOzetTahmini'])

    def test_nested_subagents_are_included_once(self):
        parent = {'sessionId': 'p', 'apiTahminiUSD': 1, 'apiFiyatsizIstek': 0}
        parsed = {'p': ('oturum', parent), 'c': ('alt', 'p', 20, 2., 0, 'c'),
                  'g': ('alt', 'c', 30, 3., 0, 'g')}
        with patch.object(ozet.glob, 'glob', side_effect=[['p', 'c', 'g'], []]), \
             patch.object(ozet, 'codex_ozetle', side_effect=lambda p, *_: parsed[p]), \
             patch.object(ozet, 'codex_basliklari', return_value={}):
            s = ozet.codex_hepsi(set())['p']
        self.assertEqual(s['apiTahminiUSD'], 6)
        self.assertEqual(s['altAjan'], {'adet': 2, 'toplam': 50})


if __name__ == '__main__':
    unittest.main()
