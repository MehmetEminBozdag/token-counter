#!/usr/bin/env python3
"""Orkestra Codex bütçesi: limit okuma, hat maliyeti tahmini, başlatma kararı ve hat geçmişi.

Alt komutlar:
  limit [--json]                     5s/haftalık kullanılan %; önce canlı (codex app-server, model çağırmaz,
                                     token harcamaz), olmazsa son oturum kaydı (eski olabilir, yaşı yazılır).
  tahmin MODEL:EFFORT[:boy] ...      hat başına beklenen 5s/haftalık % (geçmişten öğrenilir; boy: kucuk|orta|buyuk)
  karar [--ad A,B,C] [--limit JSON] MODEL:EFFORT[:boy] ...
                                     paralel / sıralı / yetmiyor kararı ve plan satırı.
                                     çıkış 0 = paralel, 10 = sıralı kuyruk, 11 = hiçbirine yetmiyor
  kaydet --log L --model M --effort E --once JSON --sonra JSON [--boy B] [--ad A] [--baslangic ms]
                                     bitmiş hattın "tokens used" değerini ve önce/sonra limitini geçmişe yazar
  bekle-sn [--limit JSON]            5s pencerenin sıfırlanmasına kalan saniye (bilinmiyorsa 3600)

Ortam (test/özel kullanım): ORKESTRA_LIMIT_JSON=<dosya> canlı okuma yerine bu limit JSON'u;
ORKESTRA_CODEX_GECMIS=<dosya> geçmiş dosyası; ORKESTRA_SIMDI=<epoch sn> şimdiki zaman.
"""
import argparse
import datetime
import glob
import json
import os
import re
import statistics
import subprocess
import sys
import time

SKILL = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GECMIS = os.environ.get('ORKESTRA_CODEX_GECMIS') or os.path.join(SKILL, '.orkestra', 'codex-gecmis.json')
ESKI_DK = 15          # kayıt bundan eskiyse limit "belirsiz"
PAY = 10              # karar payı (%)
EN_COK_PARALEL = 3
HAFTA_ESIK = 15       # haftalık kalan bunun altındaysa haftalık için de karar kuralı
# Ölçülen "tokens used" (2026-12-07): sol/high 120k–136k, luna/medium ~60k. Geçmiş oluştukça yerini alır.
VARSAYILAN_TOKEN = {
    ('gpt-6.1-sol', 'xhigh'): 180_000, ('gpt-6.1-sol', 'high'): 126_000,
    ('gpt-6.1-sol', 'medium'): 90_000, ('gpt-6.1-sol', 'low'): 60_000,
    ('gpt-6-luna', 'xhigh'): 110_000, ('gpt-6-luna', 'high'): 85_000,
    ('gpt-6-luna', 'medium'): 60_000, ('gpt-6-luna', 'low'): 40_000,
}
BILINMEYEN_TOKEN = 180_000          # bilinmeyen model: muhafazakâr
ONCEKI_SURUM = {'gpt-6.2-sol': 'gpt-6.1-sol'}      # kendi geçmişi oluşana kadar aynı sınıfın ölçümü kullanılır
# Astra kotayı token başına Sol'ün iki katı hızla tüketir ve tek koşar. 2026-12-14 kayıtlarında dört pencerede
# %1 başına 5,9–7,3 bin (5s) ve 37–46 bin (hafta) token. 2026-12-16/23 pencerelerinde yalnız Astra dakikada %2,5–4 harcadı:
# 10 dakikalık high işi ≈ %35–40. Tek kısa hat ucuz görünebilir; ASTRA_EN_AZ ölçüme kadar tahmin varsayılanın altına inmez.
ASTRA = 'gpt-6.3-astra'
VARSAYILAN_TOKEN.update({(ASTRA, 'high'): 250_000, (ASTRA, 'medium'): 180_000})
ASTRA_EN_AZ = 3
ASTRA_ORAN, ASTRA_HAFTA_ORAN = 6_600, 40_000
VARSAYILAN_ORAN = 11_000            # token / 5s yüzdesi (3 sol/high ≈ %33)
VARSAYILAN_HAFTA_ORAN = 37_000      # token / haftalık yüzde (ölçülmedi; muhafazakâr tahmin)
BOY = {'kucuk': 0.6, 'orta': 1.0, 'buyuk': 1.5}


def simdi():
    v = os.environ.get('ORKESTRA_SIMDI')
    return float(v) if v else time.time()


# ---------- limit okuma ----------

