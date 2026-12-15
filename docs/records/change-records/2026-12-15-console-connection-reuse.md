# Reuse Console connections and restore workstation fragmentation protection

## Summary

Reduce avoidable connection churn and enable bounded WSL memory recovery.

## Classification

Local workstation maintenance for the existing access path, outside ART.

## Root Cause

The standalone frontend closed idle connections before the next visible
status refresh. Repeated Windows connections exposed order-7 failures when
the WSL Hyper-V transport could not obtain a contiguous buffer. Local traces
linked Console traffic to recurring socket creation. The failed allocations
themselves did not identify a process.

## Ownership

Platform maintenance for the existing standalone launcher and opt-in WSL
host role.

## Source Changes

The server keeps an idle connection for 65 seconds, checks its
launch setting and retains per-request authorization. The host check restores
only two zero-valued VM settings on a WSL Docker Desktop installation. It
uses the existing system manager with fixed commands. No user input, network
listener, Docker API, credential or new privilege delegation is involved.
The architecture and approved access paths are unchanged.

## Artifact And Deployment Evidence

The operating proof uses the existing standalone build and Docker Desktop.
Only the Platform launcher, its checks and the host provisioning role
change. The reviewed Security pair identifies the installed revisions.

## Live Verification

Local comparison used a verified standalone artifact. Six Windows requests
at 15-second intervals returned live responses on one connection. The old
server closed after six idle seconds.

The first installed check exposed a short read. The shell read one byte
from a kernel file and exited before checking either setting. The corrected
unit reads each value in full. The regression test failed with the original
command and passed against both real kernel files without writing to them.
The isolated tests still cover zero, nonzero and repeated checks.

## Follow-Up

Check post-install behavior separately,
including next-boot and Docker reattachment. Memory fragmentation can recur.
See the [launch procedure](../../../products/governance-operations-console/runbooks/operate-complete-runtime.md#console-connection-reuse-on-windows)
and [host opt-in and rollback](../../runbooks/bootstrap-wsl-distro.md#docker-desktop-and-wsl-memory-fragmentation).
Restore the reviewed source pair and disable the host check independently.
The [Security review](https://github.com/mfshaf7/security-architecture/blob/main/docs/reviews/components/2026-12-15-console-connection-reuse.md)
must cover the exact merged Platform tree before local adoption.
