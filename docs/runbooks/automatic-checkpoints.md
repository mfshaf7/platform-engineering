# Automatic Platform checkpoints

This is an opt-in recovery procedure for the single-operator Windows and
WSL installation. Start at `Backups/AUTOMATIC-STATUS.txt` on either drive.
Compare the time of the last successful check with the current time.
`05-Automatic` is a Restic repository. Never remove individual packs,
locks, indexes or snapshots in Explorer. The manual checkpoint,
portable envelope and historical images remain outside rotation.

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
- For a coordinated merge, run the installed runner with `before-merge` once
  before the first PR, then `merge` after the final confirmed main update.
  For migrations outside Make use `before-deploy` and `after-deploy` around
  the operation. A remote merge can occur between polls. It cannot be
  intercepted before it happens by an offline workstation.

## Prerequisites and installation

Use a trusted reviewed checkout and the original unprivileged Linux account.
Python 3.12, Git, gh, Restic 0.16.4 or compatible, Vault, kubectl, WSL
interop, GnuPG, jq and the existing Platform operator access are required.
Never deliver a new service token to this job. Preserve and independently
verify the portable key envelope and record the password separately.

The private state directory is
`~/.local/state/platform-core-recovery/automatic` with mode 0700. Keep
`config.json` and the existing archive passphrase file owner-only.
Provision each empty Restic store once using the same archive password,
separate repository keys and shared chunker parameters. Use `restic init`
on the primary and `init --from-repo PRIMARY --copy-chunker-params`
on the mirror with both password-file options. Never initialize over an
existing repository. Verify both repository config hashes against the
trusted installation inventory. The full snapshot includes startup/config.json.
It identifies the two absolute store paths in primary-first order, their
config hashes, key path, Windows profile, distro, workspace, enrolled remote
URLs, parked directory, runtime root, expected databases and namespace/claim
pairs. Reconcile these with the new host before installation. Adding an owner,
changing a remote or changing storage requires inventory review.

From the owner checkout run

```sh
python3 -I scripts/platform_checkpoint.py install
state="$HOME/.local/state/platform-core-recovery/automatic"
python3 -I "$state/runner.py" full
systemctl --user list-timers platform-checkpoint.timer
journalctl --user -u platform-checkpoint.service -n 30
```

The installer refuses custom hooks. It places a private copy of the runner
outside the source tree. Reinstall after a reviewed upgrade. No secrets
belong in Git. The current WSL operator uses the existing Windows interop
path for read-only volume exports and existing local API credentials for
logical dumps and Vault snapshots. Keep the private staging area on trusted
storage. Vault access can expire. Reauthenticate locally if the report
requests it. A kernel fault or memory pressure pauses backup work. Check
the host before retrying. Do not clear real error evidence to force a run.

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
gpg --no-symkey-cache --decrypt "$base/02-Recovery-keys/platform-core-portable-keys.json.gpg" |
  jq -er '.archive_passphrase' >"$stage/pass"
trap 'unlink "$stage/pass"' EXIT
export RESTIC_PASSWORD_FILE="$stage/pass" RESTIC_REPOSITORY="$base/05-Automatic"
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
counts. Follow [Vault recovery](vault-recovery.md) for host/vault.snap.
Reconcile host paths and credentials instead of overlaying live state.

To roll back automation stop and disable the user timer, wait for the service
to finish, move runner.py aside and retire only the marked notification hooks
and unit files installed by this procedure. Reload the user manager. Preserve
the stores, key material and journal. A previous checkpoint remains usable
without the scheduler.
