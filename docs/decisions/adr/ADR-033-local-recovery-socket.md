# Local recovery on Linux

## Status

Approved design for the single-operator development installation.
Exact source review and installation checks are required before use.

## Context

Windows connections sometimes fail before a Linux operation starts.
Image verification and enrolled volume export both run entirely in Linux.
The earlier protection stopped after one reconnection, even before dispatch.

## Decision

Extend [artifact recovery](ADR-031-bounded-local-artifact-recovery.md) and
[backup](ADR-032-local-recovery-checkpoints.md) with one systemd socket.
Linux starts a worker only when needed. The socket is local to the host.
The enrolled operator UID can request these operations independently of
the Console. Treat processes under that account as trusted by the installation.

```mermaid
flowchart LR
    A[Console supervisor] -->|Check, repair or confirm| S[Linux socket]
    B[Backup] -->|Digest of enrolled bindings| S
    S --> U{Enrolled operator and fixed request?}
    U -->|No| R[Refuse]
    U -->|Image| H[Verify identity and wait for permission]
    H --> I[Existing locked image checker]
    U -->|Backup| V[Match installed list and live bindings]
    V --> T[Stream approved volumes once]
    T --> C[Verify archives and both stores]
    B --> W[Windows memory and scheduled task checks]
```

Preserve existing locks and repair admission. No new TCP listener, shell,
generic root execution, user paths, cleanup authority or automatic installer.
The trust boundary includes the root-owned installation, system manager,
cluster inventory and local operator. Installation alone can enlist bindings.
The existing independent backup lock serializes backup writers. Retain the
separate Windows host checks, automatic credential checks and manual image
retirement procedure.

## Consequences

Linux checks avoid a round trip through Windows. The host still requires
working Windows access for setup and complete backups. The worker has root
privileges and must remain limited to the approved operations. This design
does not provide isolation between processes sharing the operator account.

## Alternatives Considered

Repeated Windows launches still require a new Hyper-V connection. General
passwordless privilege would grant wider access than the fixed operations.
The existing user services retain their isolation and no new privileges.

## Rollback

Keep the last verified pair of backups. Wait for active work to finish.
Disable the socket, restore the prior accepted Platform and Security pair,
reinstall their checker, backup and storage scripts, and verify the previous
workflow. Preserve root and user incident state and volume enrollment.
See the [operator procedure](../../../products/governance-operations-console/runbooks/operate-complete-runtime.md#automatic-artifact-integrity-and-recovery)
and [change record](../../records/change-records/2026-12-22-native-recovery.md).
