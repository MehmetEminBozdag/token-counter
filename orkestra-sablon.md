# Orkestra — <proje adı>

## Proje
- Ne: <1-2 cümle>
- Ana giriş noktası: <ör. main.py, scripts/run_*.py>
- Klasörler: <klasör = ne işe yarar, satır başına bir tane>

## Komutlar
- Ortam: <ör. source .venv/bin/activate>
- Test: <ör. pytest -q tests/>  (test yoksa: "doğrulama = <komut> çıktısı <beklenen>")
- Hızlı kontrol: <ör. python -m py_compile ...>
- Uzun süren komutlar: <ör. tam çözüm ~20 dk; lane'de koşma>

## Dokunulmaz (hiçbir lane yazamaz)
- <yol>
- .env, lisans dosyaları

## Hassas (opus/high + kritik inceleme)
- <yol ya da konu>

## Kim okuyabilir
Claude şefken her şeyi görebilir; bu tablo dış ajanları sınırlar. Codex şefse "yalnız Claude" yolları ona da kapalıdır.
| Yol | Erişim |
|---|---|
| <yol> | dış ajanlara açık (Codex + Antigravity) |
| <yol> | yalnız Claude |
| <yol> | yerel (hiçbir ajan okumaz, şef dahil) |
Tabloda olmayan yol: yalnız Claude (emin olmadığında dışarı açma).

## Kurallar ve bilinen tuzaklar
- <ör. "Birim kW, MW değil">
- <ör. "git push yok; kullanıcı elle atar">
