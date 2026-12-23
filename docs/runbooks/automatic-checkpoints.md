# Automatic Platform checkpoints

This is an opt-in recovery procedure for the single-operator Windows and
WSL installation. Open `START-HERE.html` in the recovery root on either
drive. The page is local and self-contained. It shows the last check,
most recent verified snapshots on that drive and source check time. A
report older than five minutes shows a warning. Reopen it after a job.
Check `System/Logs/AUTOMATIC-STATUS.txt` for both drives and any errors.
If a drive is missing, its last report cannot update.

Keep the recovery root together for an offline copy. Use `Backups/Manual`
for dated checkpoints and `Backups/Recovery-Keys` for the encrypted recovery
envelope. `Backups/Automatic` is a Restic repository. Never remove individual
packs, locks, indexes or snapshots in Explorer. Manual checkpoints stay
outside rotation. The optional `Archive` folder holds historical material
on older installations. The timer never creates or removes it. Once the
folder is retired, the overview links to recovery tools in its place.

Before retiring an old set, verify current restores, unpublished work,
and the independent recovery keys. Keep unique keys and essential recovery
records outside the retiring folder. Remove only the approved dated sets.
Update local instructions and checksums and verify both reports again.

Verify the static file list from the
root with `sha256sum -c System/Checksums/SHA256SUMS`. Compare it with a
trusted copy. The changing status, page and Restic repository have separate
checks. See `Recovery-Tools/RESTORE.txt` for installation-specific steps.

Older installations keep their original status location and store names
until migrated. Pause the timer, let the active writer finish and exclude
manual invocations with the existing lock before moving a store. Record
the original config, move each entire repository on the same volume and
update both paths in the private inventory without changing the repository
identities. Create the folders above including System/Logs, update the
manual key lookup and verify both drives. Keep the move list for rollback.
Restore the old paths and inventory together if verification fails.
After a successful move confirm the timer and a verified capture.

## What runs

A user timer wakes once a minute after a five-minute startup grace period.
A lock serializes all operations. Under normal operating conditions the targets are

- Check working files every 15 minutes. Save each enrolled main checkout,
  linked worktrees and the enrolled parked directories, with Git history,
  index patch, nonignored untracked files, symlinks and deletion records.
  Skip publication on an unchanged working set. Ignored data and unsaved
  editor buffers are outside the source backup.
- Recheck enrolled GitHub main branches every five minutes and queue local
  main and origin/main updates via reference-transaction hooks. Group nearby
  changes after at least a minute of quiet. A snapshot lists all observed
  revisions. A quiet period does not certify a cross-repository release.
- Capture PostgreSQL custom dumps and associated file stores hourly. Include
  the reviewed host state, active session files and runtime records. Capture
  source, operational data, host bootstrap and Vault Raft snapshot daily.
  Each service has its own capture time. Include only configured live local
  volumes. Keep inactive historical volume evidence in the manual checkpoint.
- The Platform Make targets for devint up, restore, reset and Console activation
  request checkpoints around a successful operation when installed. Cold
  recovery lacks a running baseline. Leave it free to start and capture after
  readiness. When the timer first sees a changed, ready deployment, it
  gives the completion hook two minutes to capture it. If that hook never
  completes, the timer takes over on its next eligible check. Direct external
  deployment and migration commands do not inherit Make hooks.
- A newly verified after-deployment pair can notify the opt-in
  [development storage service](dev-storage.md) once the backup lock is free.
  Only that event can request automatic retirement of old Console builds.
  The service never manages backup retention. A notification failure leaves
  the verified backup intact. A pending mirror cannot trigger this operation.
- The runner removes its own temporary exports on exit. Review interrupted
  staging directories privately. They may contain plaintext recovery data.
  Never release them to the development storage service.
- For a coordinated merge, run the installed runner with `before-merge` once
  before the first PR, then `merge` after the final confirmed main update.
  For migrations outside Make use `before-deploy` and `after-deploy` around
  the operation. A remote merge can occur between polls. It cannot be
  intercepted before it happens by an offline workstation.

### Volume capture on Linux

