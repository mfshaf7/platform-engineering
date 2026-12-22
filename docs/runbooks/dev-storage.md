# Development storage maintenance

This procedure is for the local Platform-Core development workstation. The
operator can opt in after Platform and Security review. Standalone users do
not need these tools. The normal work close, backup runner and storage
service each have a different responsibility.

| Event | What can be retired | What stays |
| --- | --- | --- |
| Work closes | The session's proven resources through its existing close operation | Other worktrees, uncertain branches, evidence and shared dependencies |
| Test or build exits | Its own temporary outputs | Any unrelated directory, diagnostic record or failed build |
| Both stores verify a new after-deployment checkpoint | Eligible superseded Console builds through the installed service | Serving build, actual previous build, Git parent if present, unknown or changed output |
| Operator reviews one released scratch job | That job only | All siblings and recovery scratch |
| Operator reviews a Kubernetes cache batch | Up to six eligible image identities | Referenced, recent, offline, pinned or ambiguous images and shared layers |
| Docker manages the shared build cache | BuildKit can reclaim cache under its own policy | Platform completion leaves Docker cache, images, containers and volumes alone |

## Install or upgrade

Use the reviewed Platform main and matching Security decision for this
revision. Check the [backup procedure](automatic-checkpoints.md) first.
Upgrade the checkpoint runner as described there. The old storage timer
must stay disabled. Allow active work and backup jobs to finish first.
The previous installation's global apply command could include shared
Docker cache. Do not run that command during transition.

From the Platform root, review the proposed pins against current and
previous releases and all offline dependencies. Add protected configuration
or manifest digests to the JSON array before installing it. Additional
exclusions can also go in the private state file `keep.json`. Review the
root exclusions after release changes. Keep the integrity helper at the
accepted version. The user installation checks that both copies match.

```bash
umask 077
pinfile=$(mktemp)
python3 -IB scripts/dev_storage.py pins > "$pinfile"
# Inspect the array and include any additional offline pins before continuing.
root=/usr/local/lib/platform-engineering/runtime-integrity
sudo install -o root -g root -m 0644 scripts/dev_storage_images.py "$root/"
sudo install -o root -g root -m 0644 "$pinfile" "$root/dev-storage-pins.json"
rm "$pinfile"
bash scripts/install_dev_storage.sh
state="$HOME/.local/state/platform-maintenance/storage"
python3 -IB "$state/dev_storage.py" status
systemctl --user cat platform-dev-storage.service
journalctl --user -u platform-dev-storage.service -n 15
```

The installer retires the recognized storage timer. It leaves the backup
timer in service. A new, verified `after-deploy` pair notifies the installed
v2 service after the backup lock has been released. A failed notification
does not change the backup result. A pending mirror, unaccepted source,
unavailable store, unhealthy host or busy owner prevents retirement.
On lock contention, the service releases its other locks and waits 30 seconds
between up to three attempts. Review the named lock and journal if deferred.
Recheck readiness before retrying a missed notification.

```bash
python3 -IB "$state/dev_storage.py" plan
python3 -IB "$state/dev_storage.py" completed
```

The first verified deployment establishes a serving baseline. Later changes
preserve the actual previous serving build, even across a rollback. A former
rollback must have spent at least 72 hours superseded and match its stored
identity, manifest and bytes. Only a later deployment can trigger automatic
retirement. A duplicate notification cannot advance the window. Expect no
eligible builds at installation. Earlier path-only records do not qualify.

Preserve failed builds, recovery markers and unknown directories for owner
review. Existing diagnostic markers cannot release a build. A pending
removal with an absent directory can reconcile on retry. If the directory
still exists, inspect it before any further action. Keep the private history,
build logs and the original deployment evidence. Never infer ownership
from an ignored Git path, directory age or a free-space target.

## Temporary work

Use an isolated temporary directory with teardown in the creating process.
Use this explicit fallback only for your own disposable export that must
survive a process exit. Store credentials, source, receipts and diagnosis
elsewhere. Review the exact job and preserve unique files first.

