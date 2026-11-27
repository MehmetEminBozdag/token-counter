"""One-time import of CodeBurn's day history for usage whose raw logs no longer exist.

Claude Code deletes old transcripts, and Codex compresses old rollouts, so some past days can only be recovered
from CodeBurn's own day cache (~/.cache/codeburn/daily-cache.v*.json: per day, per provider, per model calls /
tokens / cost). This module compares that cache with Token Counter's ledger and stores only the shortfall, per
(day, provider, model), in the app data folder. It runs once, on request (`tokencounter.py import-codeburn`);
nothing is recomputed from CodeBurn afterwards and the import never overrides calls Token Counter counted itself.

Two variants are stored because the ledger has two modes: with compressed Codex logs (default) and without
("like CodeBurn"). Row flag 2 = shortfall against the default mode, 3 = shortfall against the CodeBurn mode.
"""
import collections
import datetime
import glob
import json
import os
import re

IMPORT_FILE = 'codeburn-import.json'
KNOWN_TOOLS = ('claude', 'codex', 'antigravity')


def daily_cache_path(explicit=None):
    if explicit:
        return os.path.expanduser(explicit)
    base = os.path.expanduser(os.environ.get('CODEBURN_CACHE_DIR') or '~/.cache/codeburn')
    found = []
    for p in glob.glob(os.path.join(base, 'daily-cache.v*.json')):
        m = re.search(r'\.v(\d+)\.json$', p)
        if m:
            found.append((int(m.group(1)), p))
    return max(found)[1] if found else None


def norm_model(m):
    """CodeBurn stores display names on some days ("Opus 5.5", "GPT-6.1 Sol") and raw ids on others."""
    m = re.sub(r'-\d{8}$', '', m or '')
    a = re.match(r'^(Opus|Sonnet|Haiku|Fable) (\d+)(?:\.(\d+))?$', m)
    if a:
        return 'claude-%s-%s%s' % (a.group(1).lower(), a.group(2), ('-' + a.group(3)) if a.group(3) else '')
    g = re.match(r'^GPT-([\d.]+)(?: (\w+))?$', m)
    if g:
        return 'gpt-%s%s' % (g.group(1), ('-' + g.group(2).lower()) if g.group(2) else '')
    gm = re.match(r'^Gemini ([\d.]+) (\w+)$', m)
    if gm:
        return 'gemini-%s-%s' % (gm.group(1), gm.group(2).lower())
    return m


def ag_key(model):
    """Antigravity model ids grouped as CodeBurn's day cache names them (effort suffix dropped):
    gemini-3.8-flash-high / -n -> gemini-3.8-flash, claude-opus-4-6-thinking -> claude-opus-4-6."""
    return re.sub(r'-(high|medium|low|n|thinking|agent)$', '', norm_model(model))


def _key(tool, model):
    return ag_key(model) if tool == 'antigravity' else norm_model(model)


def shortfall_rows(cache, ledger_rows):
    """Usage rows (ledger format, column 12 = 2 / 3) for what CodeBurn counted beyond the ledger."""
    ours = {2: collections.defaultdict(lambda: [0] * 6), 3: collections.defaultdict(lambda: [0] * 6)}
    for r in ledger_rows:
        k = (r[0], r[1], _key(r[1], r[2]))
        for mode in (2, 3):
            if mode == 3 and r[12]:
                continue
            o = ours[mode][k]
            for i, j in enumerate((5, 6, 7, 8, 9, 10)):
                o[i] += r[j]
    last = cache.get('lastComputedDate') or ''
    out = []
    for day in cache.get('days') or []:
        date = day.get('date') or ''
        if not re.match(r'^\d{4}-\d{2}-\d{2}$', date) or (last and date > last):
            continue
        for prov, pv in (day.get('providers') or {}).items():
            tool = prov if prov in KNOWN_TOOLS else 'other'
            for model, mv in (pv.get('models') or {}).items():
                key = (date, tool, _key(tool, model))
                cb = [mv.get('calls') or 0, mv.get('inputTokens') or 0, mv.get('outputTokens') or 0,
                      mv.get('cacheWriteTokens') or 0, mv.get('cacheReadTokens') or 0, mv.get('cost') or 0.0]
                for mode in (2, 3):
                    o = ours[mode][key] if tool != 'other' else [0] * 6
                    d = [max(0, c - x) for c, x in zip(cb, o)]
                    if d[5] < 0.005 and d[0] == 0:
                        continue
                    sid = 'codeburn:%s:%s' % (date, prov)
                    out.append([date, tool, _key(tool, model) if tool != 'other' else '%s:%s' % (prov, norm_model(model)),
                                'CodeBurn', sid, d[0], d[1], d[2], d[3], d[4], round(d[5], 6), 0, mode])
    return out


def adjust(import_rows, ledger_rows):
    """Import rows made before Token Counter read Antigravity itself kept its whole history as tool 'other'
    (model 'antigravity:<id>'). Turn them into tool 'antigravity' and keep only what the live ledger still lacks
    per (day, model, mode) — e.g. legacy .pb conversations that need the app's RPC."""
    live = collections.defaultdict(lambda: [0] * 6)
    for r in ledger_rows:
        if r[1] == 'antigravity':
            o = live[(r[0], ag_key(r[2]))]
            for i, j in enumerate((5, 6, 7, 8, 9, 10)):
                o[i] += r[j]
    out = []
    for r in import_rows:
        if r[1] == 'other' and str(r[2]).startswith('antigravity:'):
            key = ag_key(r[2].split(':', 1)[1])
            o = live.get((r[0], key), [0] * 6)
            d = [max(0, r[j] - o[i]) for i, j in enumerate((5, 6, 7, 8, 9, 10))]
            if d[5] < 0.005 and d[0] == 0:
                continue
            r = [r[0], 'antigravity', key, r[3], r[4], d[0], d[1], d[2], d[3], d[4], round(d[5], 6), r[11], r[12]]
        out.append(r)
    return out


def run(data_dir, ledger_rows, cache_path=None):
    path = daily_cache_path(cache_path)
    if not path or not os.path.isfile(path):
        raise FileNotFoundError('CodeBurn day cache not found')
    with open(path, encoding='utf-8') as f:
        cache = json.load(f)
    rows = shortfall_rows(cache, ledger_rows)
    doc = {
        'source': os.path.basename(path), 'codeburnCacheVersion': cache.get('version'),
        'lastComputedDate': cache.get('lastComputedDate'),
        'importedAt': datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
        'rows': rows,
    }
    os.makedirs(data_dir, mode=0o700, exist_ok=True)
    dest = os.path.join(data_dir, IMPORT_FILE)
    tmp = dest + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(doc, f, separators=(',', ':'))
    os.chmod(tmp, 0o600)
    os.replace(tmp, dest)
    return doc


def load(data_dir):
    try:
        with open(os.path.join(data_dir, IMPORT_FILE), encoding='utf-8') as f:
            doc = json.load(f)
        return doc if isinstance(doc.get('rows'), list) else None
    except (OSError, ValueError):
        return None