def _pencere(v):
    if not isinstance(v, dict):
        return None
    u = v.get('usedPercent', v.get('used_percent'))
    r = v.get('resetsAt', v.get('resets_at'))
    if not isinstance(u, (int, float)):
        return None
    return {'kullanilan': float(u), 'sifirlanma': r if isinstance(r, (int, float)) else None}


def canli_oku():
    """codex app-server `account/rateLimits/read`: hesap kullanımı; model çağrısı yok."""
    try:
        p = subprocess.Popen([os.environ.get('ORKESTRA_CODEX_BIN') or 'codex', 'app-server'], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, text=True)
    except OSError:
        return None
    try:
        def gonder(o):
            p.stdin.write(json.dumps(o) + '\n')
            p.stdin.flush()
        gonder({'id': 1, 'method': 'initialize', 'params': {'clientInfo': {'name': 'orkestra', 'version': '1'}}})
        gonder({'method': 'initialized'})
        gonder({'id': 2, 'method': 'account/rateLimits/read'})
        bitis = time.time() + 15
        import select
        while time.time() < bitis:
            hazir, _, _ = select.select([p.stdout], [], [], max(0.0, bitis - time.time()))
            if not hazir:
                break
            satir = p.stdout.readline()
            if not satir:
                break
            try:
                d = json.loads(satir)
            except ValueError:
                continue
            if d.get('id') == 2:
                rl = (d.get('result') or {}).get('rateLimits') or {}
                p5, ph = _pencere(rl.get('primary')), _pencere(rl.get('secondary'))
                if not p5 and not ph:
                    return None
                return {'kaynak': 'canli', 'zaman': simdi(), '5s': p5, 'hafta': ph}
        return None
    except (OSError, ValueError):
        return None
    finally:
        p.kill()
        p.wait()


def kayit_oku():
    """Codex'in son oturum kayıtlarındaki token_count.rate_limits (lane'ler --ephemeral: kayıt bırakmaz)."""
    dosyalar = sorted(glob.glob(os.path.expanduser('~/.codex/sessions/**/*.jsonl'), recursive=True),
                      key=os.path.getmtime, reverse=True)[:20]
    for f in dosyalar:
        son = None
        try:
            for line in open(f, encoding='utf-8'):
                if '"rate_limits"' not in line:
                    continue
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                p = d.get('payload')
                if isinstance(p, dict) and p.get('type') == 'token_count' and p.get('rate_limits'):
                    r = p['rate_limits']
                    if r.get('primary') or r.get('secondary'):   # 'premium' kredi kaydı pencere taşımaz
                        son = (d.get('timestamp'), r)
        except OSError:
            continue
        if son:
            ts, r = son
            t = datetime.datetime.fromisoformat(ts.replace('Z', '+00:00')).timestamp()
            return {'kaynak': 'kayit', 'zaman': t, '5s': _pencere(r.get('primary')),
                    'hafta': _pencere(r.get('secondary'))}
    return None


def limit_oku(canli=True):
    f = os.environ.get('ORKESTRA_LIMIT_JSON')
    if f:
        try:
            with open(f, encoding='utf-8') as dosya:
                return json.load(dosya)
        except (OSError, ValueError):
            return None
    return (canli_oku() if canli else None) or kayit_oku()


def yas_dk(lim):
    return (simdi() - float(lim.get('zaman') or 0)) / 60


def saat(ts):
    if not isinstance(ts, (int, float)):
        return '?'
    t = datetime.datetime.fromtimestamp(ts)
    bugun = datetime.datetime.fromtimestamp(simdi()).date()
    return t.strftime('%H:%M') if t.date() == bugun else t.strftime('%d %b %H:%M')


# ---------- geçmiş ve tahmin ----------

def gecmis_oku():
    try:
        with open(GECMIS, encoding='utf-8') as dosya:
            d = json.load(dosya)
        return d if isinstance(d, dict) and isinstance(d.get('hatlar'), list) else {'hatlar': []}
    except (OSError, ValueError):
        return {'hatlar': []}


def gecmis_yaz(d):
    os.makedirs(os.path.dirname(GECMIS), exist_ok=True)
    gecici = GECMIS + '.tmp'
    with open(gecici, 'w', encoding='utf-8') as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
    os.replace(gecici, GECMIS)


def _kumeler(hatlar):
    """Zamanda örtüşen hatlar tek küme: önce/sonra farkı kümenin toplam harcamasıdır."""
    hs = sorted((h for h in hatlar if h.get('baslangic') and h.get('bitis')), key=lambda h: h['baslangic'])
    kume, son = [], None
    for h in hs:
        if kume and h['baslangic'] <= son:
            kume[-1].append(h)
            son = max(son, h['bitis'])
        else:
            kume.append([h])
            son = h['bitis']
    return kume


