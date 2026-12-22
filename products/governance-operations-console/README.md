# Governance Operations Console Platform Integration

The existing backend connections detect non-exiting transport stalls and
reconnect only their tunnel child. Use the
[connection recovery procedure](runbooks/operate-complete-runtime.md#backend-connection-recovery)
for accepted-source refresh, inspection and limits. This is local connection
recovery, not full operating readiness.

The existing complete-runtime lifecycle also owns bounded artifact integrity
checks and recovery after exact Security acceptance. Follow the
[primary integrity procedure](runbooks/operate-complete-runtime.md#automatic-artifact-integrity-and-recovery)
for one-time helper installation, automatic operation, inspection and rollback.

This directory defines how the Platform supplies display-safe operator
identity, session truth, and admitted runtime observations to the Governance
Operations Console server.

See [How scheduled renewal works](runbooks/operate-complete-runtime.md#how-scheduled-renewal-works)
for the release diagram, stop conditions, verification and recovery. The
credential and health timers use a private copy of the approved Platform code.

See [Startup integrity and connection recovery](runbooks/operate-complete-runtime.md#automatic-artifact-integrity-and-recovery)
for direct and isolated ownership checks, safe reconnection and rollback.

## Current Shape

The current implementation extends the existing `dev-integration` session
manifest. Platform maps one admitted local operator to reviewed roles and named
authority, then publishes a private non-secret projection for the Console
server. The browser must receive only that bounded projection.

The source-staged Epic 1313 extension adds model registration and workflow
routing to the same complete-runtime composition after exact Security
acceptance. It supplies the fixed Codex binary/image, purpose-limited Vault
account lease, a separate OOS management credential, network/resource bounds
and rollback. Follow [Operate the complete Console runtime](runbooks/operate-complete-runtime.md).
Source presence alone is not commissioning or model readiness.

The Epic1363 extension adds named Experimental Claude, DeepSeek and GLM/Z.AI
Standard API connections through that same owner. Protected transient key ingress
uses a separate scoped Vault prefix. Real-account qualification remains pending;
registration, current health and maturity are distinct evidence.

This is a real local session source within the single-operator
`dev-integration` trust boundary. It is not federated identity, stage evidence,
production authentication, or permission for the Console to mutate an owning
system directly.

Platform also observes an explicit policy set of Kubernetes workloads and
publishes a short-lived `console-runtime-observations/v1` projection. Runtime
readiness, freshness, source references, capability posture, and recovery
ownership stay explicit. This projection does not claim endpoint semantics,
workflow success, host telemetry, deployment approval, or Security acceptance.

The runtime policy also defines the commissioned
`portfolio-product-runtime-health/v1` projection used by Portfolio. It binds
runtime evidence to canonical product identity and recovery ownership while
keeping lifecycle, publication, issue, and health axes independent. Security
`#1271` and Platform `#1273` bind its local `dev-integration` activation.

## Paired Node project development runtime

For the shared project runtime rehearsal, select the `node-frontend-api`
recipe for an approved app folder containing one npm lockfile. Its committed
package declares `build`, `start:frontend`, and `start`. Setup inspects those
declarations without executing them. Run builds the exact saved draft with the
approved offline cache. The frontend and API use the same qualified artifact.
Both listen on the runtime's `PORT`. The frontend uses
`PROJECT_API_ORIGIN` to call its own API from the server.

The API endpoint comes from Platform's ready Pod observation. The firewall
permits the frontend to reach that API only within the same project namespace
and Run. Declared retained data mounts on the API. Stop releases both Pods and
their network rules. Resume starts both from the retained artifact and binds
the new API address. Reconcile uncertain outcomes using the original operation
before issuing another Run. This recipe is subject to the shared runtime's
exact-source Security qualification and activation procedure.

During an approved move from Prototype to Delivery, Platform keeps the
same runtime setup, retained build and operation history when the project
reference and full runtime scope match. The current Delivery admission lets
the owner check the original running instance, Stop it, or Resume its
qualified build. A new Run still requires the current source subject and an
exact saved revision. A changed setup must qualify its own build before
Resume.

### Project instance management

The admitted Platform provider pages recorded instances by installation
without observing every workload. It reads details and up to 300 lines and
64 KiB of output from the exact operation and Pod recorded by the owner.
When a previous Pod has gone, its logs are unavailable. Use the saved
operation result to inspect its history.

Stop releases compute and keeps the reviewed build, settings, and data.
Resume uses that same build and data. For a stopped instance with retained
data, an instance read with `include_reset_confirmation` supplies the exact
revision to confirm. Regular instance reads retain their existing response.
Reset requires that revision and the current instance revision. It clears
only the confirmed volume. The next Resume creates an empty volume for
the same reviewed build. The original command result and earlier receipts
remain available. Read the original operation after an interrupted reply.
If its outcome is uncertain, explicitly continue the same confirmed Reset.
The owner checks whether the volume is already gone and whether the original
UID is still present before it can resume the effect.

To use idle Stop in the admitted local composition, record a positive
`project_runtime.idle_stop_seconds` alongside the reviewed browser preview
port. The activity clock follows user-initiated preview navigation and
successful application writes through that route. Status and health
polling leave the clock alone. When the duration expires, Platform records
and follows one Stop command against the current instance and keeps its data.

### Isolated project runtime evidence

Use the reviewed Platform work branch and the reviewed Broker checkout with
its locked Node dependencies installed. From the Platform checkout, run
the rehearsal against the exact Platform commit under review.

```bash
python3 products/governance-operations-console/scripts/console_project_runtime_evidence.py   rehearse --platform-head "$(git rev-parse HEAD)" --broker-checkout /path/to/reviewed/broker
```

The rehearsal exercises only disposable local Dev Integration scopes. It
reads back the worker isolation, paired Run, interrupted Stop, failed update
and retained-data results and removes the disposable namespaces. It stores
the result in the existing private Platform state directory. During operating
evidence acquisition, the reviewed delivery profile verifies each named case
against both source revisions. A missing, incomplete or mismatched receipt
leaves the case pending. Look at the original rehearsal error before retrying.

For Windows browser qualification, collect the actual preview observations for
the approved parent and saved source, browser storage isolation, and Reset
followed by Cancel. Keep the observations in the private rehearsal directory.
The document identifies the exact Platform, Broker, and Console revisions
under `source_revisions`. Under `scenarios`, retain the observed
`browser_isolation`, `visible_saved_source`, and `reset_cancel` results.
Each result includes confirmed cleanup of its disposable resources.

From the reviewed Platform checkout, use `console_project_runtime_evidence.py
record-browser` with the exact three source revisions, the reviewed Console and
Broker checkout paths, and the private observations file. Work Session
**Verify runtime results** reads the sealed result for the named cases.
Missing or mismatched observations leave those cases pending.

## Ownership

The source-staged Epic 1332 extension composes the existing Purpose request
lifecycle and private request-specific history, independently refreshed
120-second observations, and the existing `validation-readiness-run` workflow
with its read-only WGCF activity. The [complete-runtime procedure](runbooks/operate-complete-runtime.md#console-capability-completion)
owns exact acceptance, commissioning, restart and fenced suspension. Source
tests do not establish native operating acceptance.

- Platform issues and revokes the projection.
- Platform collects and expires the runtime observation projection.
- Console source consumes it and fails closed.
- OOS authorizes workflow commands and records attribution.
- Security Architecture approves activation of the combined boundary.

Primary operator procedure:

- [Manage the Console session projection](runbooks/manage-session-projection.md)
- [Project Console runtime observations](runbooks/project-runtime-observations.md)
- [Activate cross-domain awareness](runbooks/activate-cross-domain-awareness.md)
- [Commission Repository and Catalog operation](runbooks/commission-repository-catalog.md)
- [Commission Proposal Target](runbooks/commission-proposal-target.md)
- [Commission Agent Console](runbooks/commission-agent-console.md)
- [Commission Product Publication](runbooks/commission-product-publication.md)
- [Operate the complete Console runtime](runbooks/operate-complete-runtime.md)

Machine-readable policy:

- [session-projection-policy.yaml](session-projection-policy.yaml)
- [runtime-observation-policy.yaml](runtime-observation-policy.yaml)
- [cross-domain-activation-policy.yaml](cross-domain-activation-policy.yaml)
- [repository-catalog-commissioning-policy.yaml](repository-catalog-commissioning-policy.yaml)
- [proposal-target-commissioning-policy.yaml](proposal-target-commissioning-policy.yaml)
- [agent-console-commissioning-policy.yaml](agent-console-commissioning-policy.yaml)
- [product-publication-commissioning-policy.yaml](product-publication-commissioning-policy.yaml)
- [complete-runtime-policy.yaml](complete-runtime-policy.yaml)

The cross-domain activation path pins the approved OOS, WGCF, Console,
Workspace Governance, and Security revisions. It exposes owner APIs to the
Console server through loopback-only tunnels, keeps credentials in private
server configuration, and proves live owner-backed activity plus restart and
bounded rollback behavior. It remains local `dev-integration`, not stage or
production release authority.

Repository/Catalog commissioning extends this managed boundary with the exact
session projection and capability-specific positive, negative, restart,
rollback, and cleanup evidence required by the Security gate. It does not use
generic activity health as a substitute for workflow proof.

Proposal Target commissioning reuses the managed loopback boundary while
pinning the activated OOS source and exact Prototype Studio authority. Its
provider credential is delivered only to OOS through the dedicated Platform
identity; Console and the browser never receive it. Positive completion still
requires human-reviewed merge, target-owner readback, and canonical Proposal
acknowledgement.

Product Publication commissioning composes the activated OOS and WGCF source
gates with the existing private Console session. It pins the exact Workspace
Governance authority, Security decision, reviewed source lineage, four fresh
owner-manifest boundaries, two Workspace Registry lifecycle results, and the
complete publication receipt chain. `client` and `public` remain denied.
Platform accepts only the ordered active/internal, active/unlisted,
retired/unlisted, retired/archived, active/archived, active/unlisted, and final
active/internal states. It proves process loss, restart, rollback, restoration,
immutable history, and final cross-owner readback while retaining all
credentials outside source and browser data.

The complete-runtime coordinator adds the authenticated Platform owner route
already consumed through OOS and manages the full local composition as one
bounded lifecycle. Security binds the exact candidate Platform tree and exact
owner revisions outside the candidate source, avoiding a post-review pin
cycle. Generated credentials, resolved policies, service state, and receipts
remain operator-private; only secret-free evidence may leave that custody.
It also composes the already-approved repository-provisioning identity, WGCF
custody readiness, OOS custody state, and Console policy references. Complete
runtime status fails unless repository provisioning is executable through the
Console and the short-lived provider credential is current.

The complete-runtime extension separates reviewed execution source from fresh
canonical business records. Its existing renewal timer maintains two fixed
private owner snapshots; OOS, WGCF and the Studio Preview adapter require
freshness. The same timer projects bounded source-only owners as committed Git
snapshots beneath a fixed read-only WGCF source parent after native bootstrap;
ignored local files and host credentials are not projected. Source visibility
reserves three empty directories for the existing reviewed WG, Studio and
Console child mounts; OCI must not create targets beneath a read-only parent.
Non-empty, symlinked or otherwise unsafe reserved targets are preserved and
deny refresh, not silently erased or treated as repository evidence. The
native image regression check exercises the complete nested read-only mount
topology at the runtime UID, not just the parent snapshot.
Source visibility
does not admit the owner or accept its app. Consumers still require
short-lived checkpoints. Normal startup reuses the retained composition unit,
and status checks live Prototype and Delivery registers plus the selected
source-realization profile. See the complete-runtime runbook for the exact
Security gate, record-only boundaries, commissioning and rollback. Source
implementation is not a claim that the final Console-created app journey has
passed.

The complete-runtime path also preserves the already commissioned Product
Publication owner bindings and projects their existing server-only metadata.
Its status requires the actual Console Publication route to be live. Product
publication remains an explicit Console/OOS action with native owner evidence;
see [the complete-runtime procedure](runbooks/operate-complete-runtime.md#existing-product-publication-binding).

The normal managed frontend uses a private exact-source standalone artifact;
editing keeps hot reload in a separate source worktree. The [complete-runtime
procedure](runbooks/operate-complete-runtime.md#everyday-frontend-development-and-memory)
defines build custody, memory containment and operating proof.

Restart recovery uses the same complete-runtime procedure and operator-login
service. Startup waits boundedly for Docker/Kubernetes readiness; failed-start
compensation preserves recovery registration, while intentional teardown still
removes it. See the complete-runtime runbook for current-state and restart proof.

The complete-runtime procedure separates core readiness from configured AI
availability. Provider metadata checks run only after core startup and appear in
existing Model Operations; provider loss or drift does not restart the Console.
See [the operating procedure](runbooks/operate-complete-runtime.md#core-startup-and-configured-ai-providers).

Native governed-release submission reuses the existing Platform operation provider
and protected OpenClaw workflows. Its separate optional identity is default-off;
follow the [complete-runtime procedure](runbooks/operate-complete-runtime.md#optional-native-governed-release-connection)
for commissioning, status, renewal and revocation. Do not use Gary or ambient human
credentials for runtime dispatch. Source validation is not live acceptance.
