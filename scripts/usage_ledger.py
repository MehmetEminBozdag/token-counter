"""Per-call usage ledger computed with CodeBurn's accounting rules (independent implementation).

Token Counter's headline numbers (cost, calls, tokens per day/model/project/session) come from here, so they
match CodeBurn (getagentseal/codeburn, MIT) for the same data. Nothing here runs or reads CodeBurn itself:
the rules were re-implemented in Python and the price table is a vendored copy of the LiteLLM snapshot
CodeBurn bundles (scripts/pricing-snapshot.json).

Rules mirrored (CodeBurn v0.9.27):
  Claude Code
    * every *.jsonl under <config>/projects/<slug>/, plus subagents/ (recursive) and <session>/subagents/;
      config dirs = CLAUDE_CONFIG_DIRS | CLAUDE_CONFIG_DIR | ~/.claude, plus Claude Desktop
      local-agent-mode-sessions (…/.claude/projects/<slug>).
    * an assistant line is one API call when it has message.usage and message.model.
    * streaming duplicates in one file: keep the LAST line of each message.id, stamped with the FIRST
      line's timestamp. Across files: first file (scan order) that reports a message.id owns it.
    * a turn starts at a user line with non-empty text (or a human queued prompt); the turn is dated by
      its first call's timestamp, and date ranges select whole turns.
    * cost = rates of the model (long-context tier when prompt tokens exceed it), cache write 5m at the
      cache-write rate and 1h at 1.6x that, web search $0.01/request, x fast multiplier for speed=fast.
  Codex
    * ~/.codex (CODEX_HOME) sessions/YYYY/MM/DD/rollout-*.jsonl, then archived_sessions/, basename-deduped.
    * token_usage_record lines win over token_count when a rollout has them.
    * token_count: skip byte-identical info and unchanged cumulative totals; use last_token_usage or the
      cumulative delta; dedup key = (fork parent or session id, cumulative counters).
    * input excludes cached input; cache writes carved out of input only when the model has an explicit
      cache-write rate; reasoning is already inside output; priority service tier bills at the fast rate.
    * forked rollouts skip the replayed parent history (timestamp cluster at the fork's start).
    * calls are dated individually.
"""
import datetime
import glob
import json
import math
import os
import time
import re

HERE = os.path.dirname(os.path.abspath(__file__))
LEDGER_FORMAT = 1   # bump only when the cached per-file data shape changes


def _code_version():
    import hashlib
    h = hashlib.sha256()
    for name in ('usage_ledger.py', 'pricing-snapshot.json'):
        with open(os.path.join(HERE, name), 'rb') as f:
            h.update(f.read())
    return h.hexdigest()[:16]

# ── Pricing ────────────────────────────────────────────────────────────────

_PRICING = None


def _pricing():
    global _PRICING
    if _PRICING is None:
        with open(os.path.join(HERE, 'pricing-snapshot.json'), encoding='utf-8') as f:
            raw = json.load(f)
        snap = raw['snapshot']
        _PRICING = {
            'snap': snap,
            'keys': sorted(snap, key=len, reverse=True),
            'lower': {k.lower(): v for k, v in snap.items()},
            'fallback': {k.lower(): v for k, v in raw['fallback'].items()},
            'web': raw['webSearchCostPerRequest'],
            'oneHour': raw['oneHourCacheWriteMultiplier'],
            'memo': {},
        }
    return _PRICING


def _costs(t):
    if t is None:
        return None
    inp, out, cw, cr = t[0], t[1], t[2], t[3]
    fast = t[4] if len(t) > 4 else None
    tier = t[5] if len(t) > 5 else None
    flex = t[6] if len(t) > 6 else None
    return {
        'in': inp, 'out': out,
        'cw': cw if cw is not None else inp * 1.25,
        'cr': cr if cr is not None else inp * 0.1,
        'cwExplicit': cw is not None,
        'fast': fast if fast is not None else 1,
        'tier': tier, 'flex': flex,
    }


# CodeBurn's built-in aliases for ids whose real model is not on disk (subset relevant to Claude Code / Codex).
ALIASES = {
    'codex-auto-review': 'gpt-5.6-luna',   # server-routed; before 2026-07-30 it was GPT-5.4 (see pricing_model_at)
    'gpt-reserve': 'gpt-5.6-luna',         # Luna Reserve fallback quota; upper-bound estimate
    'gpt-5.3-spark': 'gpt-5.3-codex-spark',
    # CodeBurn BUILTIN_ALIASES for Antigravity ids LiteLLM does not index
    'gemini-3.1-pro': 'gemini-3.1-pro-preview', 'gemini-3.1-pro-high': 'gemini-3.1-pro-preview',
    'gemini-3.1-pro-low': 'gemini-3.1-pro-preview', 'gemini-3-flash': 'gemini-3-flash-preview',
    'gemini-3-flash-agent': 'gemini-3-flash-preview', 'gemini-3-pro': 'gemini-3-pro-preview',
    'gemini-3.5-flash-high': 'gemini-3.5-flash', 'gemini-3.5-flash-medium': 'gemini-3.5-flash',
    'gemini-3.5-flash-low': 'gemini-3.5-flash', 'gemini-3.1-flash-image': 'gemini-3.1-flash-image-preview',
    'gemini-3.1-flash-lite': 'gemini-3.1-flash-lite-preview',
}
_AUTO_REVIEW_LUNA_FROM = datetime.datetime(2026, 7, 30, tzinfo=datetime.timezone.utc).timestamp() * 1000
ESTIMATED_MODELS = {'gpt-reserve'}


def pricing_model_at(model, ts):
    if model.lower() == 'codex-auto-review':
        t = _iso_ms(ts)
        if t is not None and t < _AUTO_REVIEW_LUNA_FROM:
            return 'gpt-5.4'
    return model


def model_costs(model):
    """CodeBurn getModelCosts, reduced to the lookups that matter for Claude/Codex/Gemini ids."""
    p = _pricing()
    if model in p['memo']:
        return p['memo'][model]
    if model in ALIASES:
        c = model_costs(ALIASES[model])
        p['memo'][model] = c
        return c
    with_prefix = re.sub(r'-\d{8}$', '', re.sub(r'@.*$', '', model))
    canonical = re.sub(r'\[[^\]]*\]$', '', with_prefix)
    if '/' in canonical:
        canonical = canonical.rsplit('/', 1)[-1]
    found = None
    for key in (with_prefix, canonical):
        if key in p['snap']:
            found = p['snap'][key]
            break
    if found is None:
        for key in p['keys']:
            if canonical == key or canonical.startswith(key + '-'):
                found = p['snap'][key]
                break
    if found is None:
        found = p['lower'].get(canonical.lower()) or p['lower'].get(with_prefix.lower()) \
            or p['fallback'].get(canonical.lower())
    c = _costs(found)
    p['memo'][model] = c
    return c


def is_cache_write_explicit(model):
    c = model_costs(model)
    return bool(c and c['cwExplicit'])


def call_cost(model, provider, inp, out, cw, cr, web=0, speed='standard', cw1h=0):
    """USD for one call; None when the model has no price (CodeBurn shows $0 and warns)."""
    if model == '<synthetic>':   # Claude Code's local placeholder message: no API call was billed
        return 0.0
    c = model_costs(model)
    if c is None:
        return None
    if speed == 'flex' and c['flex']:
        c = _costs(c['flex'])
    safe = lambda n: n if isinstance(n, (int, float)) and math.isfinite(n) and n > 0 else 0
    cw1h = safe(cw1h)
    cw_all = max(safe(cw), cw1h)
    cw5 = max(0, cw_all - cw1h)
    prompt = safe(inp) + safe(cr) + cw_all
    rin, rout, rcw, rcr, mult = c['in'], c['out'], c['cw'], c['cr'], c['fast']
    tier = c['tier']
    if tier and provider in ('claude', 'codex', 'antigravity') and prompt > tier['threshold']:
        rin, rout = tier['input'], tier['output']
        if tier.get('cacheWrite') is not None:
            rcw = tier['cacheWrite']
        if tier.get('cacheRead') is not None:
            rcr = tier['cacheRead']
        if tier.get('fast') is not None:
            mult = tier['fast']
    if not (c['cwExplicit'] or re.search(r'claude|anthropic', model, re.I)):
        rcw = rin
    m = mult if speed == 'fast' else 1
    return m * (safe(inp) * rin + safe(out) * rout + cw5 * rcw + cw1h * rcw * _pricing()['oneHour']
                + safe(cr) * rcr + safe(web) * _pricing()['web'])


