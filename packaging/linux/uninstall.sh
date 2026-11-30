#!/usr/bin/env bash
# Remove a per-user ZeroFigure installation made with install.sh. Your PDF files are not affected.
set -euo pipefail
DATA="${XDG_DATA_HOME:-$HOME/.local/share}"
APPDIR="$HOME/.local/opt/zerofigure"
BIN="$HOME/.local/bin/zerofigure"

if [ -L "$BIN" ] && [ "$(readlink "$BIN")" = "$APPDIR/ZeroFigure" ]; then
  rm -f "$BIN"
fi
rm -rf "$APPDIR"
rm -f "$DATA/applications/zerofigure.desktop" "$DATA/icons/hicolor/256x256/apps/zerofigure.png"
command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database -q "$DATA/applications" || true
echo "ZeroFigure was removed."

if [ -d "$DATA/ZeroFigure" ]; then
  read -r -p "Also remove ZeroFigure settings, history and logs in $DATA/ZeroFigure? [y/N] " answer || answer=""
  case "$answer" in
    y|Y|yes|YES) rm -rf "$DATA/ZeroFigure"; echo "Settings removed." ;;
    *) echo "Settings kept." ;;
  esac
fi
