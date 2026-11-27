# Orkestra — Antigravity (agy) lane ayrıntısı

(SKILL.md bölüm 8b'nin ayrıntısı; ilk agy lane'inden önce bir kez oku.)

agy = Antigravity CLI (`~/.local/bin/agy`, kendini günceller). Hesap Antigravity uygulamasınınkidir; ayrı giriş
gerekmez (`agy-limit.sh` okuyorsa bağlıdır). Orkestrada tek model: **`gemini-3.8-flash-high`** ("Gemini Models"
havuzu). Görevi ağır ama basit okuma: büyük repo ilk incelemesi, çok dosya / uzun log / doküman taraması,
graphify anlamsal çıkarımı, kritik işte ikinci göz. Kod yazdırma, karar verdirme.

Her zaman bu betikle (ham `agy -p` yazma):
```bash
~/.claude/skills/orkestra/scripts/agy-lane.sh <model> <read-only|outbox> <brif.md> <rapor.md> [dizin] [süre-sn]
# ör: ... gemini-3.8-flash-high read-only .orkestra/R/brif-K.md .orkestra/R/rapor-K.md . 1200
```
- `read-only`: dosya okur; yazma, komut, MCP ve web reddedilir.
- `outbox`: ek olarak YALNIZ `~/.orkestra-agy-cikis/` altına yazabilir (projeye yazma reddedilir; 2026-11-05 testi).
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
  execute_url(*)`; outbox modunda `allow: write_file(~/.orkestra-agy-cikis/)`. `settings.json`'a yazılmaz.
- Neden: Antigravity uygulamasının genel izinleri (`~/.gemini/config/config.json` → `globalPermissionGrants`:
  `command(ls)`, `command(npm run)`, `command(docker compose)` …) CLI'ya da geçer. Deny olmadan `--sandbox` açıkken
  bile lane `ls` çalıştırdı (2026-11-05 testi); deny > allow olduğundan betikle reddedildi.
- `settings.json`'a ya da uygulamanın genel izinlerine orkestra için kural EKLEME. 20 Ekim 2026'da
  `command(git diff)` izni `git diff --output=dosya` ile yazmaya yol açmıştı.
  Ayrıntı: `~/.claude/skills/orkestra/belgeler/antigravity-izin-secenekleri.md`.

## agy tuzakları

- agy'deki Claude 4.6 / GPT-OSS modellerini kullanma: Pro'daki 5.5'ten eski; Claude modelleri salt okuma
  incelemede araç çağırıp boş dönebiliyordu (2026-10-26).
- Komut gerektiren girdiyi (Excel, ikili dosya, veritabanı) agy'ye verme; önce metne çevir.
