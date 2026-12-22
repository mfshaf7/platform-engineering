---
security_evidence:
  review_areas: [runtime, delivery]
  findings: []
  risks: []
  workstreams: [WS-003, WS-005]
---

# Scheduled Console integrity verification

## Summary

- Date: 2026-12-22.
- Short title: Scheduled Console integrity verification
- Classification: operator-authorized Platform recovery maintenance outside ART.
- Landing Unit Decision: `feature_single_landing_unit`, `platform-ownership-1222`.
- Posture: extend the existing local verification procedure.

## Classification

Local runtime maintenance. The scheduled service keeps its isolation.

## Ownership

Platform owns the maintenance timer, preflight and recovery journal. Security
reviews the exact change before activation. The privileged checker, image
policy, approval boundaries and credential handling stay unchanged.

## Root Cause

A temporary readiness failure during maintenance led the credential service
to inspect the installation. Its private user namespace hid the owner of all
three objects. The old preflight treated that view as proof of unsafe ownership
and recorded a persistent block. A healthy timer run skipped the inspection,
so it could succeed while a later startup still stopped. Comparing the same
device, inode, mode and bytes from the host and the isolated service reproduced
the difference. WSL connection availability is an independent concern.

## Source Changes

When the service can only see its own account, use its existing unprivileged
user manager to read the owner and identity of the three fixed objects.
Require root ownership of exactly the same objects. Reject missing, reordered,
substituted or ambiguous evidence before opening the privileged connection.
Retain type, mode and digest checks, the separate helper verification,
one-scan limit, lock checks, journal and readiness requirements.

## Artifact And Deployment Evidence

The [operator procedure and diagram](../../../products/governance-operations-console/runbooks/operate-complete-runtime.md#automatic-artifact-integrity-and-recovery)
cover the checks and rollback. Regression tests drive scheduled maintenance
through two unready observations and a healthy observation. Negative cases
cover ownership, identity, mode, stale bytes, links and a failed host query.

## Live Verification

An isolated user unit with private temporary storage and no new privileges
accepted the reviewed installation and refused user-owned copies. A temporary
journal and simulated checker exercised the readiness transition without
restarting services. After activation, verify the installed scheduled copy,
the actual checker, service isolation, normal timer result and live readiness.

## Follow-Up

Keep existing incidents until independently inspected. For rollback, restore
the previous accepted Platform and Security revisions together. Do not clear
the recovery journal or relax file permissions.
