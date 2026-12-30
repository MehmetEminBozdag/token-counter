#!/usr/bin/env python3
"""Orkestra işi için yerel başlangıç, ilerleme ve bitiş kayıtları.

Şef önce baslat ile hedefi ayırır. Bekleme süresince bekle/engelle, ilk gerçek
etkinlikte devam, her doğrulanmış aşamada adim kullanır. Durum kaydı diski
değiştirmez. bitir mevcut Token Counter birleştirme sözleşmesini korur.
"""
import argparse
from contextlib import contextmanager
import datetime
import json
import os
from pathlib import Path, PurePosixPath
import re
import sys
import tempfile

KAYNAK = {'claude', 'codex', 'agy', 'sef'}
IS_TURU = {'kesif', 'kod', 'hassas', 'inceleme', 'kritik', 'frontend', 'test', 'ikinci-goz', 'plan', 'anlama',
           'plan-denetim', '3d', 'medya', 'uygulama'}
GIZLI = re.compile(r'(sk-[A-Za-z0-9_-]{20,}|gh[opsu]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|ya29\.[A-Za-z0-9._-]+'
                   r'|AIza[0-9A-Za-z_-]{30,}|AKIA[0-9A-Z]{16}|xox[bpa]-[A-Za-z0-9-]{10,}'
                   r'|eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}'
                   r'|-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----)')
SAYI = {'blockers', 'kararlar', 'turlar', 'yanlisAlarm', 'kacan', 'tur', 'exitCode'}
BOOL = {'briefSorunu', 'kullaniciDuzeltti'}


def simdi():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')


def temizle(s):
    return GIZLI.sub('[gizlendi]', s)


def oku(yol, bas=None, son=None):
    try:
        with open(yol, encoding='utf-8', errors='replace') as f:
            t = f.read()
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


