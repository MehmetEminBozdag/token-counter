#!/bin/bash
# Orkestra Codex sıralı kuyruğu: kalan limit işlerin hepsine birlikte yetmediğinde Codex hatlarını sırayla koşar.
# Kullanım: codex-kuyruk.sh [--ayrik] <iş-listesi>
#   iş listesi: her satır  ad|model|effort|sandbox|brif|rapor[|dizin[|süre-sn[|boy]]]   (# ile başlayan satır yorum)
#   --ayrik : hemen döner, kuyruk arka planda sürer (Bash'in 10 dk sınırı). Her işi şef her zamanki gibi
#             `codex-bekle.sh <rapor>` ile bekler; kuyruk bitince <liste>.bitti yazılır.
# Her işten önce limit canlı okunur (codex-butce.py karar): yetmiyorsa iş başlatılmaz, 5s penceresinin
# sıfırlanmasına (+90 sn) kadar beklenir. Limit iş ortasında dolarsa (lane çıkış 5) kalan işler başlatılmaz,
# sıfırlanınca yarım iş CODEX_DEVAM=<logdaki session id> ile sürdürülür, sonra sıradakine geçilir.
# Astra (gpt-6.3-astra) işi limitte kesilirse kendiliğinden sürdürülmez: çıkış 5 ile biter, kararı şef verir.
# Hatlar CODEX_KALICI=1 koşar (sürdürülebilsin diye oturum kaydedilir). Her iş bitince <rapor>.bitti (cikis=<kod>).
# Çıkış: 0 = hepsi OK; 1 = argüman hatası; 11 = beklemeye rağmen limit yetmedi (kalanlar başlatılmadı);
#        diğer = ilk başarısız işin lane çıkış kodu (sonraki işler yine denenir).
# Test/özel: ORKESTRA_UYKU=0 beklemeleri atlar; ORKESTRA_KUYRUK_BEKLE=<n> en çok bekleme sayısı (varsayılan 8).
set -u
D="$(cd "$(dirname "$0")" && pwd)"
if [ "${1:-}" = --ayrik ]; then
  shift
  [ $# -eq 1 ] && [ -s "$1" ] || { echo "kullanım: $0 --ayrik <iş-listesi>" >&2; exit 1; }
  case "$1" in /*) L="$1";; *) L="$PWD/$1";; esac
  rm -f "$L.bitti"
  ( nohup bash "$0" "$L" > "$L.kuyruk.txt" 2>&1 < /dev/null & )
  echo "AYRIK: kuyruk başladı; günlük $L.kuyruk.txt · her iş için: $D/codex-bekle.sh <rapor>"
  exit 0
fi
[ $# -eq 1 ] && [ -s "$1" ] || { echo "kullanım: $0 [--ayrik] <iş-listesi>" >&2; exit 1; }
case "$1" in /*) L="$1";; *) L="$PWD/$1";; esac
BUTCE="$D/codex-butce.py"; LANE="$D/codex-lane.sh"; EN_COK=${ORKESTRA_KUYRUK_BEKLE:-8}
mutlak() { case "$1" in /*) printf '%s' "$1";; *) printf '%s/%s' "$PWD" "$1";; esac; }
log() { echo "[kuyruk $(date +%H:%M:%S)] $*"; }
uyu() { [ "${ORKESTRA_UYKU:-1}" = 0 ] || sleep "$1"; }

# Listeyi doğrula ve eski .bitti'leri temizle (şefin bekleyicisi önceki koşunun sonucunu görmesin).
ISLER=()
while IFS= read -r satir || [ -n "$satir" ]; do
  case "$satir" in ''|\#*) continue;; esac
  IFS='|' read -r ad model effort sandbox brif rapor dizin sure boy <<< "$satir"
  if [ -z "$ad" ] || [ -z "$model" ] || [ -z "$effort" ] || [ -z "$sandbox" ] || [ -z "$brif" ] || [ -z "$rapor" ]; then
    echo "eksik alan: $satir" >&2; exit 1
  fi
  case "${boy:-orta}" in kucuk|orta|buyuk) ;; *) echo "boy kucuk|orta|buyuk olmalı: $satir" >&2; exit 1;; esac
  [ -s "$(mutlak "$brif")" ] || { echo "brif yok/boş: $brif" >&2; exit 1; }
  r=$(mutlak "$rapor"); rm -f "${r%.*}.bitti"
  ISLER+=("$satir")
done < "$L"
[ ${#ISLER[@]} -gt 0 ] || { echo "listede iş yok: $L" >&2; exit 1; }

SONUC=0; i=0
for satir in "${ISLER[@]}"; do
  i=$((i + 1))
  IFS='|' read -r ad model effort sandbox brif rapor dizin sure boy <<< "$satir"
  brif=$(mutlak "$brif"); rapor=$(mutlak "$rapor"); dizin=$(mutlak "${dizin:-$PWD}"); boy=${boy:-orta}
  [ -n "$sure" ] || { sure=1800; [ "$model" = gpt-6.3-astra ] && sure=900; }
  BITTI="${rapor%.*}.bitti"; DEVAM=""; bekleme=0; rc=1
  while :; do
    LIM=$(python3 -I "$BUTCE" limit --json 2>/dev/null); [ -n "$LIM" ] || LIM='{}'
    KARAR=$(python3 -I "$BUTCE" karar --ad "$ad" --limit "$LIM" "$model:$effort:$boy"); krc=$?
    if [ $krc -eq 11 ]; then
      if [ "$bekleme" -ge "$EN_COK" ]; then
        log "$ad: limit $EN_COK beklemeden sonra da yetmiyor; kalan işler başlatılmadı: $KARAR"
        echo "cikis=11" > "$BITTI"
        for kalan in "${ISLER[@]:$i}"; do
          IFS='|' read -r _ _ _ _ _ kr _ <<< "$kalan"; kr=$(mutlak "$kr"); echo "cikis=11" > "${kr%.*}.bitti"
        done
        echo "cikis=11" > "$L.bitti"; exit 11
      fi
      bekleme=$((bekleme + 1)); s=$(python3 -I "$BUTCE" bekle-sn --limit "$LIM")
      log "$ad: $KARAR · $((s / 60 + 2)) dk bekleniyor"
      uyu $((s + 90)); continue
    fi
    log "$ad: başlıyor ($model/$effort${DEVAM:+, sürdürme $DEVAM}) · $KARAR"
    if [ -n "$DEVAM" ]; then
      DB="${rapor%.*}.devam-brif.md"
      printf '%s\n' "Önceki tur Codex kullanım limitinde kesildi; limit yenilendi. Kaldığın yerden devam et:" \
        "yapılmışı baştan yazma, çalışma dizinindeki değişiklikleri (git status/diff) kontrol et." \
        "Özgün brifteki rapor biçimine uy ve son satıra VERDICT yaz." > "$DB"
      CODEX_DEVAM="$DEVAM" CODEX_KALICI=1 CODEX_BOY="$boy" CODEX_ONKONTROL=0 ORKESTRA_BITTI=0 \
        bash "$LANE" "$model" "$effort" "$sandbox" "$DB" "$rapor" "$dizin" "$sure"; rc=$?
    else
      CODEX_KALICI=1 CODEX_BOY="$boy" CODEX_ONKONTROL=0 ORKESTRA_BITTI=0 \
        bash "$LANE" "$model" "$effort" "$sandbox" "$brif" "$rapor" "$dizin" "$sure"; rc=$?
    fi
    if [ $rc -eq 5 ]; then
      sid=$(grep -a -o -E 'session id: [0-9a-fA-F-]{36}' "${rapor%.*}.log" 2>/dev/null | head -1 | awk '{print $3}')
      [ -n "$sid" ] && DEVAM=$sid
      if [ "$model" = gpt-6.3-astra ]; then log "$ad: limit doldu; Astra kendiliğinden sürdürülmez${DEVAM:+ (oturum $DEVAM)}"; break; fi
      if [ "$bekleme" -ge "$EN_COK" ]; then log "$ad: limit doldu, bekleme hakkı bitti"; break; fi
      bekleme=$((bekleme + 1))
      s=$(python3 -I "$BUTCE" bekle-sn)
      log "$ad: limit iş ortasında doldu${DEVAM:+ (oturum $DEVAM)}; sıfırlanmaya $((s / 60 + 2)) dk, sonra sürdürülecek"
      uyu $((s + 90)); continue
    fi
    break
  done
  echo "cikis=$rc" > "$BITTI"
  log "$ad: bitti (çıkış $rc)"
  [ $rc -eq 0 ] || [ $SONUC -ne 0 ] || SONUC=$rc
done
echo "cikis=$SONUC" > "$L.bitti"
exit $SONUC
