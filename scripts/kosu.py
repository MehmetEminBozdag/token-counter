#!/usr/bin/env python3
"""Orkestra koşu kuyruğu: Codex'in kum havuzunda yapamadığı işleri lane süresince kum havuzu dışında koşturur.

Neden: LTspice (CrossOver/Wine) kum havuzunda Mach port kaydedemez; Konnect (KiCad MCP) proje oluşturamaz; ağ ve
anahtarlı araçlar kapalıdır. codex-lane.sh bu betiği workspace-write lane'i boyunca arka planda çalıştırır; sürekli
servis, port ya da LaunchAgent yoktur.

Codex tarafı (lane dizininde; ayrıntı codex.md "Koşu kuyruğu"):
    printf 'arac=ltspice\\ndosya=sim/devre.cir\\nsure=300\\n' > .orkestra-kosu/devre.job
    until [ -f .orkestra-kosu/devre.sonuc ]; do sleep 5; cat .orkestra-kosu/devre.calisiyor 2>/dev/null; done
    cat .orkestra-kosu/devre.sonuc          # rc=… durum=tamam|yarim|sure_asimi|raw_sinir|iptal|red|hata

Araçlar: ltspice · kicad-cli · konnect · indir · pdf2png · parts · medya · iptal.
ORKESTRA_ARACLAR tanımlıysa yalnız virgülle ayrılmış listedeki araçlar kullanılabilir.
Güvenlik: iş dosyası komut seçemez. Yalnız lane dışındaki sabit araçlar çalışır (paketteki Wine, kicad-cli, Konnect
ikilisi, pdftoppm, urllib); lane içindeki betik ancak şefin `guven` ile özetini kaydettiği haliyle çalışır (parts).
Yazılan her yol lane dizininin içindedir (gerçek yol); tek istisna Konnect create_footprint'in kullanıcının global
footprint kütüphanesine YENİ dosya yazmasıdır. Tek LTspice koşusu: kilit şefin tools/ltspice_run.sh'ı ile ortaktır
(o da `kosu.py ltspice` çağırır) ve başlamadan önce çalışan LTspice.exe kalmamalıdır.

Kullanım: kosu.py serve <lane> <izlenen-pid> · kosu.py once <lane> · kosu.py ltspice <dosya> [sure] (şef)
          kosu.py guven parts <proje-kökü> (şef, bir kez; venv ya da parts.py değişince yeniden)
"""
import hashlib
import importlib.util
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

KUYRUK = '.orkestra-kosu'
KILIT = os.path.expanduser('~/.orkestra-kosu.lock')
GUVEN = os.path.expanduser('~/.local/share/orkestra/guven')
WINE = '/Applications/LTspice.app/Contents/SharedSupport/ltspice/LTspice/wine'
BOTTLES = os.path.expanduser('~/Library/Application Support/LTspice/Bottles')
KICAD_CLI = '/Applications/KiCad/KiCad.app/Contents/MacOS/kicad-cli'
KONNECT = os.path.expanduser('~/Documents/KiCad/10.0/3rdparty/plugins/com_github_mixelpixx_konnect/bin/konnect')
KICAD_DOC = os.path.expanduser('~/Documents/KiCad/10.0')
GLOBAL_FP = os.path.join(KICAD_DOC, 'footprints/global_footprint.pretty')
KICAD_APP = '/Applications/KiCad'
PDFTOPPM = '/opt/homebrew/bin/pdftoppm'
SURE_UST = 1800
RAW_UST_MB = 500

KICAD = {   # kicad-cli: izinli alt komut -> sabit bayraklar (cikti yolu sona eklenir)
    'sch erc': ['sch', 'erc', '--format', 'json', '--severity-all'],
    'pcb drc': ['pcb', 'drc', '--format', 'json', '--severity-all'],
    'sch export netlist': ['sch', 'export', 'netlist'],
    'sch export pdf': ['sch', 'export', 'pdf'],
    'sch export bom': ['sch', 'export', 'bom'],
    'pcb export gerbers': ['pcb', 'export', 'gerbers'],
    'pcb export drill': ['pcb', 'export', 'drill'],
    'pcb export pos': ['pcb', 'export', 'pos'],
    'pcb export pdf': ['pcb', 'export', 'pdf'],
}
# Konnect: şemayı yazan araçlar + okuma (get_*). Yol argümanları lane içinde olmalı.
KONNECT_YAZ = {'create_project', 'batch_place_components', 'batch_add_wire', 'add_power_symbol',
               'add_schematic_net_label', 'batch_add_junction', 'batch_add_no_connect',
               'batch_edit_schematic_components', 'edit_schematic_component', 'run_erc', 'export_netlist_summary',
               'render_schematic_png', 'create_footprint'}
KONNECT_YOL = {'path', 'output', 'schematic', 'board', 'board_source', 'project', 'project_dir', 'project_path',
               'document_path', 'footprint_path'}
KONNECT_TOOLSET = {'list_toolboxes', 'load_toolset', 'unload_toolset'}
INDIR_ALANLAR = ('ozdisan.com', 'lcsc.com', 'ti.com', 'st.com', 'onsemi.com', 'analog.com', 'microchip.com',
                 'nexperia.com', 'diodes.com', 'vishay.com', 'infineon.com', 'nxp.com', 'rohm.com', 'toshiba.semicon-storage.com',
                 'mouser.com', 'digikey.com', 'renesas.com', 'littelfuse.com', 'bourns.com', 'murata.com', 'tdk.com',
                 'kemet.com', 'yageo.com', 'samsungsem.com', 'molex.com', 'te.com', 'jst-mfg.com', 'wurth-elektronik.com',
                 'we-online.com', 'espressif.com', 'silabs.com', 'monolithicpower.com', 'richtek.com', 'torexsemi.com',
                 'ablic.com', 'semtech.com', 'aosmd.com', 'mccsemi.com', 'lrc.cn', 'szlcsc.com', 'jlcpcb.com', 'kicad.org')
