# Orkestra — Hat kaydı ve karne alanları

(SKILL.md bölüm 8'den taşındı; işin ilk kaydından önce bir kez oku.)

- **Lane kaydı:** Token Counter uygulamasının Orkestra bölümü (ve yerel Hat dosyası) lane'leri iş klasöründeki
  kayıt dosyalarından okur; claude.ai'ye yazım yok (eski Hat sayfası 2026-11-05'te kaldırıldı). Claude, Codex ve agy
  dahil HER lane için, inceleme lane'leri (R-A…) ve şef (lane Ş) dahil:
  **ZORUNLU YOL: `scripts/hat-kayit.py`** (baslat/bitir; zorunlu alanları denetler, `doc_id` = `<is>__<lane>__<tur>`).
  `--sohbet` ilk mesajı alan oturumun başlığıdır. Başlık okunamıyorsa görevin kısa adı kullanılır. `--cikti` HER ZAMAN iş klasörüne:
  başlangıç `.orkestra/<is>/kayit-<lane>.json` (düzeltme turu: `kayit-<lane>-t<tur>.json`; şef: `kayit-SEF.json`),
  bitiş aynı adın sonuna `-bitir.json`. Aşağıdaki alan listesi betiğin ürettiği biçimdir:
  1. **Lane başlarken** (`baslat`). Alanlar: `startedAt` (ISO), `durum: "calisiyor"`, `is` (`.orkestra/` altındaki klasör adı =
     işin kimliği), `isAdi` (kısa, insan okur: "CAES şeması incelemesi"), `sohbet` (şef oturumunun başlığı),
     `lane` (A, B, … ; reviewer için "R-B" gibi), `tur` (0 = ilk deneme, 1-2 = düzeltme turu), `kaynak`
     (claude | codex | agy), `model` (codex: "codex:gpt-6-luna" — `orkestra.py` bu biçimi ister; eski "gpt-6-luna/medium" da okunur; agy: "agy:gemini-4-hydrogen-medium";
     claude: "claude:sonnet/medium"), `isTuru`, `prompt` (brifin ilk ~1500 karakteri), `label` ("<lane> · çalışıyor").
  2. **Lane bitince** (`bitir`): `durum: "bitti"`, `bitisAt` (ISO), `durationMs`,
     `exitCode`, `reply` (raporun son ~40 satırı), `label` ("<lane> · <VERDICT>").
  3. **İş başında ve sonunda şef kaydı:** `kaynak: "sef"`, `lane: "Ş"`, `isTuru: "plan"`, `prompt` = plan satırı;
     bitişte `reply` = son raporun özeti.
  Token, parola ve `.env` içeriği yazma. Çakışma hatasında (aynı hedef, aynı hat/tur, ikinci şef) o hattı başlatma;
  kayıt başka nedenle yazılamazsa işi durdurma, son raporda söyle. `durum` ile kontrol et.
