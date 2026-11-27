# Orkestra — Hat kaydı ve karne alanları

(SKILL.md bölüm 8'den taşındı; işin ilk kaydından önce bir kez oku.)

- **Lane kaydı:** Token Counter uygulamasının Orkestra bölümü (ve yerel Hat dosyası) lane'leri iş klasöründeki
  kayıt dosyalarından okur; claude.ai'ye yazım yok (eski Hat sayfası 2026-11-05'te kaldırıldı). Claude, Codex ve agy
  dahil HER lane için, inceleme lane'leri (R-A…) ve şef (lane Ş) dahil:
  **ZORUNLU YOL: `scripts/hat-kayit.py`** (baslat/bitir; zorunlu alanları denetler, `doc_id` = `<is>__<lane>__<tur>`).
  `--sohbet` = kendi oturum başlığın: `mcp__ccd_session_mgmt__get_session("self")`. `--cikti` HER ZAMAN iş klasörüne:
  başlangıç `.orkestra/<is>/kayit-<lane>.json` (düzeltme turu: `kayit-<lane>-t<tur>.json`; şef: `kayit-SEF.json`),
  bitiş aynı adın sonuna `-bitir.json`. Aşağıdaki alan listesi betiğin ürettiği biçimdir:
  1. **Lane başlarken** (`baslat`). Alanlar: `startedAt` (ISO), `durum: "calisiyor"`, `is` (`.orkestra/` altındaki klasör adı =
     işin kimliği), `isAdi` (kısa, insan okur: "CAES şeması incelemesi"), `sohbet` (şef oturumunun başlığı),
     `lane` (A, B, … ; reviewer için "R-B" gibi), `tur` (0 = ilk deneme, 1-2 = düzeltme turu), `kaynak`
     (claude | codex | agy), `model` (codex: "gpt-6-luna/medium"; agy: "agy:gemini-3.8-flash-high";
     claude: "claude:sonnet/medium"), `isTuru`, `prompt` (brifin ilk ~1500 karakteri), `label` ("<lane> · çalışıyor").
  2. **Lane bitince** (`bitir`): `durum: "bitti"`, `bitisAt` (ISO), `durationMs`,
     `exitCode`, `reply` (raporun son ~40 satırı), `label` ("<lane> · <VERDICT>").
  3. **İş başında ve sonunda şef kaydı:** `kaynak: "sef"`, `lane: "Ş"`, `isTuru: "plan"`, `prompt` = plan satırı;
     bitişte `reply` = son raporun özeti.
  Token, parola, `.env` içeriği yazma; görürsen "[gizlendi]" yap. Kayıt yazılamazsa işi durdurma, son raporda söyle.
- **Karne alanları (veri biriktirme; henüz yönlendirme kararı verdirmez):** Hat kaydını Claude alt agent
  lane'leri dahil HER lane için yaz ve şu alanları ekle; inceleme bitince `bitir --alan` ile doldur:
  `isTuru` (kesif | kod | hassas | inceleme | kritik | frontend | test | ikinci-goz),
  `ilkVerdict` (yazma lane'i: ilk incelemenin APPROVE/REVISE'ı; reviewer lane'i: kendi verdict'i),
  `blockers` (ilk incelemedeki sayı), `turlar` (düzeltme turu, 0-2), `test` (ilk | sonra | gecmedi | yok),
  `incelenen` (reviewer ise incelediği lane), `yanlisAlarm` (reviewer'ın şefçe geçersiz sayılan blocker sayısı),
  `kacan` (onaylandıktan sonra test/birleştirmede çıkan hata sayısı; yazan ve onaylayan lane'e yaz),
  `briefSorunu` (lane "brif eksik/çelişkili" dediyse true; şefin karnesi), `kullaniciDuzeltti` (kullanıcı planı
  ya da sonucu düzelttiyse true; şefin karnesi). Şef için ayrı kayıt: `kaynak: "sef"`, `isTuru: "plan"`.
- `exchanges` koleksiyonunda `ilkVerdict` alanı olan kayıt sayısı 30'u geçtiğinde son raporda kullanıcıya
  bir kez "karne analizi yapalım mı?" diye öner; kendiliğinden yönlendirme değiştirme.

## Bireysel sohbetler (Hat 2. sekme)

Orkestra dışı sohbetlerin özeti yerelde `sohbet-ozet.py` ile üretilir; Token Counter ve yerel Hat dosyası doğrudan
okur. claude.ai eşitlemesi (`--senkron` + ArtifactData) 2026-11-05'te bırakıldı; zamanlanmış `hat-sohbet-senkron`
görevi kapatıldı. Betikteki `--senkron` modu duruyor ama kullanılmıyor.
