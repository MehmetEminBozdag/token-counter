"""Sentetik kayıtlarla çevrimdışı analiz sözleşmesi."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

MODUL = Path(__file__).resolve().parents[1] / 'scripts' / 'hat-analiz.py'


def claude(role, content, *, model='claude-sonnet-4-5', ident=None, usage=None):
    msg = {'role': role, 'content': content}
    if role == 'assistant':
        msg['model'] = model
    if ident:
        msg['id'] = ident
    if usage is not None:
        msg['usage'] = usage
    return {'type': role, 'message': msg}


def tool(name, args, ident):
    return {'type': 'tool_use', 'name': name, 'input': args, 'id': ident}


def codex(kind, **values):
    return {'type': 'response_item', 'payload': {'type': kind, **values}}


class HatAnalizTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location('hat_analiz_test', MODUL)
        cls.mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.mod)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='hat-analiz-sentetik-')
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'sentetik.jsonl'

    def run_log(self, records, arac='claude'):
        self.path.write_text('\n'.join(json.dumps(r) for r in records) + '\n', encoding='utf-8')
        return self.mod.analizle(self.path, arac)

    def test_empty_contract_and_json_safe(self):
        result = self.run_log([])
        self.assertEqual(result['surum'], 'v1')
        self.assertEqual(result['kaynak'], 'ham-kayit')
        self.assertIsNone(result['baglam']['kayitliToken'])
        self.assertEqual(result['baglam']['olcum'], 'tahmini-parcalar')
        self.assertEqual(result['verim']['editTur'], 0)
        json.dumps(result, allow_nan=False)

    def test_claude_categories_usage_not_total_and_no_content_leak(self):
        result = self.run_log([
            {'type': 'system', 'content': 's' * 40},
            claude('developer', 'd' * 40),
            claude('user', [{'type': 'text', 'text': 'u' * 40}, {'type': 'image', 'source': {'data': 'SECRET_IMAGE'}}]),
            claude('assistant', [{'type': 'text', 'text': 'a' * 40}, {'type': 'thinking', 'thinking': 'r' * 40}, tool('Read', {'file_path': '/secret/path.txt'}, 'a')], usage={'input_tokens': 100, 'cache_read_input_tokens': 200, 'cache_creation_input_tokens': 50, 'output_tokens': 999}),
            claude('user', [{'type': 'tool_result', 'tool_use_id': 'a', 'content': 't' * 40}]),
        ])
        self.assertEqual(result['baglam']['kayitliToken'], 350)
        parts = {p['id']: p for p in result['baglam']['parcalar']}
        for key in ('system', 'developer', 'user', 'assistant', 'reasoning', 'toolcall', 'toolresult'):
            self.assertGreater(parts[key]['token'], 0, key)
        self.assertEqual(parts['image']['adet'], 1)
        self.assertIsNone(parts['image']['token'])
        serialized = json.dumps(result)
        self.assertNotIn('/secret/path.txt', serialized)
        self.assertNotIn('SECRET_IMAGE', serialized)

    def test_compaction_resets_snapshot_but_not_workflow(self):
        result = self.run_log([
            claude('user', 'x' * 4000),
            claude('assistant', [tool('Edit', {'file_path': 'a.py'}, 'e1')]),
            {'type': 'system', 'subtype': 'compact_boundary', 'content': 'boundary'},
            claude('user', 'x' * 40),
        ])
        parts = {p['id']: p for p in result['baglam']['parcalar']}
        self.assertEqual(parts['user']['token'], 10)
        self.assertIn('sikistirma', result['baglam']['kapsam'])
        self.assertEqual(result['verim']['editTur'], 1)

    def test_retry_is_same_file_after_shell_within_user_turn(self):
        result = self.run_log([
            claude('user', 'fix'),
            claude('assistant', [tool('Edit', {'file_path': 'a.py'}, 'e1'), tool('Bash', {'command': 'test'}, 's1'), tool('Edit', {'file_path': 'b.py'}, 'e2'), tool('Edit', {'file_path': 'a.py'}, 'e3')]),
            claude('user', 'next'),
            claude('assistant', [tool('Edit', {'file_path': 'a.py'}, 'e4')], model='claude-opus-4-1'),
        ])
        self.assertEqual(result['verim']['editTur'], 2)
        self.assertEqual(result['verim']['tekrar'], 1)
        self.assertEqual(result['verim']['tekGecisTur'], 1)
        self.assertEqual(result['verim']['aracCagrisi'], 5)
        self.assertEqual(len(result['verim']['modelIstatistikleri']), 2)

    def test_different_file_or_no_shell_not_retry(self):
        result = self.run_log([
            claude('user', 'fix'),
            claude('assistant', [tool('Edit', {'file_path': 'a'}, 'e1'), tool('Edit', {'file_path': 'a'}, 'e2'), tool('Bash', {'command': 'test'}, 's'), tool('Edit', {'file_path': 'b'}, 'e3')]),
        ])
        self.assertEqual(result['verim']['tekrar'], 0)
        self.assertEqual(result['verim']['tekGecisTur'], 1)

    def test_duplicate_ids_not_counted_but_split_message_blocks_survive(self):
        one = claude('assistant', [tool('Read', {'file_path': 'a'}, 'r1')], ident='m1')
        result = self.run_log([claude('user', 'hi'), one, one, claude('assistant', [tool('Read', {'file_path': 'b'}, 'r2')], ident='m1')])
        self.assertEqual(result['verim']['aracCagrisi'], 2)
        self.assertEqual(result['verim']['okuma'], 2)

    def test_repeated_reads_same_range_only_and_edit_invalidates(self):
        records = [claude('user', 'analyze')]
        calls = []
        for i in range(6):
            calls.append(tool('Read', {'file_path': '/private-secret/a.py', 'offset': 1, 'limit': 10}, f'r{i}'))
        calls.append(tool('Read', {'file_path': '/private-secret/a.py', 'offset': 100, 'limit': 10}, 'other-range'))
        records.append(claude('assistant', calls))
        result = self.run_log(records)
        finding = next(f for f in result['israf'] if f['id'] == 'tekrar-okuma')
        self.assertGreater(finding['tokenTahmini'], 0)
        self.assertNotIn('private-secret', json.dumps(result))
        result = self.run_log([claude('user', 'fix'), claude('assistant', [tool('Read', {'file_path': 'a'}, 'r1'), tool('Edit', {'file_path': 'a'}, 'e'), tool('Read', {'file_path': 'a'}, 'r2')])])
        self.assertFalse(any(f['id'] == 'tekrar-okuma' for f in result['israf']))

    def test_long_outputs_junk_and_output_share(self):
        records = [claude('user', 'inspect')]
        for i in range(3):
            records += [claude('assistant', [tool('Read', {'file_path': f'/p/node_modules/lib/a{i}'}, f'r{i}')]), claude('user', [{'type': 'tool_result', 'tool_use_id': f'r{i}', 'content': 'PRIVATE_PAYLOAD' * 5000}])]
        result = self.run_log(records)
        ids = {f['id'] for f in result['israf']}
        self.assertTrue({'gereksiz-okuma', 'uzun-arac-ciktisi', 'arac-ciktisi-agirligi'} <= ids)
        self.assertNotIn('PRIVATE_PAYLOAD', json.dumps(result))
        self.assertFalse(any('mcp' in f['id'] for f in result['israf']))

    def test_codex_calls_reasoning_usage_apply_patch_and_duplicates(self):
        edit = codex('custom_tool_call', call_id='e1', name='apply_patch', input='*** Begin Patch\n*** Update File: a.py\n@@\n-a\n+b\n*** End Patch')
        records = [
            {'type': 'turn_context', 'payload': {'model': 'gpt-5.2-codex'}},
            codex('message', role='user', content=[{'type': 'input_text', 'text': 'fix'}]),
            codex('reasoning', summary=[{'type': 'summary_text', 'text': 'reason here'}]),
            edit, edit,
            codex('function_call', call_id='s1', name='exec_command', arguments=json.dumps({'cmd': 'test'})),
            codex('function_call_output', call_id='s1', output='test output'),
            codex('custom_tool_call', call_id='e2', name='apply_patch', input='*** Begin Patch\n*** Update File: a.py\n@@\n-b\n+c\n*** End Patch'),
            {'type': 'event_msg', 'payload': {'type': 'token_count', 'info': {'total_token_usage': {'input_tokens': 999999}, 'last_token_usage': {'input_tokens': 123, 'output_tokens': 9}}}},
        ]
        result = self.run_log(records, 'codex')
        self.assertEqual(result['verim']['aracCagrisi'], 3)
        self.assertEqual(result['verim']['duzenleme'], 2)
        self.assertEqual(result['verim']['tekrar'], 1)
        self.assertEqual(result['baglam']['kayitliToken'], 123)
        self.assertEqual(result['verim']['modelIstatistikleri'][0]['model'], 'gpt-5.2-codex')
        self.assertTrue(any(p['id'] == 'reasoning' and p['token'] > 0 for p in result['baglam']['parcalar']))

    def test_codex_top_level_usage_record_preserves_inclusive_input(self):
        result = self.run_log([
            {'type': 'token_usage_record', 'payload': {
                'response_id': 'synthetic-response',
                'usage': {'input_tokens': 123, 'cached_input_tokens': 100,
                          'output_tokens': 9},
            }},
        ], 'codex')
        self.assertEqual(result['baglam']['kayitliToken'], 123)

    def test_codex_event_mirrors_do_not_double_count(self):
        result = self.run_log([
            {'type': 'event_msg', 'payload': {'type': 'user_message', 'message': 'AAAA'}},
            codex('message', role='user', content=[{'type': 'input_text', 'text': 'AAAA'}]),
            {'type': 'event_msg', 'payload': {'type': 'agent_message', 'message': 'BBBB'}},
            codex('message', role='assistant', content=[{'type': 'output_text', 'text': 'BBBB'}]),
        ], 'codex')
        parts = {p['id']: p for p in result['baglam']['parcalar']}
        self.assertEqual(parts['user']['token'], 1)
        self.assertEqual(parts['assistant']['token'], 1)

    def test_missing_usage_unknown_model_and_bad_lines(self):
        self.path.write_text('{bad json}\nnull\n[]\n' + json.dumps(claude('assistant', [tool('Edit', {'file_path': 'a'}, 'e')], model='PRIVATE_SECRET_MODEL')) + '\n', encoding='utf-8')
        result = self.mod.analizle(self.path, 'claude')
        self.assertIsNone(result['baglam']['kayitliToken'])
        self.assertEqual(result['verim']['modelIstatistikleri'][0]['model'], 'bilinmiyor')
        self.assertNotIn('PRIVATE_SECRET_MODEL', json.dumps(result))
        self.assertIn('atlan', result['baglam']['not'])

    def test_cache_returns_isolated_values_and_invalidates(self):
        first = self.run_log([claude('user', 'AAAA')])
        first['verim']['editTur'] = 9000
        self.assertEqual(self.mod.analizle(self.path, 'claude')['verim']['editTur'], 0)
        updated = self.run_log([claude('user', 'AAAA' * 100)])
        self.assertEqual(next(p for p in updated['baglam']['parcalar'] if p['id'] == 'user')['token'], 100)

    def test_refuses_directories_protected_symlinks_and_unknown_provider(self):
        self.path.write_text('')
        with self.assertRaises(ValueError):
            self.mod.analizle(self.path, 'other')
        with self.assertRaises((ValueError, OSError)):
            self.mod.analizle(self.path.parent, 'claude')
        protected = Path(self.tmp.name) / 'home' / 'Documents'
        protected.mkdir(parents=True)
        target = protected / 'private.jsonl'
        target.write_text('')
        link = self.path.parent / 'link.jsonl'
        link.symlink_to(target)
        with patch.object(self.mod.Path, 'home', return_value=protected.parent):
            with self.assertRaises(PermissionError):
                self.mod.analizle(link, 'claude')

    def test_bounded_output_and_oversized_lines_skip(self):
        self.path.write_bytes(b' ' * (self.mod.MAX_LINE_BYTES + 10) + b'\n' + json.dumps(claude('user', 'AAAA')).encode() + b'\n')
        result = self.mod.analizle(self.path, 'claude')
        self.assertLess(len(json.dumps(result)), 20000)
        self.assertIn('atlan', result['baglam']['not'])


if __name__ == '__main__':
    unittest.main()