@contextmanager
def kilit(dizin):
    # Aynı klasördeki iki ayrı hat, hedef çakışmasını aynı anda geçememeli.
    dosya = os.open(dizin / '.hat-kayit.lock', os.O_RDWR | os.O_CREAT | getattr(os, 'O_NOFOLLOW', 0), 0o600)
    try:
        if os.name == 'nt':
            import msvcrt
            msvcrt.locking(dosya, msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(dosya, fcntl.LOCK_EX)
        yield
    finally:
        os.close(dosya)


def yaz(yol, veri):
    fd, tmp = tempfile.mkstemp(dir=yol.parent, prefix='.hat-')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(veri, f, ensure_ascii=False, indent=1)
        os.replace(tmp, yol)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def yukle(yol):
    if yol.is_symlink() or not yol.is_file():
        hata('normal bir kayıt dosyası gerekli: ' + yol.name)
    with yol.open(encoding='utf-8') as f:
        veri = json.load(f)
    if not isinstance(veri, dict):
        hata('kayıt nesne olmalı')
    return veri


def bitis_yolu(yol):
    return yol.with_name(yol.stem + '-bitir.json')


def hedefler(yollar):
    sonuc = set()
    for ham in yollar:
        yol = PurePosixPath(ham.strip().replace(chr(92), '/'))
        if not ham.strip() or yol.is_absolute() or '..' in yol.parts or ':' in ham or '*' in ham:
            hata('--yazici proje içi göreli dosya veya klasör olmalı')
        sonuc.add(str(yol).casefold())
    return sorted(sonuc)


def ayir(a, kimlik, hedef):
    if a.cikti.exists() or a.cikti.is_symlink() or bitis_yolu(a.cikti).exists():
        hata('kayıt zaten var, durum ile kontrol et')
    for yol in a.cikti.parent.glob('kayit*.json'):
        if yol.name.endswith('-bitir.json'):
            continue
        k = yukle(yol)
        if k.get('is') != a.is_:
            continue
        if k.get('kaynak') == a.kaynak == 'sef':
            hata('ilk oturum şef olarak kayıtlı, yeni şef atanamaz')
        if doc_id(k['is'], k['lane'], k.get('tur', 0)) == kimlik:
            hata('aynı hat ve tur daha önce başlatıldı')
        if k.get('durum') == 'bitti' or bitis_yolu(yol).is_file():
            continue
        if k['lane'] == a.lane:
            hata('önceki tur henüz bitmedi')
        for x in map(PurePosixPath, hedef):
            for y in map(PurePosixPath, k.get('writeTargets', [])):
                if x == y or x in y.parents or y in x.parents:
                    hata('yazma hedefi başka bir hatta ayrıldı: ' + k['lane'])


def liste(degerler):
    return list(dict.fromkeys(temizle(x.strip()) for x in degerler if x.strip()))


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
    if a.tur < 0 or a.cikti.name.endswith('-bitir.json'):
        hata('geçersiz tur veya başlangıç dosyası')
    kimlik = doc_id(a.is_, a.lane, a.tur)
    hedef = hedefler(a.yazici)
    ayir(a, kimlik, hedef)
    k = {'is': a.is_, 'isAdi': temizle(a.isAdi.strip()), 'sohbet': temizle(a.sohbet.strip()),
         'lane': a.lane, 'tur': a.tur, 'kaynak': a.kaynak, 'model': a.model, 'isTuru': a.isTuru,
         'durum': 'calisiyor', 'status': 'running', 'startedAt': simdi(), 'label': a.lane + ' · çalışıyor',
         'prompt': oku(a.brif, bas=1500) if a.brif else temizle(a.plan or ''),
         'writeTargets': hedef, 'required': liste(a.gerekli), 'waitMs': 0, 'steps': [], 'evidence': []}
    if a.incelenen:
        k['incelenen'] = a.incelenen
    if a.kuyruk:
        beklet(k, 'kuyruk', k['startedAt'])
    yaz(a.cikti, k)
    print(kimlik)


def fark(bas, bit):
    def tarih(s):
        return datetime.datetime.fromisoformat(s.replace('Z', '+00:00'))
    return max(0, round((tarih(bit) - tarih(bas)).total_seconds() * 1000))


def sureler(k, simdi_):
    son = k.get('bitisAt') or simdi_
    toplam = fark(k['startedAt'], son)
    bekleme = k.get('waitMs', 0)
    if k.get('waitStartedAt'):
        bekleme += fark(k['waitStartedAt'], son)
    bekleme = min(bekleme, toplam)
    return {'wallMs': toplam, 'durationMs': toplam - bekleme, 'waitMs': bekleme}


def beklet(k, neden, an):
    etiket = {'kuyruk': 'kuyrukta', 'limit': 'limit bekliyor', 'arac': 'araç bekliyor', 'onay': 'onay bekliyor'}
    k.setdefault('waitStartedAt', an)
    k.update(durum='bekliyor', status={'kuyruk': 'queued', 'arac': 'blocked'}.get(neden, 'waiting'),
             waitReason=neden, label=k['lane'] + ' · ' + etiket[neden])


def bitir(a, k, an):
    v = (a.verdict or '').upper()
    basarili = not a.exit and v != 'BLOCKED'
    if k.get('status') == 'blocked' and basarili:
        hata('engelli iş başarıyla kapatılamaz')
    u = {'durum': 'bitti', 'bitisAt': an, 'exitCode': a.exit, 'status': 'done' if basarili else 'failed',
         'label': '%s · %s' % (k['lane'], v or ('OK' if a.exit == 0 else 'HATA')),
         'waitStartedAt': None, 'waitReason': None, **sureler(k, an),
         'evidence': liste(k.get('evidence', []) + a.kanit)}
    if a.rapor:
        u['reply'] = oku(a.rapor, son=40)
    for kv in a.alan or []:
        if '=' not in kv:
            hata('--alan anahtar=değer olmalı')
        ad, val = kv.split('=', 1)
        if ad in u or ad in {'question', 'missing', 'steps', 'lastStep', 'writeTargets', 'required'} or (
                ad in k and ad not in {'isTuru', 'incelenen'}):
            hata('kayıt alanı değiştirilemez: ' + ad)
        if ad in SAYI:
            val = int(val)
        elif ad in BOOL:
            val = val.lower() in ('1', 'true', 'evet', 'e')
        else:
            val = temizle(val)
        u[ad] = val
    if a.cikti.exists() or a.cikti.is_symlink():
        hata('bitiş dosyası zaten var')
    yaz(a.cikti, u)
    # Özel isimdeki eski CLI çıktılarının da ikinci kez bitirilmesini önle.
    if a.cikti.absolute() != bitis_yolu(a.kayit).absolute():
        yaz(a.kayit, {**k, **u})


def guncelle(a):
    k = yukle(a.kayit)
    kimlik = doc_id(k['is'], k['lane'], k.get('tur', 0))
    son = bitis_yolu(a.kayit)
    an = simdi()
    if son.exists():
        k.update(yukle(son))
    if a.komut == 'durum':
        print(json.dumps({**k, **sureler(k, an)}, ensure_ascii=False))
        return
    if k.get('durum') == 'bitti':
        hata('hat zaten kapalı, tekrar başlatılamaz')
    if a.komut == 'bitir':
        bitir(a, k, an)
        print(kimlik)
        return
    if a.komut == 'adim':
        if k.get('waitStartedAt') or not a.ad.strip() or not liste(a.kanit):
            hata('adım için çalışan hat, ad ve kanıt gerekli')
        ad = temizle(a.ad.strip())
        if ad in k.setdefault('steps', []):
            hata('başarılı adım tekrar kaydedilemez')
        k['steps'].append(ad)
        k.update(lastStep=ad, evidence=liste(k.get('evidence', []) + a.kanit))
    elif a.komut == 'devam':
        if not k.get('waitStartedAt'):
            hata('hat beklemede değil')
        k.update(waitMs=sureler(k, an)['waitMs'], status='running', durum='calisiyor',
                 label=k['lane'] + ' · çalışıyor', missing=[], question=None)
        k.pop('waitStartedAt')
        k.pop('waitReason', None)
    elif a.komut == 'engelle':
        if not liste(a.eksik):
            hata('eksik araç belirtilmeli')
        beklet(k, 'arac', an)
        k.update(missing=liste(a.eksik), question=temizle(a.soru),
                 evidence=liste(k.get('evidence', []) + a.kanit))
    else:
        beklet(k, a.neden, an)
    yaz(a.kayit, k)
    print(kimlik)


p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
s = p.add_subparsers(dest='komut', required=True)
b = s.add_parser('baslat')
b.add_argument('--is', dest='is_', required=True); b.add_argument('--isAdi', required=True)
b.add_argument('--sohbet', required=True); b.add_argument('--lane', required=True)
b.add_argument('--kaynak', required=True); b.add_argument('--model', required=True)
b.add_argument('--isTuru', required=True); b.add_argument('--tur', type=int, default=0)
b.add_argument('--incelenen'); b.add_argument('--brif'); b.add_argument('--plan', help='şef kaydı için plan satırı')
b.add_argument('--cikti', type=Path, required=True)
b.add_argument('--yazici', action='append', default=[])
b.add_argument('--gerekli', action='append', default=[])
b.add_argument('--kuyruk', action='store_true')
for ad in ('bekle', 'engelle', 'devam', 'adim', 'durum'):
    c = s.add_parser(ad)
    c.add_argument('--kayit', type=Path, required=True)
    if ad == 'bekle':
        c.add_argument('--neden', choices=['limit', 'kuyruk', 'onay'], required=True)
    if ad == 'engelle':
        c.add_argument('--eksik', action='append', required=True)
        c.add_argument('--soru', default='')
        c.add_argument('--kanit', action='append', default=[])
    if ad == 'adim':
        c.add_argument('--ad', required=True)
        c.add_argument('--kanit', action='append', required=True)
e = s.add_parser('bitir')
e.add_argument('--kayit', type=Path, required=True); e.add_argument('--rapor'); e.add_argument('--exit', type=int, required=True)
e.add_argument('--verdict'); e.add_argument('--alan', action='append'); e.add_argument('--cikti', type=Path, required=True)
e.add_argument('--kanit', action='append', default=[])
a = p.parse_args()
try:
    with kilit((a.cikti if a.komut == 'baslat' else a.kayit).parent):
        if a.komut == 'baslat':
            baslat(a)
        else:
            guncelle(a)
except (OSError, ValueError, KeyError, TypeError) as exc:
    hata('kayıt işlemi başarısız: ' + temizle(str(exc)))
