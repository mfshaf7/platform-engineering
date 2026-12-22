# Shared Platform Scripts

`install_local_recovery.py` commissions the operator socket for the
[image checker and backup exporter](../docs/decisions/adr/ADR-033-local-recovery-socket.md).
`local_recovery.py` handles one request per connection.

`runtime_artifact_integrity.py` is the finite root-installed local image checker
and exact-artifact cache refresher. Admission and consumer workflow are owned by
the calling product lifecycle; this shared helper never accepts caller paths,
shell commands or image references and never touches data volumes. See
[ADR-031](../docs/decisions/adr/ADR-031-bounded-local-artifact-recovery.md).
Before removing a damaged image, recovery retains an exact, validated OCI
archive in its existing root-owned state directory. Replacement reimports that
archive without an upstream pull; an unavailable or invalid original blocks
before removal. `test_runtime_image_archives.py` covers this boundary.

This directory is now reserved for shared platform scripts only.

## Shared Platform Scripts

These support shared platform operations:

- `bootstrap_operator_access.sh`
- `bootstrap_vault.sh`
- `dispatch_github_workflow_from_k3s_secret.sh`
- `dev_integration.py`
  - runs the shared local-k3s `dev-integration` lane by dispatching a standard
    action such as `up`, `smoke`, or `promote-check` into a repo-owned profile
  - only launches profiles whose lifecycle is currently `active` in the
    workspace contract registry
- `dev_integration_auto_resume.py`
  - manages the optional profile-declared `operator-login` recovery policy
  - generates one secret-free user-systemd unit that replays the normal shared
    `up` path with the exact profile, operator, workspace, and source paths
  - removes the unit after a successful `down` or `reset`; profiles remain
    manual unless they explicitly opt in
- `dev_integration_compositions.py`
  - validates and executes workspace-registered runtime compositions through
    the existing single-profile runner
  - owns dependency ordering, reverse teardown, private runtime-generated
    credential custody, URL or host-port endpoint projection, declared caller
    and profile bindings, replay, redacted composition state, and read-only
    active-context projection for profile smoke
- `dev_integration_helm.py`
  - verifies local release inputs and live readiness against a private digest
    before reusing an existing profile deployment
- `dev_integration_preflight.py`
  - proves source dependencies, the operator-private runtime directory,
    user-systemd and auto-resume readiness, and zero pending Helm operations
    before a runtime composition creates credentials or starts its first profile
- `dev_integration_host_services.py`
  - validates product-neutral persistent host-service declarations
  - supervises source-bound process identity, readiness, logs, status, and
    teardown without weakening cleanup for ordinary profile actions
- `platform_drill.py`
  - validates the shared machine-readable runtime-drill profile contract
  - scaffolds drill run state for baseline, verification, restore proof, and
    the operator-facing evidence pack copied into each run directory
  - reports drill status without pretending a temporary runtime exercise is the
    same thing as governed promotion
  - writes generated run state under `.platform-drills/`, which is local
    scratch state; promote durable outcomes through governed records instead of
    committing raw drill directories
- `repository_provider_identity.py`
  - validates and commissions the dedicated repository-custody GitHub App
    installation identity
  - mints a short-lived token limited to the exact requested repository set and
    `Metadata: read`, projects it to a Kubernetes Secret, and records only
    redacted identity evidence
  - revokes the issued provider token and removes the local projection without
    deleting or changing a repository
- `repository_provisioning_identity.py`
  - validates and commissions a separate organization-bound GitHub App for
    repository creation
  - delivers only a short-lived `Administration: write`, `Contents: read`, and
    implicit `Metadata: read` installation token to the active dev-integration
    session
  - records value-free evidence and revokes without compensating deletion
- `repository_lifecycle_identity.py`
  - validates and commissions a separate exact-repository GitHub App for
    archive and unarchive authority
  - delivers only a short-lived `Administration: write` and implicit
    `Metadata: read` token after immutable repository-id readback
  - records value-free evidence and revokes without altering repository state
- `workspace_intake_identity.py`
  - validates the stable Workspace Intake and Inventory identity definition,
    verifies the exact GitHub App installation, and delivers or revokes one
    short-lived token for the admitted OOS dev-integration runtime
  - after exact-revision Security acceptance, directly proves authenticated
    Intake preparation, Inventory registry readback, and invalid-caller denial
    without canonical mutation
  - binds source revisions, caller, provider identity, runtime session, and
    rollback evidence in secret-free receipts
- `prototype_landing_identity.py`
  - commissions the exact-repository Prototype Landing GitHub App and projects
    its rotating token, WGCF caller binding, read-only Studio authority, and
    persistent coordination path into the admitted OOS profile
  - activates the workflow after its Security, WGCF, and OOS source gates land,
    forces replacement pods to mount each rotated token before revoking the
    prior token, and supports explicit suspension or complete revocation
