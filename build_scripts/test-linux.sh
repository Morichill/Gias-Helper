#!/usr/bin/env bash
set -euo pipefail

package=$(realpath "${1:?Pass the .deb package}")
report=$(realpath -m "${2:?Pass a report directory}")
mkdir -p "$report"
work=$(mktemp -d)
cleanup() {
    if test -f "$work/data/desktop.log"; then
        cp "$work/data/desktop.log" "$report/desktop.log"
    fi
    sudo dpkg --purge rb-tender-monitor || true
    rm -rf -- "$work"
}
trap cleanup EXIT

sudo apt-get install -y --no-install-recommends "$package" | tee "$report/install.log"
desktop=/usr/share/applications/rb-tender-monitor.desktop
test -x /usr/bin/rb-tender-monitor && test -f "$desktop"
test "$(dpkg-deb -f "$package" Architecture)" = "$(dpkg --print-architecture)"
export RB_TENDER_HOME="$work/data"
export PLAYWRIGHT_BROWSERS_PATH="$work/empty-browser-cache"
export QT_QPA_PLATFORM=xcb
if ! timeout 360 xvfb-run -a /usr/bin/rb-tender-monitor --smoke-test "$report/runtime.json"; then
    test ! -f "$report/runtime.json" || cat "$report/runtime.json"
    test ! -f "$work/data/desktop.log" || cat "$work/data/desktop.log"
    exit 1
fi
python3 - "$report/runtime.json" <<'PY'
import json
import sys
from pathlib import Path

r = json.loads(Path(sys.argv[1]).read_text())
assert r["frozen"] and r["chromium"] and r["seller"] and r["buyer"] and r["portfolio"]
assert r["purchase_spec"] and r["procurement_price"]
assert r["tabs"] == 7 and r["schema"] == "0005" and "ЗАКУПК" in r["ocr"].upper()
PY
timeout 70 xvfb-run -a dbus-run-session -- bash -c '
    set -e
    gio launch "$1"
    window=$(timeout 45 xdotool search --sync --onlyvisible --name "^RB Tender Monitor$" | head -n 1)
    test -n "$window"
' bash "$desktop"
sudo apt-get purge -y rb-tender-monitor | tee "$report/uninstall.log"
test ! -e /usr/bin/rb-tender-monitor && test ! -e "$desktop"
test ! -e /opt/rb-tender-monitor/RBTenderMonitor
sha256sum "$package" > "$report/sha256.txt"
printf 'installation=passed\ndesktop_launch=passed\nchromium=passed\nuninstall=passed\narchitecture=%s\n' \
    "$(dpkg --print-architecture)" > "$report/results.txt"
