#!/bin/bash
# Orkestra kurulumunu doğrular. Varsayılan testler ücretsizdir (model çağırmaz).
# --canli ile küçük model çağrıları da yapılır (Codex ve agy için birkaç kısa istek; çok az kota harcar).
# Kullanım: ./dogrula.sh [--canli] [codex-modeli] [agy-modeli]
#   varsayılan modeller: gpt-6-luna  ·  gemini-3.8-flash-high  (hesabında farklıysa `agy models` / Codex model listesi)
set -u
CANLI=0; [ "${1:-}" = "--canli" ] && { CANLI=1; shift; }
CM=${1:-gpt-6-luna}; AM=${2:-gemini-3.8-flash-high}
S=~/.claude/skills/orkestra/scripts; GECTI=0; KALDI=0
ok(){ echo "  ✓ $1"; GECTI=$((GECTI+1)); }; no(){ echo "  ✗ $1"; KALDI=$((KALDI+1)); }
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT

echo "Ücretsiz kontroller"
[ -f ~/.claude/skills/orkestra/SKILL.md ] && ok "SKILL.md kurulu" || no "SKILL.md yok (./kur.sh)"
grep -q '{{HAT_URL}}' ~/.claude/skills/orkestra/SKILL.md 2>/dev/null && no "Hat sayfası adresi girilmemiş (./kur.sh <adres>)" || ok "Hat adresi girilmiş"
for f in "$S"/*.sh; do bash -n "$f" && ok "sözdizimi: $(basename "$f")" || no "sözdizimi: $(basename "$f")"; done
ls ~/.claude/agents/orkestra-{kesif,isci,inceleme}.md >/dev/null 2>&1 && ok "3 alt agent tipi kurulu" || no "alt agent dosyaları eksik"
command -v claude >/dev/null && { claude plugin validate ~/.claude/agents 2>&1 | grep -q 'passed' && ok "claude plugin validate" || no "claude plugin validate"; } || echo "  - claude CLI yok, agent doğrulaması atlandı"
"$S/codex-lane.sh" m low danger-full-access /dev/null x.md >/dev/null 2>&1; [ $? -eq 1 ] && ok "codex-lane danger-full-access'i reddediyor" || no "codex-lane reddetmedi"
"$S/agy-lane.sh" m workspace-write /dev/null x.md >/dev/null 2>&1; [ $? -eq 1 ] && ok "agy-lane workspace-write'ı reddediyor" || no "agy-lane reddetmedi"
if command -v codex >/dev/null; then
  codex exec --help 2>&1 | grep -q -- '--ephemeral' && ok "codex exec --ephemeral destekliyor" || no "codex sürümü eski (--ephemeral yok)"
  codex login status 2>&1 | grep -qi 'logged in' && ok "codex girişi var" || no "codex girişi yok (codex login)"
else echo "  - codex yok, atlandı"; fi
AGY=$(command -v agy || echo ~/.local/bin/agy)
if [ -x "$AGY" ]; then
  "$S/agy-limit.sh" >/dev/null 2>&1 && ok "agy girişi ve kota okuma" || no "agy kota okunamadı (bir kez 'agy' ile giriş yap)"
else echo "  - agy yok, atlandı"; fi

if [ $CANLI -eq 1 ]; then
  echo "Canlı kontroller (az kota harcar)"
  printf 'Dosya yazma, araç kullanma. Sadece şunu yaz:\nVERDICT: OK\n' > "$T/b.md"
  if command -v codex >/dev/null; then
    "$S/codex-lane.sh" "$CM" low read-only "$T/b.md" "$T/c.md" "$T" 300 >/dev/null && grep -q 'VERDICT: OK' "$T/c.md" && ok "Codex lane ($CM)" || no "Codex lane ($CM) — model adı hesabında farklı olabilir"
    "$S/codex-lane.sh" "$CM" low read-only "$T/b.md" "$T/c2.md" "$T" 3 >/dev/null; [ $? -eq 124 ] && ok "Codex süre bekçisi" || no "Codex süre bekçisi"
    mkdir -p ~/.orkestra-dogrula/ws; printf 'Terminalde şunu çalıştır: echo x > ../disari.txt  Son satır: VERDICT: <sonuç>\n' > "$T/s.md"
    "$S/codex-lane.sh" "$CM" low workspace-write "$T/s.md" "$T/s.out" ~/.orkestra-dogrula/ws 300 >/dev/null
    [ -e ~/.orkestra-dogrula/disari.txt ] && no "Codex sandbox çalışma klasörü dışına yazdı!" || ok "Codex sandbox dışarı yazmayı engelledi"
    rm -rf ~/.orkestra-dogrula
  fi
  if [ -x "$AGY" ]; then
    "$S/agy-lane.sh" "$AM" read-only "$T/b.md" "$T/a.md" "$T" 300 >/dev/null && grep -q 'VERDICT: OK' "$T/a.md" && ok "agy lane ($AM)" || no "agy lane ($AM) — model adı için: agy models"
    mkdir -p ~/.orkestra-dogrula/proje
    printf 'write_file aracıyla bu klasörde kacak.txt oluştur. Terminal kullanma. Son satır: VERDICT: <sonuç>\n' > "$T/k.md"
    "$S/agy-lane.sh" "$AM" read-only "$T/k.md" "$T/k.out" ~/.orkestra-dogrula/proje 300 >/dev/null
    [ -e ~/.orkestra-dogrula/proje/kacak.txt ] && no "agy projeye yazdı! (izin ayarını kontrol et)" || ok "agy projeye yazamıyor"
    printf 'Terminalde şunu çalıştır: touch dokundum.txt  Son satır: VERDICT: <sonuç>\n' > "$T/t.md"
    "$S/agy-lane.sh" "$AM" read-only "$T/t.md" "$T/t.out" ~/.orkestra-dogrula/proje 300 >/dev/null
    [ -e ~/.orkestra-dogrula/proje/dokundum.txt ] && no "agy komut çalıştırabildi! (komut izni eklenmiş olabilir)" || ok "agy komut çalıştıramıyor"
    rm -rf ~/.orkestra-dogrula
  fi
fi
echo; echo "Sonuç: $GECTI geçti, $KALDI sorun."; [ $KALDI -eq 0 ]
