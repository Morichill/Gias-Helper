#!/usr/bin/env bash
set -euo pipefail

setup=$(realpath "$1")
report=$(realpath -m "$2")
scripts=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
mkdir -p "$report"
work=$(mktemp -d)
container="rb-win11-${work##*.}"
image='docker.io/dockurr/windows@sha256:59f8bed19cfd49cf1701debe34f9df6311e61a4e2ae68aa9f41206e2184e31cc'
cleanup() {
    if docker inspect "$container" >/dev/null 2>&1; then
        docker logs "$container" >"$report/vm.log" 2>&1 || true
        docker rm -f "$container" >/dev/null || true
    fi
}
trap cleanup EXIT

df -h "$work"
mkdir "$work/oem" "$work/storage"
chmod 0777 "$report"
cp -- "$setup" "$work/oem/Setup.exe"
sha256sum "$setup" | cut -d ' ' -f 1 > "$work/oem/setup.sha256"
# Windows PowerShell 5.1 needs a BOM for the Russian assertions.
for script in test_installer.ps1 run-clean-windows.ps1; do
    { printf '\357\273\277'; sed '1s/^\xef\xbb\xbf//' "$scripts/$script"; } > "$work/oem/$script"
done
printf '@echo off\r\npowershell.exe -NoProfile -ExecutionPolicy Bypass -File C:\\OEM\\run-clean-windows.ps1\r\n' > "$work/oem/install.bat"

acceleration=(-e KVM=N)
if [[ -c /dev/kvm ]]; then
    acceleration=(--device=/dev/kvm)
fi

# No ports are published, and the VM sees only the test input and evidence directory.
docker run -d --name "$container" --cap-add NET_ADMIN --device=/dev/net/tun \
    "${acceleration[@]}" -e VERSION=11l -e CPU_CORES=4 -e RAM_SIZE=6G \
    -e USERNAME=ReleaseTest -e "PASSWORD=$(openssl rand -hex 18)" \
    --mount "type=bind,src=$work/storage,dst=/storage" \
    --mount "type=bind,src=$work/oem,dst=/oem,readonly" \
    --mount "type=bind,src=$report,dst=/shared" \
    "$image" >/dev/null

deadline=$((SECONDS + 9000))
while [[ ! -f "$report/completed.txt" ]]; do
    if (( SECONDS >= deadline )) || [[ $(docker inspect -f '{{.State.Running}}' "$container") != true ]]; then
        docker logs --tail 60 "$container" >&2
        echo 'The Windows 11 VM did not return a verification result.' >&2
        exit 1
    fi
    sleep 10
done
if [[ $(tr -d '\r\n' < "$report/completed.txt") != passed ]]; then
    cat "$report/failure.txt" >&2
    exit 1
fi
for evidence in preflight.json verification.json runtime.json install.log uninstall.log; do
    test -s "$report/$evidence"
done
