#!/usr/bin/env bash
# Build ZeroFigure for Linux x86_64: one-folder app, a .tar.gz (per-user install script) and a .deb
# (Kali, Debian, Ubuntu, Mint). Build on the oldest distribution you want to support (CI uses
# Ubuntu 22.04, glibc 2.35), because the result runs on that glibc and newer.
#
#   python3 -m venv .venv && .venv/bin/pip install -r requirements.txt pyinstaller
#   ./scripts/build_linux.sh
set -euo pipefail
cd "$(dirname "$0")/.."
PY="${PYTHON:-.venv/bin/python}"
VERSION="$("$PY" -c 'import sys; sys.path.insert(0, "src"); import zerofigure; print(zerofigure.__version__)')"
ARCH="$(uname -m)"            # x86_64
DEBARCH="amd64"
OUT=dist/linux
step() { printf '\n==> %s\n' "$1"; }

step "Licences"
"$PY" scripts/collect_licenses.py > /dev/null

step "PyInstaller (one-folder)"
"$PY" -m PyInstaller ZeroFigure-unix.spec --noconfirm --clean --workpath build/pyi-linux --distpath "$OUT"
APP="$OUT/ZeroFigure"
test -x "$APP/ZeroFigure"

step "Self-test of the packaged app"
REPORT="build/selftest_linux.json"
"$APP/ZeroFigure" --selftest "$REPORT" || true
"$PY" - "$REPORT" <<'EOF'
import json, sys
r = json.load(open(sys.argv[1]))
for t in r["results"]:
    print(f"  {'PASS' if t['passed'] else 'FAIL'}  {t['op']:<18} {t.get('status')}  {(t.get('message') or t.get('error') or '')[:300]}")
print("self-test:", "passed" if r["passed"] else "FAILED", "| platform:", r.get("platform"))
sys.exit(0 if r["passed"] else 1)
EOF

step "Start-up check (window renders, headless)"
"$PY" - "$APP/ZeroFigure" <<'EOF'
import os, subprocess, sys, tempfile
shot = os.path.abspath("build/smoke_linux.png")
env = dict(os.environ, QT_QPA_PLATFORM="offscreen", ZEROFIGURE_DATA_DIR=tempfile.mkdtemp(prefix="zf-smoke-"))
subprocess.run([sys.argv[1], "--no-intro", "--size", "1280x800", "--screenshot", shot], env=env, timeout=180, check=True)
assert os.path.getsize(shot) > 20000, "screenshot missing or empty"
print("window rendered:", shot, os.path.getsize(shot), "bytes")
EOF

step "Icons"
ICONS=build/linux-icons
rm -rf "$ICONS" && mkdir -p "$ICONS"
"$PY" - "$ICONS" <<'EOF'
import sys
from PIL import Image
src = Image.open("assets/branding/zerofigure-1024.png").convert("RGBA")
for s in (48, 64, 128, 256, 512):
    src.resize((s, s), Image.LANCZOS).save(f"{sys.argv[1]}/zerofigure-{s}.png", optimize=True)
EOF

step "tar.gz (portable folder + per-user installer)"
NAME="ZeroFigure-${VERSION}-linux-${ARCH}"
STAGE="build/$NAME"
rm -rf "$STAGE" && mkdir -p "$STAGE"
cp -a "$APP" "$STAGE/ZeroFigure"
cp packaging/linux/install.sh packaging/linux/uninstall.sh packaging/linux/zerofigure.desktop "$STAGE/"
cp packaging/linux/README-linux.txt "$STAGE/README.txt"
cp "$ICONS/zerofigure-256.png" "$STAGE/zerofigure.png"
cp LICENSE "$STAGE/LICENSE.txt"
cp PRIVACY_POLICY.md TERMS_OF_USE.md THIRD_PARTY_NOTICES.md "$STAGE/"
chmod 755 "$STAGE/install.sh" "$STAGE/uninstall.sh"
tar -C build -czf "$OUT/$NAME.tar.gz" --owner=0 --group=0 "$NAME"

