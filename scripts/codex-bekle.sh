#!/bin/bash
# Ayrık Codex lane'inin bitmesini bekler (codex-lane.sh --ayrik), sonra rapor özetini basar.
# Kullanım: codex-bekle.sh <rapor.md> [en-çok-sn]   — şef run_in_background ile tek satırda çağırır.
# Çıkış: lane'in çıkış kodu (0 OK, 2 hata, 3 boş rapor, 5 limit, 124 süre aşımı); 124 ayrıca bekleme süresi dolarsa.
set -u
[ $# -ge 1 ] || { echo "kullanım: $0 <rapor.md> [en-çok-sn]" >&2; exit 1; }
case "$1" in /*) R="$1";; *) R="$PWD/$1";; esac
B="${R%.*}.bitti"; SINIR=${2:-14400}; t0=$(date +%s)
until [ -f "$B" ]; do
  [ $(( $(date +%s) - t0 )) -ge "$SINIR" ] && { echo "BEKLEME SÜRESİ DOLDU: $B yok"; exit 124; }
  sleep 10
done
rc=$(sed -n 's/^cikis=//p' "$B" | head -1); rc=${rc:-2}
tail -3 "${R%.*}.ayrik.txt" 2>/dev/null
[ -s "$R" ] && "$(dirname "$0")/rapor-ozet.sh" "$R"
exit "$rc"
