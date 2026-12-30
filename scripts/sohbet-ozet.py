#!/usr/bin/env python3
"""Orkestra dışı Claude Code sohbetlerinin süre, token ve görev özeti (Orkestra Hattı 2. sekme).

Kaynaklar (yalnız okur):
- Kayıt: ~/.claude/projects/*/<oturum>.jsonl ve ~/.claude/profiles/*/projects/*/<oturum>.jsonl
  (+ <oturum>/subagents/*.jsonl). Token yanıt başına bir kez (aynı requestId'li parçalar tekilleştirilir).
- Geçmiş: ~/.claude/history.jsonl. Süre ve tam istem metninden girdi tokenı tahmini (kaynak: "gecmis").
  Yanıt yoksa çıktı bilinmez. Oturum kimlikli ~/.claude.json/telemetri ek kayıtları varsa kurtarılır.
- Arşiv: ~/.claude/skills/orkestra/sohbet-arsivi.json. Claude Code kaydı silse de özet burada kalır.
Süre: aktif = görevlerin toplamı; görev = istemden o görevin son kaydına kadar (iç boşluk en çok 30 dk sayılır).
Modelin yeni istemi veya kullanım limitinin yenilenmesini beklediği süre sayılmaz. Takvim = ilk-son kayıt.
Görev: kullanıcının her istemi; b/e = başlangıç/bitiş (epoch sn), a = aktif sn, t = token, c = çıktı token,
n = araç çağrısı, m = istemin ilk 120 karakteri, x = tahmini (yalnız geçmiş).
Proje: çalışma klasörü; ev dizininde açılan sohbette istem ve araç çağrılarında en çok geçen ~/dev/<proje>.
- Codex: ~/.codex/sessions/**/*.jsonl ve archived_sessions/*.jsonl.zst (arac: "codex"); görev = tur
  (task_started -> task_complete), başlık session_index.jsonl'den. Standart API eşdeğeri güncel doğrulanmış
  tarifeden hesaplanır (abonelik faturası değil). Önbellek girdi içinde, reasoning çıktı içinde; ikinci kez eklenmez.
Maliyet (Claude): sohbetin cost-state kaydı görevlere token ağırlığıyla paylaştırılır (u); kayıttan sonraki
  istekler aynı oranla eklenir (maliyetGuncel).
  Bu native paylaştırma kesin API maliyeti değildir; maliyetUSD korunur.
  API eşdeğeri her isteğin gerçek modeli/usage/cache TTL/hız/arama kaydıyla güncel çevrimdışı tarifeden
  ayrıca hesaplanır. Alt ajanlar tekilleştirilir; bilinmeyen istekler apiFiyatsizIstek ile sayılır.
Dışarıda kalır: /orkestra çağrılan sohbetler, Codex exec/orkestra lane'leri, Hat eşitleme oturumları, yanıtsızlar.

Kullanım:
  sohbet-ozet.py --json                         tüm özetler (stdout)
  sohbet-ozet.py --senkron <dizin> [--surumler <list-dizini>]
      Değişen özetleri <dizin>/<oturum>.json olarak yazar; stdout'a ArtifactData batch `writes` dizisi basar
      (50'lik gruplar halinde, satır başına bir grup). Tüm batch'ler geçince stderr'deki `mv` ile durumu kaydet.
      --surumler: yalnız sürüm çakışmasında; ArtifactData list (collection sohbetler) out_dir'i.
  Eşitleme yapan oturumun ilk mesajında [hat-sohbet-senkron] geçer; o oturum listeye girmez.
"""
import argparse, collections, glob, hashlib, json, math, os, re, sys, datetime, importlib.util, copy
sys.dont_write_bytecode = True   # kurulu skill klasörüne incelenemeyen .pyc bırakma

EV = os.path.expanduser('~')


def ayar_yolu():
    """Kişisel ayar dosyası repoda değil: TOKEN_COUNTER_CONFIG > %APPDATA% (Windows) > ~/.config."""
    if os.environ.get('TOKEN_COUNTER_CONFIG'):
        return os.path.expanduser(os.environ['TOKEN_COUNTER_CONFIG'])
    if os.name == 'nt' and os.environ.get('APPDATA'):
        return os.path.join(os.environ['APPDATA'], 'token-counter', 'config.json')
    return os.path.join(os.environ.get('XDG_CONFIG_HOME') or os.path.join(EV, '.config'), 'token-counter', 'config.json')


def ayar_oku():
    try:
        with open(ayar_yolu(), encoding='utf-8') as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


AYAR = ayar_oku()
KOKLER = [os.path.join(EV, '.claude/projects')] + glob.glob(os.path.join(EV, '.claude/profiles/*/projects'))
GECMIS = os.path.join(EV, '.claude/history.jsonl')
_ESKI_KURULU = os.path.join(EV, '.claude/skills/orkestra')   # Orkestra skill'iyle gelen önceki konum
def _veri_dizini():
    if os.name == 'nt' and os.environ.get('APPDATA'):
        return os.path.join(os.environ['APPDATA'], 'token-counter')
    if sys.platform == 'darwin':
        return os.path.join(EV, 'Library', 'Application Support', 'token-counter')
    return os.path.join(os.environ.get('XDG_DATA_HOME') or os.path.join(EV, '.local', 'share'), 'token-counter')


# Silinmiş ham kayıtların tek kopyası: önceki Orkestra konumu varsa korunur, yoksa uygulama veri klasörü.
_ESKI_ARSIV = os.path.join(_ESKI_KURULU, 'sohbet-arsivi.json')
ARSIV = os.path.expanduser(AYAR.get('archivePath') or (
    _ESKI_ARSIV if os.path.isfile(_ESKI_ARSIV) else os.path.join(_veri_dizini(), 'session-archive.json')))
DURUM = os.path.join(_ESKI_KURULU, '.hat-sohbet-durum.json')
DEV = os.path.expanduser(AYAR.get('projectsRoot') or os.path.join(EV, 'dev'))
# Eski klasör adı -> bugünkü proje adı. Kişisel eşleme ayar dosyasındaki renamedProjects'tedir.
TASINAN = {str(k): str(v) for k, v in (AYAR.get('renamedProjects') or {}).items()}
ORKESTRA = re.compile(r'<command-name>/?orkestra</command-name>')
SENKRON_IZI = '[hat-sohbet-senkron]'
BOSLUK = 5 * 60        # görevi olmayan sohbette aktif süre için eski kural
GOREV_UST = 30 * 60    # görev içi tek boşluk bundan uzunsa (Mac uyudu, bağlantı koptu) en çok bu kadar sayılır
TAHMIN_UST = 15 * 60   # geçmiş: istemler arası boşluk bundan uzunsa görev süresi bilinmiyor sayılır
_DEV_GORELI = os.path.relpath(DEV, EV).replace(os.sep, '/')
DEV_YOL = re.compile(r'(?:%s|(?:/Users/[^/\s]+|/home/[^/\s]+|~)/%s)[/\\]([A-Za-z0-9._-]+)'
                     % (re.escape(DEV), re.escape(_DEV_GORELI)))
GIZLI = re.compile(r'(sk-[A-Za-z0-9_-]{20,}|gh[opsu]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|AKIA[0-9A-Z]{16}'
                   r'|AIza[0-9A-Za-z_-]{30,}|xox[bpa]-[A-Za-z0-9-]{10,}|eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,})'
                   r'|((?i:password|parola|şifre|secret|token|api[_-]?key)\s*[:=]\s*)\S{6,}')
_onbellek = {}   # yol -> (mtime, size, sonuç): yerel sunucu 30 sn'de bir sorar
_dort = {}       # oturum -> görev başına [girdi, çıktı, yazma, okuma]: kopya (fork) görevleri düşmek için
with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'api-tarifeler.json'), encoding='utf-8') as _f:
    _tarife_verisi = json.load(_f)
    TARIFELER = _tarife_verisi['tarifeler']
    CODEX_TARIFELER = _tarife_verisi.get('codexTarifeler', {})


API_SURUM = 'codeburn-uyum-v1'
# Arayüzdeki tarih, tarife kümesindeki son güncellemeyi gösterir.
API_TARIH = max(_tarife_verisi.get('dogrulama', '2026-11-03'), _tarife_verisi.get('codexDogrulama', ''))
API_TARIFE_IZI = hashlib.sha256(json.dumps(_tarife_verisi, sort_keys=True).encode()).hexdigest()
UZUN_BAGLAM_KURALLARI = _tarife_verisi.get('uzunBaglamKurallari', {})
FALLBACK_TARIFELER = _tarife_verisi.get('fallbackTarifeler', {})


def sayi(v):
    """Bozuk kullanım ücretsiz sayılmaz; hesap katmanı None döndürür."""
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v >= 0


def model_tarife(model):
    """Güncel resmî tarife > sabit CodeBurn snapshot; yalnız tam kimlik."""
    if model in CODEX_TARIFELER:
        return CODEX_TARIFELER[model], 'güncel tarife'
    rows = [r for r in TARIFELER if r.get('model') == model]
    if rows:
        return max(rows, key=lambda r: r.get('baslangic', '')), 'güncel tarife'
    raw = FALLBACK_TARIFELER.get(model)
    if raw:
        return dict(zip(('girdi', 'cikti', 'onbellekYazma', 'onbellekOkuma', 'hizCarpani'),
                        [v * 1e6 if v is not None and i < 4 else v for i, v in enumerate(raw)])), 'fallback'
    return None, 'bilinmiyor'


