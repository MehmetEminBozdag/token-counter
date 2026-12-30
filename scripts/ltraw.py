#!/usr/bin/env python3
"""LTspice .raw okuyucu: sonuçları önce SAYI olarak, gerekirse grafik olarak verir (Codex kum havuzunda çalışır).

Modeller kesin değeri (tepe, son değer, eşik geçiş zamanı) resimden değil sayıdan güvenilir okur; grafik biçim içindir
(salınım, aşma, beklenmedik sıçrama). Önce `ozet`/`gecis`, şekil gerekiyorsa `ciz`.

    ltraw.py bilgi <dosya.raw>                                   analiz türü, sinyaller, nokta ve adım sayısı
    ltraw.py ozet  <dosya.raw> [--iz 'V(out),I(R1)'] [--adim 3] [--zaman 1m,2.5m]
                   transient: ilk/son/min/max/ort/rms + min/max zamanı; --zaman ile o anlardaki değer
                   AC: --zaman yerine --frekans 1k,10k → dB ve faz; ayrıca en yüksek kazanç ve -3 dB noktası
    ltraw.py gecis <dosya.raw> --iz 'V(out)' --esik 0.5 [--adim 2] [--yon yukari|asagi|hepsi]
    ltraw.py csv   <dosya.raw> --iz ... --cikti x.csv [--nokta 400] [--adim N]
    ltraw.py ciz   <dosya.raw> --iz ... --png x.png [--adim N|hepsi] [--baslik ...] [--bas 0 --bit 2m]

`.step` taramalarında her adım ayrı (adım 1'den başlar); parametreler yanındaki .log'daki ".step" satırlarından okunur.
Birimler: zaman s, gerilim V, akım A; --zaman/--esik SI ekleri kabul eder (1m, 2.5u, 10k, 1meg).
"""
import argparse
import math
import os
import re
import sys

import numpy as np

EKLER = {'f': 1e-15, 'p': 1e-12, 'n': 1e-9, 'u': 1e-6, 'µ': 1e-6, 'm': 1e-3, 'k': 1e3, 'meg': 1e6, 'g': 1e9, 't': 1e12}


def sayi(s):
    s = s.strip().lower()
    m = re.fullmatch(r'([-+]?\d*\.?\d+(?:e[-+]?\d+)?)(meg|[fpnuµmkgt])?[a-z]*', s)
    if not m:
        raise ValueError('sayı değil: ' + s)
    return float(m.group(1)) * EKLER.get(m.group(2) or '', 1.0)


def bicim(x, birim=''):
    if x is None or (isinstance(x, float) and not math.isfinite(x)):
        return '—'
    a = abs(x)
    for esik, ek in ((1e9, 'G'), (1e6, 'M'), (1e3, 'k'), (1, ''), (1e-3, 'm'), (1e-6, 'u'), (1e-9, 'n'), (1e-12, 'p')):
        if a >= esik:
            return '%.4g%s%s' % (x / esik, ek, birim)
    return '%.4g%s' % (x, birim) if x else '0' + birim


