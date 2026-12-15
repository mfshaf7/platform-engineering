# Restore monitoring routes after the shared stack rename

## Summary

Restore the intended Grafana port assignments and authenticated Prometheus
and Alertmanager routes in the local stage and prod namespaces. Keep both
monitoring stacks suspended during recovery.

## Classification

Shared Platform routing repair following the April migration, outside an
accepted initiative. The operator approved correcting both conflicts. The
source and rollback unit is `platform-monitoring-routes-1215`.

## Ownership

Platform Engineering owns the chart values, operator proxy and recovery.
[ADR-015](../../decisions/adr/ADR-015-platform-observability-baseline-and-overlay-model.md)
defines the existing shared baseline. This repair keeps the same accounts,
ports, credentials, authentication, access boundaries and GitOps authority.

## Root Cause

The rename in #153 left the old Services holding Grafana ports 32081 and
32080. Kubernetes rejected both new Services. The chart also shortens the
baseline name to 26 characters before adding the Prometheus and Alertmanager
suffixes. Both proxy manifests used the full name. The paused proxies
still referenced legacy targets. Earlier checks covered labels and catalog
entries without resolving upstream names against chart output.

## Source Changes

Correct both proxy ConfigMaps and compare their upstreams and published
ports with the pinned Helm render and the operator catalog in `make validate`.
Grafana retains the full release name. No chart or image upgrade is involved.

## Artifact And Deployment Evidence

The approved baseline uses kube-prometheus-stack 58.2.2. Its OCI manifest is
`sha256:97a1b4837ef0b9702478325a29dad93e569ecfd2ce582d8d8507822e7d03d895`.
The PR identifies the reviewed source revision. The host recovery evidence
records the actual port holders and resource versions separately.

## Live Verification

Before the handover, both namespaces had zero pods. The old stage Argo
registration completed non-cascading retirement. The stage root passed two
automatic comparisons and all 280 related resources retained their versions.
The new route check rejected all four previous targets. Apply and verify the
[paused handover](../../components/observability/operations.md#paused-route-recovery)
in stage first. Record the post-change reads separately. A suspended stack
cannot prove a successful login, live queries or alert delivery.

## Follow-Up

Leave stage verification inactive and prod verification pending until an
authorized rehearsal exercises the running endpoints. Retain legacy internal
Services for rollback. Never cascade the retired chart into the shared
monitoring definitions.
