---
security_evidence:
  review_areas: [identity, secrets, delivery, runtime]
  reviewed_artifacts:
    - products/governance-operations-console/runbooks/operate-complete-runtime.md
    - products/governance-operations-console/scripts/console_complete_runtime.py
    - products/governance-operations-console/scripts/console_cross_domain_activation.py
    - products/governance-operations-console/scripts/console_repository_connections.py
    - products/governance-operations-console/scripts/test_console_complete_runtime.py
    - products/governance-operations-console/scripts/test_console_cross_domain_activation.py
    - products/governance-operations-console/scripts/test_console_repository_connections.py
  findings: []
  risks: []
  workstreams: [WS-003, WS-005]
  notes: Security review 547 restricts archive and restore to one selected disposable repository in dev-integration. The final release review and installed verification are separate.
---

# Local repository lifecycle composition and credential renewal

## Summary

Check the selected organization, installation, single repository and exact
permissions before supplying the dedicated credential. The operator retains the final decision.

## Classification

Repository Control maintenance for the local single-operator installation.

## Ownership

Platform owns runtime composition, credential delivery and renewal.
The control fabric evaluates registered dependencies. Security owns the
source authorization and the separate decision on the exact release.

## Root Cause

The composed installation had no independently approved archive connection or matching release check.
On the first startup, Platform also derived the history setting from folders
before the approved workflow service created them. Readiness recomputed a
different value after startup and rejected the running service.

## Source Changes

Check the selected organization, installation, single repository and exact
permissions before supplying the dedicated credential. Require matching
source reviews and the exact accepted release before enabling both services.
Keep renewal on the existing account path and preserve the history mount.
Use stable history settings for the approved writer from the first start,
then verify its actual journal directories. When actions are off, require
existing storage for reads and leave initialization to the writer.

## Artifact And Deployment Evidence

[Security review 547](https://github.com/mfshaf7/security-architecture/blob/37aa36c3f6bf11abb3c0ab42427989aeb1286352/docs/reviews/components/2026-12-21-repository-lifecycle.md)
records the source conditions and the local rehearsal. Bind the merged
revisions, Platform tree and worker image before switching the installation.
Keep deletion, transfers, production and additional targets outside this scope.

## Host Or Runtime Recovery

Remove the write bindings before reverting the deployment. Retain request
history and receipts. Recheck provider state and the previous deployment.
Never substitute a provisioning token or reset storage to recover access.

## Live Verification

The first activation failed its final history check after the workflow service
initialized its empty store. A regression test reproduced the mismatch.
Verify access scope, registration and
provider state. Through the Console, archive only the designated disposable
repository and restore it. Check both receipts and the final writable state.

## Follow-Up

Keep the installed verification in the walkthrough evidence. Stop on a
mismatch and reconcile provider state before retrying any interrupted action.
