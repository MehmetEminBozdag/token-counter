#!/usr/bin/env python3
"""Tek JSONL kaydından çevrimdışı, içeriksiz Hat analiz özeti.

Ölçüt esini: CodeBurn v0.9.19 (AgentSeal, MIT), optimize.ts,
context-tree.ts ve compare-stats.ts; af291ae6216af08c2cf8890e79d370f8297187e2.
https://github.com/getagentseal/codeburn/tree/af291ae6216af08c2cf8890e79d370f8297187e2
Bu bağımsız stdlib uygulaması upstream kodunu kopyalamaz. API maliyeti veya
başarı/kalite puanı hesaplamaz. Otomatik dosya keşfi ve ağ erişimi yapmaz.
"""
from collections import OrderedDict
from copy import deepcopy
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shlex
import stat
import threading

MAX_LINE_BYTES = 8 * 1024 * 1024
MAX_TRACKED = 32768
MAX_MODELS = 32
CACHE_LIMIT = 16
_CACHE = OrderedDict()
_CACHE_LOCK = threading.Lock()
_CATEGORIES = (
    ('system', 'Sistem'), ('developer', 'Geliştirici'), ('user', 'Kullanıcı metni'),
    ('assistant', 'Asistan metni'), ('reasoning', 'Akıl yürütme'),
    ('image', 'Görsel (token bilinmiyor)'), ('toolcall', 'Araç çağrısı'),
    ('toolresult', 'Araç çıktısı'), ('compaction', 'Sıkıştırma özeti'), ('meta', 'Meta kayıt'),
)
_JUNK = frozenset(('node_modules', '.git', 'dist', 'build', '__pycache__', '.next',
                   '.nuxt', '.output', 'coverage', '.cache', '.venv', 'venv', '.svn', '.hg'))
_EDIT = frozenset(('edit', 'write', 'multiedit', 'apply_patch', 'write_file', 'edit_file',
                   'str_replace_editor', 'replace_string_in_file'))
_SHELL = frozenset(('bash', 'exec_command', 'shell_command', 'run_terminal_command', 'shell'))
_READ = frozenset(('read', 'read_file', 'readfile'))
_META = re.compile(r'^\s*<(?:command-|local-command-|system-reminder|task-notification)')
_MODEL = re.compile(r'^(?:claude-|gpt-|codex(?:-|$)|o[1-9](?:-|$))[a-zA-Z0-9._:\[\]-]{0,100}$')


def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(',', ':')).encode()).digest()


def _number(value):
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _chars(value):
    return len(value) if isinstance(value, str) else 0


def _model(value):
    return value if isinstance(value, str) and _MODEL.fullmatch(value) else 'bilinmiyor'


def _text(value):
    """Yalnız metin blokları; görsel/base64 ve şifreli reasoning sayılmaz."""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return '\n'.join(_text(item) for item in value if isinstance(item, (dict, str)))
    if isinstance(value, dict):
        return value.get('text', '') if isinstance(value.get('text'), str) else ''
    return ''


class _Bounded:
    def __init__(self):
        self.values = OrderedDict()
        self.evicted = False

    def new(self, key):
        if key in self.values:
            self.values.move_to_end(key)
            return False
        self.values[key] = True
        if len(self.values) > MAX_TRACKED:
            self.values.popitem(last=False)
            self.evicted = True
        return True


