#!/usr/bin/env bash
# Build ZeroFigure.app and ZeroFigure-<version>-macOS-<arch>.dmg on a Mac.
#
#   python3 -m venv .venv && .venv/bin/pip install -r requirements.txt pyinstaller
#   ./scripts/build_macos.sh
#
# The app is ad-hoc signed. It is not notarised by Apple, so the first launch needs
# right-click > Open (see README, "Installing on macOS").
set -euo pipefail
cd "$(dirname "$0")/.."
PY="${PYTHON:-.venv/bin/python}"
VERSION="$("$PY" -c 'import sys; sys.path.insert(0, "src"); import zerofigure; print(zerofigure.__version__)')"
ARCH="$(uname -m)"
step() { printf '\n==> %s\n' "$1"; }

step "Licences"
"$PY" scripts/collect_licenses.py > /dev/null

step "App icon"
ICONSET=build/ZeroFigure.iconset
rm -rf "$ICONSET" && mkdir -p "$ICONSET"
SRC=assets/branding/zerofigure-1024.png
for s in 16 32 128 256 512; do
  sips -z $s $s "$SRC" --out "$ICONSET/icon_${s}x${s}.png" > /dev/null
  d=$((s * 2))
  sips -z $d $d "$SRC" --out "$ICONSET/icon_${s}x${s}@2x.png" > /dev/null
done
iconutil -c icns "$ICONSET" -o build/ZeroFigure.icns

step "PyInstaller (ZeroFigure.app)"
"$PY" -m PyInstaller ZeroFigure-unix.spec --noconfirm --clean --workpath build/pyi-macos --distpath dist/macos

APP=dist/macos/ZeroFigure.app
step "Ad-hoc signature"
codesign --force --deep --sign - "$APP"
codesign --verify --deep --strict "$APP"

step "Self-test of the packaged app"
REPORT="build/selftest_macos.json"
"$APP/Contents/MacOS/ZeroFigure" --selftest "$REPORT" || true
"$PY" - "$REPORT" <<'EOF'
import json, sys
r = json.load(open(sys.argv[1]))
for t in r["results"]:
    print(f"  {'PASS' if t['passed'] else 'FAIL'}  {t['op']:<18} {t.get('status')}  {(t.get('message') or t.get('error') or '')[:300]}")
print("self-test:", "passed" if r["passed"] else "FAILED")
sys.exit(0 if r["passed"] else 1)
EOF

step "Start-up check (window renders, headless)"
"$PY" - "$APP/Contents/MacOS/ZeroFigure" <<'EOF'
import os, subprocess, sys, tempfile
shot = os.path.abspath("build/smoke_macos.png")
env = dict(os.environ, QT_QPA_PLATFORM="offscreen", ZEROFIGURE_DATA_DIR=tempfile.mkdtemp(prefix="zf-smoke-"))
subprocess.run([sys.argv[1], "--no-intro", "--size", "1280x800", "--screenshot", shot], env=env, timeout=180, check=True)
assert os.path.getsize(shot) > 20000, "screenshot missing or empty"
print("window rendered:", shot, os.path.getsize(shot), "bytes")
EOF

step "Disk image"
STAGE=build/dmg
rm -rf "$STAGE" && mkdir -p "$STAGE"
cp -R "$APP" "$STAGE/"
ln -s /Applications "$STAGE/Applications"
cp LICENSE "$STAGE/LICENSE.txt"
cp PRIVACY_POLICY.md TERMS_OF_USE.md "$STAGE/"
DMG="dist/macos/ZeroFigure-${VERSION}-macOS-${ARCH}.dmg"
rm -f "$DMG"
hdiutil create -volname "ZeroFigure" -srcfolder "$STAGE" -ov -format UDZO -fs HFS+ "$DMG"
shasum -a 256 "$DMG" | tee "$DMG.sha256"
ls -lh "$DMG"
