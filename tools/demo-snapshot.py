#!/usr/bin/env python3
"""Turns a real Token Counter snapshot into a shareable demo: the numbers, models and timing stay, every piece of text
that could say who you are or what you work on is replaced with made-up content.

    python3 -I scripts/tokencounter.py snapshot > real.json
    python3 -I tools/demo-snapshot.py real.json > demo.json

Replaced: project names, conversation titles, task prompts, subagent names, git branches, session ids, Orkestra job
names/briefs/reports, config paths. Kept: dates, token counts, costs, model names, tool names, limit windows.
The output is checked at the end: if any replaced input text (or a home-folder path) is still in it, nothing is
written and the exit code is 1. Look at the screenshots anyway before publishing them.
"""
import hashlib
import json
import re
import sys
import uuid

PROJECTS = ['web-store', 'api-gateway', 'mobile-app', 'data-pipeline', 'docs-site', 'infra', 'ml-research', 'cli-tools',
            'design-system', 'billing', 'search', 'analytics', 'auth-service', 'chat-bot', 'game-engine', 'notes-app',
            'firmware', 'video-tools', 'scheduler', 'crm', 'blog', 'browser-ext', 'map-service', 'shop-admin',
            'iot-hub', 'pdf-tools', 'voice-assistant', 'sandbox', 'playground', 'experiments']
TITLES = [
    'Add dark mode to the settings page', 'Fix flaky integration tests', 'Refactor the auth middleware',
    'Speed up the CSV import', 'Write the release notes for v2.3', 'Investigate the memory leak in the worker',
    'Migrate the database to the new schema', 'Add pagination to the orders API', 'Review the landing page copy',
    'Set up CI for the monorepo', 'Port the parser to Rust', 'Add retry with backoff to the HTTP client',
    'Clean up unused dependencies', 'Design the onboarding flow', 'Fix the timezone bug in reports',
    'Add search to the docs site', 'Profile the slow dashboard query', 'Implement webhooks for payments',
    'Upgrade React and fix type errors', 'Write tests for the billing module', 'Plan the caching layer',
    'Add an offline mode to the mobile app', 'Explain the build failure on Windows', 'Harden the file upload endpoint',
    'Add metrics and alerts', 'Translate the UI to Spanish', 'Make the table columns resizable',
    'Generate API docs from the schema', 'Fix the race condition in the job queue', 'Add keyboard shortcuts',
    'Prototype the recommendation model', 'Reduce the bundle size', 'Debug the WebSocket reconnects',
    'Add CSV export to the reports', 'Rewrite the README', 'Add rate limiting to the public API',
    'Split the monolith into services', 'Fix accessibility issues in forms', 'Add a CLI flag for dry runs',
    'Review the security checklist', 'Benchmark the new serializer', 'Add a changelog generator',
]
PROMPTS = [
    'Look at the failing test and find out why it only fails on CI.',
    'Add a dark theme that follows the system setting; keep the current colors as the light theme.',
    'The import takes 40 seconds for a 10 MB file. Profile it and make it faster.',
    'Refactor this module so the HTTP layer and the business logic are separate.',
    'Write unit tests for the edge cases we discussed.',
    'Review the diff for security issues before I merge it.',
    'Summarize what changed since the last release.',
    'The chart shows the wrong totals for last month. Find the cause and fix it.',
    'Add pagination to the endpoint, 50 items per page, with a cursor.',
    'Explain this stack trace and suggest a fix.',
    'Make the sidebar collapsible and remember the state.',
    'Update the docs for the new config options.',
    'Check why the build is slower since yesterday.',
    'Rename the package and update all imports.',
    'Draft a migration plan for moving to the new schema.',
    'Continue from where you left off.',
]
SUBAGENT_TYPES = ['Explore', 'Plan', 'general-purpose', 'code-reviewer', 'web-fetch', 'claude -p', 'codex exec',
                  'codex-lane', 'agy-lane', 'agy -p', 'orkestra-isci', 'orkestra-kesif', 'orkestra-inceleme']
AGENTS = ['Code review', 'Explore the codebase', 'Write the tests', 'Security review', 'Docs lookup', 'Benchmark',
          'Plan the migration', 'Check the API contract', 'Find dead code', 'Verify the fix']
BRANCHES = ['main', 'feat/dark-mode', 'fix/flaky-tests', 'feat/pagination', 'refactor/auth', 'chore/deps',
            'feat/export', 'fix/timezone', 'release/2.3']
JOBS = ['Payment webhooks', 'Search indexing', 'Release 2.3 hardening', 'Docs overhaul', 'Mobile offline mode',
        'API rate limiting', 'Dashboard performance']
BRIEF = ('# Lane {lane} — {job}\n\n- Scope: `src/{area}/`\n- Done when: tests pass and the change is described in the report.\n'
         '- Do not touch files outside the scope.')
REPLY = ('## Summary\n\n- Implemented the change in `src/{area}/`.\n- Added tests for the edge cases; all pass.\n\n'
         '## Evidence\n\n```\n{n} passed, 0 failed\n```\n\n## Open questions\n\n- None.')
AREAS = ['api', 'billing', 'search', 'ui', 'auth', 'jobs']


def pick(pool, key):
    return pool[int(hashlib.sha256(key.encode()).hexdigest(), 16) % len(pool)]


