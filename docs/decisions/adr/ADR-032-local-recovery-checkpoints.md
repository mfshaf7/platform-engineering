# ADR-032 Local recovery checkpoints

## Status

Accepted for operator-local recovery.

## Context

After disk failure, source history alone could not reconstruct unpublished
changes, service databases or the installation's configuration. The machine
has two local disks and limited memory during cold startup.

## Decision

Extend platform recovery with an opt-in user timer, authenticated encrypted
Restic snapshots on two independently initialized stores, a private local
journal and bounded confirmation of local and upstream branch changes. Run
one writer at a time. Archive only enrolled sources, file stores and logical
databases. Stage and compare a restore on each disk before recording success.
Protect the prior manual recovery sets outside automatic retention.

## Consequences

The operator must protect the portable envelope separately and check for
expired credentials. A local mirror cannot survive loss of the PC. Recovery
of a live multi-service system requires reconciliation of capture times.
No stage or production rollout is included. See the
[operator procedure](../../runbooks/automatic-checkpoints.md).

## Alternatives Considered

A live directory sync propagates deletion. Recurring disk images consume
more space than the recovery drive has available. Raw copying a running
PostgreSQL volume cannot substitute for consistent logical dumps.