def istek_fiyat(model, p, bir_saat=0, hiz='standard', arama=0, uzun_zorla=False, kisa_zorla=False):
    """CodeBurn formülü; p cache-harici girdidir, reasoning çıktıya dahildir."""
    r, kaynak = model_tarife(model)
    if not r or len(p) != 4 or not all(sayi(n) for n in [*p, bir_saat, arama]):
        return None, 'bilinmiyor'
    r = dict(r)
    if hiz == 'fast' and not r.get('hizCarpani'):
        raw = FALLBACK_TARIFELER.get(model)
        if not raw or len(raw) < 5 or not sayi(raw[4]) or raw[4] <= 0:
            return None, 'bilinmiyor'
        r['hizCarpani'], kaynak = raw[4], 'fallback'
    elif hiz not in ('standard', 'fast', None):
        return None, 'bilinmiyor'
    yaz = max(p[2], bir_saat)
    q = [p[0], p[1], yaz - bir_saat, p[3]]
    rates = [r.get(k) for k in ('girdi', 'cikti', 'onbellekYazma', 'onbellekOkuma')]
    if any(n and not sayi(rate) for n, rate in zip(q, rates)) or (bir_saat and not sayi(r.get('onbellekYazma'))):
        return None, 'bilinmiyor'
    # GPT long-context multipliers use each request's inclusive input size.
    kural = UZUN_BAGLAM_KURALLARI.get(model)
    uzun = bool(kural and not kisa_zorla and (uzun_zorla or p[0] + yaz + p[3] > kural['esik']))
    gir_kat, cik_kat = (kural['girdiCarpani'], kural['ciktiCarpani']) if uzun else (1, 1)
    tutar = (sum(n * (rate or 0) for n, rate in zip((q[0], 0, q[2], q[3]), rates)) +
             bir_saat * (r.get('onbellekYazma1h') or (r.get('onbellekYazma') or 0) * 1.6)) * gir_kat
    tutar += p[1] * r['cikti'] * cik_kat
    # Arama sayısı sadece gerçek usage alanından; araç metninden tahmin edilmez.
    return (tutar / 1e6 + arama * .01) * (r.get('hizCarpani', 1) if hiz == 'fast' else 1), kaynak


def claude_usage(u):
    if not isinstance(u, dict) or any(k not in u or not sayi(u[k]) for k in ('input_tokens', 'output_tokens')):
        return None
    cache = u.get('cache_creation') or {}
    if not isinstance(cache, dict):
        return None
    fields = [u.get('cache_creation_input_tokens', 0), u.get('cache_read_input_tokens', 0),
              cache.get('ephemeral_5m_input_tokens', 0), cache.get('ephemeral_1h_input_tokens', 0)]
    if not all(sayi(n) for n in fields):
        return None
    yaz, oku, bes, saat = fields
    return [u['input_tokens'], u['output_tokens'], max(yaz, bes + saat), oku], saat


def claude_fiyat(model, u):
    parsed = claude_usage(u)
    if not parsed:
        return None, 'bilinmiyor'
    tools = u.get('server_tool_use') or {}
    if not isinstance(tools, dict):
        return None, 'bilinmiyor'
    return istek_fiyat(model, parsed[0], parsed[1], u.get('speed', 'standard'), tools.get('web_search_requests', 0))


def model_maliyet_ekle(out, model, p, fiyat):
    if not model:
        model = 'bilinmiyor'
    row = out.setdefault(model, dict(usd=0, istek=0, girdi=0, cikti=0, onbellekYazma=0, onbellekOkuma=0, eksikIstek=0))
    row['usd'] = round(row['usd'] + (fiyat or 0), 6)
    row['istek'] += 1
    row['eksikIstek'] += fiyat is None
    for k, n in zip(('girdi', 'cikti', 'onbellekYazma', 'onbellekOkuma'), p):
        row[k] += n if sayi(n) else 0


def model_maliyet_birlestir(rows):
    out = {}
    for models in rows:
        for model, stats in models.items():
            target = out.setdefault(model, {k: 0 for k in stats})
            for k, v in stats.items():
                target[k] = round(target.get(k, 0) + v, 6)
    return out


def api_alanlar(s, fiyatlar, fiyatsiz, kaynaklar, kapsam='tam'):
    s.update(apiTahminiUSD=round(sum(fiyatlar), 6) if fiyatlar else None,
             apiFiyatsizIstek=fiyatsiz, apiFiyatKaynak=', '.join(sorted(set(kaynaklar))) or 'bilinmiyor',
             apiHesapSurumu=API_SURUM, apiTarifeTarihi=API_TARIH, apiTarifeIzi=API_TARIFE_IZI,
             apiKapsam='kismi' if fiyatsiz and kapsam != 'ozet' else kapsam)
    return s


def codex_api_fiyat(model, p, uzun_zorla=False):
    return istek_fiyat(model, p, uzun_zorla=uzun_zorla)[0]


def codex_arsiv_fiyat(s):
    """Eski özetleri güncel karşılıkla yenile; istek/speed/cache-TTL sınırları kayıptır."""
    if s.get('apiHesapSurumu') == API_SURUM and s.get('apiTarifeIzi') == API_TARIFE_IZI:
        return
    modeller, tok = s.get('modeller') or [], s.get('token') or {}
    s.pop('apiTahminiUstUSD', None)
    s['apiModelMaliyetleri'] = {}
    if not modeller or not tok or s.get('tokenTahmini') and not s.get('token'):
        return api_alanlar(s, [], 1, ['bilinmiyor'], 'ozet')
    p = [tok.get(k, 0) for k in ('girdi', 'cikti', 'onbellekYazma', 'onbellekOkuma')]
    bas, ust, kaynaklar = [], [], []
    for m in modeller:
        r, kaynak = model_tarife(m)
        if not r or not all(sayi(x) for x in p):
            return api_alanlar(s, [], 1, ['bilinmiyor'], 'ozet')
        # Lower bound assumes short standard requests; upper includes long/fast/cache TTL uncertainty.
        low, _ = istek_fiyat(m, [0, 0, 0, 0])
        rates = [r.get(k) for k in ('girdi', 'cikti', 'onbellekYazma', 'onbellekOkuma')]
        if low is None or any(n and not sayi(rate) for n, rate in zip(p, rates)):
            return api_alanlar(s, [], 1, ['bilinmiyor'], 'ozet')
        giris = sum(n * (rate or 0) for n, rate in zip((p[0], 0, p[2], p[3]), rates))
        cikis = p[1] * r['cikti']
        bas.append((giris + cikis) / 1e6)
        kural = UZUN_BAGLAM_KURALLARI.get(m) if s.get('arac') == 'codex' else None
        if kural:
            ust.append((kural['girdiCarpani'] * giris + kural['ciktiCarpani'] * cikis) / 1e6)
        else:
            cache_ek = p[2] * (r.get('onbellekYazma') or 0) * .6 if s.get('arac') == 'claude' else 0
            ust.append((giris + cikis + cache_ek) / 1e6)
        kaynaklar.append(kaynak)
    api_alanlar(s, [min(bas)], 0, kaynaklar, 'ozet')
    s.update(apiTahminiUstUSD=round(max(ust), 6), apiOzetTahmini=True, apiAltDahil=False,
             apiSinirAciklama='Yalnız model/token özeti; bağlam aralığı standart hız içindir. İstek sınırları, hız ve arama kayıp; fatura değildir.')


_analiz_modul = None
_analiz_izi = None


def analiz_ekle(s, yol, arac):
    global _analiz_modul, _analiz_izi
    dosya = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'hat-analiz.py')
    if not os.path.isfile(dosya):
        return
    izi = os.stat(dosya).st_mtime_ns
    if izi != _analiz_izi:
        spec = importlib.util.spec_from_file_location('hat_analiz', dosya)
        _analiz_modul = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = _analiz_modul
        spec.loader.exec_module(_analiz_modul)
        _analiz_izi = izi
    s['analiz'] = _analiz_modul.analizle(yol, arac)


def analiz_cache_izi():
    dosya = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'hat-analiz.py')
    return os.stat(dosya).st_mtime_ns if os.path.isfile(dosya) else None


# Komutla çağrılan dış ajanlar (orkestra dışı da olabilir). Bölüt başına bir çağrı; döngüdeki tekrar sayılmaz.
_BOLUT = re.compile(r'&&|\|\||[;\n|]')
_DIS = [
    ('agy', 'agy-lane', re.compile(r'(?:^|[\s/])agy-lane\.sh\s+(\S+)')),
    ('codex', 'codex-lane', re.compile(r'(?:^|[\s/])codex-lane\.sh\s+(\S+)')),
    ('agy', 'agy -p', re.compile(r'(?:^|[\s/(])agy(?=\s(?:.*\s)?(?:-p|--print|--prompt)(?=\s|$))(?:.*?--model[=\s]+(\S+))?')),
    ('codex', 'codex exec', re.compile(r'(?:^|[\s/(])codex\s+exec\b(?:.*?(?:\s-m|--model)[=\s]+(\S+))?')),
    ('claude', 'claude -p', re.compile(r'(?:^|[\s/(])claude(?=\s(?:.*\s)?(?:-p|--print)(?=\s|$))(?:.*?--model[=\s]+(\S+))?')),
    ('gemini', 'gemini -p', re.compile(r'(?:^|[\s/(])gemini(?=\s(?:.*\s)?(?:-p|--prompt)(?=\s|$))(?:.*?(?:\s-m|--model)[=\s]+(\S+))?')),
]


_SARMAL = {'bash', 'sh', 'zsh', 'time', 'nohup', 'exec', 'env', 'do', 'then', 'else', '!', '{', 'command'}


