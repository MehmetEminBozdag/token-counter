#!/usr/bin/env python3
"""Orkestra Hattı kaydı hazırlar (doğru biçim + zorunlu alan kontrolü). Veritabanına yazmaz:
şef çıktı dosyasını ArtifactData'ya `file_path` ile verir, metin şefin bağlamından geçmez.

Lane başlarken:
  hat-kayit.py baslat --is <.orkestra klasör adı> --isAdi "Makale bölümleri" --sohbet "<şef oturum başlığı>"
      --lane A --kaynak codex|claude|agy|sef --model gpt-6.1-sol/high --isTuru kod [--tur 0] [--incelenen A]
      --brif <brif.md> --cikti <kayit-A.json>
  → stdout: doc_id. ArtifactData set: collection=exchanges, doc_id=<çıktı>, file_path=<kayit-A.json>

Lane bitince:
  hat-kayit.py bitir --kayit <kayit-A.json> --rapor <rapor-A.md> --exit 0 [--verdict DONE]
      [--alan ilkVerdict=REVISE --alan blockers=2 ...] --cikti <kayit-A-bitir.json>
  → stdout: doc_id. ArtifactData update: aynı doc_id, file_path=<kayit-A-bitir.json>, if_version=<set'in döndürdüğü>
"""
import argparse, datetime, json, os, re, sys

KAYNAK = {'claude', 'codex', 'agy', 'sef'}
IS_TURU = {'kesif', 'kod', 'hassas', 'inceleme', 'kritik', 'frontend', 'test', 'ikinci-goz', 'plan'}
GIZLI = re.compile(r'(sk-[A-Za-z0-9_-]{20,}|gh[opsu]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|ya29\.[A-Za-z0-9._-]+'
                   r'|AIza[0-9A-Za-z_-]{30,}|AKIA[0-9A-Z]{16}|xox[bpa]-[A-Za-z0-9-]{10,}'
                   r'|eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}'
                   r'|-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----)')
SAYI = {'blockers', 'turlar', 'yanlisAlarm', 'kacan', 'tur', 'exitCode'}
BOOL = {'briefSorunu', 'kullaniciDuzeltti'}


def simdi():
    return datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def temizle(s):
    return GIZLI.sub('[gizlendi]', s)


def oku(yol, bas=None, son=None):
    try:
        t = open(yol, encoding='utf-8', errors='replace').read()
    except OSError:
        return ''
    if bas:
        t = t[:bas]
    if son:
        t = '\n'.join(t.splitlines()[-son:])
    return temizle(t)


def hata(m):
    print('HATA: ' + m, file=sys.stderr)
    sys.exit(2)


def doc_id(is_, lane, tur):
    lane = {'Ş': 'SEF'}.get(lane, lane).translate(str.maketrans('ÇĞİÖŞÜçğıöşü', 'CGIOSUcgiosu'))
    d = '%s__%s__%s' % (is_, lane, tur)
    if not re.fullmatch(r'[A-Za-z0-9_\-.~:@+]{1,200}', d):
        hata('doc_id geçersiz karakter içeriyor: ' + d)
    return d


def baslat(a):
    for ad in ('is_', 'isAdi', 'sohbet', 'lane', 'kaynak', 'model', 'isTuru'):
        if not str(getattr(a, ad) or '').strip():
            hata('zorunlu alan boş: --' + ad.rstrip('_'))
    if a.kaynak not in KAYNAK:
        hata('kaynak şunlardan biri olmalı: ' + ', '.join(sorted(KAYNAK)))
    if a.isTuru not in IS_TURU:
        hata('isTuru şunlardan biri olmalı: ' + ', '.join(sorted(IS_TURU)))
    if not re.fullmatch(r'\d{8}-\d{4}-[A-Za-z0-9-]+', a.is_):
        hata('--is .orkestra klasör adı olmalı (YYYYMMDD-HHMM-kisa-ad, ör. %s-%s): %s'
             % (datetime.datetime.now().strftime('%Y%m%d-%H%M'), re.sub(r'^\d{8}(-\d{4})?-?', '', a.is_) or 'is', a.is_))
    if a.kaynak != 'sef' and not (a.brif and os.path.isfile(a.brif)):
        hata('--brif dosyası yok')
    k = {'is': a.is_, 'isAdi': a.isAdi.strip(), 'sohbet': a.sohbet.strip(), 'lane': a.lane, 'tur': a.tur,
         'kaynak': a.kaynak, 'model': a.model, 'isTuru': a.isTuru, 'durum': 'calisiyor',
         'startedAt': simdi(), 'label': '%s · çalışıyor' % a.lane,
         'prompt': oku(a.brif, bas=1500) if a.brif else (a.plan or '')}
    if a.incelenen:
        k['incelenen'] = a.incelenen
    json.dump(k, open(a.cikti, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    print(doc_id(a.is_, a.lane, a.tur))


def bitir(a):
    try:
        k = json.load(open(a.kayit, encoding='utf-8'))
    except (OSError, ValueError):
        hata('--kayit okunamadı (baslat çıktısı olmalı)')
    bit = simdi()
    try:
        bas = datetime.datetime.strptime(k['startedAt'], '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=datetime.timezone.utc)
        sure = int((datetime.datetime.now(datetime.timezone.utc) - bas).total_seconds() * 1000)
    except (KeyError, ValueError):
        sure = None
    v = (a.verdict or '').upper()
    u = {'durum': 'bitti', 'bitisAt': bit, 'exitCode': a.exit, 'label': '%s · %s' % (k['lane'], v or ('OK' if a.exit == 0 else 'HATA'))}
    if sure is not None:
        u['durationMs'] = sure
    if a.rapor:
        u['reply'] = oku(a.rapor, son=40)
    for kv in a.alan or []:
        if '=' not in kv:
            hata('--alan anahtar=değer olmalı: ' + kv)
        ad, val = kv.split('=', 1)
        if ad in SAYI:
            val = int(val)
        elif ad in BOOL:
            val = val.lower() in ('1', 'true', 'evet', 'e')
        u[ad] = val
    json.dump(u, open(a.cikti, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    print(doc_id(k['is'], k['lane'], k.get('tur', 0)))


p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
s = p.add_subparsers(dest='komut', required=True)
b = s.add_parser('baslat')
b.add_argument('--is', dest='is_', required=True); b.add_argument('--isAdi', required=True)
b.add_argument('--sohbet', required=True); b.add_argument('--lane', required=True)
b.add_argument('--kaynak', required=True); b.add_argument('--model', required=True)
b.add_argument('--isTuru', required=True); b.add_argument('--tur', type=int, default=0)
b.add_argument('--incelenen'); b.add_argument('--brif'); b.add_argument('--plan', help='şef kaydı için plan satırı')
b.add_argument('--cikti', required=True)
e = s.add_parser('bitir')
e.add_argument('--kayit', required=True); e.add_argument('--rapor'); e.add_argument('--exit', type=int, required=True)
e.add_argument('--verdict'); e.add_argument('--alan', action='append'); e.add_argument('--cikti', required=True)
a = p.parse_args()
baslat(a) if a.komut == 'baslat' else bitir(a)
