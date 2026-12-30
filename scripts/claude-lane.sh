#!/bin/bash
# Orkestra Claude lane'i: şef Codex iken Opus'a kod yazdırmak ya da okutmak için tek bir `claude -p` koşusu.
# (Şef Claude ise gerekmez: orada orkestra-isci alt ajanı kullanılır.)
# Kullanım: claude-lane.sh <model> <effort> <sandbox> <brif> <rapor> [çalışma-dizini] [süre-sn]
#   model: opus | sonnet | haiku (ya da claude-… adı)    effort: low | medium | high
#   sandbox: read-only       yalnız dosya okur (komut ve yazma aracı yok)
#            workspace-write çalışma dizininde yazar; komutlar Claude'un kum havuzunda koşar (dizin dışına yazma ve ağ
#                            kapalı, kum havuzu kurulamazsa hat başlamaz). İzin atlama bayrağı asla verilmez.
# Yalnız projenin ayarları yüklenir (projedeki `permissions.deny` geçerli kalsın diye); kullanıcı ayarı, MCP, beceri,
# web ve alt ajan yok. Oturum aboneliğin girişidir: API anahtarı değişkenleri kaldırılır ki ücretli API'ye düşmesin.
# Ortam: CLAUDE_DEVAM=<oturum-id>  önceki oturumu sürdürür.
# Çıkış: 0 = rapor dolu; 1 = argüman; 2 = Claude hata; 3 = boş rapor; 5 = limit doldu; 7 = giriş yok; 124 = süre; 130 = durduruldu
# Başarıda çıktı: "OK: <rapor> (oturum: <id>)"
set -u
[ $# -ge 5 ] || { echo "kullanım: $0 model effort sandbox brif rapor [dizin] [sure]" >&2; exit 1; }
mutlak() { case "$1" in /*) printf '%s' "$1";; *) printf '%s/%s' "$PWD" "$1";; esac; }
MODEL=$1; EFFORT=$2; SANDBOX=$3; BRIEF=$(mutlak "$4"); OUT=$(mutlak "$5"); DIR=$(mutlak "${6:-$PWD}"); LIMIT=${7:-1800}
case "$MODEL" in opus|sonnet|haiku|claude-*) ;; *) echo "model reddedildi: $MODEL" >&2; exit 1;; esac
case "$EFFORT" in low|medium|high) ;; *) echo "effort reddedildi: $EFFORT" >&2; exit 1;; esac
case "$LIMIT" in ''|*[!0-9]*) echo "süre sayı olmalı: $LIMIT" >&2; exit 1;; esac
case "$SANDBOX" in
  read-only) IZIN=(--tools Read,Grep,Glob --permission-mode dontAsk);;
  workspace-write) IZIN=(--tools Read,Grep,Glob,Edit,Write,Bash --permission-mode acceptEdits
    --settings '{"sandbox":{"enabled":true,"failIfUnavailable":true,"autoAllowBashIfSandboxed":true,"allowUnsandboxedCommands":false}}');;
  *) echo "sandbox reddedildi: $SANDBOX" >&2; exit 1;;
esac
[ -s "$BRIEF" ] || { echo "brif yok/boş: $BRIEF" >&2; exit 1; }
[ -d "$DIR" ] || { echo "dizin yok: $DIR" >&2; exit 1; }
DEVAM=${CLAUDE_DEVAM:-}
if [ -n "$DEVAM" ]; then
  case "$DEVAM" in *[!0-9a-fA-F-]*) echo "geçersiz oturum id: $DEVAM" >&2; exit 1;; esac
  IZIN+=(--resume "$DEVAM"); SID=$DEVAM
else
  SID=$(uuidgen | tr 'A-Z' 'a-z'); IZIN+=(--session-id "$SID")   # baştan bilinir: süre dolsa da sürdürülebilir
fi
CLAUDE=$(command -v claude || echo "$HOME/.local/bin/claude")
unset ANTHROPIC_API_KEY ANTHROPIC_AUTH_TOKEN CLAUDECODE CLAUDE_CODE_ENTRYPOINT
"$CLAUDE" auth status 2>/dev/null | grep -q '"loggedIn": *true' || {
  echo "CLAUDE CLI GİRİŞİ YOK: kullanıcı terminalde bir kez \`claude auth login\` çalıştırmalı"; exit 7; }
LOG="${OUT%.*}.log"; JSON="${OUT%.*}.json"
mkdir -p "$(dirname "$OUT")"; : > "$OUT"; echo "session id: $SID" > "$LOG"
( cd "$DIR" && exec "$CLAUDE" -p --model "$MODEL" --effort "$EFFORT" "${IZIN[@]}" --setting-sources project \
    --strict-mcp-config --disable-slash-commands --output-format json ) < "$BRIEF" > "$JSON" 2>> "$LOG" &
PID=$!
TOFLAG="${OUT%.*}.timeout"; rm -f "$TOFLAG"
( sleep "$LIMIT"; touch "$TOFLAG"; kill -TERM "$PID" 2>/dev/null ) 2>/dev/null &
WATCH=$!
bekci_dur() { pkill -P "$WATCH" 2>/dev/null; kill "$WATCH" 2>/dev/null; wait "$WATCH" 2>/dev/null; }
trap 'kill -TERM "$PID" 2>/dev/null; bekci_dur; echo "İPTAL: $LOG"; exit 130' INT TERM HUP
wait "$PID"; RC=$?
bekci_dur
if [ -e "$TOFLAG" ]; then rm -f "$TOFLAG"; echo "SÜRE AŞIMI: $LOG"; exit 124; fi

# Yanıtı rapora, kullanımı log'a yaz.
SONUC=$(python3 -I - "$JSON" "$OUT" "$LOG" <<'EOF'
import json, re, sys
src, out, log = sys.argv[1:4]
try:
    d = json.load(open(src, encoding='utf-8'))
    d = d[-1] if isinstance(d, list) else d
except Exception:
    print('HATA'); sys.exit()
metin = d.get('result') if isinstance(d.get('result'), str) else ''
with open(log, 'a', encoding='utf-8') as f:
    f.write('[claude-lane] subtype=%s usage=%s reddedilen=%s\n' % (
        d.get('subtype'), json.dumps(d.get('usage')),
        json.dumps([x.get('tool_name') for x in d.get('permission_denials') or []])))
    if d.get('is_error'):
        f.write(metin[:500] + '\n')
if d.get('is_error') or d.get('subtype') != 'success':
    print('LIMIT' if re.search(r'(session|usage|weekly|opus) limit|hit your', metin, re.I)
          else 'GIRIS' if re.search(r'/login|authenticat|logged in', metin, re.I) else 'HATA')
else:
    open(out, 'w', encoding='utf-8').write(metin)
    print('OK')
EOF
)
case "$SONUC" in
  LIMIT) echo "CLAUDE LİMİTİ DOLDU: $(tail -1 "$LOG")"; exit 5;;
  GIRIS) echo "CLAUDE CLI GİRİŞİ YOK: $(tail -1 "$LOG")"; exit 7;;
  OK) [ $RC -eq 0 ] || { echo "CLAUDE HATA ($RC): $LOG"; exit 2; };;
  *) echo "CLAUDE HATA ($RC): son satırlar:"; tail -5 "$LOG"; exit 2;;
esac
if [ ! -s "$OUT" ]; then echo "BOŞ RAPOR: $LOG"; exit 3; fi
echo "OK: $OUT (oturum: $SID)"
"$(dirname "$0")/rapor-ozet.sh" "$OUT"