class _Analysis:
    def __init__(self, provider):
        self.provider = provider
        self.parts = {key: [0, 0, False] for key, _ in _CATEGORIES}
        self.seen = _Bounded()
        self.calls = _Bounded()
        self.results = _Bounded()
        self.models = OrderedDict()
        self.model = 'bilinmiyor'
        self.current = self._turn()
        self.counts = dict(editTur=0, tekGecisTur=0, tekrar=0, aracCagrisi=0, okuma=0, duzenleme=0)
        self.reads = OrderedDict()
        self.pending = OrderedDict()
        self.repeat_reads = self.repeat_tokens = self.junk_reads = self.junk_tokens = 0
        self.long_outputs = self.long_tokens = self.output_chars = self.all_chars = 0
        self.recorded = None
        self.compactions = self.skipped = 0
        self.limited = False
        self.mirrors = {'user': OrderedDict(), 'assistant': OrderedDict(), 'reasoning': OrderedDict()}

    @staticmethod
    def _turn():
        return {'model': None, 'edit': False, 'retries': 0, 'shell': 0, 'files': {}}

    def _stats(self, model):
        if model not in self.models:
            if len(self.models) >= MAX_MODELS - 1:
                model = 'bilinmiyor'
                self.limited = True
            self.models.setdefault(model, dict(model=model, editTur=0, tekGecisTur=0, tekrar=0, aracCagrisi=0))
        return self.models[model]

    def _assistant(self):
        if self.current['model'] is None:
            self.current['model'] = self.model

    def flush(self):
        turn = self.current
        if turn['edit']:
            self.counts['editTur'] += 1
            self.counts['tekrar'] += turn['retries']
            one = int(turn['retries'] == 0)
            self.counts['tekGecisTur'] += one
            stats = self._stats(turn['model'] or 'bilinmiyor')
            stats['editTur'] += 1
            stats['tekrar'] += turn['retries']
            stats['tekGecisTur'] += one
        self.current = self._turn()

    def add(self, kind, value='', *, count=1, unknown=False):
        chars = _chars(value)
        part = self.parts[kind]
        part[0] += chars
        part[1] += count
        part[2] |= unknown
        self.all_chars += chars
        if kind == 'toolresult':
            self.output_chars += chars

    def usage(self, usage):
        if not isinstance(usage, dict):
            return
        value = _number(usage.get('input_tokens'))
        if value is not None:
            if self.provider == 'claude':
                value += sum(_number(usage.get(key)) or 0 for key in
                             ('cache_read_input_tokens', 'cache_creation_input_tokens'))
            self.recorded = value

    def boundary(self):
        self.parts = {key: [0, 0, False] for key, _ in _CATEGORIES}
        self.compactions += 1
        # Yeni pencereye eski usage yakıştırılmaz.
        self.recorded = None

    def _bounded_put(self, target, key, value):
        target[key] = value
        target.move_to_end(key)
        if len(target) > MAX_TRACKED:
            target.popitem(last=False)
            self.limited = True

    def _read(self, path, params, call_id):
        if not isinstance(path, str) or not path:
            return
        # Yalnız logdaki yol metni normalize edilir; bu yol ASLA açılmaz/stat edilmez.
        norm = os.path.normpath(path)
        path_hash = _digest(norm)
        read_hash = _digest([norm, params])
        repeated = read_hash in self.reads
        junk = bool(set(norm.replace('\\', '/').split('/')) & _JUNK)
        self.repeat_reads += int(repeated)
        self.junk_reads += int(junk)
        # Çıktı yoksa CodeBurn'ün 600 token/okuma varsayımı; çıktıyla değiştirilir.
        if repeated:
            self.repeat_tokens += 600
        if junk:
            self.junk_tokens += 600
        self._bounded_put(self.reads, read_hash, path_hash)
        if call_id:
            self._bounded_put(self.pending, _digest(call_id), (repeated, junk))

    def _edited(self, paths):
        turn = self.current
        turn['edit'] = True
        repeated = False
        for path in set(paths):
            if not isinstance(path, str) or not path:
                continue
            key = _digest(os.path.normpath(path))
            previous = turn['files'].get(key)
            repeated |= previous is not None and previous < turn['shell']
            if len(turn['files']) < MAX_TRACKED or key in turn['files']:
                turn['files'][key] = turn['shell']
            else:
                self.limited = True
            # Düzenlemeden sonraki okumayı yanlış tekrar sayma.
            for read_hash in [r for r, p in self.reads.items() if p == key]:
                del self.reads[read_hash]
        turn['retries'] += int(repeated)

    @staticmethod
    def _shell_read(command):
        if not isinstance(command, str) or len(command) > 20000:
            return None
        try:
            args = shlex.split(command)
        except ValueError:
            return None
        if not args or any(x in args for x in ('|', '&&', '||', ';', '>', '>>', '<')):
            return None
        executable = args[0].rsplit('/', 1)[-1]
        if executable == 'cat' and len(args) == 2 and not args[1].startswith('-'):
            return args[1], ['cat']
        if executable == 'sed' and len(args) == 4 and args[1] == '-n' and re.fullmatch(r'\d+(?:,\d+)?p', args[2]):
            return args[3], ['sed', args[2]]
        return None

    def call(self, name, args, call_id=None):
        if call_id and not self.calls.new(_digest(call_id)):
            return
        self._assistant()
        self.counts['aracCagrisi'] += 1
        self._stats(self.model)['aracCagrisi'] += 1
        normalized = str(name).lower().rsplit('__', 1)[-1]
        encoded = args if isinstance(args, str) else json.dumps(args, ensure_ascii=False, separators=(',', ':'))
        self.add('toolcall', encoded)
        if isinstance(args, str) and normalized != 'apply_patch':
            try:
                args = json.loads(args)
            except (ValueError, TypeError):
                args = {}
        if normalized in _EDIT:
            self.counts['duzenleme'] += 1
            if normalized == 'apply_patch':
                patch = args if isinstance(args, str) else args.get('patch', args.get('input', '')) if isinstance(args, dict) else ''
                paths = re.findall(r'^\*\*\* (?:Update File|Add File|Delete File|Move to): (.+)$', patch, re.M) if isinstance(patch, str) else []
            else:
                paths = [args.get('file_path', args.get('path', args.get('file', '')))] if isinstance(args, dict) else []
            self._edited(paths)
        elif normalized in _READ:
            self.counts['okuma'] += 1
            if isinstance(args, dict):
                path = args.get('file_path', args.get('path', args.get('file', '')))
                params = {k: v for k, v in args.items() if k not in ('file_path', 'path', 'file')}
                self._read(path, params, call_id)
        elif normalized in _SHELL:
            self.current['shell'] += 1
            if isinstance(args, dict):
                command = args.get('command', args.get('cmd'))
                read = self._shell_read(command)
                if read:
                    self.counts['okuma'] += 1
                    self._read(*read, call_id)

    def result(self, value, call_id=None):
        if call_id and not self.results.new(_digest(call_id)):
            return
        content = _text(value)
        self.add('toolresult', content)
        if isinstance(value, list):
            for block in value:
                if isinstance(block, dict) and block.get('type') in ('image', 'input_image'):
                    self.add('image', unknown=True)
        tokens = math.ceil(len(content) / 4)
        if tokens > 4000:
            self.long_outputs += 1
            self.long_tokens += tokens - 4000
        pending_key = _digest(call_id) if call_id else None
        if pending_key in self.pending:
            repeat, junk = self.pending.pop(pending_key)
            if repeat:
                self.repeat_tokens += tokens - 600
            if junk:
                self.junk_tokens += tokens - 600

    def blocks(self, role, content, key=None, kind=None):
        if isinstance(content, str):
            content = [{'type': 'text', 'text': content}]
        if not isinstance(content, list):
            return
        for index, block in enumerate(content):
            if not isinstance(block, dict):
                continue
            btype = block.get('type', '')
            # message id'si ortak olan parça kayıtları farklı blok taşıyabilir.
            if key and not self.seen.new(_digest([key, index, block])):
                continue
            if btype in ('tool_use', 'server_tool_use', 'tool_call'):
                self.call(block.get('name', ''), block.get('input', {}), block.get('id'))
            elif btype in ('tool_result', 'tool_output'):
                self.result(block.get('content', ''), block.get('tool_use_id'))
            elif btype in ('image', 'input_image'):
                self.add('image', unknown=True)
            elif btype in ('thinking', 'redacted_thinking'):
                thinking = block.get('thinking', '')
                self.add('reasoning', thinking, unknown=not bool(thinking))
            elif btype in ('text', 'input_text', 'output_text', 'summary_text'):
                text = block.get('text', '')
                category = kind or (role if role in self.parts else 'meta')
                if category == 'user' and isinstance(text, str) and _META.match(text):
                    category = 'meta'
                self.add(category, text)

    def claude(self, record):
        if record.get('isSidechain') is True:
            return
        if record.get('type') == 'system' and record.get('subtype') == 'compact_boundary':
            self.boundary()
            return
        message = record.get('message')
        if not isinstance(message, dict):
            if record.get('type') in ('system', 'attachment'):
                self.add('system' if record['type'] == 'system' else 'meta', _text(record.get('content', record.get('attachment', ''))))
            return
        role = message.get('role', record.get('type'))
        content = message.get('content', '')
        key = message.get('id') or record.get('uuid')
        kind = 'compaction' if record.get('isCompactSummary') else 'meta' if record.get('isMeta') else None
        # Salt tool_result/harness kaydı yeni kullanıcı turu değildir.
        real_user = role == 'user' and kind is None and (isinstance(content, str) and not _META.match(content) or
                    isinstance(content, list) and any(isinstance(b, dict) and b.get('type') in ('text', 'image') and not _META.match(str(b.get('text', ''))) for b in content))
        if real_user and (not key or self.seen.new(_digest(['user-turn', key]))):
            self.flush()
        if role == 'assistant':
            self.model = _model(message.get('model'))
            self._assistant()
            self.usage(message.get('usage'))
        self.blocks(role, content, key, kind)

    def _mirror(self, role, text, source):
        key = _digest(text)
        previous = self.mirrors[role].get(key)
        if previous and previous != source:
            del self.mirrors[role][key]
            return True
        self._bounded_put(self.mirrors[role], key, source)
        return False

    def codex(self, record):
        category = record.get('type')
        payload = record.get('payload')
        if not isinstance(payload, dict):
            return
        kind = payload.get('type')
        if category == 'token_usage_record':
            self.usage(payload.get('usage'))
            return
        if category == 'turn_context':
            self.model = _model(payload.get('model'))
            return
        if category == 'compacted' or kind in ('context_compacted', 'compact_boundary'):
            self.boundary()
            self.add('compaction', payload.get('message', ''))
            return
        if category == 'event_msg':
            if kind == 'token_count':
                info = payload.get('info')
                if isinstance(info, dict):
                    self.usage(info.get('last_token_usage'))
            elif kind == 'token_usage_record':
                self.usage(payload.get('usage', payload.get('token_usage', payload)))
            elif kind in ('user_message', 'agent_message', 'agent_reasoning'):
                role = {'user_message': 'user', 'agent_message': 'assistant', 'agent_reasoning': 'reasoning'}[kind]
                text = payload.get('message', payload.get('text', ''))
                if self._mirror(role, text, 'event'):
                    return
                if role == 'user':
                    self.flush()
                else:
                    self._assistant()
                self.add(role, text)
            return
        if category != 'response_item':
            return
        key = payload.get('id')
        if kind in ('function_call', 'custom_tool_call'):
            self.call(payload.get('name', ''), payload.get('arguments', payload.get('input', '')), payload.get('call_id') or key)
        elif kind in ('function_call_output', 'custom_tool_call_output'):
            self.result(payload.get('output', ''), payload.get('call_id') or key)
        elif kind == 'reasoning':
            text = _text(payload.get('summary', [])) + _text(payload.get('content', []))
            if not self._mirror('reasoning', text, 'response') and (not key or self.seen.new(_digest(['reasoning', key]))):
                self.add('reasoning', text, unknown=not bool(text))
        elif kind == 'message':
            role = payload.get('role', 'meta')
            content = payload.get('content', '')
            text = _text(content)
            mirrored = role in self.mirrors and self._mirror(role, text, 'response')
            if mirrored:
                # Olay aynasında görsel bulunmaz; sayısını kaybetme.
                if isinstance(content, list):
                    for block in content:
                        if isinstance(block, dict) and block.get('type') in ('image', 'input_image'):
                            self.add('image', unknown=True)
                return
            if role == 'user' and (not key or self.seen.new(_digest(['user-turn', key]))):
                self.flush()
            elif role == 'assistant':
                self._assistant()
            self.blocks(role, content, key)

    def report(self):
        self.flush()
        findings = []

        def finding(ident, title, description, tokens, count, advice):
            findings.append(dict(id=ident, baslik=title, aciklama=description,
                                 tokenTahmini=max(0, tokens), seviye='yuksek' if count >= 20 else 'orta', oneri=advice))

        if self.repeat_reads >= 5:
            finding('tekrar-okuma', 'Aynı okumanın tekrarı', f'Aynı dosya ve aynı aralık için {self.repeat_reads} ek okuma görüldü.', self.repeat_tokens, self.repeat_reads,
                    'Dosya değişmediyse önceki okuma sonucunu kullanın; gereken aralığı daraltın.')
        if self.junk_reads >= 3:
            finding('gereksiz-okuma', 'Üretilmiş veya bağımlılık dizini okuması', f'{self.junk_reads} okuma bağımlılık, sürüm kontrolü veya üretilmiş çıktı dizinindeydi; görevin gereği olabilir.', self.junk_tokens, self.junk_reads,
                    'Aramayı kaynak dizinleriyle sınırlayın; gerekli bağımlılık incelemelerini ayrı değerlendirin.')
        if self.long_outputs:
            finding('uzun-arac-ciktisi', 'Uzun araç çıktısı', f'{self.long_outputs} araç çıktısı yaklaşık 4.000 token sınırını geçti.', self.long_tokens, self.long_outputs,
                    'Araç çıktısında hedefli arama, satır aralığı veya özet seçin.')
        if self.output_chars >= 16000 and self.output_chars > self.all_chars * 0.65:
            finding('arac-ciktisi-agirligi', 'Araç çıktısı ağırlığı yüksek', 'Kayıttaki metin tahmininin %65’inden fazlası araç çıktısı; bu tek başına israf kanıtı değildir.', math.ceil(self.output_chars / 4), 1,
                    'Uzun çıktıları inceleyip yalnız işe yarayan bölümleri bağlama taşıyın.')
        note = ('Metin parçaları karakter/4 tahminidir; kayıtlı son girdi tokenından ve toplam API tokenından ayrıdır. '
                'Görsel ve metni saklanmamış akıl yürütmenin tokenı bilinmez. '
                'Bu döküm tam canlı bağlam penceresi değildir; son yanıt ve korunmuş eski segmentler farklı olabilir. '
                'İsraf tahminleri kesin tasarruf değildir ve birbirleriyle örtüşebilir. '
                'Çıktısı olmayan okumada 600 token varsayılır. '
                'Edit turu ve tekrar sayısı başarı veya kalite ölçmez; örnek sayısı editTur alanıdır.')
        if self.skipped:
            note += f' {self.skipped} bozuk veya boyut sınırını aşan kayıt atlandı.'
        if self.limited or any(x.evicted for x in (self.seen, self.calls, self.results)):
            note += ' Bellek sınırı nedeniyle çok eski tekrarlar veya model ayrımı eksik olabilir.'
        return {'surum': 'v1', 'kaynak': 'ham-kayit', 'baglam': {
            'olcum': 'tahmini-parcalar',
            'kapsam': 'son-sikistirma-sonrasi-kayit' if self.compactions else 'kayit-icerigi-dokumu',
            'kayitliToken': self.recorded,
            'parcalar': [dict(id=key, ad=label, token=None if self.parts[key][2] else math.ceil(self.parts[key][0] / 4), adet=self.parts[key][1]) for key, label in _CATEGORIES],
            'not': note,
        }, 'israf': findings, 'verim': {**self.counts, 'modelIstatistikleri': list(self.models.values())}}


