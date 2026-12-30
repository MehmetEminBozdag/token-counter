#!/usr/bin/env python3
"""Yerel medya kanıtı. python3 -I medya.py PROJE kayit.mp4 kanit --kare 0,1.25 --ses 0:15

Yollar proje köküne göre, çıktı yeni bir dizin. Kareler saniye, ses başlangıç:süre.
Seçenek verilmezse yalnız akışlar ve süre kaydedilir. Ağ, kabuk veya model kullanılmaz.
"""
import argparse
import array
import contextlib
import json
import math
import os
import re
import selectors
import shutil
import stat
import subprocess
import sys
import time
import wave

FORMAT = {'.mp4': 'mov', '.mov': 'mov', '.m4v': 'mov', '.m4a': 'mov', '.webm': 'matroska',
          '.mkv': 'matroska', '.wav': 'wav', '.mp3': 'mp3', '.flac': 'flac', '.ogg': 'ogg', '.opus': 'ogg'}
BIN = '/opt/homebrew/bin:/usr/local/bin:/usr/bin'
HZ = 16000


def _parcala(yol):
    if not isinstance(yol, str) or re.search(r'[:\\\x00-\x1f]', yol):
        raise ValueError('yerel göreli yol gerekli')
    parcalar = yol.split('/')
    if any(p in ('', '.', '..', '.git', '.orkestra-kosu') for p in parcalar):
        raise ValueError('yalnız proje içi göreli yol kabul edilir')
    return parcalar


@contextlib.contextmanager
def _dizin(kok, parcalar):
    # Her bileşeni üst dizinin açık tanıtıcısından aç. Denetim ile kullanım arasında
    # başka bir yol ya da sembolik bağlantı konulsa da onu izleme.
    bayrak = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(kok, bayrak)
    try:
        for ad in parcalar:
            yeni = os.open(ad, bayrak, dir_fd=fd)
            os.close(fd)
            fd = yeni
        yield fd
    finally:
        os.close(fd)


def _saniye(s):
    if not re.fullmatch(r'[0-9]{1,6}(?:\.[0-9]{1,6})?', s):
        raise ValueError('zamanlar pozitif ondalık saniye veya sıfır olmalı')
    return float(s)


def _istek(is_):
    if set(is_) - {'arac', 'dosya', 'cikti', 'kare', 'ses'}:
        raise ValueError('bilinmeyen medya seçeneği')
    kaynak = _parcala(is_.get('dosya'))
    hedef = _parcala(is_.get('cikti'))
    bicim = FORMAT.get(os.path.splitext(kaynak[-1])[1].lower())
    if not bicim:
        raise ValueError('desteklenmeyen medya biçimi')
    kareler = [_saniye(x) for x in is_['kare'].split(',')] if 'kare' in is_ else []
    if len(kareler) > 12:
        raise ValueError('en çok 12 kare')
    ses = [_saniye(x) for x in is_['ses'].split(':')] if 'ses' in is_ else None
    if ses is not None and (len(ses) != 2 or not 0 < ses[1] <= 120):
        raise ValueError('ses=başlangıç:süre, en çok 120 saniye')
    return kaynak, hedef, bicim, kareler, ses


def _calistir(f, arac, arg, son, sinir):
    exe = shutil.which(arac, path=BIN)
    if not exe:
        raise RuntimeError(arac + ' kurulu değil')
    f.seek(0)
    # Girdi yalnız stdin'deki seek edilebilir fd. Alt oynatma listesi, file:, URL ve
    # .mov dış izleri kapalı. FFREPORT vb. ortam değişkenleri de devralınmaz.
    komut = [exe, '-v', 'error', '-max_alloc', '134217728'] + arg
    with subprocess.Popen(komut, stdin=f, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          cwd='/', env={'PATH': BIN, 'LC_ALL': 'C'}) as p, selectors.DefaultSelector() as sel:
        out, err = bytearray(), bytearray()
        sel.register(p.stdout, selectors.EVENT_READ, (out, sinir))
        sel.register(p.stderr, selectors.EVENT_READ, (err, 512 * 1024))
        try:
            while sel.get_map():
                hazir = sel.select(max(0, son - time.monotonic()))
                if not hazir or time.monotonic() > son:
                    raise TimeoutError('medya süre sınırı')
                for key, _ in hazir:
                    veri = os.read(key.fd, 65536)
                    if not veri:
                        sel.unregister(key.fd)
                        continue
                    tampon, ust = key.data
                    tampon.extend(veri)
                    if len(tampon) > ust:
                        raise RuntimeError('medya çıktı boyutu sınırı')
            if p.wait(timeout=max(0, son - time.monotonic())):
                raise RuntimeError(arac + ' girdiyi işleyemedi, biçimi ve fd: desteğini kontrol et')
        finally:
            if p.poll() is None:
                p.kill()
    return out, err


