#!/bin/bash
# Orkestra Codex lane'i: tek bir codex exec çağrısını güvenli kalıpla koşar.
# Kullanım: codex-lane.sh [--ayrik] <model> <effort> <sandbox> <brif-dosyası> <rapor-dosyası> [çalışma-dizini] [süre-sn] [görsel…]
#   --ayrik : şefin aracından bağımsız çalışır (Bash'in 10 dk sınırını aşan lane); hemen döner, bitince
#             <rapor>.bitti yazar. Beklemek için: codex-bekle.sh <rapor> (run_in_background ile tek satır).
#   model   : gpt-6.2-sol | gpt-6-luna | gpt-6.3-astra | ...   (kurulu CLI'ın model listesinde olmalı; sessiz değişim yok)
#   effort  : low | medium | high | xhigh   (Astra yalnız medium | high)
#   süre-sn : varsayılan 1800; Astra'da varsayılan 900, en çok 1800 (kotayı hızlı tüketir, kendiliğinden tekrarlanmaz)
#   görsel  : en çok 12 png/jpg; istemle birlikte modele gider (medya.py kareleri)
#   sandbox : read-only | workspace-write   (danger-full-access kabul edilmez)
#             read-only: proje yazılamaz, ama Codex boş bir geçici klasörde workspace-write çalışır (heredoc/TMPDIR
#             gerekir); projeyi mutlak yollarla okur, istemin başına bu not eklenir.
# Ortam değişkenleri (isteğe bağlı):
#   CODEX_KALICI=1      oturum kaydedilir (Codex uygulamasının sohbet listesinde görünür) → sonra devam edilebilir
#   CODEX_DEVAM=<id>    önceki oturumu bağlamıyla sürdürür (codex exec resume); brif yeni mesaj olarak gider
#   CODEX_BOY=kucuk|orta|buyuk   ön kontrol tahmini için iş boyu (varsayılan orta)
#   CODEX_ONKONTROL=0   limit ön kontrolünü atla (yalnız kullanıcı "yine de başlat" dediyse)
#   ORKESTRA_BITTI=0    .bitti yazma (codex-kuyruk.sh kendisi yazar)
#   ORKESTRA_CODEX_BIN=<yol>     kullanılacak Codex CLI (varsayılan: orkestra.py codex-yolu)
#   ORKESTRA_ARACLAR=a,b         koşu kuyruğunda izinli araçlar (boş = hiçbiri, tanımsız = hepsi)
#   ORKESTRA_ONCEKI_RAPOR=<yol>  devam turunun raporu farklıysa ilk turun raporu (CLI/model eşliği oradan denetlenir)
# Yetenek denetimi: başlamadan CLI sürümü, model, efor ve görsel desteği doğrulanır ve <rapor>.cli.json'a yazılır.
# Devam aynı CLI, sürüm, model, dizin ve araç profiliyle yapılır; uymuyorsa çıkış 7 (model çağrılmaz).
# Ön kontrol: başlamadan limit canlı okunur (codex-butce.py); kalan 5s/haftalık bu tek hatta yetmiyorsa
# başlatılmaz (çıkış 6). Her hattın "tokens used" + önce/sonra limiti geçmişe yazılır, tahmin oradan öğrenir.
# workspace-write lane'inde LTspice/kicad-cli koşu kuyruğu açılır (kosu.py; codex.md "Koşu kuyruğu").
# Brif/rapor/dizin göreli verilebilir (çağrıldığı dizine göre mutlaklaştırılır). Lane'de MCP ve eklenti kapalı.
# Çıkış: 0 = rapor dosyası dolu; 1 = argüman hatası; 2 = codex hata; 3 = boş rapor / boş istem; 5 = Codex limiti doldu;
#        6 = başlatılmadı: kalan limit bu hatta yetmiyor; 7 = başlatılmadı: CLI/model/efor/görsel uygun değil; 124 = süre aşımı; 130 = iptal
# Başarıda son satır: "OK: <rapor> (oturum: <id>)" — kalıcı/devam modunda id, düzeltme turu için saklanır.
set -u
if [ "${1:-}" = --ayrik ]; then
  shift
  [ $# -ge 5 ] || { echo "kullanım: $0 --ayrik model effort sandbox brif rapor [dizin] [sure]" >&2; exit 1; }
  case "$5" in /*) R="$5";; *) R="$PWD/$5";; esac
  rm -f "${R%.*}.bitti"
  # çift çatal + nohup: şefin aracı (ve onun süre sınırı) kapansa da lane sürer
  ( nohup bash "$0" "$@" > "${R%.*}.ayrik.txt" 2>&1 < /dev/null & ) 
  echo "AYRIK: lane başladı; bitince ${R%.*}.bitti · bekle: $(dirname "$0")/codex-bekle.sh $R"
  exit 0
fi
[ $# -ge 5 ] || { echo "kullanım: $0 model effort sandbox brif rapor [dizin] [sure]" >&2; exit 1; }
# Yollar çağrıldığı dizine göre mutlaklaştırılır: devam dalı lane dizinine cd eder, göreli yol orada boşa düşerdi.
mutlak() { case "$1" in /*) printf '%s' "$1";; *) printf '%s/%s' "$PWD" "$1";; esac; }
MODEL=$1; EFFORT=$2; SANDBOX=$3; BRIEF=$(mutlak "$4"); OUT=$(mutlak "$5"); DIR=$(mutlak "${6:-$PWD}")
ASTRA=gpt-6.3-astra; SURE=1800; [ "$MODEL" = "$ASTRA" ] && SURE=900
LIMIT=${7:-$SURE}
case "$LIMIT" in ''|*[!0-9]*|0) echo "süre pozitif saniye olmalı: $LIMIT" >&2; exit 1;; esac
[ "$MODEL" = "$ASTRA" ] && [ "$LIMIT" -gt 1800 ] && { echo "Astra hattı en çok 1800 sn sürebilir; işi böl" >&2; exit 1; }
RESIM=(); RESIM_DENET=()
if [ $# -gt 7 ]; then
  for g in "${@:8}"; do g=$(mutlak "$g"); RESIM+=(--image "$g"); RESIM_DENET+=(--resim "$g"); done
fi
case "$SANDBOX" in read-only|workspace-write) ;; *) echo "sandbox reddedildi: $SANDBOX" >&2; exit 1;; esac
[ -s "$BRIEF" ] || { echo "brif yok/boş: $BRIEF" >&2; exit 1; }
[ -d "$DIR" ] || { echo "dizin yok: $DIR" >&2; exit 1; }
ISTEM=$(cat "$BRIEF")
[ -n "$(printf '%s' "$ISTEM" | tr -d '[:space:]')" ] || { echo "brif yalnız boşluk: $BRIEF" >&2; exit 1; }
DEVAM=${CODEX_DEVAM:-}; KALICI=${CODEX_KALICI:-}
if [ -n "$DEVAM" ]; then
  case "$DEVAM" in *[!0-9a-fA-F-]*|"") echo "geçersiz oturum id: $DEVAM" >&2; exit 1;; esac
fi
LOG="${OUT%.*}.log"
mkdir -p "$(dirname "$OUT")"
BITTI="${OUT%.*}.bitti"; rm -f "$BITTI"
# ayrık ya da değil: bitişi (ve çıkış kodunu) haber verir; kuyrukta kuyruk yazar
bitti_yaz() { [ "${ORKESTRA_BITTI:-1}" = 0 ] || echo "cikis=$1" > "$BITTI"; }
trap 'bitti_yaz $?' EXIT
D="$(cd "$(dirname "$0")" && pwd)"
CODEX=${ORKESTRA_CODEX_BIN:-$(python3 -I "$D/orkestra.py" codex-yolu)} || exit 7
export ORKESTRA_CODEX_BIN="$CODEX"
DENET=$(python3 -I "$D/orkestra.py" kontrol "$CODEX" "$MODEL" "$SANDBOX" "$OUT" "$DIR" --efor "$EFFORT" \
  ${DEVAM:+--devam} ${RESIM_DENET[@]+"${RESIM_DENET[@]}"} 2>&1) || { echo "BAŞLATILMADI, gereksinim karşılanmıyor: $DENET"; exit 7; }
BUTCE="$D/codex-butce.py"; BOY=${CODEX_BOY:-orta}
case "$BOY" in kucuk|orta|buyuk) ;; *) echo "CODEX_BOY kucuk|orta|buyuk olmalı: $BOY" >&2; exit 1;; esac
ONCE=$(python3 -I "$BUTCE" limit --json 2>/dev/null); [ -n "$ONCE" ] || ONCE='{}'; T0=$(date +%s)000
if [ "${CODEX_ONKONTROL:-1}" != 0 ]; then
  KARAR=$(python3 -I "$BUTCE" karar --limit "$ONCE" "$MODEL:$EFFORT:$BOY" 2>&1); KRC=$?
  if [ $KRC -eq 11 ]; then echo "CODEX LİMİTİ YETMİYOR, başlatılmadı: $KARAR"; exit 6; fi
  [ $KRC -eq 0 ] || [ $KRC -eq 10 ] || echo "ön kontrol yapılamadı ($KRC): $KARAR" >&2
fi
: > "$OUT"
# Salt okuma: Codex'in read-only kipi heredoc/TMPDIR'e bile yazamıyor. Proje klasörü yazılamaz kalsın diye
# workspace-write boş bir geçici klasörde (yalnız orası, /tmp ve TMPDIR yazılabilir) çalıştırılır.
CALIS="$DIR"; KIP="$SANDBOX"; LANE_TMP="${TMPDIR:-/tmp}"
if [ "$SANDBOX" = read-only ]; then
  CALIS=$(mktemp -d "${TMPDIR:-/tmp}/orkestra-ro.XXXXXX"); KIP=workspace-write; LANE_TMP="$CALIS"
  ISTEM="SALT OKUMA LANE'İ: proje dizini $DIR — dosyaları mutlak yolla oku, projede hiçbir dosyayı değiştirme.
Geçici dosya ve betikler için yalnız çalışma klasörün ($CALIS) kullanılabilir.

$ISTEM"
  trap 'r=$?; bitti_yaz $r; rm -rf "$CALIS"' EXIT
fi
# Koşu kuyruğu: kum havuzunda çalışamayan araçlar (LTspice/Wine, kicad-cli) için lane dizininde .orkestra-kosu/.
# Codex iş dosyası bırakır, kosu.py kum havuzu dışında sırayla koşturur (yalnız workspace-write lane'lerinde yazılabilir).
if [ "$SANDBOX" = workspace-write ]; then
  mkdir -p "$DIR/.orkestra-kosu"
  GD=$(git -C "$DIR" rev-parse --git-common-dir 2>/dev/null) && [ -n "$GD" ] && {
    case "$GD" in /*) ;; *) GD="$DIR/$GD";; esac
    grep -qx '.orkestra-kosu/' "$GD/info/exclude" 2>/dev/null || echo '.orkestra-kosu/' >> "$GD/info/exclude"; }
fi

# < /dev/null: stdin açık kalırsa codex exec asılı kalır.
# Lane'de dış araç ve bildirim yok: config.toml hiç yüklenmez (MCP sunucuları, notify, profil), eklentiler ve
# uygulama bağlayıcıları ayrıca kapalı. agents.enabled=false: hat kendi alt ajanını açamaz (açılan ajan hattın modelini
# miras alır; Astra'da kotayı katlar, 2026-12-14). Giriş bilgisi CODEX_HOME'dan okunmaya devam eder.
ORTAK=(--skip-git-repo-check -m "$MODEL" -c "model_reasoning_effort=\"$EFFORT\""
       -c 'approval_policy="never"' --ignore-user-config --disable plugins --disable apps
       -c agents.enabled=false -o "$OUT"
       ${RESIM[@]+"${RESIM[@]}"})
if [ -n "$DEVAM" ]; then
  # resume'da -s/-C yok: sandbox -c ile, klasör cd ile verilir. Oturum zaten kayıtlı (kalıcı).
  ( cd "$CALIS" && TMPDIR="$LANE_TMP" exec "$CODEX" exec resume "${ORTAK[@]}" -c "sandbox_mode=\"$KIP\"" -- "$DEVAM" "$ISTEM" ) \
    < /dev/null > "$LOG" 2>&1 &
elif [ -n "$KALICI" ]; then
  TMPDIR="$LANE_TMP" "$CODEX" exec "${ORTAK[@]}" -s "$KIP" -C "$CALIS" -- "$ISTEM" < /dev/null > "$LOG" 2>&1 &
else
  # --ephemeral: oturum diske yazılmaz, Codex uygulamasının sohbet listesinde görünmez.
  TMPDIR="$LANE_TMP" "$CODEX" exec --ephemeral "${ORTAK[@]}" -s "$KIP" -C "$CALIS" -- "$ISTEM" < /dev/null > "$LOG" 2>&1 &
fi
PID=$!
KOSU=""
if [ "$SANDBOX" = workspace-write ]; then
  python3 -I "$D/kosu.py" serve "$DIR" "$PID" >> "${OUT%.*}.kosu.log" 2>&1 &
  KOSU=$!
fi

# macOS'ta `timeout` yok: kendi bekçimiz.
TOFLAG="${OUT%.*}.timeout"; rm -f "$TOFLAG"
( sleep "$LIMIT"; kill -TERM "$PID" 2>/dev/null && touch "$TOFLAG" && echo "[codex-lane] ${LIMIT}s süre aşımı" >> "$LOG" ) 2>/dev/null &
WATCH=$!
# Şef hattı durdurursa Codex arkada kota harcamaya devam etmesin.
trap 'kill -TERM "$PID" 2>/dev/null; pkill -P "$WATCH" 2>/dev/null; kill "$WATCH" 2>/dev/null; echo "İPTAL: $LOG"; exit 130' INT TERM HUP
# Limit dolunca codex exec hata yazıp asılı kalabiliyor: log'u izle, görünce hemen durdur.
LIMFLAG="${OUT%.*}.limit"; rm -f "$LIMFLAG"
# Yalnız Codex'in kendi hata satırı ("ERROR: You've hit your usage limit…"): brif, okunan dosya ya da model metninde
# geçen aynı söz sağlam hattı durdurmasın.
LIMSATIR='^(\[[^]]*\] *)?ERROR:.*(hit your usage limit|usage limit reached)'
while kill -0 "$PID" 2>/dev/null; do
  if grep -a -q -i -E "$LIMSATIR" "$LOG" 2>/dev/null; then
    kill -TERM "$PID" 2>/dev/null; touch "$LIMFLAG"; break
  fi
  sleep 3
done
wait "$PID" 2>/dev/null; RC=$?
[ -n "$KOSU" ] && wait "$KOSU" 2>/dev/null   # kuyruk Codex bitince son işi tamamlayıp kapanır
pkill -P "$WATCH" 2>/dev/null; kill "$WATCH" 2>/dev/null; wait "$WATCH" 2>/dev/null   # içindeki sleep de dursun
# Hata verip hızlı kapandıysa da limit mesajını yakala (geniş kalıp yalnız başarısız çıkışta: brif metni yanlış alarm vermesin).
grep -a -q -i -E "$LIMSATIR" "$LOG" 2>/dev/null && touch "$LIMFLAG"
if [ $RC -ne 0 ] || [ ! -s "$OUT" ]; then
  tail -n 20 "$LOG" 2>/dev/null | grep -a -q -i -E 'hit your usage limit|usage.?limit.?(reached|exceeded)|try again at' && touch "$LIMFLAG"
fi

SID=$(grep -a -o -E 'session id: [0-9a-fA-F-]{36}' "$LOG" | head -1 | awk '{print $3}')
# Geçmiş: tahminler bitmiş hatların tokenından ve limit farkından öğrenilir (kayıt başarısızsa lane sürer).
python3 -I "$BUTCE" kaydet --log "$LOG" --model "$MODEL" --effort "$EFFORT" --boy "$BOY" \
  --ad "$(basename "${OUT%.*}")" --baslangic "$T0" --oturum "${SID:-$DEVAM}" --once "$ONCE" \
  --sonra "$(python3 -I "$BUTCE" limit --json 2>/dev/null)" >/dev/null 2>&1 || true
[ -n "$SID" ] && [ -z "$DEVAM$KALICI" ] && SID="(ephemeral)"
if [ -e "$LIMFLAG" ]; then rm -f "$LIMFLAG"; echo "CODEX LİMİTİ DOLDU: $(grep -a -o -i -E 'try again at [^.]*' "$LOG" | head -1)"; exit 5; fi
if [ -e "$TOFLAG" ]; then rm -f "$TOFLAG"; echo "SÜRE AŞIMI: $LOG"; exit 124; fi
if [ $RC -ne 0 ]; then echo "CODEX HATA ($RC): son satırlar:"; tail -5 "$LOG"; exit 2; fi
if grep -a -q -E "Handling empty user input|Failed to write last message" "$LOG" 2>/dev/null; then
  echo "BOŞ İSTEM / RAPOR YAZILAMADI: $LOG"; exit 3
fi
if [ ! -s "$OUT" ]; then echo "BOŞ RAPOR: $LOG"; exit 3; fi
echo "OK: $OUT (oturum: ${SID:-?})"
"$(dirname "$0")/rapor-ozet.sh" "$OUT"
