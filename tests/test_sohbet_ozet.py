import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


SPEC = importlib.util.spec_from_file_location('ozet', Path(__file__).parents[1] / 'scripts/sohbet-ozet.py')
ozet = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ozet)


class OzetTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        ozet._onbellek.clear()
        ozet._cdx_onbellek.clear()

    def dosya(self, rows):
        p = Path(self.tmp.name) / 'session.jsonl'
        p.write_text(''.join(json.dumps(x) + '\n' for x in rows))
        return str(p)

    def test_codex_compressed_log_streams_lines(self):
        try:
            from compression import zstd
        except ImportError:
            self.skipTest('Python 3.14 gerekli')
        path = Path(self.tmp.name) / 'log.jsonl.zst'
        path.write_bytes(zstd.compress('bir\niki\nüç'.encode()))
        self.assertEqual(list(ozet.codex_satirlari(str(path))), ['bir\n', 'iki\n', 'üç'])

    def test_history_estimates_full_prompt_without_inventing_output(self):
        text = 'Türkçe uzun bir istem. ' * 100
        p = self.dosya([{'sessionId': 's', 'timestamp': 1780000000000,
                         'display': text, 'project': '/tmp/proje'}] * 2)
        with patch.object(ozet, 'GECMIS', p):
            rows, _ = ozet.gecmisten(set(), set())
        s = rows['s']
        self.assertEqual(s['mesaj'], 1)
        self.assertEqual(s['tokenTahmini']['girdi'], ozet.token_tahmin(text))
        self.assertIsNone(s['tokenTahmini']['cikti'])
        self.assertIsNone(s['token'])
        self.assertEqual(s['modeller'], [])

    def test_history_model_command_is_evidence_not_a_task(self):
        p = self.dosya([
            {'sessionId': 's', 'timestamp': 1780000000000, 'display': '/model claude-opus-4-6'},
            {'sessionId': 's', 'timestamp': 1780000001000, 'display': 'Merhaba'},
        ])
        with patch.object(ozet, 'GECMIS', p):
            rows, _ = ozet.gecmisten(set(), set())
        self.assertEqual(rows['s']['modeller'], ['claude-opus-4-6'])
        self.assertEqual(rows['s']['mesaj'], 1)

    def test_claude_per_turn_effort_wins(self):
        p = self.dosya([
            {'type': 'user', 'timestamp': '2026-10-29T10:00:00Z', 'message': {'content': 'Merhaba'}},
            {'type': 'assistant', 'uuid': 'a', 'requestId': 'r', 'timestamp': '2026-10-29T10:00:01Z',
             'effort': 'high', 'perTurnEffort': 'medium', 'message': {'model': 'claude-opus-5-5',
             'usage': {'input_tokens': 100, 'output_tokens': 20}, 'content': []}},
        ])
        s = ozet.ozetle(p, set())
        self.assertEqual(s['effortler'], ['medium'])
        self.assertEqual(s['gorevler'][0]['effort'], 'medium')
        self.assertEqual(s['token']['toplam'], 120)

    def test_claude_limit_excludes_queued_events_and_failed_resumes(self):
        def event(at, kind, text='', **fields):
            return dict(type=kind, timestamp='2026-12-14T' + at + 'Z', message={'content': text}, **fields)

        rows = [
            event('10:00:00', 'user', 'araştır'),
            event('10:01:00', 'assistant', requestId='a'),
            event('10:02:00', 'assistant', isApiErrorMessage=True, error='rate_limit'),
            event('10:12:00', 'user', '<task-notification>hazır</task-notification>', promptSource='system'),
            event('10:13:00', 'api-request'),
            event('10:14:00', 'user', 'devam et'),
            event('10:14:01', 'assistant', isApiErrorMessage=True, error='authentication_failed'),
            event('11:59:57', 'queue-operation'),
            event('12:00:00', 'user', 'tekrar dene'),
            event('12:00:10', 'assistant', requestId='b'),
        ]
        s = ozet.ozetle(self.dosya(rows), set())
        self.assertEqual([g['a'] for g in s['gorevler']], [120, 0, 10])
        self.assertEqual((s['aktifMs'], s['takvimMs']), (130000, 7210000))

    def test_claude_without_prompts_excludes_short_and_pending_limits(self):
        def event(minute, **fields):
            return dict(type='assistant', timestamp=f'2026-12-14T10:{minute:02d}:00Z', **fields)

        hit = {'isApiErrorMessage': True, 'error': 'rate_limit'}
        s = ozet.ozetle(self.dosya([
            event(0, requestId='a'), event(1, **hit), event(3, requestId='b'), event(4, **hit),
            {'type': 'queue-operation', 'timestamp': '2026-12-14T10:06:00Z'},
        ]), set())
        self.assertEqual((s['aktifMs'], s['takvimMs']), (120000, 360000))

    def test_claude_agent_has_independent_limit_intervals(self):
        def event(at, kind, **fields):
            return dict(type=kind, timestamp='2026-12-14T' + at + 'Z', **fields)

        p = self.dosya([
            event('10:00:00', 'user', message={'content': 'araştır'}),
            event('10:01:00', 'assistant', requestId='a'),
            event('10:02:00', 'assistant', isApiErrorMessage=True, error='rate_limit'),
            event('10:11:00', 'queue-operation'),
        ])
        agent = Path(p).with_suffix('') / 'subagents' / 'agent-1.jsonl'
        agent.parent.mkdir(parents=True)
        agent.write_text(''.join(json.dumps(row) + '\n' for row in [
            event('10:01:00', 'user', message={'content': 'bak'}),
            event('10:04:00', 'assistant', isApiErrorMessage=True, error='rate_limit'),
            event('12:00:00', 'user', isMeta=True, message={'content': 'devam et'}),
            event('12:00:15', 'assistant', requestId='b'),
        ]))
        s = ozet.ozetle(p, set())
        g = s['gorevler'][0]
        self.assertEqual((g['ao'], g['aj'][0]['a'], g['a']), (120, 195, 255))
        self.assertEqual(g['ar'], [[g['b'], g['b'] + 240], [g['b'] + 7200, g['b'] + 7215]])

    def test_codex_limit_gap_between_turns_is_wall_time_only(self):
        rows = [{'type': 'session_meta', 'payload': {'id': 's', 'source': 'cli'}}]
        for turn, hour in [('one', '00'), ('two', '11')]:
            ts = '2026-12-14T' + hour + ':00:'
            error = {'codex_error_info': 'usage_limit_exceeded'} if turn == 'one' else None
            rows.extend([
                {'timestamp': ts + '00Z', 'type': 'event_msg', 'payload': {'type': 'task_started', 'turn_id': turn}},
                {'timestamp': ts + '01Z', 'type': 'response_item',
                 'payload': {'type': 'message', 'role': 'user', 'content': [{'text': 'devam et'}]}},
                {'timestamp': ts + '05Z', 'type': 'token_usage_record',
                 'payload': {'response_id': turn, 'usage': {'input_tokens': 100, 'output_tokens': 10}}},
                {'timestamp': ts + '10Z', 'type': 'event_msg',
                 'payload': {'type': 'task_complete', 'turn_id': turn, 'error': error}},
            ])
        s = ozet.codex_ozetle(self.dosya(rows), set(), {})[1]
        self.assertEqual((s['aktifMs'], s['takvimMs']), (20000, 39610000))

    def test_codex_automatic_resume_waits_for_first_model_activity(self):
        def event(time, kind, **fields):
            return {'timestamp': '2026-12-14T' + time + 'Z', 'type': kind, 'payload': fields}
        rows = [
            event('14:11:52', 'session_meta', id='s', source='cli'),
            event('14:11:52', 'event_msg', type='task_started', turn_id='r'),
            event('14:11:53', 'response_item', type='message', role='user', content=[{'text': ozet.CODEX_DEVAM_MESAJLARI[0]}]),
            event('14:11:53', 'event_msg', type='item_completed', item={'type': 'UserMessage'}),
            event('15:05:00', 'event_msg', type='item_completed', item={'type': 'Reasoning'}),
            event('15:05:04', 'token_usage_record', response_id='r', usage={'input_tokens': 100, 'output_tokens': 10}),
            event('15:06:00', 'event_msg', type='task_complete', turn_id='r'),
        ]
        s = ozet.codex_ozetle(self.dosya(rows), set(), {})[1]
        self.assertEqual((s['aktifMs'], s['takvimMs'], s['token']['toplam']), (60000, 3248000, 110))
        rows[2] = event('14:11:53', 'event_msg', type='user_message', message=ozet.CODEX_DEVAM_MESAJLARI[0])
        self.assertEqual(ozet.codex_ozetle(self.dosya(rows), set(), {})[1]['aktifMs'], 60000)

    def test_codex_cumulative_baseline_advances_after_measured_last(self):
        rows = [
            {'type': 'session_meta', 'payload': {'id': 's', 'source': 'cli', 'cwd': '/tmp/p'}},
            {'type': 'event_msg', 'payload': {'type': 'task_started', 'turn_id': 't'}},
            {'type': 'turn_context', 'payload': {'model': 'gpt-6.1-sol', 'effort': 'high'}},
            {'type': 'response_item', 'payload': {'type': 'message', 'role': 'user', 'content': [{'text': 'Merhaba'}]}},
            {'type': 'event_msg', 'payload': {'type': 'token_count', 'info': {
                'total_token_usage': {'input_tokens': 100, 'output_tokens': 10, 'total_tokens': 110},
                'last_token_usage': {'input_tokens': 100, 'output_tokens': 10}}}},
            {'type': 'event_msg', 'payload': {'type': 'token_count', 'info': {
                'total_token_usage': {'input_tokens': 150, 'output_tokens': 15, 'total_tokens': 165}}}},
            {'type': 'event_msg', 'payload': {'type': 'task_complete', 'turn_id': 't'}},
        ]
        for i, r in enumerate(rows):
            r['timestamp'] = '2026-10-29T10:00:%02dZ' % i
        s = ozet.codex_ozetle(self.dosya(rows), set(), {})[1]
        self.assertEqual(s['token']['toplam'], 165)
        self.assertEqual(s['effortler'], ['high'])

    def test_dated_price_does_not_apply_to_earlier_calls(self):
        tariffs = [{'model': 'm', 'baslangic': '2026-01-01', 'bitis': '2026-06-01',
                    'girdi': 2, 'cikti': 10, 'onbellekYazma': 2.5, 'onbellekOkuma': .2},
                   {'model': 'm', 'baslangic': '2026-06-01',
                    'girdi': 1, 'cikti': 5, 'onbellekYazma': 1.25, 'onbellekOkuma': .1}]
        self.assertEqual(ozet.api_karsiligi('m', '2026-05-01', [1000000, 0, 0, 0], tariffs), 2)
        self.assertEqual(ozet.api_karsiligi('m', '2026-07-01', [1000000, 0, 0, 0], tariffs), 1)
        self.assertIsNone(ozet.api_karsiligi('m', '2025-01-01', [1, 0, 0, 0], tariffs))
        self.assertIsNone(ozet.api_karsiligi('unknown', '2026-07-01', [1, 0, 0, 0], tariffs))

    def test_history_includes_embedded_paste_without_counting_marker(self):
        p = self.dosya([{'sessionId': 's', 'timestamp': 1780000000000,
                         'display': 'Oku [Pasted text #1 +20 lines]',
                         'pastedContents': {'1': {'id': 1, 'type': 'text', 'content': 'abc ' * 100}}}])
        with patch.object(ozet, 'GECMIS', p):
            rows, _ = ozet.gecmisten(set(), set())
        self.assertEqual(rows['s']['tokenTahmini']['girdi'], ozet.token_tahmin('Oku ' + 'abc ' * 100))

    def test_config_recovery_only_uses_explicit_session_id(self):
        root = Path(self.tmp.name)
        (root / '.claude.json').write_text(json.dumps({'projects': {
            'p': {'lastSessionId': 'found', 'lastModelUsage': {'claude-opus-4-6': {}},
                  'lastTotalInputTokens': 100, 'lastTotalOutputTokens': 20,
                  'lastTotalCacheCreationInputTokens': 10, 'lastTotalCacheReadInputTokens': 30,
                  'lastCost': 1},
            'no_id': {'lastModelUsage': {'claude-sonnet-4-6': {}}}}}))
        with patch.object(ozet, 'EV', str(root)):
            data = ozet.ek_kayitlar()
        self.assertEqual(set(data), {'found'})
        self.assertEqual(data['found']['token']['toplam'], 160)
        self.assertEqual(data['found']['modeller'], ['claude-opus-4-6'])

    def test_cost_without_cost_state_uses_call_date_and_exact_model(self):
        p = self.dosya([
            {'type': 'user', 'timestamp': '2026-06-01T10:00:00Z', 'message': {'content': 'Merhaba'}},
            {'type': 'assistant', 'uuid': 'a', 'requestId': 'r', 'timestamp': '2026-06-01T10:00:01Z',
             'message': {'model': 'claude-opus-4-6', 'usage': {'input_tokens': 100000, 'output_tokens': 0}}},
        ])
        s = ozet.ozetle(p, set())
        self.assertEqual(s['apiTahminiUSD'], .5)
        self.assertEqual(s['apiFiyatsizIstek'], 0)

    def test_unknown_price_is_missing_not_zero(self):
        p = self.dosya([
            {'type': 'user', 'timestamp': '2026-06-01T10:00:00Z', 'message': {'content': 'Merhaba'}},
            {'type': 'assistant', 'uuid': 'a', 'requestId': 'r', 'timestamp': '2026-06-01T10:00:01Z',
             'message': {'model': 'unknown', 'usage': {'input_tokens': 1000000}}},
        ])
        s = ozet.ozetle(p, set())
        self.assertIsNone(s['apiTahminiUSD'])
        self.assertEqual(s['apiFiyatsizIstek'], 1)

    def test_broken_supplementary_records_do_not_break_summary(self):
        root = Path(self.tmp.name)
        (root / '.claude.json').write_text(json.dumps({'projects': {'p': {
            'lastSessionId': 's', 'lastTotalInputTokens': 'not-a-number', 'lastModelUsage': {}}}}))
        t = root / '.claude/telemetry'
        t.mkdir(parents=True)
        (t / 'events.json').write_text('{broken\n' + json.dumps({'event_data': []}) + '\n' + json.dumps({
            'event_data': {'session_id': 't', 'model': 'claude-sonnet-4-6'}}))
        with patch.object(ozet, 'EV', str(root)):
            data = ozet.ek_kayitlar()
        self.assertEqual(data['t']['modeller'], ['claude-sonnet-4-6'])
        self.assertNotIn('token', data['s'])

    def test_fork_drops_copied_tariff_cost(self):
        task1 = {'b': 10, 'e': 11, 'a': 1, 'm': 'ilk', 'apiUSD': 2, 'fiyatsiz': 0}
        task2 = {'b': 20, 'e': 21, 'a': 1, 'm': 'ikinci', 'apiUSD': 3, 'fiyatsiz': 1}
        s = {'sessionId': 'a', 'arac': 'claude', 'kaynak': 'kayit', 'startedAt': ozet.iso(10),
             'bitisAt': ozet.iso(11), 'baslik': 'asıl', 'gorevler': [task1],
             'aktifMs': 1000, 'token': {'girdi': 1, 'cikti': 0, 'onbellekYazma': 0, 'onbellekOkuma': 0}}
        fork = dict(s, sessionId='b', baslik='kopya (fork)', bitisAt=ozet.iso(21),
                    gorevler=[task1, task2], apiTahminiUSD=5, apiFiyatsizIstek=1)
        r = ozet.tekillestir({'a': s, 'b': fork})['b']
        self.assertEqual(r['apiTahminiUSD'], 3)
        self.assertEqual(r['apiFiyatsizIstek'], 1)



