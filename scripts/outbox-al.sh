#!/bin/bash
# Orkestra: agy'nin çıkış klasörüne (outbox) yazdığı dosyaları denetleyip hedef çalışma klasörüne kopyalar.
# Kullanım: outbox-al.sh [--dene] <kaynak-klasör> <hedef-klasör> <izinli-yol> [izinli-yol ...]
#   kaynak  : ~/.orkestra-agy-cikis/<iş>/<lane>   (içindeki göreli yollar = hedefteki göreli yollar)
#   hedef   : lane'in worktree'si ya da proje kökü
#   izinli  : briftaki "SENİN DOSYALARIN" yolları (göreli; klasör ya da dosya), en az bir tane
#   --dene  : yalnız denetle ve planı yazdır, kopyalama
# Kural: Herhangi bir ihlal varsa HİÇBİR dosya kopyalanmaz.
# Çıkış: 0 = kopyalandı (ya da --dene temiz); 1 = argüman hatası; 4 = ihlal; 5 = kaynak boş
set -u
DENE=0; [ "${1:-}" = "--dene" ] && { DENE=1; shift; }
[ $# -ge 3 ] || { echo "kullanım: $0 [--dene] kaynak hedef izinli-yol..." >&2; exit 1; }
SRC=$1; DST=$2; shift 2
KOK="$HOME/.orkestra-agy-cikis"
[ -d "$SRC" ] || { echo "kaynak yok: $SRC" >&2; exit 1; }
[ -d "$DST" ] || { echo "hedef yok: $DST" >&2; exit 1; }
python3 -I - "$SRC" "$DST" "$KOK" "$DENE" "$@" <<'EOF'
import os, sys, shutil
src, dst, kok, dene, *izinli = sys.argv[1:]
src_r, dst_r, kok_r = (os.path.realpath(p) for p in (src, dst, kok))
if not src_r.startswith(kok_r + os.sep):
    print(f"İHLAL: kaynak çıkış klasörünün altında değil: {src_r}"); sys.exit(4)
izinli = [os.path.normpath(p) for p in izinli]
for p in izinli:
    if p in ('.', '') or p == '..' or p.startswith('..' + os.sep) or os.path.isabs(p):
        print(f"İHLAL: izinli yol göreli ve proje içinde olmalı: {p}"); sys.exit(4)
YASAK_PARCA = {'.git', '.env', 'node_modules', '.orkestra'}
plan, ihlal = [], []
for kok_d, dirs, files in os.walk(src_r, followlinks=False):
    for d in dirs:
        if os.path.islink(os.path.join(kok_d, d)):
            ihlal.append(f"sembolik bağlantı (klasör): {os.path.relpath(os.path.join(kok_d, d), src_r)}")
    for f in files:
        tam = os.path.join(kok_d, f); rel = os.path.relpath(tam, src_r)
        if os.path.islink(tam):
            ihlal.append(f"sembolik bağlantı: {rel}"); continue
        if not os.path.isfile(tam):
            ihlal.append(f"normal dosya değil: {rel}"); continue
        parcalar = rel.split(os.sep)
        if YASAK_PARCA & set(parcalar) or any(p.startswith('.env') for p in parcalar):
            ihlal.append(f"yasak yol: {rel}"); continue
        if not any(rel == p or rel.startswith(p.rstrip('/') + os.sep) for p in izinli):
            ihlal.append(f"izinli yolların dışında: {rel}"); continue
        hedef = os.path.realpath(os.path.join(dst_r, rel))
        if not hedef.startswith(dst_r + os.sep):
            ihlal.append(f"hedef dışına çıkıyor: {rel}"); continue
        plan.append((tam, hedef, rel, 'güncelle' if os.path.exists(hedef) else 'yeni'))
if ihlal:
    print("İHLAL — hiçbir dosya kopyalanmadı:"); [print("  -", x) for x in ihlal]; sys.exit(4)
if not plan:
    print("Kaynak boş: kopyalanacak dosya yok"); sys.exit(5)
for _, _, rel, tur in plan: print(f"  {tur:8} {rel}")
if dene == '1':
    print(f"DENEME: {len(plan)} dosya kopyalanabilir (hiçbir şey yazılmadı)"); sys.exit(0)
for tam, hedef, _, _ in plan:
    os.makedirs(os.path.dirname(hedef), exist_ok=True); shutil.copyfile(tam, hedef)
print(f"KOPYALANDI: {len(plan)} dosya → {dst_r}")
EOF
