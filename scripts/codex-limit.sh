#!/bin/bash
# Orkestra: Codex kullanım limitlerini istek göndermeden, Codex'in son oturum kaydından okur.
# Not: lane'ler --ephemeral koştuğu için kayıt bırakmaz; değer Codex uygulamasının son kullanımından gelir
# ve eski olabilir — kayıt zamanı her zaman yazdırılır.
# Çıkış: 0 = okundu; 3 = kayıt bulunamadı
python3 -I - <<'EOF'
import json, os, glob, datetime, sys
files = sorted(glob.glob(os.path.expanduser('~/.codex/sessions/**/*.jsonl'), recursive=True),
               key=os.path.getmtime, reverse=True)[:20]
for f in files:
    last = None
    try:
        for line in open(f, encoding='utf-8'):
            try: d = json.loads(line)
            except ValueError: continue
            p = d.get('payload')
            if isinstance(p, dict) and p.get('type') == 'token_count' and p.get('rate_limits') \
                    and (p['rate_limits'].get('primary') or p['rate_limits'].get('secondary')):  # 'premium' kredi kaydı pencere taşımaz
                last = (d.get('timestamp'), p['rate_limits'])
    except OSError:
        continue
    if not last:
        continue
    ts, r = last
    t = datetime.datetime.fromisoformat(ts.replace('Z', '+00:00')).astimezone()
    print(f"Codex limit (kayıt: {t:%d %b %H:%M})")
    for key, name in (('primary', '5 saatlik'), ('secondary', 'haftalık')):
        v = r.get(key) or {}
        ra = v.get('resets_at')
        if isinstance(ra, (int, float)):
            dk = int((ra - datetime.datetime.now().timestamp()) // 60)
            ra = datetime.datetime.fromtimestamp(ra).strftime('%d %b %H:%M') + (f" ({dk} dk sonra)" if dk >= 0 else " (geçmişte: kayıt eski)")
        else:
            ra = '?'
        print(f"  {name}: %{v.get('used_percent', '?')} kullanıldı, sıfırlanma {ra}")
    sys.exit(0)
print("Codex limit kaydı bulunamadı")
sys.exit(3)
EOF
