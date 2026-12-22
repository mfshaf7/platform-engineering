# Governed AI Gateway Architecture

## Role

The governed AI gateway is the platform access-plane implementation boundary
for bounded AI consumers. It accepts requests only from allowed callers,
checks the requested model profile and output schema, emits audit records, and
keeps provider credentials in gateway custody.

Consumers call the gateway. Consumers do not hold provider credentials and do
not call providers directly.

## Current Live Shape

Current allowed posture:

- local-k3s `dev-integration` runtime through profile `governed-ai-gateway`
- gateway API Deployment and Service in the profile namespace
- bounded Ollama adapter with pinned model digest and runtime version
- data-driven multi-profile resolver with deterministic per-profile binding
  evidence
- PVC-backed local audit ledger
- consumer probe namespace with default-deny egress
- provider sentinel namespace used to prove direct-provider bypass denial

Current denied posture:

- no governed `stage` or `prod` Argo application
- no direct provider credentials in consumers
- no direct provider passthrough
- no autonomous workspace truth mutation
- no workspace consumer use until its independent activation gate is complete

## Model

The [managed Console](model-management.md) applies [ADR-030](../../decisions/adr/ADR-030-configurable-ai-task-routing.md)
within the existing profile and access policies. One request uses one settings
revision. An absent choice inherits. An explicit empty choice blocks that task
and any editor inheriting it. Only an eligible pre-submission failure can try
the next registered backup. Replays retain the original outcome.

```mermaid
flowchart TD
    Request[Workflow request] --> Policy{Caller, data, task and profile allowed?}
    Policy -->|No| Denied[Record denial]
    Policy -->|Yes| Choice[Workflow setting, then parent, then default]
    Choice -->|Empty| Block[Record no assignment and zero attempts]
    Choice -->|Registered model| Check[Check provider, model and effort]
    Check -->|Ready| Run[Request and validate output]
    Check -->|Busy or unavailable before submission| Backup{Explicit backup left?}
    Backup -->|Yes| Check
    Backup -->|No| Stop[Record failure]
    Check -->|Integrity failure| Stop
    Run --> Audit[Record actual attempts and outcome]
    Block --> Audit
    Denied --> Audit
    Stop --> Audit
```

The management API remains available for setup without a provider. Readiness
checks audit storage, the owner credential and a single configuration revision.
Each profile reports whether its authorized tasks have valid registered routes.
Model Operations separately checks provider availability, registration metadata
and recent results. A matching version alone cannot establish inference.

The separate standalone test pins host Ollama `0.40.11` and the full digest
of `qwen3:8b`. Only this mode probes the pinned version and digest on readiness.
The Console cannot select it as a default or fallback. Losing its management
policy prevents managed startup. Removing management authority disables
inference until an approved reactivation.

The provider sentinel remains a negative bypass target. Positive proof uses the
real local Ollama route; the consumer namespace cannot reach either the
sentinel or Ollama directly.

`intake-classifier-v1` remains the active compatibility profile.
`delivery-work-design-advisor-v1` is independently active in local
`dev-integration`. The platform gateway validates its typed request and strict
output boundary, while OOS owns instruction text and all workflow or apply
semantics. Either profile can be suspended without changing the other
profile's lifecycle state.

## Activation Gates

Epic 1313 extends the existing complete-runtime commissioning path with a
digest-pinned native executable/image, a separate OOS management credential,
gateway-only scoped Vault account custody, bounded CPU/memory/storage and
explicit provider egress. Runtime choices are admitted by that exact composed
source review; source bindings retain their caller/data/task/output meaning.
This source extension does not itself establish operating readiness. See the
[commissioning procedure](../../../products/governance-operations-console/runbooks/operate-complete-runtime.md).

The gateway runtime alone is not enough to call model use governed. Live
activation still requires:

- active model profile with selected upstream model
- independent access-plane activation approval; profile status alone cannot
  admit a request
- allowed provider route matching the selected model and profile
- caller identity boundary
- operator identity when human approval is required
- audit retention evidence
- provider-egress denial evidence
- current security delta review
- workspace consumer activation contract

## Read With

- [../../decisions/adr/ADR-021-multi-profile-governed-ai-gateway.md](../../decisions/adr/ADR-021-multi-profile-governed-ai-gateway.md)
- [../../standards/governed-ai-access-model.md](../../standards/governed-ai-access-model.md)
- [../../../security/governed-ai-access-plane.yaml](../../../security/governed-ai-access-plane.yaml)
- [../../../security/governed-ai-runtime-assist-contract.yaml](../../../security/governed-ai-runtime-assist-contract.yaml)
- [../../../security/governed-ai-devint-egress-policy.yaml](../../../security/governed-ai-devint-egress-policy.yaml)