def main(path):
    d = json.load(open(path, encoding='utf-8'))
    secret = set()          # input texts that must not survive

    def note(s):
        if isinstance(s, str) and len(s) >= 4:
            secret.add(s)
        return s

    ids = {}

    def sid(s):
        if not s:
            return s
        note(s)
        return ids.setdefault(s, str(uuid.uuid5(uuid.NAMESPACE_URL, 'tc-demo:' + s)))

    projects = {}

    def proj(p):
        if not p:
            return p
        note(p)
        if p not in projects:
            projects[p] = PROJECTS[len(projects) % len(PROJECTS)] + ('' if len(projects) < len(PROJECTS) else
                                                                     '-%d' % (len(projects) // len(PROJECTS)))
        return projects[p]

    # recent conversations first, so the ones on screen get different titles
    order = [x.get('id') for x in d.get('sessions') or ()] + list(((d.get('usage') or {}).get('sessions') or {}))
    titles = {}
    for k in order:
        if k not in titles:
            titles[k] = TITLES[len(titles) % len(TITLES)]

    def title(key):
        return titles.get(key) or pick(TITLES, key)

    # config
    cfg = d.get('config') or {}
    for k in ('projectsRoot', 'configPath'):
        if cfg.get(k):
            note(cfg[k])
    if cfg:
        cfg['projectsRoot'] = '~/dev'
        cfg['configPath'] = '~/.config/token-counter/config.json'

    # ledger rows: day, tool, model, project, session, ..., branch
    u = d.get('usage') or {}
    cols = u.get('columns') or []
    pi, si = cols.index('project'), cols.index('session')
    bi = cols.index('branch') if 'branch' in cols else None
    for r in u.get('rows') or ():
        r[pi] = proj(r[pi])
        r[si] = sid(r[si])
        if bi is not None and len(r) > bi and r[bi]:
            note(r[bi])
            r[bi] = pick(BRANCHES, r[bi]) if r[bi] not in ('main', 'local') else r[bi]
    for k in ('imported',):
        if u.get(k):
            u[k]['source'] = 'daily-cache.json'
    sessions = {}
    for k, s in (u.get('sessions') or {}).items():
        s = dict(s)
        s['project'] = proj(s.get('project'))
        if s.get('title'):
            note(s['title'])
            s['title'] = title(k)
        for f in ('parent', 'forkOf'):
            if s.get(f):
                s[f] = sid(s[f])
        sessions[sid(k)] = s
    u['sessions'] = sessions

    # session details
    for s in d.get('sessions') or ():
        k = s.get('id') or ''
        s['id'] = sid(k)
        s['project'] = proj(s.get('project'))
        if s.get('title'):
            note(s['title'])
            s['title'] = title(k)
        for i, t in enumerate(s.get('tasks') or ()):
            if t.get('prompt'):
                note(t['prompt'])
                t['prompt'] = pick(PROMPTS, k + str(i))
            for j, a in enumerate(t.get('agents') or ()):
                if a.get('name'):
                    note(a['name'])
                    a['name'] = pick(AGENTS, k + str(i) + str(j))
        for c in (s.get('subagents') or {}).get('calls') or ():
            if c.get('name') and c['name'] not in SUBAGENT_TYPES:    # custom agent names may say what you work on
                note(c['name'])
                c['name'] = pick(['Explore', 'general-purpose', 'code-reviewer', 'web-fetch'], c['name'])
        for w in (s.get('analysis') or {}).get('waste') or ():
            pass   # generated by the core from counts; no user text

    # Orkestra jobs
    jobs = {}
    for r in (d.get('orkestra') or {}).get('records') or ():
        for f in ('is', 'isAdi', 'sohbet', 'prompt', 'reply', 'id', 'testler'):
            note(r.get(f))
        j = jobs.setdefault(r.get('is'), (pick(JOBS, r.get('is') or ''), 'job-%d' % (len(jobs) + 1)))
        area = pick(AREAS, (r.get('is') or '') + (r.get('lane') or ''))
        r['isAdi'], r['sohbet'] = j[0], j[0]
        r['is'] = j[1]
        r['id'] = '%s/%s/kayit-%s' % (proj((r.get('id') or '').split('/')[0]), j[1], r.get('lane') or 'X')
        r['prompt'] = BRIEF.format(lane=r.get('lane') or '?', job=j[0], area=area)
        if r.get('reply'):
            r['reply'] = REPLY.format(area=area, n=12 + len(area))
        if 'testler' in r:
            r['testler'] = '24/24PASS'

    out = json.dumps(d, ensure_ascii=False)
    # Leak check: no replaced text, no home-folder path, no e-mail address.
    keep = set(SUBAGENT_TYPES) | set(PROJECTS) | set(TITLES) | set(PROMPTS) | set(AGENTS) | set(BRANCHES) | set(JOBS) | {'main', 'local', 'genel'}   # 'genel': projectFrom enum
    leaks = [s for s in secret if s not in keep and not s.startswith('~')
             and json.dumps(s, ensure_ascii=False) in out]
    leaks += re.findall(r'/(?:Users|home)/[A-Za-z][\w.-]*', out)
    leaks += re.findall(r'[\w.+-]+@[\w-]+\.[\w.]+', out)
    if leaks:
        sys.stderr.write('demo-snapshot: %d texts would leak, nothing written. First: %r\n'
                         % (len(leaks), [x[:60] for x in leaks[:10]]))
        return 1
    sys.stdout.write(out)
    return 0


if __name__ == '__main__':
    if len(sys.argv) != 2:
        sys.stderr.write(__doc__)
        sys.exit(2)
    sys.exit(main(sys.argv[1]))
