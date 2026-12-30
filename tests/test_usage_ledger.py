"""usage_ledger.py: CodeBurn-rule accounting on synthetic Claude Code / Codex logs (no personal data)."""
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location('usage_ledger', os.path.join(HERE, '..', 'scripts', 'usage_ledger.py'))
L = importlib.util.module_from_spec(spec)
spec.loader.exec_module(L)


def jl(path, entries):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8') as f:
        for e in entries:
            f.write(json.dumps(e) + '\n')


def user(ts, text, cwd='/w/proj'):
    return {'type': 'user', 'timestamp': ts, 'cwd': cwd, 'message': {'role': 'user', 'content': text}}


def asst(ts, mid, model='claude-opus-5-5', inp=10, out=100, cw=0, cr=1000, one_hour=0, cwd='/w/proj'):
    u = {'input_tokens': inp, 'output_tokens': out, 'cache_creation_input_tokens': cw, 'cache_read_input_tokens': cr}
    if one_hour:
        u['cache_creation'] = {'ephemeral_5m_input_tokens': cw - one_hour, 'ephemeral_1h_input_tokens': one_hour}
    return {'type': 'assistant', 'timestamp': ts, 'cwd': cwd, 'message': {'id': mid, 'model': model, 'usage': u, 'content': []}}


def tc(ts, total, last, info_extra=None):
    info = {'total_token_usage': total, 'last_token_usage': last}
    info.update(info_extra or {})
    return {'type': 'event_msg', 'timestamp': ts, 'payload': {'type': 'token_count', 'info': info}}


def usage(inp, cached, out, reas=0):
    return {'input_tokens': inp, 'cached_input_tokens': cached, 'output_tokens': out, 'reasoning_output_tokens': reas,
            'total_tokens': inp + out}


class LedgerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.env = dict(os.environ)
        os.environ['CLAUDE_CONFIG_DIR'] = os.path.join(self.tmp, 'claude')
        os.environ['CODEX_HOME'] = os.path.join(self.tmp, 'codex')
        os.environ['TOKEN_COUNTER_GEMINI_DIR'] = os.path.join(self.tmp, 'gemini')
        os.environ['TOKEN_COUNTER_DESKTOP_SESSIONS_DIR'] = os.path.join(self.tmp, 'desktop')
        os.environ.pop('CLAUDE_CONFIG_DIRS', None)
        os.environ.pop('CODEBURN_DESKTOP_SESSIONS_DIR', None)
        os.environ['TZ'] = 'UTC'
        if hasattr(__import__('time'), 'tzset'):
            __import__('time').tzset()
        self.proj = os.path.join(self.tmp, 'claude', 'projects', '-w-proj')

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self.env)
        shutil.rmtree(self.tmp)

    def build(self, cache=None):
        cache = {} if cache is None else cache
        rows, sessions, warn = L.build(cache, lambda cwd, slug: os.path.basename(cwd) if cwd else slug)
        return rows, sessions, warn, cache

    def test_hourly_today_matches_the_day_rows(self):
        import datetime as dt
        base = dt.datetime.combine(dt.date.today(), dt.time(9, 0)).astimezone(dt.timezone.utc)
        iso = lambda h, m=0: (base + dt.timedelta(hours=h, minutes=m)).strftime('%Y-%m-%dT%H:%M:%S.000Z')
        jl(os.path.join(self.proj, 'h1.jsonl'), [
            user(iso(0), 'sabah'), asst(iso(0, 1), 'h1', out=10), asst(iso(1, 5), 'h2', out=20),   # 09:01 and 10:05
            user(iso(5), 'öğleden sonra'), asst(iso(5, 2), 'h3', out=30),                          # 14:02
        ])
        hourly = {}
        rows, _, _ = L.build({}, lambda cwd, slug: slug, hourly)
        today = dt.date.today().isoformat()
        self.assertEqual(hourly['day'], today)
        by_hour = {r[0]: r[3] for r in hourly['rows']}
        self.assertEqual(by_hour, {9: 1, 10: 1, 14: 1})
        self.assertEqual(sum(r[3] for r in hourly['rows']), sum(r[5] for r in rows if r[0] == today))
        self.assertAlmostEqual(sum(r[8] for r in hourly['rows']), sum(r[10] for r in rows if r[0] == today), places=6)

    def test_fork_copied_history_counts_for_the_original(self):
        sid = lambda e, s: dict(e, sessionId=s)
        shared = [sid(user('2026-11-01T10:00:00Z', 'start'), 'orig'), sid(asst('2026-11-01T10:00:01Z', 'm1'), 'orig'),
                  sid(asst('2026-11-01T10:00:02Z', 'm2'), 'orig')]
        # "a-fork" sorts before "orig", so the fork file is read first: its copied lines must still go to the original
        jl(os.path.join(self.proj, 'a-fork.jsonl'), shared + [
            sid(user('2026-11-02T09:00:00Z', 'fork turn'), 'a-fork'), sid(asst('2026-11-02T09:00:01Z', 'f1'), 'a-fork')])
        jl(os.path.join(self.proj, 'orig.jsonl'), shared + [
            sid(user('2026-11-01T11:00:00Z', 'more'), 'orig'), sid(asst('2026-11-01T11:00:01Z', 'm3'), 'orig')])
        rows, sessions, _, _ = self.build()
        calls = {}
        for r in rows:
            calls[r[4]] = calls.get(r[4], 0) + r[5]
        self.assertEqual(calls, {'orig': 3, 'a-fork': 1})
        self.assertEqual(sessions['a-fork'].get('forkOf'), 'orig')
        self.assertNotIn('forkOf', sessions['orig'])

    def test_claude_streaming_and_cross_file_dedup(self):
        jl(os.path.join(self.proj, 's1.jsonl'), [
            user('2026-11-01T10:00:00Z', 'hello'),
            asst('2026-11-01T10:00:01Z', 'm1', out=5),     # streaming partial
            asst('2026-11-01T10:00:02Z', 'm1', out=100),   # final line wins, stamped with the first timestamp
            asst('2026-11-01T10:00:05Z', 'm2', out=50),
        ])
        jl(os.path.join(self.proj, 's2.jsonl'), [   # a resumed session repeats m2 and adds m3
            user('2026-11-02T09:00:00Z', 'again'),
            asst('2026-11-01T10:00:05Z', 'm2', out=50),
            asst('2026-11-02T09:00:01Z', 'm3', out=7),
        ])
        rows, sessions, _, _ = self.build()
        calls = sum(r[5] for r in rows)
        out = sum(r[7] for r in rows)
        self.assertEqual(calls, 3)
        self.assertEqual(out, 157)
        self.assertEqual({r[4] for r in rows}, {'s1', 's2'})
        self.assertEqual(sessions['s1']['title'], 'hello')
        self.assertEqual(sorted({r[0] for r in rows}), ['2026-11-01', '2026-11-02'])

    def test_subagents_fold_into_parent_and_turn_dated_by_first_call(self):
        jl(os.path.join(self.proj, 'abc.jsonl'), [
            user('2026-11-01T23:59:00Z', 'q'),
            asst('2026-11-01T23:59:30Z', 'a1'),
            asst('2026-11-02T00:00:30Z', 'a2'),            # same turn, crosses midnight: stays on the 1st
        ])
        jl(os.path.join(self.proj, 'abc', 'subagents', 'agent-x.jsonl'), [
            user('2026-11-01T23:59:40Z', 'sub task'),
            asst('2026-11-01T23:59:41Z', 'a3', model='claude-haiku-5-5'),
        ])
        rows, sessions, _, _ = self.build()
        self.assertEqual({r[4] for r in rows}, {'abc'})
        self.assertEqual({r[0] for r in rows}, {'2026-11-01'})
        self.assertEqual(sessions['abc']['title'], 'q')
        self.assertEqual(sum(r[5] for r in rows), 3)

    def test_claude_cost_with_one_hour_cache_and_fast(self):
        c = L.call_cost('claude-opus-5-5', 'claude', 1000, 2000, 3000, 4000, 0, 'standard', 1000)
        want = 1000 * 4e-6 + 2000 * 2e-5 + 2000 * 5e-6 + 1000 * 5e-6 * 1.6 + 4000 * 2e-7
        self.assertAlmostEqual(c, want, 12)
        self.assertAlmostEqual(L.call_cost('claude-opus-5-5', 'claude', 1000, 2000, 3000, 4000, 0, 'fast', 1000), want * 2, 12)
        self.assertAlmostEqual(L.call_cost('claude-opus-5-5-20261001', 'claude', 1, 0, 0, 0), 4e-6, 15)
        self.assertEqual(L.call_cost('<synthetic>', 'claude', 0, 0, 0, 0), 0.0)
        self.assertIsNone(L.call_cost('totally-unknown-model', 'claude', 1, 1, 0, 0))

    def test_fable_52_uses_its_own_tariff_in_standard_and_fast_calls(self):
        timestamp = '2026-11-11T10:00:01Z'
        for session, model, speed in (
            ('standard', 'claude-fable-5-2', 'standard'),
            ('fast', 'claude-fable-5-2', 'fast'),
            ('older-model', 'claude-fable-5-1', 'standard'),
        ):
            call = asst(timestamp, session, model=model, inp=1000, out=2000, cw=3000, cr=4000, one_hour=1000)
            call['message']['usage']['speed'] = speed
            jl(os.path.join(self.proj, session + '.jsonl'), [user(timestamp, 'Sentetik istek'), call])

        rows, _, unpriced, _ = self.build()
        costs = {row[4]: row[10] for row in rows}
        self.assertEqual(set(costs), {'standard', 'fast', 'older-model'})
        self.assertAlmostEqual(costs['standard'], 0.1248, places=8)
        self.assertAlmostEqual(costs['fast'], 0.2496, places=8)
        self.assertAlmostEqual(costs['older-model'], 0.156, places=8)
        self.assertFalse(unpriced)

    def test_codex_long_context_tier(self):
        base = L.call_cost('gpt-6.1-sol', 'codex', 1000, 100, 0, 200_000)
        self.assertAlmostEqual(base, 1000 * 2e-6 + 100 * 1e-5 + 200_000 * 1e-7, 12)
        tier = L.call_cost('gpt-6.1-sol', 'codex', 1000, 100, 0, 300_000)
        self.assertAlmostEqual(tier, 1000 * 4e-6 + 100 * 1.5e-5 + 300_000 * 2e-7, 12)

    def codex_file(self, name, entries, day='2026/11/01'):
        p = os.path.join(self.tmp, 'codex', 'sessions', day, name)
        jl(p, entries)
        return p

    def test_codex_token_count_dedup_and_cached_input(self):
        meta = {'type': 'session_meta', 'timestamp': '2026-11-01T10:00:00Z', 'payload': {'id': 'S1', 'cwd': '/w/app'}}
        ctx = {'type': 'turn_context', 'timestamp': '2026-11-01T10:00:00Z', 'payload': {'model': 'gpt-6.1-sol'}}
        t1 = usage(1000, 800, 50)
        self.codex_file('rollout-2026-11-01T10-00-00-S1.jsonl', [
            meta, ctx,
            {'type': 'event_msg', 'timestamp': '2026-11-01T10:00:01Z', 'payload': {'type': 'user_message', 'message': 'build it'}},
            tc('2026-11-01T10:00:02Z', t1, t1),
            tc('2026-11-01T10:00:02Z', t1, t1),                       # byte-identical re-emission
            tc('2026-11-01T10:00:03Z', t1, usage(5, 0, 1)),           # unchanged cumulative total
            tc('2026-11-01T10:00:04Z', usage(2000, 1600, 80), usage(1000, 800, 30)),
        ])
        rows, sessions, _, _ = self.build()
        self.assertEqual(sum(r[5] for r in rows), 2)
        self.assertEqual(sum(r[6] for r in rows), 400)    # input excludes cached input
        self.assertEqual(sum(r[9] for r in rows), 1600)
        self.assertEqual(sum(r[7] for r in rows), 80)
        self.assertEqual(sessions['S1']['title'], 'build it')
        self.assertEqual(rows[0][3], 'app')

    def test_codex_fork_replay_and_subagent_thread(self):
        t1 = usage(1000, 0, 10)
        self.codex_file('rollout-2026-11-01T10-00-00-P.jsonl', [
            {'type': 'session_meta', 'timestamp': '2026-11-01T10:00:00Z', 'payload': {'id': 'P', 'cwd': '/w/app', 'model': 'gpt-6.1-sol'}},
            tc('2026-11-01T10:00:02Z', t1, t1),
        ])
        # Fork copies the parent's history right at its start, then does one turn of its own.
        self.codex_file('rollout-2026-11-01T11-00-00-F.jsonl', [
            {'type': 'session_meta', 'timestamp': '2026-11-01T11:00:00Z',
             'payload': {'id': 'F', 'cwd': '/w/app', 'forked_from_id': 'P', 'model': 'gpt-6.1-sol'}},
            tc('2026-11-01T11:00:00.300Z', t1, t1),
            tc('2026-11-01T11:00:09Z', usage(1500, 0, 20), usage(500, 0, 10)),
        ])
        # A subagent thread spawned by P is folded into P.
        self.codex_file('rollout-2026-11-01T10-30-00-K.jsonl', [
            {'type': 'session_meta', 'timestamp': '2026-11-01T10:30:00Z', 'payload': {
                'id': 'K', 'cwd': '/w/app', 'model': 'gpt-6.1-sol', 'thread_source': 'subagent',
                'source': {'subagent': {'thread_spawn': {'parent_thread_id': 'P'}}}}},
            tc('2026-11-01T10:30:05Z', usage(300, 0, 3), usage(300, 0, 3)),
        ])
        rows, sessions, _, _ = self.build()
        by_sid = {}
        for r in rows:
            by_sid[r[4]] = by_sid.get(r[4], 0) + r[5]
        self.assertEqual(by_sid, {'P': 2, 'F': 1})
        self.assertNotIn('K', sessions)

    @unittest.skipUnless(L._zstd_open, 'needs Python 3.14+ compression.zstd')
    def test_codex_zst_rollout_is_read_and_flagged(self):
        from compression import zstd
        t1 = usage(100, 0, 10)
        raw = '\n'.join(json.dumps(e) for e in [
            {'type': 'session_meta', 'timestamp': '2026-11-01T10:00:00Z', 'payload': {'id': 'Z', 'cwd': '/w/app', 'model': 'gpt-6.1-sol'}},
            tc('2026-11-01T10:00:02Z', t1, t1)]) + '\n'
        p = os.path.join(self.tmp, 'codex', 'sessions', '2026/11/01', 'rollout-2026-11-01T10-00-00-Z.jsonl.zst')
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with zstd.open(p, 'wb') as f:
            f.write(raw.encode())
        rows, _, _, _ = self.build()
        self.assertEqual([(r[4], r[5], r[12]) for r in rows], [('Z', 1, 1)])

    def test_deleted_logs_keep_counting(self):
        p = os.path.join(self.proj, 'gone.jsonl')
        jl(p, [user('2026-10-01T10:00:00Z', 'old'), asst('2026-10-01T10:00:01Z', 'g1')])
        _, _, _, cache = self.build()
        os.remove(p)
        rows, sessions, _, _ = self.build(cache)
        self.assertEqual([(r[4], r[5]) for r in rows], [('gone', 1)])
        cache['v'] = 'older-code'          # a code change re-parses disk but keeps vanished files' history
        rows, _, _, _ = self.build(cache)
        self.assertEqual(len(rows), 1)



    def test_headless_runs_nest_under_the_conversation_that_started_them(self):
        bash = lambda ts, tid, cmd: {'type': 'assistant', 'timestamp': ts, 'cwd': '/w/proj', 'message': {
            'id': 'b' + tid, 'model': 'claude-opus-5-5', 'content': [{'type': 'tool_use', 'id': tid, 'name': 'Bash',
                                                                     'input': {'command': cmd}}],
            'usage': {'input_tokens': 1, 'output_tokens': 1}}}
        result = lambda ts, tid: {'type': 'user', 'timestamp': ts, 'cwd': '/w/proj', 'message': {
            'role': 'user', 'content': [{'type': 'tool_result', 'tool_use_id': tid, 'content': 'ok'}]}}
        jl(os.path.join(self.proj, 'P.jsonl'), [
            user('2026-11-01T10:00:00Z', 'run the lane'),
            bash('2026-11-01T10:00:01Z', 't1', 'cd x && bash ~/.claude/skills/orkestra/scripts/codex-lane.sh A brif.md'),
            result('2026-11-01T10:05:00Z', 't1'),
            bash('2026-11-01T10:06:00Z', 't2', 'grep -n agy notes.md'),   # names an agent, starts nothing
            result('2026-11-01T10:06:01Z', 't2'),
        ])
        meta = lambda sid, ts, extra: {'type': 'session_meta', 'timestamp': ts,
                                       'payload': dict({'id': sid, 'cwd': '/w/proj', 'model': 'gpt-6.1-sol'}, **extra)}
        t1 = usage(100, 0, 10)
        # codex exec started by the lane while it ran -> under P
        self.codex_file('rollout-2026-11-01T10-00-10-C1.jsonl', [
            meta('C1', '2026-11-01T10:00:10Z', {'originator': 'codex_exec'}), tc('2026-11-01T10:00:20Z', t1, t1)])
        # the Codex app's bundled CLI: originator is the app's, the run is marked by source "exec"
        self.codex_file('rollout-2026-11-01T10-00-30-C5.jsonl', [
            meta('C5', '2026-11-01T10:00:30Z', {'originator': 'Codex Desktop', 'source': 'exec'}), tc('2026-11-01T10:00:40Z', t1, t1)])
        # the same kind of run a day later, nothing running then -> stays on its own
        self.codex_file('rollout-2026-11-02T10-00-00-C2.jsonl', [
            meta('C2', '2026-11-02T10:00:00Z', {'originator': 'codex_exec'}), tc('2026-11-02T10:00:20Z', t1, t1)], '2026/11/02')
        # an interactive Codex conversation during the lane is not a subagent
        self.codex_file('rollout-2026-11-01T10-01-00-C3.jsonl', [
            meta('C3', '2026-11-01T10:01:00Z', {'originator': 'codex_work_desktop'}), tc('2026-11-01T10:01:20Z', t1, t1)])
        # Codex runs `claude -p` (foreground); the SDK conversation it starts nests under the Codex thread
        call = {'type': 'response_item', 'timestamp': '2026-11-01T12:00:00Z', 'payload': {
            'type': 'function_call', 'name': 'exec_command', 'call_id': 'k1',
            'arguments': json.dumps({'cmd': 'claude -p --model sonnet "review"'})}}
        out = {'type': 'response_item', 'timestamp': '2026-11-01T12:03:00Z', 'payload': {
            'type': 'function_call_output', 'call_id': 'k1', 'output': 'x' * 5000}}
        self.codex_file('rollout-2026-11-01T11-59-00-C4.jsonl', [
            meta('C4', '2026-11-01T11:59:00Z', {}), tc('2026-11-01T11:59:30Z', t1, t1), call, out])
        jl(os.path.join(self.proj, 'H.jsonl'), [
            dict(user('2026-11-01T12:00:05Z', 'review'), promptSource='sdk'), asst('2026-11-01T12:00:09Z', 'h1')])
        jl(os.path.join(self.proj, 'D.jsonl'), [   # the desktop app also writes promptSource sdk, with clientPlatform
            dict(user('2026-11-01T12:00:06Z', 'hi'), promptSource='sdk', clientPlatform='desktop'), asst('2026-11-01T12:00:08Z', 'd1')])
        rows, sessions, _, _ = self.build()
        self.assertEqual(sessions['C1'].get('parent'), 'P')
        self.assertEqual(sessions['C5'].get('parent'), 'P')
        self.assertEqual(sessions['H'].get('parent'), 'C4')
        for sid in ('C2', 'C3', 'D', 'P', 'C4'):
            self.assertNotIn('parent', sessions[sid], sid)
        self.assertEqual(sum(r[5] for r in rows if r[4] == 'C4'), 1)   # the call lines change no counts

    def test_active_time_from_call_times(self):
        m = 60 * 1000
        self.assertEqual(L.active_ms([0, 5 * m, 5 * m, 10 * m, 100 * m, 101 * m]), 11 * m)   # 90 min gap is a break
        self.assertEqual(L.active_ms([7]), 0)


    def test_claude_limit_estimate_from_past_stops(self):
        h = 3600 * 1000
        calls = [(t * h, 10.0) for t in range(0, 100)]          # $10 an hour
        hits = [10 * h, 30 * h, 50 * h]                          # each stop after 5 h of $10/h → limit ≈ $60 (6 calls)
        e = L.claude_limit_estimate(calls, hits, 80.5 * h)
        self.assertEqual((e['limitUSD'], e['stops']), (60.0, 3))
        self.assertEqual(e['currentUSD'], 50.0)                  # last 5 h: calls at 76..80
        self.assertIsNone(e['resetsAt'])
        e2 = L.claude_limit_estimate(calls, hits, 52 * h)        # window started over at the stop at 50 h
        self.assertEqual(e2['currentUSD'], 30.0)
        self.assertEqual(e2['resetsAt'], int(55 * h / 1000))
        self.assertIsNone(L.claude_limit_estimate(calls, hits[:2], 80 * h))   # too few stops to say


