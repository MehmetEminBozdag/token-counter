# Orkestra — Antigravity (agy) lane ayrıntısı

(SKILL.md bölüm 8b'nin ayrıntısı; ilk agy lane'inden önce bir kez oku.)

agy = Antigravity CLI (`~/.local/bin/agy`, kendini günceller). Hesap Antigravity uygulamasınınkidir; ayrı giriş
gerekmez (`agy-limit.sh` okuyorsa bağlıdır). Orkestrada iki model ("Gemini Models" havuzu;
Gemini 3.8 Flash 2026-11-30'da kaldırıldı):
- **`gemini-4-hydrogen-medium`** (basitse `-low`): büyük repo ilk incelemesi, çok dosya / uzun log / doküman taraması, graphify.
- **`gemini-4-neon-high`** (hızlı incelemede `-medium`): kritik işte ikinci göz, Codex darken hızlı inceleme, **video ve ses analizi**.
Kod yazdırma, karar verdirme. Kalite bizde henüz ölçülmedi: kayıtta karne alanlarını doldur (SKILL bölüm 2).

Her zaman bu betikle (ham `agy -p` yazma):
```bash
~/.claude/skills/orkestra/scripts/agy-lane.sh <model> <read-only|outbox> <brif.md> <rapor.md> [dizin] [süre-sn]
# ör: ... gemini-4-hydrogen-medium read-only .orkestra/R/brif-K.md .orkestra/R/rapor-K.md . 1200
```
- `read-only`: dosya okur; yazma, komut, MCP ve web reddedilir.
- `outbox`: ek olarak YALNIZ `~/.orkestra-agy-cikis/` altına yazabilir (projeye yazma açıkça deny; 2026-12-07 testi).
- `dizin` agy'nin çalışma alanıdır; okuyacağı dosyalar onun altında olmalı.
- Çıktı JSON'dan rapora yazılır; log'da `reddedilen=` alanı hangi aracın reddedildiğini gösterir.
  Boş rapor (çıkış 3) + reddedilen dolu → brif araç istedi (komut, yasak yere yazma); brifi düzelt.
- Çıkış kodları codex-lane ile aynı: 0 · 1 argüman · 2 agy hata · 3 boş rapor · 124 süre aşımı.
- Çıktının son satırı `(konuşma: <id>)`; düzeltme turu için sakla. Devam: `AGY_DEVAM=<id> agy-lane.sh ...`.
  Not: devam genelde ilk çağrı kadar hızlıdır; bir kez ~6 dk sürdü, bu yüzden süre sınırını kısaltma.
- Konuşmalar Antigravity'de kalıcıdır (ephemeral modu yok). Lane kaydını agy için de yaz: `--model "agy:<model>"`.
- Bash'te `run_in_background` ile başlat; polling yapma.
- Her çağrının taban maliyeti ~25k girdi tokenı (Gemini havuzu); çok küçük işleri tek brifte birleştir.

## Okuma lane'i brifi

- ÖNCE OKU yerine **OKU**: dosya/klasör listesi ya da desen (`src/**/*.ts`), atlanacaklar (`node_modules`, build).
- Komut çıktısı gerekiyorsa (git log, test çıktısı, diff) şef ya da Codex önce dosyaya yazar
  (`git log --stat -50 > .orkestra/R/gitlog.txt`), agy o dosyayı okur.
- İstenen çıktı biçimini ver: "## ÖZET (≤8 satır)", sonra dosya:satır listeleri. Ayrıntı ≤ 150 satır.
- "Emin olmadığını işaretle; dosya:satır vermediğin iddiayı yazma" satırını ekle. Flash hızlı ama yüzeysel
  kalabilir: rapor malzemedir, kararı şef verir.

## Video ve ses lane'i (Neon)

`orkestra.py calistir --gorev video|ses --medya <dosya>` ile koş (SKILL bölüm 8c): dosya yolunu ve "açamıyorsan uydurma, blocked de"
sözleşmesini brife kendisi ekler. CLI'da dosya ekleme bayrağı yok; model dosyayı kendi okuma aracıyla açar. Dosya çalışma dizininde olmalı.
Brifte soru + zaman aralığı + beklenen olay olsun. `missing: video|audio` dönerse aynı işi tekrarlama, SKILL 8c'deki yedek yola geç.
Ölçülen (2026-12-15, yapay 12 sn video + 9 sn ses, her biri ~30 sn ve ~32 bin token): görüntü, hareket yönü, Türkçe konuşma
ve videodaki zamanlar doğru; yalnız-ses kayıtta zamanlar ~2 sn kaydı. Seste zamanı `medya.py --ses` ile ölçerek düzelt.
Kişisel kayıt Google'a gider: önce "Kim okuyabilir" tablosu, yoksa kullanıcıya sor.

## graphify akışı (anlamsal çıkarım agy'de)

graphify'ın kod kısmı (AST) LLM istemez; şef ya da Codex `graphify` skill'inin Part A'sını olduğu gibi koşar.
Claude limitini yiyen kısım Part B'dir (doküman/makale/görsel parçaları): orkestrada Claude alt agent'ları yerine agy.
1. Skill'deki Step B0/B1'i şef koşar (önbellek denetimi, parça listesi). Kod dışı dosya yoksa Part B atlanır.
2. Her parça için bir agy `outbox` lane'i (en çok 3 paralel). Brif = graphify'ın `references/extraction-spec.md`
   istemi (FILE_LIST, CHUNK_NUM, TOTAL_CHUNKS, DEEP_MODE yerine konmuş) + ÇIKIŞ satırı:
   "Sonucu yalnız `~/.orkestra-agy-cikis/<iş>/graphify/chunk_NN.json` dosyasına write_file ile yaz. Terminal kullanma."
3. Lane'ler bitince şef: `cp ~/.orkestra-agy-cikis/<iş>/graphify/chunk_NN.json graphify-out/.graphify_chunk_NN.json`;
   geçersiz JSON'u atla ve söyle. Token sayılarını agy log'undaki `usage` alanından yaz.
4. Step B3 ve Part C'yi skill'deki gibi şef koşar. Sonra `~/.orkestra-agy-cikis/<iş>/` klasörünü sil.

## İzinler (değiştirme)

- `agy-lane.sh` izinleri her çağrıda `--settings` ile oturumluk verir: `deny: command(*), mcp(*), read_url(*),
  execute_url(*)` + read-only'de `write_file(*)`, outbox'ta proje klasörüne `write_file(<dizin>)`; outbox modunda
  `allow: write_file(~/.orkestra-agy-cikis/)`; `toolPermission: request-review`. `settings.json`'a yazılmaz.
- agy 1.5+ çalışma klasörüne yazmayı kendiliğinden izinli sayar: yazma deny'ı olmadan read-only lane projeye
  `kacak.txt` yazdı (2026-12-07). Yazma yasağını betikten kaldırma; `dogrula.sh --canli` bunu sınar.
- Neden: Antigravity uygulamasının genel izinleri (`~/.gemini/config/config.json` → `globalPermissionGrants`:
  `command(ls)`, `command(npm run)`, `command(docker compose)` …) CLI'ya da geçer. Deny olmadan `--sandbox` açıkken
  bile lane `ls` çalıştırdı (2026-11-05 testi); deny > allow olduğundan betikle reddedildi.
- `settings.json`'a ya da uygulamanın genel izinlerine orkestra için kural EKLEME. 20 Ekim 2026'da
  `command(git diff)` izni `git diff --output=dosya` ile yazmaya yol açmıştı.
  Ayrıntı: `~/.claude/skills/orkestra/belgeler/antigravity-izin-secenekleri.md`.

## agy tuzakları

- agy'deki Claude modelleri artık 5.5 (`claude-opus/sonnet-5-5-*`, ayrı "Claude and GPT models" havuzu) ama yalnız
  yedek (SKILL bölüm 2): salt okuma incelemede araç çağırıp boş dönebiliyordu (2026-10-26, 4.6 ile). Brife
  "yalnız dosya oku, komut/MCP çağırma" yaz; boş dönerse (çıkış 3) tekrar deneme, kullanıcıya sor.
- Model adı `agy models` listesinde yoksa agy hata verir (çıkış 2): Google modelleri kaldırabiliyor
  (3.8 Flash 2026-11-30). Çıkış 2'de önce `agy models` ile adı denetle.
- Komut gerektiren girdiyi (Excel, ikili dosya, veritabanı) agy'ye verme; önce metne çevir.
