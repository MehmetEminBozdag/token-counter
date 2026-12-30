#!/bin/bash
# Builds Token Counter.app (Tauri) and installs it into ~/Applications, only when its inputs changed.
# Unchanged sources are not rebuilt or re-signed, so the app identity stays stable between deploys.
# No server, port, LaunchAgent or login item is created. Skips (exit 0) when pnpm/cargo are missing.
set -euo pipefail
umask 022
APP_DIR="$(cd "$(dirname "$0")/.." && pwd)"
REPO="$(cd "$APP_DIR/.." && pwd)"
DEST_DIR="${TOKEN_COUNTER_INSTALL_DIR:-$HOME/Applications}"
DEST="$DEST_DIR/Token Counter.app"
STATE_DIR="$HOME/Library/Application Support/TokenCounter"
STAMP="$STATE_DIR/build-inputs.sha256"

if [ "$(uname -s)" != Darwin ]; then echo "  - macOS değil; uygulama kurulumu atlandı"; exit 0; fi
for c in pnpm cargo; do
  command -v "$c" >/dev/null || { echo "  - $c yok; Token Counter.app derlenmedi (README: Geliştirme)"; exit 0; }
done

inputs_hash() {
  cd "$REPO"
  { git ls-files -z -- app/src app/index.html app/package.json app/pnpm-lock.yaml app/vite.config.ts app/tsconfig.json \
      app/src-tauri/src app/src-tauri/Cargo.toml app/src-tauri/Cargo.lock app/src-tauri/tauri.conf.json \
      app/src-tauri/capabilities app/src-tauri/icons app/src-tauri/build.rs \
      scripts/tokencounter.py scripts/sohbet-ozet.py scripts/hat-analiz.py scripts/api-tarifeler.json \
      scripts/usage_ledger.py scripts/pricing-snapshot.json scripts/codeburn_import.py scripts/backup_store.py
    git ls-files -z --others --exclude-standard -- app/src app/src-tauri/src app/src-tauri/icons scripts; } |
    sort -z | while IFS= read -r -d '' f; do [ -f "$f" ] && printf '%s\0' "$f"; done |  # deleted, not yet committed
    xargs -0 shasum -a 256 | shasum -a 256 | cut -c1-64
}

NEW="$(inputs_hash)"
OLD="$(cat "$STAMP" 2>/dev/null || true)"
if [ "$NEW" = "$OLD" ] && [ -d "$DEST" ]; then
  echo "  (Token Counter.app değişmedi; yeniden derlenmedi)"
  exit 0
fi

echo "  derleniyor (pnpm tauri build --bundles app)…"
( cd "$APP_DIR" && pnpm install --frozen-lockfile --silent && pnpm tauri build --bundles app >/dev/null )
BUILT="$APP_DIR/src-tauri/target/release/bundle/macos/Token Counter.app"
[ -d "$BUILT" ] || { echo "Derlenen uygulama bulunamadı: $BUILT" >&2; exit 1; }
codesign --verify --deep "$BUILT"

mkdir -p "$DEST_DIR" "$STATE_DIR"
TMP="$DEST_DIR/.Token Counter.app.yeni.$$"
OLD_APP="$DEST_DIR/.Token Counter.app.eski.$$"
ditto "$BUILT" "$TMP"
if [ -d "$DEST" ]; then mv "$DEST" "$OLD_APP"; fi
if mv "$TMP" "$DEST"; then
  [ -d "$OLD_APP" ] && rm -rf "$OLD_APP"
else
  [ -d "$OLD_APP" ] && mv "$OLD_APP" "$DEST"
  exit 1
fi
printf '%s\n' "$NEW" > "$STAMP"
echo "  kuruldu: $DEST"
