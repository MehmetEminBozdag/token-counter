# Orkestra — proje kural dosyası (`.claude/orkestra.md`) yoksa

(SKILL.md bölüm 1'den taşındı; yalnız dosya yoksa oku.)

- `.claude/orkestra.md` yoksa asıl göreve geçmeden önce oluştur:
  1 keşif lane'i (agy `gemini-4-hydrogen-medium` read-only ya da Codex luna low; projede gizli veri olabileceğinden
  emin değilsen Claude `sonnet` low) → klasör yapısı, giriş noktası, test/çalıştırma komutu, README/CLAUDE.md
  kuralları. Şablon: `~/.claude/skills/orkestra/orkestra-sablon.md`. "Dokunulmaz", "Hassas" ve
  "Kim okuyabilir" bölümlerini öneri olarak doldur (yerel yollar için `.claude/settings.json`
  `permissions.deny` `Read(./<yol>/**)` önerisi ve worktree'de symlink gereken git dışı test girdileri dahil) ve kullanıcıya sor; onay gelmeden dosyayı yazma ve
  dış lane açma. Kullanıcı görev mesajında izin verdiyse (ör. "şu dosyalar Codex/Google'a gönderilebilir")
  onu tabloya işle. Proje git ise dosyayı commit'leme. Görevde yeni kural öğrenirsen eklemeyi öner.