```bash
mkdir -p -m 700 "$state/scratch"
job=$(mktemp -d "$state/scratch/job-XXXXXXXX")
# After the check, verify only disposable outputs remain.
printf '%s' "${job##*/}" > "$job/released"
# After 72 hours, use the original job identifier.
python3 -IB "$state/dev_storage.py" plan-job --job "${job##*/}"
python3 -IB "$state/dev_storage.py" remove-job --job "${job##*/}"
```

A hidden path, link, changed contents, visible activity or mount blocks removal.
Process checks cover readable local process handles. They cannot discover
every protected process. Release a job only after its producer has stopped
and never hand it to another process after release.
Interrupted backup staging belongs to recovery and needs private review.
The storage service never searches for old jobs or empty worktree parents.

## Docker Desktop build cache

Projects on this workstation share Docker's default builder. A project
finishing cannot tell us which cache another build will reuse. Leave
collection to [Docker's build cache policy](https://docs.docker.com/build/cache/garbage-collection/).
The local target is **5 GB**. Usage can temporarily exceed that target.
It applies to build cache only. It sets no limit on the Docker virtual disk,
images, volumes or WSL memory.

1. With no builds in progress, check the active engine and default builder
   using the commands below. Save the existing Docker Engine settings
   privately. On Windows the file is `%USERPROFILE%\.docker\daemon.json`.
2. In Docker Desktop, open **Settings → Docker Engine**. For the default
   `docker` driver with no custom policies, set `builder.gc.enabled` to
   `true` and `builder.gc.defaultKeepStorage` to `"5GB"` in the existing
   nested JSON. Preserve unrelated settings. Review any custom policy or
   different driver separately. Skip changes if the running policy matches.
3. Apply only during a maintenance window. A Desktop restart interrupts
   connections. Verify the same engine from Windows and WSL afterward.
   The active builder should report 5 GiB on its retention rules. Check
   the backup status on both drives if the engine restarted.

```text
docker info --format '{{.ID}}'
docker buildx inspect default
docker system df
```

Pausing Platform maintenance does not stop Docker's own collection.
For rollback, restore the previous GC settings (previously `"20GB"` on
this workstation), then repeat the checks. Changing a target cannot
restore previously collected cache. This version of the storage service
never runs a Docker prune.

## Shared Kubernetes images

These manually authorized cleanup commands retain their existing WSL
administration path. The recovery socket never grants image retirement.

Keep offline requirements pinned. Inspect held entries and the private
inventory log before applying a batch. The plan lists preliminary candidates.
The installed helper rechecks the current inventories and public immutable
manifest identity before removal. An operator action recomputes eligibility.

```bash
python3 -IB "$state/dev_storage.py" plan-images
python3 -IB "$state/dev_storage.py" apply-images
```

The helper accepts exclusions only. It checks six admitted image families,
running and stopped workloads, controllers, recovery inventory, incidents,
aliases and recent observations. Keep the newest two eligible builds per
family and at least fourteen days since installation or observed use.
A public registry manifest and matching configuration identify a published
image. Future layer availability still depends on the registry. Kubernetes
retains its own emergency collection policy. Never remove shared blobs,
snapshot directories or data volumes manually.

A timeout may follow a completed removal. Before another write the helper
must establish absence in both the container runtime interface and containerd,
including aliases. A pending attempt makes the next apply reconciliation
only. A missing inventory, conflicting digest or still-present target requires
inspection. Retain the attempt record and private logs. Do not repeat a
removal to clear a timeout.

## Pause and rollback

Create `"$state/pause"` to defer storage work. Wait for any running job.
Keep the backup timer active. Check the last successful result, the service
journal and the 30-day history of maintenance receipts separately. Remove
only the pause file you created after resolving the incident. Roll back
using the previous accepted source and Security pair with storage disabled.
Recover builds from reviewed source and images by immutable digest. Verify
service health independently of Git and disk space. Offline disk compaction
requires a separate restart and backup decision.
