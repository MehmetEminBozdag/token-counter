#!/bin/bash
# Orkestra: Antigravity (agy) kotalarını okur. `agy -p /usage` model çağırmaz, token harcamaz.
# Çıkış: 0 = okundu; 2 = okunamadı (giriş/ağ); 3 = agy kurulu değil
set -u
AGY=$(command -v agy || echo "$HOME/.local/bin/agy")
# Kurulu değilse giriş sorunu gibi görünmesin: plan satırına "agy: yok" yazılır (SKILL.md bölüm 2).
[ -x "$AGY" ] || { echo "Antigravity (agy) kurulu değil: agy: yok"; exit 3; }
TMP=$(mktemp -d); trap 'rm -rf "$TMP"' EXIT
( cd "$TMP" && "$AGY" -p "/usage" --output-format json --print-timeout 60s ) < /dev/null > "$TMP/u.json" 2>/dev/null
python3 -I - "$TMP/u.json" <<'EOF'
import json, sys, datetime
try:
    groups = json.load(open(sys.argv[1]))['command']['data']['groups']
except Exception:
    print("Antigravity limit okunamadı (agy giriş yapılmış mı?)"); sys.exit(2)
print("Antigravity limit (şimdi)")
for g in groups:
    parts = []
    for b in g.get('buckets', []):
        w = {'weekly': 'hafta', '5h': '5s'}.get(b.get('window'), b.get('window'))
        t = datetime.datetime.fromisoformat(b['reset_time'].replace('Z', '+00:00')).astimezone()
        parts.append(f"{w} %{b['remaining_fraction'] * 100:.0f} kalan (sıfırlanma {t:%d %b %H:%M})")
    print(f"  {g['name']}: " + " · ".join(parts))
EOF
