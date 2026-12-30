#!/bin/bash
# Orkestra: Codex kullanım limitleri. Önce canlı (codex app-server account/rateLimits/read: hesap kullanımı,
# model çağrısı yok, token harcamaz); okunamazsa Codex'in son oturum kaydından (eski olabilir, yaşı yazılır).
# Kullanım: codex-limit.sh [--json] [--kayit]     Çıkış: 0 = okundu; 3 = okunamadı
exec python3 -I "$(dirname "$0")/codex-butce.py" limit "$@"
