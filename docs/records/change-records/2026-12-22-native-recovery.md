---
security_evidence:
  review_areas: [identity, delivery, runtime]
  findings: []
  risks: []
  workstreams: [WS-003, WS-005]
---

# Local recovery and backup transport

## Summary

- Date: 2026-12-22
- Short title: Linux recovery socket
- Classification: Authorized local Platform maintenance outside ART
- Landing Unit Decision: `feature_single_landing_unit`, `platform-native-recovery-1222`

## Classification

Extend local runtime composition and recovery. The deployment remains single operator.

## Ownership

Platform owns the [socket and installer](../../decisions/adr/ADR-033-local-recovery-socket.md).
Require [Security review](https://github.com/mfshaf7/security-architecture/blob/main/docs/reviews/components/2026-12-22-native-recovery.md)
of the merged revision before installation.

## Root Cause

Two startup attempts lost both connections before the installed checker
received permission. Backup also lost Windows access. Kernel allocation
warnings coincided with these failures. Earlier successful confirmation
copied prior failure details into the current record.

## Source Changes

Use fixed Linux operations for verification, recovery and enrolled exports.
Bound retries before permission. Keep replacement and lost-result guards.
Separate earlier findings from current health. Keep Windows host checks.

## Artifact And Deployment Evidence

The [startup procedure](../../../products/governance-operations-console/runbooks/operate-complete-runtime.md)
and [checkpoint instructions](../../runbooks/automatic-checkpoints.md) cover
commissioning. Tests exercise connection interruption, once-only execution,
refused peers, altered bindings, truncated exports, history and live-state guards.

## Live Verification

Verify the installed socket, direct and isolated checks, exact approved sources,
scheduled credentials, active consumers and independent reads from both backup
stores. The local installation keeps operating receipts separately.

## Follow-Up

Keep the prior version available for paired rollback. Check the next actual
login separately. Never erase an unresolved incident to force startup.
