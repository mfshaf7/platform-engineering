---
security_evidence:
  review_areas: [runtime, delivery]
  findings: []
  risks: []
  workstreams: [WS-003, WS-005]
---

# Console startup across a disrupted WSL connection

## Summary

- Date: 2026-12-21.
- Short title: Console startup across a disrupted WSL connection
- Classification: operator-authorized Platform recovery maintenance outside ART.
- Landing Unit Decision: `feature_single_landing_unit`, `platform-console-connection-1221`.
- Posture: extend the existing local supervisor and installed checker.

## Classification

Local runtime recovery maintenance. The approved onboarding workflow is unchanged.

## Ownership

Platform owns the startup procedure, local adapter and finite image checker.
Security reviews the exact change before installation. No additional caller,
service, action, network endpoint or host-wide memory setting is admitted.

## Root Cause

An observed Hyper-V socket allocation failed when the Linux guest lacked a
sufficient contiguous block. The relay timed out during final confirmation.
There were also unavailable checks at startup. The old adapter could report
an installation problem for both a failed connection and a lost result. A
service restart could repeat several minutes of work. The evidence does not
establish a single cause for all six unavailable checks or a hardware fault.

## Source Changes

Require the installed helper to wait before taking a lock, opening its state
or inspecting images. Check action, boot, approved bytes and local custody.
A connection lost before permission can reconnect once on inspection or
confirmation. Never repeat repair or retry an uncertain outcome. Reject
inconsistent image evidence and preserve open incidents and controller data.
A bounded request for file cache stays inside the current supervisor unit.
Image admission, readiness, the once-per-boot verification guard and the
operation deadline remain in force.

## Artifact And Deployment Evidence

The [primary procedure and diagram](../../../products/governance-operations-console/runbooks/operate-complete-runtime.md#automatic-artifact-integrity-and-recovery)
cover deliberate installation, failure handling and rollback. Local tests cover
disconnection on each side of permission, process stalls, ownership changes,
invalid evidence, genuine mismatch reports in test data, interrupted recovery
and consumer readiness. A nonprivileged Windows-to-WSL pipe exercise checked
normal release, early disconnect and lost reply without touching running images.

## Live Verification

After exact source and Security acceptance, compare both installed helper
copies, activate through the retained supervisor and verify image confirmation,
owner readiness, scheduled renewal and Console reads. Keep the receipts in
private operational storage. An activation on a running host cannot establish
a successful Windows cold boot.

## Follow-Up

Retain incident state across rollback. Check the next actual login separately.