def oranlar(hatlar, pencere, astra=False):
    """Kümeler üzerinden token / yüzde oranları (sıfırlanma araya girmişse ya da fark ≤0 ise kullanılmaz).
    Astra'nın kota hızı farklıdır: yalnız bütünüyle Astra (ya da bütünüyle Astra dışı) kümeler öğretir."""
    sonuc = []
    for k in _kumeler(hatlar):
        if any((h.get('model') == ASTRA) != astra for h in k):
            continue
        ilk = min(k, key=lambda h: h['baslangic'])
        son = max(k, key=lambda h: h['bitis'])
        o, s = (ilk.get('once') or {}).get(pencere), (son.get('sonra') or {}).get(pencere)
        if not o or not s:
            continue
        ro, rs = o.get('sifirlanma'), s.get('sifirlanma')
        if ro and rs and abs(ro - rs) > 120:
            continue
        fark = s['kullanilan'] - o['kullanilan']
        tok = sum(h.get('token') or 0 for h in k)
        if fark >= 1 and tok > 0:
            sonuc.append(tok / fark)
    return sonuc


def model_effort(s):
    p = s.split(':')
    if len(p) < 2 or not p[0] or not p[1]:
        raise SystemExit(f'model:effort bekleniyordu: {s}')
    boy = p[2] if len(p) > 2 and p[2] else 'orta'
    if boy not in BOY:
        raise SystemExit(f'boy kucuk|orta|buyuk olmalı: {boy}')
    return p[0], p[1], boy


def tahmin(model, effort, boy='orta', gecmis=None):
    hatlar = (gecmis or gecmis_oku())['hatlar']

    def gecmis_token(ad):
        return [h['token'] for h in hatlar if h.get('model') == ad and h.get('effort') == effort
                and h.get('token') and h.get('boy', 'orta') == 'orta']
    eski = ONCEKI_SURUM.get(model, model)
    toks = gecmis_token(model) or gecmis_token(eski)
    tok = statistics.median(toks) if toks else VARSAYILAN_TOKEN.get((eski, effort), BILINMEYEN_TOKEN)
    tok *= BOY[boy]
    astra = model == ASTRA
    o5, oh = oranlar(hatlar, '5s', astra), oranlar(hatlar, 'hafta', astra)
    r5 = statistics.median(o5) if o5 else ASTRA_ORAN if astra else VARSAYILAN_ORAN
    rh = statistics.median(oh) if oh else ASTRA_HAFTA_ORAN if astra else VARSAYILAN_HAFTA_ORAN
    if astra:
        if len(toks) < ASTRA_EN_AZ:
            tok = max(tok, VARSAYILAN_TOKEN.get((model, effort), BILINMEYEN_TOKEN) * BOY[boy])
        if len(o5) < ASTRA_EN_AZ:
            r5 = min(r5, ASTRA_ORAN)
        if len(oh) < ASTRA_EN_AZ:
            rh = min(rh, ASTRA_HAFTA_ORAN)
    return {'model': model, 'effort': effort, 'boy': boy, 'token': round(tok),
            '5s': round(tok / r5, 1), 'hafta': round(tok / rh, 1),
            'kaynak': f"{len(toks)} hat, {len(o5)} ölçüm" if toks or o5 else 'varsayılan'}


# ---------- karar ----------

def _pencere_karar(kalan, ests):
    if kalan >= sum(ests) + PAY:
        return 'paralel'
    if ests and kalan >= ests[0] + PAY:
        return 'sirali'
    return 'yetmiyor'


SIRA = {'paralel': 0, 'sirali': 1, 'yetmiyor': 2}