def _komut_basi(bolut):
    """Bölütün asıl komutundan başlayan kısmı (ortam atamaları, bash/time/do gibi sarmalayıcılar atlanır);
    komut bir ajan değilse None. `ls agy-lane.sh`, `grep agy` gibi yalnız adı geçen satırlar sayılmaz."""
    kel = bolut.replace('(', ' ').split()
    i = 0
    while i < len(kel) and (kel[i] in _SARMAL or re.fullmatch(r'\w+=\S*', kel[i]) or kel[i].startswith('-')
                            or (kel[i - 1] == 'timeout' if i else False) or kel[i] == 'timeout'):
        i += 1
    if i >= len(kel):
        return None
    ad = kel[i].rsplit('/', 1)[-1]
    if ad not in ('agy', 'codex', 'claude', 'gemini', 'agy-lane.sh', 'codex-lane.sh'):
        return None
    return ' ' + ' '.join(kel[i:])


def dis_ajanlar(komut):
    """Kabuk komutundaki dış ajan çağrıları: [(araç, biçim, model)]. Model bilinmiyorsa ''."""
    out = []
    for bolut in _BOLUT.split(komut or ''):
        if re.search(r'\s(?:--help|-h|--version)(?:\s|$)', bolut):
            continue   # yardım/sürüm sorgusu ajan çağrısı değil
        bas = _komut_basi(bolut)
        if not bas:
            continue
        for arac, bicim, rx in _DIS:
            m = rx.search(bas)
            if m:
                model = (m.group(1) or '').strip('\'"')
                ok = re.fullmatch(r'[\w.:/-]{3,60}', model or '') and not re.search(r'\.(?:sh|md|py|json|txt|log)$', model)
                out.append((arac, bicim, model if ok else ''))
                break
    return out


def cagri_listesi(sayac):
    return [{'arac': a, 'ad': d, 'model': m, 'adet': n} for (a, d, m), n in sayac.most_common(20)]


def token_tahmin(metin):
    """Codeburn yaklaşımı: ceil(karakter / 4). Tokenizer/faturalandırma ölçümü değildir.
    Tam istem üzerinde çalışır; 120 karakterlik gösterim ve gizleme sonucu kullanılmaz.
    Bağlam tekrarları, sistem istemi, araçlar ve görseller bu alt kapsama dahil değildir.
    """
    return math.ceil(len(metin) / 4)


def api_karsiligi(model, tarih, p, tarifeler):
    """Yalnız model VE çağrı tarihinde geçerli tarife; bilinmeyen ≠ ücretsiz.
    Tarife dizisi [girdi, çıktı, önbelleğe yazma, önbellekten okuma], USD / milyon.
    """
    gun = (tarih or '')[:10]
    uygun = [r for r in tarifeler if r.get('model') == model and gun and
             r['baslangic'] <= gun < r.get('bitis', '9999-12-31')]
    if not uygun:
        return None
    r = max(uygun, key=lambda x: x['baslangic'])
    if r.get('maxGirdi') and p[0] + p[2] + p[3] > r['maxGirdi']:
        return None
    return sum(n * r[k] for n, k in zip(p, ('girdi', 'cikti', 'onbellekYazma', 'onbellekOkuma'))) / 1e6


def gecmis_istemi(d):
    """Geçmişin gömülü metin yapıştırmalarını yerine koy; hash-only ekler kurtarılamaz."""
    metin = d.get('display') or ''
    for k, v in (d.get('pastedContents') or {}).items():
        if not isinstance(v, dict) or v.get('type') != 'text' or not isinstance(v.get('content'), str):
            continue
        desen = r'\[Pasted text #' + re.escape(str(v.get('id', k))) + r'(?:\s+[^\]]*)?\]'
        metin = re.sub(desen, lambda _: v['content'], metin)
    return metin


def effort_bul(d):
    """Gerçek tur seçimi genel tercihten önce gelir; bugünkü ayar geçmişe uygulanmaz."""
    p = d.get('params') or {}
    return next((x for x in (d.get('perTurnEffort'), d.get('effort'), d.get('reasoning_effort'),
                            (p.get('output_config') or {}).get('effort'))
                 if isinstance(x, str) and x in ('none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max', 'ultra')), None)


def ek_kayitlar():
    """Eksik sohbet kimliğini açıkça taşıyan yerel kayıtlar. Ayar varsayılanı kullanılmaz.
    Kimliksiz günlük/model toplamları bir sohbete paylaştırılamaz. Hassas ayar alanları dışarı çıkmaz.
    """
    out = {}
    yollar = [os.path.join(EV, '.claude.json')] + glob.glob(os.path.join(EV, '.claude/backups/.claude.json*'))
    for yol in yollar:
        try:
            with open(yol, encoding='utf-8') as f:
                projeler = json.load(f).get('projects') or {}
        except (OSError, ValueError, AttributeError):
            continue
        if not isinstance(projeler, dict):
            continue
        for v in projeler.values():
            if not isinstance(v, dict) or not v.get('lastSessionId'):
                continue
            sid = v['lastSessionId']
            eski = out.get(sid, {})
            p = [v.get('lastTotalInputTokens'), v.get('lastTotalOutputTokens'),
                 v.get('lastTotalCacheCreationInputTokens'), v.get('lastTotalCacheReadInputTokens')]
            p_gecerli = all(isinstance(n, (int, float)) and math.isfinite(n) and n >= 0 for n in p)
            s = {'modeller': [m for m in (v.get('lastModelUsage') or {}) if m.startswith('claude-')],
                 'modelKaynak': 'oturum kimlikli Claude proje özeti'}
            if p_gecerli and sum(p) > 0:
                s['token'] = dict(zip(('girdi', 'cikti', 'onbellekYazma', 'onbellekOkuma'), p))
                s['token']['toplam'] = sum(p)
                s['tokenKaynak'] = 'Claude proje özeti (son kayıt; tamlık doğrulanamaz)'
                s['maliyetUSD'] = max(0, v.get('lastCost') or 0)
            if (sum(p) if p_gecerli else 0) >= (eski.get('token') or {}).get('toplam', 0):
                out[sid] = s
    for yol in glob.glob(os.path.join(EV, '.claude/telemetry/*.json')):
        try:
            with open(yol, encoding='utf-8', errors='replace') as f:
                for l in f:
                    try:
                        d = json.loads(l).get('event_data') or {}
                    except (ValueError, AttributeError):
                        continue
                    if not isinstance(d, dict):
                        continue
                    sid, m = d.get('session_id'), d.get('model')
                    if sid and isinstance(m, str) and m.startswith('claude-'):
                        s = out.setdefault(sid, {'modeller': [], 'modelKaynak': 'oturum kimlikli telemetri'})
                        if m not in s['modeller']:
                            s['modeller'].append(m)
        except OSError:
            continue
    return out


def ts(s):
    try:
        return datetime.datetime.fromisoformat(s.replace('Z', '+00:00')).timestamp()
    except (AttributeError, ValueError):
        return None


def iso(t):
    return datetime.datetime.fromtimestamp(t, datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def dev_projeleri():
    try:
        return {d for d in os.listdir(DEV) if os.path.isdir(os.path.join(DEV, d))} | set(TASINAN)
    except OSError:
        return set(TASINAN)


def kok_proje(ad):
    ad = re.sub(r'-ork-[A-Za-z0-9]+$', '', ad)   # orkestra worktree'si: app-ork-G -> app
    return TASINAN.get(ad, ad)


def proje_bul(cwd, metinler, projeler):
    """(proje, nasıl): nasıl = klasor | cikarim | genel."""
    if cwd and os.path.normpath(cwd) != EV:
        m = re.match(re.escape(DEV) + r'[/\\]([^/\\]+)', cwd)
        if m:
            return kok_proje(m.group(1)), 'klasor'
        if cwd.startswith('/private/tmp/') or cwd.startswith('/tmp/'):
            return 'geçici', 'klasor'
        return kok_proje(os.path.basename(os.path.normpath(cwd))), 'klasor'
    say = collections.Counter()
    for t in metinler:
        for ad in DEV_YOL.findall(t):
            if ad in projeler:
                say[kok_proje(ad)] += 1
    if say:
        ad, n = say.most_common(1)[0]
        if n >= 2 and n * 2 >= sum(say.values()):
            return ad, 'cikarim'
    return 'genel', 'genel'


def istem_temizle(s):
    s = re.sub(r'<system-reminder>[\s\S]*?</system-reminder>', ' ', s)
    s = re.sub(r'<pasted_content[^>]*>[\s\S]*?</pasted_content>', ' [yapıştırma] ', s)
    s = re.sub(r'<[^>]{1,80}>', ' ', s)
    s = GIZLI.sub(lambda m: (m.group(2) or '') + '[gizlendi]', s)
    return re.sub(r'\s+', ' ', s).strip()


def kullanici_metni(d):
    if d.get('type') != 'user' or d.get('toolUseResult') is not None:
        return ''
    c = (d.get('message') or {}).get('content')
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        return ' '.join(x.get('text', '') for x in c if isinstance(x, dict) and x.get('type') == 'text')
    return ''


def dort(u):
    """[cache-harici girdi, çıktı, toplam cache write, cache read]."""
    parsed = claude_usage(u)
    if parsed:
        return parsed[0]
    return [u.get(k, 0) if sayi(u.get(k, 0)) else 0 for k in
            ('input_tokens', 'output_tokens', 'cache_creation_input_tokens', 'cache_read_input_tokens')]


def agirlik(p):
    """Maliyet ağırlığı: girdi ve önbelleğe yazma 1, okuma 0,0256, çıktı 1,95 (Opus 5.5 cost-state kayıtlarından
    en küçük kareler; 33 oturumda ortanca sapma %2). Yalnız sohbet içi paylaştırma için: toplam gerçek kayıttan gelir."""
    return p[0] + p[2] + 0.0256 * p[3] + 1.95 * p[1]


def metin_satirlari(yol):
    with open(yol, encoding='utf-8', errors='replace') as f:
        yield from f


def tokenlar(yol):
    """Alt ajan dosyası: {requestId: (zaman, [4 token])}, tekilleştirilmiş."""
    istek = {}
    for l in metin_satirlari(yol):
        if '"assistant"' not in l:
            continue
        try:
            d = json.loads(l)
        except ValueError:
            continue
        if d.get('type') == 'assistant':
            istek[d.get('requestId') or d.get('uuid')] = (ts(d.get('timestamp') or ''), dort((d.get('message') or {}).get('usage') or {}))
    return istek


class LimitBeklemeleri:
    """Bir Claude kaydına ait duraklamalar. Ana sohbetle her ajan bağımsız çalışabilir."""
    def __init__(self):
        self.aralar = []
        self.aday = None

    def kaydet(self, d, t):
        tip = d.get('type')
        if not self.aralar or self.aralar[-1][1] is not None:
            if tip == 'assistant' and d.get('isApiErrorMessage') and d.get('error') == 'rate_limit':
                self.aralar.append((t, None))
                self.aday = None
            return
        durdu = self.aralar[-1][0]
        if t < durdu:
            return
        # Kuyruk ve görev bildirimleri çalışmayı başlatmaz. Devam istemini ancak başarılı
        # yanıt doğrular; giriş hatası veya tekrar limit gelirse o deneme de beklemeye dahildir.
        if tip == 'user' and not d.get('isCompactSummary') and d.get('promptSource') != 'system':
            metin = kullanici_metni(d).lstrip()
            if metin and not metin.startswith('<'):
                self.aday = t
        elif tip == 'assistant':
            if d.get('isApiErrorMessage'):
                self.aday = None
            else:
                self.aralar[-1] = (durdu, self.aday or t)

    def ciftler(self, z):
        """Durma ve devam da birer kayıt olduğu için aradaki ardışık çiftler tümüyle atlanır."""
        for a, b in zip(z, z[1:]):
            if b > a and (not self.aralar or not any(x <= a and (y is None or a < y) for x, y in self.aralar)):
                yield a, b

    def calisma_araliklari(self, z):
        return [(a, min(b, a + GOREV_UST)) for a, b in self.ciftler(z)]


def birlesim(araliklar):
    """Örtüşen aralıkları birleştirir: [(başla, bit)] sıralı, ayrık."""
    out = []
    for a, b in sorted(araliklar):
        if out and a <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], b))
        else:
            out.append((a, b))
    return out


