#!/bin/bash
# Install from the accepted Platform revision. Root copy is installed independently.
set -euo pipefail
umask 077
cd "$HOME/projects/platform-engineering"
test "$(git branch --show-current)" = main
test -z "$(git status --porcelain)"
test "$(git rev-parse HEAD)" = "$(git rev-parse origin/main)"
root=/usr/local/lib/platform-engineering/runtime-integrity
state=$HOME/.local/state/platform-maintenance/storage
units=$HOME/.config/systemd/user
mkdir -p "$state" "$units"
test "$(realpath "$state")" = "$state"
test -O "$state"
test "$(stat -c %a "$state")" = 700
for name in dev_storage_images.py runtime_artifact_integrity.py; do
    cmp "scripts/$name" "$root/$name"
done
for kind in service timer; do
    file="$units/platform-dev-storage.$kind"
    test ! -L "$file"
    if test -e "$file"; then
        test -f "$file" && test -O "$file" || exit 1
        head -n 1 "$file" | grep -Eq '^# Platform dev storage v[12]$'
    fi
done
# Never reactivate the retired periodic sweep on upgrade.
timer="$units/platform-dev-storage.timer"
if test -f "$timer"; then
    systemctl --user disable --now platform-dev-storage.timer
fi
if systemctl --user is-active --quiet platform-dev-storage.service; then
    echo "Wait for the current maintenance service to finish first" >&2
    exit 1
fi
if test -f "$timer"; then rm "$timer"; fi
for name in platform_checkpoint.py dev_storage_images.py dev_storage.py; do
    install -m 600 "scripts/$name" "$state/$name.next"
    mv -fT "$state/$name.next" "$state/$name"
done
install -m 600 "$root/runtime_artifact_integrity.py" "$state/runtime_artifact_integrity.py"
install -m 600 products/governance-operations-console/scripts/console_frontend_artifact.py "$state/console_frontend_artifact.py"
cat >"$units/platform-dev-storage.service" <<'UNIT'
# Platform dev storage v2
[Unit]
Description=Retire superseded Console builds after a verified deployment

[Service]
Type=oneshot
Nice=15
IOSchedulingClass=idle
UMask=0077
MemoryHigh=256M
MemoryMax=512M
TimeoutStartSec=550
Environment=GOMAXPROCS=2
ExecStart=/usr/bin/python3 -IB %h/.local/state/platform-maintenance/storage/dev_storage.py completed
UNIT
systemctl --user daemon-reload