def karar(lim, isler, adlar=None):
    adlar = adlar or [chr(ord('A') + i) for i in range(len(isler))]
    ests = [tahmin(*i) for i in isler]
    e5 = [e['5s'] for e in ests]
    notlar = []
    if not lim or not lim.get('5s'):
        k5, kul5, belirsiz = 'sirali', None, True
        notlar.append('limit okunamadı → belirsiz')
    else:
        kul5 = lim['5s']['kullanilan']
        r = lim['5s'].get('sifirlanma')
        belirsiz = lim.get('kaynak') != 'canli' and yas_dk(lim) > ESKI_DK
        if r and r < simdi():
            kul5 = 0.0          # okumadan sonra pencere sıfırlanmış
            notlar.append('pencere sıfırlandı')
        elif belirsiz:
            notlar.append(f'kayıt {int(yas_dk(lim))} dk eski')
        k5 = _pencere_karar(100 - kul5, e5)
        if belirsiz and k5 == 'paralel':
            k5 = 'sirali'       # muhafazakâr: eski kayıtla paralel başlatma, her işten önce yeniden oku
    if k5 == 'paralel' and len(isler) > 1 and any(i[0] == ASTRA for i in isler):
        k5 = 'sirali'
        notlar.append('Astra tek koşar')
    sonuc, neden = k5, '5s'
    hafta = (lim or {}).get('hafta')
    if hafta and hafta.get('sifirlanma') and hafta['sifirlanma'] < simdi():
        hafta = None
    if hafta and 100 - hafta['kullanilan'] < HAFTA_ESIK:
        kh = _pencere_karar(100 - hafta['kullanilan'], [e['hafta'] for e in ests])
        notlar.append(f"hafta %{hafta['kullanilan']:g} kull.")
        if SIRA[kh] > SIRA[sonuc]:
            sonuc, neden = kh, 'hafta'
    if sonuc == 'paralel' and len(isler) > EN_COK_PARALEL:
        notlar.append(f'en çok {EN_COK_PARALEL} paralel, kalanı kuyrukta')
    # plan satırı
    if len(set(e5)) == 1 and len(e5) > 1:
        t = f"{len(e5)}×%{e5[0]:g}=%{sum(e5):g}"
    else:
        t = '+'.join(f'%{x:g}' for x in e5) + (f'=%{sum(e5):g}' if len(e5) > 1 else '')
    bas = f"Codex 5s %{kul5:g} kull." if kul5 is not None else 'Codex 5s ?'
    if sonuc == 'paralel':
        son = 'sığar → paralel (' + ', '.join(adlar[:EN_COK_PARALEL]) + ')'
    elif sonuc == 'sirali':
        son = ('sığmaz → ' if not belirsiz or k5 != 'sirali' else 'belirsiz → ') + \
            'sıralı (' + ', sonra '.join(adlar) + ')'
    else:
        r = ((lim or {}).get(neden) or {}).get('sifirlanma')
        son = f"yetmiyor → başlatma; sıfırlanma {saat(r)}"
    satir = f"{bas} · tahmin {t} → {son}"
    if notlar:
        satir += ' (' + '; '.join(notlar) + ')'
    return {'karar': sonuc, 'satir': satir, 'tahminler': ests, 'belirsiz': belirsiz}


# ---------- kayıt ----------

def tokens_used(log):
    try:
        with open(log, encoding='utf-8', errors='replace') as dosya:
            metin = dosya.read()
    except OSError:
        return None
    m = re.findall(r'tokens used\s*\n\s*([0-9][0-9.,]*)', metin)
    return int(re.sub(r'[.,]', '', m[-1])) if m else None


def _json_arg(s):
    if not s:
        return None
    try:
        d = json.loads(s)
    except ValueError:
        try:
            with open(s, encoding='utf-8') as dosya:
                d = json.load(dosya)
        except (OSError, ValueError):
            return None
    return d if isinstance(d, dict) else None


def baska_codex(baslangic_ms, oturum=''):
    """Hat çalışırken başka bir Codex sohbeti kaydına yazdı mı? (aynı hesabın kotası ortaktır)
    Komut satırı hatları (codex_exec) sayılmaz: örtüşen hatları _kumeler birlikte hesaplar."""
    kok = os.path.join(os.environ.get('CODEX_HOME') or os.path.expanduser('~/.codex'), 'sessions')
    for yol in glob.iglob(os.path.join(kok, '*', '*', '*', 'rollout-*.jsonl')):
        try:
            if os.path.getmtime(yol) * 1000 < baslangic_ms or (oturum and oturum in yol):
                continue
            with open(yol, encoding='utf-8', errors='replace') as f:
                bas = f.readline().replace(': ', ':')
                if '"originator":"codex_exec"' not in bas and '"source":"exec"' not in bas:
                    return True
        except OSError:
            continue
    return False


