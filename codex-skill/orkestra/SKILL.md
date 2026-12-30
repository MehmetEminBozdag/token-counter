---
name: orkestra
description: Büyük veya çok parçalı bir işi Codex şefliğinde daha ucuz Codex hatlarına (gpt-6.2-sol, gpt-6-luna), Claude Opus'a ve Antigravity'ye (Gemini 4) böler, denetler, birleştirir. Yalnız kullanıcı $orkestra, /orkestra ya da "orkestra ile yap" dediğinde kullan.
---

# Orkestra, Codex şefken

İlk mesajı bu oturum aldı: şef sensin. Kayıtta `--kaynak sef --model codex:<bu oturumun modeli>` kullan; iş boyunca değişmez.

Önce `~/.claude/skills/orkestra/SKILL.md` dosyasını oku: bölüm 2-6 ve 8-9 geçerli. İlk Codex hattından önce `codex.md`, ilk
agy hattından önce `agy.md`. Betikler `~/.claude/skills/orkestra/scripts/` altında, kopyalama. Aşağıdakiler oradaki Claude'a özgü
satırların yerine geçer.

## Farklar

- **Kadro:** Claude alt ajanı tipleri (`orkestra-isci`, `orkestra-inceleme`, `orkestra-kesif`) yok; Claude'a iş hat betiğiyle gider.
  Şef Astra ise kapsamı belli kod ve frontend `gpt-6.2-sol` (`--gorev kod` kendiliğinden Sol'e gider); tasarım kararı isteyen, orta/yüksek riskli kod Claude Opus (`--gorev kod-opus`,
  SKILL.md 8d); video ve ses agy `gemini-4-neon-high` (`--gorev video|ses --medya <dosya>`, 8c), görsel ve video karesi Astra (`--gorev gorsel`; şef Astra ise kendin bak), tarama ve mekanik iş `gpt-6-luna`, okuma agy `gemini-4-hydrogen-medium`, bağımsız inceleme agy `gemini-4-neon-high`
  (agy yoksa ayrı bir Sol `read-only` hattı). "Yalnız Claude" yollara dokunan işi yalnız Opus hattına ver, sen de okuma.
- **Brif dili modele göre:** Sol/Luna'ya tam spec + numaralı `YAPILACAKLAR` (atlarsan hat başlamaz); Opus'a gevşek: hedef, sınır, kabul
  ölçüsü, yöntemi ona bırak.
- **İşi yarıda bırakma (sen ve hatların):** plan satırındaki her hat kapanmadan ve her `YAPILACAKLAR` maddesi kanıtlanmadan "bitti" deme.
  Çıkış 8 = hat yarım bıraktı: bir kez `--devam`, yine yarımsa maddeyi böl ya da başka modele ver. Son raporda yapılmayanı açıkça yaz.
- **Astra şefse:** karar, 3B tasarım ve zor teşhis sende kalır; ikinci Astra açma. Uzun yazma, test ve tarama işini Sol/Luna'ya
  (ya da yazmayı Opus'a) devret. Her uzun turun kotayı Sol'ün iki katı hızla harcar, bu yüzden az oku ve kısa tut.
- **Şef Astra değilse (ör. Sol):** kod işi `--gorev kod` ile tek Astra hattına gider ya da Claude Opus'a (`--gorev kod-opus`) gider, ikisi eşit seçenek (SKILL.md bölüm 2); kota yetmiyorsa `kod-sol`.
- **Yerleşik `spawn_agent` yerine hat betiği kullan.** Yerleşik ajan senin modelini miras alır; Astra şefte her ajan Astra olur.
  Kullanıcı yerleşik ajan isterse `model` alanını açıkça `gpt-6.2-sol` ya da `gpt-6-luna` ver.
- **Limit:** `scripts/codex-limit.sh` ve `scripts/agy-limit.sh`. Şef ve Codex hatları aynı kotayı paylaşır: hat açmadan önce kendine
  birleştirme ve son rapor payı bırak. Kota yetmiyorsa çalışan adımı `hat-kayit.py adim` ile kaydet ve dur.
- **Kullanıcıya soru:** AskUserQuestion yerine kısa, seçenekli soru sor.
- **İzin:** hat betiği kum havuzunda ağ ya da yazma engeline takılırsa normal onay akışını kullan; izinleri genel olarak genişletme.

## Akış

```bash
O=~/.claude/skills/orkestra/scripts/orkestra.py; H=~/.claude/skills/orkestra/scripts/hat-kayit.py
I=YYYYMMDD-HHMM-kisa-ad; K=.orkestra/$I      # .orkestra/ git dışı kalır (.git/info/exclude)
python3 -I $H baslat --is $I --isAdi "<ad>" --sohbet "<başlık>" --lane Ş --kaynak sef --model codex:gpt-6.3-astra \
  --isTuru plan --plan "<plan satırı>" --cikti $K/kayit-SEF.json
python3 -I $O plan --sef codex --sef-model gpt-6.3-astra --gorev kod --yaz
python3 -I $H baslat --is $I --isAdi "<ad>" --sohbet "<başlık>" --lane A --kaynak codex --model codex:gpt-6.2-sol \
  --isTuru kod --brif $K/brif-A.md --yazici src/scene --kuyruk --cikti $K/kayit-A.json
python3 -I $O calistir --sef codex --sef-model gpt-6.3-astra --gorev kod --yaz --kayit $K/kayit-A.json \
  --brif $K/brif-A.md --rapor $K/rapor-A.md --dizin .
```

Çıkış 0 tamam, 4 eksik araç (`hat-kayit.py durum` ile `missing` ve `question`), 5/6 limit, 7 model/CLI uygun değil, 8 iş yarım (`remaining`), 124 süre doldu.
Bekleyen hat aynı komut + `--devam` ile sürer. Bitince şef kaydını `bitir` ile kapat.