class Raw:
    def __init__(self, yol):
        self.yol = yol
        with open(yol, 'rb') as f:
            b = f.read()
        utf16 = len(b) > 1 and b[1] == 0
        enc = 'utf-16-le' if utf16 else 'latin-1'
        for isaret in ('Binary:\n', 'Binary:\r\n', 'Values:\n', 'Values:\r\n'):   # -ascii çıktısı düz metin + CRLF
            i = b.find(isaret.encode(enc))
            if i >= 0:
                self.ikili = isaret.startswith('Binary')
                bas = b[:i].decode(enc)
                veri = b[i + len(isaret.encode(enc)):]
                break
        else:
            raise SystemExit('LTspice .raw başlığı bulunamadı: ' + yol)
        h = {}
        satirlar = bas.splitlines()
        for s in satirlar:
            if ':' in s and not s.startswith('\t'):
                k, _, v = s.partition(':')
                h[k.strip().lower()] = v.strip()
        self.analiz = h.get('plotname', '')
        self.bayrak = h.get('flags', '').lower().split()
        n = int(h.get('no. variables', '0'))
        self.nokta = int(h.get('no. points', '0'))
        vi = next(i for i, s in enumerate(satirlar) if s.strip().lower().startswith('variables:'))
        self.adlar, self.turler = [], []
        for s in satirlar[vi + 1:vi + 1 + n]:
            p = s.split()
            self.adlar.append(p[1])
            self.turler.append(p[2] if len(p) > 2 else '')
        self.karmasik = 'complex' in self.bayrak
        self.veri = self._ikili(veri, n) if self.ikili else self._ascii(veri.decode(enc), n)
        x = np.abs(self.veri[:, 0].real) if self.karmasik else np.abs(self.veri[:, 0])
        self.x = x
        # .step: eksen geriye dönünce yeni adım
        sinir = [0] + [i for i in range(1, len(x)) if x[i] < x[i - 1]] + [len(x)]
        self.adimlar = [(sinir[i], sinir[i + 1]) for i in range(len(sinir) - 1) if sinir[i + 1] > sinir[i]]
        self.parametreler = self._step_log()

    def _ikili(self, veri, n):
        if self.karmasik:
            d = np.frombuffer(veri[:self.nokta * n * 16], dtype='<c16')
            return d.reshape(self.nokta, n)
        if 'double' in self.bayrak:
            d = np.frombuffer(veri[:self.nokta * n * 8], dtype='<f8')
            return d.reshape(self.nokta, n) if 'fastaccess' not in self.bayrak else d.reshape(n, self.nokta).T
        if 'fastaccess' in self.bayrak:   # sütun sütun: önce tüm zaman (f8), sonra her sinyal (f4)
            t = np.frombuffer(veri[:self.nokta * 8], dtype='<f8')
            kalan = np.frombuffer(veri[self.nokta * 8:self.nokta * 8 + self.nokta * (n - 1) * 4], dtype='<f4')
            return np.column_stack([t] + [kalan[i * self.nokta:(i + 1) * self.nokta].astype('f8') for i in range(n - 1)])
        dt = np.dtype([('t', '<f8')] + [('v%d' % i, '<f4') for i in range(1, n)])
        d = np.frombuffer(veri[:self.nokta * dt.itemsize], dtype=dt)
        return np.column_stack([d['t']] + [d['v%d' % i].astype('f8') for i in range(1, n)])

    def _ascii(self, metin, n):
        degerler = []
        for parca in metin.split():
            if ',' in parca:   # AC: re,im
                r, i = parca.split(',')
                degerler.append(complex(float(r), float(i)))
            else:
                try:
                    degerler.append(float(parca))
                except ValueError:
                    pass
        # her nokta: indeks + n değer
        d = np.array(degerler, dtype=complex if self.karmasik else float)
        d = d[: self.nokta * (n + 1)].reshape(self.nokta, n + 1)[:, 1:]
        return d

    def _step_log(self):
        log = os.path.splitext(self.yol)[0] + '.log'
        if not os.path.isfile(log):
            return []
        with open(log, 'rb') as f:
            b = f.read()
        metin = b.decode('utf-16-le' if len(b) > 1 and b[1] == 0 else 'latin-1', 'replace')
        return [s.strip()[6:].strip() for s in metin.splitlines() if s.strip().lower().startswith('.step')]

    def iz(self, ad):
        for i, a in enumerate(self.adlar):
            if a.lower() == ad.lower():
                return i
        raise SystemExit('sinyal yok: %s (var: %s)' % (ad, ', '.join(self.adlar[1:])))

    def adim(self, k):
        a, b = self.adimlar[k]
        return self.x[a:b], self.veri[a:b]

    def adim_adi(self, k):
        if len(self.adimlar) == 1:
            return ''
        return 'adım %d%s' % (k + 1, (' (%s)' % self.parametreler[k]) if k < len(self.parametreler) else '')


def secili(r, iz):
    return [r.iz(a.strip()) for a in iz.split(',')] if iz else list(range(1, len(r.adlar)))


def adimlar(r, adim):
    if adim in (None, '', 'hepsi'):
        return range(len(r.adimlar))
    k = int(adim) - 1
    if not 0 <= k < len(r.adimlar):
        raise SystemExit('adım 1..%d' % len(r.adimlar))
    return [k]


