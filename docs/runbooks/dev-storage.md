# Development storage maintenance

Use on the Platform-Core development workstation only. Standalone installations
have no dependency on these tools. The platform operator owns this job.
Keep Git cleanliness, runtime health and disk usage separate in reports.

## Close work at the source

Use a temporary directory for disposable checks. For a check that might survive
an interruption, use a fresh job directory under the private maintenance state.
Keep receipts and diagnosis outside it. After validation and source review,
remove your outputs immediately or explicitly release that job for fallback
collection. Never put credentials, a checkout, unique evidence or unpublished
work there. Empty worktree parents age out after one day.

```bash
state="$HOME/.local/state/platform-maintenance/storage"
mkdir -p -m 700 "$state/scratch"
job=$(mktemp -d "$state/scratch/job-XXXXXXXX")
# Run the check. Export evidence and verify that only disposable outputs remain.
printf '%s' "${job##*/}" > "$job/released"
```

A failed Console build retains its log and source. After diagnosing it, from
the specific private .building-* directory, run
`basename "$PWD" > diagnosed` only when node_modules and .next are disposable.
Both release markers wait 72 hours. Review unexplained failures separately.
Never erase a proof tree because Git ignores it. Close a recovery by verifying
the restored state and both stores, preserving original evidence and keys,
comparing duplicate hashes and retiring redundant working copies manually.
The timer cannot delete backups, data volumes, recovery copies or databases.

## Install and operate

Use the reviewed Platform main and matching Security decision. In WSL, from
the platform-engineering root, generate the initial release exclusions.
Check current and previous release digests and add any offline or explicitly
reserved image or configuration digests to the JSON array. New exclusions can
also be placed in the private state keep.json. Refresh the root pins after
release changes. Never use a stale or unreviewed checkout.

```bash
pinfile=$(mktemp)
python3 -IB scripts/dev_storage.py pins > "$pinfile"
root=/usr/local/lib/platform-engineering/runtime-integrity
sudo install -o root -g root -m 0644 scripts/dev_storage_images.py "$root/"
sudo install -o root -g root -m 0644 "$pinfile" "$root/dev-storage-pins.json"
rm "$pinfile"
python3 -IB scripts/dev_storage.py plan
bash scripts/install_dev_storage.sh
state="$HOME/.local/state/platform-maintenance/storage"
python3 -IB "$state/dev_storage.py" status
systemctl --user list-timers platform-dev-storage.timer
journalctl --user -u platform-dev-storage.service -n 15
```

The plan reads live state and writes a private inventory. Apply one bounded
batch with `python3 -IB "$state/dev_storage.py" apply` after verification.
The user timer checks every half hour after startup. It runs maintenance
daily, on a newly backed-up deployment or while clearing a backlog.
Busy runtime, outstanding changes, unavailable backup stores, low memory or
integrity alarms defer work. Check the journal before retrying. Keep the last
status, private image log and thirty days of maintenance receipts. Review
unrecognised directories and unavailable images manually. Disk free changes
include concurrent system activity. Use df for Linux usage. Compact virtual
disks only offline after separate restart and backup checks.

## Limits and rollback

Preserve the serving build, its known predecessor and any uncertain or active
artifacts. Use the existing manifest validator before removing old builds.
Docker Desktop handles only default builder cache older than seven days with
a weekly 2 GB target. This is a soft budget.

The root-installed helper handles only six named development image families.
It checks stopped and active containers, controllers, revisions, pins, recent
use, public registry manifests and recent builds. Keep the newest two per
family and at least fourteen days after local installation or observed use.
It retires at most six stale identities per pass through the local container
runtime, under the existing recovery lock. A registry manifest proves the
identity is published. It cannot guarantee future access to every layer.
Pin offline dependencies first. Kubernetes retains its own emergency
collection policy. Never remove snapshot directories directly.

Pause with `systemctl --user disable --now platform-dev-storage.timer`.
Wait for a running job to finish. Reinstall the previous accepted version or
leave it disabled. For a retired image, pull the recorded immutable digest
using the existing deployment procedure. Restore the previously accepted
frontend or build it from the reviewed revision. No restore path depends on
temporary caches. Keep the prior runtime and security revisions paired.