def _vi(n):
    out = bytearray()
    while True:
        b = n & 0x7f
        n >>= 7
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out)


def _f(num, val):
    if isinstance(val, int):
        return _vi(num << 3) + _vi(val)
    val = val.encode() if isinstance(val, str) else val
    return _vi(num << 3 | 2) + _vi(len(val)) + val


class AntigravityTest(unittest.TestCase):
    def test_sqlite_gen_metadata_calls_priced_like_codeburn(self):
        import sqlite3
        with tempfile.TemporaryDirectory() as d:
            env = dict(os.environ)
            os.environ.update(TOKEN_COUNTER_GEMINI_DIR=d, CLAUDE_CONFIG_DIR=os.path.join(d, 'c'),
                              CODEX_HOME=os.path.join(d, 'x'), TOKEN_COUNTER_DESKTOP_SESSIONS_DIR=os.path.join(d, 'y'))
            os.environ.pop('CLAUDE_CONFIG_DIRS', None)
            conv = os.path.join(d, 'antigravity-cli', 'conversations')
            os.makedirs(conv)
            db = sqlite3.connect(os.path.join(conv, 'cid-1.db'))
            db.execute('CREATE TABLE gen_metadata (idx INTEGER, data BLOB)')
            db.execute('CREATE TABLE steps (idx INTEGER, metadata BLOB)')
            ts = _f(1, _f(1, 1793865600))   # step metadata #1 = Timestamp(seconds)
            db.execute('INSERT INTO steps VALUES (0, ?)', (ts,))
            usage = _f(2, 1000) + _f(3, 300) + _f(5, 20000) + _f(9, 100) + _f(10, 200) + _f(11, 'resp-1')
            chat = _f(4, usage) + _f(19, 'gemini-3.8-flash-high')
            db.execute('INSERT INTO gen_metadata VALUES (0, ?)', (_f(1, chat) + _f(2, _vi(0)),))
            db.execute('INSERT INTO gen_metadata VALUES (1, ?)', (_f(1, chat) + _f(2, _vi(0)),))   # same response id
            db.commit()
            db.close()
            try:
                rows, sessions, _ = L.build({}, lambda cwd, fb: fb)
            finally:
                os.environ.clear()
                os.environ.update(env)
        ag = [r for r in rows if r[1] == 'antigravity']
        self.assertEqual(len(ag), 1)
        r = ag[0]
        self.assertEqual((r[2], r[3], r[4], r[5], r[6], r[7], r[9]), ('gemini-3.8-flash-high', 'antigravity-cli', 'cid-1', 1, 1000, 300, 20000))
        expected = L.call_cost('gemini-3.8-flash', 'antigravity', 1000, 300, 0, 20000)
        self.assertAlmostEqual(r[10], round(expected, 6), places=6)
        self.assertEqual(sessions['cid-1']['tool'], 'antigravity')


if __name__ == '__main__':
    unittest.main()
