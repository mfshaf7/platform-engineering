# Observability Operations

## Primary Checks

```bash
k3s kubectl -n argocd get application platform-observability-prod platform-dashboards-prod
k3s kubectl -n observability get all
```

## Common Failure Signals

- Grafana loads but dashboards or datasource-backed panels fail
- Prometheus endpoint is reachable but queries fail or return stale data
- Alertmanager endpoint is reachable but alerts are not routing or not visible
- operator auth proxy is up for one surface and broken for another

## First Response

1. separate the problem into one of these layers:
   - Grafana UI
   - Prometheus data path
   - Alertmanager path
   - auth proxy or exposure path
   - dashboards or alerts content
2. verify whether the issue is prod-only or related to stage being suspended
3. confirm the owning Argo applications are healthy before troubleshooting the
   individual surface

## Useful Live Checks

```bash
k3s kubectl -n observability get svc platform-observability-prod-grafana platform-operator-ui-auth-proxy
k3s kubectl -n observability get pods
```

## Recovery Sequence

1. verify the platform baseline Argo app `platform-observability-prod` and the
   dashboard overlay app `platform-dashboards-prod`
2. verify service and pod state in `observability`
3. isolate whether the failure is in:
   - dashboards and datasource definitions
   - scrape/rule evaluation
   - auth proxy exposure
   - alert routing
4. use the subcomponent docs below before changing shared observability assets

## Paused route recovery

Run `python3 scripts/validate_observability_taxonomy.py --check-routes` from
the repository root. This checks both environments against a verified copy
of the pinned chart and the [operator catalog](../../runbooks/platform-operator-catalog.yaml).
Use the rendered Service names. The chart shortens the monitoring prefix
while Grafana uses the full release name.

1. Check both Argo Applications for the lane, their pause annotations,
   the actual replica counts, pods, endpoints and the cluster-wide owner of
   the Grafana port. Stop if a workload is running, ownership is ambiguous
   or a different release has claimed the port. Paused Argo status can be stale.
2. For an approved repair, save the current Services and proxy ConfigMap.
   Compare the new Service selector with the Grafana Deployment. Stage the
   replacement as a ClusterIP Service and check the proxy destinations
   against the existing Prometheus and Alertmanager Services.
3. In stage first, transfer only the expected Grafana NodePort from the old
   Service to the replacement. Keep the original internal address. Apply
   only the reviewed proxy configuration. Use Kubernetes server dry runs
   and check the UID and resource version before each write. Stop on drift.
4. Verify the port has one owner, both upstreams resolve to the intended
   Service and port, auth settings still match and workloads remain paused.
   Repeat in prod only after stage passes. For rollback, restore the saved
   proxy configuration, return the replacement to ClusterIP and restore the
   port to the original Service after checking ownership again.

Keep reconciliation paused throughout this repair. Avoid whole-stack sync
or deletion. During the next authorized activation, verify Grafana access,
authentication, queries and alerts before updating readiness.

## Evidence To Capture

Capture:

- affected surface and URL
- Argo app state
- pod and service state
- whether the issue was data, dashboard, auth, or alert routing
- repaired asset or config path if observability content changed

## Subcomponents

- [grafana.md](grafana.md)
- [prometheus.md](prometheus.md)
- [alertmanager.md](alertmanager.md)

## Shared Procedures

- [../../runbooks/access-platform-uis.md](../../runbooks/access-platform-uis.md)
- [../../runbooks/access-grafana.md](../../runbooks/access-grafana.md)
- [../../runbooks/bootstrap.md](../../runbooks/bootstrap.md)