class DisAjanTest(unittest.TestCase):
    def test_counts_real_agent_invocations_only(self):
        f = ozet.dis_ajanlar
        self.assertEqual(f('bash ~/.claude/skills/orkestra/scripts/agy-lane.sh gemini-3.8-flash-high read-only b r'),
                         [('agy', 'agy-lane', 'gemini-3.8-flash-high')])
        self.assertEqual(f('cd x && agy --sandbox --print-timeout 40m -p "Run"'), [('agy', 'agy -p', '')])
        self.assertEqual(f('timeout 120 claude -p "x" --model haiku'), [('claude', 'claude -p', 'haiku')])
        self.assertEqual(f('codex exec --ephemeral -m gpt-6-luna "hi"'), [('codex', 'codex exec', 'gpt-6-luna')])
        self.assertEqual(f('CODEX_KALICI=1 /a/codex-lane.sh gpt-6.1-sol high w b r'), [('codex', 'codex-lane', 'gpt-6.1-sol')])
        for not_call in ('ls agy-lane.sh agy-limit.sh', 'agy models', 'agy --print-timeout 5s models', 'codex exec --help',
                         'grep -n "claude -p" f', 'echo agy -p', 'claude --version'):
            self.assertEqual(f(not_call), [], not_call)

    def test_claude_session_lists_subagents(self):
        with tempfile.TemporaryDirectory() as d:
            yol = Path(d) / 'abc.jsonl'
            satirlar = [
                {'type': 'user', 'timestamp': '2026-11-05T10:00:00Z', 'cwd': '/tmp/p', 'message': {'role': 'user', 'content': 'tara'}},
                {'type': 'assistant', 'timestamp': '2026-11-05T10:00:05Z', 'requestId': 'r1', 'message': {
                    'id': 'm1', 'model': 'claude-opus-5-5', 'usage': {'input_tokens': 10, 'output_tokens': 5},
                    'content': [{'type': 'tool_use', 'id': 't1', 'name': 'Agent', 'input': {'subagent_type': 'Explore', 'model': 'haiku'}},
                                {'type': 'tool_use', 'id': 't2', 'name': 'Bash', 'input': {'command': 'agy --model gemini-3.8-flash-high -p "x"'}},
                                {'type': 'tool_use', 'id': 't3', 'name': 'Bash', 'input': {'command': 'agy models'}}]}},
            ]
            yol.write_text('\n'.join(json.dumps(x) for x in satirlar) + '\n')
            r = ozet.ozetle(str(yol), [])
        cagri = {(c['arac'], c['ad'], c['model']): c['adet'] for c in r['altAjanCagri']}
        self.assertEqual(cagri, {('claude', 'Explore', 'haiku'): 1, ('agy', 'agy -p', 'gemini-3.8-flash-high'): 1})


    def test_task_time_includes_subagents_and_ignores_compact_summary(self):
        u = lambda ts, txt, **k: dict({'type': 'user', 'timestamp': ts, 'cwd': '/tmp/p', 'message': {'role': 'user', 'content': txt}}, **k)
        a = lambda ts, rid: {'type': 'assistant', 'timestamp': ts, 'requestId': rid, 'message': {
            'id': rid, 'model': 'claude-opus-5-5', 'usage': {'input_tokens': 10, 'output_tokens': 5}, 'content': []}}
        with tempfile.TemporaryDirectory() as d:
            yol = Path(d) / 'abc.jsonl'
            satirlar = [
                u('2026-11-05T10:00:00Z', 'ilk iş'), a('2026-11-05T10:02:00Z', 'r1'),        # 2 dk
                u('2026-11-05T20:00:00Z', 'ikinci iş'),
                # sıkıştırma özeti sonradan yazılır ama eski zaman damgası taşır: görev başlatmamalı
                u('2026-11-05T11:00:00Z', 'This session is being continued from a previous conversation', isCompactSummary=True),
                a('2026-11-05T20:05:00Z', 'r2'),                                              # 5 dk
            ]
            yol.write_text('\n'.join(json.dumps(x) for x in satirlar) + '\n')
            alt = Path(d) / 'abc' / 'subagents'
            alt.mkdir(parents=True)
            # arka plan alt ajanı ana sohbet bittikten sonra 20 dk daha çalışır
            (alt / 'agent-x.jsonl').write_text('\n'.join(json.dumps(x) for x in [
                {'type': 'user', 'timestamp': '2026-11-05T20:03:00Z', 'message': {'role': 'user', 'content': 'incele'}},
                a('2026-11-05T20:13:00Z', 's1'), a('2026-11-05T20:23:00Z', 's2')]) + '\n')
            (alt / 'agent-x.meta.json').write_text(json.dumps({'description': 'Kritik inceleme', 'agentType': 'orkestra-inceleme', 'model': 'sonnet'}))
            r = ozet.ozetle(str(yol), [])
        g = r['gorevler']
        self.assertEqual([x['m'] for x in g], ['ilk iş', 'ikinci iş'])
        self.assertEqual(g[0]['a'], 120)
        self.assertEqual(g[1]['ao'], 300)                 # sohbetin kendisi 20:00-20:05
        self.assertEqual(g[1]['a'], 23 * 60)              # 20:00-20:23 birleşim (paralel çalışma bir kez)
        self.assertEqual(g[1]['ar'], [[g[1]['b'], g[1]['b'] + 23 * 60]])
        aj = g[1]['aj'][0]
        self.assertEqual((aj['ad'], aj['tur'], aj['model'], aj['a'], aj['t']), ('Kritik inceleme', 'orkestra-inceleme', 'sonnet', 20 * 60, 30))
        self.assertGreater(aj['apiUSD'], 0)
        self.assertEqual(r['aktifMs'], (120 + 23 * 60) * 1000)

if __name__ == '__main__':
    unittest.main()