# ── Claude Code ────────────────────────────────────────────────────────────

def claude_config_dirs():
    multi = os.environ.get('CLAUDE_CONFIG_DIRS')
    if multi:
        dirs = [os.path.abspath(os.path.expanduser(s.strip())) for s in multi.split(os.pathsep) if s.strip()]
        if dirs:
            return list(dict.fromkeys(dirs))
    single = os.environ.get('CLAUDE_CONFIG_DIR')
    if single:
        return [os.path.abspath(os.path.expanduser(single))]
    return [os.path.join(os.path.expanduser('~'), '.claude')]


def desktop_session_dirs():
    o = os.environ.get('CODEBURN_DESKTOP_SESSIONS_DIR') or os.environ.get('TOKEN_COUNTER_DESKTOP_SESSIONS_DIR')
    if o:
        return [o]
    home = os.path.expanduser('~')
    if os.name == 'nt':
        app = os.environ.get('APPDATA') or os.path.join(home, 'AppData', 'Roaming')
        return [os.path.join(app, 'Claude', 'local-agent-mode-sessions')]
    if os.uname().sysname == 'Darwin':
        sup = os.path.join(home, 'Library', 'Application Support')
        return [os.path.join(sup, 'Claude', 'local-agent-mode-sessions'),
                os.path.join(sup, 'Claude-3p', 'local-agent-mode-sessions')]
    return [os.path.join(home, '.config', 'Claude', 'local-agent-mode-sessions')]


def _desktop_project_dirs(base):
    out = []

    def walk(d, depth):
        if depth > 8:
            return
        try:
            names = sorted(os.listdir(d))
        except OSError:
            return
        for n in names:
            if n in ('node_modules', '.git'):
                continue
            full = os.path.join(d, n)
            if not os.path.isdir(full) or os.path.islink(full):
                continue
            if n == 'projects':
                try:
                    out.extend(os.path.join(full, p) for p in sorted(os.listdir(full))
                               if os.path.isdir(os.path.join(full, p)))
                except OSError:
                    pass
            else:
                walk(full, depth + 1)
    walk(base, 0)
    return out


def _collect_into(d, out):
    try:
        entries = sorted(os.scandir(d), key=lambda e: e.name)
    except OSError:
        return
    for e in entries:
        if e.is_dir(follow_symlinks=False):
            _collect_into(e.path, out)
        elif e.name.endswith('.jsonl'):
            out.append(e.path)


def collect_jsonl_files(project_dir):
    try:
        entries = sorted(os.scandir(project_dir), key=lambda e: e.name)
    except OSError:
        return []
    files = [e.path for e in entries if e.name.endswith('.jsonl')]
    _collect_into(os.path.join(project_dir, 'subagents'), files)
    for e in entries:
        if e.name.endswith('.jsonl') or e.is_file():
            continue
        _collect_into(os.path.join(e.path, 'subagents'), files)
    return list(dict.fromkeys(files))


def claude_sources():
    seen, out = set(), []
    for cfg in claude_config_dirs():
        pd = os.path.join(cfg, 'projects')
        try:
            names = sorted(os.listdir(pd))
        except OSError:
            continue
        for n in names:
            full = os.path.realpath(os.path.join(pd, n))
            if full in seen or not os.path.isdir(full):
                continue
            seen.add(full)
            out.append((os.path.join(pd, n), n))
    for base in desktop_session_dirs():
        for d in _desktop_project_dirs(base):
            full = os.path.realpath(d)
            if full in seen:
                continue
            seen.add(full)
            out.append((d, os.path.basename(d)))
    return out


_QUEUED_SLASH = re.compile(r'^/[a-z][\w:.-]*(?:\s|$)')


def _user_text(e):
    m = e.get('message')
    if not isinstance(m, dict) or m.get('role') != 'user':
        return ''
    c = m.get('content')
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        return ' '.join(b.get('text') or '' for b in c if isinstance(b, dict) and b.get('type') == 'text')
    return ''


def _queued_prompt(e):
    if not isinstance(e.get('timestamp'), str) or not e['timestamp']:
        return ''
    a = e.get('attachment')
    if not isinstance(a, dict):
        return ''
    origin = a.get('origin') if isinstance(a.get('origin'), dict) else {}
    if not (a.get('type') == 'queued_command' and a.get('commandMode') == 'prompt'
            and a.get('isMeta') is not True and (origin.get('kind') or 'human') == 'human'):
        return ''
    p = a.get('prompt')
    if isinstance(p, list):
        p = next((b if isinstance(b, str) else (b.get('text') or '') for b in p
                  if isinstance(b, str) or isinstance(b, dict)), '')
    p = (p or '').strip() if isinstance(p, str) else ''
    if not p or p.startswith('<ide_') or p.startswith('<system-reminder') or _QUEUED_SLASH.match(p):
        return ''
    return p


def _num(v):
    return v if isinstance(v, (int, float)) and math.isfinite(v) and v > 0 else 0


def _claude_usage_row(key, ts, model, u):
    cc = u.get('cache_creation') if isinstance(u.get('cache_creation'), dict) else {}
    legacy = _num(u.get('cache_creation_input_tokens'))
    five, one = _num(cc.get('ephemeral_5m_input_tokens')), _num(cc.get('ephemeral_1h_input_tokens'))
    if five + one == 0:
        cw, cw1h = legacy, 0
    else:
        cw = max(legacy, five + one)
        cw1h = min(one, cw)
    stu = u.get('server_tool_use') if isinstance(u.get('server_tool_use'), dict) else {}
    return [key, ts, model, u.get('input_tokens') or 0, u.get('output_tokens') or 0, cw, cw1h,
            u.get('cache_read_input_tokens') or 0, stu.get('web_search_requests') or 0, u.get('speed') or 'standard']


# Another agent run from a shell (Orkestra lanes, codex exec, claude -p, agy, gemini). The conversation it starts is
# nested under the conversation whose command was running when it began (see link_spawned).
# `orkestra.py calistir` picks the tool from the job type, so it may start any of the three
_LANE = r'(?:orkestra\.py["\']?|\$\{?O\}?["\']?)\s+calistir\b'
_SPAWN = (('agy', re.compile(_LANE + r'|(?:^|[\s/(;&|])(?:agy-lane\.sh|agy)\s')),
          ('codex', re.compile(_LANE + r'|(?:^|[\s/(;&|])(?:codex-lane\.sh\s|codex\s+exec\b)')),
          ('claude', re.compile(_LANE + r'|(?:^|[\s/(;&|])(?:claude-lane\.sh\s|claude\s(?:.*\s)?(?:-p|--print)(?:\s|$))')),
          ('gemini', re.compile(r'(?:^|[\s/(;&|])gemini\s')))


def spawn_tools(cmd):
    """Agent tools a shell command starts ('agy', 'codex', 'claude', 'gemini'); a loose match is fine because a
    command only counts when a headless conversation of that tool starts while it runs."""
    return [tool for tool, rx in _SPAWN if rx.search(cmd or '')]


