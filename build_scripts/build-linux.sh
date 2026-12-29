#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."
python=${PYTHON:-python3}
arch=$(dpkg --print-architecture)
case "$arch" in amd64|arm64) ;; *) echo "Unsupported architecture: $arch" >&2; exit 1 ;; esac
version=${RB_RELEASE_VERSION:-$(tr -d '\r' < build_scripts/installer.iss | sed -n 's/^  #define AppBuildVersion "\([^"]*\)"$/\1/p')}
[[ "$version" =~ ^[0-9][A-Za-z0-9.+~-]*$ ]] || { echo "Invalid package version: $version" >&2; exit 1; }
# Debian sorts versions containing a tilde before the corresponding stable version.
upstream=${version%%+*}
version="${upstream/-/\~}${version#"$upstream"}"
version=${version//-/.}
assets="$PWD/build/linux-assets"
output="$PWD/dist/linux"
package="$output/rb-tender-monitor_${version}_${arch}.deb"
stage=$(mktemp -d)
trap 'rm -rf -- "$stage"' EXIT

mkdir -p "$assets/chromium" "$output"
export RB_BUILD_ASSETS="$assets" PLAYWRIGHT_BROWSERS_PATH="$assets/chromium"
printf 'Chromium and notices: https://chromium.googlesource.com/chromium/src/\n' > "$assets/NOTICE.txt"
"$python" -m playwright install chromium --only-shell
"$python" -m PyInstaller --noconfirm --distpath "$output" --workpath build/pyinstaller-linux build_scripts/build_exe.spec

install -d "$stage/DEBIAN" "$stage/opt/rb-tender-monitor" "$stage/usr/bin" "$stage/usr/share/applications"
cp -a "$output/RBTenderMonitor/." "$stage/opt/rb-tender-monitor/"
ln -s /opt/rb-tender-monitor/RBTenderMonitor "$stage/usr/bin/rb-tender-monitor"
cat > "$stage/usr/share/applications/rb-tender-monitor.desktop" <<'EOF'
[Desktop Entry]
Type=Application
Name=RB Tender Monitor
Comment=Мониторинг закупок и исследование рынка
Exec=/usr/bin/rb-tender-monitor
Icon=folder
Terminal=false
Categories=Office;
EOF
cat > "$stage/DEBIAN/control" <<EOF
Package: rb-tender-monitor
Version: $version
Architecture: $arch
Maintainer: RB Tender Monitor <33785411+Morichill@users.noreply.github.com>
Depends: libc6 (>= 2.39), libstdc++6, libatomic1, libasound2t64, libatk1.0-0t64, libatk-bridge2.0-0t64, libatspi2.0-0t64, libcups2t64, libdbus-1-3, libdrm2, libgbm1, libglib2.0-0t64, libnspr4, libnss3, libx11-6, libxcb1, libxcomposite1, libxdamage1, libxext6, libxfixes3, libxkbcommon0, libxrandr2, libfontconfig1, libfreetype6, libxkbcommon-x11-0, libxcb-cursor0, libxcb-icccm4, libxcb-keysyms1, libxcb-render-util0, libxcb-shape0, libxcb-xinerama0, libxcb-xkb1, libegl1, libgl1, fonts-dejavu-core, libarchive-tools, tesseract-ocr, tesseract-ocr-rus, tesseract-ocr-eng
Section: office
Priority: optional
Description: Public procurement desktop application
 Monitor tenders, prepare bids, and collect market price evidence.
EOF
dpkg-deb --root-owner-group -Zgzip -z3 --build "$stage" "$package"
sha256sum "$package"
