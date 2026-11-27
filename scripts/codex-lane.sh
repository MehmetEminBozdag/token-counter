#!/bin/bash
# Orkestra Codex lane'i: tek bir codex exec çağrısını güvenli kalıpla koşar.
# Kullanım: codex-lane.sh [--ayrik] <model> <effort> <sandbox> <brif-dosyası> <rapor-dosyası> [çalışma-dizini] [süre-sn]
#   --ayrik : şefin aracından bağımsız çalışır (Bash'in 10 dk sınırını aşan lane); hemen döner, bitince
#             <rapor>.bitti yazar. Beklemek için: codex-bekle.sh <rapor> (run_in_background ile tek satır).
#   model   : gpt-6.1-sol | gpt-6-luna | ...
#   effort  : low | medium | high | xhigh
#   sandbox : read-only | workspace-write   (danger-full-access kabul edilmez)
#             read-only: proje yazılamaz, ama Codex boş bir geçici klasörde workspace-write çalışır (heredoc/TMPDIR
#             gerekir); projeyi mutlak yollarla okur, istemin başına bu not eklenir.
# Ortam değişkenleri (isteğe bağlı):
#   CODEX_KALICI=1      oturum kaydedilir (Codex uygulamasının sohbet listesinde görünür) → sonra devam edilebilir
#   CODEX_DEVAM=<id>    önceki oturumu bağlamıyla sürdürür (codex exec resume); brif yeni mesaj olarak gider
# workspace-write lane'inde LTspice/kicad-cli koşu kuyruğu açılır (kosu.py; codex.md "Koşu kuyruğu").
# Brif/rapor/dizin göreli verilebilir (çağrıldığı dizine göre mutlaklaştırılır). Lane'de MCP ve eklenti kapalı.
# Çıkış: 0 = rapor dosyası dolu; 1 = argüman hatası; 2 = codex hata; 3 = boş rapor / boş istem; 5 = Codex limiti doldu; 124 = süre aşımı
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
MODEL=$1; EFFORT=$2; SANDBOX=$3; BRIEF=$(mutlak "$4"); OUT=$(mutlak "$5"); DIR=$(mutlak "${6:-$PWD}"); LIMIT=${7:-1800}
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
: > "$OUT"
BITTI="${OUT%.*}.bitti"; rm -f "$BITTI"
trap 'echo "cikis=$?" > "$BITTI"' EXIT   # ayrık ya da değil: bitişi (ve çıkış kodunu) haber verir
# Salt okuma: Codex'in read-only kipi heredoc/TMPDIR'e bile yazamıyor. Proje klasörü yazılamaz kalsın diye
# workspace-write boş bir geçici klasörde (yalnız orası, /tmp ve TMPDIR yazılabilir) çalıştırılır.
CALIS="$DIR"; KIP="$SANDBOX"; LANE_TMP="${TMPDIR:-/tmp}"
if [ "$SANDBOX" = read-only ]; then
  CALIS=$(mktemp -d "${TMPDIR:-/tmp}/orkestra-ro.XXXXXX"); KIP=workspace-write; LANE_TMP="$CALIS"
  ISTEM="SALT OKUMA LANE'İ: proje dizini $DIR — dosyaları mutlak yolla oku, projede hiçbir dosyayı değiştirme.
Geçici dosya ve betikler için yalnız çalışma klasörün ($CALIS) kullanılabilir.