def parse_claude_file(path):
    """{cwd, title, turns:[[call…]…], branches:[branch|None per turn], forkOf, copied} where call = [dedupKey, ts,
    model, in, out, cw, cw1h, cr, web, speed].

    A conversation forked in the Claude app starts with a copy of the original's lines, still stamped with the
    original's sessionId; forkOf names that session and copied lists the call keys that belong to it.
    A turn's branch is the git branch last seen when its first call was made (Claude Code writes gitBranch on every
    entry; "HEAD" = detached/no branch counts as unknown). Caches written before `branches` existed lack it: those
    turns stay unknown.
    spawns: [[tool, startTs, endTs|None]] for Bash calls that start another agent; headless: a `claude -p`/SDK run
    (promptSource "sdk" without the desktop app's clientPlatform)."""
    entries = []
    spawns, pending, headless = [], {}, None
    limit_hits = []   # times the 5-hour ("session") limit stopped a turn: the base of the Claude limit estimate
    stem = os.path.basename(path)[:-len('.jsonl')] if path.endswith('.jsonl') else ''
    main_file = 'subagents' not in path.replace('\\', '/').split('/')
    fork_of, copied = None, []
    continues = []   # sessions the Claude app carried on in this one after compacting them (`derived-from`, via compact)
    try:
        with open(path, 'rb') as f:
            for raw in f:
                if b'"type"' not in raw:
                    continue
                try:
                    e = json.loads(raw)
                except ValueError:
                    continue
                if not isinstance(e, dict):
                    continue
                t = e.get('type')
                if t == 'assistant':
                    m = e.get('message') if isinstance(e.get('message'), dict) else {}
                    entries.append(('a', m.get('id'), e.get('timestamp') or '', m, e.get('cwd'), e.get('gitBranch')))
                    if e.get('isApiErrorMessage') and e.get('error') == 'rate_limit' and e.get('timestamp'):
                        c = m.get('content')
                        txt = c if isinstance(c, str) else ' '.join(b.get('text') or '' for b in c or () if isinstance(b, dict))
                        if 'session limit' in txt.lower():
                            limit_hits.append(e['timestamp'])
                    for b in m.get('content') or ():
                        if isinstance(b, dict) and b.get('type') == 'tool_use' and b.get('name') == 'Bash':
                            inp = b.get('input') if isinstance(b.get('input'), dict) else {}
                            for tool in spawn_tools(str(inp.get('command') or '')):
                                rec = [tool, e.get('timestamp') or '', None]
                                spawns.append(rec)
                                pending.setdefault(b.get('id'), []).append(rec)
                    sid = e.get('sessionId')
                    if main_file and stem and isinstance(sid, str) and sid and sid != stem and m.get('id'):
                        fork_of = fork_of or sid
                        if sid == fork_of:
                            copied.append(m['id'])
                elif t == 'user':
                    if headless is None and e.get('promptSource') and not e.get('isMeta'):
                        headless = e.get('promptSource') == 'sdk' and 'clientPlatform' not in e
                    c = (e.get('message') or {}).get('content') if isinstance(e.get('message'), dict) else None
                    if pending and isinstance(c, list):
                        for b in c:
                            if isinstance(b, dict) and b.get('type') == 'tool_result':
                                for rec in pending.pop(b.get('tool_use_id'), ()):
                                    rec[2] = e.get('timestamp') or None
                    txt = _user_text(e)
                    if txt.strip():
                        entries.append(('u', None, e.get('timestamp') or '', txt, e.get('cwd'), e.get('gitBranch')))
                elif t == 'derived-from':
                    for x in e.get('sessions') or ():
                        xid = x.get('id') if isinstance(x, dict) else None
                        if (isinstance(xid, str) and xid and xid != stem and x.get('via') == 'compact'
                                and x.get('type') == 'claude_code_session' and xid not in continues):
                            continues.append(xid)
                elif t == 'attachment':
                    q = _queued_prompt(e)
                    if q:
                        entries.append(('u', None, e.get('timestamp') or '', q, e.get('cwd'), e.get('gitBranch')))
    except OSError:
        return None
    first, last = {}, {}
    for i, en in enumerate(entries):
        if en[0] == 'a' and en[1]:
            first.setdefault(en[1], i)
            last[en[1]] = i
    turns, cur, cwd, title = [], [], None, ''
    branches, br, cur_br = [], None, None
    for i, en in enumerate(entries):
        kind, mid, ts, payload, ecwd, ebr = en
        if isinstance(ecwd, str) and ecwd.strip() and not cwd:
            cwd = ecwd.strip()
        if isinstance(ebr, str):
            br = ebr.strip() if ebr.strip() and ebr.strip() != 'HEAD' else None
        if kind == 'u':
            if cur:
                turns.append(cur)
                branches.append(cur_br)
            cur = []
            if not title:
                title = payload.strip()[:200]
            continue
        if mid and last[mid] != i:
            continue
        if mid and first[mid] != i:
            ts = entries[first[mid]][2] or ts
        m = payload
        u = m.get('usage')
        if not cur:
            cur_br = br
        key = mid or 'claude:' + ts
        if isinstance(u, dict) and m.get('model'):
            cur.append(_claude_usage_row(key, ts, m['model'], u))
        its = u.get('iterations') if isinstance(u, dict) else None
        if isinstance(its, list):
            n = 0
            for it in its:
                if not isinstance(it, dict) or it.get('type') != 'advisor_message':
                    continue
                model = it.get('model') or m.get('model')
                if not model:
                    continue
                row = _claude_usage_row('%s:advisor:%d' % (key, n), ts, model, it)
                row[9] = it.get('speed') or u.get('speed') or 'standard'
                cur.append(row)
                n += 1
        elif not (isinstance(u, dict) and m.get('model')) and mid:
            # A deduped id with no usage still claims the id (CodeBurn adds it to seenMsgIds).
            cur.append([key, ts, None])
    if cur:
        turns.append(cur)
        branches.append(cur_br)
    out = {'cwd': cwd, 'title': title, 'turns': turns, 'branches': branches}
    if spawns:
        out['spawns'] = spawns
    if headless:
        out['headless'] = True
    if limit_hits:
        out['limitHits'] = limit_hits
    if fork_of:
        out['forkOf'] = fork_of
        out['copied'] = sorted(set(copied))
    if continues and main_file:
        out['continues'] = continues
    return out


def claude_session_id(path):
    """Subagent transcripts fold into the session that spawned them."""
    parts = path.replace('\\', '/').split('/')
    if 'subagents' in parts:
        i = parts.index('subagents')
        if i >= 1:
            return parts[i - 1]
    return os.path.basename(path)[:-len('.jsonl')]


# ── Codex ──────────────────────────────────────────────────────────────────

try:   # Python 3.14+: Codex compresses older rollouts to .jsonl.zst
    from compression import zstd as _zstd
    _zstd_open = _zstd.open
except ImportError:
    _zstd_open = None


def zst_unreadable():
    """Compressed rollouts that this Python cannot read (needs 3.14+); surfaced as a warning."""
    if _zstd_open:
        return 0
    home = codex_home()
    return len(glob.glob(os.path.join(home, 'sessions', '*', '*', '*', 'rollout-*.jsonl.zst')) +
               glob.glob(os.path.join(home, 'archived_sessions', 'rollout-*.jsonl.zst')))


def codex_home():
    return os.path.expanduser(os.environ.get('CODEX_HOME') or os.path.join('~', '.codex'))


def codex_sources():
    home = codex_home()
    dated = []
    day = os.path.join(home, 'sessions', '[0-9][0-9][0-9][0-9]', '[0-9][0-9]', '[0-9][0-9]')
    for pat in ('rollout-*.jsonl', 'rollout-*.jsonl.zst'):
        dated += glob.glob(os.path.join(day, pat))
    archived = glob.glob(os.path.join(home, 'archived_sessions', 'rollout-*.jsonl')) + \
        glob.glob(os.path.join(home, 'archived_sessions', 'rollout-*.jsonl.zst'))
    seen, out = set(), []
    for p in sorted(dated) + sorted(archived):
        b = os.path.basename(p)
        if b.endswith('.zst'):
            if not _zstd_open:
                continue
            b = b[:-4]
        if b in seen:
            continue
        seen.add(b)
        out.append(p)
    return out


_CODEX_FC = re.compile(rb'"payload":\s*\{\s*"type":\s*"function_call(_output)?"')
_CODEX_KEEP = (b'"session_meta"', b'"turn_context"', b'"thread_settings_applied"', b'"token_usage_record"',
               b'"token_count"', b'"user_message"', b'"assistant"', b'"task_started"', b'"user"')
