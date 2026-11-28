---
security_evidence:
  review_areas:
    - identity
    - delivery
    - runtime
  workstreams:
    - WS-003
---

# Preserve a running project through a compatible Delivery handoff

## Summary

Platform can observe and manage a qualified instance or build after it
admits the same project and scope under a Delivery Work Session.

## Classification

Platform owner maintenance required for the compatible custody handoff in
Epic #1384. Landing Unit `runtime-custody-readback`.

## Ownership

Platform owns the private admission, authenticated runtime operations,
and Kubernetes observations. Broker owns the source command and its
current caller and Work Session checks.

## Root Cause

The sandbox driver's read path required the same source subject used to
launch the original operation. After a reviewed subject change, the new
owner could read the journal but could only report unknown for a live pod.
The same predicate prevented managing the retained build.

## Source Changes

Accept a Prototype predecessor only for retained state under the exact
current full scope and project reference validated for Delivery.
Stop and Resume use the existing qualified instance or build and scoped
owner controls. New source builds still require the exact current subject.

## Artifact And Deployment Evidence

The owner test covers a compatible handoff, a different project or
repository, malformed subject evidence, and refusal to dispatch new
source under the predecessor identity.

## Live Verification

Qualify the Platform and Broker changes together in a disposable local
runtime. Activate them with the reviewed Epic composition.

## Follow-Up

Source rollback preserves the journal and all project data. Review any
running compatible predecessor before rolling back its read support.
