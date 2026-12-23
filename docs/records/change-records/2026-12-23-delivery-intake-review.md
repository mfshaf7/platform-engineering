---
security_evidence:
  review_areas: [runtime, delivery]
  reviewed_artifacts:
    - scripts/platform_checkpoint.py
    - scripts/test_platform_checkpoint.py
    - docs/runbooks/automatic-checkpoints.md
  findings: []
  risks: []
  workstreams: [WS-003, WS-005]
---

# Back up committed Delivery Intake decisions

## Summary

- Date: 2026-12-23.
- Classification: operator-approved recovery maintenance outside ART.
- Landing Unit Decision: `feature_single_landing_unit`, `platform-intake-checkpoint-1223`.

## Classification

Extend the local checkpoint runner for a private database under the existing
Delivery work directory. No new destination or credential is required.

## Ownership

Platform owns recovery. The service owns Intake authorization and decisions.

## Root Cause

A file-by-file copy can pair a database with a journal from a different
point in a decision.

## Source Changes

Capture a committed database using SQLite online backup and verify integrity
before publishing the checkpoint. Skip temporary lock state. See the
[restore procedure](../../runbooks/automatic-checkpoints.md).

## Artifact And Deployment Evidence

Install the reviewed checkpoint runner before enabling Intake. Retain its
support if the service rolls back while private requests still exist.

## Live Verification

The concurrent writer test verifies the restored record before and after
commit and rejects corrupt or redirected storage. Verify the installed
runner and recovery stores independently during release.

## Follow-Up

Keep submissions paused during restore until source and target evidence
agree. No backup contents belong in public records.