# Context Codex injects as user messages; never a title.
_CODEX_INJECTED = ('# AGENTS.md', '<environment_context', '<user_instructions', '<INSTRUCTIONS', '<permissions',
                   '<turn_aborted', '<user_shell_command', '<skill', '<subagent', '<system')


def _iso_ms(ts):
    try:
        return datetime.datetime.fromisoformat(ts.replace('Z', '+00:00')).timestamp() * 1000
    except (AttributeError, ValueError):
        return None


def _valid_usage(u):
    if not isinstance(u, dict):
        return False
    vals = [u.get(k) for k in ('input_tokens', 'cached_input_tokens', 'cache_write_input_tokens',
                               'output_tokens', 'reasoning_output_tokens')]
    ok = lambda v: isinstance(v, (int, float)) and math.isfinite(v) and v >= 0
    return any(ok(v) for v in vals) and all(v is None or ok(v) for v in vals)


def parse_codex_file(path):
    """{sid, parent, cwd, fork, title, branch, calls:[[key, ts, model, in, out, cw, cr, speed, estimated]], spawns, headless}.

    spawns: [[tool, startTs, endTs|None]] for shell calls that start another agent; headless: a `codex exec` run."""
    sid = re.sub(r'\.jsonl(\.zst)?$', '', os.path.basename(path))
    cwd, fork, model_s, tier, title = None, '', None, 'default', ''
    branch = None            # git branch recorded in session_meta (session-level for Codex)
    spawns, pend_spawn, headless = [], {}, False
    parent = ''              # subagent threads fold into the thread that spawned them
    replay = None            # {'start', 'last', 'active'}
    prev_identity = prev_cum = None
    prev = [0, 0, 0, 0, 0]
    has_record = False
    pend_user = pend_out = 0
    est_n = 0
    calls = []
    line_no = 0

    def is_replay(ts):
        nonlocal replay
        if not replay or not replay['active'] or not ts:
            return False
        t = _iso_ms(ts)
        if t is None:
            return False
        if t < replay['start']:
            return True
        if t - replay['start'] > 5000:
            replay['active'] = False
            return False
        if t < replay['last']:
            return True
        if t - replay['last'] > 1000:
            replay['active'] = False
            return False
        replay['last'] = t
        return True

    def account(e, u, key):
        nonlocal pend_user, pend_out
        inp = u.get('input_tokens') or 0
        cached = u.get('cached_input_tokens') or 0
        cwt = u.get('cache_write_input_tokens') or 0
        out = u.get('output_tokens') or 0
        reas = u.get('reasoning_output_tokens') or 0
        if inp + cached + out + reas == 0:
            return
        unc = max(0, inp - cached)
        cw_in = max(0, min(cwt, unc))
        p = e.get('payload') or {}
        info = p.get('info') if isinstance(p.get('info'), dict) else {}
        model = next((v for v in (p.get('model'), p.get('model_name'), info.get('model'), info.get('model_name'), model_s)
                      if isinstance(v, str) and v), 'gpt-5')
        billed_cw = cw_in if cw_in > 0 and is_cache_write_explicit(pricing_model_at(model, e.get('timestamp'))) else 0
        speed = 'fast' if tier == 'priority' else ('flex' if tier == 'flex' else 'standard')
        calls.append([key, e.get('timestamp') or '', model, unc - billed_cw, out, billed_cw, cached, speed, 0])
        pend_user = pend_out = 0

    windows, stopped, limit_hits = {}, set(), []
    try:
        f = _zstd_open(path, 'rb') if path.endswith('.zst') else open(path, 'rb')
    except (OSError, TypeError):
        return None
    with f:
        for raw in f:
            line_no += 1
            fcm = _CODEX_FC.search(raw) if b'"function_call' in raw else None
            if fcm:
                # Shell calls that start another agent: only the call id and times are needed, outputs can be huge.
                if fcm.group(1):
                    if pend_spawn:
                        mi = re.search(rb'"call_id"\s*:\s*"([^"]+)"', raw)
                        mt = re.search(rb'"timestamp"\s*:\s*"([^"]+)"', raw)
                        for rec in pend_spawn.pop(mi.group(1).decode() if mi else '', ()):
                            rec[2] = mt.group(1).decode() if mt else None
                    continue
                if re.search(rb'agy|codex|claude|gemini', raw):
                    try:
                        fc = json.loads(raw)
                        fp = fc.get('payload') or {}
                        arg = json.loads(fp.get('arguments') or '{}') if fp.get('type') == 'function_call' else {}
                    except (ValueError, TypeError, AttributeError):
                        arg = {}
                    km = (arg.get('cmd') or arg.get('command') or '') if isinstance(arg, dict) else ''
                    for tool in spawn_tools(' '.join(map(str, km)) if isinstance(km, list) else str(km)):
                        rec = [tool, fc.get('timestamp') or '', None]
                        spawns.append(rec)
                        pend_spawn.setdefault(str(fp.get('call_id') or ''), []).append(rec)
                continue
            if not any(k in raw for k in _CODEX_KEEP):
                continue
            try:
                e = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(e, dict):
                continue
            typ = e.get('type')
            p = e.get('payload') if isinstance(e.get('payload'), dict) else {}
            ptype = p.get('type')
            ts = e.get('timestamp')
            if typ == 'session_meta':
                sid = p.get('id') or p.get('session_id') or sid
                if isinstance(p.get('cwd'), str) and p['cwd']:
                    cwd = p['cwd']
                # the Codex app's bundled CLI marks `codex exec` runs with source "exec", not originator "codex_exec"
                if p.get('originator') == 'codex_exec' or p.get('source') == 'exec':
                    headless = True
                git = p.get('git') if isinstance(p.get('git'), dict) else {}
                if isinstance(git.get('branch'), str) and git['branch'].strip() and git['branch'].strip() != 'HEAD':
                    branch = git['branch'].strip()
                src = p.get('source') if isinstance(p.get('source'), dict) else {}
                spawn = ((src.get('subagent') or {}) if isinstance(src.get('subagent'), dict) else {}).get('thread_spawn') or {}
                spawn_parent = spawn.get('parent_thread_id') if isinstance(spawn, dict) else ''
                fork = p.get('forked_from_id') or p.get('parent_thread_id') or spawn_parent or ''
                if spawn_parent or p.get('thread_source') == 'subagent':
                    parent = spawn_parent or p.get('parent_thread_id') or ''
                if fork and ts:
                    t = _iso_ms(ts)
                    replay = {'start': t, 'last': t, 'active': True} if t is not None else None
                    prev_identity = None
                if isinstance(p.get('model'), str):
                    model_s = p['model']
                continue
            replaying = is_replay(ts)
            # how far each rate-limit window was used (the highest reading of the window is the last one seen)
            rl = p.get('rate_limits') if ptype == 'token_count' else None
            if isinstance(rl, dict):
                for w in (rl.get('primary'), rl.get('secondary')):
                    if not isinstance(w, dict):
                        continue
                    used, reset, minutes = w.get('used_percent'), w.get('resets_at'), w.get('window_minutes')
                    if not all(isinstance(x, (int, float)) for x in (used, reset, minutes)):
                        continue
                    k = '%d:%d' % (minutes, reset // 900)
                    if used > windows.get(k, [0, -1])[1]:
                        windows[k] = [int(reset), used]
                    if used >= 100 and not replaying and ts and k not in stopped:
                        stopped.add(k)
                        limit_hits.append(ts)
            if typ == 'turn_context' and isinstance(p.get('model'), str):
                model_s = p['model']
                continue
            if typ == 'event_msg' and ptype == 'thread_settings_applied':
                tier = p.get('serviceTier') or 'default'
                continue
            if replaying and ptype in ('task_started', 'task_complete', 'message'):
                continue
            if replaying and typ == 'event_msg' and ptype == 'token_count':
                info = p.get('info')
                if isinstance(info, dict):
                    tot = info.get('total_token_usage')
                    rep = isinstance(tot, dict) and isinstance(tot.get('total_tokens'), (int, float)) and tot['total_tokens'] >= 0
                    if rep:
                        prev_identity = json.dumps(info, separators=(',', ':'))
                    if isinstance(tot, dict):
                        prev_cum = (tot.get('total_tokens') or 0) if rep else None
                        prev = [tot.get('input_tokens') or 0, tot.get('cached_input_tokens') or 0,
                                tot.get('cache_write_input_tokens') or 0, tot.get('output_tokens') or 0,
                                tot.get('reasoning_output_tokens') or 0]
                    else:
                        prev_cum = None
                pend_user = pend_out = 0
                continue
            if replaying and typ == 'token_usage_record':
                continue
            if typ == 'event_msg' and ptype == 'user_message':
                msg = p.get('message')
                if isinstance(msg, str):
                    pend_user += len(msg)
                    if not title and msg.strip():
                        title = msg.strip()[:200]
                continue
            if typ == 'response_item' and ptype == 'message' and p.get('role') == 'user':
                if not title and not replaying:
                    c = p.get('content')
                    txt = ' '.join(b.get('text') or '' for b in c if isinstance(b, dict)) if isinstance(c, list) else ''
                    txt = txt.strip()
                    if txt and not txt.startswith(_CODEX_INJECTED):
                        title = txt[:200]
                continue
            if typ == 'response_item' and ptype == 'message' and p.get('role') == 'assistant':
                c = p.get('content')
                if isinstance(c, list):
                    pend_out += sum(len(b.get('text') or '') for b in c if isinstance(b, dict)
                                    and b.get('type') in ('output_text', 'text'))
                continue
            if typ == 'token_usage_record':
                u = p.get('usage')
                if not _valid_usage(u):
                    continue
                has_record = True
                rid = p.get('response_id')
                key = 'codex:%s:response:%s' % (fork or sid, rid) if isinstance(rid, str) and rid \
                    else 'codex:usage-record:%s:%d' % (path, line_no)
                account(e, u, key)
                continue
            if typ == 'event_msg' and ptype == 'token_count':
                if has_record:
                    continue
                info = p.get('info')
                if not isinstance(info, dict):
                    if pend_out == 0 and pend_user == 0:
                        continue
                    ei, eo = math.ceil(pend_user / 4), math.ceil(pend_out / 4)
                    if ei == 0 and eo == 0:
                        continue
                    speed = 'fast' if tier == 'priority' else 'standard'
                    calls.append(['codex:%s:%s:est%d' % (sid, ts or '', est_n), ts or '', model_s or 'gpt-5',
                                  ei, eo, 0, 0, speed, 1])
                    est_n += 1
                    pend_user = pend_out = 0
                    continue
                tot = info.get('total_token_usage') if isinstance(info.get('total_token_usage'), dict) else None
                cum = (tot or {}).get('total_tokens') or 0
                rep = tot is not None and isinstance(tot.get('total_tokens'), (int, float)) and tot['total_tokens'] >= 0
                ident = json.dumps(info, separators=(',', ':'))
                if ident == prev_identity:
                    continue
                prev_identity = ident
                if rep and prev_cum is not None and cum == prev_cum:
                    continue
                prev_cum = cum if rep else None
                last = info.get('last_token_usage') if isinstance(info.get('last_token_usage'), dict) else None
                if last:
                    u = {k: last.get(k) or 0 for k in ('input_tokens', 'cached_input_tokens', 'cache_write_input_tokens',
                                                       'output_tokens', 'reasoning_output_tokens')}
                elif cum > 0 and tot:
                    u = {'input_tokens': (tot.get('input_tokens') or 0) - prev[0],
                         'cached_input_tokens': (tot.get('cached_input_tokens') or 0) - prev[1],
                         'cache_write_input_tokens': (tot.get('cache_write_input_tokens') or 0) - prev[2],
                         'output_tokens': (tot.get('output_tokens') or 0) - prev[3],
                         'reasoning_output_tokens': (tot.get('reasoning_output_tokens') or 0) - prev[4]}
                else:
                    u = {}
                if tot:
                    prev = [tot.get('input_tokens') or 0, tot.get('cached_input_tokens') or 0,
                            tot.get('cache_write_input_tokens') or 0, tot.get('output_tokens') or 0,
                            tot.get('reasoning_output_tokens') or 0]
                key = 'codex:%s:%s:%s:%s:%s:%s' % (fork or sid, cum, (tot or {}).get('input_tokens') or 0,
                                                  (tot or {}).get('cached_input_tokens') or 0,
                                                  (tot or {}).get('output_tokens') or 0,
                                                  (tot or {}).get('reasoning_output_tokens') or 0) \
                    if rep else 'codex:record:%s:%d' % (path, line_no)
                account(e, u, key)
    out = {'sid': sid, 'parent': parent, 'cwd': cwd, 'fork': fork, 'title': title, 'calls': calls, 'branch': branch}
    if spawns:
        out['spawns'] = spawns
    if headless:
        out['headless'] = True
    if windows:
        out['windows'] = windows
    if limit_hits:
        out['limitHits'] = limit_hits
    return out


# ── Ledger ─────────────────────────────────────────────────────────────────

# ── Antigravity (CodeBurn src/providers/antigravity.ts, SQLite path) ───────────────────────────────────────
# Conversations are SQLite files whose gen_metadata rows carry exa.codeium_common_pb.ModelUsageStats.
# The legacy .pb conversations need an RPC to the running Antigravity language server; that is not done here
# (no connection to another app's local server). Their history is covered by the one-time CodeBurn import.

def antigravity_roots():
    g = os.environ.get('TOKEN_COUNTER_GEMINI_DIR') or os.path.join(os.path.expanduser('~'), '.gemini')
    return [(os.path.join(g, 'antigravity', 'conversations'), 'antigravity'),
            (os.path.join(g, 'antigravity-cli', 'conversations'), 'antigravity-cli'),
            (os.path.join(g, 'antigravity-ide', 'conversations'), 'antigravity-ide')]


def antigravity_sources():
    out = []
    for d, proj in antigravity_roots():
        try:
            names = sorted(os.listdir(d))
        except OSError:
            continue
        for n in names:
            pth = os.path.join(d, n)
            if n.lower().endswith('.db') and os.path.isfile(pth):
                out.append((pth, proj))
    return out


def _pb_varint(b, i):
    v = shift = 0
    while i < len(b):
        x = b[i]
        i += 1
        v |= (x & 0x7f) << shift
        if not x & 0x80:
            return v, i
        shift += 7
        if shift > 70:
            return None
    return None


def _pb_fields(b):
    """[(number, varint or None, bytes or None)]; stops at the first malformed field, like CodeBurn."""
    out, i = [], 0
    while i < len(b):
        k = _pb_varint(b, i)
        if not k:
            break
        key, i = k
        num, wt = key >> 3, key & 7
        if num <= 0:
            break
        if wt == 0:
            v = _pb_varint(b, i)
            if not v:
                break
            out.append((num, v[0], None))
            i = v[1]
        elif wt == 1 or wt == 5:
            n = 8 if wt == 1 else 4
            if i + n > len(b):
                break
            out.append((num, None, b[i:i + n]))
            i += n
        elif wt == 2:
            ln = _pb_varint(b, i)
            if not ln:
                break
            n, i = ln
            if i + n > len(b):
                break
            out.append((num, None, b[i:i + n]))
            i += n
        else:
            break
    return out


def _pb_first(fields, num):
    return next((f for f in fields if f[0] == num), None)


def _pb_text(f):
    if not f or not f[2]:
        return None
    t = f[2].decode('utf-8', 'replace')
    return None if (not t or re.search('[\x00-\x08\x0e-\x1f\x7f�]', t)) else t


def _pb_int(f):
    return f[1] if f and f[1] is not None and f[1] > 0 else 0


def _pb_bytes(f):
    return f[2] if f and f[2] is not None else b''


# app 2.19 writes only a placeholder enum; ids from its model catalog (CodeBurn, 6 Oct 2026) — flagged estimated
AG_PLACEHOLDER = {
    'MODEL_PLACEHOLDER_M16': 'gemini-3.1-pro-high', 'MODEL_PLACEHOLDER_M37': 'gemini-3.1-pro-high',
    'MODEL_PLACEHOLDER_M36': 'gemini-3.1-pro-low', 'MODEL_PLACEHOLDER_M84': 'gemini-3.5-flash-high',
    'MODEL_PLACEHOLDER_M18': 'gemini-3-flash', 'MODEL_PLACEHOLDER_M318': 'gemini-3.8-flash-high',
    'MODEL_PLACEHOLDER_M319': 'gemini-3.8-flash-medium', 'MODEL_PLACEHOLDER_M320': 'gemini-3.8-flash-low',
    'MODEL_PLACEHOLDER_M35': 'claude-sonnet-4-6', 'MODEL_PLACEHOLDER_M26': 'claude-opus-4-6-thinking',
}
AG_PRICING_ALIASES = {'gemini-pro': 'gemini-3.1-pro', 'gemini-3-flash-a': 'gemini-3-flash-preview',
                      'gemini-3-flash-d': 'gemini-3-flash-preview'}


def _ag_canonical(key, display):
    if display:
        low = display.lower()
        g4 = re.search(r'gemini 4 (neon|carbon|hydrogen|argon)\b(?:.*\b(xhigh|extra|high|medium|low)\b)?', low)
        if g4:   # "Gemini 4 Neon (High)" -> gemini-4-neon-high (agy models kimlikleri)
            lvl = {'extra': 'xhigh'}.get(g4.group(2), g4.group(2))
            return 'gemini-4-%s%s' % (g4.group(1), '-' + lvl if lvl else '')
        for name, tag in (('3.5 flash', 'gemini-3.5-flash'), ('3.1 pro', 'gemini-3.1-pro')):
            if name in low:
                for lvl in (('high', 'medium', 'low') if tag.endswith('flash') else ('high', 'low')):
                    if lvl in low:
                        return '%s-%s' % (tag, lvl)
                return tag
        if '3.1 flash' in low:
            return 'gemini-3.1-flash-image' if 'image' in low else 'gemini-3.1-flash-lite' if 'lite' in low else 'gemini-3.1-flash'
        if '3 flash' in low:
            return 'gemini-3-flash'
        if '3 pro' in low:
            return 'gemini-3-pro'
    return 'unknown' if (not key or key.startswith('MODEL_PLACEHOLDER_')) else key


def ag_pricing_model(model):
    if not model:
        return 'unknown'
    m = re.sub(r'-(xhigh|high|medium|low|agent)$', '', model)
    return AG_PRICING_ALIASES.get(m, m)


def _pb_time_iso(f):
    if not f:
        return None
    t = _pb_text(f)
    if t:
        ms = _iso_ms(t)
        if ms:
            return datetime.datetime.fromtimestamp(ms / 1000, datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.%f')[:-3] + 'Z'
    ms = None
    if f[2] is not None:
        tf = _pb_fields(f[2])
        sec = _pb_first(tf, 1)
        if sec and sec[1] is not None:
            nanos = (_pb_first(tf, 2) or (0, 0, None))[1] or 0
            ms = sec[1] * 1000 + nanos // 1000000
    elif f[1] is not None:
        ms = f[1] * 1000 if f[1] < 1e12 else f[1]
    if ms and ms > 0:
        return datetime.datetime.fromtimestamp(ms / 1000, datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.%f')[:-3] + 'Z'
    return None


def _ag_open(path):
    import sqlite3
    return sqlite3.connect('file:%s?mode=ro' % path.replace('?', '%3f'), uri=True, timeout=2)


def parse_antigravity_file(path):
    """{'calls': [[key, ts|None, model, input, output(+thinking), cacheWrite, cacheRead, estimated]], 'workspace'}."""
    cascade = os.path.basename(path).rsplit('.', 1)[0]
    try:
        db = _ag_open(path)
    except Exception:
        return None
    try:
        rows = db.execute('SELECT idx, data FROM gen_metadata ORDER BY idx').fetchall()
        steps = {}
        try:
            for idx, meta in db.execute('SELECT idx, metadata FROM steps ORDER BY idx'):
                steps[idx] = meta
        except Exception:
            pass
        workspace = None
        try:
            blob = b' '.join(bytes(r[0]) if not isinstance(r[0], str) else r[0].encode() for r in
                             db.execute('SELECT data FROM trajectory_metadata_blob'))
            m = re.search(rb'file:///[^\x00-\x1f\x7f"\'\s]+', blob)
            if m:
                from urllib.parse import unquote
                workspace = unquote(m.group(0)[7:].decode('utf-8', 'replace'))
        except Exception:
            pass
    except Exception:
        db.close()
        return None
    db.close()
    calls, seen = [], set()
    for idx, data in rows:
        raw = data.encode() if isinstance(data, str) else bytes(data or b'')
        root = _pb_fields(raw)
        chat = _pb_fields(_pb_bytes(_pb_first(root, 1)))
        usage = _pb_fields(_pb_bytes(_pb_first(chat, 4)))
        if not usage:
            continue
        inp = _pb_int(_pb_first(usage, 2))
        out_total = _pb_int(_pb_first(usage, 3))
        cw = _pb_int(_pb_first(usage, 4))
        cr = _pb_int(_pb_first(usage, 5))
        think = _pb_int(_pb_first(usage, 9))
        resp = _pb_int(_pb_first(usage, 10))
        if resp == 0 and think == 0:
            resp = out_total
        elif out_total > 0 and resp + think != out_total and out_total - think >= 0:
            resp = out_total - think
        if inp == 0 and out_total == 0:
            continue
        rid = _pb_text(_pb_first(usage, 11))
        rid = rid if rid and not re.search(r'\s', rid) else str(idx)
        key = 'antigravity:%s:%s' % (cascade, rid)
        if key in seen:
            continue
        seen.add(key)
        attrs = {}
        for f in chat:
            if f[0] == 20:
                pf = _pb_fields(_pb_bytes(f))
                k, v = _pb_text(_pb_first(pf, 1)), _pb_text(_pb_first(pf, 2))
                if k and v:
                    attrs[k] = v
        display = _pb_text(_pb_first(chat, 21))
        ph = AG_PLACEHOLDER.get(attrs.get('model_enum') or '')
        if not display and ph:
            model, est = ph, 1
        else:
            model, est = _ag_canonical(_pb_text(_pb_first(chat, 19)) or attrs.get('model_enum') or display or 'unknown', display), 0
        ts = _pb_time_iso(_pb_first(_pb_fields(_pb_bytes(_pb_first(chat, 9))), 4))
        if not ts:
            idxs = []
            for f in root:
                if f[0] == 2 and f[2] is not None:
                    j = 0
                    while j < len(f[2]):
                        v = _pb_varint(f[2], j)
                        if not v:
                            break
                        idxs.append(v[0])
                        j = v[1]
            first = steps.get(idxs[0]) if idxs else None
            if first:
                fb = first.encode() if isinstance(first, str) else bytes(first)
                ts = _pb_time_iso(_pb_first(_pb_fields(fb), 1))
        calls.append([key, ts, model, inp, resp + think, cw, cr, est])
    return {'calls': calls, 'workspace': workspace}


def antigravity_titles():
    out = {}
    for d, _ in antigravity_roots():
        pth = os.path.join(os.path.dirname(d), 'conversation_summaries.db')
        if not os.path.isfile(pth):
            continue
        try:
            db = _ag_open(pth)
            for cid, title in db.execute('SELECT conversation_id, title FROM conversation_summaries'):
                if cid and title:
                    out[cid] = title
            db.close()
        except Exception:
            pass
    return out


def _sig(path):
    try:
        st = os.stat(path)
    except OSError:
        return None
    return [st.st_size, st.st_mtime_ns]


def local_day(ts):
    t = _iso_ms(ts)
    if t is None:
        return None
    return datetime.datetime.fromtimestamp(t / 1000).strftime('%Y-%m-%d')


def local_hour(ts):
    t = _iso_ms(ts)
    return None if t is None else datetime.datetime.fromtimestamp(t / 1000).hour


AG_IDLE_MS = 30 * 60 * 1000


def active_ms(times):
    """Active time from call times alone (Antigravity keeps no prompt times): gaps of up to 30 min between calls
    count, a longer gap is a break (the 30 min task limit sohbet-ozet uses)."""
    t = sorted(set(times))
    return int(sum(b - a for a, b in zip(t, t[1:]) if b - a <= AG_IDLE_MS))


SPAWN_GRACE_MS = 5000
SPAWN_BG_MS = 120 * 1000          # a background command returns at once; its agent starts within this
SPAWN_FALLBACK_MS = 30 * 60 * 1000


def link_spawned(sessions, spawns, heads):
    """sessions[child]['parent'] = the conversation whose shell call started a headless child (claude -p / SDK,
    codex exec, agy CLI). Match: same tool, the child's first call inside the command's run (plus a short grace;
    a background command counts for 2 min), the latest such command wins. Otherwise the latest command of that
    tool in the same project within 30 min before it (a lane that waited for limits). No match: stays on its own."""
    by_tool = {}
    for psid, (tool, s, e) in spawns:
        a = _iso_ms(s)
        if a is None or psid not in sessions:
            continue
        b = _iso_ms(e) if e else None
        by_tool.setdefault(tool, []).append((a, max(b or a, a + SPAWN_BG_MS), psid))
    for csid, tool in heads.items():
        c = sessions.get(csid)
        cs = _iso_ms(c['start']) if c else None
        if cs is None:
            continue
        best = near = None
        for a, b, psid in by_tool.get(tool, ()):
            if psid == csid or sessions[psid].get('parent') == csid:
                continue
            rank = (a, sessions[psid].get('forkOf') is None)
            if a - SPAWN_GRACE_MS <= cs <= b + SPAWN_GRACE_MS:
                if best is None or rank > best[0]:
                    best = (rank, psid)
            elif a <= cs <= a + SPAWN_FALLBACK_MS and sessions[psid]['project'] == c['project']:
                if near is None or rank > near[0]:
                    near = (rank, psid)
        hit = best or near
        if hit:
            c['parent'] = hit[1]


LIMIT_WINDOW_MS = 5 * 3600 * 1000


LONG_CONTEXT = 200_000   # tokens sent with one request; above this a conversation is "long"


def claude_limit_estimate(calls, hits, now_ms):
    """How full the Claude 5-hour window is, estimated (Claude records no percentage locally): the API-equivalent
    spend in the 5 hours before each past "session limit" stop is what the window held; the median of those is the
    limit. The current window starts at the later of now-5h and the last stop (the window started over then).
    None with fewer than 3 stops. calls: [(ms, usd)], hits: [ms]."""
    calls = sorted(calls)
    hits = sorted(set(hits))
    full = []
    for h in hits:
        spent = sum(c for t, c in calls if h - LIMIT_WINDOW_MS <= t <= h)
        if spent > 0:
            full.append(spent)
    if len(full) < 3:
        return None
    full.sort()
    limit = full[len(full) // 2]
    last_stop = max([h for h in hits if now_ms - LIMIT_WINDOW_MS < h <= now_ms], default=None)
    start = last_stop if last_stop is not None else now_ms - LIMIT_WINDOW_MS
    current = sum(c for t, c in calls if start <= t <= now_ms)
    # Finished windows of the last two weeks: a window opens with the first call after the previous one closed.
    past, opened, spent = [], None, 0.0
    for t, c in calls + [(now_ms + 2 * LIMIT_WINDOW_MS, 0)]:
        if opened is None or t >= opened + LIMIT_WINDOW_MS:
            if opened is not None and now_ms - 14 * 86400000 <= opened <= now_ms - LIMIT_WINDOW_MS:
                past.append([int((opened + LIMIT_WINDOW_MS) / 1000), round(min(100.0, 100.0 * spent / limit), 1)])
            opened, spent = t, 0.0
        spent += c
    return {'past': past, 'usedPercent': round(min(100.0, 100.0 * current / limit), 1), 'limitUSD': round(limit, 2),
            'currentUSD': round(current, 2), 'stops': len(full),
            # a window that started over at a stop resets 5 h after the stop at the latest; otherwise unknown
            'resetsAt': int((last_stop + LIMIT_WINDOW_MS) / 1000) if last_stop is not None else None}


def build(cache, project_of, hourly=None, limit_est=None, signals=None):
    """Returns (rows, sessions, warnings).

    cache: dict persisted by the caller ({'v', 'files': {path: {'sig', 'data'}}}); updated in place.
    project_of(cwd, fallback) -> project name shown in the app.
    rows: [day, tool, model, project, sessionId, calls, input, output, cacheWrite, cacheRead, costUSD, unpricedCalls,
           compressed, branch]  (compressed = 1 when read from a Codex .jsonl.zst, which CodeBurn's fresh parse skips;
           branch = git branch of the call, '' when unknown or the tool records none)
    sessions: {sessionId: {tool, project, title, start, end, forkOf?, parent? (session whose command started it), activeMs? (Antigravity),
      continues? (Claude sessions compacted into this one by the app: the UI folds them in)}}
    hourly: optional dict filled with today's calls by local hour (same dedup and day rules as rows; a call counts in
            the hour of its own timestamp, inside the day its row belongs to):
            {'day': 'YYYY-MM-DD', 'rows': [[hour, tool, model, calls, input, output, cacheWrite, cacheRead, cost, compressed]]}
    """
    version = _code_version()
    if cache.get('v') != version:
        # Code or prices changed: re-parse what is on disk, but keep the parsed history of files that are gone. Entries
        # in another data format cannot be read here; they are set aside, not dropped (often the only copy).
        gone = {p: e for p, e in {**(cache.get('unread') or {}), **(cache.get('files') or {})}.items() if not os.path.exists(p)}
        unread = {p: e for p, e in gone.items() if e.get('fmt') != LEDGER_FORMAT}
        cache.clear()
        cache['v'] = version
        cache['files'] = {p: e for p, e in gone.items() if p not in unread}
        if unread:
            cache['unread'] = unread
    files = cache['files']
    alive = set()
    buckets, sessions = {}, {}
    seen = set()
    unpriced = set()

    def get(path, parser, kind, extra=None):
        alive.add(path)
        sig = _sig(path)
        if sig is None:
            return None
        hit = files.get(path)
        if hit and hit['sig'] == sig:
            return hit['data']
        data = parser(path)
        if data is not None:
            if extra:
                data.update(extra)
            files[path] = {'sig': sig, 'kind': kind, 'fmt': LEDGER_FORMAT, 'data': data}
        return data

    today = datetime.date.today().isoformat()
    hours = {}
    spawns = []          # (parent session, [tool, startTs, endTs])
    claude_calls, claude_hits = [], []   # (ms, usd) and limit-stop times, for the Claude 5-hour estimate
    heads = {}           # headless session -> spawn tool that starts it
    ag_times = {}        # Antigravity session -> call times (ms), for its active time
    long_calls = {}      # (day, tool, session) -> [calls, usd] sent with more than LONG_CONTEXT tokens of context
    stops, windows = [], {}   # limit stops [ms, tool, session, project]; Codex windows {key: [resetsAt, used %]}

    def add(day, tool, model, project, sid, inp, out, cw, cr, cost, z=0, ts=None, branch=None):
        if day == today and hourly is not None:
            h = local_hour(ts) if ts else None
            hb = hours.setdefault((h if h is not None else 0, tool, model, z), [0, 0, 0, 0, 0, 0.0])
            hb[0] += 1; hb[1] += inp; hb[2] += out; hb[3] += cw; hb[4] += cr; hb[5] += cost or 0.0
        k = (day, tool, model, project, sid, z, branch or '')
        b = buckets.get(k)
        if b is None:
            b = buckets[k] = [0, 0, 0, 0, 0, 0.0, 0]
        b[0] += 1
        b[1] += inp
        b[2] += out
        b[3] += cw
        b[4] += cr
        if inp + cw + cr > LONG_CONTEXT and cost:
            lc = long_calls.setdefault((day, tool, sid), [0, 0.0])
            lc[0] += 1
            lc[1] += cost
        if cost is None:
            b[6] += 1
            unpriced.add(model)
        else:
            b[5] += cost

    def touch(sid, tool, project, title, ts):
        s = sessions.get(sid)
        if s is None:
            s = sessions[sid] = {'tool': tool, 'project': project, 'title': title, 'start': ts, 'end': ts}
        if title and not s['title']:
            s['title'] = title
        if ts and (not s['start'] or ts < s['start']):
            s['start'] = ts
        if ts and (not s['end'] or ts > s['end']):
            s['end'] = ts

    claude_files = [(path, slug) for proj_dir, slug in claude_sources() for path in collect_jsonl_files(proj_dir)]
    live = {p for p, _ in claude_files}
    # Transcripts deleted from disk (Claude Code prunes old ones) keep counting, like CodeBurn's day cache.
    claude_files += [(p, (e['data'] or {}).get('slug') or '') for p, e in sorted(files.items())
                     if e.get('kind') == 'claude' and p not in live and not os.path.exists(p)]
    for path, slug in claude_files:
        data = get(path, parse_claude_file, 'claude', {'slug': slug}) if path in live else files[path]['data']
        if path not in live:
            alive.add(path)
        if not data:
            continue
        sid = claude_session_id(path)
        project = project_of(data.get('cwd'), data.get('slug') or slug)
        is_sub = sid != os.path.basename(path)[:-len('.jsonl')]
        fork_of = data.get('forkOf')
        copied = set(data.get('copied') or ()) if fork_of else set()
        tbr = data.get('branches') or []
        for ti, turn in enumerate(data['turns']):
            branch = tbr[ti] if ti < len(tbr) else None
            kept = []
            for c in turn:
                if c[0] in seen:
                    continue
                seen.add(c[0])
                if c[2] is not None:
                    kept.append(c)
            if not kept or not kept[0][1]:
                continue
            day = local_day(kept[0][1])
            if day is None:
                continue
            # the copied history of a fork belongs to the conversation it was forked from (whichever file is read first)
            tsid = fork_of if kept[0][0] in copied else sid
            for c in kept:
                key, ts, model, inp, out, cw, cw1h, cr, web, speed = c
                cost = call_cost(model, 'claude', inp, out, cw, cr, web, speed, cw1h)
                add(day, 'claude', model, project, tsid, inp, out, cw, cr, cost, 0, ts if local_day(ts) == day else kept[0][1],
                    branch)
                if limit_est is not None and cost:
                    t_ms = _iso_ms(ts)
                    if t_ms is not None:
                        claude_calls.append((t_ms, cost))
            touch(tsid, 'claude', project, '' if (is_sub or tsid != sid) else data.get('title'), kept[0][1])
            touch(tsid, 'claude', project, '', kept[-1][1])
        if fork_of and sid in sessions:
            sessions[sid]['forkOf'] = fork_of
        if data.get('continues') and not is_sub and sid in sessions:
            sessions[sid]['continues'] = data['continues']
        spawns.extend((sid, r) for r in data.get('spawns') or ())
        if data.get('headless') and not is_sub:
            heads[sid] = 'claude'
        for ms in (_iso_ms(x) for x in data.get('limitHits') or ()):
            if ms is not None:
                claude_hits.append(ms)
                stops.append([int(ms), 'claude', sid, project])

    codex_files = codex_sources()
    live = set(codex_files)
    codex_files += [p for p, e in sorted(files.items())
                    if e.get('kind') == 'codex' and p not in live and not os.path.exists(p)]
    for path in codex_files:
        if path in live:
            data = get(path, parse_codex_file, 'codex')
        else:
            alive.add(path)
            data = files[path]['data']
        if not data:
            continue
        sid = data.get('parent') or data['sid']
        z = 1 if path.endswith('.zst') else 0
        project = project_of(data.get('cwd'), 'codex')
        for c in data['calls']:
            key, ts, model, inp, out, cw, cr, speed, est = c
            if key in seen:
                continue
            seen.add(key)
            day = local_day(ts)
            if day is None:
                continue
            cost = call_cost(pricing_model_at(model, ts), 'codex', inp, out, cw, cr, 0, speed, 0)
            add(day, 'codex', model, project, sid, inp, out, cw, cr, cost, z, ts, data.get('branch'))
            touch(sid, 'codex', project, '' if data.get('parent') else data.get('title'), ts)
        spawns.extend((sid, r) for r in data.get('spawns') or ())
        if data.get('headless') and not data.get('parent'):
            heads[sid] = 'codex'
        stops.extend([int(ms), 'codex', sid, project] for ms in (_iso_ms(x) for x in data.get('limitHits') or ())
                     if ms is not None)
        for k, w in (data.get('windows') or {}).items():
            if w[1] > windows.get(k, [0, -1])[1]:
                windows[k] = w

    ag_files = antigravity_sources()
    live = {p for p, _ in ag_files}
    ag_files += [(p, (e['data'] or {}).get('root') or 'antigravity') for p, e in sorted(files.items())
                 if e.get('kind') == 'antigravity' and p not in live and not os.path.exists(p)]
    ag_titles = antigravity_titles() if ag_files else {}
    for path, root in ag_files:
        if path in live:
            prior = {c[0]: c[1] for c in ((files.get(path) or {}).get('data') or {}).get('calls') or [] if c[1]}
            data = get(path, parse_antigravity_file, 'antigravity', {'root': root})
            if data:
                # CodeBurn keeps a call's first-seen time; a call without its own time gets the file time once.
                sig = _sig(path)
                first_seen = datetime.datetime.fromtimestamp(sig[1] / 1e9, datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.000Z') if sig else None
                for c in data['calls']:
                    if not c[1]:
                        c[1] = prior.get(c[0]) or first_seen
        else:
            alive.add(path)
            data = files[path]['data']
        if not data:
            continue
        sid = os.path.basename(path).rsplit('.', 1)[0]
        project = project_of(data.get('workspace'), root)
        for c in data['calls']:
            key, ts, model, inp, out, cw, cr, est = c
            if key in seen or not ts:
                continue
            seen.add(key)
            day = local_day(ts)
            if day is None:
                continue
            cost = call_cost(ag_pricing_model(model), 'antigravity', inp, out, cw, cr, 0, 'standard', 0)
            add(day, 'antigravity', model, project, sid, inp, out, cw, cr, cost, 0, ts)
            touch(sid, 'antigravity', project, ag_titles.get(sid, ''), ts)
            ms = _iso_ms(ts)
            if ms is not None:
                ag_times.setdefault(sid, []).append(ms)
        if root == 'antigravity-cli':
            heads[sid] = 'agy'

    for sid, times in ag_times.items():
        if sid in sessions:
            sessions[sid]['activeMs'] = active_ms(times)
    link_spawned(sessions, spawns, heads)
    if limit_est is not None:
        est = claude_limit_estimate(claude_calls, claude_hits, time.time() * 1000)
        if est:
            limit_est.update(est)

    if signals is not None:
        # one stop per tool and quarter hour: several records note the same one
        seen_stops, kept_stops = set(), []
        for s in sorted(stops):
            k = (s[1], s[0] // 900000)
            if k not in seen_stops:
                seen_stops.add(k)
                kept_stops.append(s)
        signals['stops'] = kept_stops
        signals['long'] = [[k[0], k[1], k[2], v[0], round(v[1], 4)] for k, v in sorted(long_calls.items())]
        signals['windows'] = [{'tool': 'codex', 'minutes': int(k.split(':')[0]), 'resetsAt': w[0], 'usedPercent': w[1]}
                              for k, w in sorted(windows.items()) if w[0] <= time.time()]
    for p in [p for p in files if p not in alive]:   # e.g. renamed to .zst: the new file carries the same keys
        del files[p]
    rows = [[k[0], k[1], k[2], k[3], k[4], b[0], b[1], b[2], b[3], b[4], round(b[5], 6), b[6], k[5], k[6]]
            for k, b in sorted(buckets.items())]
    warnings = sorted(unpriced)
    if hourly is not None:
        hourly['day'] = today
        hourly['rows'] = [[k[0], k[1], k[2], b[0], b[1], b[2], b[3], b[4], round(b[5], 6), k[3]]
                          for k, b in sorted(hours.items())]
    return rows, sessions, warnings
