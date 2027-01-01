#!/usr/bin/env python3
"""Token Counter çekirdek CLI'si: masaüstü uygulamasının tek veri kaynağı.

Yerel oturum kayıtlarını (Claude Code, Codex) yalnız okur, ağ kullanmaz, port açmaz.
Hesap sohbet-ozet.py'dedir; bu dosya onu sabit, İngilizce anahtarlı bir JSON sözleşmesine çevirir
ve dosya izine bağlı kalıcı önbellek tutar (soğuk ilk hesap ~10+ sn, sonrası saniyenin altında).

Kullanım:
  tokencounter.py snapshot [--no-cache] [--pretty]   tüm veri (stdout, JSON)
  tokencounter.py version
Çıkış kodları: 0 başarı, 2 kullanım hatası, 1 beklenmeyen hata (stderr'de tek satır JSON).
"""
import argparse, concurrent.futures, datetime, glob, hashlib, importlib.util, json, os, re, shutil, subprocess, sys, tempfile, time
sys.dont_write_bytecode = True   # kurulu skill klasörüne incelenemeyen .pyc bırakma

SURUM = '0.3.0'   # = app/package.json version (the menu shows this one)
SEMA = 'token-counter/snapshot@2'
BURASI = os.path.dirname(os.path.abspath(__file__))
_ONBELLEK_SURUM = 1


def _modul(ad, yol):
    spec = importlib.util.spec_from_file_location(ad, yol)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _kaynak_yolu(*parcalar):
    """Repo düzeni: scripts/ ve belgeler/hat/ kardeş; paket düzeni aynı göreli yapıyı korur."""
    return os.path.normpath(os.path.join(BURASI, *parcalar))


ozet = _modul('sohbet_ozet', _kaynak_yolu('sohbet-ozet.py'))
defter = _modul('usage_ledger', _kaynak_yolu('usage_ledger.py'))
cb_aktar = _modul('codeburn_import', _kaynak_yolu('codeburn_import.py'))
yedek = _modul('backup_store', _kaynak_yolu('backup_store.py'))


def onbellek_yolu():
    if os.environ.get('TOKEN_COUNTER_CACHE'):
        return os.path.expanduser(os.environ['TOKEN_COUNTER_CACHE'])
    if os.name == 'nt' and os.environ.get('LOCALAPPDATA'):
        kok = os.path.join(os.environ['LOCALAPPDATA'], 'token-counter')
    elif sys.platform == 'darwin':
        kok = os.path.join(ozet.EV, 'Library', 'Caches', 'token-counter')
    else:
        kok = os.path.join(os.environ.get('XDG_CACHE_HOME') or os.path.join(ozet.EV, '.cache'), 'token-counter')
    return os.path.join(kok, 'snapshot-cache.json')


def _kod_izi():
    """Betik, analiz ve tarife değişince önbellek geçersiz olur (eski hesapla sonuç dönmez)."""
    h = hashlib.sha256()
    for ad in ('sohbet-ozet.py', 'hat-analiz.py', 'api-tarifeler.json', 'tokencounter.py', 'usage_ledger.py',
               'pricing-snapshot.json', 'codeburn_import.py'):
        yol = _kaynak_yolu(ad)
        if os.path.isfile(yol):
            with open(yol, 'rb') as f:
                h.update(f.read())
    h.update(json.dumps(ozet.AYAR, sort_keys=True).encode())
    return h.hexdigest()


def _demet(v):
    return tuple(_demet(x) for x in v) if isinstance(v, list) else v


def onbellek_yukle(yol):
    try:
        st = os.lstat(yol)
        if not os.path.isfile(yol) or os.path.islink(yol) or st.st_size > 512 * 1024 * 1024:
            return False
        with open(yol, encoding='utf-8') as f:
            d = json.load(f)
    except (OSError, ValueError):
        return False
    if d.get('v') != _ONBELLEK_SURUM or d.get('kod') != _kod_izi():
        return False
    for k, o in (d.get('claude') or {}).items():   # (mtime, boyut, sonuç, analiz izi, alt ajan izi)
        if isinstance(o, list) and len(o) == 5:
            ozet._onbellek[k] = (o[0], o[1], o[2], o[3], _demet(o[4]))
    for k, o in (d.get('codex') or {}).items():
        if isinstance(o, list) and len(o) == 4:
            ozet._cdx_onbellek[k] = tuple(o)
    ozet._dort.update(d.get('dort') or {})
    return True


