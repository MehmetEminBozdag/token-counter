# Orkestra — Codex lane ayrıntısı

(SKILL.md bölüm 8'den taşındı; ilk Codex lane'inden önce bir kez oku.)


Her zaman bu betikle (ham `codex exec` yazma):
```bash
~/.claude/skills/orkestra/scripts/codex-lane.sh <model> <effort> <sandbox> <brif.md> <rapor.md> [dizin] [süre-sn] [görsel.png …]
# ör: ... gpt-6.2-sol high workspace-write .orkestra/R/brif-C.md .orkestra/R/rapor-C.md ../repo-ork-C 2400
```
- Betik: `--ephemeral` (Codex uygulamasının sohbet listesinde görünmez, diske oturum yazmaz),
  `< /dev/null`, `config.toml` hiç yüklenmez (`--ignore-user-config`: MCP ve bildirim yok), eklenti ve uygulama
  bağlayıcıları kapalı, hat alt ajan açamaz (`agents.enabled=false`), `danger-full-access` reddedilir, 1800 sn süre
  bekçisi (Astra: varsayılan 900, en çok 1800).
- CLI: ChatGPT uygulamasının kendi Codex'i (varsa), yoksa PATH'teki; `ORKESTRA_CODEX_BIN` ile sabitlenir. Başlamadan sürüm,
  model, efor ve görsel desteği yerel listeden doğrulanır, `<rapor>.cli.json`'a yazılır. Devam turu aynı CLI, sürüm, model,
  dizin ve araçlarla yapılır; değilse çıkış 7. Devam raporu başka dosyaya yazılacaksa `ORKESTRA_ONCEKI_RAPOR=<ilk rapor>` ver.
- Brif/rapor/dizin yolları göreli verilebilir; betik çağrıldığı dizine göre mutlaklaştırır (`CODEX_DEVAM` lane
  dizinine `cd` eder). Boşluktan ibaret brif çıkış 1; günlükte "Handling empty user input" çıkış 3.
- Keşif/inceleme: `read-only`, iz bırakmaz (varsayılan `--ephemeral`).
- Yazma: `workspace-write` + kendi worktree'si + `CODEX_KALICI=1` (oturum kaydedilir, Codex uygulamasının
  listesinde görünür; kullanıcı onayladı). Çıktının son satırındaki `(oturum: <id>)`'yi sakla.
- Bash'te `run_in_background` ile başlat; bitince bildirim gelir. Polling yapma.
- Çıkış kodları: 0 tamam · 2 codex hata · 3 boş rapor · **5 Codex limiti doldu** · **6 başlatılmadı (kalan limit
  bu hatta yetmiyor; ön kontrol)** · 7 başlatılmadı (CLI/model/efor/görsel uygun değil) · 124 süre aşımı · 130 iptal. Ön kontrolü yalnız kullanıcı "yine de başlat" derse
  `CODEX_ONKONTROL=0` ile atla. İş boyu tahmini değiştirir: `CODEX_BOY=kucuk|orta|buyuk`.