INDIR_UST = 20 * 1024 * 1024
PARTS_KOMUT = {'check', 'part', 'subs', 'search'}


# ── ortak ───────────────────────────────────────────────────────────────────────────────────────────────────

def ic_yol(kok, goreli, var_olmali=True):
    """Lane dizininin içindeki gerçek yol ya da None (mutlak yol da kabul: lane içindeyse)."""
    if not goreli or not isinstance(goreli, str) or '\0' in goreli:
        return None
    p = os.path.realpath(goreli if os.path.isabs(goreli) else os.path.join(kok, goreli))
    if os.path.commonpath([p, kok]) != kok:
        return None
    if var_olmali and not os.path.exists(p):
        return None
    if not var_olmali and not os.path.isdir(os.path.dirname(p)):
        return None
    return p


def oku_is(yol):
    is_ = {}
    try:
        bayrak = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        ust = os.open(os.path.dirname(yol), bayrak)
        try:
            fd = os.open(os.path.basename(yol), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=ust)
        finally:
            os.close(ust)
        with os.fdopen(fd, encoding='utf-8', errors='replace') as f:
            st = os.fstat(f.fileno())
            if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_size > 8192:
                return {}
            for satir in f.read(8192).splitlines():
                if '=' in satir:
                    k, v = satir.split('=', 1)
                    is_[k.strip()] = v.strip()
    except OSError:
        return {}
    return is_


def sure_al(is_, varsayilan=400):
    try:
        return max(10, min(SURE_UST, int(is_.get('sure') or varsayilan)))
    except ValueError:
        return varsayilan


def calistir(argv, cwd, env, sure):
    try:
        r = subprocess.run(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT, timeout=sure)
        return r.returncode, r.stdout.decode('utf-8', 'replace')
    except subprocess.TimeoutExpired:
        return 124, 'süre aşımı (%d sn)' % sure
    except OSError as e:
        return 127, str(e)


def sonuc(rc, durum, ozet, satirlar=()):
    return {'rc': rc, 'durum': durum, 'ozet': ozet, 'satirlar': list(satirlar)}


# ── LTspice: kilit, süreç denetimi ──────────────────────────────────────────────────────────────────────────

def kilitle(sinir):
    bas = time.time()
    while True:
        try:
            os.mkdir(KILIT)
            with open(os.path.join(KILIT, 'pid'), 'w') as f:
                f.write(str(os.getpid()))
            return True
        except FileExistsError:
            try:   # sahibi ölmüşse bayat kilidi kaldır
                pid = int(open(os.path.join(KILIT, 'pid')).read().strip() or 0)
                os.kill(pid, 0)
            except (OSError, ValueError):
                birak()
                continue
            if time.time() - bas > sinir:
                return False
            time.sleep(2)


def birak():
    try:
        if int(open(os.path.join(KILIT, 'pid')).read().strip() or 0) not in (os.getpid(), 0):
            return
    except (OSError, ValueError):
        pass
    for f in (os.path.join(KILIT, 'pid'),):
        try:
            os.remove(f)
        except OSError:
            pass
    try:
        os.rmdir(KILIT)
    except OSError:
        pass


def lt_surecleri(zyol=None):
    """Çalışan LTspice.exe (ve onu başlatan wine) süreçleri; zyol verilirse yalnız o devreninkiler."""
    try:
        out = subprocess.run(['/bin/ps', '-axo', 'pid=,command='], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.TimeoutExpired):
        return []
    pids = []
    exe = r'C:\Program Files\ADI\LTspice\LTspice.exe'
    for satir in out.splitlines():
        pid, _, cmd = satir.strip().partition(' ')
        cmd = cmd.strip()
        # yalnız Wine içindeki LTspice.exe ya da paketteki başlatıcı; komut satırında bu metni taşıyan kabuklar değil
        if not pid.isdigit() or int(pid) == os.getpid():
            continue
        if not (cmd.startswith(exe) or cmd.startswith(WINE + ' --bottle ltspice ' + exe)):
            continue
        if zyol is not None and not re.search(r'-b ' + re.escape(zyol) + r'(\s|$)', cmd, re.I):
            continue
        pids.append(int(pid))
    return pids


def durdur(zyol, proc=None):
    """Devrenin LTspice.exe'sini ve başlatıcısını durdur; kalan süreç sayısını döndür."""
    hedef = set(lt_surecleri(zyol)) | ({proc.pid} if proc and proc.poll() is None else set())
    for sig in (signal.SIGTERM, signal.SIGKILL):
        for pid in hedef:
            try:
                os.kill(pid, sig)
            except OSError:
                pass
        for _ in range(10):
            time.sleep(0.5)
            hedef = {p for p in hedef if _yasiyor(p)} | set(lt_surecleri(zyol))
            if not hedef:
                break
        if not hedef:
            break
    if proc:
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass
    return len(set(lt_surecleri(zyol)))