def onbellek_kaydet(yol):
    veri = {'v': _ONBELLEK_SURUM, 'kod': _kod_izi(),
            'claude': {k: list(v) for k, v in ozet._onbellek.items()},
            'codex': {k: list(v) for k, v in ozet._cdx_onbellek.items()},
            'dort': ozet._dort}
    yedek.atomic_write(yol, yedek.dump(veri))


def _sayi(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _tokenlar(t):
    if not isinstance(t, dict):
        return None
    return {'input': t.get('girdi') or 0, 'output': t.get('cikti') or 0,
            'cacheWrite': t.get('onbellekYazma') or 0, 'cacheRead': t.get('onbellekOkuma') or 0,
            'total': t.get('toplam') or 0}


def _model_maliyet(m):
    out = {}
    for model, r in (m or {}).items():
        if isinstance(r, dict):
            out[model] = {'usd': _sayi(r.get('usd')), 'requests': r.get('istek') or 0,
                          'input': r.get('girdi') or 0, 'output': r.get('cikti') or 0,
                          'cacheWrite': r.get('onbellekYazma') or 0, 'cacheRead': r.get('onbellekOkuma') or 0,
                          'missing': r.get('eksikIstek') or 0}
    return out


def _gorev(g):
    return {'start': g.get('b'), 'end': g.get('e'), 'activeSec': g.get('a') or 0,
            'tokens': g.get('t'), 'output': g.get('c'), 'toolCalls': g.get('n'),
            'prompt': g.get('m') or '', 'effort': g.get('effort'), 'estimated': bool(g.get('x')),
            'costUSD': _sayi(g.get('apiUSD')), 'unpriced': g.get('fiyatsiz') or 0,
            'modelCosts': _model_maliyet(g.get('apiModelMaliyetleri')),
            # süre ajanlar dahil (activeSec), sohbetin kendisi (ownActiveSec), çalışma aralıkları ve alt ajanlar
            'ownActiveSec': g.get('ao') if g.get('ao') is not None else (g.get('a') or 0),
            'busy': g.get('ar'),  # [] ölçülen sıfır süre, None eski kayıtta bilgi yok
            'agents': [{'name': x.get('ad') or '', 'type': x.get('tur') or '', 'model': x.get('model') or '',
                        'start': x.get('b'), 'end': x.get('e'), 'activeSec': x.get('a') or 0,
                        'tokens': x.get('t') or 0, 'costUSD': _sayi(x.get('apiUSD'))} for x in g.get('aj') or ()]}


def _analiz(a):
    if not isinstance(a, dict):
        return None
    b = a.get('baglam') or {}
    v = a.get('verim') or {}
    return {
        'version': a.get('surum'), 'source': a.get('kaynak'),
        'context': {'measure': b.get('olcum'), 'scope': b.get('kapsam'), 'recordedTokens': b.get('kayitliToken'),
                    'parts': [{'id': p.get('id'), 'label': p.get('ad'), 'tokens': p.get('token') or 0,
                               'count': p.get('adet') or 0} for p in b.get('parcalar') or []],
                    'note': b.get('not')},
        'waste': [{'id': i.get('id'), 'title': i.get('baslik'), 'detail': i.get('aciklama'),
                   'tokens': i.get('tokenTahmini') or 0, 'level': i.get('seviye'), 'fix': i.get('oneri')}
                  for i in a.get('israf') or []],
        'efficiency': {'editTurns': v.get('editTur') or 0, 'oneShotTurns': v.get('tekGecisTur') or 0,
                       'retries': v.get('tekrar') or 0, 'toolCalls': v.get('aracCagrisi') or 0,
                       'reads': v.get('okuma') or 0, 'edits': v.get('duzenleme') or 0,
                       'byModel': [{'model': m.get('model'), 'editTurns': m.get('editTur') or 0,
                                    'oneShotTurns': m.get('tekGecisTur') or 0, 'retries': m.get('tekrar') or 0,
                                    'toolCalls': m.get('aracCagrisi') or 0} for m in v.get('modelIstatistikleri') or []]},
    }


def _alt_ajan(s):
    """Sohbetin çağırdığı alt ajanlar: Claude Agent/Task, Codex alt iş parçacığı, komutla çağrılan agy/codex/claude/gemini."""
    alt = s.get('altAjan') or {}
    calls = [{'tool': c.get('arac') or '', 'name': c.get('ad') or '', 'model': c.get('model') or '',
              'count': c.get('adet') or 0} for c in s.get('altAjanCagri') or [] if isinstance(c, dict)]
    if (s.get('arac') == 'codex') and alt.get('adet'):
        calls.append({'tool': 'codex', 'name': 'subagent thread', 'model': '', 'count': alt.get('adet') or 0})
    if not calls and not alt.get('adet'):
        return None
    return {'threads': alt.get('adet') or 0, 'tokens': alt.get('toplam') or 0, 'calls': calls}


def oturum(s):
    tah = s.get('tokenTahmini') or {}
    return {
        'id': s.get('sessionId'), 'tool': s.get('arac') or 'claude',
        'source': 'log' if s.get('kaynak') == 'kayit' else 'history',
        'title': s.get('baslik') or '', 'project': s.get('proje') or '', 'projectFrom': s.get('projeNasil'),
        'start': s.get('startedAt'), 'end': s.get('bitisAt'),
        'activeMs': s.get('aktifMs') or 0, 'wallMs': s.get('takvimMs') or 0, 'apiMs': s.get('apiMs') or 0,
        'requests': s.get('istek') or 0, 'messages': s.get('mesaj') or 0,
        'models': s.get('modeller') or [], 'modelFrom': s.get('modelKaynak'), 'efforts': s.get('effortler') or [],
        'tokens': _tokenlar(s.get('token')),
        'estimatedInput': tah.get('girdi') if tah else None,
        'costUSD': _sayi(s.get('apiTahminiUSD')), 'costHighUSD': _sayi(s.get('apiTahminiUstUSD')),
        'costIsRange': bool(s.get('apiOzetTahmini')), 'costNote': s.get('apiSinirAciklama'),
        'unpriced': s.get('apiFiyatsizIstek') or 0, 'coverage': s.get('apiKapsam'),
        'priceSource': s.get('apiFiyatKaynak'),
        'providerCostUSD': _sayi(s.get('maliyetGuncel')) or _sayi(s.get('maliyetUSD')) or None,
        'forkTasks': s.get('kopyaGorev') or 0,
        'modelCosts': _model_maliyet(s.get('apiModelMaliyetleri')),
        'tasks': [_gorev(g) for g in s.get('gorevler') or []],
        'analysis': _analiz(s.get('analiz')),
        'subagents': _alt_ajan(s),
    }


def claude_limit_tahmini(t):
    """Claude 5 saatlik pencere: Claude yüzde yazmaz; defterin geçmiş "session limit" kesintilerinden tahmini."""
    if not t:
        return None
    return {'tool': 'claude', 'estimated': True,
            'recordedAt': datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'), 'plan': None,
            'basis': {'stops': t['stops'], 'limitUSD': t['limitUSD'], 'currentUSD': t['currentUSD']},
            'windows': [{'id': '5h', 'usedPercent': t['usedPercent'], 'windowMinutes': 300,
                         'resetsAt': t.get('resetsAt')}]}


_KULLANIM = re.compile(r'^Current (session|week \(all models\)): (\d+(?:\.\d+)?)% used(?:.*?resets ([^(\n]+?) \(([^)\n]+)\))?', re.M)
_SIFIRLANMA = re.compile(r'(?:([A-Z][a-z]{2}) (\d{1,2})(?:, (\d{4}))? at )?(\d{1,2})(?::(\d{2}))? ?([ap]m)$')
_AYLAR = ('Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec')


def _sifirlanma(metin, dilim, simdi=None):
    """'Jan 5 at 12pm' + 'Europe/Istanbul' -> epoch saniye; tarih yoksa bir sonraki o saat."""
    m = _SIFIRLANMA.match((metin or '').strip())
    if not m:
        return None
    try:
        from zoneinfo import ZoneInfo
        tz = ZoneInfo(dilim)
    except Exception:   # tzdata olmayan sistem: yerel saat
        tz = None
    simdi = simdi or datetime.datetime.now(tz)
    ay, gun, yil, saat, dakika, oo = m.groups()
    try:
        d = simdi.replace(hour=int(saat) % 12 + (12 if oo == 'pm' else 0), minute=int(dakika or 0), second=0, microsecond=0)
        if ay:
            adaylar = [d.replace(year=y, month=_AYLAR.index(ay) + 1, day=int(gun))
                       for y in ([int(yil)] if yil else (d.year - 1, d.year, d.year + 1))]
            d = min(adaylar, key=lambda x: abs((x - simdi).total_seconds()))
        elif d <= simdi:
            d += datetime.timedelta(days=1)
    except ValueError:
        return None
    return int(d.timestamp())


def kullanim_metni(metin):
    """`claude -p /usage` çıktısından 5 saatlik ve haftalık pencereler."""
    pencereler = []
    for ad, yuzde, zaman, dilim in _KULLANIM.findall(metin or ''):
        hafta = ad != 'session'
        pencereler.append({'id': 'weekly' if hafta else '5h', 'usedPercent': float(yuzde),
                           'windowMinutes': 10080 if hafta else 300, 'resetsAt': _sifirlanma(zaman, dilim)})
    return pencereler


def _claude_cli():
    ayar = os.environ.get('TOKEN_COUNTER_CLAUDE_CLI')   # testler için; boş = kapalı
    if ayar is not None:
        return ayar or None
    ev = os.path.expanduser('~')
    for y in (os.path.join(ev, '.local/bin/claude'), '/opt/homebrew/bin/claude', '/usr/local/bin/claude',
              os.path.join(ev, '.claude/local/claude')):
        if os.path.isfile(y):
            return y
    return shutil.which('claude')


def claude_gercek_limit(yol, tazelik=120):
    """Claude'un kendi `/usage` komutundan gerçek limit yüzdeleri (model çağrısı yok, kota harcamaz).
    (limit | None, biten pencereler) döner. Ölçümler `yol`da saklanır: sık sorulmaz ve biten pencerelerin son
    yüzdesi buradan bilinir. Okunamazsa eski ölçüm, penceresi bitmediyse, kullanılır."""
    try:
        with open(yol, encoding='utf-8') as f:
            d = json.load(f)
    except (OSError, ValueError):
        d = {}
    simdi = time.time()
    cli = _claude_cli()
    if cli and simdi - d.get('denendi', 0) >= d.get('bekle', tazelik):
        pencereler, model = [], False
        try:
            r = subprocess.run([cli, '-p', '/usage', '--safe-mode', '--no-session-persistence', '--output-format', 'json'],
                               capture_output=True, text=True, timeout=15, stdin=subprocess.DEVNULL,
                               cwd=tempfile.gettempdir(), creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            c = json.loads(r.stdout)
            pencereler, model = kullanim_metni(c.get('result')), bool(c.get('num_turns'))
        except (OSError, ValueError, AttributeError, subprocess.SubprocessError):
            pass
        d['denendi'] = simdi
        # daha önce okunduysa kesinti geçicidir (bağlantı); hiç okuyamayan CLI sık denenmez, `/usage`ı modele soran
        # eski CLI ise kota harcamasın diye günde bir kez
        d['bekle'] = 86400 if model else tazelik if pencereler or d.get('pencereler') else 1800
        if pencereler:
            d['olculdu'], d['pencereler'] = simdi, pencereler
            gecmis = d.setdefault('gecmis', {})
            for p in pencereler:
                if p['resetsAt']:
                    gecmis['%d:%d' % (p['windowMinutes'], p['resetsAt'])] = p['usedPercent']
            for k in [k for k in gecmis if int(k.split(':')[1]) < simdi - 60 * 86400]:
                del gecmis[k]
        try:
            os.makedirs(os.path.dirname(yol), exist_ok=True)
            with open(yol, 'w', encoding='utf-8') as f:
                json.dump(d, f)
        except OSError:
            pass
    biten = [{'tool': 'claude', 'minutes': int(k.split(':')[0]), 'resetsAt': int(k.split(':')[1]), 'usedPercent': v}
             for k, v in sorted((d.get('gecmis') or {}).items()) if int(k.split(':')[1]) <= simdi]
    # süresi geçen pencere listede kalır: arayüz "yenilendi" gösterir. Uzun süre okunamadıysa tahmine dönülür.
    canli = d.get('pencereler')
    if not canli or simdi - d['olculdu'] > 86400:
        return None, biten
    kayit = datetime.datetime.fromtimestamp(d['olculdu'], datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    return {'tool': 'claude', 'recordedAt': kayit, 'plan': None, 'windows': canli}, biten


def codex_limitleri():
    """Codex kayıtlarındaki en yeni oran sınırı ölçümü (istek göndermez). Kayıt eski olabilir: zamanı döner.
    Son değişen dosyanın değil, son 20 dosyadaki en yeni ölçümün alınması gerekir: bir alt ajanın kaydı üst konuşmayla
    aynı anda kapanır ama son ölçümü daha eskidir (%64 göründü, gerçekte %100'de kesilmişti). Limit dolunca Codex
    yüzdesiz bir "premium" kaydı yazar; yüzdesi olan son kayıt sayılır."""
    def zaman(yol):
        try:
            return os.path.getmtime(yol)
        except OSError:   # tarama ile sıralama arasında silinmiş ya da taşınmış
            return 0
    dosyalar = sorted(glob.glob(os.path.join(defter.codex_home(), 'sessions/**/*.jsonl'), recursive=True),
                      key=zaman, reverse=True)[:20]
    en_yeni = None
    for yol in dosyalar:
        son = None
        try:
            with open(yol, encoding='utf-8', errors='replace') as f:
                for satir in f:
                    if '"rate_limits"' not in satir:
                        continue
                    try:
                        d = json.loads(satir)
                    except ValueError:
                        continue
                    p = d.get('payload')
                    r = p.get('rate_limits') if isinstance(p, dict) and p.get('type') == 'token_count' else None
                    if isinstance(r, dict) and (r.get('primary') or r.get('secondary')):
                        son = (d.get('timestamp'), r)
        except OSError:
            continue
        if son and (en_yeni is None or (son[0] or '') > (en_yeni[0] or '')):
            en_yeni = son
    if en_yeni:
        t, r = en_yeni
        pencereler = []
        for anahtar, ad in (('primary', '5h'), ('secondary', 'weekly')):
            v = r.get(anahtar) or {}
            if v:
                pencereler.append({'id': ad, 'usedPercent': _sayi(v.get('used_percent')),
                                   'windowMinutes': _sayi(v.get('window_minutes')),
                                   'resetsAt': _sayi(v.get('resets_at'))})
        return {'tool': 'codex', 'recordedAt': t, 'plan': r.get('plan_type'), 'windows': pencereler}
    return None


_IS_ADI = re.compile(r'^\d{8}-\d{4}-')
_ATLA = {'node_modules', 'Library', 'Applications', '__pycache__', 'venv', 'target', 'dist'}
_KAYIT_UST = 4 * 1024 * 1024


def _korumali_degil(yol):
    """Masaüstü/Belgeler/İndirilenler/iCloud'a (symlink üzerinden de) hiç girilmez."""
    ev = os.path.realpath(ozet.EV)
    hedef = os.path.realpath(yol)
    yasak = [os.path.join(ev, ad) for ad in ('Desktop', 'Documents', 'Downloads', 'Library/Mobile Documents')]
    return not any(hedef == p or hedef.startswith(p + os.sep) for p in yasak)


def _json_oku(yol):
    try:
        if os.path.islink(yol) or not os.path.isfile(yol) or os.path.getsize(yol) > _KAYIT_UST:
            return None
        with open(yol, encoding='utf-8') as f:
            d = json.load(f)
        return d if isinstance(d, dict) else None
    except (OSError, ValueError):
        return None


def orkestra_kayitlari():
    """Orkestra eki: proje kökü altındaki <proje>/.orkestra/<YYYYMMDD-HHMM-iş>/kayit*.json lane kayıtları.
    Yalnız okunur; derinlik sınırlı, gizli klasör ve korumalı kişisel klasörlere girilmez. Önce başlangıç
    kayıtları, sonra aynı adlı `-bitir.json` güncellemeleri uygulanır. Brif/rapordaki olası sırlar maskelenir."""
    kok = ozet.DEV
    if not os.path.isdir(kok) or not _korumali_degil(kok):
        return []
    out = []
    for dizin, altlar, _ in os.walk(kok, followlinks=False):
        derinlik = dizin[len(kok):].count(os.sep)
        bulundu = '.orkestra' in altlar
        altlar[:] = [a for a in altlar if derinlik < 4 and not a.startswith('.') and a not in _ATLA]
        if not bulundu:
            continue
        orkk = os.path.join(dizin, '.orkestra')
        if os.path.islink(orkk) or not _korumali_degil(orkk):
            continue
        proje = os.path.basename(dizin)
        for is_ in sorted(os.listdir(orkk)):
            klasor = os.path.join(orkk, is_)
            if not _IS_ADI.match(is_) or os.path.islink(klasor) or not os.path.isdir(klasor):
                continue
            dosyalar = sorted(f for f in os.listdir(klasor) if f.startswith('kayit') and f.endswith('.json'))
            taban = {}
            for f in dosyalar:
                if not f.endswith('-bitir.json'):
                    d = _json_oku(os.path.join(klasor, f))
                    if d is not None:
                        taban[f[:-5]] = d
            for f in dosyalar:
                if f.endswith('-bitir.json'):
                    d = _json_oku(os.path.join(klasor, f))
                    if d is not None:
                        taban.setdefault(f[:-len('-bitir.json')], {}).update(d)
            sohbet = next((d.get('sohbet') for d in taban.values() if d.get('sohbet')), None)
            is_adi = next((d.get('isAdi') for d in taban.values() if d.get('isAdi')), None)
            for k, d in taban.items():
                d = dict(d, id='%s/%s/%s' % (proje, is_, k))
                d.setdefault('is', is_)
                d['sohbet'] = d.get('sohbet') or sohbet or proje
                if is_adi and not d.get('isAdi'):
                    d['isAdi'] = is_adi
                for alan in ('prompt', 'reply'):
                    if isinstance(d.get(alan), str):
                        d[alan] = ozet.GIZLI.sub('[gizlendi]', d[alan])
                out.append(d)
    return out


def defter_yolu():
    """Çağrı defteri kalıcıdır (Caches değil): silinen ham kayıtların çağrıları burada sayılmaya devam eder."""
    if os.environ.get('TOKEN_COUNTER_LEDGER'):
        return os.path.expanduser(os.environ['TOKEN_COUNTER_LEDGER'])
    return os.path.join(ozet._veri_dizini(), 'usage-ledger.json')


def _proje_bulucu():
    projeler = ozet.dev_projeleri()
    on_ek = re.sub(r'[^A-Za-z0-9]', '-', ozet.DEV) + '-'

    def bul(cwd, slug):
        if cwd:
            return ozet.proje_bul(cwd, [], projeler)[0]
        if slug and slug.startswith(on_ek) and len(slug) > len(on_ek):
            return ozet.kok_proje(slug[len(on_ek):])
        return 'genel'
    return bul


def _defter_kayitlari(d):
    """Oturum dosyası -> çağrı sayısı. Ad yolsuz ve uzantısız: arşive taşınan ya da .zst olan kayıt kayıp sayılmaz."""
    say = {}
    for yol, e in {**(d.get('unread') or {}), **(d.get('files') or {})}.items():
        v = e.get('data') or {}
        n = sum(len(t) for t in v['turns']) if 'turns' in v else len(v.get('calls') or ())
        ad = os.path.basename(yol).split('.')[0]
        if n:
            say[ad] = max(n, say.get(ad, 0))
    return say


def defter_deposu():
    yol = defter_yolu()
    return yedek.Store(yol, ozet.yedek_klasoru(yol, 'usage-ledger'), _defter_kayitlari)


def kullanim(kalici=True):
    """CodeBurn hesap kurallarıyla çağrı defteri (usage_ledger.py): gün × araç × model × proje × oturum."""
    depo = defter_deposu()
    onbellek = depo.load()
    if not kalici:
        onbellek['v'] = None   # diskteki her kayıt yeniden okunur; ham kaydı silinmişler defterden sayılmaya devam eder
    saatlik, claude_limit, sinyal = {}, {}, {}
    satirlar, oturumlar, fiyatsiz = defter.build(onbellek, _proje_bulucu(), saatlik, claude_limit, sinyal)
    if kalici:
        try:
            depo.save(onbellek)
            depo.backup(onbellek)
        except OSError:
            pass
    aktarim = cb_aktar.load(ozet._veri_dizini())
    if aktarim:
        ek = cb_aktar.adjust(aktarim['rows'], satirlar)
        satirlar = satirlar + ek
        for r in ek:
            oturumlar.setdefault(r[4], {'tool': r[1], 'project': r[3], 'title': 'CodeBurn · %s' % r[0],
                                       'start': r[0] + 'T00:00:00Z', 'end': r[0] + 'T23:59:59Z'})
    return {
        'method': 'codeburn-0.9.27',
        'imported': {k: aktarim[k] for k in ('source', 'importedAt', 'lastComputedDate')} if aktarim else None,
        'columns': ['day', 'tool', 'model', 'project', 'session', 'calls', 'input', 'output', 'cacheWrite',
                    'cacheRead', 'costUSD', 'unpricedCalls', 'compressed', 'branch'],   # compressed: 0, 1 = Codex .zst, 2/3 = CodeBurn import; branch: '' = bilinmiyor
        'rows': satirlar,
        'hourly': saatlik,   # bugün, yerel saat: [saat, araç, model, çağrı, girdi, çıktı, önb.yazma, önb.okuma, $, sıkıştırılmış]
        'sessions': oturumlar,
        'signals': sinyal,   # long-context spend, limit stops and finished limit windows
        'claudeLimit': claude_limit or None,   # 5 saatlik pencere tahmini (geçmiş limit kesintilerinden)
        'unpricedModels': [m for m in fiyatsiz if m != '<synthetic>'],
        'zstUnreadable': defter.zst_unreadable(),
    }


def yedek_durumu():
    """Ayarlar sayfası: yedek sayısı, boyutu, son yedek ve kaydı eksilen dönüm noktaları."""
    return {ad: d.info() for ad, d in _depolar().items()}


def _depolar():
    return {'ledger': defter_deposu(), 'archive': ozet._arsiv['depo'] or ozet.arsiv_deposu()}


def yedekten_ekle(ad, yedek_adi):
    """Yedekte olup bugün olmayan kayıtları geri ekler; var olan hiçbir kaydı değiştirmez. Önce bugünkü hal yedeklenir."""
    depo = _depolar()[ad]
    simdi, eski = depo.load(), depo.read_backup(yedek_adi)
    if eski is None:
        raise ValueError('backup not readable: %s' % yedek_adi)
    if not depo.writable:
        raise ValueError('the current file cannot be read; nothing was changed')
    depo.backup(simdi, force=True)
    if ad == 'archive':
        ek = {k: v for k, v in eski.items() if k not in simdi}
        simdi.update(ek)
    else:
        var = _defter_kayitlari(simdi)
        ek = {y: e for y, e in (eski.get('files') or {}).items() if y not in (simdi.get('files') or {})
              and os.path.basename(y).split('.')[0] not in var}
        # kayıtların biçimi korunur; okunamayan eski biçim 'unread' altında bekler
        simdi.setdefault('files', {}).update({y: e for y, e in ek.items() if e.get('fmt') == defter.LEDGER_FORMAT})
        if any(e.get('fmt') != defter.LEDGER_FORMAT for e in ek.values()):
            simdi.setdefault('unread', {}).update({y: e for y, e in ek.items() if e.get('fmt') != defter.LEDGER_FORMAT})
    depo.save(simdi)
    return len(ek)


def snapshot(onbellekli=True):
    yol = onbellek_yolu()
    havuz = concurrent.futures.ThreadPoolExecutor(1)   # CLI yanıtı (~2,5 sn) taramayla aynı anda beklenir
    limit = havuz.submit(claude_gercek_limit, os.path.join(os.path.dirname(yol), 'claude-limit.json'))
    havuz.shutdown(wait=False)
    sicak = onbellekli and onbellek_yukle(yol)
    oturumlar = [oturum(s) for s in ozet.hepsi()]
    if onbellekli:
        try:
            onbellek_kaydet(yol)
        except OSError:
            pass
    kul = kullanim(onbellekli)
    gercek, biten = limit.result()
    if kul.get('signals') is not None:
        kul['signals']['windows'] = kul['signals'].get('windows', []) + biten
    return {
        'schema': SEMA, 'version': SURUM,
        'generatedAt': datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
        'warmCache': bool(sicak),
        'pricing': {'method': 'LiteLLM snapshot (CodeBurn 0.9.27 rules)', 'verifiedAt': ozet.API_TARIH},
        'config': {'projectsRoot': ozet.DEV, 'configPath': ozet.ayar_yolu()},
        'usage': kul,
        'sessions': oturumlar,
        'limits': [x for x in (codex_limitleri(), gercek or claude_limit_tahmini(kul.get('claudeLimit'))) if x],
        'orkestra': {'records': orkestra_kayitlari()},
        'backups': yedek_durumu(),
    }


def main(argv=None):
    ap = argparse.ArgumentParser(prog='tokencounter', description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    alt = ap.add_subparsers(dest='komut')
    s = alt.add_parser('snapshot')
    s.add_argument('--no-cache', action='store_true')
    s.add_argument('--pretty', action='store_true')
    alt.add_parser('version')
    alt.add_parser('backups', help='list the backups of the call ledger and the conversation archive')
    rb = alt.add_parser('restore-backup', help='add back the records a backup has and the current file lacks')
    rb.add_argument('store', choices=('ledger', 'archive'))
    rb.add_argument('name', help='a name from `backups`')
    ia = alt.add_parser('import-codeburn', help='one-time: add CodeBurn day history missing from the ledger')
    ia.add_argument('--cache', help='CodeBurn daily-cache.v*.json (default: newest in ~/.cache/codeburn)')
    a = ap.parse_args(argv)
    if a.komut == 'version':
        print(json.dumps({'version': SURUM, 'schema': SEMA}))
        return 0
    if a.komut == 'backups':
        print(json.dumps({ad: dict(d.info(), folder=d.folder, names=d.names()) for ad, d in _depolar().items()}, indent=2))
        return 0
    if a.komut == 'restore-backup':
        try:
            print(json.dumps({'restored': yedekten_ekle(a.store, a.name)}))
        except (OSError, ValueError) as e:
            print(json.dumps({'error': type(e).__name__, 'message': str(e)[:300]}), file=sys.stderr)
            return 1
        return 0
    if a.komut == 'import-codeburn':
        try:
            satirlar, _, _ = defter.build(defter_deposu().load(), _proje_bulucu())
            doc = cb_aktar.run(ozet._veri_dizini(), satirlar, a.cache)
        except Exception as e:
            print(json.dumps({'error': type(e).__name__, 'message': str(e)[:300]}), file=sys.stderr)
            return 1
        ozet_ = {m: round(sum(r[10] for r in doc['rows'] if r[12] == m), 2) for m in (2, 3)}
        print(json.dumps({'imported': len(doc['rows']), 'source': doc['source'], 'usdWithCompressed': ozet_[2],
                          'usdLikeCodeBurn': ozet_[3]}))
        return 0
    if a.komut != 'snapshot':
        ap.print_usage(sys.stderr)
        return 2
    try:
        veri = snapshot(not a.no_cache)
    except Exception as e:   # arayüz dürüst hata durumu göstersin; iz yığını kişisel yol taşıyabilir
        print(json.dumps({'error': type(e).__name__, 'message': str(e)[:300]}), file=sys.stderr)
        return 1
    json.dump(veri, sys.stdout, ensure_ascii=False, indent=2 if a.pretty else None,
              separators=None if a.pretty else (',', ':'))
    sys.stdout.write('\n')
    return 0


if __name__ == '__main__':
    sys.exit(main())
