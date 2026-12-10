#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ICON_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor/scalable/apps"
APP_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/applications"

mkdir -p "$ICON_DIR" "$APP_DIR"
cp "$PROJECT_DIR/assets/icons/nl.ytmgnome.App.svg" "$ICON_DIR/nl.ytmgnome.App.svg"

cat > "$APP_DIR/nl.ytmgnome.App.desktop" <<EOF
[Desktop Entry]
Name=YTMGnome
GenericName=YouTube Music Player
Comment=Native GNOME YouTube Music met gesynchroniseerde lyrics, video en profielen
Exec=bash "$PROJECT_DIR/run.sh"
Icon=nl.ytmgnome.App
Terminal=false
Type=Application
Categories=AudioVideo;Audio;Music;Player;GTK;
StartupWMClass=nl.ytmgnome.App
EOF

if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database "$APP_DIR" || true
fi

echo "YTMGnome desktop-snelkoppeling geïnstalleerd in $APP_DIR/nl.ytmgnome.App.desktop"