def _yasiyor(pid):
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def iptal_istendi(kok, ad):
    q = os.path.join(kok, KUYRUK)
    try:
        isimler = os.listdir(q)
    except OSError:
        return False
    for isim in isimler:
        if isim.endswith('.job') and not os.path.exists(os.path.join(q, isim[:-4] + '.sonuc')):
            try:
                is_ = oku_is(os.path.join(q, isim))
            except OSError:
                continue
            if is_.get('arac') == 'iptal' and is_.get('hedef') == ad:
                return True
    return False


def ltspice(f, sure, raw_mb=RAW_UST_MB, kok=None, ad=None, calisiyor=None, ascii_=False):
    """Tek LTspice koşusu: kilit, boşta bekleme, süre/.raw/iptal denetimi, log'a göre gerçek durum."""
    if not os.path.isfile(WINE):
        return sonuc(127, 'hata', 'LTspice (CrossOver/Wine) bulunamadı: ' + WINE)
    if not kilitle(SURE_UST):
        return sonuc(75, 'hata', 'tek koşu kilidi alınamadı (başka koşu sürüyor)')
    try:
        bas = time.time()
        while lt_surecleri():   # kilitsiz başlamış ya da artakalan koşu: bitmesini bekle
            if time.time() - bas > 120:
                return sonuc(75, 'hata', 'başka bir LTspice.exe çalışıyor (%s); bitmesini ya da iptalini bekle'
                             % ','.join(map(str, lt_surecleri())))
            time.sleep(2)
        zyol = 'Z:' + f.replace('/', '\\')
        log, raw = os.path.splitext(f)[0] + '.log', os.path.splitext(f)[0] + '.raw'
        for eski in (log,):
            try:
                os.remove(eski)   # eski log yanlışlıkla "tamam" saydırmasın
            except OSError:
                pass
        env = dict(os.environ, CX_BOTTLE_PATH=BOTTLES)
        argv = [WINE, '--bottle', 'ltspice', r'C:\Program Files\ADI\LTspice\LTspice.exe'] + (['-ascii'] if ascii_ else []) + ['-b', zyol]
        proc = subprocess.Popen(argv,
                                cwd=os.path.dirname(f), env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, start_new_session=True)
        t0, durum, son_yaz = time.time(), None, 0
        while proc.poll() is None or lt_surecleri(zyol):
            gecen = time.time() - t0
            if calisiyor and time.time() - son_yaz > 5:
                _yaz(calisiyor, 'baslangic=%s\npid=%d\ngecen=%ds\nsure=%ds\nraw_mb=%d\n'
                     % (time.strftime('%Y-%m-%dT%H:%M:%S', time.localtime(t0)), proc.pid, gecen, sure,
                        os.path.getsize(raw) // 1048576 if os.path.exists(raw) else 0))
                son_yaz = time.time()
            if gecen > sure:
                durum = 'sure_asimi'
            elif os.path.exists(raw) and os.path.getsize(raw) > raw_mb * 1048576:
                durum = 'raw_sinir'
            elif kok and ad and iptal_istendi(kok, ad):
                durum = 'iptal'
            if durum:
                kalan = durdur(zyol, proc)
                rc = {'sure_asimi': 124, 'raw_sinir': 125, 'iptal': 130}[durum]
                ek = ['kalan_surec=%d' % kalan] if kalan else []
                return sonuc(rc, durum, 'LTspice durduruldu (%s, %ds)' % (durum, gecen), ek)
            time.sleep(1)
        if not os.path.isfile(log):
            return sonuc(1, 'hata', 'LTspice log üretmedi (çıkış %s)' % proc.returncode)
        with open(log, encoding='utf-8', errors='replace') as fh:
            metin = fh.read().replace('\r', '').replace('\x00', '')
        hatalar = [s for s in metin.splitlines() if re.search(r'error|not found|singular|failed', s, re.I)][:8]
        rel = os.path.relpath(log, kok) if kok else log
        if 'Total elapsed time' not in metin:
            return sonuc(3, 'yarim', 'log=' + rel + ' (Total elapsed time yok: koşu tamamlanmadı)', hatalar)
        return sonuc(0, 'tamam', 'log=' + rel, hatalar)
    finally:
        birak()


def _yaz(yol, metin):
    gecici = '.kosu-' + os.urandom(12).hex()
    try:
        ust = os.open(os.path.dirname(yol), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fd = os.open(gecici, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=ust)
            with os.fdopen(fd, 'w', encoding='utf-8') as f:
                f.write(metin)
            os.replace(gecici, os.path.basename(yol), src_dir_fd=ust, dst_dir_fd=ust)
        finally:
            os.close(ust)
    except OSError:
        pass


def lane_yaz(kok, hedef, kaynak):
    """Lane dışında üretilmiş dosyayı (bayt ya da yol) lane'e koyar: klasörler tek tek, bağ izlenmeden açılır ve dosya
    açık klasör üzerinden adlandırılır. Denetimden sonra araya konan bağ (klasör ya da dosya) lane dışına yazdıramaz."""
    parca = os.path.relpath(hedef, kok).split(os.sep)
    if parca[0] in ('..', '.') or os.path.isabs(parca[0]):
        raise OSError('hedef lane dışında')
    bayrak = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    ust = os.open(kok, bayrak)
    try:
        for p in parca[:-1]:
            try:
                alt = os.open(p, bayrak, dir_fd=ust)
            except FileNotFoundError:
                os.mkdir(p, 0o755, dir_fd=ust)
                alt = os.open(p, bayrak, dir_fd=ust)
            os.close(ust)
            ust = alt
        gecici = '.kosu-' + os.urandom(12).hex()
        fd = os.open(gecici, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644, dir_fd=ust)
        try:
            with os.fdopen(fd, 'wb') as f:
                if isinstance(kaynak, bytes):
                    f.write(kaynak)
                else:
                    with open(kaynak, 'rb') as k:
                        shutil.copyfileobj(k, f, 1 << 20)
            os.replace(gecici, parca[-1], src_dir_fd=ust, dst_dir_fd=ust)
        except BaseException:
            try:
                os.unlink(gecici, dir_fd=ust)
            except OSError:
                pass
            raise
    finally:
        os.close(ust)


def lane_tasi(kok, hedef, uretilen):
    """Geçici klasördeki dosya ya da klasörü (yalnız normal dosyalar) lane'deki hedefe koyar; yazılanları döner."""
    if os.path.isfile(uretilen) and not os.path.islink(uretilen):
        lane_yaz(kok, hedef, uretilen)
        return [hedef]
    yazilan = []
    for d, _, dosyalar in os.walk(uretilen):
        for ad in sorted(dosyalar):
            p = os.path.join(d, ad)
            if os.path.isfile(p) and not os.path.islink(p):
                yazilan.append(os.path.join(hedef, os.path.relpath(p, uretilen)))
                lane_yaz(kok, yazilan[-1], p)
    return yazilan


_LT_YAZAN = re.compile(r'\.(?:wave|savebias|write)\s+(?:"([^"]*)"|(\S+))', re.I)


def lt_yazma_reddi(f):
    """LTspice'ın yazacağı yerler lane'de mi: yanındaki .raw/.log bağ olamaz, .wave/.savebias/.write yalnız düz dosya adı alır."""
    kok = os.path.splitext(f)[0]
    for uz in ('.raw', '.op.raw', '.log', '.net'):
        if os.path.islink(kok + uz):
            return 'çıktı dosyası sembolik bağ: ' + os.path.basename(kok + uz)
    try:
        with open(f, 'rb') as fh:
            ham = fh.read(16 * 1024 * 1024).replace(b'\0', b'')   # .asc UTF-16 olabilir
    except OSError as e:
        return 'dosya okunamadı: %s' % e
    for m in _LT_YAZAN.finditer(ham.decode('latin-1')):
        ad = m.group(1) if m.group(1) is not None else m.group(2)
        if re.search(r'[:/\\]', ad) or '..' in ad or os.path.islink(os.path.join(os.path.dirname(f), ad)):
            return 'devre lane dışına yazabilir (yalnız düz dosya adı olur): ' + m.group(0)[:80]
    return None


# ── Konnect (KiCad MCP) ─────────────────────────────────────────────────────────────────────────────────────

class Konnect:
    def __init__(self, cwd):
        self.p = subprocess.Popen([KONNECT], cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, text=True)
        self.id = 0
        self.rpc('initialize', {'protocolVersion': '2025-06-18', 'capabilities': {},
                                'clientInfo': {'name': 'orkestra-kosu', 'version': '1'}})
        self.p.stdin.write(json.dumps({'jsonrpc': '2.0', 'method': 'notifications/initialized', 'params': {}}) + '\n')
        self.p.stdin.flush()

    def rpc(self, method, params):
        self.id += 1
        self.p.stdin.write(json.dumps({'jsonrpc': '2.0', 'id': self.id, 'method': method, 'params': params}) + '\n')
        self.p.stdin.flush()
        while True:
            line = self.p.stdout.readline()
            if not line:
                raise RuntimeError('konnect kapandı')
            r = json.loads(line)
            if r.get('id') == self.id:
                return r

    def call(self, name, args):
        r = self.rpc('tools/call', {'name': name, 'arguments': args})
        res = r.get('result') or {'isError': True, 'content': [{'text': json.dumps(r.get('error'))}]}
        return res.get('isError', False), ''.join(c.get('text', '') for c in res.get('content', []))

    def tools(self):
        return self.rpc('tools/list', {})['result']['tools']

    def close(self):
        self.p.terminate()
        try:
            self.p.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.p.kill()


def konnect_toolsetleri(k):
    """Araç -> toolset eşlemesi (önbellek lane dışında)."""
    yol = os.path.join(GUVEN, 'konnect-toolsets.json')
    if os.path.isfile(yol) and os.path.getmtime(yol) >= os.path.getmtime(KONNECT):
        with open(yol) as f:
            return json.load(f)
    _, txt = k.call('list_toolboxes', {})
    setler = [x['name'] for x in json.loads(txt)['toolsets']]
    for x in setler:
        k.call('unload_toolset', {'name': x})
    taban = {t['name'] for t in k.tools()}
    harita = {}
    for x in setler:
        k.call('load_toolset', {'name': x})
        for t in k.tools():
            if t['name'] not in taban:
                harita.setdefault(t['name'], x)
        k.call('unload_toolset', {'name': x})
    os.makedirs(GUVEN, exist_ok=True)
    _yaz(yol, json.dumps(harita))
    return harita


def konnect_arg_denetle(kok, arac, args):
    """None ya da red nedeni. Yazan araçta yol argümanları lane içinde; get_* okumada KiCad kütüphaneleri de serbest."""
    def yollar(o, anahtar=None):
        if isinstance(o, dict):
            for k, v in o.items():
                yield from yollar(v, k)
        elif isinstance(o, list):
            for v in o:
                yield from yollar(v, anahtar)
        elif isinstance(o, str) and anahtar in KONNECT_YOL:
            yield anahtar, o
    for anahtar, deger in yollar(args):
        if anahtar == 'footprint_path' and '/' not in deger and not deger.endswith('.kicad_mod'):
            continue   # 'Kütüphane:Footprint' kimliği
        p = os.path.realpath(os.path.expanduser(deger) if deger.startswith('~') or os.path.isabs(deger)
                             else os.path.join(kok, deger))
        if os.path.commonpath([p, kok]) == kok:
            continue
        if arac == 'create_footprint' and anahtar == 'output' and os.path.dirname(p) == os.path.realpath(GLOBAL_FP):
            if os.path.exists(p):
                return 'global footprint kütüphanesindeki var olan dosyanın üzerine yazılmaz: ' + os.path.basename(p)
            continue
        if arac not in KONNECT_YAZ and any(os.path.commonpath([p, os.path.realpath(r)]) == os.path.realpath(r)
                                            for r in (KICAD_APP, KICAD_DOC) if os.path.exists(r)):
            continue
        return '%s.%s lane dışında: %s' % (arac, anahtar, deger)
    return None


def kicad_acik(kok, klasorler):
    """KiCad açık mı ya da yazılacak klasörlerde açık proje kilidi (~*.lck) var mı."""
    try:
        out = subprocess.run(['/bin/ps', '-axo', 'command='], capture_output=True, text=True, timeout=10).stdout
        if re.search(r'/KiCad\.app/Contents/(MacOS|Applications)/(kicad|eeschema|pcbnew)\b', out):
            return 'KiCad açık: şemayı kapatıp yeniden dene'
    except (OSError, subprocess.TimeoutExpired):
        pass
    for d in sorted(klasorler):
        try:
            for ad in os.listdir(d):
                if ad.startswith('~') and ad.endswith('.lck'):
                    return 'açık proje kilidi: ' + os.path.relpath(os.path.join(d, ad), kok)
        except OSError:
            pass
    return None


def konnect(kok, ad, is_):
    if not os.path.isfile(KONNECT):
        return sonuc(127, 'hata', 'Konnect bulunamadı: ' + KONNECT)
    f = ic_yol(kok, is_.get('dosya'))
    if not f or not f.endswith('.json'):
        return sonuc(2, 'red', 'dosya= lane içinde [[araç, {args}], …] JSON olmalı')
    try:
        with open(f, encoding='utf-8') as fh:
            cagrilar = json.load(fh)
        assert isinstance(cagrilar, list) and all(isinstance(c, list) and len(c) == 2 and isinstance(c[0], str)
                                                  and isinstance(c[1], dict) for c in cagrilar)
    except (OSError, ValueError, AssertionError):
        return sonuc(2, 'red', 'JSON biçimi: [["araç", {...}], ...]')
    for arac, args in cagrilar:
        if arac not in KONNECT_YAZ and not arac.startswith('get_'):
            return sonuc(2, 'red', 'izinli olmayan Konnect aracı: ' + arac)
        neden = konnect_arg_denetle(kok, arac, args)
        if neden:
            return sonuc(2, 'red', neden)
    if any(a in KONNECT_YAZ for a, _ in cagrilar):
        klasorler = set()
        def topla(o, anahtar=None):
            if isinstance(o, dict):
                for k2, v in o.items():
                    topla(v, k2)
            elif isinstance(o, list):
                for v in o:
                    topla(v, anahtar)
            elif isinstance(o, str) and anahtar in KONNECT_YOL:
                q = os.path.realpath(o if os.path.isabs(o) else os.path.join(kok, o))
                klasorler.add(q if os.path.isdir(q) else os.path.dirname(q))
        for _, args in cagrilar:
            topla(args)
        neden = kicad_acik(kok, klasorler)
        if neden:
            return sonuc(2, 'red', neden)
    # Konnect göreli yolları kendi klasörüne göre çözüyor: denetlenmiş yolları lane'e göre mutlak gönder
    def mutlaklas(o, anahtar=None):
        if isinstance(o, dict):
            return {k2: mutlaklas(v, k2) for k2, v in o.items()}
        if isinstance(o, list):
            return [mutlaklas(v, anahtar) for v in o]
        if isinstance(o, str) and anahtar in KONNECT_YOL and not os.path.isabs(o) and not o.startswith(('~', '${')) \
                and not (anahtar == 'footprint_path' and '/' not in o and not o.endswith('.kicad_mod')):
            return os.path.join(kok, o)
        return o
    cagrilar = [(arac, mutlaklas(args)) for arac, args in cagrilar]
    k = Konnect(kok)
    sonuclar, ok = [], True
    try:
        harita = konnect_toolsetleri(k)
        yuklu = set()
        for arac, args in cagrilar:
            ts = harita.get(arac)
            if ts and ts not in yuklu:
                k.call('load_toolset', {'name': ts})
                yuklu.add(ts)
            hata, txt = k.call(arac, args)
            ok &= not hata
            sonuclar.append({'arac': arac, 'hata': hata, 'cikti': txt})
    except (RuntimeError, ValueError, OSError) as e:
        return sonuc(1, 'hata', 'Konnect: %s' % e)
    finally:
        k.close()
    yanit = os.path.join(kok, KUYRUK, ad + '.konnect.json')
    _yaz(yanit, json.dumps(sonuclar, ensure_ascii=False, indent=1))
    satirlar = ['%s %s: %s' % ('✗' if s['hata'] else '✓', s['arac'], s['cikti'][:160].replace('\n', ' ')) for s in sonuclar]
    return sonuc(0 if ok else 1, 'tamam' if ok else 'hata', 'yanit=' + os.path.relpath(yanit, kok), satirlar[:30])


# ── indir / pdf2png / parts ─────────────────────────────────────────────────────────────────────────────────

def alan_izinli(host):
    host = (host or '').lower().rstrip('.')
    ek = os.path.expanduser('~/.config/orkestra/indir-alanlar.txt')
    alanlar = list(INDIR_ALANLAR)
    if os.path.isfile(ek):
        alanlar += [s.strip().lower() for s in open(ek, encoding='utf-8') if s.strip() and not s.startswith('#')]
    return any(host == a or host.endswith('.' + a) for a in alanlar)


class _Yonlendirme(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        u = urllib.parse.urlparse(newurl)
        if u.scheme != 'https' or not alan_izinli(u.hostname):
            raise urllib.error.HTTPError(newurl, code, 'izinsiz yönlendirme: %s' % u.hostname, headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def indir(kok, is_):
    url = is_.get('url', '')
    u = urllib.parse.urlparse(url)
    if u.scheme != 'https' or not alan_izinli(u.hostname):
        return sonuc(2, 'red', 'yalnız https ve izinli alan adı (~/.config/orkestra/indir-alanlar.txt ile genişletilir): %s'
                     % (u.hostname or url[:80]))
    cik = ic_yol(kok, is_.get('cikti'), var_olmali=False)
    if not cik:
        return sonuc(2, 'red', 'cikti= lane içinde olmalı (klasörü var olmalı)')
    req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0 (orkestra-kosu)'})
    try:
        with urllib.request.build_opener(_Yonlendirme).open(req, timeout=sure_al(is_, 60)) as r:
            tip = (r.headers.get('Content-Type') or '').split(';')[0].strip().lower()
            if tip not in ('application/pdf', 'text/html', 'application/octet-stream', 'text/plain'):
                return sonuc(2, 'red', 'içerik türü izinli değil: ' + tip)
            veri = r.read(INDIR_UST + 1)
    except Exception as e:   # noqa: BLE001 — ağ hatası sonuç dosyasına yazılır
        return sonuc(1, 'hata', 'indirilemedi: %s' % e)
    if len(veri) > INDIR_UST:
        return sonuc(2, 'red', 'dosya 20 MB sınırını aşıyor')
    if tip == 'application/octet-stream' and not veri.startswith(b'%PDF'):
        return sonuc(2, 'red', 'octet-stream yalnız PDF ise kabul edilir')
    try:
        lane_yaz(kok, cik, veri)
    except OSError as e:
        return sonuc(2, 'red', 'cikti= yazılamadı (klasör değişmiş ya da bağ): %s' % e)
    return sonuc(0, 'tamam', 'cikti=%s (%s, %d KB)' % (os.path.relpath(cik, kok), tip, len(veri) // 1024))


def pdf2png(kok, is_):
    f = ic_yol(kok, is_.get('dosya'))
    cik = ic_yol(kok, is_.get('cikti'), var_olmali=False)
    if not f or not f.lower().endswith('.pdf') or not cik:
        return sonuc(2, 'red', 'dosya= lane içinde .pdf, cikti= lane içinde önek (ör. ds/sayfa)')
    try:
        ilk, son = (int(x) for x in (is_.get('sayfa') or '1').split('-', 1)) if '-' in (is_.get('sayfa') or '') \
            else (int(is_.get('sayfa') or 1),) * 2
    except ValueError:
        return sonuc(2, 'red', 'sayfa= 3 ya da 2-5 biçiminde')
    if not (1 <= ilk <= son <= ilk + 19):
        return sonuc(2, 'red', 'en çok 20 sayfa')
    with tempfile.TemporaryDirectory(prefix='kosu-') as g:   # araç lane'e yazmaz: önceden konmuş bağ izlenirdi
        rc, out = calistir([PDFTOPPM, '-r', '200', '-png', '-f', str(ilk), '-l', str(son), f,
                            os.path.join(g, os.path.basename(cik))], kok, dict(os.environ), 120)
        try:
            pngs = sorted(os.path.basename(p) for p in lane_tasi(kok, os.path.dirname(cik), g) if p.endswith('.png'))
        except OSError as e:
            return sonuc(2, 'red', 'cikti= yazılamadı (klasör değişmiş ya da bağ): %s' % e)
    return sonuc(rc, 'tamam' if rc == 0 else 'hata', 'png=' + ', '.join(os.path.join(os.path.relpath(os.path.dirname(cik), kok), p) for p in pngs[:20]),
                 out.strip().splitlines()[-4:])


def _ozet(yollar):
    h = hashlib.sha256()
    for kok in yollar:
        if os.path.isfile(kok):
            h.update(kok.encode() + b'\0' + open(kok, 'rb').read())
            continue
        for d, alt, dosyalar in os.walk(kok):
            alt.sort()
            alt[:] = [a for a in alt if a != '__pycache__']
            for ad in sorted(dosyalar):
                if ad.endswith('.pyc'):
                    continue
                p = os.path.join(d, ad)
                h.update(p.encode() + b'\0')
                if os.path.islink(p):
                    h.update(b'->' + os.readlink(p).encode())
                elif os.path.isfile(p):
                    with open(p, 'rb') as fh:
                        for parca in iter(lambda: fh.read(1 << 20), b''):
                            h.update(parca)
    return h.hexdigest()


def parts_yollari(kok):
    return [os.path.join(kok, 'tools/parts.py'), os.path.join(kok, '.venv-partuno')]


def guven(arac, proje):
    """Şef: proje aracının bugünkü halini güvenilir say (özetini lane dışına kaydet)."""
    proje = os.path.realpath(os.path.expanduser(proje))
    if arac != 'parts':
        raise SystemExit('yalnız: guven parts <proje-kökü>')
    yollar = parts_yollari(proje)
    if not all(os.path.exists(p) for p in yollar):
        raise SystemExit('parts.py ya da .venv-partuno yok: ' + proje)
    os.makedirs(GUVEN, exist_ok=True)
    kayit = {'proje': proje, 'ozet': _ozet(yollar), 'zaman': time.strftime('%Y-%m-%dT%H:%M:%S')}
    _yaz(os.path.join(GUVEN, 'parts-%s.json' % hashlib.sha1(proje.encode()).hexdigest()[:12]), json.dumps(kayit))
    print('güvenildi: %s (%s…)' % (proje, kayit['ozet'][:12]))


def parts(kok, is_):
    komut, mpn = is_.get('komut', ''), is_.get('mpn', '')
    if komut not in PARTS_KOMUT or not re.fullmatch(r'[A-Za-z0-9._+/#()\- ]{1,80}', mpn):
        return sonuc(2, 'red', 'komut=check|part|subs|search, mpn= harf/rakam/._+-/#() (en çok 80)')
    # proje kökü: lane dizini ya da bir üstü (worktree) — güven kaydı olan ilk kök
    for aday in (kok, os.path.dirname(kok)):
        kayit = os.path.join(GUVEN, 'parts-%s.json' % hashlib.sha1(aday.encode()).hexdigest()[:12])
        if os.path.isfile(kayit):
            break
    else:
        return sonuc(2, 'red', 'parts için güven kaydı yok: şef `kosu.py guven parts <proje>` çalıştırmalı')
    with open(kayit) as fh:
        k = json.load(fh)
    if _ozet(parts_yollari(k['proje'])) != k['ozet']:
        return sonuc(2, 'red', 'tools/parts.py ya da .venv-partuno güven kaydından sonra değişti: şef yeniden `guven` çalıştırmalı')
    py = os.path.join(k['proje'], '.venv-partuno/bin/python')
    rc, out = calistir([py, '-I', os.path.join(k['proje'], 'tools/parts.py'), komut] + ([mpn] if mpn else []),
                       k['proje'], dict(os.environ), sure_al(is_, 120))
    yanit = os.path.join(kok, KUYRUK, 'parts-%s-%s.txt' % (komut, re.sub(r'[^A-Za-z0-9._-]', '_', mpn)[:40]))
    _yaz(yanit, out)
    return sonuc(rc, 'tamam' if rc == 0 else 'hata', 'yanit=' + os.path.relpath(yanit, kok), out.strip().splitlines()[:12])


# ── kuyruk ──────────────────────────────────────────────────────────────────────────────────────────────────

def isle(kok, ad, is_, calisiyor=None):
    arac = is_.get('arac', '')
    izin = os.environ.get('ORKESTRA_ARACLAR')
    if izin is not None and arac not in {s.strip() for s in izin.split(',') if s.strip()}:
        return sonuc(2, 'red', 'bu görevde araca izin yok: ' + arac)
    if arac == 'medya':
        # -I altında çalışma klasörünün betiklerini import etme.
        yol = os.path.join(os.path.dirname(os.path.realpath(__file__)), 'medya.py')
        spec = importlib.util.spec_from_file_location('orkestra_medya', yol)
        medya = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(medya)
        return sonuc(*medya.sonuc(kok, is_))
    if arac == 'ltspice':
        f = ic_yol(kok, is_.get('dosya'))
        if not f or not os.path.isfile(f) or not re.search(r'\.(cir|net|asc|sp)$', f, re.I):
            return sonuc(2, 'red', 'dosya lane dizininde değil ya da .cir/.net/.asc/.sp değil')
        try:
            raw_mb = max(10, min(2000, int(is_.get('raw_mb') or RAW_UST_MB)))
        except ValueError:
            raw_mb = RAW_UST_MB
        neden = lt_yazma_reddi(f)
        if neden:
            return sonuc(2, 'red', neden)
        return ltspice(f, sure_al(is_), raw_mb, kok, ad, calisiyor, is_.get('ascii') in ('1', 'evet', 'true'))
    if arac == 'kicad-cli':
        komut = ' '.join(is_.get('komut', '').split())
        if komut not in KICAD:
            return sonuc(2, 'red', 'izinli olmayan kicad-cli komutu: %r (izinli: %s)' % (komut, ', '.join(KICAD)))
        f = ic_yol(kok, is_.get('dosya'))
        cik = ic_yol(kok, is_.get('cikti'), var_olmali=False)
        if not f or not cik:
            return sonuc(2, 'red', 'dosya/cikti lane dizininin içinde olmalı (cikti klasörü var olmalı)')
        if not os.path.isfile(KICAD_CLI):
            return sonuc(127, 'hata', 'kicad-cli bulunamadı: ' + KICAD_CLI)
        with tempfile.TemporaryDirectory(prefix='kosu-') as g:   # kicad-cli lane'e doğrudan yazmaz
            ara = os.path.join(g, os.path.basename(cik))
            if os.path.isdir(cik):
                os.mkdir(ara)
            rc, out = calistir([KICAD_CLI] + KICAD[komut] + ['--output', ara, f], kok, dict(os.environ), sure_al(is_))
            try:
                if os.path.exists(ara):
                    lane_tasi(kok, cik, ara)
            except OSError as e:
                return sonuc(2, 'red', 'cikti= yazılamadı (klasör değişmiş ya da bağ): %s' % e)
        return sonuc(rc, 'tamam' if rc == 0 else 'hata', 'cikti=' + os.path.relpath(cik, kok), out.strip().splitlines()[-8:])
    if arac == 'konnect':
        return konnect(kok, ad, is_)
    if arac == 'indir':
        return indir(kok, is_)
    if arac == 'pdf2png':
        return pdf2png(kok, is_)
    if arac == 'parts':
        return parts(kok, is_)
    return sonuc(2, 'red', 'bilinmeyen arac: %r (ltspice | kicad-cli | konnect | indir | pdf2png | parts | medya | iptal)' % arac)


def yaz_sonuc(yol, s, gecen):
    metin = 'rc=%d\ndurum=%s\nsure=%ds\n%s\n' % (s['rc'], s['durum'], int(gecen), s['ozet'])
    metin += ''.join('| ' + str(x)[:300] + '\n' for x in s['satirlar'])
    _yaz(yol, metin)


def once(kok):
    q = os.path.join(kok, KUYRUK)
    if os.path.islink(q) or not os.path.isdir(q):
        return 0
    n = 0
    isler = sorted(i for i in os.listdir(q) if i.endswith('.job'))
    # önce iptaller: başlamamış hedefi iptal et (çalışanı koşu döngüsü durdurur)
    for isim in isler:
        ad = isim[:-4]
        yol = os.path.join(q, isim)
        if not re.fullmatch(r'[A-Za-z0-9._-]{1,80}', ad) or os.path.exists(os.path.join(q, ad + '.sonuc')):
            continue
        is_ = oku_is(yol)
        if is_.get('arac') != 'iptal':
            continue
        hedef = is_.get('hedef', '')
        if os.path.exists(os.path.join(q, hedef + '.calisiyor')):
            continue   # çalışıyor: koşu döngüsü görecek, sonra bu iptalin sonucu yazılır
        if re.fullmatch(r'[A-Za-z0-9._-]{1,80}', hedef) and os.path.isfile(os.path.join(q, hedef + '.job')) \
                and not os.path.exists(os.path.join(q, hedef + '.sonuc')):
            yaz_sonuc(os.path.join(q, hedef + '.sonuc'), sonuc(130, 'iptal', 'başlamadan iptal edildi'), 0)
        yaz_sonuc(os.path.join(q, ad + '.sonuc'), sonuc(0, 'tamam', 'iptal işlendi: ' + hedef), 0)
        n += 1
    for isim in sorted(i for i in os.listdir(q) if i.endswith('.job')):
        ad = isim[:-4]
        if not re.fullmatch(r'[A-Za-z0-9._-]{1,80}', ad):
            continue
        yol, sonuc_yol, calisiyor = os.path.join(q, isim), os.path.join(q, ad + '.sonuc'), os.path.join(q, ad + '.calisiyor')
        if os.path.exists(sonuc_yol) or os.path.islink(yol):
            continue
        is_ = oku_is(yol)
        if is_.get('arac') == 'iptal':
            continue
        _yaz(calisiyor, 'baslangic=%s\n' % time.strftime('%Y-%m-%dT%H:%M:%S'))
        bas = time.time()
        try:
            s = isle(kok, ad, is_, calisiyor)
        except Exception as e:   # noqa: BLE001 — kuyruk ölmesin, hata sonuç dosyasına
            s = sonuc(1, 'hata', 'kuyruk hatası: %s' % e)
        yaz_sonuc(sonuc_yol, s, time.time() - bas)
        try:
            # Çalışma sırasında kuyruğun yerine bağlantı konduysa dışarıdan dosya silme.
            ust = os.open(q, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.unlink(os.path.basename(calisiyor), dir_fd=ust)
            finally:
                os.close(ust)
        except OSError:
            pass
        n += 1
    return n


def serve(kok, pid):
    while True:
        once(kok)
        if not _yasiyor(pid):
            once(kok)   # son anda bırakılan iş
            return
        time.sleep(2)


if __name__ == '__main__':
    a = sys.argv[1:]
    if len(a) >= 2 and a[0] in ('serve', 'once'):
        kok = os.path.realpath(a[1])
        os.makedirs(os.path.join(kok, KUYRUK), exist_ok=True)
        if a[0] == 'once':
            print(once(kok))
        else:
            serve(kok, int(a[2]))
    elif len(a) >= 2 and a[0] == 'ltspice':   # şef: kum havuzu dışından, aynı kilit ve denetimle
        f = os.path.realpath(a[1])
        s = ltspice(f, max(10, min(SURE_UST, int(a[2]))) if len(a) > 2 else 400, kok=os.path.dirname(f))
        print('rc=%d durum=%s %s' % (s['rc'], s['durum'], s['ozet']))
        for x in s['satirlar']:
            print('| ' + x)
        sys.exit(s['rc'])
    elif len(a) == 3 and a[0] == 'guven':
        guven(a[1], a[2])
    else:
        print(__doc__)
        sys.exit(1)
