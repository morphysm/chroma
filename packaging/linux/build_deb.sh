#!/bin/sh
# Build the Linux package: dist/morphysm-chroma_<version>_amd64.deb
#
# The Debian package is called morphysm-chroma (it replaces the earlier package
# "chroma"). The app itself keeps its name: CHROMA in the menu, the `chroma`
# command, /opt/chroma and chroma.desktop.
#
#   .venv/bin/pip install -e ".[build]"     (once: installs PyInstaller)
#   packaging/linux/build_deb.sh
#
# The program is bundled with its own Python and Qt (PyInstaller, one folder) under
# /opt/chroma. It needs a glibc at least as new as the build machine's (built on
# Linux Mint 22 / Ubuntu 24.04: works there and on newer releases).
set -eu
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
PY="$ROOT/.venv/bin/python"
B="$ROOT/build/linux"
VERSION=$("$PY" -c "import chroma; print(chroma.__version__)" | sed 's/\.dev/~dev/')
PKG=morphysm-chroma
MAINTAINER="Morphysm <breakingdmirrors@gmail.com>"
DEB="$ROOT/dist/${PKG}_${VERSION}_amd64.deb"

rm -rf "$B"
mkdir -p "$B" "$ROOT/dist"

"$PY" -m PyInstaller --noconfirm --clean --log-level WARN --onedir --name chroma \
    --paths "$ROOT/src" \
    --collect-submodules chroma \
    --add-data "$ROOT/src/chroma/resources:chroma/resources" \
    --exclude-module tkinter --exclude-module pytest --exclude-module PySide6.QtTest \
    --distpath "$B/pyinstaller" --workpath "$B/work" --specpath "$B" \
    "$ROOT/packaging/chroma_entry.py"

P="$B/pkg"
mkdir -p "$P/DEBIAN" "$P/opt" "$P/usr/bin" "$P/usr/share/applications" "$P/usr/share/doc/$PKG"
cp -a "$B/pyinstaller/chroma" "$P/opt/chroma"
cat > "$P/usr/bin/chroma" <<'SH'
#!/bin/sh
exec /opt/chroma/chroma "$@"
SH
chmod 755 "$P/usr/bin/chroma"
install -m 644 "$ROOT/packaging/linux/chroma.desktop" "$P/usr/share/applications/chroma.desktop"
for n in 16 22 24 32 48 64 128 256 512; do
    install -D -m 644 "$ROOT/packaging/icons/chroma-$n.png" "$P/usr/share/icons/hicolor/${n}x${n}/apps/chroma.png"
done
install -m 644 "$ROOT/packaging/THIRD_PARTY_NOTICES.txt" "$P/usr/share/doc/$PKG/copyright"
install -m 644 "$ROOT/README.md" "$P/usr/share/doc/$PKG/README.md"

SIZE=$(du -sk --exclude=DEBIAN "$P" | cut -f1)
cat > "$P/DEBIAN/control" <<CTL
Package: $PKG
Version: $VERSION
Architecture: amd64
Maintainer: $MAINTAINER
Conflicts: chroma
Replaces: chroma
Installed-Size: $SIZE
Depends: libc6 (>= 2.38), libx11-6, libxrandr2, libxcb1, libxcb-cursor0, libgl1, libegl1, libdrm2
Section: utils
Priority: optional
Description: screen colour filter for X11 (not a medical device)
 CHROMA applies calm colour palettes to the screen with gamma ramps and always
 restores the original colours when it closes, even after a crash. It never
 changes the monitor's own brightness. Offline; no account; no data leaves
 the computer.
CTL
find "$P" -type d -exec chmod 755 {} +
fakeroot dpkg-deb --root-owner-group -Zxz --build "$P" "$DEB" >/dev/null
echo "built $DEB ($(du -h "$DEB" | cut -f1))"
