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
for name in dev_storage_images.py runtime_artifact_integrity.py; do
    cmp "scripts/$name" "$root/$name"
done
for kind in service timer; do
    file="$units/platform-dev-storage.$kind"
    test ! -L "$file"
    if test -e "$file"; then grep -qx '# Platform dev storage v1' "$file"; fi
done
for name in platform_checkpoint.py dev_storage_images.py dev_storage.py; do
    install -m 600 "scripts/$name" "$state/$name.next"
    mv -fT "$state/$name.next" "$state/$name"
done
install -m 600 "$root/runtime_artifact_integrity.py" "$state/runtime_artifact_integrity.py"
install -m 600 products/governance-operations-console/scripts/console_frontend_artifact.py "$state/console_frontend_artifact.py"
cat >"$units/platform-dev-storage.service" <<'UNIT'
# Platform dev storage v1
[Unit]
Description=Retire verified development artifacts after backup and runtime checks

[Service]
Type=oneshot
Nice=15
IOSchedulingClass=idle
UMask=0077
MemoryHigh=256M
MemoryMax=512M
TimeoutStartSec=550
Environment=GOMAXPROCS=2
ExecStart=/usr/bin/python3 -IB %h/.local/state/platform-maintenance/storage/dev_storage.py tick
UNIT
cat >"$units/platform-dev-storage.timer" <<'UNIT'
# Platform dev storage v1
[Unit]
Description=Check for pending development cleanup outside startup

[Timer]
OnStartupSec=35min
OnUnitInactiveSec=30min
RandomizedDelaySec=120

[Install]
WantedBy=timers.target
UNIT
systemctl --user daemon-reload
systemctl --user enable --now platform-dev-storage.timer