def birim(r, i):
    t = r.turler[i]
    return 'V' if t == 'voltage' else 'A' if 'current' in t else ''


def k_bilgi(r, _a):
    tur = 'AC' if r.karmasik else r.analiz
    print('analiz: %s · nokta: %d · adım: %d · biçim: %s%s' % (
        tur, r.nokta, len(r.adimlar), 'ikili' if r.ikili else 'ascii', (' · ' + ' '.join(r.bayrak)) if r.bayrak else ''))
    print('eksen: %s %s → %s' % (r.adlar[0], bicim(float(r.x.min()), 'Hz' if r.karmasik else 's'),
                                 bicim(float(r.x.max()), 'Hz' if r.karmasik else 's')))
    print('sinyaller: ' + ', '.join(r.adlar[1:]))
    for k, p in enumerate(r.parametreler[:50]):
        print('  adım %d: %s' % (k + 1, p))


def k_ozet(r, a):
    for k in adimlar(r, a.adim):
        x, d = r.adim(k)
        if r.adim_adi(k):
            print('— ' + r.adim_adi(k))
        for i in secili(r, a.iz):
            y = d[:, i]
            br = birim(r, i)
            if r.karmasik:
                db = 20 * np.log10(np.maximum(np.abs(y), 1e-30))
                faz = np.degrees(np.angle(y))
                j = int(np.argmax(db))
                ust = db[j] - 3
                kes = next((x[m] for m in range(j, len(x)) if db[m] < ust), None)
                satir = '%s: en yüksek %.2f dB @ %s, -3 dB @ %s' % (r.adlar[i], db[j], bicim(float(x[j]), 'Hz'),
                                                                  bicim(float(kes), 'Hz') if kes is not None else 'yok')
                if a.frekans:
                    satir += ' | ' + ', '.join('%s: %.2f dB %.1f°' % (bicim(f, 'Hz'), np.interp(f, x, db), np.interp(f, x, faz))
                                               for f in map(sayi, a.frekans.split(',')))
                print(satir)
                continue
            y = y.real if np.iscomplexobj(y) else y
            if len(x) > 1:
                dx = np.diff(x)
                ort = float(np.sum((y[1:] + y[:-1]) / 2 * dx) / (x[-1] - x[0])) if x[-1] > x[0] else float(y.mean())
                rms = math.sqrt(float(np.sum((y[1:] ** 2 + y[:-1] ** 2) / 2 * dx) / (x[-1] - x[0]))) if x[-1] > x[0] else abs(ort)
            else:
                ort = rms = float(y[0])
            satir = '%s: ilk %s son %s min %s (@%s) max %s (@%s) ort %s rms %s' % (
                r.adlar[i], bicim(float(y[0]), br), bicim(float(y[-1]), br), bicim(float(y.min()), br),
                bicim(float(x[int(np.argmin(y))]), 's'), bicim(float(y.max()), br), bicim(float(x[int(np.argmax(y))]), 's'),
                bicim(ort, br), bicim(rms, br))
            if a.zaman:
                satir += ' | ' + ', '.join('@%s=%s' % (bicim(t, 's'), bicim(float(np.interp(t, x, y)), br))
                                           for t in map(sayi, a.zaman.split(',')))
            print(satir)


def k_gecis(r, a):
    if not a.iz or a.esik is None:
        raise SystemExit('--iz ve --esik gerekli')
    esik = sayi(a.esik)
    for k in adimlar(r, a.adim):
        x, d = r.adim(k)
        for i in secili(r, a.iz):
            y = d[:, i].real
            olaylar = []
            for m in range(1, len(y)):
                if (y[m - 1] < esik <= y[m] and a.yon in ('yukari', 'hepsi')) or (y[m - 1] > esik >= y[m] and a.yon in ('asagi', 'hepsi')):
                    t = x[m - 1] + (esik - y[m - 1]) * (x[m] - x[m - 1]) / (y[m] - y[m - 1]) if y[m] != y[m - 1] else x[m]
                    olaylar.append('%s%s' % ('↑' if y[m] > y[m - 1] else '↓', bicim(float(t), 's')))
            print('%s%s = %s: %s' % ((r.adim_adi(k) + ' ') if r.adim_adi(k) else '', r.adlar[i], bicim(esik, birim(r, i)),
                                     ', '.join(olaylar[:40]) + (' …(+%d)' % (len(olaylar) - 40) if len(olaylar) > 40 else '') if olaylar else 'geçiş yok'))


