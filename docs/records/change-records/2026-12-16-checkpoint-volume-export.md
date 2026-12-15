# Export enrolled recovery volumes in one WSL call

## Summary

Reduce Windows process launches during automatic checkpoints while
preserving a separate restore archive for each enrolled volume.

## Classification

Platform maintenance for the existing single-operator recovery procedure.

## Root Cause

The backup loop launched WSL for every volume. Each launch needed a fresh
host bridge even though the command, authorization and destination were
the same. The number of launches grew with enrollment. The observed
allocation warnings alone cannot identify which process triggered them.

## Ownership

Platform owns the checkpoint runner and its installation instructions.

## Source Changes

Validate the whole volume plan first. Run the existing read-only tar
executable with the enrolled roots only. Split and check the stream under
the operator account. Retain the exclusions, encryption, verification and
retention rules. No new identity, listener, dependency or host permission.

## Artifact And Deployment Evidence

Use the [checkpoint procedure](../../runbooks/automatic-checkpoints.md)
and the existing [Security review](https://github.com/mfshaf7/security-architecture/blob/main/docs/reviews/components/2026-12-15-local-recovery-checkpoints.md).
Adoption requires the exact merged Platform tree and its matching approval.

## Live Verification

Compare individual archives against the prior exporter, restore each
independently and exercise invalid enrollment and interrupted transfers.
Check a read-only capture of the installed volumes. After installation,
verify both stores and confirm the timer and the running Console.

## Follow-Up

Use the rollback procedure in the runbook if capture or restore fails.
A single transfer failure still requires a fresh volume capture. This
change does not eliminate host memory fragmentation.