- **Karne alanları (veri biriktirme; henüz yönlendirme kararı verdirmez):** Hat kaydını Claude alt agent
  lane'leri dahil HER lane için yaz ve şu alanları ekle; inceleme bitince `bitir --alan` ile doldur:
  `isTuru` (kesif | kod | hassas | inceleme | kritik | frontend | test | ikinci-goz | anlama | plan-denetim | 3d | medya | uygulama),
  `ilkVerdict` (yazma lane'i: ilk incelemenin APPROVE/REVISE'ı; reviewer lane'i: kendi verdict'i),
  `blockers` (ilk incelemedeki sayı), `kararlar` (reviewer'ın `decisions` sayısı; kullanıcıya soruldu), `turlar` (düzeltme turu, 0-2), `test` (ilk | sonra | gecmedi | yok),
  `incelenen` (reviewer ise incelediği lane), `yanlisAlarm` (reviewer'ın şefçe geçersiz sayılan blocker sayısı),
  `kacan` (onaylandıktan sonra test/birleştirmede çıkan hata sayısı; yazan ve onaylayan lane'e yaz),
  `briefSorunu` (lane "brif eksik/çelişkili" dediyse ya da anlama testi brifi düzelttirdiyse true; şefin karnesi), `kullaniciDuzeltti` (kullanıcı planı
  ya da sonucu düzelttiyse true; şefin karnesi). Şef için ayrı kayıt: `kaynak: "sef"`, `isTuru: "plan"`.
- `exchanges` koleksiyonunda `ilkVerdict` alanı olan kayıt sayısı 30'u geçtiğinde son raporda kullanıcıya
  bir kez "karne analizi yapalım mı?" diye öner; kendiliğinden yönlendirme değiştirme.

## Başlatma ve kaldığı yerden sürdürme

İlk mesajı alan oturum şeftir. Claude için `--kaynak sef --model claude:opus`, Astra için
`--kaynak sef --model codex:gpt-6.3-astra` örneklerindeki modeli oturumun gerçek modeliyle doldur.
Aynı işte ikinci şef açılamaz. İş kimliği, hat ve tur üçlüsü bir kez kullanılabilir. Yeni kayıt için
`baslat` sıfırla dönmeden alt ajanı başlatma. Aynı turu farklı çıktı adıyla yeniden çalıştırma.

Aynı iş klasöründe, kayıtlı her yazma hedefi bir hatta ayrılır. `--yazici` seçeneğini her dosya veya
klasör için tekrar et. Proje kökü için `.` kullan. Ayrı worktree'lerde bile projenin aynı göreli yollarını
yaz. Salt okuma hatlarında bu seçeneği atla. Hedefin kendisi, üstü veya altı başka bir hatta ayrılmışsa
`baslat` çıkış 2 döndürür. Beklemede de sahiplik sürer ve `bitir` ile sona erer. Bu denetim şefin bildirdiği
hedefleri koordine eder. İşletim sistemi izinleri ve worktree yalıtımı ayrıca korunur.

```bash
H="$HOME/.claude/skills/orkestra/scripts/hat-kayit.py"
I=20261215-0900-sahne
K=".orkestra/$I"
A="$K/kayit-A.json"
# İş klasörü, şef kaydı ve brif hazır olmalı.
python3 -I "$H" baslat --is "$I" --isAdi "Sahne" --sohbet "3B sahne" --lane A --kaynak codex \
  --model codex:gpt-6.3-astra --isTuru 3d --brif "$K/brif-A.md" --cikti "$A" \
  --yazici src/scene --gerekli image --kuyruk
# İlk model etkinliğinde
python3 -I "$H" devam --kayit "$A"
python3 -I "$H" adim --kayit "$A" --ad geometri --kanit "Ölçek testi geçti"
# Limit dolduğunda
python3 -I "$H" bekle --kayit "$A" --neden limit
python3 -I "$H" durum --kayit "$A"
# İlk yeni etkinlikte
python3 -I "$H" devam --kayit "$A"
# Araç eksikse
python3 -I "$H" engelle --kayit "$A" --eksik image --soru "Şef kontrol karesini iletebilir mi?"
# Şef eksik girdiyi sağladıktan ve çalışma yeniden başladıktan sonra
python3 -I "$H" devam --kayit "$A"
python3 -I "$H" bitir --kayit "$A" --rapor "$K/rapor-A.md" --exit 0 --verdict DONE \
  --kanit "Görsel kontrol geçti" --cikti "$K/kayit-A-bitir.json"
```

- Codex/agy hattını `orkestra.py calistir` ile koşarsan `devam`, `bekle`, `engelle` ve `bitir` çağrılarını o yapar; hattı
  `--kuyruk` ile kaydetmen yeter. Elle güncelleme Claude alt agent'ları ve ham lane betikleri içindir.
- `--kuyruk` verilmezse saat doğrudan başlar. `bekle --neden limit|kuyruk|onay` saati durdurur.
  `engelle` eksik araçları (`--eksik` tekrarlanabilir), soruyu ve isteğe bağlı kanıtı kaydeder.
  Şef hat durumunu bu komutlarla günceller. Betik süreçleri izleyerek karar vermez.
- `durum` birleştirilmiş JSON döndürür. `status` değerleri `queued`, `running`, `waiting`, `blocked`, `done`
  veya `failed` olur. `durationMs` etkin, `waitMs` beklenen, `wallMs` toplam süredir.
  Başlangıç dosyasında açık beklemeyi `waitStartedAt` gösterir. Bitiş ve durum çıktısındaki `waitMs`
  açık beklemeyi de içerir.
- `lastStep` son başarılı adım, `steps` tamamlanmış adımlar, `evidence` kısa kanıtlar, `required` gereken
  araçlar, `missing` eksikler, `question` şefe sorudur. Yalnızca doğrulanmış adımı kaydet. Aynı adım
  ikinci kez kaydedilemez. Kesintiden sonra `durum` ile `steps` listesini ve gerçek çıktıları kontrol et.
  Kaldığın yerden ilerle. Dış etkili işlemleri otomatik yineleme. `devam` bir kaydı günceller, model çağırmaz.
- `bitir` kalıcı kapanıştır. Sürdürülecek eksik araç işinde `engelle` kullan.
  Eski `bitir --verdict BLOCKED` çağrısı hattı başarısız olarak kapatır.

## Bireysel sohbetler (Hat 2. sekme)

Orkestra dışı sohbetlerin özeti yerelde `sohbet-ozet.py` ile üretilir; Token Counter ve yerel Hat dosyası doğrudan
okur. claude.ai eşitlemesi (`--senkron` + ArtifactData) 2026-11-05'te bırakıldı; zamanlanmış `hat-sohbet-senkron`
görevi kapatıldı. Betikteki `--senkron` modu duruyor ama kullanılmıyor.