def _safe_path(path):
    resolved = Path(path).expanduser().resolve(strict=True)
    home = Path.home().resolve()
    for directory in ('Desktop', 'Documents', 'Downloads', 'Library'):
        if resolved.is_relative_to(home / directory):
            raise PermissionError('Korumalı kullanıcı dizini okunamaz.')
    if any(part == '.env' or part.startswith('.env.') or part.lower() in ('credentials', 'credentials.json', 'auth.json') for part in resolved.parts):
        raise PermissionError('Kimlik bilgisi dosyası okunamaz.')
    if not stat.S_ISREG(resolved.stat().st_mode):
        raise ValueError('Tek bir normal JSONL dosyası gerekli.')
    return resolved


def analizle(yol, arac):
    """Yalnız verilen dosyayı okur; dönen nesne önbellekten bağımsızdır.

    Erişim/sağlayıcı hataları çağırana bırakılır; bozuk veya aşırı uzun JSONL
    satırları rapordaki sınır notuyla atlanır. Önbellek yalnız RAM'de 16 özettir.
    """
    if arac not in ('claude', 'codex'):
        raise ValueError('Desteklenen araç: claude veya codex.')
    path = _safe_path(yol)
    info = path.stat()
    key = (str(path), arac, info.st_ino, info.st_mtime_ns, info.st_size)
    with _CACHE_LOCK:
        if key in _CACHE:
            _CACHE.move_to_end(key)
            return deepcopy(_CACHE[key])
    analysis = _Analysis(arac)
    with path.open('rb') as stream:
        while True:
            raw = stream.readline(MAX_LINE_BYTES + 1)
            if not raw:
                break
            if len(raw) > MAX_LINE_BYTES:
                while raw and not raw.endswith(b'\n'):
                    raw = stream.readline(MAX_LINE_BYTES + 1)
                analysis.skipped += 1
                continue
            if not raw.strip():
                continue
            try:
                record = json.loads(raw)
                if not isinstance(record, dict):
                    analysis.skipped += 1
                    continue
                getattr(analysis, arac)(record)
            except (ValueError, TypeError, KeyError, RecursionError):
                analysis.skipped += 1
    result = analysis.report()
    final_info = path.stat()
    if (info.st_ino, info.st_mtime_ns, info.st_size) == (final_info.st_ino, final_info.st_mtime_ns, final_info.st_size):
        with _CACHE_LOCK:
            # Aynı dosyanın önceki sürümlerini tutma.
            for old in [item for item in _CACHE if item[:2] == key[:2]]:
                del _CACHE[old]
            _CACHE[key] = deepcopy(result)
            while len(_CACHE) > CACHE_LIMIT:
                _CACHE.popitem(last=False)
    else:
        result['baglam']['not'] += ' Dosya okuma sırasında değişti; son bölüm eksik olabilir.'
    return result
