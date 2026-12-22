# Resume backup after reviewing a recovered Docker disk

## Summary

Allow the existing local operator to resume backup after inspecting a
specific Docker disconnect. Preserve kernel evidence and the clean boot path.

## Classification

Maintenance of the local Platform recovery procedure.

## Root Cause

The runner treated every recorded disk error as a current failure even
after journal recovery. Retrying read the same historical errors each time.

## Ownership

Platform owns the operator procedure, private runner and scheduled capture.

## Source Changes

Require the recovered filesystem, tools image, clean error counters and
an explicit decision for the exact boot and fault list. Keep storage
cleanup on the strict check. No new account, credential or host permission.

## Artifact And Deployment Evidence

Use the [operator procedure](../../runbooks/automatic-checkpoints.md)
and [local recovery review](https://github.com/mfshaf7/security-architecture/blob/main/docs/reviews/components/2026-12-15-local-recovery-checkpoints.md).
Install from the reviewed merge only after its corresponding security review.

## Live Verification

The previous working files and data restored on both drives. Confirm
that unreviewed faults still block. Verify a fresh pair by restoring
each copy and check the next timer run.

## Follow-Up

If validation fails, keep the last verified copies, remove the decision
between jobs and reinstall the previously reviewed runner.
