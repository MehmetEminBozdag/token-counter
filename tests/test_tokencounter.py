import datetime, importlib.util, json, os, pathlib, subprocess, sys, tempfile, time, unittest

KOK = pathlib.Path(__file__).resolve().parents[1]
CLI = KOK / 'scripts' / 'tokencounter.py'
os.environ['TOKEN_COUNTER_CLAUDE_CLI'] = ''   # testler gerçek claude'u çağırmaz


def yukle(ortam):
    eski = {k: os.environ.get(k) for k in ortam}
    os.environ.update(ortam)
    try:
        spec = importlib.util.spec_from_file_location('tc_test', CLI)
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        return m
    finally:
        for k, v in eski.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


class TokenCounterTest(unittest.TestCase):
    def test_kisisel_ayar_repoda_degil_ayar_dosyasindan(self):
        with tempfile.TemporaryDirectory() as d:
            ayar = pathlib.Path(d, 'config.json')
            ayar.write_text(json.dumps({'renamedProjects': {'eski': 'yeni'}, 'projectsRoot': d}))
            m = yukle({'TOKEN_COUNTER_CONFIG': str(ayar)})
            self.assertEqual(m.ozet.TASINAN, {'eski': 'yeni'})
            self.assertEqual(m.ozet.kok_proje('eski'), 'yeni')
            self.assertEqual(m.ozet.DEV, d)
        m = yukle({'TOKEN_COUNTER_CONFIG': '/olmayan/config.json'})
        self.assertEqual(m.ozet.TASINAN, {})   # kişisel eşleme yoksa boş

    def test_onbellek_gidis_donus_ve_kod_izi(self):
        with tempfile.TemporaryDirectory() as d:
            m = yukle({'TOKEN_COUNTER_CONFIG': '/olmayan/config.json'})
            yol = os.path.join(d, 'c', 'cache.json')
            alt = (('/a/b.jsonl', 1, 2, 3, 4),)
            m.ozet._onbellek['/x.jsonl'] = (5, 6, {'sessionId': 'x'}, 7, alt)
            m.ozet._cdx_onbellek['/y.jsonl'] = (1, 2, None, 3)
            m.ozet._dort['x'] = [[1, 2, 3, 4]]
            m.onbellek_kaydet(yol)
            self.assertEqual(os.stat(yol).st_mode & 0o777, 0o600)
            m2 = yukle({'TOKEN_COUNTER_CONFIG': '/olmayan/config.json'})
            self.assertTrue(m2.onbellek_yukle(yol))
            self.assertEqual(m2.ozet._onbellek['/x.jsonl'], (5, 6, {'sessionId': 'x'}, 7, alt))  # alt izi demet kalır
            self.assertEqual(m2.ozet._cdx_onbellek['/y.jsonl'], (1, 2, None, 3))
            veri = json.loads(pathlib.Path(yol).read_text())
            veri['kod'] = 'baska'
            pathlib.Path(yol).write_text(json.dumps(veri))
            self.assertFalse(m2.onbellek_yukle(yol))   # kod/tarife değişince eski hesap kullanılmaz

    def test_oturum_sozlesmesi(self):
        m = yukle({'TOKEN_COUNTER_CONFIG': '/olmayan/config.json'})
        s = m.oturum({'sessionId': 's', 'arac': 'codex', 'kaynak': 'kayit', 'baslik': 'B', 'proje': 'p',
                      'token': {'girdi': 1, 'cikti': 2, 'onbellekYazma': 3, 'onbellekOkuma': 4, 'toplam': 10},
                      'apiTahminiUSD': 0.5, 'apiFiyatsizIstek': 1, 'apiKapsam': 'kismi',
                      'gorevler': [{'b': 1, 'e': 2, 'a': 1, 't': 10, 'c': 2, 'm': 'x', 'apiUSD': 0.5,
                                    'apiModelMaliyetleri': {'gpt': {'usd': 0.5, 'istek': 1}}}]})
        self.assertEqual(s['tool'], 'codex')
        self.assertEqual(s['source'], 'log')
        self.assertEqual(s['tokens']['cacheRead'], 4)
        self.assertEqual(s['tasks'][0]['modelCosts']['gpt']['requests'], 1)
        self.assertIsNone(s['tasks'][0]['busy'])
        self.assertEqual(m._gorev({'ar': []})['busy'], [])
        self.assertIsNone(m.oturum({'sessionId': 'h', 'kaynak': 'gecmis'})['costUSD'])   # bilinmeyen ≠ 0

    def test_orkestra_kayitlari_bagimsiz_okuyucu(self):
        with tempfile.TemporaryDirectory() as d:
            ayar = pathlib.Path(d, 'config.json')
            kok = pathlib.Path(d, 'dev')
            ayar.write_text(json.dumps({'projectsRoot': str(kok)}))
            is_ = kok / 'proj' / '.orkestra' / '20261103-0305-deneme'
            is_.mkdir(parents=True)
            (is_ / 'kayit-A-0.json').write_text(json.dumps({'lane': 'A', 'durum': 'calisiyor', 'isAdi': 'Deneme',
                                                           'prompt': 'anahtar sk-' + 'x' * 30}))
            (is_ / 'kayit-A-0-bitir.json').write_text(json.dumps({'durum': 'bitti', 'exitCode': 0}))
            (kok / 'proj' / '.orkestra' / 'gecersiz-ad').mkdir()
            dis = pathlib.Path(d, 'dis')
            dis.mkdir()
            (is_ / 'kayit-B-0.json').symlink_to(dis / 'x.json')   # symlink kayıt okunmaz
            m = yukle({'TOKEN_COUNTER_CONFIG': str(ayar)})
            r = m.orkestra_kayitlari()
            self.assertEqual(len(r), 1)
            self.assertEqual(r[0]['durum'], 'bitti')
            self.assertEqual(r[0]['id'], 'proj/20261103-0305-deneme/kayit-A-0')
            self.assertEqual(r[0]['sohbet'], 'proj')
            self.assertNotIn('sk-xxxx', r[0]['prompt'])

    def test_cli_surum(self):
        r = subprocess.run([sys.executable, '-I', str(CLI), 'version'], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0)
        self.assertEqual(json.loads(r.stdout)['schema'], 'token-counter/snapshot@2')
        # the menu shows the core's version: it must follow the app's (it said 0.2.0 in 0.3.0)
        app = json.loads((CLI.parents[1] / 'app' / 'package.json').read_text())['version']
        self.assertEqual(json.loads(r.stdout)['version'], app)
        r = subprocess.run([sys.executable, '-I', str(CLI)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 2)




class ClaudeLimitTests(unittest.TestCase):
    METIN = ('Current session: 34% used \u00b7 resets Jan 1 at 4pm (Europe/Istanbul)\n'
             'Current week (all models): 90% used \u00b7 resets Jan 5 at 12pm (Europe/Istanbul)\n')

    def test_usage_output_gives_both_windows(self):
        tc = yukle({})
        a, b = tc.kullanim_metni(self.METIN)
        self.assertEqual((a['id'], a['usedPercent'], b['id'], b['usedPercent']), ('5h', 34.0, 'weekly', 90.0))
        self.assertEqual(b['resetsAt'] - a['resetsAt'], 3 * 86400 + 20 * 3600)

    def test_lost_connection_keeps_the_last_reading_and_retries_soon(self):
        tc = yukle({})
        with tempfile.TemporaryDirectory() as d:
            cli, yol, now = pathlib.Path(d, 'claude'), os.path.join(d, 'l.json'), time.time()
            cli.write_text('#!/bin/sh\nexit 1\n'); cli.chmod(0o755)
            son = {'denendi': now - 500, 'olculdu': now - 500, 'pencereler': [
                {'id': '5h', 'usedPercent': 40.0, 'windowMinutes': 300, 'resetsAt': int(now) - 60}]}
            pathlib.Path(yol).write_text(json.dumps(son))
            os.environ['TOKEN_COUNTER_CLAUDE_CLI'] = str(cli)
            try:
                limit, _ = tc.claude_gercek_limit(yol)
            finally:
                os.environ['TOKEN_COUNTER_CLAUDE_CLI'] = ''
            self.assertEqual(limit['windows'][0]['usedPercent'], 40.0)
            self.assertEqual(json.loads(pathlib.Path(yol).read_text())['bekle'], 120)

    def test_new_year_and_time_only_resets(self):
        tc = yukle({})
        now = datetime.datetime(2026, 12, 31, 23, 0, tzinfo=datetime.timezone.utc)
        self.assertEqual(tc._sifirlanma('Jan 1 at 1am', 'UTC', now) - int(now.timestamp()), 7200)
        self.assertEqual(tc._sifirlanma('1:30am', 'UTC', now) - int(now.timestamp()), 9000)


if __name__ == '__main__':
    unittest.main()
