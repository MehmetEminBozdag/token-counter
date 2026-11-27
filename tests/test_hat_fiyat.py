"""Sentetik CodeBurn uyumu; kişisel oturum dosyası okunmaz."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location('hat_fiyat_ozet', Path(__file__).parents[1] / 'scripts/sohbet-ozet.py')
ozet = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ozet)


class HatFiyatTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        ozet._onbellek.clear()
        ozet._cdx_onbellek.clear()

    def claude(self, model='claude-opus-4-6', usage=None, extra=None):
        return {'type': 'assistant', 'requestId': 'r', 'timestamp': '2025-01-01T10:00:01Z',
                'message': {'model': model, 'usage': usage or {'input_tokens': 100000, 'output_tokens': 1000}, **(extra or {})}}

    def save(self, rows):
        p = Path(self.tmp.name) / 's.jsonl'
        p.write_text(''.join(json.dumps(x) + '\n' for x in rows))
        return p

    def summary(self, rows):
        return ozet.ozetle(str(self.save([{'type': 'user', 'timestamp': '2025-01-01T10:00:00Z',
                                        'message': {'content': 'Sentetik görev'}}] + rows)), set())

    def test_archive_migration_keeps_native_cost_and_missing_history_without_raw_logs(self):
        archive = Path(self.tmp.name) / 'archive.json'
        known = {'sessionId': 'known', 'arac': 'claude', 'kaynak': 'kayit',
                 'bitisAt': '2025-01-01T11:00:00Z', 'proje': 'test',
                 'modeller': ['claude-sonnet-4-6'], 'maliyetUSD': 7,
                 'apiHesapSurumu': 'codeburn-uyum-v1', 'apiTarifeIzi': 'eski',
                 'apiTahminiUSD': 999,
                 'token': {'girdi': 1000, 'cikti': 100, 'onbellekYazma': 0, 'onbellekOkuma': 0}}
        missing = {'sessionId': 'missing', 'arac': 'claude', 'kaynak': 'gecmis',
                   'bitisAt': '2024-01-01T11:00:00Z', 'proje': 'test', 'modeller': []}
        history = {'sessionId': 'backfill', 'arac': 'claude', 'kaynak': 'gecmis',
                   'bitisAt': '2025-02-01T11:00:00Z', 'proje': 'test', 'modeller': []}
        evidence = {'modeller': ['claude-sonnet-4-6'], 'modelKaynak': 'kayıt',
                    'token': {'girdi': 2000, 'cikti': 100}}
        archive.write_text(json.dumps({'known': known, 'missing': missing}))
        with patch.object(ozet, 'ARSIV', str(archive)), \
             patch.object(ozet, 'KOKLER', []), \
             patch.object(ozet, '_arsiv', {'izi': None, 'veri': None}), \
             patch.object(ozet, 'dev_projeleri', return_value=set()), \
             patch.object(ozet, 'codex_hepsi', return_value={}), \
             patch.object(ozet, 'gecmisten', return_value=({'backfill': history}, {'backfill'})), \
             patch.object(ozet, 'ek_kayitlar', return_value={'backfill': evidence}):
            first = ozet.hepsi()
            saved = archive.read_bytes()
            self.assertEqual(ozet.hepsi(), first)
            self.assertEqual(archive.read_bytes(), saved)
        rows = json.loads(saved)
        self.assertEqual(set(rows), {'known', 'missing', 'backfill'})
        self.assertEqual(rows['known']['maliyetUSD'], 7)
        self.assertAlmostEqual(rows['known']['apiTahminiUSD'], .0045)
        self.assertAlmostEqual(rows['backfill']['apiTahminiUSD'], .0075)
        self.assertEqual(rows['missing']['modeller'], [])
        self.assertEqual(rows['missing']['apiFiyatsizIstek'], 1)
        self.assertEqual(rows['missing']['apiKapsam'], 'ozet')

    def test_old_date_uses_current_equivalent_and_preserves_native_cost(self):
        s = self.summary([self.claude(), {'type': 'cost-state', 'totalCostUSD': 7}])
        self.assertEqual(s['apiTahminiUSD'], .525)
        self.assertEqual(s['maliyetUSD'], 7)
        self.assertEqual(s['apiKapsam'], 'tam')
        self.assertEqual(s['apiHesapSurumu'], 'codeburn-uyum-v1')

    def test_streaming_last_usage_one_request(self):
        s = self.summary([self.claude(usage={'input_tokens': 100000, 'output_tokens': 1}), self.claude()])
        self.assertEqual(s['apiTahminiUSD'], .525)
        self.assertEqual(s['istek'], 1)

    def test_one_hour_cache_fast_and_search(self):
        s = self.summary([self.claude(usage={'input_tokens': 1000, 'output_tokens': 100,
            'cache_creation_input_tokens': 3000, 'cache_read_input_tokens': 4000,
            'cache_creation': {'ephemeral_5m_input_tokens': 1000, 'ephemeral_1h_input_tokens': 2000},
            'speed': 'fast', 'server_tool_use': {'web_search_requests': 2}})])
        # (0.005 + .0025 + .00625 + .02 + .002 + .02) * 6
        self.assertAlmostEqual(s['apiTahminiUSD'], .3345)

    def test_subagents_dedupe_parent_and_each_other(self):
        p = self.save([{'type': 'user', 'timestamp': '2025-01-01T10:00:00Z',
                        'message': {'content': 'Sentetik görev'}}, self.claude()])
        sub = p.with_suffix('') / 'subagents'
        sub.mkdir(parents=True)
        child = self.claude(model='claude-sonnet-4-6', usage={'input_tokens': 100000, 'output_tokens': 0})
        child['requestId'] = 'child'
        for name in ('a', 'b'):
            (sub / (name + '.jsonl')).write_text(json.dumps(self.claude()) + '\n' + json.dumps(child) + '\n')
        s = ozet.ozetle(str(p), set())
        self.assertEqual(s['apiTahminiUSD'], .825)
        self.assertTrue(s['apiAltDahil'])
        self.assertEqual(s['altAjan']['toplam'], 100000)

    def test_unknown_model_partial_and_missing_usage_not_zero(self):
        unknown = self.claude(model='claude-opus-4-6-invented')
        unknown['requestId'] = 'unknown'
        s = self.summary([self.claude(), unknown])
        self.assertEqual(s['apiTahminiUSD'], .525)
        self.assertEqual(s['apiFiyatsizIstek'], 1)
        self.assertEqual(s['apiKapsam'], 'kismi')
        missing = self.claude()
        missing['message']['usage'] = {'output_tokens': 10}
        s = self.summary([missing])
        self.assertIsNone(s['apiTahminiUSD'])
        self.assertEqual(s['apiFiyatsizIstek'], 1)

    def test_claude_archive_summary_repriced_as_summary(self):
        s = {'arac': 'claude', 'modeller': ['claude-opus-4-6'], 'maliyetUSD': 9,
             'token': {'girdi': 100000, 'cikti': 1000}}
        ozet.codex_arsiv_fiyat(s)
        self.assertEqual(s['apiTahminiUSD'], .525)
        self.assertEqual(s['apiKapsam'], 'ozet')
        self.assertEqual(s['maliyetUSD'], 9)

    def test_codex_cumulative_reset_and_input_cache_delta(self):
        rows = [('session_meta', {'id': 's', 'source': 'cli'}),
                ('event_msg', {'type': 'task_started', 'turn_id': 't'}),
                ('turn_context', {'model': 'gpt-6.1-sol'}),
                ('response_item', {'type': 'message', 'role': 'user', 'content': [{'text': 'Sentetik'}]})]
        # Cache decreases but input increases: subtract inclusive components BEFORE normalizing.
        for u in ({'input_tokens': 100, 'cached_input_tokens': 80, 'output_tokens': 10, 'total_tokens': 110},
                  {'input_tokens': 150, 'cached_input_tokens': 90, 'output_tokens': 15, 'total_tokens': 165},
                  {'input_tokens': 20, 'cached_input_tokens': 5, 'output_tokens': 2, 'total_tokens': 22}):
            rows.append(('event_msg', {'type': 'token_count', 'info': {'total_token_usage': u}}))
        p = self.save([{'type': k, 'timestamp': '2025-01-01T10:00:%02dZ' % i, 'payload': v}
                       for i, (k, v) in enumerate(rows)])
        s = ozet.codex_ozetle(str(p), set(), {})[1]
        self.assertEqual(s['token']['toplam'], 187)
        self.assertEqual(s['apiKapsam'], 'kismi')  # cumulative deltas do not prove request boundaries

    def test_model_costs_are_actual_request_sums(self):
        second = self.claude(model='claude-sonnet-4-6', usage={'input_tokens': 100000, 'output_tokens': 0})
        second['requestId'] = 's'
        s = self.summary([self.claude(), second])
        self.assertEqual(s['apiModelMaliyetleri']['claude-opus-4-6']['usd'], .525)
        self.assertEqual(s['apiModelMaliyetleri']['claude-sonnet-4-6']['usd'], .3)
        self.assertEqual(sum(x['istek'] for x in s['apiModelMaliyetleri'].values()), 2)

    def test_fast_current_rate_and_negative_usage(self):
        s = self.summary([self.claude(model='claude-opus-5-5', usage={
            'input_tokens': 1000000, 'output_tokens': 0, 'speed': 'fast'})])
        self.assertEqual(s['apiTahminiUSD'], 8)
        s = self.summary([self.claude(usage={'input_tokens': -1, 'output_tokens': 0})])
        self.assertIsNone(s['apiTahminiUSD'])

    def test_fallback_is_exact_and_null_cache_is_unknown(self):
        self.assertEqual(ozet.codex_api_fiyat('gpt-5.4', [1000000, 0, 0, 0]), 5)
        self.assertIsNone(ozet.codex_api_fiyat('gpt-5.4-invented', [100, 0, 0, 0]))
        self.assertIsNone(ozet.codex_api_fiyat('gpt-5.4', [0, 0, 1, 0]))

    def test_multi_model_summary_does_not_attribute_cost_to_either_model(self):
        s = {'arac': 'claude', 'modeller': ['claude-opus-4-6', 'claude-sonnet-4-6'],
             'token': {'girdi': 100000, 'cikti': 1000}}
        ozet.codex_arsiv_fiyat(s)
        self.assertEqual(s['apiModelMaliyetleri'], {})
        self.assertEqual(s['apiKapsam'], 'ozet')

    def test_summary_lower_bound_is_not_doubled_for_total_context(self):
        s = {'arac': 'codex', 'modeller': ['gpt-6.1-sol'], 'token': {
            'girdi': 1000000, 'cikti': 100000, 'onbellekYazma': 0, 'onbellekOkuma': 2000000}}
        ozet.codex_arsiv_fiyat(s)
        self.assertEqual(s['apiTahminiUSD'], 3.2)
        self.assertEqual(s['apiTahminiUstUSD'], 5.9)

    def test_codex_mixed_formats_in_same_turn_do_not_drop_old_only_requests(self):
        rows = [('session_meta', {'id': 's', 'source': 'cli'}),
                ('event_msg', {'type': 'task_started', 'turn_id': 't'}),
                ('turn_context', {'model': 'gpt-6.1-sol'}),
                ('response_item', {'type': 'message', 'role': 'user', 'content': [{'text': 'Sentetik'}]}),
                ('token_usage_record', {'turn_id': 't', 'response_id': 'r', 'usage': {'input_tokens': 100, 'output_tokens': 10}}),
                ('event_msg', {'type': 'token_count', 'info': {'total_token_usage': {'input_tokens': 100, 'output_tokens': 10, 'total_tokens': 110},
                    'last_token_usage': {'input_tokens': 100, 'output_tokens': 10}}}),
                ('event_msg', {'type': 'token_count', 'info': {'total_token_usage': {'input_tokens': 150, 'output_tokens': 15, 'total_tokens': 165},
                    'last_token_usage': {'input_tokens': 50, 'output_tokens': 5}}})]
        p = self.save([{'type': k, 'timestamp': '2025-01-01T10:00:%02dZ' % i, 'payload': v}
                       for i, (k, v) in enumerate(rows)])
        s = ozet.codex_ozetle(str(p), set(), {})[1]
        self.assertEqual(s['token']['toplam'], 165)
        self.assertEqual(s['apiModelMaliyetleri']['gpt-6.1-sol']['istek'], 2)

    def test_cumulative_only_long_total_has_short_long_cost_bounds(self):
        rows = [('session_meta', {'id': 's', 'source': 'cli'}),
                ('event_msg', {'type': 'task_started', 'turn_id': 't'}),
                ('turn_context', {'model': 'gpt-6.1-sol'}),
                ('response_item', {'type': 'message', 'role': 'user', 'content': [{'text': 'Sentetik'}]}),
                ('event_msg', {'type': 'token_count', 'info': {'total_token_usage': {
                    'input_tokens': 1000000, 'output_tokens': 100000, 'total_tokens': 1100000}}})]
        p = self.save([{'type': k, 'timestamp': '2025-01-01T10:00:%02dZ' % i, 'payload': v}
                       for i, (k, v) in enumerate(rows)])
        s = ozet.codex_ozetle(str(p), set(), {})[1]
        self.assertEqual(s['apiTahminiUSD'], 3)
        self.assertEqual(s['apiTahminiUstUSD'], 5.5)
        self.assertEqual(s['apiKapsam'], 'kismi')

    def test_codex_refresh_does_not_accumulate_cached_child_costs(self):
        root = Path(self.tmp.name)
        sessions = root / 'sessions'
        sessions.mkdir()
        def write(sid, source):
            rows = [('session_meta', {'id': sid, 'source': source}),
                    ('event_msg', {'type': 'task_started', 'turn_id': 't'}),
                    ('turn_context', {'model': 'gpt-6.1-sol'}),
                    ('response_item', {'type': 'message', 'role': 'user', 'content': [{'text': 'Sentetik'}]}),
                    ('token_usage_record', {'turn_id': 't', 'response_id': sid, 'usage': {'input_tokens': 100, 'output_tokens': 10}})]
            (sessions / (sid + '.jsonl')).write_text(''.join(json.dumps({
                'type': typ, 'timestamp': '2025-01-01T10:00:%02dZ' % i, 'payload': payload}) + '\n'
                for i, (typ, payload) in enumerate(rows)))
        write('p', 'cli')
        write('c', {'subagent': {'thread_spawn': {'parent_thread_id': 'p'}}})
        with patch.object(ozet, 'CODEX', str(root)), patch.object(ozet, 'codex_basliklari', return_value={}):
            snapshots = [ozet.codex_hepsi(set())['p'] for _ in range(3)]
        self.assertEqual([s['apiTahminiUSD'] for s in snapshots], [.0006] * 3)
        self.assertEqual([s['apiModelMaliyetleri']['gpt-6.1-sol']['istek'] for s in snapshots], [2] * 3)
        self.assertEqual([s['altAjan']['adet'] for s in snapshots], [1] * 3)
        self.assertIsNot(snapshots[0], snapshots[1])
        cached_parent = ozet.codex_ozetle(str(sessions / 'p.jsonl'), set(), {})[1]
        self.assertEqual(cached_parent['apiTahminiUSD'], .0003)
        self.assertEqual(cached_parent['apiModelMaliyetleri']['gpt-6.1-sol']['istek'], 1)

    def test_claude_cache_tracks_child_change_addition_and_removal(self):
        parent = self.claude(usage={'input_tokens': 100, 'output_tokens': 20})
        p = self.save([{'type': 'user', 'timestamp': '2025-01-01T10:00:00Z',
                        'message': {'content': 'Sentetik görev'}}, parent])
        sub = p.with_suffix('') / 'subagents'
        sub.mkdir(parents=True)
        def write(name, request, tokens):
            child = self.claude(usage={'input_tokens': tokens, 'output_tokens': 0})
            child['requestId'] = request
            (sub / name).write_text(json.dumps(child) + '\n')
        write('a.jsonl', 'child-a', 100)
        first = ozet.ozetle(str(p), set())
        self.assertEqual(first['apiTahminiUSD'], .0015)
        write('a.jsonl', 'child-a', 200)  # same byte count, newer mtime
        self.assertEqual(ozet.ozetle(str(p), set())['apiTahminiUSD'], .002)
        write('a.jsonl', 'child-a', 100000)
        self.assertEqual(ozet.ozetle(str(p), set())['apiTahminiUSD'], .501)
        write('b.jsonl', 'child-b', 100)
        self.assertEqual(ozet.ozetle(str(p), set())['apiTahminiUSD'], .5015)
        (sub / 'a.jsonl').unlink()
        self.assertEqual(ozet.ozetle(str(p), set())['apiTahminiUSD'], .0015)
        (sub / 'b.jsonl').unlink()
        self.assertEqual(ozet.ozetle(str(p), set())['apiTahminiUSD'], .001)
        self.assertEqual(first['apiTahminiUSD'], .0015)

    def test_gpt41_fallback_has_no_unverified_long_context_multiplier(self):
        # Pinned CodeBurn calculateCost oracle: 300000 * 2e-6 + 1000 * 8e-6.
        self.assertAlmostEqual(ozet.codex_api_fiyat('gpt-4.1', [300000, 1000, 0, 0]), .608)
        s = {'arac': 'codex', 'modeller': ['gpt-4.1'], 'token': {'girdi': 300000, 'cikti': 1000}}
        ozet.codex_arsiv_fiyat(s)
        self.assertEqual(s['apiTahminiUSD'], .608)
        self.assertEqual(s['apiTahminiUstUSD'], .608)

    def test_four_element_fallback_fast_is_unknown_not_an_index_error(self):
        s = self.summary([self.claude(model='claude-mythos-5', usage={
            'input_tokens': 1000, 'output_tokens': 100, 'speed': 'fast'})])
        self.assertIsNone(s['apiTahminiUSD'])
        self.assertEqual(s['apiFiyatsizIstek'], 1)
        self.assertEqual(s['apiKapsam'], 'kismi')
        standard = self.summary([self.claude(model='claude-mythos-5', usage={
            'input_tokens': 1000, 'output_tokens': 100})])
        self.assertEqual(standard['apiTahminiUSD'], .015)


if __name__ == '__main__':
    unittest.main()