step ".deb package"
PKG="build/deb/zerofigure_${VERSION}_${DEBARCH}"
rm -rf "$PKG"
mkdir -p "$PKG/DEBIAN" "$PKG/opt" "$PKG/usr/bin" "$PKG/usr/share/applications" "$PKG/usr/share/doc/zerofigure"
cp -a "$APP" "$PKG/opt/zerofigure"
ln -s /opt/zerofigure/ZeroFigure "$PKG/usr/bin/zerofigure"
sed 's|^Exec=.*|Exec=/usr/bin/zerofigure %F|' packaging/linux/zerofigure.desktop > "$PKG/usr/share/applications/zerofigure.desktop"
for s in 48 64 128 256 512; do
  d="$PKG/usr/share/icons/hicolor/${s}x${s}/apps"
  mkdir -p "$d"
  cp "$ICONS/zerofigure-$s.png" "$d/zerofigure.png"
done
cat > "$PKG/usr/share/doc/zerofigure/copyright" <<EOF
Format: https://www.debian.org/doc/packaging-manuals/copyright-format/1.0/
Upstream-Name: ZeroFigure
Upstream-Contact: https://github.com/het-P301204/ZeroFigure/issues
Source: https://github.com/het-P301204/ZeroFigure

Files: *
Copyright: 2026 Het Patel
License: AGPL-3.0-or-later
 The full licence text is in /opt/zerofigure/_internal/LICENSE. Bundled third-party components and
 their licences are listed in /opt/zerofigure/_internal/THIRD_PARTY_NOTICES.md and
 /opt/zerofigure/_internal/licenses/.
EOF
SIZE_KB="$(du -sk "$PKG" | cut -f1)"
cat > "$PKG/DEBIAN/control" <<EOF
Package: zerofigure
Version: ${VERSION}
Section: utils
Priority: optional
Architecture: ${DEBARCH}
Installed-Size: ${SIZE_KB}
Maintainer: Het Patel <https://github.com/het-P301204/ZeroFigure/issues>
Homepage: https://github.com/het-P301204/ZeroFigure
Depends: libc6 (>= 2.35), libegl1, libgl1, libfontconfig1, libfreetype6, libxkbcommon0, libxkbcommon-x11-0, libxcb-cursor0, libxcb-icccm4, libxcb-image0, libxcb-keysyms1, libxcb-render-util0, libxcb-shape0, libxcb-xkb1, libdbus-1-3, libglib2.0-0t64 | libglib2.0-0
Recommends: tesseract-ocr, tesseract-ocr-eng, fonts-dejavu-core | fonts-noto-core
Suggests: libreoffice-writer, libreoffice-calc, libreoffice-impress
Description: Private, offline PDF compression, redaction and security
 ZeroFigure compresses, converts, protects, redacts and signs PDF documents
 entirely on your own computer. Nothing is uploaded, there is no account and
 there are no limits. Every result is verified before it is saved, and
 originals are never overwritten. Made by Het.
EOF
cat > "$PKG/DEBIAN/postinst" <<'EOF'
#!/bin/sh
set -e
command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database -q /usr/share/applications || true
command -v gtk-update-icon-cache >/dev/null 2>&1 && gtk-update-icon-cache -q -t /usr/share/icons/hicolor || true
exit 0
EOF
cp "$PKG/DEBIAN/postinst" "$PKG/DEBIAN/postrm"
chmod 755 "$PKG/DEBIAN/postinst" "$PKG/DEBIAN/postrm"
find "$PKG" -type d -exec chmod 755 {} +
DEB="$OUT/zerofigure_${VERSION}_${DEBARCH}.deb"
dpkg-deb --root-owner-group -Zxz --build "$PKG" "$DEB"
dpkg-deb --info "$DEB" | head -20

step "Checksums"
( cd "$OUT" && sha256sum "$NAME.tar.gz" "$(basename "$DEB")" | tee SHA256SUMS-linux.txt )
ls -lh "$OUT"/*.tar.gz "$OUT"/*.deb
