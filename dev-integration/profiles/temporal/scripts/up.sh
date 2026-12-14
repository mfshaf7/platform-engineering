#!/usr/bin/env bash
set -euo pipefail

source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/common.sh"

require_active_profile "up"
need_cmd helm
need_cmd k3s
need_cmd python3
need_cmd sha256sum

render_runtime
ensure_chart

kubectl_cmd create namespace "${NAMESPACE}" --dry-run=client -o yaml | kubectl_cmd apply -f -
kubectl_cmd label namespace "${NAMESPACE}" \
  app.kubernetes.io/part-of=temporal \
  dev-integration-profile=temporal \
  "dev-integration-operator=${OPERATOR_SLUG}" \
  --overwrite
apply_database_secret
kubectl_cmd apply -f "${RENDERED_DIR}/postgresql.yaml"
kubectl_cmd apply -f "${RENDERED_DIR}/network-boundaries.yaml"
wait_for_postgresql

proof="$STATE_ROOT/temporal-release.sha256"
verify_chart() {
  python3 "$OWNER_REPO_ROOT/scripts/dev_integration_helm.py" "$1" \
    --namespace "$NAMESPACE" --release "$RELEASE_NAME" --state "$proof" \
    --chart "$CHART_ARCHIVE" --values "$RENDERED_DIR/temporal-values.yaml" \
    --input "$PROFILE_ROOT/scripts/render_chart_addresses.py" --secret "$POSTGRESQL_SECRET"
}

check_temporal() {
  local health
  health="$(kubectl_cmd -n "$NAMESPACE" exec deployment/temporal-admintools -- \
    temporal operator cluster health)" || return 1
  [[ "$health" =~ (^|[[:space:]])SERVING($|[[:space:]]) ]] || return 1
  kubectl_cmd -n "$NAMESPACE" exec deployment/temporal-admintools -- \
    temporal operator namespace describe --namespace "$TEMPORAL_WORKFLOW_NAMESPACE" >/dev/null
}

if verify_chart check && check_temporal; then
  wait_for_runtime_ready
else
  rm -f "$proof"
  upgrade_temporal_chart
  wait_for_runtime_ready
  check_temporal
  verify_chart record || echo "Temporal will verify through Helm again on next startup." >&2
fi
write_status_file
printf 'Temporal dev-integration runtime ready\n'
printf 'Kubernetes namespace: %s\n' "${NAMESPACE}"
printf 'Temporal namespace: %s\n' "${TEMPORAL_WORKFLOW_NAMESPACE}"
printf 'Frontend service: %s:7233\n' "${FRONTEND_SERVICE}"
printf 'Diagnostic UI: use make devint-access PROFILE=temporal\n'
