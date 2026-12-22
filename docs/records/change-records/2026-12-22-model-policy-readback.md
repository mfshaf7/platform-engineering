# Check the route used by each profile

## Summary

Verify applied policy independently from an optional provider connection.

## Classification

Existing local model gateway and Console profile maintenance.

## Root Cause

The activation check required the original local provider even for managed
tasks. Missing confirmation could also leave an original worktree behind
during rollback. Local message sizing used a different encoding from dispatch.

## Ownership

Platform owns the gateway, profile source verification and rollback.

## Source Changes

Check the same managed selection used for each task, retain direct provider
integrity checks and preserve changed checkouts. Measure the actual UTF-8
message before local dispatch. No context truncation or new privileges.

## Artifact And Deployment Evidence

Use the [profile checks](../../standards/governed-ai-access-model.md)
and coordinated Console security review before local installation.

## Live Verification

Compare each effective task against gateway readiness and recorded provider
use. Verify restored profiles and direct binding failures separately.

## Follow-Up

If the checks fail, retain the installed set or restore the previous
reviewed release. Do not repeat an uncertain operation.