def alt_ajan_adi(yol):
    """Alt ajanın işi: yanındaki agent-<id>.meta.json'daki açıklama, yoksa tür; model de oradan."""
    try:
        with open(yol[:-len('.jsonl')] + '.meta.json', encoding='utf-8') as f:
            m = json.load(f)
    except (OSError, ValueError):
        m = {}
    m = m if isinstance(m, dict) else {}
    ad = str(m.get('description') or m.get('agentType') or os.path.basename(yol)[:-6])[:120]
    return ad, str(m.get('agentType') or ''), str(m.get('model') or '')


def claude_alt_yollari(yol):
    return sorted(glob.glob(os.path.join(yol[:-6], 'subagents', '**', '*.jsonl'), recursive=True))


def claude_alt_izi(yollar):
    """İçerik okumadan child ekleme/silme/değiştirme için tree fingerprint."""
    out = []
    for yol in yollar:
        try:
            st = os.stat(yol)
        except OSError:
            out.append((yol, None))
            continue
        out.append((yol, st.st_dev, st.st_ino, st.st_mtime_ns, st.st_size))
    return tuple(out)


def ozetle(yol, projeler):
    st = os.stat(yol)
    alt_yollar = claude_alt_yollari(yol)
    alt_izi = claude_alt_izi(alt_yollar)
    o = _onbellek.get(yol)
    if o and o[0] == st.st_mtime_ns and o[1] == st.st_size and len(o) > 4 and o[3] == analiz_cache_izi() and o[4] == alt_izi:
        return o[2]
    zaman, baslik, cwd, giris, maliyet, api, cs_son, son_t = [], None, None, None, 0.0, 0, 0, 0
    orkestra = senkron = False
    istek, modeller, metinler, gorevler, gorev = {}, {}, [], [], None   # istek: requestId -> (usage, görev)
    effortler, son_effort, istek_model = collections.Counter(), None, {}
    bekleme = LimitBeklemeleri()
    cagri = collections.Counter()   # (araç, ad, model) -> adet: Agent/Task alt ajanları ve komutla çağrılan dış ajanlar
    for l in metin_satirlari(yol):
        try:
            d = json.loads(l)
        except ValueError:
            continue
        t = ts(d.get('timestamp') or '')
        tip = d.get('type')
        if tip == 'api-request':
            son_effort = effort_bul(d)
        if tip == 'custom-title' and d.get('customTitle'):
            baslik = d['customTitle']
        elif tip == 'cost-state':
            maliyet = max(maliyet, d.get('totalCostUSD') or 0)
            api = max(api, d.get('totalAPIDuration') or 0)
            cs_son = max(cs_son, son_t)   # cost-state'in zamanı yok: önceki kaydın zamanı; o ana kadarki istekler dahil
        son_t = t or son_t
        cwd = cwd or d.get('cwd')
        giris = giris or d.get('entrypoint')
        metin = kullanici_metni(d)
        if metin:
            if ORKESTRA.search(metin):
                orkestra = True
            if SENKRON_IZI in metin:
                senkron = True
            temiz = istem_temizle(metin)
            # Bağlam sıkıştırma özeti ("This session is being continued…") istem değildir: eski bir zaman damgasıyla
            # yazılır, görev başlatırsa görevi saatlerce geriye uzatır.
            if temiz and not metin.lstrip().startswith('<') and t and not d.get('isCompactSummary'):
                son_effort = None
                metinler.append(temiz)
                if gorev:   # istemle aynı anda yazılan yan kayıtlar önceki görevi uzatmasın
                    gorev['z'] = [x for x in gorev['z'] if x < t - 1] or [gorev['b']]
                gorev = {'b': t, 'z': [t], 'm': temiz[:120], 'arac': set()}
                gorevler.append(gorev)
        if t:
            bekleme.kaydet(d, t)
            zaman.append(t)
            if gorev and t >= gorev['b']:
                gorev['z'].append(t)
        if tip == 'assistant':
            m = d.get('message') or {}
            ef = effort_bul(d) or son_effort
            if ef:
                effortler[ef] += 1
                if gorev:
                    gorev['effort'] = ef
            rid = d.get('requestId') or m.get('id') or d.get('uuid')
            if rid:
                eski = istek.get(rid, ({}, gorev, t or 0))
                istek[rid] = ({**eski[0], **(m.get('usage') or {})}, eski[1], t or eski[2])
                istek_model[rid] = m.get('model') or istek_model.get(rid)
            mdl = m.get('model')
            if mdl and not mdl.startswith('<'):
                modeller[mdl] = modeller.get(mdl, 0) + 1
            for blok in m.get('content') or []:
                if isinstance(blok, dict) and blok.get('type') == 'tool_use':
                    girdi = blok.get('input') if isinstance(blok.get('input'), dict) else {}
                    if blok.get('name') in ('Agent', 'Task'):
                        tip_ = str(girdi.get('subagent_type') or 'general-purpose')[:60]
                        cagri[('claude', tip_, str(girdi.get('model') or '')[:30])] += 1
                    elif blok.get('name') == 'Bash':
                        for k in dis_ajanlar(str(girdi.get('command') or '')):
                            cagri[k] += 1
                    metinler.append(json.dumps(blok.get('input') or {}, ensure_ascii=False)[:2000])
                    if gorev:
                        gorev['arac'].add(blok.get('id'))
    sonuc = None
    if not (orkestra or senkron or not istek or not zaman):
        tok = {'girdi': 0, 'cikti': 0, 'onbellekYazma': 0, 'onbellekOkuma': 0}
        gt = collections.defaultdict(lambda: [0, 0, 0.0])   # görev -> [token, çıktı, ağırlık]
        gd = collections.defaultdict(lambda: [0, 0, 0, 0])
        w_kayitli = w_hepsi = 0.0
        def ekle(g, t_, p):
            nonlocal w_kayitli, w_hepsi
            w = agirlik(p)
            w_hepsi += w
            if t_ and t_ <= cs_son:
                w_kayitli += w
            if g is not None:
                gt[id(g)][0] += sum(p); gt[id(g)][1] += p[1]; gt[id(g)][2] += w
                gd[id(g)] = [a + b for a, b in zip(gd[id(g)], p)]
        for u, g, t_ in istek.values():
            p = dort(u)
            for k, v in zip(tok, p):
                tok[k] += v
            ekle(g, t_, p)
        tok['toplam'] = sum(tok.values())
        fiyatli, fiyatsiz, fiyat_g, eksik_g = [], 0, collections.defaultdict(float), collections.Counter()
        kaynaklar, model_maliyetleri = [], {}
        gorev_model_maliyetleri = collections.defaultdict(dict)
        for rid, (u, g_, t_) in istek.items():
            fiyat, kaynak = claude_fiyat(istek_model.get(rid), u)
            kaynaklar.append(kaynak)
            model_maliyet_ekle(model_maliyetleri, istek_model.get(rid), dort(u), fiyat)
            model_maliyet_ekle(gorev_model_maliyetleri[id(g_)], istek_model.get(rid), dort(u), fiyat)
            if fiyat is None:
                fiyatsiz += 1
                eksik_g[id(g_)] += 1
            else:
                fiyatli.append(fiyat)
                fiyat_g[id(g_)] += fiyat
        zaman.sort()
        alt = {'adet': 0, 'toplam': 0}
        gorulen = set(istek)
        ajanlar = collections.defaultdict(list)   # görev -> alt ajanlar (süre, token, maliyet, çalışma aralıkları)
        for sub in alt_yollar:
            ai = {}
            alt_bekleme = LimitBeklemeleri()
            az = []   # alt ajanın kayıt zamanları: çalıştığı süre
            with open(sub, encoding='utf-8', errors='replace') as f:
                for line in f:
                    try:
                        d = json.loads(line)
                    except ValueError:
                        continue
                    at = ts(d.get('timestamp') or '')
                    if at:
                        alt_bekleme.kaydet(d, at)
                        az.append(at)
                    m = d.get('message') or {}
                    rid = d.get('requestId') or m.get('id') or d.get('uuid')
                    if d.get('type') == 'assistant' and rid and rid not in gorulen:
                        old = ai.get(rid, ({}, None, 0))
                        ai[rid] = ({**old[0], **(m.get('usage') or {})}, m.get('model') or old[1], at or old[2])
            if ai:
                alt['adet'] += 1
            az.sort()
            ag = next((g for g in reversed(gorevler) if az and g['b'] <= az[0]), None)
            aj = None
            if ag is not None and az:
                ad, tur, amodel = alt_ajan_adi(sub)
                ar = alt_bekleme.calisma_araliklari(az)
                aj = {'ad': ad, 'tur': tur, 'model': amodel, 'b': int(az[0]), 'e': int(az[-1]),
                      'a': int(sum(b - a for a, b in ar)), 't': 0, 'apiUSD': 0.0, '_ar': ar}
                ajanlar[id(ag)].append(aj)
            for rid, (u, model, t_) in ai.items():
                gorulen.add(rid)
                p = dort(u)
                alt['toplam'] += sum(p)
                # alt ajanın tamamı onu başlatan görevde: görev toplamı ajanlarını içerir (arka planda sonraki
                # görevlerle paralel çalışsa da)
                g = ag if ag is not None else next((g for g in reversed(gorevler) if t_ and g['b'] <= t_), None)
                ekle(g, t_, p)
                fiyat, kaynak = claude_fiyat(model, u)
                kaynaklar.append(kaynak)
                model_maliyet_ekle(model_maliyetleri, model, p, fiyat)
                model_maliyet_ekle(gorev_model_maliyetleri[id(g)], model, p, fiyat)
                if fiyat is None:
                    fiyatsiz += 1
                    eksik_g[id(g)] += 1
                else:
                    fiyatli.append(fiyat)
                    fiyat_g[id(g)] += fiyat
                if aj is not None:
                    aj['t'] += sum(p)
                    aj['apiUSD'] += fiyat or 0.0
        oran = maliyet / w_kayitli if maliyet and w_kayitli else 0   # $ / ağırlık birimi
        g_out = []
        for g in gorevler:
            z = sorted(g['z'])
            # süre = sohbetin ve alt ajanlarının çalıştığı zamanların birleşimi (paralel çalışma bir kez sayılır)
            kendi = bekleme.calisma_araliklari(z)
            aj = sorted(ajanlar.get(id(g), ()), key=lambda x: x['b'])
            bir = birlesim(kendi + [r for x in aj for r in x['_ar']])
            go = {'b': int(z[0]), 'e': int(max([z[-1]] + [x['e'] for x in aj])), 'a': int(sum(b - a for a, b in bir)),
                  'ao': int(sum(b - a for a, b in kendi)),
                  't': gt[id(g)][0], 'c': gt[id(g)][1], 'n': len(g['arac']), 'm': g['m']}
            go['ar'] = [[int(a), int(b)] for a, b in bir]
            if aj:
                go['aj'] = [{k: (round(v, 6) if k == 'apiUSD' else v) for k, v in x.items() if k != '_ar'} for x in aj]
            if oran:
                go['u'] = round(oran * gt[id(g)][2], 3)
            if g.get('effort'):
                go['effort'] = g['effort']
            go['apiUSD'] = round(fiyat_g[id(g)], 6)
            go['fiyatsiz'] = eksik_g[id(g)]
            go['apiModelMaliyetleri'] = gorev_model_maliyetleri[id(g)]
            g_out.append(go)
        if g_out:   # aktif = görev süreleri; istemler arası bekleme (model bitti, sen yazmadın) sayılmaz
            aktif = sum(g['a'] for g in g_out)
        else:
            aktif = sum(b - a for a, b in bekleme.ciftler(zaman) if b - a <= BOSLUK)
        proje, nasil = proje_bul(cwd, metinler, projeler)
        oid = os.path.basename(yol)[:-6]
        _dort[oid] = [gd[id(g)] for g in gorevler]
        sonuc = {
            'sessionId': oid, 'kaynak': 'kayit',
            'baslik': baslik or (gorevler[0]['m'][:70] if gorevler else '(başlıksız)'),
            'proje': proje, 'projeNasil': nasil,
            'startedAt': iso(zaman[0]), 'bitisAt': iso(zaman[-1]),
            'takvimMs': int((zaman[-1] - zaman[0]) * 1000), 'aktifMs': int(aktif * 1000), 'apiMs': int(api),
            'istek': len(istek), 'mesaj': len(gorevler), 'modeller': sorted(modeller, key=modeller.get, reverse=True),
            'token': tok, 'altAjan': alt, 'altAjanCagri': cagri_listesi(cagri), 'maliyetUSD': round(maliyet, 2),
            'maliyetGuncel': round(oran * w_hepsi, 2) if oran else 0,   # son maliyet kaydından sonraki istekler dahil
            'giris': giris or '', 'gorevler': g_out, 'arac': 'claude',
            'effortler': list(effortler), 'modelKaynak': 'yanıt kaydı',
            'apiTahminiUSD': round(sum(fiyatli), 6) if fiyatli else None,
            'apiFiyatsizIstek': fiyatsiz, 'apiAltDahil': True,
        }
    if sonuc:
        api_alanlar(sonuc, fiyatli, fiyatsiz, kaynaklar)
        sonuc['apiModelMaliyetleri'] = model_maliyetleri
        sonuc['maliyetKaynak'] = 'cost-state kaydı; maliyetGuncel ve görev u alanı ağırlıkla interpolasyon, kesin API maliyeti değil'
        analiz_ekle(sonuc, yol, 'claude')
    _onbellek[yol] = (st.st_mtime_ns, st.st_size, sonuc, analiz_cache_izi(), alt_izi)
    return sonuc


