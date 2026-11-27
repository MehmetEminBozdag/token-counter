#!/bin/bash
# Raporun yalnız şefe gereken kısmını basar: "## ÖZET" bloğu (en çok 12 satır) + son VERDICT/JSON satırı.
# ÖZET yoksa son 8 satır. Çıktı en çok ~1500 karakter. Kullanım: rapor-ozet.sh <rapor.md>
R="$1"
[ -s "$R" ] || { echo "(rapor yok/boş: $R)"; exit 3; }
OZET=$(awk '/^#+ *ÖZET/{f=1; next} f && /^#+ /{exit} f' "$R" | sed '/^[[:space:]]*$/d' | head -12)
SON=$(grep -E '^[[:space:]]*(VERDICT:|\{"verdict")' "$R" | tail -1)
if [ -n "$OZET" ]; then
  printf '%s\n' "$OZET"
  [ -n "$SON" ] && printf '%s\n' "$SON"
else
  echo "(ÖZET bloğu yok; son satırlar)"; sed '/^[[:space:]]*$/d' "$R" | tail -8
fi | cut -c1-300 | head -c 1500
echo
