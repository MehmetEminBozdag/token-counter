#!/bin/bash
# Orkestra Antigravity lane'i: tek bir `agy -p` çağrısını güvenli kalıpla koşar.
# Kullanım: agy-lane.sh <model> <sandbox> <brif-dosyası> <rapor-dosyası> [çalışma-dizini] [süre-sn]
#   model   : gemini-4-hydrogen-medium (okuma) | gemini-4-neon-high (inceleme) | gemini-4-hydrogen-low | ...  (`agy models`)
#   sandbox : read-only | outbox
#             read-only: dosya okur; yazma (write_file(*)) ve komut açıkça deny.
#             outbox   : ek olarak YALNIZ ~/.orkestra-agy-cikis/ altına yazabilir. Dosyaları hedefe şef outbox-al.sh ile taşır.
#             İzinler oturumluk `--settings` ile verilir (settings.json'a dokunulmaz): komut, MCP, web ve proje
#             klasörüne yazma her zaman deny; deny > allow olduğundan Antigravity uygulamasının genel izinleri (npm run vb.) lane'e geçmez.
#             workspace-write yok; --dangerously-skip-permissions asla verilmez.
# Ortam değişkeni (isteğe bağlı):
#   AGY_DEVAM=<konuşma-id>  önceki konuşmayı bağlamıyla sürdürür (agy --conversation); brif yeni mesaj olarak gider
# Yollar göreli verilebilir (çağrıldığı dizine göre mutlaklaştırılır).
# Çıkış: 0 = rapor dosyası dolu; 1 = argüman hatası; 2 = agy hata; 3 = boş rapor; 124 = süre aşımı
# Başarıda son satır: "OK: <rapor> (konuşma: <id>)" — düzeltme turu için saklanır.
set -u
[ $# -ge 4 ] || { echo "kullanım: $0 model sandbox brif rapor [dizin] [sure]" >&2; exit 1; }
mutlak() { case "$1" in /*) printf '%s' "$1";; *) printf '%s/%s' "$PWD" "$1";; esac; }
MODEL=$1; SANDBOX=$2; BRIEF=$(mutlak "$3"); OUT=$(mutlak "$4"); DIR=$(mutlak "${5:-$PWD}"); LIMIT=${6:-1800}
case "$SANDBOX" in
  read-only|outbox) MODE_ARGS=() ;;                      # yazma izni yalnız aşağıdaki oturum ayarından gelir
  *) echo "sandbox reddedildi: $SANDBOX" >&2; exit 1;;
esac
[ -s "$BRIEF" ] || { echo "brif yok/boş: $BRIEF" >&2; exit 1; }
[ -d "$DIR" ] || { echo "dizin yok: $DIR" >&2; exit 1; }
ISTEM=$(cat "$BRIEF")
[ -n "$(printf '%s' "$ISTEM" | tr -d '[:space:]')" ] || { echo "brif yalnız boşluk: $BRIEF" >&2; exit 1; }
DEVAM=${AGY_DEVAM:-}
if [ -n "$DEVAM" ]; then
  case "$DEVAM" in *[!0-9a-fA-F-]*) echo "geçersiz konuşma id: $DEVAM" >&2; exit 1;; esac
  MODE_ARGS+=(--conversation "$DEVAM")
fi
AGY=$(command -v agy || echo "$HOME/.local/bin/agy")
OUTBOX="$HOME/.orkestra-agy-cikis"
[ "$SANDBOX" = outbox ] && { mkdir -p "$OUTBOX"; STAMP=$(mktemp); }
# agy 1.5+: çalışma klasörüne yazma "otomatik izinli" (eskiden headless'ta sessizce reddediliyordu; 2026-12-07 testinde
# read-only lane projeye yazdı). Bu yüzden yazma açıkça deny: read-only'de her yer, outbox'ta proje klasörü.
SETTINGS=$(python3 -I -c '
import json, sys
kip, dizin, outbox = sys.argv[1:4]
deny = ["command(*)", "mcp(*)", "read_url(*)", "execute_url(*)"]
allow = []
if kip == "outbox":
    allow.append("write_file(%s/)" % outbox)
    deny += ["write_file(%s)" % dizin, "write_file(%s/)" % dizin]
else:
    deny.append("write_file(*)")
print(json.dumps({"toolPermission": "request-review", "permissions": {"allow": allow, "deny": deny}}))
' "$SANDBOX" "$DIR" "$OUTBOX")
LOG="${OUT%.*}.log"; JSON="${OUT%.*}.json"
mkdir -p "$(dirname "$OUT")"
: > "$OUT"

# --sandbox: terminal kısıtlı. Onay gerektiren araç sessizce reddedilir (soft-deny), soru sormaz.
# < /dev/null: stdin açık kalmasın. --print-timeout: agy'nin kendi süresi; dışarıda ayrıca bekçi var.
( cd "$DIR" && exec "$AGY" --settings "$SETTINGS" -p "$ISTEM" --model "$MODEL" ${MODE_ARGS[@]+"${MODE_ARGS[@]}"} --sandbox \
    --disable-slash-commands --output-format json --print-timeout "${LIMIT}s" ) \
  < /dev/null > "$JSON" 2> "$LOG" &
PID=$!

# macOS'ta `timeout` yok: kendi bekçimiz (agy'nin süresine 60 sn pay).
TOFLAG="${OUT%.*}.timeout"; rm -f "$TOFLAG"
( sleep $((LIMIT + 60)); kill -TERM "$PID" 2>/dev/null && touch "$TOFLAG" && echo "[agy-lane] süre aşımı" >> "$LOG" ) 2>/dev/null &
WATCH=$!
wait "$PID"; RC=$?
pkill -P "$WATCH" 2>/dev/null; kill "$WATCH" 2>/dev/null; wait "$WATCH" 2>/dev/null   # içindeki sleep de dursun

if [ "$SANDBOX" = outbox ]; then
  { echo "[agy-lane] outbox'a yazılanlar:"; find "$OUTBOX" -type f -newer "$STAMP" | sed "s|^$OUTBOX/|  |"; } >> "$LOG"
  rm -f "$STAMP"
fi
if [ -e "$TOFLAG" ]; then rm -f "$TOFLAG"; echo "SÜRE AŞIMI: $LOG"; exit 124; fi

# JSON zarfından yanıtı rapora yaz; durum ve kullanım bilgisini log'a ekle.
STATUS=$(python3 -I - "$JSON" "$OUT" "$LOG" <<'EOF'
import json, sys
src, out, log = sys.argv[1:4]
try:
    d = json.load(open(src, encoding='utf-8'))
except Exception:
    print("PARSE"); sys.exit()
open(out, 'w', encoding='utf-8').write(d.get('response') or '')
with open(log, 'a', encoding='utf-8') as f:
    f.write(f"[agy-lane] status={d.get('status')} conversation={d.get('conversation_id')} "
            f"sure={d.get('duration_seconds')} usage={json.dumps(d.get('usage'))} error={d.get('error')} reddedilen={json.dumps(d.get('denied_actions'))}\n")
print((d.get('status') or 'NONE')+' '+str(d.get('conversation_id') or '?'))
EOF
)

CID=${STATUS#* }; STATUS=${STATUS%% *}
# agy süre dolunca SUCCESS + kısmi çıktı döner; stderr'deki notla yakala.
if grep -q 'print timeout after' "$LOG"; then echo "SÜRE AŞIMI (agy): $LOG"; exit 124; fi
case "$STATUS" in
  CANCELED|INTERRUPTED) echo "SÜRE AŞIMI/İPTAL ($STATUS): $LOG"; exit 124;;
esac
if [ $RC -ne 0 ] || [ "$STATUS" != "SUCCESS" ]; then
  echo "AGY HATA (rc=$RC status=$STATUS): son satırlar:"; grep -v 'logging before google.Init' "$LOG" | tail -5; exit 2
fi
if [ ! -s "$OUT" ]; then echo "BOŞ RAPOR: $LOG"; exit 3; fi
echo "OK: $OUT (konuşma: $CID)"
"$(dirname "$0")/rapor-ozet.sh" "$OUT"