def gecmisten(haric, projeler):
    """history.jsonl: kaydı olmayan sohbetler için istem zamanlarından tahmini özet."""
    oturum, gorulen, tekil = collections.defaultdict(list), set(), set()
    modeller = collections.defaultdict(list)
    try:
        for l in metin_satirlari(GECMIS):
            try:
                d = json.loads(l)
            except ValueError:
                continue
            sid, t, ds = d.get('sessionId'), d.get('timestamp'), (d.get('display') or '').strip()
            gorulen.add(sid)
            model_komut = re.fullmatch(r'/model\s+(claude-[\w.-]+)', ds)
            if sid and model_komut:
                m = model_komut.group(1)
                if m not in modeller[sid]:
                    modeller[sid].append(m)
            if re.match(r'^/[\w:-]+(\s+\S+)?$', ds) and not ds.startswith('/orkestra'):
                continue   # /resume, /rename x, /model gibi yerel komutlar görev değil
            if sid and ds and isinstance(t, (int, float)) and sid not in haric:
                key = (sid, t, ds)
                if key in tekil:
                    continue
                tekil.add(key)
                oturum[sid].append((t / 1000, gecmis_istemi(d), d.get('project') or ''))
    except OSError:
        return {}, set()
    out = {}
    for sid, ist in oturum.items():
        ist.sort()
        metin = [istem_temizle(x[1]) for x in ist]
        if any(x.lstrip().startswith('/orkestra') or SENKRON_IZI in x for x in metin):
            continue
        gorevler = []
        for i, (t, _, _) in enumerate(ist):
            sonraki = ist[i + 1][0] if i + 1 < len(ist) else None
            a = (sonraki - t) if sonraki and sonraki - t <= TAHMIN_UST else 60
            gorevler.append({'b': int(t), 'e': int(t + a), 'a': int(a), 'm': metin[i][:120], 'x': 1,
                            'it': token_tahmin(ist[i][1])})
        proje, nasil = proje_bul(ist[0][2], metin, projeler)
        if nasil == 'genel':   # istemde proje adı geçiyor mu ("proje-a", "proje-b" ...)
            say = collections.Counter(p for x in metin for p in projeler
                                      if len(p) >= 4 and re.search(r'(?<![\w-])' + re.escape(p) + r'(?![\w-])', x, re.I))
            if say:
                ad, n = say.most_common(1)[0]
                if n * 2 >= sum(say.values()):
                    proje, nasil = kok_proje(ad), 'cikarim'
        aktif = sum(g['a'] for g in gorevler)
        out[sid] = {
            'sessionId': sid, 'kaynak': 'gecmis', 'baslik': (metin[0] or '(başlıksız)')[:70],
            'proje': proje, 'projeNasil': nasil, 'startedAt': iso(ist[0][0]), 'bitisAt': iso(gorevler[-1]['e']),
            'takvimMs': int((gorevler[-1]['e'] - ist[0][0]) * 1000), 'aktifMs': int(aktif * 1000), 'apiMs': 0,
            'istek': 0, 'mesaj': len(gorevler), 'modeller': modeller[sid], 'token': None, 'altAjan': None, 'maliyetUSD': 0,
            'effortler': [], 'modelKaynak': 'geçmişteki /model seçimi' if modeller[sid] else None,
            'tokenTahmini': {'girdi': sum(g['it'] for g in gorevler), 'cikti': None,
                             'yontem': 'ceil(karakter/4)', 'kapsam': 'yalnız kayıtlı istem metni'},
            'giris': '', 'gorevler': gorevler, 'arac': 'claude',
        }
    return out, gorulen