- Geçmiş: her hat `~/.claude/skills/orkestra/.orkestra/codex-gecmis.json`'a "tokens used" ve önce/sonra limitini yazar
  (yalnız canlı okumalar oran öğretir; örtüşen hatlar tek ölçüm sayılır; o sırada başka bir Codex sohbeti çalıştıysa kota
  farkı hatta yazılmaz; Astra'nın oranı ayrı tutulur). `codex-butce.py tahmin <model:effort>` gösterir.
  Çıkış 5 → aynı işi Codex'e tekrar verme; aşağıdaki devir kuralını uygula.
- Başarı = çıkış 0 **ve** rapor dolu **ve** son satırda VERDICT. Codex'in özetine güvenme:
  diff'i reviewer'a okut, testi kendin (ya da reviewer) koştur.

## Codex limiti (çıkış 5) — devir kuralı

Betik çıktısı sıfırlanma saatini verir ("try again at …"); yoksa `codex-limit.sh`'deki "(N dk sonra)" değerine bak
("geçmişte" ya da `?` = bilinmiyor). Limit görüldükten sonra sıfırlanana kadar yeni Codex lane'i açma; sıradaki
Codex işleri de bu kurala girer.
- Sıfırlanmaya **≤60 dk**: lane'i beklet, öteki lane'ler sürsün; sıfırlanınca aynı lane'i `CODEX_DEVAM=<oturum-id>`
  ile (id yoksa diriltme mesajıyla, SKILL bölüm 9) yeniden aç.
- **>60 dk ya da bilinmiyor**: lane'i Claude alt agent'ına devret, Codex'in bıraktığı yerden:
  - Tip: `workspace-write` lane → `orkestra-isci`; `read-only` → `orkestra-kesif` ya da (inceleme ise) `orkestra-inceleme`.
  - Model/effort: luna ve sol → `sonnet`, aynı effort; iş hassassa `opus` high. SKILL bölüm 3'teki Pro sınırı
    aşılmışsa devretmeden kullanıcıya sor (agy varsa önce agy).
  - Aynı çalışma dizininde (Codex'in worktree'si; `isolation` verme). Brif = özgün brif + şu giriş:
    `Önceki Codex denemesi kullanım limitinde kesildi. Önce bu dizinde git status, git diff, git log ve
    <rapor> dosyasına bak. Commit'lenmemiş değişiklikler Codex'in yarım işi: doğrula, kullanılabilir olanı
    koru, kaldığın yerden devam et; yapılmışı baştan yazma.` Rapor yolu: `rapor-<lane>-devir.md`.
  - Plan satırında göster: `C codex sol→claude sonnet/high (Codex limit, sıfırlanma 286 dk)`. Hat kaydı devir için
    ayrı kayıttır: aynı lane, `--kaynak claude`, `--tur` bir artır, `--alan devir=codex-limit`.
  - İnceleme kuralı değişmez: devralan Claude, kendi işini onaylamaz; reviewer ayrı agent olur.

## Koşu kuyruğu (kum havuzunda yapılamayan işler)

Codex'in kum havuzu Wine'ın Mach port kaydını (LTspice), Konnect'in proje oluşturmasını, ağı ve anahtarlı araçları engeller;
hiçbir `sandbox_workspace_write` ayarı açmaz (2026-11-13 denendi), `danger-full-access` yasak. `workspace-write` lane'inde
`codex-lane.sh` lane süresince `scripts/kosu.py`'yi kum havuzu dışında çalıştırır (servis/port yok, lane bitince durur).
Codex `.orkestra-kosu/<ad>.job` bırakır (`anahtar=değer` satırları), sonucu `<ad>.sonuc`'tan okur. Brife ekle:
```
KOŞU: LTspice, kicad-cli, Konnect, indirme, pdf2png ve parts işlerini doğrudan çalıştırma; .orkestra-kosu/<ad>.job bırak:
  arac=ltspice  dosya=sim/x.cir  sure=<sn>  [raw_mb=500]
  arac=kicad-cli  komut=sch erc|pcb drc|sch export netlist|…  dosya=x.kicad_sch  cikti=out/erc.json
  arac=konnect  dosya=build/adimlar.json      ([["araç", {args}], …]; yanıt <ad>.konnect.json)
  arac=indir  url=https://…  cikti=ds/x.pdf     (izinli alan adları, ≤20 MB, pdf/html)
  arac=pdf2png  dosya=ds/x.pdf  sayfa=3-5  cikti=ds/x   (200 dpi PNG; görüntüyü kendin incele)
  arac=parts  komut=check|part|subs|search  mpn=<parça>
  arac=medya  dosya=video/kayit.mp4  cikti=kanit/x  kare=0,1.25  [ses=0:15]   (manifest.json + PNG + WAV)
  arac=iptal  hedef=<ad>
Bekle: until [ -f .orkestra-kosu/<ad>.sonuc ]; do sleep 10; cat .orkestra-kosu/<ad>.calisiyor 2>/dev/null; done
Sonuç: rc=0 durum=tamam yalnız iş gerçekten bittiyse. LTspice: 124 sure_asimi · 125 raw_sinir · 130 iptal · 3 yarim
(log "Total elapsed time" içermiyor). red = iş kurala uymadı (sebep yazılır). Aynı işi sonuç beklemeden yeniden bırakma.
.orkestra-kosu/'yu commit'leme.
```
- **LTspice:** tek koşu (tüm lane'ler ve şefin `tools/ltspice_run.sh`'ı ortak kilit; başlamadan çalışan LTspice.exe kalmamalı).
  Süre aşımı, `.raw` sınırı ve iptalde Wine içindeki `LTspice.exe` de durdurulur. Bu projede tek koşu 15 sn–3 dk, `.step`'li
  10 dk+: `sure`'yi tahminin 2–3 katı ver, `.save` ile kaydı sınırla. `.calisiyor` başlangıç, PID, geçen süre ve `.raw` MB'ını gösterir.
- **Sonucu okumak — önce SAYI:** kesin değerde (tepe, son değer, gecikme, eşik geçişi, kazanç) model sayıyı resimden
  güvenilir okur; grafik biçim içindir (salınım, aşma, sıçrama). Kum havuzunda (numpy/matplotlib var):
  `python3 ~/.claude/skills/orkestra/scripts/ltraw.py bilgi|ozet|gecis|csv|ciz <x.raw> …`
  — `ozet --iz 'V(out)' --zaman 1m,2m` (AC: `--frekans 1k` → dB/faz, -3 dB), `gecis --esik 0.5`, `ciz --png x.png`
  (`.step`'te `--adim N|hepsi`; adım parametreleri .log'dan). Kesin ölçüm için devreye `.meas` koy: değer `.log`'a düz yazılır.
  `.raw`'ı kendin ayrıştırmaya çalışma (ikili, UTF-16 başlık). `ascii=1` gerekmez (5 kat büyük; ltraw ikiliyi okur).
  Grafiği `view_image` ile inceleyebilirsin; ama değeri sayıdan al.
- **Konnect:** izinli araçlar şemayı kuran/düzenleyen `create_project, batch_*, add_*, edit_schematic_component, run_erc,
  export_netlist_summary, render_schematic_png, create_footprint` ve okuyan `get_*`. Yol argümanları lane içinde (okumada KiCad
  kütüphaneleri de); `create_footprint` kullanıcının global footprint kütüphanesine yalnız YENİ dosya yazabilir. KiCad açıksa ya da
  hedef klasörde `~*.lck` varsa yazan çağrı reddedilir. Lane'deki `tools/kmcp.py` kullanılmaz; kuyruk kendi istemcisini çalıştırır.
  Projeye özel kurulum betikleri (ör. `build/kur.sh`) kuyruktan çalışmaz: Codex üretici betiği kum havuzunda koşturur, çıkan
  JSON adımlarını `arac=konnect` ile verir. Şema PNG'sini kırpmak için kum havuzundaki Python+PIL yeterli.
- **indir:** yalnız https ve izinli alan adları (`kosu.py` `INDIR_ALANLAR` + `~/.config/orkestra/indir-alanlar.txt`); yönlendirme de
  izinli alana gitmeli. Brif kuralı: URL'ye kullanıcı/proje adı ya da proje verisi koyma.
- **parts:** anahtarlar Codex'e geçmez. Lane'deki `tools/parts.py` ve `.venv-partuno` ancak şefin onayladığı haliyle çalışır:
  şef bir kez `python3 -I ~/.claude/skills/orkestra/scripts/kosu.py guven parts <proje-kökü>` (değişirse yeniden).
- **medya:** ffprobe/ffmpeg sabit argümanla, lane içindeki tek dosyada çalışır: en çok 12 kare, 120 sn ses, 120 sn süre.
  Dış yol, bağlantı, URL, oynatma listesi ve var olan çıktı klasörü reddedilir. `zamanSn` gerçekten alınan karenin zamanıdır.
- **Araç izni:** `ORKESTRA_ARACLAR=medya,pdf2png` yalnız bu araçları açar, boş değer hiçbirini; `orkestra.py calistir` bunu `--arac`'tan kurar.
- Güvenlik ilkesi: iş dosyası komut seçemez; lane'in yazabildiği hiçbir betik kum havuzu dışında onaysız çalışmaz.
- `read-only` lane'de kuyruk yoktur. read-only lane boş geçici klasörde `workspace-write` çalışır (heredoc/TMPDIR için);
  proje yazılamaz, mutlak yolla okunur (KiCad kurulum kütüphaneleri ve `~/Documents/KiCad` dahil).

## Uzun lane: ayrık kip

Bash aracının süre sınırı lane'den kısa olabilir. `codex-lane.sh --ayrik <aynı argümanlar>` hemen döner; lane şefin aracından
bağımsız sürer ve bitince `<rapor>.bitti` (`cikis=<kod>`) yazar. Beklemek için tek satır (`run_in_background`):
`~/.claude/skills/orkestra/scripts/codex-bekle.sh <rapor.md>` → bitince özet, çıkış kodu lane'inkidir. `pgrep` döngüsü kurma.

## Codex tuzakları

- macOS'te `timeout` yok (betik kendi bekçisini kullanır).
- `codex exec` stdin açıkken asılı kalır → `< /dev/null` (betikte var).
- Codex (`workspace-write`) worktree'de commit atamaz: worktree'nin git dizini ana deponun `.git/worktrees/`
  altındadır, kum havuzu dışında kalır (`index.lock: Operation not permitted`). Brifte "commit atma, değişikliği
  dosyada bırak" yaz; lane bitince şef `git -C <worktree> add <dosyalar> && commit` ile o branch'e commitler.
  Raporu da dosyaya değil son yanıt olarak iste (`-o` ile kaydedilir). (2026-10-26)