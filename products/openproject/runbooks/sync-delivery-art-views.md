# Sync Delivery ART Views

## Purpose

Reconcile the operator-visible SAFe plus PM² views for `Workspace Delivery ART`
on the current OpenProject runtime.

Use this when:

- the delivery ART already exists
- board access or saved delivery views drifted
- you need to add or refresh Program Increment versions
- you want the canonical PM², execution, PI-objective, and risk boards

This is a platform-admin repair path, not the normal ART session-health read.
For normal-session ART health, start with
[check-delivery-art-workflow-health.md](check-delivery-art-workflow-health.md).
For normal post-mutation ART sessions, prefer the broker checkpoint:
from `../operator-orchestration-service`, run
`npm run art -- projection sync --pi-names "<known-pi-names>" --target-epic-id <epic-id> --quality`.
That command calls this platform sync surface with the proven runtime context
and keeps dirty projection state visible to the operator.

## Current Truth

On this platform, OpenProject Community Edition does not expose the native
enterprise `status` and `version` action-board types.

So the supported delivery-art surface here is:

- `board_view` enabled on `workspace-delivery-art`
- a generated project overview that explains the ART operating model
- a basic-board `ART Dashboard`
- a basic-board `PM² Phase Board`
- a basic-board `ART Execution Kanban`
- a basic-board `PI Objectives` when PI versions exist
- a basic-board `ART Risk Register`
- a basic-board `Initiative Family Board`
- project versions used as the declared SAFe Program Increment set
- `Target PI` used as the writable work-item placement field for PI objective
  lanes and the planning read-model surfaces
- `Execution Classification` used to distinguish `Business`, `Enabler`, and
  `Improvement` work on `Feature` and `User story` without reintroducing a
  fake structural `Enabler` type

This is the strongest supported SAFe plus PM² operator surface in the current
packaged runtime.

## Command

Without explicit PI versions:

```bash
make openproject-sync-delivery-art-views
```

With explicit PI versions:

```bash
make openproject-sync-delivery-art-views PI_NAMES="PI-2026-02,PI-2026-03"
```

The command:

- enables `board_view` on `workspace-delivery-art`
- creates or reuses project versions for the supplied PI names
- also reuses any PI names already present through actual `Target PI` values on
  delivery work items
- reconciles each ART work package so `version` matches the canonical
  `Target PI` value
- assigns the derived backlog roadmap bucket `Not yet committed to a PI` when
  a backlog or active work package does not yet carry `Target PI`
- assigns the derived retired roadmap bucket `Retired scope` when a retired
  work package does not carry `Target PI`
- refreshes the generated project overview content for the ART home
- normalizes managed ART list custom-field storage to the current OpenProject
  custom-option id form before reconciling the views
- updates generated boards and linked public lists together under a project
  lock, keeping the same IDs for surviving boards, columns and lists
- creates missing views without a temporary starter list. When the last PI is
  removed, an existing PI board is left empty and its saved lists are retained

A second sync with unchanged inputs should leave board, column and list IDs
and timestamps unchanged. It should add no `Unnamed list` records. The sync
does not clean up old lists or select unrelated lists by name. If it reports
a duplicate board, an unrecognized column or an unexpected list, inspect the
board and its linked lists in OpenProject before retrying. A failed view update
rolls back the set of generated views. Earlier roadmap repairs are separate.

## Expected Outcome

The delivery project exposes these operator views:

- `ART Dashboard`
- `PM² Phase Board`
- `ART Execution Kanban`
- `PI Objectives` when PI versions exist
- `ART Risk Register`
- `Initiative Family Board`

Planning remains a supported read-model/report surface through:

- `show-delivery-planning`
- `show-delivery-initiatives`
- `show-pi-objectives`

The managed query set also exists for:

- `ART Dashboard / <summary>`
- `PM² Phase / <phase>`
- `PM² Phase / Retired`
- `ART Execution / <status>`
- `PI Objectives / <version> / <committed-or-stretch>`
- `ART Risks / <roam-state>`
- `Initiative Family / <family-key>`

The managed execution board includes a dedicated `parked` lane so deferred open
work stays visible in the OpenProject UI alongside the active execution flow.

`Proposal Workflow State` is deliberately non-filterable and is not projected
into these Delivery views. Delivery views begin with consumed ART records and
their durable `Origin Idea Ref`; Proposal route and handoff history remain on
the source Proposal and in its journals.

The OpenProject roadmap page is only truthful when this version projection
matches the canonical `Target PI` field and still carries the explicit backlog
bucket for ART work that is not yet committed to a PI. This workflow is the
supported repair and reconciliation path for that projection. It does not make
the backlog bucket a substitute for PI commitment: non-`Epic` work still needs
canonical `Target PI` before it can move into `ready`, `in-progress`, or
`blocked`.

Run this sync as a normal follow-up after any ART mutation that can change
derived roadmap `version` placement. The trigger is broader than direct
`Target PI` assignment:

- PI assignment, clearing, or retargeting
- carryover, decommit, parking, retirement, or completion
- status changes that move work between backlog, committed, active, done,
  parked, or retired roadmap buckets
- platform-admin repairs that can change expected roadmap bucket placement

After sync, run the scoped ART quality gate and require
`roadmap_projection_drift_count=0` before continuing adjacent ART mutation.

## Verification

In the OpenProject UI:

- open project `Workspace Delivery ART`
- confirm the overview explains the ART operating model and main board surfaces
- confirm the `Boards` menu is present
- confirm board `ART Dashboard` exists
- confirm board `PM² Phase Board` exists
- confirm the `PM² Phase Board` includes a dedicated `Retired` terminal lane
- confirm board `ART Execution Kanban` exists
- if PI versions exist, confirm board `PI Objectives` exists
- confirm board `ART Risk Register` exists

Shell check:

```bash
k3s kubectl -n openproject exec deploy/openproject-web -- \
  sh -lc 'bundle exec rails runner "project = Project.find_by!(identifier: \"workspace-delivery-art\"); puts({enabled_modules: project.enabled_module_names, boards: Boards::Grid.where(project: project).pluck(:name), versions: project.versions.with_status_open.pluck(:name)}.to_json)"'
```

## Related References

- [check-delivery-art-workflow-health.md](check-delivery-art-workflow-health.md)
- [openproject-platform-admin-surface.md](openproject-platform-admin-surface.md)
- [configure-delivery-art.md](configure-delivery-art.md)
- [delivery-art-contract.md](../delivery-art-contract.md)
- [operator-orchestration-service delivery operator surface](https://github.com/mfshaf7/operator-orchestration-service/blob/main/docs/operations/delivery-workflow-operator-surface.md)

## Automatic checks

The local Delivery loop can pass --fingerprint to the existing
sync-delivery-art-views operation. A bounded read-only transaction within the
web container hashes the project, work, board, query and lookup inputs. Only
a digest leaves the container. The adapter includes the selected pod, PI
input and synchronization code. The loop reuses a successful sync only after
matching reads before and after it and an unchanged local result. Changes,
unknown results, a new supervisor, or 30 minutes since full verification run
the regular repair. An explicit manual synchronization always runs in full.
