# Governed AI Gateway

## Purpose

`governed-ai-gateway` is the platform-owned access-plane boundary for bounded
governed AI consumers.

It gives consumers one approved invocation path for governed AI use while
keeping provider credentials, caller identity checks, audit emission, and
provider-egress controls outside consumer repos.

The gateway is not:

- a custom model provider
- a general LLM gateway
- a workspace decision authority
- a replacement for security review or operator approval

## Start Here

- [architecture.md](architecture.md)
- [access.md](access.md)
- [operations.md](operations.md)
- [release-governance.md](release-governance.md)
- [Model management and workflow configuration](model-management.md): source
  foundation for revisioned selection and native Codex/Ollama adapters; composed
  Security acceptance and owner commissioning remain required.

## Current Live Footprint

- approved runtime: local-k3s `dev-integration` only
- dev-integration profile: `governed-ai-gateway`
- dev-integration namespace: `devint-governed-ai-gateway-<operator>`
- Argo application: none
- stage/prod deployment: none
- standalone test provider: host Ollama `0.40.11` with pinned `qwen3:8b` digest
- provider credentials: none for the local route; future paid credentials remain gateway-custodied
- audit ledger: local PVC-backed dev-integration ledger only
- direct consumer provider egress: denied by the dev-integration network-policy
  proof

The managed Console selects only registered models. Its permission profiles
authorize access, and the [routing diagram](architecture.md#model) shows how
settings, empty choices and fallback determine the provider.

The standalone test proves a real bounded Ollama invocation, caller identity capture,
model and runtime integrity, deterministic selected-binding evidence, strict
provider output, audit emission, and gateway-only consumer egress in
dev-integration. The new Model Operations and revisioned routing extension
remain separately gated by Epic 1313 review and commissioning.

## Selected Model Profiles

`intake-classifier-v1` is a provider-neutral logical profile. The standalone test
selects `qwen3:8b` through the local Ollama route. The OpenAI Responses API and
`gpt-5.6-terra` binding remains recorded as an inactive future paid route under
separate activation work.

`delivery-work-design-advisor-v1` is active only in local `dev-integration` for
the OOS-owned Work Design assist contract. Security review #994 and Platform
activation #995 approve that bounded profile; they do not approve Console
integration, a paid provider, stage, prod, tools, or direct model mutation.

`delivery-refinement-advisor-v1` is active only in local `dev-integration` for
the typed OOS Refinement assist contract under Security review #1012 and
Platform activation #1013. The Console continues to call OOS only; neither OOS
business handlers nor CGG receive provider credentials. Paid-provider, stage,
and production activation remain prohibited.

`source-realization-v1` extends the same local provider/model for OOS's bounded
`source_realization` task. It binds the exact `source-realization` caller
workflow and Platform-owned structural change-set schema. OOS retains stricter
semantic validation, private draft custody and explicit digest acceptance;
the model receives no tools, shell, repository credential or apply authority.
Its source configuration must not be reported as operating readiness before
the exact Console complete-runtime Security decision and commissioning proof.
The complete-runtime runbook is the activation and recovery surface.

`prototype-source-authoring-v1` proposes the same existing local model and
bounded change-set wire for its separate Prototype caller/task. Its active
source selection is desired deployment configuration, not current runtime
availability. Fresh complete-runtime Security acceptance must bind the changed
CGG producer and all seven implementation owners before explicit gateway
commissioning. The currently running gateway is not changed by source review
or merge. Suspension still denies the purpose; Delivery callers/tasks cannot
borrow it, and it grants no tools, credentials or direct source mutation.

The dev-integration launcher resolves every configured logical profile for one
environment, verifies each matching access-plane route, and emits
content-addressed non-secret selection references. Requests must name an exact
profile, caller, task contract, contract version, and output schema. Intake
retains its untyped default-task compatibility request; Work Design does not
have a default task and fails closed when task identity is omitted. Without a
commissioned management policy, an invalid or inactive source-selected binding
never falls back to another binding. The revisioned routing extension uses only
operator-configured eligible fallbacks; it does not override profile denial.

Model-profile lifecycle requests enter through the OOS-owned reviewed request
workflow. Platform consumes only the exact approved, `implementing` projection
and applies the requested lifecycle change through the source-backed procedure
in [operations.md](operations.md). Request approval never selects a provider or
model and never activates a profile by itself. Platform owns those source
decisions; Security acceptance remains independently required for activation
and exception states.

## Owner Boundaries

- `platform-engineering` owns the gateway runtime profile, platform-side
  contracts, provider custody, and release gates.
- `workspace-governance` owns the intake-assist consumer contract and workspace
  truth updates after operator acceptance.
- `operator-orchestration-service` owns Work Design and Refinement task
  instructions, workflow semantics, suggestion presentation, and
  operator-approved apply.
- `security-architecture` owns security review, findings, and activation
  acceptance.

## Security References

The Epic 1313 commissioning candidate is reviewed through the exact
[configurable AI routing decision](https://github.com/mfshaf7/security-architecture/blob/main/docs/reviews/components/2026-10-24-configurable-ai-routing.md).
That decision must be accepted and its Platform tree verified before activation;
the reference is not a claim that review or live qualification has completed.

- [governed AI access model](../../standards/governed-ai-access-model.md)
- [AI security standard](https://github.com/mfshaf7/security-architecture/blob/main/docs/standards/ai-security-and-governance.md)
- [bounded runtime assist activation review](https://github.com/mfshaf7/security-architecture/blob/main/docs/reviews/platform/2026-04-29-bounded-governed-ai-runtime-assist-activation.md)
- [Work Design activation boundary review](https://github.com/mfshaf7/security-architecture/blob/main/docs/reviews/components/2026-08-25-governed-work-design-ai-activation-boundary.md)