The runner checks the entire enrollment against bound volumes first. It
asks the installed Linux recovery worker to run the read-only archive command once for the named
directories, in order. The operator process splits the compressed stream
in private scratch space. Each volume still has its own archive with the
same filename and relative paths. Keep space for the temporary stream
alongside the archives. The command has a total time budget of three
minutes per enrolled volume.

Only the Windows free-memory check remains a Windows process during hourly
capture. Full and deployment captures also export the scheduled task.
These calls are distinct from Windows drive I/O, remote and database requests.

At installation, verify the enrolled namespace and claim pairs against the
bound volumes. First commission the [local recovery socket](../../products/governance-operations-console/runbooks/operate-complete-runtime.md#automatic-artifact-integrity-and-recovery).
The explicit enrollment command uses the existing Windows administrator
path to pin exact local volume identities. The runtime client sends only a
digest of the ordered list. The root worker independently checks current
bindings and refuses changes, symlinks or mount roots. A missing or different
enrollment stops the export. Inspect `platform-recovery.socket` and compare
each bound volume with the approved inventory. After an authorized storage
change, stop the timer, wait for writers, retain the former root-owned
`volumes.json` outside the installation directory and enroll the reviewed
set again. Verify both stores before resuming normal operation. Restore
the former enrollment only if its bindings still match.

A missing volume, unsafe member, interrupted transfer or failed archive
check stops publication of that capture. Check enrollment, host health
and free space before retrying. Keep the last verified pair. For rollback,
reinstall the previous reviewed runner from its matching approved checkout
and verify a new full checkpoint on both drives. Recovery uses the same
individual archives across versions.

## Prerequisites and installation

Use a trusted reviewed checkout and the original unprivileged Linux account.
Python 3.12, Git, gh, Restic 0.16.4 or compatible, Vault, kubectl, WSL
interop, GnuPG, jq and the existing Platform operator access are required.
Never deliver a new service token to this job. Preserve and independently
verify the portable key envelope and record the password separately.

The private state directory is
`~/.local/state/platform-core-recovery/automatic` with mode 0700. Keep
`config.json` and the existing archive passphrase file owner-only.
Create the recovery folders described above on both drives. Provision each empty Restic store once using the same archive password,
separate repository keys and shared chunker parameters. Use `restic init`
on the primary and `init --from-repo PRIMARY --copy-chunker-params`
on the mirror with both password-file options. Never initialize over an
existing repository. Verify both repository config hashes against the
trusted installation inventory. The full snapshot includes host/startup/config.json.
It identifies the two absolute store paths in primary-first order, their
config hashes, key path, Windows profile, distro, workspace, enrolled remote
URLs, parked directory, runtime root, expected databases and namespace/claim
pairs. Reconcile these with the new host before installation. Adding an owner,
changing a remote or changing storage requires inventory review.

From the owner checkout run

```sh
python3 -I scripts/platform_checkpoint.py enroll-volumes
python3 -I scripts/platform_checkpoint.py install
state="$HOME/.local/state/platform-core-recovery/automatic"
python3 -I "$state/runner.py" full
systemctl --user list-timers platform-checkpoint.timer
journalctl --user -u platform-checkpoint.service -n 30
```

The installer refuses custom hooks. It places a private copy of the runner
outside the source tree. Reinstall after a reviewed upgrade. No secrets
belong in Git. The current operator uses the installed Linux socket
for read-only volume exports and existing local API credentials for
logical dumps and Vault snapshots. Keep the private staging area on trusted
storage. Vault access can expire. Reauthenticate locally if the report
requests it. A kernel fault or memory pressure pauses backup work. Check
the host before retrying. Do not clear real error evidence to force a run.

### Resume after a Docker Desktop disk disconnect

Only use this procedure after inspecting a Docker update or restart on
WSL. Check the kernel log, the affected devices, the Docker engine,
the workspace filesystem and both encrypted stores. Confirm the workspace
uses a separate volume. Verify the previous backups by restoring them
in isolation. Leave the job paused if a device is unhealthy, a write
is still failing or the cause is uncertain. Do not clear the kernel log.

1. Run `python3 -I "$state/runner.py" review-docker-recovery`.
   This read-only check prints a reference only for a recognized disconnect
   with a completed journal recovery and a restored Docker tools image.
2. After reviewing the evidence, run
   `python3 -I "$state/runner.py" resume-docker-recovery REFERENCE`
   with that exact reference. Never feed the first command straight into
   the second. Neither command creates a backup.
3. Run `python3 -I "$state/runner.py" full`. Check the two verified
   snapshot IDs, both status reports and the next scheduled run.

The check binds the timestamped errors and recovered devices to the current
boot. The old disk must have disappeared and the same filesystem must have
recovered on its replacement. The tools image must be read-only and all
mounted ext4 error counts must be zero. A different incident, partial log,
missing evidence or new fault stops the job. If the evidence no longer
matches, investigate again. The receipt never authorizes cleanup of
development builds. To withdraw it, remove only the private runner's
`reviewed-docker-recovery` file between jobs. The original fault check
applies again. The timer never grants itself a recovery decision.

## Verification and retention

A pending snapshot keeps its ID until both restores and manifest comparisons
succeed. The next run retries incomplete work. On a new boot the runner
checks both stores before writing. Rotation is limited to recorded, verified
pairs after three full checkpoints, a successful new full checkpoint and a
complete data check of both stores. Missing known snapshots block rotation.
E keeps at least seven daily and four weekly full points, up to 96 recent
work events, 24 recent hourly captures and 12 recent deployment captures,
plus daily representatives. C keeps the last two in each category at
rotation time. The two deployment slots hold the latest verified backup
from before a change and the latest from after a change. Both drives protect
each of these independently. If a change failed they can refer to different
deployments. Unverified snapshots require inspection. Manual checkpoints
are always outside this rule. Copy to separate offline media as well.

## Recover in isolation

Use a trusted Linux system and a fresh encrypted scratch directory. For
the current installation in a Bash shell, set `base` to the Backups folder.
To use the mirror, use its own folder and snapshot IDs. Select an explicit
verified ID from the report. Never pass a password as an argument.

```sh
set -euo pipefail
umask 077
stage=$(mktemp -d "$PWD/restore.XXXXXXXX")
export GPG_TTY=$(tty)
trap 'rm -f -- "$stage/pass"' EXIT
gpg --no-symkey-cache --decrypt "$base/Recovery-Keys/platform-core-portable-keys.json.gpg" |
  jq -er '.archive_passphrase' >"$stage/pass"
export RESTIC_PASSWORD_FILE="$stage/pass" RESTIC_REPOSITORY="$base/Automatic"
restic snapshots
restic check --read-data
restic restore "$id" --verify --target "$stage/saved"
```

Inspect `saved/source/REPO/worktrees.json`. From the trusted platform
checkout rebuild each desired tree into a separate new directory with
`python3 scripts/restore_checkpoint_source.py "$stage/saved/source/REPO" main "$stage/rebuilt"`.
Replace main with the recorded worktree label for unpublished work. Check the
Git diff and staged diff before use. Never execute recovered source on trust.
Use the latest matching data snapshot and its data/inventory.json to restore
each logical dump to an empty database and extract each file archive separately.
Keep workers disconnected. Review permissions, roles, links and attachment
counts. For host/vault.snap follow the [Vault recovery procedure](vault-recovery.md).
Reconcile host paths and credentials instead of overlaying live state.

To roll back automation stop and disable the user timer, wait for the service
to finish, move runner.py aside and retire only the marked notification hooks
and unit files installed by this procedure. Reload the user manager. Preserve
the stores, key material and journal. A previous checkpoint remains usable
without the scheduler.

## Restoring Delivery Intake

The hourly host capture uses SQLite online backup for the private
`delivery-work-session-state/delivery-intake-requests/requests.sqlite` store.
The snapshot contains committed rows, including decisions still being applied.
It excludes transient lock files and live journals. A missing store before
first use is normal. Once the directory exists, damage, unsafe permissions,
a missing database or a prolonged write conflict fails the capture.

Pause submissions and stop the service before restoring. Retain the original
directory privately. Restore the database into a fresh directory owned by the
service user (0700 directory, 0600 file). Never overlay a live journal.
Check that SQLite `PRAGMA quick_check` returns `ok`. Restore source records
and receipts from the same recovery point. The service and OpenProject are
captured separately, so compare any interrupted acceptance with the source
and target receipt before resuming that same request. Do not send a second
handoff. Keep submissions paused if the records disagree.