def _ayir(f, giris, zaman, tur, son, sure=None):
    bas = ['-nostdin', '-copyts', '-start_at_zero', '-threads', '2', '-ss', f'{zaman:.6f}']
    if tur == 'video':
        ayar = ['-map', '0:V:0', '-frames:v', '1', '-fps_mode', 'passthrough', '-enc_time_base:v', 'filter',
                '-vf', "scale=w='min(1280,iw)':h='min(1280,ih)':force_original_aspect_ratio=decrease",
                '-pix_fmt', 'rgb24', '-c:v', 'png', '-f', 'image2pipe']
        sinir = 6 * 1024 * 1024
    else:
        bas.extend(['-t', f'{sure:.6f}'])
        ayar = ['-map', '0:a:0', '-ar', str(HZ), '-ac', '1', '-f', 's16le']
        sinir = 120 * HZ * 2
    # Kare saati gerçek sunum zamanıdır. Örneğin 5 fps videoda 1.25 isteği 1.4 s döndürebilir.
    istatistik = ['-stats_mux_pre', 'pipe:2', '-stats_mux_pre_fmt', '{pts} {tb}']
    veri, iz = _calistir(f, 'ffmpeg', bas + giris + ayar + istatistik + ['pipe:1'], son, sinir)
    pts = re.match(rb'(-?\d+) (\d+)/(\d+)\n', iz)
    if not veri or not pts or int(pts[3]) == 0:
        raise ValueError('belirtilen zamanda ' + tur + ' alınamadı')
    return veri, round(int(pts[1]) * int(pts[2]) / int(pts[3]), 6)


