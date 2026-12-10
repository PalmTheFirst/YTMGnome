#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
WORK_DIR="${XDG_CACHE_HOME:-$HOME/.cache}/ytmgnome-flatpak"
BUILD_DIR="$WORK_DIR/build-dir"
STATE_DIR="$WORK_DIR/state"
REPO_DIR="$WORK_DIR/repo"
MANIFEST="$PROJECT_DIR/flatpak/nl.ytmgnome.App.yml"

mkdir -p "$WORK_DIR"

EXTRA_ARGS=()
if ! flatpak info org.gnome.Sdk//51 >/dev/null 2>&1 || ! flatpak info org.gnome.Platform//51 >/dev/null 2>&1; then
    echo "==> GNOME 51 Runtime/SDK ontbreekt, installeren vanaf flathub..."
    flatpak install -y flathub org.gnome.Platform//51 org.gnome.Sdk//51
fi

echo "==> Flatpak bouwen voor nl.ytmgnome.App (werkmap: $WORK_DIR)..."
flatpak-builder \
    --force-clean \
    --user \
    --install \
    --state-dir="$STATE_DIR" \
    --repo="$REPO_DIR" \
    "${EXTRA_ARGS[@]}" \
    "$BUILD_DIR" \
    "$MANIFEST"

echo ""
echo "✅ YTMGnome Flatpak is gebouwd en geïnstalleerd!"
echo "   Starten met: flatpak run nl.ytmgnome.App"

if [[ "${1:-}" == "--bundle" ]]; then
    BUNDLE_PATH="$PROJECT_DIR/YTMGnome.flatpak"
    echo "==> Enkelvoudige Flatpak-bundel exporteren naar $BUNDLE_PATH..."
    flatpak build-bundle "$REPO_DIR" "$BUNDLE_PATH" nl.ytmgnome.App
    echo "✅ Bundel aangemaakt: $BUNDLE_PATH"
    echo "   Installeren op elke Linux-pc: flatpak install --user YTMGnome.flatpak"
fi