$ISTEM"
  trap 'echo "cikis=$?" > "$BITTI"; rm -rf "$CALIS"' EXIT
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
# Lane'de dış araç ve bildirim yok. `-c mcp_servers={}` hiçbir sunucuyu kapatmıyordu (Codex tabloları birleştirir):
# config.toml'daki her sunucu tek tek enabled=false; eklentilerin getirdikleri (cua_repl vb.) --disable plugins ile.
MCP_KAPAT=()
for n in $(python3 -I -c '
import re, sys, tomllib
try:
    m = tomllib.load(open(sys.argv[1], "rb")).get("mcp_servers", {})
except (OSError, ValueError):
    m = {}
print(" ".join(k for k, v in m.items() if isinstance(v, dict) and ("command" in v or "url" in v)
               and re.fullmatch(r"[A-Za-z0-9_-]+", k)))' "${CODEX_HOME:-$HOME/.codex}/config.toml" 2>/dev/null); do
  MCP_KAPAT+=(-c "mcp_servers.$n.enabled=false")
done
ORTAK=(--skip-git-repo-check -m "$MODEL" -c "model_reasoning_effort=\"$EFFORT\""
       -c 'approval_policy="never"' ${MCP_KAPAT[@]+"${MCP_KAPAT[@]}"} --disable plugins -c 'notify=[]' -o "$OUT")
if [ -n "$DEVAM" ]; then
  # resume'da -s/-C yok: sandbox -c ile, klasör cd ile verilir. Oturum zaten kayıtlı (kalıcı).
  ( cd "$CALIS" && TMPDIR="$LANE_TMP" exec codex exec resume "${ORTAK[@]}" -c "sandbox_mode=\"$KIP\"" "$DEVAM" "$ISTEM" ) \
    < /dev/null > "$LOG" 2>&1 &
elif [ -n "$KALICI" ]; then
  TMPDIR="$LANE_TMP" codex exec "${ORTAK[@]}" -s "$KIP" -C "$CALIS" "$ISTEM" < /dev/null > "$LOG" 2>&1 &
else
  # --ephemeral: oturum diske yazılmaz, Codex uygulamasının sohbet listesinde görünmez.
  TMPDIR="$LANE_TMP" codex exec --ephemeral "${ORTAK[@]}" -s "$KIP" -C "$CALIS" "$ISTEM" < /dev/null > "$LOG" 2>&1 &
fi
PID=$!
KOSU=""
if [ "$SANDBOX" = workspace-write ]; then
  python3 -I "$(dirname "$0")/kosu.py" serve "$DIR" "$PID" >> "${OUT%.*}.kosu.log" 2>&1 &
  KOSU=$!
fi

# macOS'ta `timeout` yok: kendi bekçimiz.
TOFLAG="${OUT%.*}.timeout"; rm -f "$TOFLAG"
( sleep "$LIMIT"; kill -TERM "$PID" 2>/dev/null && touch "$TOFLAG" && echo "[codex-lane] ${LIMIT}s süre aşımı" >> "$LOG" ) 2>/dev/null &
WATCH=$!
# Limit dolunca codex exec hata yazıp asılı kalabiliyor: log'u izle, görünce hemen durdur.
LIMFLAG="${OUT%.*}.limit"; rm -f "$LIMFLAG"
while kill -0 "$PID" 2>/dev/null; do
  if grep -a -q -i -E "hit your usage limit|usage limit reached" "$LOG" 2>/dev/null; then
    kill -TERM "$PID" 2>/dev/null; touch "$LIMFLAG"; break
  fi
  sleep 3
done
wait "$PID" 2>/dev/null; RC=$?
[ -n "$KOSU" ] && wait "$KOSU" 2>/dev/null   # kuyruk Codex bitince son işi tamamlayıp kapanır
pkill -P "$WATCH" 2>/dev/null; kill "$WATCH" 2>/dev/null; wait "$WATCH" 2>/dev/null   # içindeki sleep de dursun
# Hata verip hızlı kapandıysa da limit mesajını yakala (geniş kalıp yalnız başarısız çıkışta: brif metni yanlış alarm vermesin).
grep -a -q -i -E "hit your usage limit|usage limit reached" "$LOG" 2>/dev/null && touch "$LIMFLAG"
if [ $RC -ne 0 ] || [ ! -s "$OUT" ]; then
  grep -a -q -i -E 'usage.?limit.?(reached|exceeded)|try again at' "$LOG" 2>/dev/null && touch "$LIMFLAG"
fi

SID=$(grep -a -o -E 'session id: [0-9a-fA-F-]{36}' "$LOG" | head -1 | awk '{print $3}')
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
