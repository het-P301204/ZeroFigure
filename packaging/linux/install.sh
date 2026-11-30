#!/usr/bin/env bash
# Install ZeroFigure for the current user - no root, nothing outside your home folder.
# Re-run to update. Remove with ./uninstall.sh
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
DATA="${XDG_DATA_HOME:-$HOME/.local/share}"
APPDIR="$HOME/.local/opt/zerofigure"
BIN="$HOME/.local/bin"

if [ ! -x "$HERE/ZeroFigure/ZeroFigure" ]; then
  echo "ZeroFigure/ZeroFigure not found next to this script." >&2
  exit 1
fi
mkdir -p "$HOME/.local/opt" "$BIN" "$DATA/applications" "$DATA/icons/hicolor/256x256/apps"
rm -rf "$APPDIR.new"
cp -a "$HERE/ZeroFigure" "$APPDIR.new"
rm -rf "$APPDIR"
mv "$APPDIR.new" "$APPDIR"
ln -sfn "$APPDIR/ZeroFigure" "$BIN/zerofigure"
install -m 644 "$HERE/zerofigure.png" "$DATA/icons/hicolor/256x256/apps/zerofigure.png"
sed "s|^Exec=.*|Exec=\"$APPDIR/ZeroFigure\" %F|" "$HERE/zerofigure.desktop" > "$DATA/applications/zerofigure.desktop"
chmod 644 "$DATA/applications/zerofigure.desktop"
command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database -q "$DATA/applications" || true
command -v gtk-update-icon-cache >/dev/null 2>&1 && gtk-update-icon-cache -q -t "$DATA/icons/hicolor" || true

echo "ZeroFigure is installed. Open it from your applications menu, or run: zerofigure"
case ":$PATH:" in
  *":$BIN:"*) ;;
  *) echo "Tip: add $BIN to your PATH to use the 'zerofigure' command." ;;
esac
command -v tesseract >/dev/null 2>&1 || echo "Optional: for OCR run 'sudo apt install tesseract-ocr' (Kali, Debian, Ubuntu)."