CODEX = os.path.join(EV, '.codex')
CODEX_DEVAM_MESAJLARI = ('Kullanım limiti yenilendi; kaldığın yerden devam et. (otomatik devam)',
                         'İnternet bağlantısı koptuğu için yarım kaldın; bağlantı geri geldi, kaldığın yerden devam et. (otomatik devam)')
CODEX_ENJEKTE = ('# AGENTS.md', '<environment_context', '<user_instructions', '<INSTRUCTIONS', '<permissions',
                 '<turn_aborted', '<user_shell_command', '<skill')
CODEX_ILGILI = ('"session_meta"', '"turn_context"', 'task_started', 'task_complete', 'turn_aborted',
                'token_usage_record', 'token_count', '"user"', '"user_message"', 'function_call"', 'custom_tool_call"')
CODEX_OTOMATIK = ('automation_heartbeat_scheduled', 'exec')   # kullanıcının yazmadığı turlar
CODEX_OTO_ISTEM = re.compile(r'^[\w-]+ \d{4}-\d{2}-\d{2}T\d{2}:\d{2}')   # eski otomasyon turu: "<ad> <zaman> ..." 
_cdx_onbellek = {}


def codex_satirlari(yol):
    if yol.endswith('.zst'):   # arşivlenmiş oturum (Python 3.14 compression.zstd)
        from compression import zstd
        try:
            with zstd.open(yol, 'rt', encoding='utf-8', errors='replace') as f:
                yield from f
        except (zstd.ZstdError, EOFError) as exc:
            raise ValueError('Bozuk veya eksik Codex arşivi') from exc
    else:
        yield from metin_satirlari(yol)


def codex_basliklari():
    b = {}
    try:
        for l in metin_satirlari(os.path.join(CODEX, 'session_index.jsonl')):
            try:
                d = json.loads(l)
            except ValueError:
                continue
            if d.get('id') and d.get('thread_name'):
                b[d['id']] = d['thread_name']
    except OSError:
        pass
    return b


def codex_ozetle(yol, projeler, basliklar):
    """Codex oturumu -> ('oturum', özet) | ('alt', ebeveyn-id, token) | None (exec/orkestra lane'i).
    Otomatik devamda çalışma ilk model etkinliğinde, diğer turlarda task_started ile başlar."""
    st = os.stat(yol)
    o = _cdx_onbellek.get(yol)
    if o and o[0] == st.st_mtime_ns and o[1] == st.st_size and len(o) > 3 and o[3] == analiz_cache_izi():
        return o[2]
    meta, cwd, modeller, gorevler, turlar, yanit, ilk, son = None, None, {}, [], {}, set(), None, None
    effortler = collections.Counter()
    son_model = None
    son_hiz = 'standard'
    tok = {'girdi': 0, 'cikti': 0, 'onbellekYazma': 0, 'onbellekOkuma': 0}
    tok2, adim2, son_top, aktarim = dict(tok), 0, None, False
    onceki_tu = None   # tok2: eski biçim (token_count) yedeği
    gorev = None
    cagri = collections.Counter()
    ATLA = {'atla': True, 'tok': [0, 0, 0, 0], 'tok2': [0, 0, 0, 0], 'n': 0, 'm': 'x'}
    def q_of(u):
        gir, ok, yaz = (u.get(k, 0) if sayi(u.get(k, 0)) else 0 for k in ('input_tokens', 'cached_input_tokens', 'cache_write_input_tokens'))
        return [max(0, gir - ok - yaz), u.get('output_tokens', 0) if sayi(u.get('output_tokens', 0)) else 0, yaz, ok]
    def usage_gecerli(u):
        return isinstance(u, dict) and all(k in u and sayi(u[k]) for k in ('input_tokens', 'output_tokens')) and all(sayi(u.get(k, 0)) for k in ('cached_input_tokens', 'cache_write_input_tokens')) and u['input_tokens'] >= u.get('cached_input_tokens', 0) + u.get('cache_write_input_tokens', 0)
    for l in codex_satirlari(yol):
        devam_bekliyor = gorev is not None and gorev.get('kuyruk')
        if not any(k in l for k in CODEX_ILGILI) and not devam_bekliyor:
            continue
        try:
            d = json.loads(l)
        except ValueError:
            continue
        t = ts(d.get('timestamp') or '')
        if t:
            ilk, son = ilk or t, t
        tip, p = d.get('type'), d.get('payload') or {}
        alt = p.get('type') if isinstance(p, dict) else None
        if devam_bekliyor and t and (
                tip == 'token_usage_record'
                or (tip == 'event_msg' and alt == 'item_completed' and
                    (p.get('item') or {}).get('type') in ('AgentMessage', 'Reasoning', 'CommandExecution'))
                or (tip == 'response_item' and (alt in ('reasoning', 'function_call', 'custom_tool_call')
                    or (alt == 'message' and p.get('role') == 'assistant')))):
            gorev['b'] = gorev['e'] = t
            gorev['kuyruk'] = False
        if tip == 'session_meta' and meta is None:
            meta, cwd = p, p.get('cwd')
        elif tip == 'turn_context':
            son_model = p.get('model') or son_model
            son_hiz = p.get('speed') or ('fast' if p.get('service_tier') in ('fast', 'priority') else 'standard')
            modeller[p.get('model')] = modeller.get(p.get('model'), 0) + 1
            ef = effort_bul(p)
            if ef and gorev is not ATLA:
                effortler[ef] += 1
                if gorev:
                    gorev['effort'] = ef
            cwd = cwd or p.get('cwd')
        elif tip == 'event_msg' and alt == 'task_started' and t:
            tid = str(p.get('turn_id') or '')
            aktarim = aktarim or tid.startswith('external-import')
            if (p.get('turn_attribution') or {}).get('turn_trigger') in CODEX_OTOMATIK:
                gorev = ATLA   # otomasyon/exec turu: görev de token da sayılmaz
            else:
                gorev = {'b': t, 'e': t, 'm': '', 'n': 0, 'tok': [0, 0, 0, 0], 'tok2': [0, 0, 0, 0],
                         'cagrilar': [], 'cagrilar2': []}
                gorevler.append(gorev)
            turlar[tid] = gorev
        elif tip == 'event_msg' and alt in ('task_complete', 'turn_aborted'):
            g = turlar.get(str(p.get('turn_id') or '')) or gorev
            if g and t and not g.get('atla'):
                if g.pop('kuyruk', False):
                    g['b'] = t  # hiç çalışmadan kapanan otomatik devam
                g['e'] = t
        elif tip == 'event_msg' and alt == 'user_message' and gorev and not gorev['m']:
            if isinstance(p.get('message'), str) and p['message'].strip() in CODEX_DEVAM_MESAJLARI:
                gorev['m'] = p['message'].strip()
                gorev['kuyruk'] = True
        elif tip == 'response_item' and alt == 'message' and p.get('role') == 'user' and gorev and not gorev['m']:
            for c in p.get('content') or []:
                x = c.get('text') or '' if isinstance(c, dict) else ''
                if x.strip() and not x.lstrip().startswith(CODEX_ENJEKTE):
                    gorev['m'] = istem_temizle(x)[:120]
                    gorev['kuyruk'] = x.strip() in CODEX_DEVAM_MESAJLARI
                    break
        elif tip == 'response_item' and alt in ('function_call', 'custom_tool_call') and gorev:
            gorev['n'] += 1
            if p.get('name') in ('exec_command', 'shell', 'shell_command', 'local_shell'):
                try:
                    arg = json.loads(p.get('arguments') or '{}')
                except (TypeError, ValueError):
                    arg = {}
                km = arg.get('cmd') or arg.get('command') if isinstance(arg, dict) else ''
                for k in dis_ajanlar(' '.join(km) if isinstance(km, list) else str(km or '')):
                    cagri[k] += 1
        elif tip == 'token_usage_record' and (p.get('response_id') or hashlib.sha1(l.encode()).hexdigest()) not in yanit:
            yanit.add(p.get('response_id') or hashlib.sha1(l.encode()).hexdigest())
            g = turlar.get(str(p.get('turn_id') or '')) or gorev
            if g is ATLA:
                continue
            q = q_of(p.get('usage') or {})
            if p.get('model'):
                modeller[p['model']] = modeller.get(p['model'], 0) + 1
            for k, v in zip(tok, q):
                tok[k] += v
            if g:
                g['tok'] = [a + b for a, b in zip(g['tok'], q)]
                g['kayitli'] = True
                g['cagrilar'].append((p.get('model') or son_model, q, p.get('speed') or (p.get('usage') or {}).get('speed') or son_hiz, usage_gecerli(p.get('usage')), False))
        elif tip == 'event_msg' and alt == 'token_count' and isinstance(p.get('info'), dict):
            top_ = (p['info'].get('total_token_usage') or {}).get('total_tokens')
            tu = p['info'].get('total_token_usage') or {}
            if (top_ != son_top or not top_) and gorev is not ATLA and (tu or p['info'].get('last_token_usage')):
                last = p['info'].get('last_token_usage')
                if last:
                    delta = last
                else:
                    keys = ('input_tokens', 'cached_input_tokens', 'cache_write_input_tokens', 'output_tokens')
                    reset = any(tu.get(k, 0) < (onceki_tu or {}).get(k, 0) for k in ('input_tokens', 'output_tokens'))
                    delta = tu if reset else {k: max(0, tu.get(k, 0) - (onceki_tu or {}).get(k, 0)) for k in keys}
                q = q_of(delta)
                if gorev and not last:
                    gorev['sinirEksik'] = True
                adim2 += 1
                for k, v in zip(tok2, q):
                    tok2[k] += v
                if gorev:
                    gorev['tok2'] = [a + b for a, b in zip(gorev['tok2'], q)]
                    gorev['cagrilar2'].append((p.get('model') or son_model, q, p.get('speed') or son_hiz, usage_gecerli(delta), not bool(last)))
            if tu:
                onceki_tu = tu   # atlanan otomasyonlar dahil: sonraki farkın tabanı daima güncel
            son_top = top_ or son_top
    for g in gorevler:
        # Mixed formats can coexist inside a turn. Remove corresponding legacy usage,
        # preserving unmatched old-only requests instead of dropping the entire turn.
        legacy = list(g['cagrilar2'])
        for m, q, hiz, valid, _ in g['cagrilar']:
            match = next((i for i, (lm, lq, _, lv, _) in enumerate(legacy) if lm == m and lv == valid and lq == q), None)
            if match is not None:
                legacy.pop(match)
                continue
            match = next((i for i, (lm, lq, _, lv, _) in enumerate(legacy)
                          if lm == m and valid and lv and all(a >= b for a, b in zip(lq, q))), None)
            if match is not None:
                lm, lq, lh, lv, _ = legacy[match]
                legacy[match] = (lm, [a - b for a, b in zip(lq, q)], lh, lv, True)
        g['cagrilar'].extend(call for call in legacy if any(call[1]) or not call[3])
        g['tok'] = [sum(call[1][i] for call in g['cagrilar']) for i in range(4)]
        g['sinirEksik'] = any(call[4] for call in g['cagrilar'])
        fiyatlar = [istek_fiyat(m, q, hiz=hiz, kisa_zorla=sinir_eksik) if valid else (None, 'bilinmiyor')
                    for m, q, hiz, valid, sinir_eksik in g['cagrilar']]
        ustler = [istek_fiyat(m, q, hiz=hiz, uzun_zorla=sinir_eksik)[0] if valid else None
                  for m, q, hiz, valid, sinir_eksik in g['cagrilar']]
        g['usd'] = sum(x for x, _ in fiyatlar if x is not None)
        g['usdUst'] = sum(x for x in ustler if x is not None)
        g['fiyatsiz'] = sum(x is None for x, _ in fiyatlar)
        g['fiyatli'] = sum(x is not None for x, _ in fiyatlar)
        g['kaynaklar'] = [k for _, k in fiyatlar]
        g['apiModelMaliyetleri'] = {}
        for (m, q, _, _, _), (fiyat, _) in zip(g['cagrilar'], fiyatlar):
            model_maliyet_ekle(g['apiModelMaliyetleri'], m, q, fiyat)
    istek_say = len(yanit) or adim2
    tok['toplam'] = sum(sum(g['tok']) for g in gorevler) or sum(tok.values())
    sonuc = None
    if meta and not aktarim:
        kay = meta.get('source')
        if isinstance(kay, dict) and 'subagent' in kay:
            ebeveyn = ((kay.get('subagent') or {}).get('thread_spawn') or {}).get('parent_thread_id')
            sonuc = ('alt', ebeveyn, tok['toplam'], sum(g['usd'] for g in gorevler),
                     sum(g['fiyatsiz'] for g in gorevler), meta.get('id') or meta.get('session_id'),
                     model_maliyet_birlestir(g['apiModelMaliyetleri'] for g in gorevler),
                     any(g.get('sinirEksik') for g in gorevler),
                     [k for g in gorevler for k in g['kaynaklar']]) if ebeveyn else None
        elif kay != 'exec' and meta.get('originator') != 'codex_exec' and '-ork-' not in (cwd or '') and istek_say and \
                any(g['m'] and not CODEX_OTO_ISTEM.match(g['m']) for g in gorevler):
            oid = meta.get('id') or meta.get('session_id')
            # istemsiz turlar ve "<ad> <zaman>" otomasyon istemleri kullanıcının değil: eski kayıtta tetikleyici yok
            gorevler = [g for g in gorevler if g['m'] and not CODEX_OTO_ISTEM.match(g['m'])]
            tok = dict(zip(('girdi', 'cikti', 'onbellekYazma', 'onbellekOkuma'),
                           [sum(g['tok'][i] for g in gorevler) for i in range(4)]))
            tok['toplam'] = sum(tok.values())
            g_out = [{'b': int(g['b']), 'e': int(g['e']), 'a': int(max(0, g['e'] - g['b'])), 't': sum(g['tok']),
                      'c': g['tok'][1], 'n': g['n'], 'm': g['m'] or '(istem yok)',
                      'u': round(g['usd'], 6), 'apiUSD': round(g['usd'], 6), 'fiyatsiz': g['fiyatsiz'], 'apiModelMaliyetleri': g['apiModelMaliyetleri'],
                      **({'effort': g['effort']} if g.get('effort') else {})} for g in gorevler]
            proje, nasil = proje_bul(cwd, [g['m'] for g in g_out], projeler)
            mdl = [m for m in sorted(modeller, key=modeller.get, reverse=True) if m]
            sonuc = ('oturum', {
                'sessionId': oid, 'kaynak': 'kayit', 'arac': 'codex',
                'baslik': basliklar.get(oid) or (g_out[0]['m'][:70] if g_out else '(başlıksız)'),
                'proje': proje, 'projeNasil': nasil, 'startedAt': iso(ilk), 'bitisAt': iso(son),
                'takvimMs': int((son - ilk) * 1000), 'aktifMs': sum(g['a'] for g in g_out) * 1000, 'apiMs': 0,
                'istek': istek_say, 'mesaj': len(g_out), 'modeller': mdl, 'token': tok,
                'effortler': list(effortler), 'modelKaynak': 'tur bağlamı',
                'altAjan': {'adet': 0, 'toplam': 0}, 'altAjanCagri': cagri_listesi(cagri), 'maliyetUSD': 0, 'maliyetGuncel': 0,
                'apiTahminiUSD': round(sum(g['usd'] for g in gorevler), 6) if any(g['usd'] for g in gorevler) else None,
                'apiFiyatsizIstek': sum(g['fiyatsiz'] for g in gorevler),
                'apiFiyatKaynak': f'Standart API tarifesi ({API_TARIH}), güncel karşılık, abonelik faturası değil',
                'giris': meta.get('originator') or '', 'gorevler': g_out})
    if sonuc and sonuc[0] == 'oturum':
        api_alanlar(sonuc[1], [g['usd'] for g in gorevler if g['fiyatli']],
                    sum(g['fiyatsiz'] for g in gorevler), [k for g in gorevler for k in g['kaynaklar']],
                    'kismi' if any(g.get('sinirEksik') for g in gorevler) else 'tam')
        sonuc[1]['apiModelMaliyetleri'] = model_maliyet_birlestir(g['apiModelMaliyetleri'] for g in gorevler)
        if any(g.get('sinirEksik') for g in gorevler):
            sonuc[1]['apiTahminiUstUSD'] = round(sum(g['usdUst'] for g in gorevler), 6)
            sonuc[1]['apiSinirAciklama'] = 'Birikimli token farkı: istek sınırı bilinmiyor; standart kısa/uzun bağlam aralığı.'
        analiz_ekle(sonuc[1], yol, 'codex')
    _cdx_onbellek[yol] = (st.st_mtime_ns, st.st_size, sonuc, analiz_cache_izi())
    return sonuc