def _ses_olc(pcm, bas):
    ornek = array.array('h', pcm)
    if sys.byteorder != 'little':
        ornek.byteswap()
    sessiz = []
    toplam = 0
    tepe = 0
    for i in range(0, len(ornek), HZ // 10):
        parca = ornek[i:i + HZ // 10]
        guc = sum(x * x for x in parca)
        toplam += guc
        tepe = max(tepe, abs(min(parca)), abs(max(parca)))
        if guc / len(parca) <= 32768 ** 2 * 1e-5:  # -50 dBFS RMS, 100 ms pencereler
            a, b = round(bas + i / HZ, 6), round(bas + (i + len(parca)) / HZ, 6)
            if sessiz and sessiz[-1][1] == a:
                sessiz[-1][1] = b
            else:
                sessiz.append([a, b])

    def db(x):
        return round(20 * math.log10(x / 32768), 2) if x else None

    return {'baslangicSn': bas, 'sureSn': len(ornek) / HZ, 'ornekHz': HZ, 'kanal': 'ilk ses akışı, mono karışım',
            'tepeDbfs': db(tepe), 'rmsDbfs': db(math.sqrt(toplam / len(ornek))),
            'sessizlikEsigiDbfs': -50, 'pencereMs': 100, 'sessizAraliklarSn': sessiz}


def _yeni(fd, ad):
    return os.fdopen(os.open(ad, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd), 'wb')


def hazirla(kok, is_):
    kaynak, hedef, bicim, kareler, ses = _istek(is_)
    kok = os.path.realpath(kok)
    son = time.monotonic() + 120
    giris = ['-protocol_whitelist', 'fd', '-f', bicim]
    if bicim == 'mov':
        giris.extend(['-enable_drefs', '0', '-use_absolute_path', '0'])
    giris.extend(['-i', 'fd:'])
    with _dizin(kok, kaynak[:-1]) as ust:
        fd = os.open(kaynak[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=ust)
    with os.fdopen(fd, 'rb', buffering=0) as f, _dizin(kok, hedef[:-1]) as ust:
        st = os.fstat(f.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or not 0 < st.st_size <= 8 * 1024 ** 3:
            raise ValueError('tek bağlantılı, boş olmayan yerel medya gerekli, en çok 8 GiB')
        if f.read(64).lstrip().startswith((b'#EXTM3U', b'ffconcat', b'<?xml', b'<MPD')):
            raise ValueError('oynatma listesi kabul edilmez')
        alanlar = 'format=duration,start_time:stream=index,codec_type,codec_name,width,height,sample_rate,channels,avg_frame_rate'
        bilgi = json.loads(_calistir(f, 'ffprobe', ['-show_entries', alanlar, '-of', 'json'] + giris, son, 131072)[0])
        sure = float(bilgi.get('format', {}).get('duration') or 0)
        turler = {s.get('codec_type') for s in bilgi.get('streams', [])}
        if not math.isfinite(sure) or sure <= 0 or not turler.intersection({'video', 'audio'}):
            raise ValueError('medya akışı veya süresi doğrulanamadı')
        if kareler and ('video' not in turler or max(kareler) >= sure):
            raise ValueError('video yok veya kare zamanı aralık dışında')
        if ses and ('audio' not in turler or sum(ses) > sure + 0.001):
            raise ValueError('ses yok veya ses zamanı aralık dışında')
        rapor = {'surum': 1, 'dosya': is_['dosya'], 'sureSn': sure, 'akislar': bilgi['streams'], 'kareler': []}
        os.mkdir(hedef[-1], 0o700, dir_fd=ust)
        cik = os.open(hedef[-1], os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=ust)
        try:
            for i, t in enumerate(kareler, 1):
                png, gercek = _ayir(f, giris, t, 'video', son)
                ad = f'kare-{i:02d}.png'
                with _yeni(cik, ad) as out:
                    out.write(png)
                rapor['kareler'].append({'dosya': ad, 'istekSn': t, 'zamanSn': gercek})
            if ses:
                pcm, gercek = _ayir(f, giris, ses[0], 'ses', son, ses[1])
                with _yeni(cik, 'ses.wav') as out, wave.open(out, 'wb') as wav:
                    wav.setparams((1, 2, HZ, 0, 'NONE', 'not compressed'))
                    wav.writeframes(pcm)
                rapor['ses'] = {'dosya': 'ses.wav', 'istekSn': ses, **_ses_olc(pcm, gercek)}
            if os.fstat(f.fileno()).st_mtime_ns != st.st_mtime_ns:
                raise RuntimeError('işlem sırasında girdi değişti')
            with _yeni(cik, 'manifest.json') as out:
                out.write(json.dumps(rapor, ensure_ascii=False, indent=2, allow_nan=False).encode())
        finally:
            os.close(cik)
    return is_['cikti'] + '/manifest.json'


def sonuc(kok, is_):
    try:
        return 0, 'tamam', 'manifest=' + hazirla(kok, is_)
    except (TimeoutError, subprocess.TimeoutExpired):
        return 124, 'sure_asimi', 'medya işlemi 120 saniyeyi aştı'
    except (OSError, ValueError) as hata:
        return 2, 'red', str(hata)
    except RuntimeError as hata:
        return 1, 'hata', str(hata)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('proje')
    parser.add_argument('dosya')
    parser.add_argument('cikti')
    parser.add_argument('--kare', default=argparse.SUPPRESS)
    parser.add_argument('--ses', default=argparse.SUPPRESS)
    istek = vars(parser.parse_args())
    kod, durum, mesaj = sonuc(istek.pop('proje'), istek)
    print(f'rc={kod} durum={durum} {mesaj}')
    sys.exit(kod)