- `prototype_workflow_identity.py`
  - owns the shared exact-repository commissioning, rotating projection,
    suspension, revocation, receipt, and rollback mechanism used by the
    independently governed Landing and Maturity entrypoints
- `prototype_maturity_identity.py`
  - commissions the exact-repository Prototype Maturity GitHub App and projects
    only its dedicated token, WGCF binding, source authority, and persistent
    state into the admitted OOS profile
  - enables WGCF readiness before OOS admission, reverses that order for
    suspension and revocation, enforces exact Security, WGCF, and OOS activation
    revisions, and leaves Prototype Landing and shared OOS profile state intact
- `prototype_closure_identity.py`
  - commissions the exact-repository Prototype Closure identity, persistent
    Platform evidence ledger, and authenticated WGCF-to-OOS owner-readback
    projection without altering Landing or Maturity
  - preserves evidence during suspension and removes only Closure credentials
    and runtime projections during revocation
- `prototype_closure_evidence.py`
  - atomically records content-addressed Platform runtime-plan, cleanup, and
    post-merge disposition evidence in the commissioned Closure ledger
  - validates bounded owner state and emits no credential values
- `agent_source_identity.py`
  - commissions the selected-repository Agent source GitHub App while issuing
    only one-repository proof and runtime tokens
  - imports bootstrap private-key material into Platform Vault custody, retires
    the temporary source after successful commissioning, and never emits key or
    token values
  - atomically rotates an ephemeral host credential per Landing Unit, suspends
    all new issuance, and revokes exact projected sessions without using
    ambient human GitHub credentials
- `agent_source_intent.py`
  - reuses that issuer behind the existing authenticated Platform provider's
    finite issue/renew/revoke actions, with approved pre-session source intent,
    real Delivery/Prototype binding, private tombstones and secret-free receipts
  - no standalone mint command, new daemon, source writer or bootstrap grant;
    primary procedure: [Agent source identity](../docs/components/operator-orchestration-service/agent-source-identity.md)
- `agent_source_instance.py`
  - validates the existing issuer's installation-bound source eligibility proof
    without rewriting internal registration as Git inventory
  - preserves exact owner version, policy, provider identity and finite setup
    purpose; performs no API call, credential issuance or source mutation itself
- `test_workspace_intake_identity.py`
  - checks exact scope and permissions, provider mismatch denials, runtime
    delivery and teardown, direct Intake/Inventory readiness, identity binding,
    and secret-free receipt behavior using a local fake provider and runtime
- `test_prototype_landing_identity.py`
  - proves exact Prototype Studio scope, bounded runtime projection, provider
    mismatch denial, complete revocation, and secret-free receipts
- `test_prototype_maturity_identity.py`
  - proves exact Maturity-only source scope, Landing identity separation,
    activation revision binding, projection/rollback shape, negative
    configuration cases, and secret-safe rejection
- `test_prototype_closure_identity.py`
  - proves the exact activation revisions, isolated runtime projection,
    evidence path, readback credential mount, and rollback shape
- `test_prototype_closure_evidence.py`
  - proves deterministic OOS-compatible digests, idempotent replacement,
    bounded file permissions, and input rejection
- `test_agent_source_identity.py`
  - proves exact App, installation, principal, active Workspace Governance
    repository inventory, selected repository ids, one-repository token scope,
    immutable session bindings, rotation rollback, suspension, revocation,
    bootstrap retirement, safe receipt writes, and secret-free receipts
- `test_agent_source_intent.py`
  - exercises that actual issuer through loopback provider HTTP and the existing
    authenticated operation API, including cold recovery, concurrent replay,
    renewal, tombstones, unknown issuance, caller/scope and private-state denials
- `test_repository_provider_identity.py`
  - proves positive commissioning and delivery plus unavailable, expired,
    over-privileged, mismatched, redirected, and revoked failure paths against a
    local fake provider
- `test_repository_provisioning_identity.py`
  - proves exact organization and permission binding, redacted delivery and
    revocation, and fail-closed mismatch, over-privilege, and redirect cases
- `test_repository_lifecycle_identity.py`
  - proves exact App, organization, repository, immutable id, and permission
    binding plus redacted delivery, revocation, and fail-closed scope cases

The default shared drill profile and evidence template live under:

- `../environments/shared/runtime-drills/active-stack-runtime-drill.yaml`
- `../environments/shared/runtime-drills/active-stack-runtime-drill-evidence-template.yaml`
- `migrate_k8s_secret_to_vault.py`
- `validate_ai_model_profiles.py`
- `test_ai_model_profiles.py`
- `governed_ai_test_support.py`
  - prepares isolated synthetic behavior inputs from `fixtures/governed-ai/`;
    never loaded by runtime or substituted for actual source/operating proof