def codex_hepsi(projeler):
    basliklar, out, alt_oturum = codex_basliklari(), {}, {}
    yollar = glob.glob(os.path.join(CODEX, 'sessions', '**', '*.jsonl'), recursive=True) + \
        glob.glob(os.path.join(CODEX, 'archived_sessions', '*.jsonl*'))
    for yol in yollar:
        try:
            r = codex_ozetle(yol, projeler, basliklar)
        except (OSError, ValueError, ImportError):
            continue
        if r and r[0] == 'oturum':
            out[r[1]['sessionId']] = copy.deepcopy(r[1])  # parser önbelleği yalnız ana oturumu tutar
        elif r and r[0] == 'alt':
            alt_oturum[r[5] or yol] = r  # arşiv/canlı aynı alt oturumu iki kez sayma
    cocuklar = collections.defaultdict(list)
    for sid, r in alt_oturum.items():
        cocuklar[r[1]].append((sid, r))
    def alt_topla(sid, gorulen):
        toplam = [0, 0, 0., 0]
        for cid, r in cocuklar[sid]:
            if cid in gorulen:
                continue
            gorulen.add(cid)
            torun = alt_topla(cid, gorulen)
            toplam = [a + b + c for a, b, c in zip(toplam, [1, r[2], r[3], r[4]], torun)]
        return toplam
    def alt_detay(sid, gorulen):
        models, partial, sources = [], False, []
        for cid, r in cocuklar[sid]:
            if cid in gorulen:
                continue
            gorulen.add(cid)
            if len(r) > 6:
                models.append(r[6])
                partial = partial or r[7]
                sources.extend(r[8])
            childmodels, childpartial, childsources = alt_detay(cid, gorulen)
            models.append(childmodels)
            partial = partial or childpartial
            sources.extend(childsources)
        return model_maliyet_birlestir(models), partial, sources
    for sid, s in out.items():   # alt ajan iş parçacıkları ana sohbete eklenir
        alt = alt_topla(sid, {sid})
        s['altAjan'] = {'adet': alt[0], 'toplam': alt[1]}
        if alt[0]:
            s['apiTahminiUSD'] = round((s['apiTahminiUSD'] or 0) + alt[2], 6) or None
            s['apiFiyatsizIstek'] += alt[3]
            if alt[3]:
                s['apiKapsam'] = 'kismi'
        models, partial, sources = alt_detay(sid, {sid})
        if models:
            s['apiModelMaliyetleri'] = model_maliyet_birlestir([s.get('apiModelMaliyetleri', {}), models])
        if partial:
            s['apiKapsam'] = 'kismi'
        if sources:
            s['apiFiyatKaynak'] = ', '.join(sorted(set(s.get('apiFiyatKaynak', '').split(', ') + sources)))
        s['apiAltDahil'] = True
    return out