def kaydet(a):
    once, sonra = _json_arg(a.once), _json_arg(a.sonra)
    tok = tokens_used(a.log)
    if tok is None:
        print(f'kaydet: "tokens used" yok, kaydedilmedi: {a.log}', file=sys.stderr)
        return 3
    bitis = simdi() * 1000
    h = {'ad': a.ad or os.path.basename(a.log), 'model': a.model, 'effort': a.effort, 'boy': a.boy,
         'token': tok, 'baslangic': a.baslangic or (once or {}).get('zaman', 0) * 1000 or bitis, 'bitis': bitis,
         'once': {k: (once or {}).get(k) for k in ('5s', 'hafta')} if once else None,
         'sonra': {k: (sonra or {}).get(k) for k in ('5s', 'hafta')} if sonra else None,
         'kaynak': [(once or {}).get('kaynak'), (sonra or {}).get('kaynak')]}
    # yalnız canlı okumalar oran öğretir (eski kayıt farkı yanıltır); aynı anda başka bir Codex sohbeti
    # çalıştıysa kota farkı bu hatta yazılmaz
    h['paylasimli'] = baska_codex(h['baslangic'], a.oturum)
    if h['kaynak'] != ['canli', 'canli'] or h['paylasimli']:
        h['once'] = h['sonra'] = None
    d = gecmis_oku()
    d['hatlar'] = (d['hatlar'] + [h])[-300:]
    gecmis_yaz(d)
    print(f"kaydedildi: {h['ad']} {a.model}/{a.effort} {tok:,} token".replace(',', '.'))
    return 0


# ---------- komut satırı ----------

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    alt = ap.add_subparsers(dest='komut', required=True)
    p = alt.add_parser('limit')
    p.add_argument('--json', action='store_true')
    p.add_argument('--kayit', action='store_true', help='canlı okuma yapma, yalnız oturum kaydı')
    p = alt.add_parser('tahmin')
    p.add_argument('isler', nargs='+')
    p = alt.add_parser('karar')
    p.add_argument('--ad', default='')
    p.add_argument('--json', action='store_true')
    p.add_argument('--limit', default='', help='limit JSON metni ya da dosyası (yoksa okunur)')
    p.add_argument('isler', nargs='+')
    p = alt.add_parser('kaydet')
    for k in ('--log', '--model', '--effort'):
        p.add_argument(k, required=True)
    p.add_argument('--once', default='')
    p.add_argument('--sonra', default='')
    p.add_argument('--boy', default='orta', choices=list(BOY))
    p.add_argument('--ad', default='')
    p.add_argument('--baslangic', type=float, default=0)
    p.add_argument('--oturum', default='', help='hattın kendi oturum kimliği (paylaşım denetiminde sayılmaz)')
    p = alt.add_parser('bekle-sn')
    p.add_argument('--limit', default='')
    a = ap.parse_args(argv)

    if a.komut == 'limit':
        lim = limit_oku(canli=not a.kayit)
        if a.json:
            print(json.dumps(lim or {}, ensure_ascii=False))
            return 0 if lim else 3
        if not lim:
            print('Codex limit okunamadı')
            return 3
        kayn = 'canlı' if lim.get('kaynak') == 'canli' else f"kayıt: {saat(lim.get('zaman'))}, {int(yas_dk(lim))} dk önce"
        print(f'Codex limit ({kayn})')
        for k, ad in (('5s', '5 saatlik'), ('hafta', 'haftalık')):
            v = lim.get(k) or {}
            r = v.get('sifirlanma')
            ek = ''
            if isinstance(r, (int, float)):
                dk = int((r - simdi()) // 60)
                ek = f' ({dk} dk sonra)' if dk >= 0 else ' (geçmişte: kayıt eski)'
            print(f"  {ad}: %{v.get('kullanilan', '?'):g} kullanıldı, sıfırlanma {saat(r)}{ek}"
                  if v else f'  {ad}: ?')
        return 0
    if a.komut == 'tahmin':
        g = gecmis_oku()
        for s in a.isler:
            e = tahmin(*model_effort(s), gecmis=g)
            print(f"{e['model']}/{e['effort']} ({e['boy']}): ~{e['token']:,} token ≈ 5s %{e['5s']:g} · "
                  f"hafta %{e['hafta']:g} [{e['kaynak']}]".replace(',', '.'))
        return 0
    if a.komut == 'karar':
        isler = [model_effort(s) for s in a.isler]
        adlar = [x for x in a.ad.split(',') if x] or None
        if adlar and len(adlar) != len(isler):
            raise SystemExit('--ad sayısı iş sayısıyla aynı olmalı')
        k = karar(_json_arg(a.limit) if a.limit else limit_oku(), isler, adlar)
        print(json.dumps(k, ensure_ascii=False) if a.json else k['satir'])
        return {'paralel': 0, 'sirali': 10, 'yetmiyor': 11}[k['karar']]
    if a.komut == 'kaydet':
        return kaydet(a)
    if a.komut == 'bekle-sn':
        lim = _json_arg(a.limit) if a.limit else limit_oku()
        r = ((lim or {}).get('5s') or {}).get('sifirlanma')
        print(int(max(0, r - simdi())) if isinstance(r, (int, float)) else 3600)
        return 0
    return 1


if __name__ == '__main__':
    sys.exit(main())
