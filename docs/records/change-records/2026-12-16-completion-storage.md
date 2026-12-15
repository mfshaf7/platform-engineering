# Retire development storage at verified completion

## Summary

Connect Console build retirement to a verified deployment checkpoint.
Keep scratch release and Kubernetes cache removal under explicit operator
control. Leave Docker resources to Docker.

## Classification

Platform maintenance on the existing local development installation.

## Ownership

Platform owns the checkpoint runner, storage service and image helper.
The [storage runbook](../../runbooks/dev-storage.md) describes installation,
operator review, deferral and rollback. The [checkpoint runbook](../../runbooks/automatic-checkpoints.md)
describes backup verification and recovery.

## Root Cause

A periodic sweep cannot prove a job has finished. A previous Git revision
can differ from the previous serving build. Removing a resource after
an uncertain result can affect a replacement at the same path.

## Source Changes

Notify the installed service after releasing the backup lock following a
verified deployment. Track the serving and rollback builds and verify
identity before retirement. Preserve unknown or changed builds and
unresolved attempts. Require an exact scratch release or reviewed cache
batch for manual removal. Retire the previous timer.

## Artifact And Deployment Evidence

Review the [development storage assessment](https://github.com/mfshaf7/security-architecture/blob/main/docs/reviews/components/2026-12-15-development-storage.md)
and exact source bindings before adoption. Preserve the existing checkpoint
stores, access controls, offline pins and recovery evidence. Upgrade the
checkpoint runner and storage helpers together. Keep storage disabled on
rollback until the accepted pair is verified.

## Live Verification

Local tests exercise deployment identity, rollback, elapsed retention,
retry, protected resources, archive export and notification. Verify the
installed copies, service result, encrypted checkpoints and first serving
baseline after adoption. Exercise destructive cases only on isolated data.

## Follow-Up

Review deferred jobs using the named lock or retained attempt evidence.
Keep the old storage timer disabled and the backup timer active.