def tekillestir(canli):
    """Kopyalanan (fork) sohbet, orijinalin görevlerini aynen taşır. Aynı (başlangıç, istem) görevi bir kez sayılır:
    kopyadan görev, token, süre ve maliyet düşülür; tamamı kopya olan sohbet çıkar. Önbellekteki özet değişmez."""
    gorulen, out = set(), {}
    sira = sorted(canli.values(), key=lambda s: (s['startedAt'], '(fork)' in (s.get('baslik') or ''), s['bitisAt']))
    for s in sira:
        sid = s['sessionId']
        if s.get('arac') != 'claude' or s.get('kaynak') != 'kayit':
            out[sid] = s
            continue
        d4, kalan, cik, cik_a, cik_u = _dort.get(sid) or [], [], [0, 0, 0, 0], 0, 0.0
        for i, g in enumerate(s['gorevler']):
            k = (g['b'], g['m'][:60])
            if k in gorulen:
                cik = [a + b for a, b in zip(cik, d4[i] if i < len(d4) else [0, 0, 0, 0])]
                cik_a += g['a']
                cik_u += g.get('u', 0)
            else:
                gorulen.add(k)
                kalan.append(g)
        if len(kalan) == len(s['gorevler']):
            out[sid] = s
        elif kalan:
            s2 = dict(s, gorevler=kalan, mesaj=len(kalan), kopyaGorev=len(s['gorevler']) - len(kalan))
            tk = dict(s['token'])
            for ad, v in zip(('girdi', 'cikti', 'onbellekYazma', 'onbellekOkuma'), cik):
                tk[ad] = max(0, tk[ad] - v)
            tk['toplam'] = tk['girdi'] + tk['cikti'] + tk['onbellekYazma'] + tk['onbellekOkuma']
            s2['token'] = tk
            if s.get('apiTahminiUSD') is not None:
                s2['apiTahminiUSD'] = round(sum(g.get('apiUSD', 0) for g in kalan), 6)
                s2['apiFiyatsizIstek'] = sum(g.get('fiyatsiz', 0) for g in kalan)
                s2['apiKapsam'] = 'kismi' if s2['apiFiyatsizIstek'] else 'tam'
                s2['apiModelMaliyetleri'] = model_maliyet_birlestir(g.get('apiModelMaliyetleri', {}) for g in kalan)
            if s2.get('analiz'):
                s2['analiz'] = dict(s2['analiz'], kapsam='kismi', kapsamNotu='Fork görevleri düşüldü; analiz ham oturum kapsamındadır.')
            s2['aktifMs'] = max(0, s['aktifMs'] - cik_a * 1000)
            s2['maliyetGuncel'] = round(max(0, (s.get('maliyetGuncel') or 0) - cik_u), 2)
            s2['startedAt'] = iso(kalan[0]['b'])
            s2['takvimMs'] = max(0, int((ts(s['bitisAt']) - kalan[0]['b']) * 1000))
            out[sid] = s2
    return out


_arsiv = {'izi': None, 'veri': None, 'depo': None}


def _yedek_modulu():
    spec = importlib.util.spec_from_file_location('backup_store', os.path.join(os.path.dirname(os.path.abspath(__file__)), 'backup_store.py'))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def yedek_klasoru(yol, ad):
    """Varsayılan yerdeki dosyanın yedeği uygulama veri klasöründe (deploy, skill klasörünü eşitlerken siler);
    başka yere alınmış dosyanın yedeği kendi yanında durur."""
    if os.path.dirname(yol) in (_ESKI_KURULU, _veri_dizini()):
        return os.path.join(_veri_dizini(), 'backups', ad)
    return os.path.join(os.path.dirname(yol), 'backups', ad)


def arsiv_deposu():
    return _yedek_modulu().Store(ARSIV, yedek_klasoru(ARSIV, 'session-archive'), lambda a: {sid: 1 for sid in a})


def _arsiv_izi(arsiv):
    return hashlib.sha1(json.dumps(arsiv, sort_keys=True).encode()).hexdigest()


def hepsi():
    projeler = dev_projeleri()
    canli = {}
    for kok in KOKLER:
        for yol in glob.glob(os.path.join(kok, '*', '*.jsonl')):
            try:
                s = ozetle(yol, projeler)
            except OSError:
                continue
            if s:
                canli[s['sessionId']] = s
    canli = tekillestir(canli)
    canli.update(codex_hepsi(projeler))
    if _arsiv['veri'] is None:
        _arsiv['depo'] = arsiv_deposu()
        _arsiv['veri'] = _arsiv['depo'].load()   # bozuk dosyanın yerine son sağlam yedek; okunamayanın üzerine yazılmaz
        _arsiv['izi'] = None if _arsiv['depo'].restored else _arsiv_izi(_arsiv['veri'])
    arsiv, depo = _arsiv['veri'], _arsiv['depo']
    for sid, s in list(arsiv.items()):   # proje adları zamanla düzelir: eşlemeyi arşivde de uygula
        if s.get('projeNasil') == 'klasor' and s.get('proje') in TASINAN:
            s['proje'] = TASINAN[s['proje']]
    kayitli = set(canli) | {sid for sid, s in arsiv.items() if s.get('kaynak') == 'kayit'}
    gecmis, gorulen = gecmisten(kayitli, projeler)
    for sid, ek in ek_kayitlar().items():
        if sid in gecmis:
            s = gecmis[sid]
            if not s['modeller']:
                s['modeller'] = ek['modeller']
                s['modelKaynak'] = ek['modelKaynak']
            if ek.get('token'):
                s.update({k: v for k, v in ek.items() if k not in ('modeller', 'modelKaynak')})
    for sid in [k for k, s in arsiv.items() if s.get('kaynak') == 'gecmis' and k in gorulen]:
        del arsiv[sid]                   # geçmişte hâlâ duranlar her seferinde yeniden hesaplanır
    arsiv.update(gecmis)
    arsiv.update(canli)                  # kayıt varsa her zaman o kazanır; silinen kayıt arşivde kalır
    for s in arsiv.values():
        codex_arsiv_fiyat(s)
    izi = _arsiv_izi(arsiv)
    if izi != _arsiv['izi']:
        depo.save(arsiv)
        _arsiv['izi'] = izi
    try:
        depo.backup(arsiv)
    except OSError:
        pass                             # yedek alınamadı (disk dolu…): bir sonraki yenilemede yeniden denenir
    return sorted(arsiv.values(), key=lambda s: s['bitisAt'], reverse=True)


def surumler(dizin):
    v = {}
    if not dizin:   # boş yol glob'u çalışma klasöründen (ör. ~) özyinelemeli tarardı
        return v
    for f in glob.glob(os.path.join(dizin, '**', '*.json'), recursive=True):
        try:
            d = json.load(open(f))
        except (OSError, ValueError):
            continue
        if isinstance(d, dict) and isinstance(d.get('version'), int):
            v[os.path.basename(f)[:-5]] = d['version']
    return v


def senkron(dizin, surum_dizini):
    """Durum dosyası {oturum: {"h": özet-hash, "v": db sürümü}}. Sürüm burada izlenir, her seferinde `list` gerekmez;
    batch sürüm çakışmasıyla reddedilirse `list` out_dir'ini --surumler ile verip yeniden çalıştır."""
    os.makedirs(dizin, exist_ok=True)
    try:
        durum = json.load(open(DURUM))
    except (OSError, ValueError):
        durum = {}
    durum = {k: (v if isinstance(v, dict) else {'h': v, 'v': 1}) for k, v in durum.items()}   # eski biçim: yalnız hash
    for sid, ver in surumler(surum_dizini).items():
        durum.setdefault(sid, {'h': None})['v'] = ver
    yazilar, simdiki = [], hepsi()
    var = {s['sessionId'] for s in simdiki}
    for sid in [k for k in durum if k not in var]:   # listeden çıkan (ör. tamamı kopya) sohbet: db'den de sil
        w = {'op': 'delete', 'collection': 'sohbetler', 'doc_id': sid}
        if durum[sid].get('v'):
            w['if_version'] = durum[sid]['v']
        yazilar.append(w)
        del durum[sid]
    for s in simdiki:
        sid = s['sessionId']
        h = hashlib.sha1(json.dumps(s, sort_keys=True).encode()).hexdigest()
        eski = durum.get(sid)
        if eski and eski.get('h') == h:
            continue
        p = os.path.join(dizin, sid + '.json')
        json.dump(s, open(p, 'w', encoding='utf-8'), ensure_ascii=False)
        w = {'op': 'set', 'collection': 'sohbetler', 'doc_id': sid, 'file_path': p}
        if eski and eski.get('v'):
            w['if_version'] = eski['v']
        yazilar.append(w)
        durum[sid] = {'h': h, 'v': (eski or {}).get('v', 0) + 1}
    for i in range(0, len(yazilar), 50):
        print(json.dumps(yazilar[i:i + 50]))
    json.dump(durum, open(DURUM + '.bekleyen', 'w'))   # batch'ler başarılıysa bu DURUM'a taşınır
    print('# %d değişen sohbet; batch başarılıysa: mv %s.bekleyen %s' % (len(yazilar), DURUM, DURUM), file=sys.stderr)


if __name__ == '__main__':
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--json', action='store_true')
    ap.add_argument('--senkron')
    ap.add_argument('--surumler')
    a = ap.parse_args()
    if a.senkron:
        senkron(a.senkron, a.surumler)
    else:
        json.dump(hepsi(), sys.stdout, ensure_ascii=False, indent=1 if a.json else None)
