---
security_evidence:
  review_areas: [runtime, delivery, ai]
  reviewed_artifacts:
    - dev-integration/profiles/governed-ai-gateway/runtime/model_configuration.py
    - dev-integration/profiles/governed-ai-gateway/runtime/model_management.py
    - docs/components/governed-ai-gateway/model-management.md
  findings: []
  risks: []
  workstreams: [WS-007]
---

# Model Operations effective route readback

## Summary

Give the Console a revision-bound projection of the saved inheritance source
for each configured workflow through the existing Broker read path.

## Classification

Platform owner maintenance under `model-operations-platform-readback`, within
the approved Model Operations walkthrough.

## Ownership

Platform remains responsible for route resolution, runtime model invocation and
changes to model settings. The projection joins the existing authenticated
configuration response. It carries task and route-source references and no
provider credentials or additional mutation authority.

## Root Cause

The registry exposed the saved configuration but omitted the Platform decision about which source supplies a child workflow’s effective route.

## Source Changes

Report the resolved route origin alongside the exact configuration revision
and digest. Reuse the same inheritance rules as runtime dispatch so the
Console can display the effective source with its saved routing.

## Artifact And Deployment Evidence

Use the owner routing and Gateway checks and the isolated Console, Broker and
Platform rehearsal. Preserve the prior accepted composition as rollback
evidence through normal complete-runtime activation and readback.

## Live Verification

Read workflow routing from the authenticated Console and confirm that the
source matches the owner configuration. Verify the installed local models
through the existing registration workflow.

## Follow-Up

Retain the revision-bound evidence alongside the live Console walkthrough.