- `model_profile_lifecycle.py`
- `test_model_profile_lifecycle.py`
- `test_governed_ai_gateway_policy.py`
- `test_governed_ai_gateway_runtime.py`
- `validate_environment_readiness.py`
- `validate_governance_docs.py`
- `validate_operational_docs.py`
- `validate_observability_taxonomy.py`
- `validate_repo_structure.py`
  - enforces the shared-vs-product repo boundary from
    `../repo-structure-manifest.yaml`
- `validate_single_host_scaling.py`
  - enforces the single-host default that new shared components and product
    runtimes stay at replica count `1` unless an explicit exemption is recorded
    in `../environments/shared/single-host-scaling-policy.yaml`

`validate_ai_model_profiles.py` checks the platform-owned governed AI model
profile registry, runtime-assist activation contract, access-plane source
contract, and devint egress policy under `../security/`, including cross-repo
references to `security-architecture` review artifacts and
`workspace-governance` output-schema contracts.

`model_profile_lifecycle.py` consumes the exact OOS model-profile request
contract pinned by `security/model-profile-request-source-lock.json`. It
projects current Platform source, applies an approved `implementing` request to
the registry/access-plane/runtime-assist contracts, emits a lifecycle receipt
and exact rollback bundle, and generates the OOS `applied` fulfillment only
after clean merged-source readback. Its tests prove positive application,
projection, readback, restore, and cleanup plus stale, unauthorized, malformed,
out-of-order, false-receipt, replay-conflicting, prohibited-activation, dirty,
and drifted rollback denials. Its `verify-operating` action is a read-only ART
evidence command that re-reads the exact live OOS and Console projections and
the private Platform artifact chain after downstream commissioning; it cannot
perform or repair commissioning.

`test_governed_ai_gateway_policy.py` and
`test_governed_ai_gateway_runtime.py` prove exact caller, profile, task, schema,
and activation enforcement before provider access while preserving the intake
classifier compatibility response.

`validate_environment_readiness.py` evaluates the aggregate governed readiness
surface for `stage` or `prod` from the exact release-governance records under:

- `../environments/stage/environment-readiness.yaml`
- `../environments/prod/environment-readiness.yaml`

Use:

- `python3 scripts/validate_environment_readiness.py status stage`
- `python3 scripts/validate_environment_readiness.py validate stage`
- `python3 scripts/validate_environment_readiness.py status prod`
- `python3 scripts/validate_environment_readiness.py validate prod`

`validate_governance_docs.py` checks ADR and change-record structure, and the
shared PR governance template that routes future changes into the right
decision and evidence path. It also validates optional `security_evidence`
front matter on change records when a record is being used as structured
security remediation evidence.

`validate_operational_docs.py` checks workflow-doc coverage, freshness stamps
for current topology and access docs, the supported WSL host bootstrap
contract, the shared-vs-product operator-runbook boundary, and the
operator-surface split between current platform procedures and legacy migration
materials. It also checks that the shared component indexes in the repo root
and `docs/components/README.md` cover every governed shared component, and that
the OpenProject platform-admin contract in
`products/openproject/openproject-platform-admin-surface.json` still matches
the current product script inventory and doc markers.

`validate_observability_taxonomy.py` fail-closes the platform observability
baseline and overlay model so alerts, recording rules, dashboards, release
records, and product overlay catalogs cannot drift away from the agreed
platform-baseline / shared-component-overlay / product-overlay split without
being caught in validation. The `--check-routes` option used by `make validate`
compares the proxy destinations and catalog ports with the pinned chart. It
reads the Helm repository cache or pulls a temporary checksum-verified copy.
See [monitoring operations](../docs/components/observability/operations.md#paused-route-recovery).

`validate_single_host_scaling.py` checks the Git-managed platform runtime
surfaces under `environments/`, `products/`, and chart values files so new
components or products cannot quietly land with multi-replica runtime defaults
on the current single-host platform.

When you need to refresh the current platform topology doc against the live
local cluster, run:

- `python3 scripts/validate_operational_docs.py --repo-root . --check-live-cluster`

## Product-Specific Scripts

Product-specific entrypoints and helper modules must live under the owning
product directory:

- OpenClaw: [products/openclaw/scripts/README.md](../products/openclaw/scripts/README.md)
- OpenProject: [products/openproject/scripts/README.md](../products/openproject/scripts/README.md)

Do not add new product-specific scripts at the top level.

See [Automatic checkpoints](../docs/runbooks/automatic-checkpoints.md) for the operator-local backup runner and source restore helper.

Local workstation cache maintenance is opt-in. See the
[development storage procedure](../docs/runbooks/dev-storage.md) for the
operator and installed helper boundaries, retention and rollback.
