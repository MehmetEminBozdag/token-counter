# CodeBurn fiyat uyumu

## Token Counter hesap defteri (v0.2, 2026-11-04)
Uygulamanın tüm toplamları `scripts/usage_ledger.py`'den gelir: CodeBurn v0.9.27 (MIT, kurulu npm paketinin kaynak
haritasından okunan `src/parser.ts`, `src/providers/claude.ts`, `src/providers/codex.ts`, `src/models.ts`,
`src/codex-fork-replay.ts`, `src/cli-date.ts`) kurallarının Python'da bağımsız uygulaması. Çalışırken CodeBurn'e
bağımlılık yoktur. `scripts/pricing-snapshot.json`, aynı sürümün `src/data/litellm-snapshot.json` +
`pricing-fallback.json` dosyalarından Claude/GPT/Gemini/o-serisi satırlarının kopyasıdır (LiteLLM verisi, MIT).
Aşağıdaki "codeburn-uyum-v1" notu eski sohbet-özet fiyatlamasına aittir (oturum ayrıntısı ve Hat sayfası).


Kaynak: [getagentseal/codeburn v0.9.19](https://github.com/getagentseal/codeburn/tree/af291ae6216af08c2cf8890e79d370f8297187e2), MIT, commit `af291ae6216af08c2cf8890e79d370f8297187e2`.

`src/models.ts` calculateCost ve `src/parser.ts` extractClaudeCacheCreation formülü Python içinde yeniden uygulanmıştır: cache 1h = 5m * 1.6, model fast çarpanı, kullanım kaydındaki arama sayısı. `src/data/litellm-snapshot.json` ve `pricing-fallback.json` içindeki yalnız açık Claude/OpenAI model kimlikleri `scripts/api-tarifeler.json` fallbackTarifeler alanına alınmıştır (USD/token). Resmî güncel tarife varsa önceliklidir; fallback yalnız tam ad eşleşmesiyle kullanılır. Null cache oranı ilgili kullanım varsa bilinmiyor bırakılır; CodeBurn heuristiğiyle fiyat uydurulmaz. Benzer ad, prefix ve kullanıcı alias eşleştirmesi yapılmaz.

Bu paket çalıştırılmaz, kurulmaz, kişisel veri okumaz; normal exporter internete bağlanmaz. Güncel API eşdeğeri geçmiş fatura ve Claude cost-state interpolasyonu ile aynı şey değildir. Hesap sürümü: codeburn-uyum-v1.

Resmî kaynak doğrulaması: 2026-11-03, [Claude](https://platform.claude.com/docs/en/about-claude/pricing), [OpenAI](https://developers.openai.com/api/docs/pricing).

Uzun bağlam farkı: CodeBurn fallback kaydı tek başına uzun bağlam kuralı değildir. `api-tarifeler.json` içindeki `uzunBaglamKurallari`, 2026-11-03 OpenAI Standard pricing data tablosundan tam model adlarıyla yazılır: >272K input, giriş/cache 2x ve çıktı 1.5x. GPT-4.1 gibi bu listede bulunmayan modelde çarpan uygulanmaz; arşiv aralığında da aynıdır. Tarife içeriğinin SHA-256 izi, aynı hesap sürümündeki eski özetlerin düzeltilmiş kurallarla yeniden fiyatlanmasını sağlar.
