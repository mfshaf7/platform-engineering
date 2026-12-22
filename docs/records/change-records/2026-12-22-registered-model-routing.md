# Use registered models for managed Console tasks

## Summary

Separate permission to use an AI feature from the model chosen to run it.

## Classification

Local maintenance of the existing managed gateway and Console startup.

## Root Cause

A standalone provider setting still affected managed readiness and could
supply an implicit destination. Startup assumed a fixed provider count.

## Ownership

Platform maintains routing, permissions enforcement and runtime checks.

## Source Changes

Read the current registry once per readiness check. Require a configured
model for dispatch. An explicit empty assignment stops inheritance.
Retain current provider integrity checks, including for local models.
Keep standalone checks separate and block accidental fallback on restart.

## Artifact And Deployment Evidence

See [model management](../../components/governed-ai-gateway/model-management.md).
Install the reviewed gateway, service and Console together. The updated
routing response requires compatible readers. No credential changes apply.

## Live Verification

The isolated exercise restored the original settings after testing inheritance
and explicit removal. Verify the installed revision, assignments and actual
provider responses after the coordinated release.

## Follow-Up

Restore the previous reviewed set together if verification fails. Keep the
registry and existing operation history intact.