def k_csv(r, a):
    if not a.cikti:
        raise SystemExit('--cikti gerekli')
    izler = secili(r, a.iz)
    with open(a.cikti, 'w') as f:
        f.write(','.join(['adim', r.adlar[0]] + [r.adlar[i] + ('_dB,' + r.adlar[i] + '_faz' if r.karmasik else '') for i in izler]) + '\n')
        for k in adimlar(r, a.adim):
            x, d = r.adim(k)
            sec = np.unique(np.linspace(0, len(x) - 1, min(len(x), a.nokta)).astype(int))
            for m in sec:
                deg = []
                for i in izler:
                    y = d[m, i]
                    deg += ['%.6g' % (20 * math.log10(max(abs(y), 1e-30))), '%.4g' % math.degrees(np.angle(y))] if r.karmasik \
                        else ['%.6g' % float(np.real(y))]
                f.write(','.join([str(k + 1), '%.6g' % x[m]] + deg) + '\n')
    print('csv: %s' % a.cikti)


def k_ciz(r, a):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    if not a.png:
        raise SystemExit('--png gerekli')
    izler = secili(r, a.iz)
    if r.karmasik:
        fig, (e1, e2) = plt.subplots(2, 1, figsize=(10, 6.5), sharex=True)
    else:
        fig, e1 = plt.subplots(figsize=(10, 5))
    ks = list(adimlar(r, a.adim if a.adim else ('1' if len(r.adimlar) > 1 else None)))
    for k in ks:
        x, d = r.adim(k)
        if not r.karmasik and (a.bas or a.bit):
            m = (x >= (sayi(a.bas) if a.bas else -np.inf)) & (x <= (sayi(a.bit) if a.bit else np.inf))
            x, d = x[m], d[m]
        for i in izler:
            et = r.adlar[i] + ((' · ' + r.adim_adi(k)) if len(ks) > 1 else '')
            if r.karmasik:
                e1.semilogx(x, 20 * np.log10(np.maximum(np.abs(d[:, i]), 1e-30)), label=et)
                e2.semilogx(x, np.degrees(np.angle(d[:, i])), label=et)
            else:
                e1.plot(x, d[:, i].real, label=et)
    if r.karmasik:
        e1.set_ylabel('dB'); e2.set_ylabel('faz (°)'); e2.set_xlabel('frekans (Hz)')
        for e in (e1, e2):
            e.grid(True, which='both', alpha=.3)
    else:
        e1.set_xlabel('zaman (s)'); e1.grid(True, alpha=.3)
    e1.legend(fontsize=8, loc='best')
    e1.set_title(a.baslik or os.path.basename(r.yol) + ((' — ' + r.adim_adi(ks[0])) if len(ks) == 1 and r.adim_adi(ks[0]) else ''))
    fig.tight_layout()
    fig.savefig(a.png, dpi=110)
    print('png: %s' % a.png)


def main(argv=None):
    p = argparse.ArgumentParser(description='LTspice .raw okuyucu (önce sayı, sonra grafik)')
    alt = p.add_subparsers(dest='komut', required=True)
    for ad in ('bilgi', 'ozet', 'gecis', 'csv', 'ciz'):
        s = alt.add_parser(ad)
        s.add_argument('raw')
        s.add_argument('--iz')
        s.add_argument('--adim')
        s.add_argument('--zaman')
        s.add_argument('--frekans')
        s.add_argument('--esik')
        s.add_argument('--yon', default='hepsi', choices=('yukari', 'asagi', 'hepsi'))
        s.add_argument('--cikti')
        s.add_argument('--nokta', type=int, default=400)
        s.add_argument('--png')
        s.add_argument('--baslik')
        s.add_argument('--bas')
        s.add_argument('--bit')
    a = p.parse_args(argv)
    r = Raw(a.raw)
    {'bilgi': k_bilgi, 'ozet': k_ozet, 'gecis': k_gecis, 'csv': k_csv, 'ciz': k_ciz}[a.komut](r, a)


if __name__ == '__main__':
    main()
